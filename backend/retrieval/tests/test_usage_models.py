"""Which model answered: the tally behind done.model, and Deep Research usage
on the job row (docs/DOCS-SYNC-AND-CREDIT-PLAN.md B1)."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import usage_tracker as ut  # noqa: E402


def test_tally_counts_answering_models():
    agg, tally = {}, {}
    t1, t2 = ut.current_usage_aggregator.set(agg), ut.current_model_tally.set(tally)
    try:
        ut.record_usage("main_turn", {"prompt_tokens": 10, "completion_tokens": 5}, "sage-a1.5")
        ut.record_usage("main_turn", {"prompt_tokens": 10, "completion_tokens": 5}, "sage-a1.5")
        ut.record_usage("wrap_up", {"prompt_tokens": 1, "completion_tokens": 1}, "claude-haiku-5-5")
        ut.record_usage("title", None, None)  # no usage, no model: ignored
    finally:
        ut.current_usage_aggregator.reset(t1)
        ut.current_model_tally.reset(t2)
    assert tally == {"sage-a1.5": 2, "claude-haiku-5-5": 1}
    assert ut.primary_model(tally) == "sage-a1.5"
    assert ut.primary_model({}) is None
    assert ut.aggregate_totals(agg)["total_tokens"] == 32


def test_unbound_tally_is_noop():
    ut.record_model("sage-a1.5")  # must not raise without a bound tally


def test_done_event_carries_model():
    src = (Path(__file__).resolve().parent.parent / "chat_service.py").read_text()
    assert '"model": primary_model(model_tally)' in src
    assert 'record_usage("main_turn", acc.usage, acc.model)' in src


def test_research_job_usage_roundtrip():
    tmp = tempfile.mkdtemp(prefix="munin-test-usage-")
    os.environ["CHATS_DB_PATH"] = os.path.join(tmp, "chats.db")
    try:
        import research_store
    except ImportError as e:  # aiosqlite missing outside the container
        import pytest
        pytest.skip(f"research_store unavailable: {e}")

    import chat_store

    async def run():
        try:
            await research_store.create_job("dr_" + "a" * 16, None, "u1", "q")
            await research_store.set_usage("dr_" + "a" * 16,
                                           {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
                                           {"sage-a1.5": 4}, "sage-a1.5")
            return await research_store.usage_for_user("u1", 0, 1e11), \
                await research_store.usage_for_user("u2", 0, 1e11)
        finally:
            await chat_store.close_db()  # aiosqlite's thread keeps the process alive

    mine, theirs = asyncio.run(run())
    assert theirs == []
    assert mine[0]["tokens_total"] == 10 and mine[0]["model"] == "sage-a1.5"


# -- what the prompt cache did (ADR 0009, B3) --------------------------------------

def _usage(prompt, cached=None):
    u = {"prompt_tokens": prompt, "completion_tokens": 10, "total_tokens": prompt + 10}
    return u if cached is None else {**u, "prompt_tokens_details": {"cached_tokens": cached}}


def _counted(model) -> dict:
    from metrics import prompt_cache_tokens_total
    return {(s.labels["call"], s.labels["state"]): s.value
            for m in prompt_cache_tokens_total.collect() for s in m.samples
            if s.name.endswith("_total") and s.labels["model"] == model}


def test_cache_figures_per_call_of_a_turn():
    agg: dict = {}
    token = ut.current_usage_aggregator.set(agg)
    try:
        ut.record_usage("summary", _usage(300), "m-turn")
        ut.record_usage("main_turn", _usage(1000, 0), "m-turn")          # said to be nothing
        ut.record_usage("main_turn", _usage(1500, 900), "m-turn")
        ut.record_usage("forced_required", _usage(1600, 1500), "m-turn")
        ut.record_usage("main_turn", _usage(2000), "m-turn")             # not said
        ut.record_usage("wrap_up", _usage(2100, 0), "m-turn")
    finally:
        ut.current_usage_aggregator.reset(token)
    assert _counted("m-turn") == {
        ("other", "unknown"): 300,
        ("first", "cached"): 0, ("first", "uncached"): 1000,
        ("later", "cached"): 2400, ("later", "uncached"): 700, ("later", "unknown"): 2000,
        ("wrap_up", "cached"): 0, ("wrap_up", "uncached"): 2100}
    assert (agg["main_turn"]["cached_tokens"], agg["main_turn"]["cached_of"]) == (900, 2500)
    assert "cached_tokens" not in agg["summary"]          # unknown, not zero
    # what the gateway counts for the quota is as before
    assert ut.aggregate_totals(agg) == {"prompt_tokens": 8500, "completion_tokens": 60, "total_tokens": 8560}


def test_odd_cache_figures_are_unknown():
    for details in (None, {}, [], {"cached_tokens": None}, {"cached_tokens": -1}, {"cached_tokens": "7"},
                    {"cached_tokens": True}):
        assert ut.cached_tokens({"prompt_tokens": 5, "prompt_tokens_details": details}) is None
    assert ut.cached_tokens({"prompt_tokens": 5}) is None


def _raw(stream: bool, payload: bytes) -> bytes:
    """One /v1 request through the proxy; what the client gets."""
    from unittest.mock import patch

    import httpx
    os.environ.setdefault("CHATS_DB_PATH", os.path.join(tempfile.mkdtemp(), "chats.db"))
    import main
    real = httpx.AsyncClient

    async def pieces():   # cut in the middle of a line, as the network does
        for i in range(0, len(payload), 1000):
            yield payload[i:i + 1000]
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=pieces()))

    async def go():
        with patch.object(httpx, "AsyncClient", lambda **kw: real(transport=transport)):
            resp = await main._raw_chat_proxy(
                None, {"messages": [{"role": "user", "content": "hi"}], "stream": stream}, "u1")
            return b"".join([c async for c in resp.body_iterator]) if stream else resp.body
    return asyncio.run(go())


def test_api_requests_are_counted_and_passed_on_unchanged():
    answer = json.dumps({"model": "m-json", "choices": [], "usage": _usage(500, 400)}).encode()
    assert _raw(False, answer) == answer
    assert _counted("m-json") == {("api", "cached"): 400, ("api", "uncached"): 100}

    def stream_of(usage):
        chunks = [{"model": "m-sse", "choices": [{"delta": {"content": "x" * 300}}], "usage": None}] * 30
        chunks.append({"model": "m-sse", "choices": [], "usage": usage})
        return b"".join(b"data: %s\n\n" % json.dumps(c).encode() for c in chunks) + b"data: [DONE]\n\n"
    for usage in (_usage(500, 400), _usage(70)):
        assert _raw(True, stream_of(usage)) == stream_of(usage)
    assert _counted("m-sse") == {("api", "cached"): 400, ("api", "uncached"): 100, ("api", "unknown"): 70}

    for odd in (b"", b"\xff{", b"data: [1]\n\n", b'{"usage": {"prompt_tokens": null}}', b'{"usage": 3}'):
        assert _raw(True, odd) == odd


def test_every_vllm_start_asks_for_the_figures():
    backend = Path(__file__).resolve().parents[2]
    scripts = list((backend / "scripts" / "vllm").glob("start-vllm-*.sh"))
    if not scripts:
        import pytest
        pytest.skip("only in the repo")
    for f in [*scripts, backend / "docker" / "docker-compose.yml"]:
        assert "--enable-prompt-tokens-details" in f.read_text(), f.name
