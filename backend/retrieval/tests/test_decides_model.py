"""Tool descriptions when the main-loop model decides delegation (Phase 3.4e).

With decides=harness (the default) the schema is exactly today's. With
decides=model only the descriptions of the agent tools change: names, order
and parameters stay, and the growth is bounded.
"""
from __future__ import annotations

import contextvars
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import chat_context  # noqa: E402
import chat_service  # noqa: E402
import personas  # noqa: E402
from llm_roles import TurnModel, current_turn_model, llm_for  # noqa: E402
from mcp.schemas import MCP_TOOLS, MODEL_NOTES  # noqa: E402

PROFILES = ("chat", "code", "research")


def _schema(persona_id, decides=None):
    persona = personas.get_persona(persona_id) or {"id": persona_id, "params": {}}

    def build():
        if decides is not None:
            current_turn_model.set(TurnModel(profile=llm_for(None), decides=decides))
        return chat_service._openai_tools_schema(persona)
    return contextvars.copy_context().run(build)


@pytest.mark.parametrize("pid", PROFILES)
def test_harness_is_todays_schema(pid):
    harness = _schema(pid, "harness")
    assert harness == _schema(pid)          # no bound turn = the default
    for t in harness:
        assert t["function"]["description"] == MCP_TOOLS[t["function"]["name"]]["description"]


@pytest.mark.parametrize("pid", PROFILES)
def test_model_changes_only_descriptions_and_stays_bounded(pid):
    harness, model = _schema(pid, "harness"), _schema(pid, "model")
    assert [t["function"]["name"] for t in model] == [t["function"]["name"] for t in harness]
    assert [t["function"]["parameters"] for t in model] == [t["function"]["parameters"] for t in harness]
    changed = 0
    for h, m in zip(harness, model):
        name = h["function"]["name"]
        if name in MODEL_NOTES:
            assert m["function"]["description"].startswith(h["function"]["description"])
            assert MODEL_NOTES[name] in m["function"]["description"]
            changed += 1
        else:
            assert m == h
    assert changed >= 4                      # source, search, compute, run_python at least
    growth = chat_context.tools_schema_tokens(model) - chat_context.tools_schema_tokens(harness)
    assert 0 < growth <= 1500, growth


def test_notes_name_only_real_tools_and_parameters():
    assert set(MODEL_NOTES) <= set(MCP_TOOLS)
    props = MCP_TOOLS["search"]["inputSchema"]["properties"]
    assert "read" in props                                   # the search note relies on read=0
    assert "qa" in MCP_TOOLS["source"]["inputSchema"]["properties"]["mode"]["enum"]
    assert "data_handle" in MCP_TOOLS["compute"]["inputSchema"]["properties"]
    assert "summary_instruction" in json.dumps(MCP_TOOLS["web_fetch"]["inputSchema"])
    assert all("—" not in n for n in MODEL_NOTES.values())   # no em-dashes


def test_run_python_note_keeps_the_harness_text_leading():
    d = _schema("code", "model")
    rp = next(t for t in d if t["function"]["name"] == "run_python")["function"]["description"]
    assert "edit_python" in rp and rp.index("PERSISTENT") < rp.index("pre-installed packages")
    assert rp.index("pre-installed packages") < rp.index("WHEN THE CHOICE IS YOURS")
