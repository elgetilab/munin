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


def test_the_role_profiles_path_is_not_a_stray_role_variable(tmp_path):
    roles = resolve_roles({"MUNIN_ROLE_PROFILES_PATH": str(tmp_path)}, profiles_dir=str(tmp_path))
    assert roles["orchestrator"].is_default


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


# -- role-only profiles and the budget field (Phase 3.4b) -----------------------

ROLE_ENV = Path(__file__).resolve().parents[2] / "config" / "roles" / "qwen3.8-flash-next.env"


def test_the_default_profile_still_sends_vllms_budget_key():
    p = llm_for(None)
    assert p.budget_field == "thinking_token_budget" and p.decode_tok_s == 0
    assert database.thinking_budget_fields(budget=100, enabled=True) == {"thinking_token_budget": 100}


def test_a_profile_with_basalts_budget_key():
    from model_facts import parse_env_file
    p = profile_from("qwen3.8-flash-next", "http://basalt:1", parse_env_file(str(ROLE_ENV)))
    assert (p.budget_field, p.thinking_budget, p.decode_tok_s, p.window) == (
        "reasoning_budget_tokens", 8192, 30.0, 65536)
    fields = database.thinking_budget_fields(budget=p.thinking_budget, enabled=True,
                                             max_tokens=2048, field=p.budget_field)
    assert fields == {"reasoning_budget_tokens": 1024}     # capped at half of max_tokens
    assert p.effort() in ({}, {"chat_template_kwargs": {"reasoning_effort": "medium"}})
    assert p.sampling["default"]["temperature"] == 1.0


@pytest.mark.parametrize("env, msg", [
    ({"LLM_THINKING_BUDGET_FIELD": "budget"}, "LLM_THINKING_BUDGET_FIELD"),
    ({"LLM_DECODE_TOK_S": "fast"}, "LLM_DECODE_TOK_S"),
    ({"LLM_DECODE_TOK_S": "-3"}, "LLM_DECODE_TOK_S"),
])
def test_bad_profile_values_fail_at_resolve(env, msg):
    with pytest.raises(ValueError, match=msg):
        profile_from("x", "http://x", {"MODEL_NAME": "m", **env})


def test_the_roles_directory_wins_over_the_models_directory(tmp_path):
    roles, models = tmp_path / "roles", tmp_path / "models"
    roles.mkdir()
    models.mkdir()
    (roles / "flash.env").write_text("MODEL_NAME=from-roles\n")
    (models / "flash.env").write_text("MODEL_NAME=from-models\n")
    (models / "only.env").write_text("MODEL_NAME=only-models\n")
    env = {"MUNIN_ROLE_ORCHESTRATOR": "flash@http://f:1", "MUNIN_ROLE_WORKER": "only@http://o:1"}
    got = resolve_roles(env, profiles_dir=str(models), roles_dir=str(roles))
    assert got["orchestrator"].model == "from-roles" and got["worker"].model == "only-models"
    with pytest.raises(ValueError, match="no model profile"):
        resolve_roles({"MUNIN_ROLE_WORKER": "none@http://x"}, profiles_dir=str(models),
                      roles_dir=str(roles))


def test_role_profiles_are_cited_but_never_a_backbone(tmp_path, monkeypatch):
    import model_facts
    roles, models = tmp_path / "roles", tmp_path / "models"
    roles.mkdir()
    models.mkdir()
    (roles / "qwen3.8-flash-next.env").write_text(ROLE_ENV.read_text())
    monkeypatch.setattr(model_facts, "ROLE_PROFILES_DIR", str(roles))
    monkeypatch.setattr(model_facts, "PROFILES_DIR", str(models))
    assert "qwen3.8-flash-next" in model_facts.catalog()
    # deploy.sh activates config/models/<slug>.env only
    deploy = (Path(__file__).resolve().parents[2] / "deploy.sh").read_text()
    assert "config/roles" not in deploy
