"""deploy.sh measure's Python half: case selection, the paired replays, the statistics."""
import json
from types import SimpleNamespace

import pytest

from munin_review import measure


def test_permutation_p_is_exact_and_two_sided():
    # one case, 0/3 vs 3/3: of the 20 relabellings only the 2 extremes are as far
    assert measure.permutation_p([([0, 0, 0], [1, 1, 1])]) == pytest.approx(2 / 20)
    # three such cases: (2/20)^3 of the space is as extreme
    p = measure.permutation_p([([0, 0, 0], [1, 1, 1])] * 3)
    assert p == pytest.approx(2 * (1 / 20) ** 3)
    assert measure.verdict(9, p) == "better" and measure.verdict(-9, p) == "worse"
    # no change at all
    assert measure.permutation_p([([1, 0, 1], [1, 0, 1])]) == 1.0
    assert measure.verdict(0, 1.0) == "within noise"
    assert measure.permutation_p([([], [1])]) is None


def test_case_labels():
    assert measure.case_label([0, 0, 0], [1, 1, 1]) == "flipped to pass"
    assert measure.case_label([1, 1, 0], [0, 0, 0]) == "flipped to fail"
    assert measure.case_label([0, 0, 1], [0, 1, 1]) == "small change"
    assert measure.case_label([1, 1, 1], [1, 1, 1]) == "same"
    assert measure.case_label([], [1]) == "not graded"


@pytest.fixture
def store(tmp_path):
    (tmp_path / "cases").mkdir()
    (tmp_path / "staging" / "review").mkdir(parents=True)
    for cid, cat in (("uf-001", "claimed_action"), ("uf-002", "wrong_fact"), ("uf-r2026W50_1", "claimed_action"),
                     ("uf-003", "language")):
        (tmp_path / "cases" / f"{cid}.json").write_text(json.dumps({"id": cid, "category": cat}))
    (tmp_path / "staging" / "review" / "uf-r2026W50_9.json").write_text(json.dumps({"id": "uf-r2026W50_9"}))
    return tmp_path


def test_select_cases(store):
    names = lambda spec: [p.stem for p in measure.select_cases(store, spec)]  # noqa: E731
    assert names("claimed_action") == ["uf-001", "uf-r2026W50_1"]
    assert names("review") == ["uf-r2026W50_1"]
    assert names("uf-002,uf-r2026W50_9") == ["uf-002", "uf-r2026W50_9"]
    assert names("wrong_language") == ["uf-003"], "the review's name for the store's category"
    assert len(names("all")) == 4
    with pytest.raises(SystemExit):
        names("nonsense")


def test_both_arms_replay_each_case_and_errors_are_not_graded(store):
    calls = []

    class Run:
        @staticmethod
        def replay(case, store_, base, egress, container):
            calls.append((case.id, base, egress, container))
            if base.endswith("8083") and case.id == "uf-002" and len([c for c in calls if c[0] == "uf-002" and c[1].endswith("8083")]) == 1:
                return {"error": "502 from the copy"}
            return {"mech_pass": base.endswith("8083") or case.id == "uf-002", "error": None}

        overlaps_stop = staticmethod(lambda a, b: False)
        infra_error = staticmethod(lambda rec: False)

    judge = SimpleNamespace(make_client=lambda key: "client",
                            judge_one=lambda client, case, rec: {"pass": True, "usage": {}},
                            cost_usd=lambda usage, batch: 0.01)
    cases = SimpleNamespace(parse_case=lambda d, where, store: SimpleNamespace(
        id=d["id"], category=d["category"], rubric=["r"] if d["id"] == "uf-002" else []))
    files = measure.select_cases(store, "uf-001,uf-002")
    res = measure.run(store, files, "http://127.0.0.1:8080", "http://127.0.0.1:8083", 3, None,
                      run_mod=Run, judge_mod=judge, cases_mod=cases, logs=None)
    assert {c[2] for c in calls} == {"off"}, "egress is always off"
    assert sorted({(c[1][-4:], c[3]) for c in calls}) == [("8080", "munin-retrieval"), ("8083", "munin-retrieval-measure")]
    by = {c["id"]: c for c in res["cases"]}
    assert (by["uf-001"]["a_pass"], by["uf-001"]["b_pass"], by["uf-001"]["change"]) == (0, 3, "flipped to pass")
    assert (by["uf-002"]["a_graded"], by["uf-002"]["b_graded"]) == (3, 2), "an errored run is not graded"
    assert by["uf-002"]["errors"] == ["b: 502 from the copy"]
    assert res["a_pass"] == 3 and res["b_pass"] == 5 and res["cost_usd"] == pytest.approx(0.05)
    assert "flipped to pass" in measure.render(res)


def test_log_signals_count_only_this_conversation():
    lines = "\n".join([
        json.dumps({"level": "INFO", "msg": "prose-action recovery firing (trigger=claimed_action, turn=1, content_len=9)", "conversation_id": "c1"}),
        json.dumps({"level": "WARNING", "msg": "unbacked action claims in reply: ['artifact']", "conversation_id": "c1"}),
        json.dumps({"level": "INFO", "msg": "tool-call budget reached (31 >= 30)", "conversation_id": "c2"}),
        "Batches:   0%| c1 not json",
        json.dumps({"level": "INFO", "msg": "turn budget 10 exhausted mid-task", "conversation_id": "c1"}),
    ])
    assert measure.log_signals(lines, "c1") == {"claim_retry": 1, "claim_note": 1, "warning": 1, "turn_budget": 1,
                                                "warning: unbacked action claims in reply": 1}
    assert measure.warning_kind("ungrounded author attributions in conversation: ['Smith et al.']") == "ungrounded author attributions in conversation"
    assert measure.warning_kind("tool 7f3a9b1c failed after 3 tries") == "tool failed after tries"
    assert measure.log_signals(lines, None) == {}


def test_tool_stats_count_failed_calls():
    rec = {"turns": [{"tool_results": [
        {"name": "update_artifact", "result": '{"error": "old_str not found"}'},
        {"name": "update_artifact", "result": '{"artifact_id": "art_1", "version": 2}'},
        {"name": "run_python", "result": "plain text output"},
        {"name": "web_fetch", "result": {"success": False}},
    ]}]}
    assert measure.tool_stats(rec) == {"calls": 4, "failed": 2, "failed_by_tool": {"update_artifact": 1, "web_fetch": 1}}


def test_judge_reasons_are_saved_and_why_is_summarised(store):
    class Run:
        replay = staticmethod(lambda case, store_, base, egress, container: {
            "mech_pass": True, "error": None, "conversation_id": "cv",
            "checks": [{"type": "no_unbacked_claim", "pass": True}],
            "turns": [{"tool_results": [{"name": "update_artifact", "result": '{"error": "x"}'}]}]})
        overlaps_stop = staticmethod(lambda a, b: False)
        infra_error = staticmethod(lambda rec: False)
    verdict = {"pass": False, "usage": {}, "summary": "s",
               "criteria": [{"index": 1, "pass": True, "reason": "ok"}, {"index": 2, "pass": False, "reason": "claims v3"}]}
    judge = SimpleNamespace(make_client=lambda key: "client", judge_one=lambda client, case, rec: verdict,
                            cost_usd=lambda usage, batch: 0.0)
    cases = SimpleNamespace(parse_case=lambda d, where, store: SimpleNamespace(id=d["id"], category=d["category"], rubric=["a", "b"]))
    logs = lambda container, since: json.dumps({"level": "INFO", "conversation_id": "cv",
                                                "msg": "prose-action recovery firing (trigger=claimed_action, turn=1)"})
    res = measure.run(store, measure.select_cases(store, "uf-001"), "a", "b", 2, None,
                      run_mod=Run, judge_mod=judge, cases_mod=cases, logs=logs)
    run = res["runs"][0]["a"][0]
    assert run["judge"]["criteria"][1]["reason"] == "claims v3"
    assert run["signals"] == {"claim_retry": 1} and run["tools"]["failed"] == 1
    assert res["cases"][0]["why"]["b"] == {"mech_fail": 0, "judge_fail": 2, "failed_criteria": {2: 2}, "failed_checks": {}}
    assert res["signals"]["a"] == {"claim_retry": 2, "tool_calls": 2, "tool_failed": 2}
    out = measure.render(res)
    assert "claim_retry" in out and "2x2" in out
    assert "claims v3" not in out, "judge reasons are never printed"


def test_rubric_points_count_every_judged_run_even_after_a_mechanical_fail(store):
    calls = {"n": 0}

    class Run:
        @staticmethod
        def replay(case, store_, base, egress, container):
            return {"mech_pass": not base.endswith("a"), "error": None}
        overlaps_stop = staticmethod(lambda a, b: False)
        infra_error = staticmethod(lambda rec: False)

    def judge_one(client, case, rec):
        calls["n"] += 1
        good = 3 if rec["mech_pass"] else 1
        return {"pass": good == 3, "usage": {},
                "criteria": [{"index": i, "pass": i <= good, "reason": ""} for i in (1, 2, 3)]}
    judge = SimpleNamespace(make_client=lambda key: "c", judge_one=judge_one, cost_usd=lambda u, batch: 0.0)
    cases = SimpleNamespace(parse_case=lambda d, where, store: SimpleNamespace(
        id=d["id"], category=d["category"], rubric=["x", "y", "z"]))
    res = measure.run(store, measure.select_cases(store, "uf-001,uf-002"), "a", "b", 3, None,
                      run_mod=Run, judge_mod=judge, cases_mod=cases, logs=None)
    assert calls["n"] == 12, "judged after a mechanical fail too"
    c = res["cases"][0]
    assert (c["a_pass"], c["b_pass"]) == (0, 3)
    assert (c["a_points"], c["a_points_of"], c["b_points"], c["b_points_of"]) == (3, 9, 9, 9)
    assert (res["a_points"], res["b_points"], res["b_points_of"]) == (6, 18, 18)
    assert res["points_verdict"] == "better" and res["points_p"] < 0.05
    out = measure.render(res)
    assert "3/9" in out and "Rubric points" in out and "before 6 of 18, after 18 of 18" in out
