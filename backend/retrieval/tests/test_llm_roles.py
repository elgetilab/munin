"""Roles mapped to model profiles (llm_roles, Phase 3.0)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database  # noqa: E402
import llm_roles  # noqa: E402
import vllm_client  # noqa: E402
from llm_roles import Profile, ROLES, llm_for, profile_from, resolve_roles  # noqa: E402

FLASH_ENV = (
    "MODEL_SLUG=flash\nMODEL_NAME=qwen3.8-flash\nVLLM_MAX_MODEL_LEN=131072\n"
    "LLM_THINKING_MODE=effort_low\nLLM_REASONING_EFFORT=medium\nLLM_THINKING_BUDGET=4096\n"
    "SAMPLING_DEFAULT='{\"temperature\": 0.7}'\n"
)


def test_default_mapping_is_the_active_backbone():
    roles = resolve_roles({}, profiles_dir="/nonexistent")
    assert set(roles) == set(ROLES)
    for p in roles.values():
        assert p.is_default
        assert (p.url, p.model, p.headers) == (database.VLLM_URL, database.VLLM_MODEL_NAME,
                                               database.LLM_HEADERS)
        assert p.thinking_off() == database.thinking_off_fields()
        assert p.effort() == database.reasoning_effort_fields()
        assert p.budget(1000) == database.thinking_budget_fields(max_tokens=1000)
    assert llm_for(None).is_default
    assert resolve_roles({"MUNIN_ROLE_WORKER": "default"}, "/x")["worker"].is_default


def test_a_role_on_another_profile(tmp_path):
    (tmp_path / "flash.env").write_text(FLASH_ENV)
    roles = resolve_roles({"MUNIN_ROLE_DR_LEAD": "flash@http://gpu1:8003/",
                           "MUNIN_ROLE_DR_LEAD_API_KEY": "k"}, profiles_dir=str(tmp_path))
    p = roles["dr_lead"]
    assert (p.slug, p.url, p.model, p.window) == ("flash", "http://gpu1:8003", "qwen3.8-flash", 131072)
    assert p.headers == {"Authorization": "Bearer k"}
    assert p.thinking_off() == database.thinking_off_fields(mode="effort_low")
    assert p.budget(100_000) == database.thinking_budget_fields(budget=4096, max_tokens=100_000)
    assert p.sampling["default"] == {"temperature": 0.7}
    assert roles["worker"].is_default and roles["orchestrator"].is_default


@pytest.mark.parametrize("env, msg", [
    ({"MUNIN_ROLE_LEADER": "flash@http://x"}, "unknown role variable"),
    ({"MUNIN_ROLE_WORKER": "flash"}, "expected <slug>@<base_url>"),
    ({"MUNIN_ROLE_WORKER": "missing@http://x"}, "no model profile"),
])
def test_misconfiguration_fails_at_resolve(tmp_path, env, msg):
    with pytest.raises(ValueError, match=msg):
        resolve_roles(env, profiles_dir=str(tmp_path))


def test_unknown_role_name_is_a_programming_error():
    with pytest.raises(ValueError, match="unknown role"):
        llm_for("planner")
    with pytest.raises(ValueError, match="MODEL_NAME"):
        profile_from("x", "http://x", {})


# -- fallback -----------------------------------------------------------------

FLASH = Profile(slug="flash", url="http://flash:1", model="qwen3.8-flash")


class _Client:
    """httpx.AsyncClient with a MockTransport that records (host, model)."""
    real = httpx.AsyncClient

    def __init__(self, handler):
        self.handler = handler

    def __call__(self, **kw):
        kw.pop("transport", None)
        return self.real(transport=httpx.MockTransport(self.handler), **kw)


def _handler(seen, down_host="flash"):
    def h(request):
        body = json.loads(request.content)
        seen.append((request.url.host, body["model"]))
        if request.url.host == down_host:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}],
                                         "model": body["model"]})
    return h


@pytest.fixture
def flash_worker(monkeypatch):
    monkeypatch.setitem(llm_roles._ROLES, "worker", FLASH)

    async def no_sleep(*a, **k):
        return None
    monkeypatch.setattr(vllm_client, "_sleep_with_event", no_sleep)
    seen: list = []
    return seen


def test_post_chat_falls_back_to_the_default_backbone(monkeypatch, flash_worker):
    monkeypatch.setattr(httpx, "AsyncClient", _Client(_handler(flash_worker)))
    r = asyncio.run(llm_roles.post_chat("worker", {"model": "x", "messages": []}, timeout=5))
    assert r.status_code == 200
    default = llm_for(None)
    assert flash_worker == [("flash", "qwen3.8-flash"),
                            (httpx.URL(default.url).host, default.model)]


def test_post_chat_on_the_default_mapping_is_one_request(monkeypatch, flash_worker):
    monkeypatch.setattr(httpx, "AsyncClient", _Client(_handler(flash_worker, down_host="none")))
    asyncio.run(llm_roles.post_chat("repair", {"model": "x"}, timeout=5))
    assert len(flash_worker) == 1


def test_vllm_post_json_falls_back_after_retries(monkeypatch, flash_worker):
    monkeypatch.setattr(httpx, "AsyncClient", _Client(_handler(flash_worker)))
    data = asyncio.run(vllm_client.vllm_post_json({"model": "x", "messages": []},
                                                  foreground=False, role="worker"))
    assert data["model"] == llm_for(None).model
    flash_calls = [s for s in flash_worker if s[0] == "flash"]
    assert len(flash_calls) == vllm_client.MAX_ATTEMPTS_BACKGROUND
    assert flash_worker[-1][1] == llm_for(None).model


def test_vllm_post_json_without_a_role_sends_the_body_untouched(monkeypatch, flash_worker):
    monkeypatch.setattr(httpx, "AsyncClient", _Client(_handler(flash_worker, down_host="none")))
    asyncio.run(vllm_client.vllm_post_json({"model": "as-given", "messages": []}))
    assert flash_worker[0][1] == "as-given"


def test_vllm_post_stream_falls_back_before_the_first_line(monkeypatch, flash_worker):
    def h(request):
        body = json.loads(request.content)
        flash_worker.append((request.url.host, body["model"]))
        if request.url.host == "flash":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, text='data: {"x": 1}\n\ndata: [DONE]\n\n')
    monkeypatch.setattr(httpx, "AsyncClient", _Client(h))

    async def run():
        async with vllm_client.vllm_post_stream({"model": "x", "messages": []},
                                                role="worker") as lines:
            return [ln async for ln in lines if ln]
    assert asyncio.run(run()) == ['data: {"x": 1}', "data: [DONE]"]
    assert flash_worker[-1][1] == llm_for(None).model
