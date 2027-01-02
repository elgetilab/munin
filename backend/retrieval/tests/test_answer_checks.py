"""The checks after a turn (science_checks.py, citecheck.py, claim_audit.py, source_ledger.py;
ADR 0015, slice E5).

With both packs on, every case of answer_check_cases.py gives byte for byte what the code
gave before the checks were split: data/answer_checks.json, see answer_checks_probe.py for how it was
made. Without the science pack nothing of its checks is said, asked, counted or loaded, and
the rest is still checked.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from answer_check_cases import CASES  # noqa: E402

BEFORE = json.loads((HERE / "data" / "answer_checks.json").read_text("utf-8"))["cases"]
# What only the science checks say.
SCIENCE_TEXT = re.compile(r"paper URL\(s\)|author name\(s\)|\[unverified|no verified DOI|checked reference|registered")
CORE_TEXT = re.compile(r"artifact URL\(s\)|\[backend note\]")
NO_SCIENCE = ("corpus", "none")


@cache
def probe(packs: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("MUNIN_CORPUS", "MUNIN_APP")}
    with tempfile.TemporaryDirectory() as d:
        p = subprocess.run([sys.executable, str(HERE / "answer_checks_probe.py"), f"{d}/out.json"], text=True,
                           env={**env, "MUNIN_PACKS": packs, "PYTHONDONTWRITEBYTECODE": "1"}, cwd=HERE.parent,
                           capture_output=True, timeout=300)
        assert p.returncode == 0, p.stderr[-4000:]
        return json.loads(Path(d, "out.json").read_text("utf-8"))


def as_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1)


@pytest.mark.parametrize("name", [c["name"] for c in CASES])
def test_the_same_as_before_the_split(name):
    assert as_text(probe("corpus,science")["cases"][name]) == as_text(BEFORE[name])


def test_the_cases_reach_every_check():
    assert set(BEFORE) == {c["name"] for c in CASES} and len(CASES) >= 40
    seen: dict = {}
    for case in BEFORE.values():
        for what, n in case["counted"].items():
            seen[what] = seen.get(what, 0) + n
    assert set(seen) == {
        "phantom_url_total artifact", "phantom_url_total paper", "citation_claims_total grounded",
        "citation_claims_total ungrounded", "citecheck_total checked", "citecheck_total corrected",
        "citecheck_total unverified", "claimed_action_total artifact retry", "claimed_action_total artifact annotated",
        "claimed_action_total read annotated"}
    saved = as_text([c["saved"] for c in BEFORE.values()])
    for text in ("does not exist", "gives the year", "gives pages", "names the journal", "as author, but",
                 "(no verified DOI)", "stream interrupted"):
        assert text in saved or text in as_text([c["told"] for c in BEFORE.values()]), text


def test_several_warnings_keep_their_order():
    [answer] = [m["content"] for m in probe("corpus,science")["cases"]["everything wrong at once"]["saved"]
                if m["role"] == "assistant"]
    found = [answer.index(t) for t in ("author name(s)", "paper URL(s)", "artifact URL(s)", "Bazzi et al. (1950)",
                                       "[unverified", "side-panel document was updated", "a source or your data")]
    assert found == sorted(found)


# -- without the science pack

@pytest.mark.parametrize("packs", NO_SCIENCE)
def test_without_science_none_of_its_checks_is_there(packs):
    got = probe(packs)
    assert got["modules"] == [], "a module of the science checks was loaded"
    for name, case in got["cases"].items():
        # What the user wrote and the tools returned is not ours.
        said = [m["content"] for m in case["saved"]] + [
            t.get("step_text", "") for m in case["saved"] for t in m["tool_calls"] or []]
        for where, value in (("saved", said), ("shown", case["events"]), ("told", case["told"]), ("log", case["logged"])):
            assert not SCIENCE_TEXT.search(as_text(value)), (name, where)
        assert case["asked"] == [], name
        assert not [c for c in case["counted"] if c.startswith("cit") or c.endswith("paper")], name


@pytest.mark.parametrize("packs", NO_SCIENCE)
def test_without_science_the_rest_is_still_checked(packs):
    counted = {"artifact": 0, "claimed": 0}
    for name, case in probe(packs)["cases"].items():
        before = BEFORE[name]
        for key in {*case["counted"], *before["counted"]}:
            if key == "phantom_url_total artifact" or key.startswith("claimed"):
                assert case["counted"].get(key) == before["counted"].get(key), (name, key)
                counted["artifact" if key.endswith("artifact") else "claimed"] += 1
        for new, old in zip(case["saved"], before["saved"], strict=True):
            assert CORE_TEXT.findall(new["content"] or "") == CORE_TEXT.findall(old["content"] or ""), name
        assert [r[:3] for r in case["sources"]] == [r[:3] for r in before["sources"]], name
    assert counted["artifact"] >= 5 and counted["claimed"] >= 5


@pytest.mark.parametrize("packs", NO_SCIENCE)
def test_the_ledger_works_from_what_the_tools_said(packs):
    cases = probe(packs)["cases"]
    answer = cases["ids become references"]["saved"][-1]["content"]
    assert ("1. Andrej Sali, Mark Bycroft. (1990). Folding of a small protein followed by exchange. "
            "https://doi.org/10.1000/fold.1") in answer
    assert "https://doi.org/10.1000/nope.9" in answer      # nobody said that it does not exist
    typed = cases["typed references and DOIs of known sources"]["saved"][-1]["content"]
    assert typed.startswith("Shown before ([[1]](https://doi.org/10.1000/fold.1)).") and "J Mol Biol" not in typed
    told = as_text(cases["sources over three turns"]["told"])
    assert "the server fills in each reference" in told and "inserts the full reference" in told


def test_a_bad_doi_found_earlier_stays_hidden_without_science():
    """The pack was on when the registry was asked, and is off now."""
    code = ("from source_ledger import Ledger; l = Ledger(); l.add('paper', 'doi:10.1/x', {'doi': '10.1/x', "
            "'title': 'A paper', '_doi_bad': 'not registered', '_checked': 'missing'}); print(l.render('See [S1].')[0])")
    for packs, end in (("science", "1. A paper. (no verified DOI)"), ("none", "1. A paper.")):
        p = subprocess.run([sys.executable, "-c", code], text=True, capture_output=True, timeout=60, cwd=HERE.parent,
                           env={**os.environ, "MUNIN_PACKS": packs, "PYTHONPATH": str(HERE.parent)})
        assert p.stdout.strip().splitlines()[-1] == end, p.stderr[-2000:]
        assert "10.1/x" not in p.stdout


@pytest.mark.parametrize("packs,loaded", [("none", "False"), ("science", "True")])
def test_a_web_hit_is_looked_up_only_with_a_pack(packs, loaded):
    code = ("import asyncio, sys, mcp.tools.web as w; r = [{'url': 'https://arxiv.org/abs/1706.03762'}]; "
            "asyncio.run(w._attach_bibliographic(r)); print('bibref' in sys.modules, r[0]['metadata_available'])")
    p = subprocess.run([sys.executable, "-c", code], text=True, capture_output=True, timeout=60, cwd=HERE.parent,
                       env={**os.environ, "MUNIN_PACKS": packs, "PYTHONPATH": str(HERE.parent),
                            "HTTPS_PROXY": "http://127.0.0.1:9"})       # never the real registry
    assert p.stdout.split() == [loaded, "False"], p.stderr[-2000:]


def test_lite_checks_like_a_full_install():
    """Science without corpus."""
    lite = probe("science")["cases"]
    assert [n for n in lite if as_text(lite[n]["saved"]) != as_text(BEFORE[n]["saved"])] == []
