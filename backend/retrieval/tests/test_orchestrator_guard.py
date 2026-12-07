"""Overload guard for a mapped orchestrator model (Phase 3.4d).

Basalt queues instead of refusing and sends a line at once, so overload must
be seen on our side: a gate per endpoint, a first-token deadline, fewer and
quiet retries, a scaled timeout for non-streaming calls, a breaker, and a
counter by reason. The default backbone is never guarded.
"""
from __future__ import annotations

import asyncio
import contextvars
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import llm_roles  # noqa: E402
import vllm_client  # noqa: E402
from llm_roles import OrchestratorConfig, TurnModel, current_turn_model, llm_for, profile_from  # noqa: E402
from mcp.context import current_sse_emitter  # noqa: E402
from usage_tracker import current_model_usage, record_usage  # noqa: E402

FLASH = profile_from("flash", "http://flash:1", {"MODEL_NAME": "qwen3.8-flash-next",
                                                 "LLM_DECODE_TOK_S": "30"})
DEFAULT_HOST = httpx.URL(llm_for(None).url).host
ROLE_ONLY = b'data: {"choices": [{"delta": {"role": "assistant", "content": ""}}]}\n\n'
TOKEN = b'data: {"choices": [{"delta": {"content": "hi"}}]}\n\n'
DONE = b"data: [DONE]\n\n"


@pytest.fixture(autouse=True)
def guard(monkeypatch):
    monkeypatch.setitem(llm_roles._ROLES, "orchestrator", FLASH)
    monkeypatch.setattr(llm_roles, "_ORCH", OrchestratorConfig(
        max_inflight=1, queue_s=0.05, ttft_s=0.3, attempts=2, cooldown_s=60))
    monkeypatch.setattr(llm_roles, "_down_until", {})
    monkeypatch.setattr(vllm_client, "_gates", {})
    monkeypatch.setattr(vllm_client.asyncio, "sleep", _real_sleep_unless_backoff)
    return monkeypatch


_real_sleep = asyncio.sleep


async def _real_sleep_unless_backoff(delay, *a, **k):
    # backoff sleeps (>= 0.5 s) are skipped; the stall streams' short sleeps are real
    if delay < 0.5:
        await _real_sleep(delay)


class _Client:
    real = httpx.AsyncClient

    def __init__(self, handler):
        self.handler = handler

    def __call__(self, **kw):
        kw.pop("transport", None)
        return self.real(transport=httpx.MockTransport(self.handler), **kw)


class _Body(httpx.AsyncByteStream):
    """Chunks with optional stalls: a float in ``parts`` is a pause in seconds."""

    def __init__(self, *parts):
        self.parts = parts

    async def __aiter__(self):
        for p in self.parts:
            if isinstance(p, float):
                await _real_sleep(p)
            else:
                yield p


def _counter(reason):
    from prometheus_client import REGISTRY
    return REGISTRY.get_sample_value("munin_llm_role_fallback_total",
                                     {"role": "orchestrator", "slug": "flash", "reason": reason}) or 0.0


def _turn(fn, tm=None):
    tm = tm or TurnModel(profile=FLASH, mapped=True)
    ctx = contextvars.copy_context()
    return ctx.run(lambda: (current_turn_model.set(tm), fn())[1]), tm


def _stream():
    async def run():
        async with vllm_client.vllm_post_stream({"messages": []}, role="orchestrator") as lines:
            return [ln async for ln in lines if ln]
    return asyncio.run(run())


# -- first-token deadline ------------------------------------------------------------

def test_a_stream_that_only_keeps_alive_falls_back_after_the_deadline(guard):
    hosts = []

    def h(request):
        hosts.append(request.url.host)
        if request.url.host == "flash":
            return httpx.Response(200, stream=_Body(ROLE_ONLY, b": keep-alive\n\n", 2.0, TOKEN))
        return httpx.Response(200, stream=_Body(TOKEN, DONE))
    guard.setattr(httpx, "AsyncClient", _Client(h))
    before = _counter("ttft")
    lines, tm = _turn(_stream)
    assert hosts == ["flash", DEFAULT_HOST]         # no retry of a ttft on the same model
    assert lines[0].startswith("data:") and '"hi"' in lines[0]
    assert tm.downgraded and tm.reason == "ttft"
    assert _counter("ttft") == before + 1
    assert llm_roles.is_down(FLASH)                 # the breaker opened


def test_the_buffered_role_chunk_is_replayed_when_a_token_arrives(guard):
    guard.setattr(httpx, "AsyncClient", _Client(
        lambda r: httpx.Response(200, stream=_Body(ROLE_ONLY, b": keep-alive\n\n", 0.05, TOKEN, DONE))))
    lines, tm = _turn(_stream)
    assert lines == [ROLE_ONLY.decode().strip(), ": keep-alive", TOKEN.decode().strip(), "data: [DONE]"]
    assert not tm.downgraded


def test_the_default_backbone_commits_on_the_first_line_as_before(guard):
    guard.setitem(llm_roles._ROLES, "orchestrator", llm_for(None))
    guard.setattr(httpx, "AsyncClient", _Client(
        lambda r: httpx.Response(200, stream=_Body(ROLE_ONLY, 0.5, TOKEN, DONE))))
    lines, _ = _turn(_stream, TurnModel(profile=llm_for(None)))
    assert len(lines) == 3 and vllm_client._gates == {}


# -- gate ------------------------------------------------------------------------------

def test_a_full_gate_sends_the_call_to_the_default_without_touching_the_model(guard):
    hosts = []

    def h(request):
        hosts.append(request.url.host)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    guard.setattr(httpx, "AsyncClient", _Client(h))

    async def run():
        sem = vllm_client._gates[FLASH.url] = asyncio.Semaphore(1)
        await sem.acquire()                          # another turn holds the only slot
        return await vllm_client.vllm_post_json({"messages": []}, role="orchestrator")
    before = _counter("busy")
    _, tm = _turn(lambda: asyncio.run(run()))
    assert hosts == [DEFAULT_HOST]
    assert tm.reason == "busy" and _counter("busy") == before + 1
    assert not llm_roles.is_down(FLASH)              # busy does not open the breaker


# -- retries and timeouts ----------------------------------------------------------------

def test_two_503s_fall_back_quietly(guard):
    hosts, events = [], []

    def h(request):
        hosts.append(request.url.host)
        if request.url.host == "flash":
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    guard.setattr(httpx, "AsyncClient", _Client(h))

    def run():
        token = current_sse_emitter.set(lambda name, data: events.append(name))
        try:
            return asyncio.run(vllm_client.vllm_post_json({"messages": []}, role="orchestrator"))
        finally:
            current_sse_emitter.reset(token)
    _, tm = _turn(run)
    assert hosts == ["flash", "flash", DEFAULT_HOST]
    assert "retrying" not in events and tm.reason == "status"


def test_a_slow_non_streaming_call_falls_back_once_and_keeps_the_breaker_closed(guard):
    hosts = []

    def h(request):
        hosts.append(request.url.host)
        if request.url.host == "flash":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    guard.setattr(httpx, "AsyncClient", _Client(h))
    _, tm = _turn(lambda: asyncio.run(vllm_client.vllm_post_json(
        {"messages": [], "max_tokens": 2048}, role="orchestrator", timeout=60.0)))
    assert hosts == ["flash", DEFAULT_HOST] and tm.reason == "slow"
    assert not llm_roles.is_down(FLASH)


def test_the_timeout_scales_with_max_tokens_and_decode_rate():
    s = vllm_client._guard_settings("orchestrator", FLASH, {"max_tokens": 8000}, 60.0)
    assert s["timeout"] == pytest.approx(30 + 8000 / 30) and s["slow_fails"]
    assert vllm_client._guard_settings("orchestrator", FLASH, {"max_tokens": 100}, 60.0)["timeout"] == 60.0
    assert vllm_client._guard_settings("worker", FLASH, {}, 60.0) == {}
    assert vllm_client._guard_settings("orchestrator", llm_for(None), {}, 60.0) == {}


# -- breaker ---------------------------------------------------------------------------------

def test_an_open_breaker_skips_the_model_until_the_cooldown_ends(guard):
    llm_roles.mark_down(FLASH, 60)
    tm = llm_roles.orchestrator_for("chat")
    assert tm.profile.is_default and tm.reason == "breaker" and not tm.mapped
    llm_roles.mark_down(FLASH, -1)                  # cooldown over
    assert llm_roles.orchestrator_for("chat").profile is FLASH


# -- accounting and configuration --------------------------------------------------------------

def test_usage_by_model_splits_a_mixed_turn():
    by_model: dict = {}
    token = current_model_usage.set(by_model)
    try:
        record_usage("main_turn", {"prompt_tokens": 100, "completion_tokens": 10}, "qwen3.8-flash-next")
        record_usage("source", {"prompt_tokens": 50, "completion_tokens": 5}, "sage-a1.5")
        record_usage("main_turn", {"prompt_tokens": 1, "completion_tokens": 1}, "qwen3.8-flash-next")
    finally:
        current_model_usage.reset(token)
    assert by_model["qwen3.8-flash-next"]["total_tokens"] == 112
    assert by_model["sage-a1.5"]["prompt_tokens"] == 50


@pytest.mark.parametrize("env, msg", [
    ({"MUNIN_ROLE_ORCHESTRATOR_MAX_INFLIGHT": "0"}, "MAX_INFLIGHT"),
    ({"MUNIN_ROLE_ORCHESTRATOR_ATTEMPTS": "1.5"}, "ATTEMPTS"),
    ({"MUNIN_ROLE_ORCHESTRATOR_TTFT_S": "soon"}, "TTFT_S"),
    ({"MUNIN_ROLE_ORCHESTRATOR_QUEUE_S": "-1"}, "QUEUE_S"),
])
def test_bad_guard_settings_fail(env, msg):
    with pytest.raises(ValueError, match=msg):
        llm_roles.resolve_orchestrator(env)


def test_guard_defaults():
    c = llm_roles.resolve_orchestrator({})
    assert (c.max_inflight, c.queue_s, c.ttft_s, c.attempts, c.cooldown_s) == (4, 2.0, 60.0, 2, 60.0)


def test_a_failure_after_the_first_token_is_counted_as_midstream():
    import chat_service
    acc = chat_service._StreamAccumulator()
    acc.content_parts.append("partial")
    before = _counter("midstream")
    _, tm = _turn(lambda: chat_service._count_midstream(acc))
    assert tm.reason == "midstream" and _counter("midstream") == before + 1
    empty = chat_service._StreamAccumulator()
    _turn(lambda: chat_service._count_midstream(empty))         # nothing streamed: not midstream
    _turn(lambda: chat_service._count_midstream(acc), TurnModel(profile=llm_for(None)))
    assert _counter("midstream") == before + 1
