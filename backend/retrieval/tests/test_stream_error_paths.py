"""Stream error paths for every backbone (Phase 3.4a).

- A transport drop while the caller reads a committed stream is not resent.
- An error the server reports inside a 200 stream raises instead of ending
  the turn as an empty answer: before the first line it is transient (the
  role fallback runs), after commit the turn ends with that error.
- Basalt's context-overflow texts are recognised and its measured prompt size
  is used for the refit.
"""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import chat_context  # noqa: E402
import chat_service  # noqa: E402
import llm_roles  # noqa: E402
import vllm_client  # noqa: E402
from llm_roles import Profile, llm_for  # noqa: E402
from mcp.context import current_sse_emitter  # noqa: E402
from vllm_client import VLLMRequestError  # noqa: E402

FLASH = Profile(slug="flash", url="http://flash:1", model="qwen3.8-flash")
BASALT_ERR = 'data: {"error": {"message": "engine failed"}}'
ROLE_ONLY = 'data: {"choices": [{"delta": {"role": "assistant", "content": ""}}]}'


class _Client:
    real = httpx.AsyncClient

    def __init__(self, handler):
        self.handler = handler

    def __call__(self, **kw):
        kw.pop("transport", None)
        return self.real(transport=httpx.MockTransport(self.handler), **kw)


class _DropsAfter(httpx.AsyncByteStream):
    """A response body that sends ``first`` and then drops the connection."""

    def __init__(self, first: bytes):
        self.first = first

    async def __aiter__(self):
        yield self.first
        raise httpx.ReadError("connection reset")


@pytest.fixture
def no_sleep(monkeypatch):
    async def instant(*a, **k):
        return None
    monkeypatch.setattr(vllm_client, "_sleep_with_event", instant)


def _read(role=None):
    async def run():
        async with vllm_client.vllm_post_stream({"model": "x", "messages": []},
                                                role=role) as lines:
            return [ln async for ln in lines if ln]
    return asyncio.run(run())


# -- no resend after commit -----------------------------------------------------

def test_a_drop_after_commit_is_one_post_and_one_error(monkeypatch, no_sleep):
    posts, events = [], []
    monkeypatch.setattr(httpx, "AsyncClient", _Client(lambda r: (
        posts.append(1),
        httpx.Response(200, stream=_DropsAfter(b'data: {"choices": []}\n\n')))[1]))
    token = current_sse_emitter.set(lambda name, data: events.append(name))
    try:
        with pytest.raises(httpx.ReadError):
            _read()
    finally:
        current_sse_emitter.reset(token)
    assert len(posts) == 1
    assert "retrying" not in events


def test_a_drop_before_the_first_line_is_still_retried(monkeypatch, no_sleep):
    posts = []

    def h(request):
        posts.append(1)
        if len(posts) == 1:
            return httpx.Response(200, stream=_DropsAfter(b""))
        return httpx.Response(200, text="data: [DONE]\n\n")
    monkeypatch.setattr(httpx, "AsyncClient", _Client(h))
    assert _read() == ["data: [DONE]"]
    assert len(posts) == 2


# -- in-band errors ---------------------------------------------------------------

def test_an_inband_error_first_line_falls_back(monkeypatch, no_sleep):
    monkeypatch.setitem(llm_roles._ROLES, "worker", FLASH)
    hosts = []

    def h(request):
        hosts.append(request.url.host)
        if request.url.host == "flash":
            return httpx.Response(200, text=BASALT_ERR + "\n\ndata: [DONE]\n\n")
        return httpx.Response(200, text='data: {"x": 1}\n\ndata: [DONE]\n\n')
    monkeypatch.setattr(httpx, "AsyncClient", _Client(h))
    assert _read(role="worker") == ['data: {"x": 1}', "data: [DONE]"]
    assert hosts[0] == "flash" and hosts[-1] == httpx.URL(llm_for(None).url).host
    assert hosts.count("flash") == 1          # no in-profile retry of an in-band error


def test_an_inband_error_on_the_default_raises_transient(monkeypatch, no_sleep):
    monkeypatch.setattr(httpx, "AsyncClient", _Client(
        lambda r: httpx.Response(200, text=BASALT_ERR + "\n\ndata: [DONE]\n\n")))
    with pytest.raises(VLLMRequestError, match="engine failed") as e:
        _read()
    assert e.value.transient


def test_an_inband_overflow_first_line_is_not_transient(monkeypatch, no_sleep):
    line = 'data: ' + json.dumps({"error": {"message": (
        "request exceeds the context window: prompt (70000 tokens) leaves no room "
        "to answer in the context (65536); requests are never truncated")}})
    monkeypatch.setattr(httpx, "AsyncClient", _Client(
        lambda r: httpx.Response(200, text=line + "\n\n")))
    with pytest.raises(VLLMRequestError) as e:
        _read()
    assert not e.value.transient and chat_context.is_ctx_overflow(str(e.value))


@pytest.mark.parametrize("line, want", [
    (BASALT_ERR, "engine failed"),
    ('data: {"error": "plain"}', "plain"),
    ('data: {"choices": [{"delta": {}}], "error": "x"}', None),
    (ROLE_ONLY, None),
    ("data: [DONE]", None),
    (": keep-alive", None),
    (None, None),
])
def test_inband_error_detection(line, want):
    assert vllm_client._inband_error(line) == want


def _fake_stream(lines):
    @asynccontextmanager
    async def fake(body, **kw):
        async def it():
            for ln in lines:
                yield ln
        yield it()
    return fake


def _turn(monkeypatch, lines):
    monkeypatch.setattr(chat_service, "vllm_post_stream", _fake_stream(lines))

    async def run():
        out = []
        async for name, payload, _acc in chat_service._stream_vllm_once(
                [{"role": "user", "content": "hi"}], {}, enable_tools=False):
            out.append((name, payload))
        return out
    return asyncio.run(run())


def test_an_inband_error_after_commit_ends_the_turn_with_it(monkeypatch):
    out = _turn(monkeypatch, [ROLE_ONLY, "", BASALT_ERR, "", "data: [DONE]"])
    errors = [p for n, p in out if n == "error"]
    assert errors and errors[0]["message"] == vllm_client.USER_ERROR_GENERIC
    assert "engine failed" not in errors[0]["message"], "upstream text stays in the log"


def test_a_normal_stream_is_unchanged(monkeypatch):
    tok = 'data: {"choices": [{"delta": {"content": "hello"}}]}'
    out = _turn(monkeypatch, [ROLE_ONLY, tok, "data: [DONE]"])
    assert [n for n, _ in out if n == "error"] == []
    assert any(n == "token" for n, _ in out)


# -- overflow texts -----------------------------------------------------------------

BASALT_OVER = ("request exceeds the context window: prompt (63000 tokens) + max tokens "
               "(4096) exceeds the context (65536); requests are never truncated. Send a "
               "smaller max_tokens (at most 2528 here), or start the server with --fit-max-tokens")
BASALT_NO_ROOM = ("request exceeds the context window: prompt (66000 tokens) leaves no room "
                  "to answer in the context (65536); requests are never truncated")
VLLM_EXACT = "Input length (70787) exceeds model's maximum context length (65536)"
VLLM_DERIVED = ("This model's maximum context length is 65536 tokens. However, you requested "
                "2048 output tokens and your prompt contains at least 63489 input tokens")


@pytest.mark.parametrize("text, overflow, exact", [
    (BASALT_OVER, True, 63000),
    (BASALT_NO_ROOM, True, 66000),
    (VLLM_EXACT, True, 70787),
    (VLLM_DERIVED, True, None),
    ("vLLM returned 503: busy", False, None),
])
def test_overflow_texts(text, overflow, exact):
    assert chat_context.is_ctx_overflow(text) is overflow
    assert chat_context.parse_exact_prompt_tokens(text) == exact


def test_a_basalt_overflow_refits_from_the_measured_size():
    body = {"max_tokens": 4096}
    assert chat_context.refit_max_tokens(body, BASALT_OVER) == "exact"
    assert body["max_tokens"] == (chat_context.MAX_MODEL_LEN - 63000 - chat_context.CTX_MARGIN)


# -- what the user sees when the model call fails ---------------------------------

AUTH_BODY = ('{"type":"error","error":{"type":"authentication_error",'
             '"message":"invalid x-api-key"}}')


@pytest.mark.parametrize("exc, message, reason", [
    (VLLMRequestError(f"vLLM returned 401: {AUTH_BODY}", status=401),
     vllm_client.USER_ERROR_UNAVAILABLE, "llm_unavailable"),
    (VLLMRequestError("vLLM returned 403: denied", status=403),
     vllm_client.USER_ERROR_UNAVAILABLE, "llm_unavailable"),
    (VLLMRequestError("vLLM returned 503 after 5 attempts: busy", transient=True,
                      reason="status", status=503),
     vllm_client.USER_ERROR_BUSY, "llm_busy"),
    (VLLMRequestError("no reply within 60s", transient=True, reason="ttft"),
     vllm_client.USER_ERROR_BUSY, "llm_busy"),
    (VLLMRequestError("vLLM returned 500: Error in input stream", status=500),
     vllm_client.USER_ERROR_GENERIC, "llm_error"),
    (RuntimeError("boom"), vllm_client.USER_ERROR_GENERIC, "llm_error"),
])
def test_user_error_message_never_carries_the_upstream_body(exc, message, reason):
    got = vllm_client.user_error_message(exc)
    assert got == (message, reason)
    assert "x-api-key" not in got[0] and "{" not in got[0]


def test_a_401_from_the_model_reaches_the_user_as_plain_text(monkeypatch):
    def failing(*a, **k):
        @asynccontextmanager
        async def cm():
            raise VLLMRequestError(f"vLLM returned 401: {AUTH_BODY}", status=401)
            yield  # pragma: no cover
        return cm()
    monkeypatch.setattr(chat_service, "vllm_post_stream", failing)

    async def run():
        return [(n, p) async for n, p, _ in chat_service._stream_vllm_once(
            [{"role": "user", "content": "hi"}], {}, enable_tools=False)]
    errors = [p for n, p in asyncio.run(run()) if n == "error"]
    assert errors == [{"message": vllm_client.USER_ERROR_UNAVAILABLE, "reason": "llm_unavailable"}]
    marker = chat_service.apply_stream_error_marker("", errors[0]["message"])
    assert "authentication" not in marker and "401" not in marker
