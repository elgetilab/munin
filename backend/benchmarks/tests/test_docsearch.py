"""Document-search track: the scorer, and that the committed files, questions
and source belong together."""
import collections
import hashlib
import json
import sys

import pytest

from munin_bench.docsearch import build, run, score


def hit(f, c):
    return {"filename": f, "content": c}


Q = {"id": "q", "group": "de", "type": "table", "format": "pdf", "file": "a.pdf", "quote": "Miete | 7,85 Euro"}


def test_ranks_count_files_and_passages_apart():
    hits = [hit("b.pdf", "x"), hit("b.pdf", "Miete 7,85 Euro"), hit("a.pdf", "other"), hit("a.pdf", "Miete\n7,85 Euro")]
    s = score.score_one(Q, hits, json.dumps({"results": hits[:3]}), ["Miete 7,85 Euro"])
    assert s["file_mrr"] == 1 / 2 and s["passage_mrr"] == 1 / 4   # the same text in b.pdf does not count
    assert s["passage_recall@5"] == 1.0 and s["indexed"] == 1.0
    assert s["visible"] == 0.0                                    # cut off before the answer


def test_nothing_found():
    s = score.score_one(Q, [], '{"results": []}', [])
    assert set(s.values()) == {0.0}


def test_layout_is_ignored_but_numbers_are_not():
    assert score.contains("Flaschen-\nmiete je Stück | 7,85 Euro", "Flaschenmiete je Stück 7,85 Euro")
    assert not score.contains("Flaschenmiete je Stück 7,95 Euro", "Flaschenmiete je Stück 7,85 Euro")


def test_ocr_slips_only_for_scans():
    ocr, quote = "x " * 50 + "Die Dichtung der Frontscheihe ist briichig und muss", "Die Dichtung der Frontscheibe ist brüchig und muss"
    assert score.contains(ocr, quote, fuzzy=True) and not score.contains(ocr, quote)
    assert not score.contains("Die Lampe der Rückwand ist neu und bleibt", quote, fuzzy=True)


def test_wrapped_tool_result_is_still_read():
    assert score.visible(json.dumps({"_truncated": True, "preview": "Miete 7,85 Euro"}), "a.pdf", Q["quote"], False)
    assert not score.visible("{broken", "a.pdf", Q["quote"], False)


def test_fixture():
    manifest, questions = run.load()   # checks every hash
    assert {p.name for p in (run.FIX / "files").iterdir()} == {m["file"] for m in manifest}
    assert len(manifest) == 100 and len({q["query"] for q in questions}) == len(questions)
    group = collections.Counter(q["group"] for q in questions)
    kind = collections.Counter(q["type"] for q in questions)
    assert group["de"] >= 60 and group["en"] >= 60 and group["cross"] >= 19 and min(kind.values()) >= 20, (group, kind)
    fmt = {m["file"]: m["format"] for m in manifest}
    for q in questions:
        assert q["format"] == fmt[q["file"]]
        assert (q["page"] is None) == (q["format"] in ("docx", "md", "txt", "eml"))
    src = [d for lang in ("de", "en") for d in build.parse((run.FIX / "source" / f"{lang}.txt").read_text("utf-8"))]
    asked = {(q["file"], q["query"]) for q in questions}
    assert all((d["file"], q["query"]) in asked for d in src for q in d["questions"]), "run build.py again"


def test_scorecard_shape_works_with_compare():
    from munin_bench.pipelines.compare import compare
    qs = [dict(Q, id=f"q{i}") for i in range(3)]
    pq = {q["id"]: score.score_one(q, [hit("a.pdf", "Miete 7,85 Euro")], "{}", []) for q in qs}
    card = run.scorecard({"uploads": [{"format": "pdf", "chunks": 1}], "per_query": pq, "passages": 1}, qs, {"tag": "t"})
    row = next(r for r in compare(card, card)["rows"] if r["task"] == "docsearch" and r["metric"] == "file_mrr")
    assert row["delta"] == 0 and row["n_paired"] == 3


# --- another folder (--fixtures) ---------------------------------------------

FILES = {"rules.md": "# Rules\n\nVisitors sign in at the front desk before nine.\n",
         "notes.txt": "Die Lieferung kommt jeden Dienstag mit dem kleinen Wagen.\n",
         "plan.md": "# Plan\n\nThe roof is repaired in the second week of May.\n"}


def folder(tmp_path, questions=None):
    (tmp_path / "files").mkdir()
    manifest = []
    for name, text in FILES.items():
        (tmp_path / "files" / name).write_text(text, "utf-8")
        manifest.append({"file": name, "format": name.rsplit(".", 1)[1],
                         "sha256": hashlib.sha256(text.encode()).hexdigest()})
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    questions = questions if questions is not None else [
        {"id": "own-1", "group": "visitors", "type": "how", "format": "md", "query": "When do visitors sign in?",
         "file": "rules.md", "quote": "sign in at the front desk"}]
    (tmp_path / "questions.jsonl").write_text("".join(json.dumps(q) + "\n" for q in questions), "utf-8")
    return tmp_path


def test_outside_folder_loads_with_its_own_labels(tmp_path):
    manifest, questions = run.load(folder(tmp_path))
    assert len(manifest) == 3 and questions[0]["group"] == "visitors"
    assert set(score.slices(questions)) == {"all", "group=visitors", "type=how", "format=md"}


def test_outside_folder_problems_are_all_reported(tmp_path):
    fix = folder(tmp_path, [
        {"id": "a", "group": "g", "type": "t", "format": "txt", "query": "q", "file": "rules.md", "quote": "x"},
        {"id": "a", "group": "g", "type": "t", "format": "md", "query": "q", "file": "gone.md", "quote": "x"},
        {"id": "b", "group": "g", "type": "t", "format": "md", "query": "q", "file": "plan.md", "quote": " - "},
        {"id": "c", "group": "g", "format": "md", "query": "q", "file": "plan.md", "quote": "roof"}])
    (fix / "files" / "plan.md").write_text("changed", "utf-8")
    (fix / "files" / "extra.pdf").write_bytes(b"%PDF")
    with pytest.raises(SystemExit) as e:
        run.load(fix)
    msg = str(e.value)
    for want in ("plan.md differs from its sha256", "files/extra.pdf: not in manifest.json",
                 "format 'txt', but manifest.json says 'md'", "id 'a' is used twice",
                 "file 'gone.md' is not in manifest.json", "would match anything", "missing or empty type"):
        assert want in msg, (want, msg)


def test_outside_folder_rejects_paths_and_missing_parts(tmp_path):
    files = {"a.md"}
    bad = [{"file": "../a.md", "format": "md", "sha256": "x"}, {"file": "a.md", "format": "md"}]
    found = run.problems(bad, [], files, lambda n: "x")
    assert any("plain name" in p for p in found) and any("missing or empty sha256" in p for p in found)
    with pytest.raises(SystemExit, match="questions.jsonl is missing"):
        (tmp_path / "files").mkdir()
        (tmp_path / "manifest.json").write_text("[]")
        run.load(tmp_path)


def test_scorecard_keeps_file_names_and_paths_out(tmp_path):
    fix = folder(tmp_path)
    manifest, questions = run.load(fix)
    pq = {q["id"]: score.score_one(q, [hit(q["file"], q["quote"])], "{}", [q["quote"]]) for q in questions}
    uploads = [{"file": m["file"], "format": m["format"], "status": "ok", "reason": None, "chunks": 1} for m in manifest]
    card = run.scorecard({"uploads": uploads, "per_query": pq, "passages": 3}, questions,
                         {"tag": "t", "fixtures": "outside", "fixture_sha256": run.fixture_sha256(fix)})
    text = json.dumps(card) + run.markdown({**card, "meta": {**card["meta"], "encoder": "e", "git_sha": "g",
                                                               "grobid": False, "questions": 1, "generated_at": "now"}})
    for name in [*FILES, "rules", "notes", "plan", str(tmp_path)]:
        assert name not in text, name


def test_outside_folder_needs_out_outside_the_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run", "--tag", "t", "--out", str(run.REPO / "backend"),
                                      "--fixtures", str(folder(tmp_path))])
    with pytest.raises(SystemExit, match="must be outside this checkout"):
        run.main()


def test_outside_folder_refuses_subfolders(tmp_path):
    fix = folder(tmp_path)
    (fix / "files" / "more").mkdir()
    with pytest.raises(SystemExit, match="plain files only, not: more"):
        run.load(fix)


def test_encoder_name_comes_from_the_model_folder(tmp_path):
    hub = "BAAI/bge-base-en-v1.5"
    readme, config = tmp_path / "README.md", tmp_path / "config.json"
    readme.write_text("---\ntags:\n- x\nmodel-index:\n- name: some-encoder-v2\n  results: []\n")
    assert run.encoder_name(str(tmp_path), hub) == "bge-base-en-v1.5"   # no model here: the hub's is loaded
    config.write_text(json.dumps({"_name_or_path": "org/other-encoder"}))
    assert run.encoder_name(str(tmp_path), hub) == "some-encoder-v2"
    readme.unlink()
    assert run.encoder_name(str(tmp_path), hub) == "other-encoder"
    config.write_text(json.dumps({"_name_or_path": "/root/somewhere/"}))
    assert run.encoder_name(str(tmp_path), hub).startswith("unnamed-")
