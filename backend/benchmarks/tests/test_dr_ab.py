"""Deep Research A/B runner (Phase 3.3): the pure parts."""
import json
from pathlib import Path

from munin_bench.deep_research import ab


def test_summarise_counts_the_event_log():
    job = {"events": [
        {"type": "tool_result", "read_depth": "full_text", "outcome": "resolved", "tier": "corpus"},
        {"type": "tool_result", "read_depth": "abstract", "outcome": "abstained", "tier": "corpus"},
        {"type": "note", "claim": "c1", "quote": "q"},
        {"type": "note", "claim": "c2", "quote": ""},
        {"type": "artifact", "n_sub_questions": 4, "n_resolved": 3, "n_citations": 5}]}
    s = ab.summarise(job)
    assert (s["n_reads"], s["n_reads_resolved"], s["n_reads_full_text"]) == (2, 1, 1)
    assert (s["n_notes"], s["n_notes_quoted"]) == (2, 1)
    assert (s["n_sub_questions"], s["n_resolved"], s["n_citations"]) == (4, 3, 5)


def test_presentation_order_is_stable_and_balanced():
    qs = [q["id"] for q in json.loads(ab.QUESTIONS.read_text())["questions"]]
    assert len(qs) == 24 and len(set(qs)) == 24
    order = [ab.a_is_x(q, "A|B") for q in qs]
    assert order == [ab.a_is_x(q, "A|B") for q in qs]
    assert 6 <= sum(order) <= 18


def test_sign_test():
    assert ab._sign_p(0, 0) == 1.0
    assert ab._sign_p(10, 0) < 0.01
    assert ab._sign_p(5, 5) == 1.0
