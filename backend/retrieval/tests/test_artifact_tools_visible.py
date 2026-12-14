"""Artifact edit tools stay visible in conversations with an artifact, and
read_artifact pages long documents (chat review 2026-12, fix 5).

Before: read_artifact/update_artifact/list_artifacts were deferred and the
unlock set was reset per request, so follow-up turns could not edit the
side-panel document without a tool_search, and a 10-12k character artifact
came back cut at the 8,000-character tool-result limit."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("CHATS_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="munin-test-arttools-"), "chats.db"))

import pytest  # noqa: E402

import chat_service as cs  # noqa: E402
from mcp.context import current_conversation_id, current_unlocked_tools, current_user_email  # noqa: E402
from mcp.tools import artifacts as art_tools  # noqa: E402
from tool_result import TOOL_RESULT_CHAR_LIMIT, truncate_tool_result  # noqa: E402


def _schema_names_after_prompt(monkeypatch, arts) -> set:
    async def profile(email):
        return {}

    async def memory(email):
        return []

    async def artifacts(**kw):
        return arts

    monkeypatch.setattr(cs.user_profile_store, "get_profile", profile)
    monkeypatch.setattr(cs.memory_store, "recall_all", memory)
    async def plan(conversation_id):
        return None

    monkeypatch.setattr(cs.artifact_store, "list_artifacts", artifacts)
    monkeypatch.setattr(cs.plan_store, "get_plan", plan)
    monkeypatch.setattr(cs.persona_module, "build_system_prompt", lambda persona: "PERSONA")

    async def go():
        current_unlocked_tools.set(set())
        await cs._build_full_system_prompt(persona={"id": "chat"}, user_email="u@x",
                                           conversation_id="c1", ephemeral=False, project=None)
        return {t["function"]["name"] for t in cs._openai_tools_schema(None)}
    return asyncio.run(go())


def _art(source="model_written"):
    return {"id": "art_1", "title": "Draft", "content_type": "text/markdown",
            "source": source, "latest_version": 3, "word_count": 1800}


def test_edit_tools_visible_when_the_conversation_has_an_artifact(monkeypatch):
    names = _schema_names_after_prompt(monkeypatch, [_art()])
    assert cs.ARTIFACT_EDIT_TOOLS <= names


def test_edit_tools_stay_deferred_without_an_artifact(monkeypatch):
    names = _schema_names_after_prompt(monkeypatch, [])
    assert not (cs.ARTIFACT_EDIT_TOOLS & names)


def test_sandbox_outputs_alone_do_not_unlock_editing(monkeypatch):
    names = _schema_names_after_prompt(monkeypatch, [_art("sandbox_generated")])
    assert "update_artifact" not in names


# -- read_artifact windows ------------------------------------------------------

DOC = "".join(f"line {i:05d} " + "x" * 40 + "\n" for i in range(240))  # ~12.7k chars


def _read(monkeypatch, **kw):
    async def get_version(**_):
        return {"id": "art_1", "artifact_id": "art_1", "title": "Draft",
                "latest_version": 3, "version": 3, "content": DOC}

    import artifact_store
    monkeypatch.setattr(artifact_store, "get_artifact_version", get_version)

    async def go():
        current_user_email.set("u@x")
        current_conversation_id.set("c1")
        return await art_tools.read_artifact("art_1", **kw)
    return asyncio.run(go())


def test_a_long_artifact_pages_and_every_window_fits_the_tool_result_limit(monkeypatch):
    assert len(DOC) > TOOL_RESULT_CHAR_LIMIT
    seen, offset = "", 0
    while True:
        r = _read(monkeypatch, offset=offset)
        assert r["total_chars"] == len(DOC)
        serialised = truncate_tool_result(r)
        assert "_truncated" not in serialised and len(serialised) <= TOOL_RESULT_CHAR_LIMIT
        seen += r["content"]
        if "next_offset" not in r:
            break
        offset = r["next_offset"]
    assert seen == DOC, "paging covers the whole document with no gaps"


def test_a_short_artifact_comes_back_whole(monkeypatch):
    global DOC
    saved, DOC = DOC, "short text"
    try:
        r = _read(monkeypatch)
    finally:
        DOC = saved
    assert r["content"] == "short text" and "next_offset" not in r and "note" not in r


@pytest.mark.parametrize("offset", [-5, "abc", None])
def test_bad_offsets_start_at_the_beginning(monkeypatch, offset):
    r = _read(monkeypatch, offset=offset)
    assert r["offset"] == 0 and DOC.startswith(r["content"])


def test_offset_past_the_end_returns_an_empty_last_window(monkeypatch):
    r = _read(monkeypatch, offset=10**6)
    assert r["content"] == "" and "next_offset" not in r


def test_the_schema_offers_offset():
    from mcp.schemas import MCP_TOOLS
    assert "offset" in MCP_TOOLS["read_artifact"]["inputSchema"]["properties"]
