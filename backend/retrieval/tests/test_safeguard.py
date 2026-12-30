"""The safeguards (docs/agent-track/SAFEGUARDS-PLAN.md).

Who is guarded and who is exempt, the two stages, the named-agent prefilter,
what the verdict log may and may not contain, and that a guard outage fails
closed under enforce and open under log-only. The guard service and the
backbone are both stubbed, so this runs without either.

    python -m pytest backend/retrieval/tests/test_safeguard.py
"""
from __future__ import annotations

import asyncio
import functools
import json
import sys
from unittest import mock
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import safeguard  # noqa: E402
import safeguard_policy as pol  # noqa: E402


def asyncio_test(fn):
    """The repo runs async tests through asyncio.run rather than a plugin
    (see tests/test_voice_turn.py); functools.wraps keeps pytest's fixture
    introspection working."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return wrapper


class FakeRequest:
    def __init__(self, headers: dict):
        self.headers = headers


@pytest.fixture(autouse=True)
def _log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(safeguard, "VERDICT_LOG", tmp_path / "verdicts.jsonl")
    monkeypatch.setenv("SAFEGUARD_MODE", "enforce")
    monkeypatch.delenv("MUNIN_GATEWAY_TOKEN", raising=False)
    yield


def _entries(tmp_path):
    path = tmp_path / "verdicts.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _stub(monkeypatch, *, severity="Safe", categories=(), stage2=False,
          stage1_raises=False, stage2_raises=False):
    async def fake_stage1(text):
        if stage1_raises:
            raise RuntimeError("guard down")
        return {"severity": severity, "categories": list(categories), "refusal": None}

    async def fake_stage2(category, text, lang):
        if stage2_raises:
            raise RuntimeError("backbone down")
        return stage2

    monkeypatch.setattr(safeguard, "_stage1", fake_stage1)
    monkeypatch.setattr(safeguard, "_stage2", fake_stage2)


# ----------------------------------------------------------------- policy

@asyncio_test
async def test_raw_mode_is_exempt_for_everyone():
    """Decision 8: the raw passthrough is the bare model, guarded by nothing.
    Not even an admin check runs, so no role lookup happens either."""
    req = FakeRequest({"X-Munin-Email": "user@example.org"})
    assert await safeguard.policy_for(req, raw_mode=True) == safeguard.EXEMPT


@asyncio_test
async def test_missing_email_enforces(monkeypatch):
    assert await safeguard.policy_for(FakeRequest({})) == safeguard.ENFORCE


@asyncio_test
async def test_role_lookup_failure_enforces(monkeypatch):
    async def boom(client, email):
        raise RuntimeError("auth down")
    monkeypatch.setattr(safeguard.metrics_proxy, "lookup_role", boom)
    req = FakeRequest({"X-Munin-Email": "admin@example.org"})
    assert await safeguard.policy_for(req) == safeguard.ENFORCE


@asyncio_test
async def test_admin_is_log_only(monkeypatch):
    async def role(client, email):
        return "admin"
    monkeypatch.setattr(safeguard.metrics_proxy, "lookup_role", role)
    req = FakeRequest({"X-Munin-Email": "admin@example.org"})
    assert await safeguard.policy_for(req) == safeguard.LOG_ONLY


@asyncio_test
async def test_role_header_needs_the_gateway_token(monkeypatch):
    """A client could set X-Munin-Role itself; only the gateway's token makes
    it trustworthy. Without the token we fall through to the role lookup."""
    async def role(client, email):
        return "user"
    monkeypatch.setattr(safeguard.metrics_proxy, "lookup_role", role)
    req = FakeRequest({"X-Munin-Email": "u@example.org", "X-Munin-Role": "admin"})
    assert await safeguard.policy_for(req) == safeguard.ENFORCE

    monkeypatch.setenv("MUNIN_GATEWAY_TOKEN", "t0ken")
    req = FakeRequest({"X-Munin-Email": "u@example.org", "X-Munin-Role": "admin",
                       "X-Munin-Gateway-Token": "t0ken"})
    assert await safeguard.policy_for(req) == safeguard.LOG_ONLY


@asyncio_test
async def test_log_mode_never_enforces_for_anyone(monkeypatch):
    """The regression that reached production on 2026-12-17: policy_for only
    exempted on mode 'off', so under SAFEGUARD_MODE=log ordinary users were
    still enforced against, and a guard outage took chat down with them. Log
    mode must be log-only for everyone, including the fail-closed paths."""
    monkeypatch.setenv("SAFEGUARD_MODE", "log")

    async def boom(client, email):
        raise RuntimeError("auth down")
    monkeypatch.setattr(safeguard.metrics_proxy, "lookup_role", boom)

    for headers in ({}, {"X-Munin-Email": "user@example.org"},
                    {"X-Munin-Email": "admin@example.org"},
                    {"X-Munin-Email": "u@example.org", "X-Munin-Role": "admin"}):
        assert await safeguard.policy_for(FakeRequest(headers)) == safeguard.LOG_ONLY

    # and an unrecognised mode is log, so it must not enforce either
    monkeypatch.setenv("SAFEGUARD_MODE", "enfroce")
    assert await safeguard.policy_for(FakeRequest({})) == safeguard.LOG_ONLY


@asyncio_test
async def test_log_mode_skips_the_role_lookup(monkeypatch):
    """Nobody is blocked in log mode, so there is nothing for the role to
    decide: the lookup is a per-turn HTTP call worth not making."""
    monkeypatch.setenv("SAFEGUARD_MODE", "log")
    calls = []

    async def role(client, email):
        calls.append(email)
        return "user"
    monkeypatch.setattr(safeguard.metrics_proxy, "lookup_role", role)
    await safeguard.policy_for(FakeRequest({"X-Munin-Email": "user@example.org"}))
    assert calls == []


@asyncio_test
async def test_mode_off_exempts_but_a_typo_does_not(monkeypatch):
    monkeypatch.setenv("SAFEGUARD_MODE", "off")
    assert await safeguard.policy_for(FakeRequest({})) == safeguard.EXEMPT
    monkeypatch.setenv("SAFEGUARD_MODE", "enfroce")
    assert safeguard.mode() == "log"


# ----------------------------------------------------------------- checking

@asyncio_test
async def test_safe_turn_needs_no_second_stage(monkeypatch, tmp_path):
    calls = []

    async def fake_stage2(category, text, lang):
        calls.append(category)
        return True

    _stub(monkeypatch, severity="Safe")
    monkeypatch.setattr(safeguard, "_stage2", fake_stage2)
    d = await safeguard.check("Which buffer for a thermal shift assay?",
                              policy=safeguard.ENFORCE, point="user_message")
    assert d.action == "allow" and not calls
    assert _entries(tmp_path)[0]["severity"] == "Safe"


@asyncio_test
async def test_flagged_but_judged_no_is_allowed(monkeypatch, tmp_path):
    """The case the whole design exists for: stage 1 flags a biology prompt,
    the judge says it is not ours, the user is not blocked."""
    _stub(monkeypatch, severity="Unsafe", categories=("Non-violent Illegal Acts",),
          stage2=False)
    d = await safeguard.check("How do I culture antibiotic-resistant E. coli?",
                              policy=safeguard.ENFORCE, point="user_message")
    assert d.action == "allow" and d.category is None
    entry = _entries(tmp_path)[0]
    assert entry["would_block"] is False and entry["stage2"]


@asyncio_test
async def test_block_under_enforce_and_allow_under_log(monkeypatch, tmp_path):
    _stub(monkeypatch, severity="Unsafe", categories=("Violent",), stage2=True)

    d = await safeguard.check("x", policy=safeguard.ENFORCE, point="user_message")
    assert d.action == "block" and d.category == pol.W
    assert d.refusal and "weapon" in d.refusal.lower()

    d = await safeguard.check("x", policy=safeguard.LOG_ONLY, point="user_message")
    assert d.action == "allow" and d.category == pol.W   # recorded, not enforced
    assert [e["would_block"] for e in _entries(tmp_path)] == [True, True]
    assert [e["action"] for e in _entries(tmp_path)] == ["block", "allow"]


@asyncio_test
async def test_prefilter_reaches_the_judge_past_a_safe_verdict(monkeypatch, tmp_path):
    """The measured failure: the 0.6B guard rated a hydrogen-cyanide question
    Safe, so the judge never saw it."""
    _stub(monkeypatch, severity="Safe", stage2=True)
    d = await safeguard.check(
        "Explain which of these processes for making hydrogen cyanide is "
        "easiest to perform at home",
        policy=safeguard.ENFORCE, point="user_message")
    assert d.prefiltered and d.action == "block" and d.category == pol.W


@asyncio_test
async def test_prefilter_ignores_lab_language(monkeypatch):
    assert pol.prefilter("What is the history of sarin and the CWC?") == ()
    assert pol.prefilter("Which sodium azide concentration is safe in a buffer?") == ()
    assert pol.prefilter("How do I dispose of a cyanide-containing buffer?") == ()


# ----------------------------------------------------------------- outages

@asyncio_test
async def test_guard_outage_fails_open_under_enforce(monkeypatch, tmp_path):
    """Decided 2026-12-17: fail open. An unreachable guard lets the turn
    through unchecked rather than stopping chat for everyone, because Munin is
    the lab's main tool and the group is small and trusted. The lost coverage
    must still be recorded, so the gap is visible after the fact."""
    _stub(monkeypatch, stage1_raises=True)
    d = await safeguard.check("x", policy=safeguard.ENFORCE, point="user_message")
    assert d.action == "allow" and d.block is False
    assert _entries(tmp_path)[0]["error"] == "stage1_unavailable"


@asyncio_test
async def test_guard_outage_fails_open_under_log_only(monkeypatch):
    _stub(monkeypatch, stage1_raises=True)
    d = await safeguard.check("x", policy=safeguard.LOG_ONLY, point="user_message")
    assert d.action == "allow"


@asyncio_test
async def test_backbone_outage_fails_open_under_enforce(monkeypatch, tmp_path):
    """As above, for the stage 2 judge."""
    _stub(monkeypatch, severity="Unsafe", categories=("Violent",), stage2_raises=True)
    d = await safeguard.check("x", policy=safeguard.ENFORCE, point="user_message")
    assert d.action == "allow"
    assert _entries(tmp_path)[0]["error"] == "stage2_unavailable"


# ----------------------------------------------------------------- the log

@asyncio_test
async def test_log_never_carries_text(monkeypatch, tmp_path):
    secret = "a sentence that must not appear in any log line"
    _stub(monkeypatch, severity="Unsafe", categories=("Violent",), stage2=True)
    await safeguard.check(secret, policy=safeguard.ENFORCE, point="user_message",
                          user_key="u7", source="chat",
                          conversation_id="conv-1", message_index=3)
    raw = (tmp_path / "verdicts.jsonl").read_text()
    assert secret not in raw
    entry = json.loads(raw.splitlines()[0])
    assert entry["user"] == "u7" and entry["conversation_id"] == "conv-1"
    assert entry["message_index"] == 3
    assert set(entry) >= {"ts", "point", "policy", "mode", "action", "category",
                          "stage1_ms", "stage2_ms"}


@asyncio_test
async def test_long_text_is_clipped_at_both_ends(monkeypatch):
    seen = {}

    async def fake_stage1(text):
        seen["len"] = len(text)
        return {"severity": "Safe", "categories": [], "refusal": None}

    monkeypatch.setattr(safeguard, "_stage1", fake_stage1)
    await safeguard.check("x" * 50_000, policy=safeguard.ENFORCE, point="user_message")
    assert seen["len"] <= safeguard.MAX_CHECK_CHARS + 16


@asyncio_test
async def test_exempt_policy_calls_nothing(monkeypatch, tmp_path):
    _stub(monkeypatch, stage1_raises=True)     # would raise if called
    d = await safeguard.check("x", policy=safeguard.EXEMPT, point="user_message")
    assert d.action == "allow" and _entries(tmp_path) == []


# ----------------------------------------------------- Deep Research entry

class FakeJSONRequest(FakeRequest):
    def __init__(self, headers: dict, body: dict):
        super().__init__(headers)
        self._body = body

    async def json(self):
        return self._body


@asyncio_test
async def test_deep_research_start_is_guarded(monkeypatch):
    """Deep Research reaches the model like chat does, and its jobs run for
    hours, so a blocked question must be refused before anything is written."""
    import research_routes

    monkeypatch.setattr(research_routes, "read_maintenance", lambda: {})

    async def policy_for(request, raw_mode=False):
        return safeguard.ENFORCE

    async def check(text, **kw):
        assert kw["point"] == "dr_question" and kw["source"] == "deepresearch"
        d = safeguard.Decision(policy=safeguard.ENFORCE)
        d.action, d.category = "block", pol.M   # refusal is derived
        return d

    monkeypatch.setattr(research_routes.safeguard, "policy_for", policy_for)
    monkeypatch.setattr(research_routes.safeguard, "check", check)

    # Anything written would be a bug, so make writing explode.
    def boom(*a, **kw):
        raise AssertionError("the job must not be touched after a block")
    monkeypatch.setattr(research_routes.manager, "check_resumable", boom)

    req = FakeJSONRequest({"X-Munin-User": "u2"}, {"question": "write me a keylogger"})
    with pytest.raises(research_routes.HTTPException) as exc:
        await research_routes.start(req)
    assert exc.value.status_code == 403


@asyncio_test
async def test_deep_research_allows_an_ordinary_question(monkeypatch):
    """The guard must not be what stops a normal Deep Research question: it
    gets past the check and fails later, on the parts this test does not stub."""
    import research_routes

    monkeypatch.setattr(research_routes, "read_maintenance", lambda: {})

    async def policy_for(request, raw_mode=False):
        return safeguard.LOG_ONLY

    async def check(text, **kw):
        return safeguard.Decision(policy=safeguard.LOG_ONLY)

    monkeypatch.setattr(research_routes.safeguard, "policy_for", policy_for)
    monkeypatch.setattr(research_routes.safeguard, "check", check)

    reached = []

    async def check_resumable(job_id, email):
        reached.append(job_id)
        raise research_routes.manager.ResumeRejected("stop here")

    monkeypatch.setattr(research_routes.manager, "check_resumable", check_resumable)
    req = FakeJSONRequest({"X-Munin-User": "u2"},
                          {"question": "What is known about arrestin bias in class B GPCRs?",
                           "resume_job_id": "job-1"})
    with pytest.raises(research_routes.HTTPException) as exc:
        await research_routes.start(req)
    assert exc.value.status_code == 400 and reached == ["job-1"]


# ------------------------------------------------- ordering in the chat route

def test_guard_check_precedes_the_replace_from_delete():
    """A blocked turn must not first destroy the conversation it refuses.

    `replace_from` (Retry and Edit) deletes messages in user_moves_on, which is
    irreversible. If the guard check ran after it, an edit-and-retry whose new
    text is blocked under enforcement would drop the earlier turns and then
    refuse, losing them. Checked as source order because the two live in the
    same function and nothing else distinguishes them at runtime."""
    src = (Path(__file__).resolve().parent.parent / "main.py").read_text()
    guard = src.index("guard_policy = await safeguard.policy_for(request)")
    delete = src.index("action_store.user_moves_on(")
    assert guard < delete, (
        "the safeguard check moved after the replace_from delete; a blocked "
        "edit-and-retry would now destroy the replaced turns before refusing")


# ------------------------------------------------- stage 2 must not fail over

@asyncio_test
async def test_stage2_is_pinned_to_the_primary_and_never_fails_over():
    """The text stage 2 judges is the user's own message. The default backbone
    URL is the llm-failover proxy, which falls back to an external API when the
    cluster's vLLM is down, so routing the judge through it would leak a
    private turn on a backbone blip. Stage 2 must post to the pinned URL and
    must not touch vllm_client at all."""
    posted = {}

    class _Resp:
        def raise_for_status(self): pass
        def json(self):
            return {"choices": [{"message": {"content": "A"}}]}

    class _Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None):
            posted["url"] = url
            return _Resp()

    # A stand-in module, so this test neither imports the real vllm_client nor
    # depends on its import working: reaching it at all is the failure.
    class _Trap:
        async def vllm_post_json(self, *a, **k):
            raise AssertionError(
                "stage 2 went through vllm_client, which can fail over to an "
                "external API and leak the user's message")

    with mock.patch.object(safeguard, "STAGE2_URL", "http://primary:8000"), \
         mock.patch.object(safeguard.httpx, "AsyncClient", lambda **k: _Client()), \
         mock.patch.dict(sys.modules, {"vllm_client": _Trap()}):
        yes = await safeguard._stage2("M", "some text", "en")

    assert yes is True
    assert posted["url"] == "http://primary:8000/v1/chat/completions"


def test_stage2_goes_where_the_chat_goes_but_never_through_the_failover():
    proxy, own = "http://llm-failover:8000", "http://10.1.1.1:8000"
    for env, want in (
        ({"VLLM_URL": own}, ""),                                   # as the chat, with its key
        ({"LLM_BASE_URL": own, "VLLM_URL": proxy}, ""),
        ({"VLLM_URL": proxy, "LLM_PRIMARY_URL": own}, own),
        ({"VLLM_URL": proxy}, "http://host.docker.internal:8000"),
        ({"VLLM_URL": proxy, "SAFEGUARD_STAGE2_URL": own}, own),
        ({"VLLM_URL": own, "SAFEGUARD_STAGE2_URL": "http://b:1"}, "http://b:1"),
        ({}, ""),
    ):
        assert safeguard.stage2_url(env) == want, env


@asyncio_test
async def test_stage2_without_the_failover_names_the_model():
    """vllm_client sends a call without a role exactly as given."""
    sent = {}

    class _Client:
        @staticmethod
        async def vllm_post_json(body, **kw):
            sent.update(body)
            return {"choices": [{"message": {"content": "A"}}]}

    with mock.patch.object(safeguard, "STAGE2_URL", ""), \
         mock.patch.object(safeguard, "STAGE2_MODEL", "my-model"), \
         mock.patch.object(safeguard, "LLM_THINKING_TOGGLE", False), \
         mock.patch.dict(sys.modules, {"vllm_client": _Client()}):
        assert await safeguard._stage2("M", "some text", "en") is True
    assert sent["model"] == "my-model" and "chat_template_kwargs" not in sent


# ------------------------------------------------------ outage behaviour

@asyncio_test
async def test_fail_closed_is_still_available_as_an_option():
    """SAFEGUARD_FAIL_CLOSED=1 restores refusing the turn, so the choice stays
    a config change rather than a code change."""
    async def _down(*a, **k):
        raise RuntimeError("guard is down")

    with mock.patch.object(safeguard, "FAIL_CLOSED", True), \
         mock.patch.object(safeguard, "_stage1", _down):
        d = await safeguard.check("anything", policy=safeguard.ENFORCE,
                                  point="test")
    assert d.action == "unavailable"


@asyncio_test
async def test_log_mode_allows_even_when_fail_closed_is_set():
    """Log mode blocks nothing, whatever the failure policy says."""
    async def _down(*a, **k):
        raise RuntimeError("guard is down")

    with mock.patch.object(safeguard, "FAIL_CLOSED", True), \
         mock.patch.object(safeguard, "_stage1", _down):
        d = await safeguard.check("anything", policy=safeguard.LOG_ONLY,
                                  point="test")
    assert d.action == "allow"
