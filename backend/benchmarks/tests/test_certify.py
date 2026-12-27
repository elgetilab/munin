"""The certification gate must not pass on what it did not see."""
from munin_bench.pipelines.certify import certify

T = {"absolute": [{"task": "a", "system": "s", "metric": "m", "op": ">=", "value": 0.5}],
     "harness_value": [{"task": "a", "metric": "m", "system_a": "s", "op": ">", "system_b": "bare"}],
     "reliability": {"pong": ["PASS"]}}


def card(s=None, bare=None, pong=None):
    sys_ = {k: {"metrics": {"m": {"mean": v}}} for k, v in (("s", s), ("bare", bare)) if v is not None}
    return {"meta": {"reliability": {"pong": {"status": pong}} if pong else {}}, "tasks": {"a": sys_}}


def test_complete_card():
    assert certify(card(0.6, 0.4, "PASS"), T)["overall"] == "PASS"
    assert certify(card(0.4, 0.3, "PASS"), T)["overall"] == "FAIL"


def test_missing_metric_fails():
    r = certify(card(0.6, 0.4), T)
    assert (r["overall"], r["n_missing"]) == ("FAIL", 1)
    assert certify({"meta": {}, "tasks": {}}, T)["n_missing"] == 3


def test_partial_never_says_pass():
    r = certify(card(0.6, 0.4), T, partial=True)
    assert (r["overall"], r["n_skip"], r["n_missing"]) == ("PARTIAL", 1, 0)
    assert certify(card(0.4, 0.3), T, partial=True)["overall"] == "FAIL"
    assert certify(card(0.6, 0.4, "PASS"), T, partial=True)["overall"] == "PASS"
    assert certify({"meta": {}, "tasks": {}}, T, partial=True)["overall"] == "FAIL"   # nothing was checked
