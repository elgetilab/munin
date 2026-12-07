"""Runner instrumentation for the Phase 3.4 A/B: SSE capture, the quiet
window around the nightly vLLM stop, and the paired LitQA2 compare."""
from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest

from munin_bench.ablation import pair
from munin_bench.labanalysis.client import LabClient
from munin_bench.userfail import run as uf

SSE = "\n".join([
    "id: abc123-1", "event: routing",
    'data: {"profile": "research", "method": "router", "orchestrator": "qwen3.8-flash-next", "decides": "model"}',
    "", "id: abc123-2", "event: token", 'data: {"content": "Hello"}', "",
    ": ping", "", "id: abc123-3", "event: done",
    'data: ' + json.dumps({"usage": {"prompt_tokens": 10, "completion_tokens": 2},
                           "usage_by_model": {"qwen3.8-flash-next": {"total_tokens": 12}},
                           "models": {"qwen3.8-flash-next": 1}, "terminal_reason": "done",
                           "orchestrator": {"slug": "qwen3.8-flash-next", "fallbacks": 0}}),
    "", ""])


def test_the_lab_client_records_routing_and_done():
    def h(request):
        return httpx.Response(200, text=SSE, headers={"content-type": "text/event-stream"})
    c = LabClient(base="http://x")
    c.http = httpx.Client(base_url="http://x", transport=httpx.MockTransport(h))
    _, tr = c.turn("hi", None, [])
    assert tr.answer == "Hello"
    assert tr.routing == {"profile": "research", "method": "router",
                          "orchestrator": "qwen3.8-flash-next", "decides": "model"}
    assert tr.done["usage_by_model"]["qwen3.8-flash-next"]["total_tokens"] == 12
    assert tr.done["orchestrator"]["fallbacks"] == 0 and tr.done["terminal_reason"] == "done"


@pytest.mark.parametrize("hhmm, window, inside", [
    ("01:29", ("01:30", "06:00"), False), ("01:30", ("01:30", "06:00"), True),
    ("05:59", ("01:30", "06:00"), True), ("06:00", ("01:30", "06:00"), False),
    ("23:30", ("23:00", "01:00"), True), ("00:30", ("23:00", "01:00"), True),
    ("12:00", ("23:00", "01:00"), False),
])
def test_in_window(hhmm, window, inside):
    h, m = map(int, hhmm.split(":"))
    assert uf.in_window(datetime(2026, 12, 8, h, m), window) is inside


def test_a_case_across_the_stop_is_an_infrastructure_error():
    d = lambda h, m: datetime(2026, 12, 8, h, m)
    assert uf.overlaps_stop(d(1, 50), d(2, 10))
    assert uf.overlaps_stop(d(1, 0), d(6, 30))          # spans the whole stop
    assert not uf.overlaps_stop(d(1, 0), d(1, 59))
    assert not uf.overlaps_stop(d(6, 0), d(6, 20))
    assert uf.infra_error({"infra": "overlapped the nightly vLLM stop", "error": None})
    assert not uf.infra_error({"error": None})


def _rows(verdicts, deadline=()):
    return {f"q{i}": {"qid": f"q{i}", "verdict": v, "deadline_hit": i in deadline}
            for i, v in enumerate(verdicts)}


def test_pair_compare_on_toy_arms():
    a = [_rows(["correct", "incorrect", "abstain", "incorrect"]),
         _rows(["correct", "incorrect", "incorrect", "incorrect"])]
    b = [_rows(["correct", "correct", "correct", "incorrect"], deadline=(3,)),
         _rows(["correct", "correct", "abstain", "incorrect"])]
    res = pair.compare(a, b)
    assert res["n_questions"] == 4
    assert res["a"]["accuracy"] == 0.25 and res["b"]["accuracy"] == 0.625
    assert res["primary"]["delta_b_minus_a"] == pytest.approx(0.375)
    assert [m["b_only"] for m in res["mcnemar_by_replicate"]] == [2, 1]
    assert res["b"]["deadline_hits"] == 1
    assert res["sensitivity_no_deadline"]["dropped"] == 1
    assert res["a"]["precision_attempted"] == pytest.approx(2 / 7, abs=1e-4)
