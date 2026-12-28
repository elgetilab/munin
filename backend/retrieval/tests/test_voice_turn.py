"""A chat turn sent with "voice": true (docs/agent-track/VOICE-MODE-PLAN.md).

- It gets the voice note at the end of the system prompt and keeps the
  configured reasoning effort, unless LLM_VOICE_REASONING_EFFORT overrides it
  on every model call of the turn (default backbone and mapped orchestrator).
- A turn without it is unchanged: no note, the configured effort.
- main.py passes the flag only when it is literally true.

    python -m pytest backend/retrieval/tests/test_voice_turn.py
"""
from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import json
import os
import sys
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

os.environ.setdefault("MUNIN_SOURCE_LEDGER", "off")   # no ledger writes for a fake conversation

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import chat_service  # noqa: E402
import database  # noqa: E402
from llm_roles import TurnModel, current_turn_model, profile_from  # noqa: E402
from model_facts import parse_env_file  # noqa: E402

ROLE_ENV = Path(__file__).resolve().parents[2] / "config" / "roles" / "qwen3.8-flash-next.env"


@pytest.fixture(autouse=True)
def thinking_on(monkeypatch):
    """Effort fields are gated by LLM_THINKING_TOGGLE; on, with a configured
    effort that differs from the voice one so the two can be told apart."""
    monkeypatch.setattr(database, "LLM_THINKING_TOGGLE", True)
    monkeypatch.setattr(database, "LLM_REASONING_EFFORT", "high")


def _in_context(fn, voice: bool, tm=None):
    """Run fn in a fresh context with the voice flag (and turn model) bound."""
    def run():
        chat_service._voice_turn.set(voice)
        current_turn_model.set(tm)
        return fn()
    return contextvars.copy_context().run(run)


# -- the effort on the model call ----------------------------------------------

def _stream_body(monkeypatch, voice: bool) -> dict:
    seen = []

    @asynccontextmanager
    async def fake(body, **kw):
        seen.append(json.loads(json.dumps(body)))

        async def it():
            yield 'data: {"choices": [{"delta": {"content": "ok"}}]}'
            yield "data: [DONE]"
        yield it()
    monkeypatch.setattr(chat_service, "vllm_post_stream", fake)

    async def one_call():
        async for _ in chat_service._stream_vllm_once(
                [{"role": "user", "content": "hi"}], {"max_tokens": 4000}, enable_tools=False):
            pass
    _in_context(lambda: asyncio.run(one_call()), voice)
    return seen[0]


def test_voice_call_keeps_the_configured_effort(monkeypatch):
    body = _stream_body(monkeypatch, voice=True)
    assert body["chat_template_kwargs"]["reasoning_effort"] == "high"


def test_voice_call_uses_the_override_when_set(monkeypatch):
    monkeypatch.setattr(chat_service, "VOICE_REASONING_EFFORT", "low")
    body = _stream_body(monkeypatch, voice=True)
    assert body["chat_template_kwargs"]["reasoning_effort"] == "low"


def test_plain_call_keeps_the_configured_effort(monkeypatch):
    body = _stream_body(monkeypatch, voice=False)
    assert body["chat_template_kwargs"]["reasoning_effort"] == "high"


def test_voice_does_not_add_effort_when_thinking_is_off(monkeypatch):
    monkeypatch.setattr(database, "LLM_THINKING_TOGGLE", False)
    assert "chat_template_kwargs" not in _stream_body(monkeypatch, voice=True)


def test_turn_effort_fields_default_context_is_plain():
    assert chat_service._turn_effort_fields() == {"chat_template_kwargs": {"reasoning_effort": "high"}}


def test_mapped_orchestrator_gets_the_voice_override_too(monkeypatch):
    monkeypatch.setattr(chat_service, "VOICE_REASONING_EFFORT", "low")
    prof = dataclasses.replace(
        profile_from("qwen3.8-flash-next", "http://flash:1", parse_env_file(str(ROLE_ENV))),
        reasoning_effort="high")
    tm = TurnModel(profile=prof, persona={"id": "research", "params": {}}, mapped=True)

    def effort():
        shape = chat_service._orch_shape(thinking=True)
        return shape(prof, {"max_tokens": 4000})["chat_template_kwargs"]["reasoning_effort"]
    assert _in_context(effort, voice=True, tm=tm) == "low"
    assert _in_context(effort, voice=False, tm=tm) == "high"


# -- the system prompt and the whole turn --------------------------------------

def _drive(voice: bool) -> dict:
    """One plain turn through stream_chat_completion with the DB, router and
    vLLM stubbed; captures the system prompt and the effort each call saw."""
    cap: dict[str, Any] = {"system": [], "effort": [], "add_message": []}

    async def fake_stream(*args: Any, **kwargs: Any):
        cap["effort"].append(chat_service._turn_effort_fields())
        acc = chat_service._StreamAccumulator()
        acc.content_parts.append("Answer.")
        acc.finish_reason = "stop"
        yield ("token", {"content": "Answer."}, acc)

    async def assemble(**kwargs: Any):
        cap["system"].append(kwargs["system_prompt"])
        return [{"role": "system", "content": kwargs["system_prompt"]},
                {"role": "user", "content": "hi"}], None

    async def add_message(**kwargs: Any) -> dict:
        cap["add_message"].append(kwargs)
        return {"id": f"m{len(cap['add_message'])}"}

    conversation = {"id": "conv-voice", "user_email": "u@example.com", "title": "t",
                    "persona": "munin", "default_tags": None, "messages": []}
    persona = {"id": "chat", "name": "Test", "params": {"system": "sys"}, "tools": []}
    patches = [
        patch.object(chat_service, "ROUTER_ENABLED", False),
        patch.object(chat_service, "_stream_vllm_once", fake_stream),
        patch.object(chat_service, "_build_full_system_prompt", AsyncMock(return_value="BASE PROMPT")),
        patch.object(chat_service.persona_module, "get_persona", lambda pid: dict(persona, id=pid or "chat")),
        patch.object(chat_service.persona_module, "sampling_params", lambda p, **kw: {"temperature": 0.7}),
        patch.object(chat_service.chat_store, "get_conversation", AsyncMock(return_value=conversation)),
        patch.object(chat_service.chat_store, "update_conversation", AsyncMock(return_value=None)),
        patch.object(chat_service.chat_store, "add_message", add_message),
        patch.object(chat_service.action_store, "withdraw_pending", AsyncMock(return_value=None)),
        patch.object(chat_service.chat_context, "assemble_context", assemble),
        patch.object(chat_service.chat_context, "_maybe_precompact", AsyncMock(return_value=None)),
        patch.object(chat_service.vision, "build_tool_result_followup", AsyncMock(return_value=None)),
        patch.object(chat_service.vision, "build_view_attachment_followup", AsyncMock(return_value=None)),
        patch.object(chat_service, "audit_artifact_urls_in_content",
                     lambda content, tcs, known=None: (content, [])),
        patch.object(chat_service.hooks_module, "dispatch_stop", AsyncMock(return_value=None)),
    ]

    async def run():
        async for _ in chat_service.stream_chat_completion(
                user_email="u@example.com", persona_id=None, conversation_id=conversation["id"],
                user_message={"role": "user", "content": "hi"}, rag_config=None, voice=voice):
            pass

    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        contextvars.copy_context().run(lambda: asyncio.run(run()))
    return cap


def test_voice_turn_gets_the_note_and_keeps_the_effort():
    cap = _drive(voice=True)
    assert cap["system"] and cap["system"][0].startswith("BASE PROMPT")
    assert cap["system"][0].endswith(chat_service.VOICE_NOTE)
    assert cap["effort"] and all(
        e == {"chat_template_kwargs": {"reasoning_effort": "high"}} for e in cap["effort"])


def test_plain_turn_is_unchanged():
    cap = _drive(voice=False)
    assert cap["system"] and "Voice conversation" not in cap["system"][0]
    assert cap["effort"] and all(
        e == {"chat_template_kwargs": {"reasoning_effort": "high"}} for e in cap["effort"])


def test_voice_note_says_what_the_plan_asks():
    note = chat_service.VOICE_NOTE.lower()
    for phrase in ("read aloud", "language the user spoke", "no tables", "no code",
                   "offer to put the details in the chat"):
        assert phrase in note


# -- main.py -------------------------------------------------------------------

def test_main_passes_only_a_literal_true():
    src = (Path(__file__).resolve().parent.parent / "main.py").read_text()
    assert 'voice = body.get("voice") is True' in src
    assert "voice=voice," in src
    assert "app.include_router(voice_router)" in src


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
