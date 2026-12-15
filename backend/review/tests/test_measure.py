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
                      run_mod=Run, judge_mod=judge, cases_mod=cases)
    assert {c[2] for c in calls} == {"off"}, "egress is always off"
    assert sorted({(c[1][-4:], c[3]) for c in calls}) == [("8080", "munin-retrieval"), ("8083", "munin-retrieval-measure")]
    by = {c["id"]: c for c in res["cases"]}
    assert (by["uf-001"]["a_pass"], by["uf-001"]["b_pass"], by["uf-001"]["change"]) == (0, 3, "flipped to pass")
    assert (by["uf-002"]["a_graded"], by["uf-002"]["b_graded"]) == (3, 2), "an errored run is not graded"
    assert by["uf-002"]["errors"] == ["b: 502 from the copy"]
    assert res["a_pass"] == 3 and res["b_pass"] == 5 and res["cost_usd"] == pytest.approx(0.05)
    assert "flipped to pass" in measure.render(res)
