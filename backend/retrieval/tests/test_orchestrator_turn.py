"""The main loop's model chosen per routed profile (Phase 3.4c).

- With no mapping the main loop builds its requests exactly as before: no
  shape is passed and the body carries the default's sampling, effort and
  budget.
- A turn mapped to another model gets that model's sampling, effort and
  budget key, and the default's on a fallback; once a call falls back, the
  rest of the turn stays on the default.
- MUNIN_ROLE_ORCHESTRATOR_PERSONAS scopes the mapping; _DECIDES is separate.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import chat_service  # noqa: E402
import database  # noqa: E402
import llm_roles  # noqa: E402
import vllm_client  # noqa: E402
from llm_roles import TurnModel, current_turn_model, llm_for, profile_from  # noqa: E402
from model_facts import parse_env_file  # noqa: E402

ROLE_ENV = Path(__file__).resolve().parents[2] / "config" / "roles" / "qwen3.8-flash-next.env"
FLASH = profile_from("qwen3.8-flash-next", "http://flash:1", parse_env_file(str(ROLE_ENV)))
PERSONA = {"id": "research", "params": {"sampling_class": "default",
                                        "chat_template_kwargs": {"keep": 1}}}


@pytest.fixture(autouse=True)
def fresh_guard(monkeypatch):
    """No breaker or gate state carried between tests."""
    monkeypatch.setattr(llm_roles, "_down_until", {})
    monkeypatch.setattr(vllm_client, "_gates", {})


@pytest.fixture(autouse=True)
def thinking_toggle(monkeypatch):
    """Effort and budget fields are gated by LLM_THINKING_TOGGLE; on, as in production."""
    monkeypatch.setattr(database, "LLM_THINKING_TOGGLE", True)
    monkeypatch.setattr(database, "LLM_REASONING_EFFORT", "medium")
    monkeypatch.setattr(database, "LLM_THINKING_BUDGET", 8192)


def _bind(tm):
    """Run with ``tm`` bound as the turn's model, in a fresh context."""
    def run(fn):
        ctx = contextvars.copy_context()
        return ctx.run(lambda: (current_turn_model.set(tm), fn())[1])
    return run


def _capture_stream(monkeypatch):
    seen = []

    @asynccontextmanager
    async def fake(body, **kw):
        seen.append((json.loads(json.dumps(body)), kw))

        async def it():
            yield 'data: {"choices": [{"delta": {"content": "ok"}}]}'
            yield "data: [DONE]"
        yield it()
    monkeypatch.setattr(chat_service, "vllm_post_stream", fake)
    return seen


def _one_call(sampling):
    async def run():
        async for _ in chat_service._stream_vllm_once(
                [{"role": "user", "content": "hi"}], sampling, enable_tools=False):
            pass
    asyncio.run(run())


# -- default: as before -----------------------------------------------------------

@pytest.mark.parametrize("tm", [None, TurnModel(profile=llm_for(None))])
def test_a_default_turn_builds_the_body_as_before(monkeypatch, tm):
    seen = _capture_stream(monkeypatch)
    sampling = {"temperature": 0.6, "top_p": 0.95, "max_tokens": 4000}
    _bind(tm)(lambda: _one_call(sampling))
    body, kw = seen[0]
    assert kw.get("shape") is None and kw["role"] == "orchestrator"
    assert body["temperature"] == 0.6 and body["top_p"] == 0.95
    assert body["chat_template_kwargs"] == {"reasoning_effort": "medium"}
    assert body["thinking_token_budget"] == min(8192, body["max_tokens"] // 2)
    assert "reasoning_budget_tokens" not in body


def test_no_shape_without_a_mapped_turn():
    assert chat_service._orch_shape(thinking=True) is None
    tm = TurnModel(profile=llm_for(None))
    assert _bind(tm)(lambda: chat_service._orch_shape(thinking=True)) is None


# -- mapped: per model --------------------------------------------------------------

def _bodies_for(shape, base):
    flash = vllm_client._addressed(base, FLASH, "orchestrator", shape)
    default = vllm_client._addressed(base, llm_for(None), "orchestrator", shape)
    return flash, default


def test_a_mapped_turn_sends_each_model_its_own_fields(monkeypatch):
    seen = _capture_stream(monkeypatch)
    tm = TurnModel(profile=FLASH, persona=PERSONA, mapped=True)
    sampling = {"temperature": 0.6, "max_tokens": 4000}
    _bind(tm)(lambda: _one_call(sampling))
    base, kw = seen[0]
    shape = kw["shape"]
    assert shape is not None
    assert "temperature" not in base and "thinking_token_budget" not in base
    assert base["max_tokens"] <= 4000              # the persona's cap stays in the body
    flash, default = _bodies_for(shape, base)
    assert flash["model"] == FLASH.model and flash["temperature"] == 1.0
    assert flash["reasoning_budget_tokens"] == min(8192, base["max_tokens"] // 2)
    assert "thinking_token_budget" not in flash
    assert flash["chat_template_kwargs"]["reasoning_effort"] == "medium"
    # the fallback body is the default's, as a default turn would send it
    assert default["model"] == llm_for(None).model
    for k, v in llm_for(None).budget(base["max_tokens"]).items():
        assert k == "thinking_token_budget" and default[k] == v
    assert "reasoning_budget_tokens" not in default


def test_a_persona_passthrough_key_survives_the_merge():
    out = vllm_client._merge({"chat_template_kwargs": {"keep": 1}},
                             {"chat_template_kwargs": {"reasoning_effort": "medium"}})
    assert out["chat_template_kwargs"] == {"keep": 1, "reasoning_effort": "medium"}


def test_forced_helpers_think_off_on_the_mapped_model_only():
    tm = TurnModel(profile=FLASH, persona=PERSONA, mapped=True)
    shape = _bind(tm)(lambda: chat_service._orch_shape(thinking=False))
    flash, default = _bodies_for(shape, {"messages": [], "max_tokens": 2048})
    assert flash["chat_template_kwargs"]["enable_thinking"] is False
    assert "reasoning_budget_tokens" not in flash
    assert "enable_thinking" not in (default.get("chat_template_kwargs") or {})
    assert "thinking_token_budget" not in default


def test_wrap_up_keeps_its_frequency_penalty():
    tm = TurnModel(profile=FLASH, persona=PERSONA, mapped=True)
    shape = _bind(tm)(lambda: chat_service._orch_shape(
        thinking=True, extra={"frequency_penalty": 0.5}))
    flash, default = _bodies_for(shape, {"max_tokens": 1000})
    assert flash["frequency_penalty"] == default["frequency_penalty"] == 0.5


# -- sticky fallback ---------------------------------------------------------------

class _Client:
    real = httpx.AsyncClient

    def __init__(self, handler):
        self.handler = handler

    def __call__(self, **kw):
        kw.pop("transport", None)
        return self.real(transport=httpx.MockTransport(self.handler), **kw)


def test_a_fallback_keeps_the_rest_of_the_turn_on_the_default(monkeypatch):
    async def instant(*a, **k):
        return None
    monkeypatch.setattr(vllm_client, "_sleep_with_event", instant)
    hosts = []

    def h(request):
        hosts.append(request.url.host)
        if request.url.host == "flash":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    monkeypatch.setattr(httpx, "AsyncClient", _Client(h))
    tm = TurnModel(profile=FLASH, persona=PERSONA, mapped=True)

    def two_calls():
        for _ in range(2):
            asyncio.run(vllm_client.vllm_post_json({"messages": []}, role="orchestrator"))
    _bind(tm)(two_calls)
    default_host = httpx.URL(llm_for(None).url).host
    assert hosts.count("flash") == llm_roles.orchestrator_config().attempts   # first call only
    assert hosts[-2:] == [default_host, default_host]
    assert tm.downgraded and tm.fallbacks == 1 and tm.calls == 2
    assert tm.summary()["slug"] == "default" and tm.profile.is_default


def test_workers_in_a_mapped_turn_are_unaffected():
    tm = TurnModel(profile=FLASH, mapped=True)
    profs = _bind(tm)(lambda: vllm_client._profiles("worker"))
    assert profs == [llm_for("worker")] if llm_for("worker").is_default else True
    assert _bind(tm)(lambda: vllm_client._profiles("orchestrator"))[0] is FLASH


def test_two_turns_keep_separate_holders():
    a = TurnModel(profile=FLASH, mapped=True)
    b = TurnModel(profile=llm_for(None))

    async def turn(tm, out):
        current_turn_model.set(tm)
        await asyncio.sleep(0)
        out.append(vllm_client._profiles("orchestrator")[0])

    async def both():
        out_a, out_b = [], []
        await asyncio.gather(turn(a, out_a), turn(b, out_b))
        return out_a[0], out_b[0]
    pa, pb = asyncio.run(both())
    assert pa is FLASH and pb.is_default


# -- configuration -------------------------------------------------------------------

def test_orchestrator_scope(monkeypatch):
    monkeypatch.setitem(llm_roles._ROLES, "orchestrator", FLASH)
    monkeypatch.setattr(llm_roles, "_ORCH", llm_roles.OrchestratorConfig())
    assert llm_roles.orchestrator_for("code").profile is FLASH          # unset = every profile
    monkeypatch.setattr(llm_roles, "_ORCH", llm_roles.resolve_orchestrator(
        {"MUNIN_ROLE_ORCHESTRATOR_PERSONAS": "research, chat",
         "MUNIN_ROLE_ORCHESTRATOR_DECIDES": "model"}))
    tm = llm_roles.orchestrator_for("research")
    assert tm.profile is FLASH and tm.mapped and tm.decides == "model"
    tm = llm_roles.orchestrator_for("code")
    assert tm.profile.is_default and not tm.mapped and tm.decides == "model"


def test_decides_without_a_mapping_is_a_valid_control(monkeypatch):
    monkeypatch.setattr(llm_roles, "_ORCH", llm_roles.resolve_orchestrator(
        {"MUNIN_ROLE_ORCHESTRATOR_DECIDES": "model"}))
    tm = llm_roles.orchestrator_for("chat")
    assert tm.profile.is_default == llm_for("orchestrator").is_default and tm.decides == "model"


@pytest.mark.parametrize("env, msg", [
    ({"MUNIN_ROLE_ORCHESTRATOR_DECIDES": "both"}, "DECIDES"),
])
def test_bad_orchestrator_settings_fail(env, msg):
    with pytest.raises(ValueError, match=msg):
        llm_roles.resolve_orchestrator(env)


@pytest.mark.parametrize("var", [
    "MUNIN_ROLE_DR_LEAD_PERSONAS", "MUNIN_ROLE_WORKER_DECIDES", "MUNIN_ROLE_ORCHESTRATOR_COLOR",
    "MUNIN_ROLE_LEADER_API_KEY",
])
def test_orchestrator_only_settings_and_unknown_suffixes_fail(tmp_path, var):
    with pytest.raises(ValueError, match="unknown role variable"):
        llm_roles.resolve_roles({var: "x"}, profiles_dir=str(tmp_path), roles_dir=str(tmp_path))


def test_orchestrator_settings_and_role_keys_are_accepted(tmp_path):
    env = {"MUNIN_ROLE_ORCHESTRATOR_PERSONAS": "chat", "MUNIN_ROLE_ORCHESTRATOR_TTFT_S": "60",
           "MUNIN_ROLE_WORKER_API_KEY": "k"}
    llm_roles.resolve_roles(env, profiles_dir=str(tmp_path), roles_dir=str(tmp_path))


def test_the_window_is_the_smaller_of_default_and_orchestrator(monkeypatch):
    small = profile_from("s", "http://s:1", {"MODEL_NAME": "s", "VLLM_MAX_MODEL_LEN": "32768"})
    monkeypatch.setitem(llm_roles._ROLES, "orchestrator", small)
    assert llm_roles.main_loop_window() == 32768
    monkeypatch.setitem(llm_roles._ROLES, "orchestrator", llm_for(None))
    assert llm_roles.main_loop_window() == llm_for(None).window


def test_public_roles_has_no_urls(monkeypatch):
    monkeypatch.setitem(llm_roles._ROLES, "orchestrator", FLASH)
    pub = llm_roles.public_roles()
    assert pub["orchestrator"]["model"] == FLASH.model and "decides" in pub["orchestrator"]
    assert "http" not in json.dumps(pub)


# -- image input follows the turn's model (found in the 3.4 eval, 2026-12-07) ----------

def test_a_text_only_orchestrator_turn_sends_no_images(monkeypatch):
    import vision
    monkeypatch.setenv("LLM_VISION", "1")                 # the backbone sees images
    text_only = llm_roles.profile_from("flash", "http://flash:1",
                                       {"MODEL_NAME": "qwen3.8-flash-next", "LLM_VISION": "0"})
    tm = llm_roles.TurnModel(profile=text_only, mapped=True)
    ctx = contextvars.copy_context()
    assert ctx.run(lambda: (llm_roles.current_turn_model.set(tm), vision.model_sees_images())[1]) is False
    tm.downgrade("busy")                                  # back on the backbone: images again
    assert ctx.run(vision.model_sees_images) is True
    assert vision.model_sees_images() is True             # no turn model: the backbone decides


def test_profile_vision_is_read_like_model_facts():
    def v(prof):
        return llm_roles.profile_from("x", "http://x", {"MODEL_NAME": "m", **prof}).vision
    assert v({}) is True
    assert v({"LLM_VISION": "0"}) is False
    assert v({"VLLM_EXTRA_ARGS": "--language-model-only"}) is False
    assert v({"LLM_VISION": "1", "VLLM_EXTRA_ARGS": "--language-model-only"}) is True
    assert llm_roles.llm_for(None).vision is None
