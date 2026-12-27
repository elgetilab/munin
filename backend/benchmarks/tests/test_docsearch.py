"""Document-search track: the scorer, and that the committed files, questions
and source belong together."""
import collections
import json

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
