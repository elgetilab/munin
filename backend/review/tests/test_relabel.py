import json

import pytest

from munin_review import act, relabel


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "store_categories", lambda: ["claimed_action", "over_refusal_or_abstain", "wrong_fact"])
    for d, cid in (("cases", "uf-1"), ("staging/review", "uf-2")):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / f"{cid}.json").write_text(json.dumps({"id": cid, "category": "claimed_action", "rubric": ["r"]}))
    return tmp_path


def test_relabel_changes_only_the_category_and_records_it(store):
    assert "claimed_action -> wrong_fact (cases)" in relabel.relabel(store, "uf-1", "wrong_fact", "fails on content")
    d = json.loads((store / "cases" / "uf-1.json").read_text())
    assert d["category"] == "wrong_fact" and d["rubric"] == ["r"]
    assert d["relabelled"][0]["from"] == "claimed_action" and d["relabelled"][0]["why"] == "fails on content"
    assert "already" in relabel.relabel(store, "uf-1", "wrong_fact", "again")


def test_relabel_finds_staged_cases_and_rejects_bad_input(store):
    relabel.relabel(store, "uf-2", "over_refusal_or_abstain", "x", dry_run=True)
    assert json.loads((store / "staging/review/uf-2.json").read_text())["category"] == "claimed_action"
    with pytest.raises(ValueError):
        relabel.relabel(store, "uf-2", "nonsense", "x")
    with pytest.raises(FileNotFoundError):
        relabel.relabel(store, "uf-9", "wrong_fact", "x")


def test_cli_reports_each_pair(store, capsys):
    rc = relabel.main(["uf-1=wrong_fact", "uf-9=wrong_fact", "--why", "w", "--store", str(store)])
    out = capsys.readouterr().out
    assert rc == 1 and "uf-1: claimed_action -> wrong_fact" in out and "[ERROR]" in out
