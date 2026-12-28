"""The C4 arms of the document-search track: terms, merging, chunks, statistics.
Without models; the parts that need Qdrant's client skip when it is missing."""
import re
import subprocess
import sys
import types

import pytest

from munin_bench.docsearch import arms, chunks, compare_arms, cost  # this finds the next two

import doc_chunks
import doc_keywords as kw


# --- terms -------------------------------------------------------------------

def test_part_numbers_whole_and_split():
    assert kw.terms("LP-2201") == ["lp2201", "lp", "2201"]
    assert set(kw.terms("LP-2201")) == set(kw.terms("LP2201"))
    assert set(kw.terms("lp_2201")) == {"lp", "2201"}


def test_umlauts_sharp_s_and_accents_have_one_spelling():
    assert kw.terms("Prüfgröße") == kw.terms("Pruefgroesse") == ["pruefgroesse"]
    assert kw.terms("Pru\u0308fung") == kw.terms("Prüfung")   # a file name from a Mac
    assert kw.terms("Café") == ["cafe"]


def test_compound_file_names():
    got = kw.name_terms("SOP_LiposomenExtrusion_v3.docx")
    assert {"name:sop", "name:liposomen", "name:extrusion", "name:v3", "name:docx"} <= got
    assert {"name:kw10", "name:kw", "name:10"} <= kw.name_terms("Gruppenbesprechung_2025-KW10.docx")
    assert "name:lp2201" in kw.name_terms("batch_record_LP-2201.pdf")
    assert kw.name_terms("README") == {"name:readme"}


def test_common_words_are_left_out():
    assert kw.terms("Wie ist der Preis für die Flasche?") == ["preis", "flasche"]
    assert kw.terms("What is the price of it?") == ["price"]
    assert kw.terms("") == kw.terms("?!") == []


# --- merging -----------------------------------------------------------------

class Hit(types.SimpleNamespace):
    def model_copy(self, update):
        return Hit(**{**vars(self), **update})


def hits(*ids, scores=None):
    scores = scores or [1.0 - n / 10 for n in range(len(ids))]
    return [Hit(id=i, score=s, payload={"filename": i, "chunk_index": 0}) for i, s in zip(ids, scores)]


def test_merge_is_rrf_and_ties_go_to_the_dense_list():
    got = kw.merge(hits("a", "b", "c"), hits("c", "d"), 10)
    assert [h.id for h in got] == ["c", "a", "b", "d"]   # b and d are level
    assert got[0].score == pytest.approx(1 / 62 + 1 / 60)
    assert [h.id for h in kw.merge(hits("a", "b"), [], 1)] == ["a"]


def test_equal_scores_share_a_position_whatever_their_order():
    dense = hits("x")
    one = kw.merge(dense, hits("a", "b", "c", scores=[2.0, 2.0, 1.0]), 10)
    two = kw.merge(dense, hits("b", "a", "c", scores=[2.0, 2.0, 1.0]), 10)
    assert [h.id for h in one] == [h.id for h in two] == ["x", "a", "b", "c"]
    assert one[1].score == one[2].score == pytest.approx(1 / 60) and one[3].score == pytest.approx(1 / 62)


def test_vectors_weigh_the_name_and_long_texts():
    pytest.importorskip("qdrant_client")
    short, long = kw.passage_vector("Miete", "a.md"), kw.passage_vector("Miete " + "wort " * 900, "a.md")
    first = kw.query_vector("Miete").indices
    weight = lambda v: next(w for i, w in zip(v.indices, v.values) if i in first)   # noqa: E731
    assert weight(short) > weight(long)
    assert len(set(short.indices)) == len(short.indices)
    assert kw.query_vector("der die das") is None


# --- chunks ------------------------------------------------------------------

def tokenizer(text, add_special_tokens=False, return_offsets_mapping=True, verbose=False):
    """Every word piece of up to 4 letters is a token."""
    spans = [m.span() for m in re.finditer(r"\w{1,4}|[^\w\s]", text)]
    return {"offset_mapping": [(0, 0), *spans, (0, 0)] if add_special_tokens else spans}


def chunk(text, limit):
    return [text[a:b] for a, b in doc_chunks.cut(text, tokenizer, limit)]


def count(text):
    return len(tokenizer(text)["offset_mapping"])


TEXT = "\n\n".join(f"Absatz {i}. " + " ".join(f"Wort{i}x{j}" for j in range(i % 37)) + "." for i in range(60))


@pytest.mark.parametrize("limit", [20, 64, 200])
def test_chunks_keep_the_limit_and_lose_nothing(limit):
    got = chunk(TEXT, limit)
    assert max(map(count, got)) <= limit
    at = 0
    for c in got:                       # slices of the text, in order, without gaps
        start = TEXT.find(c)
        assert start >= 0 and TEXT[at:start].strip() == ""
        at = max(at, start + len(c))
    assert TEXT[at:].strip() == ""


def test_chunks_of_odd_texts():
    assert chunk("", 64) == chunk(" \n ", 64) == []
    assert chunk("kurz", 64) == ["kurz"]
    endless = "x" * 5000                # no place to break at all
    got = chunk(endless, 64)
    assert max(map(count, got)) <= 64 and sum(map(len, got)) >= 5000


def test_a_chunk_ends_at_a_paragraph_when_there_is_one():
    got = chunk("a b c d e f\n\ng h i j k l m n", 10)
    assert got[0] == "a b c d e f"


def test_lost_text_is_counted_with_prefix_and_markers():
    assert chunks.lost(tokenizer, 6, "", "aa bb cc dd") == 0
    assert chunks.lost(tokenizer, 5, "", "aa bb cc dd") == len(" dd")
    assert chunks.lost(tokenizer, 6, "p ", "aa bb cc dd") == len(" dd")
    r = chunks.cut_report(tokenizer, 5, "", [{"text": "aa bb cc dd", "lang": "de"}, {"text": "aa", "lang": None}])
    assert r["all"]["chunks"] == 2 and r["all"]["cut"] == 1 and r["lang=de"]["chars_lost"] == 3
    assert "lang=None" not in r


# --- arms --------------------------------------------------------------------

def test_every_encoder_is_free_to_use_and_pinned():
    for name, e in arms.ENCODERS.items():
        assert e.licence in ("MIT", "Apache-2.0"), name
        assert name == "bge-base" or re.fullmatch(r"[0-9a-f]{40}", e.revision), name


def test_prefixes():
    assert arms.Arm().query_prefix == ""                       # today
    assert arms.Arm(instruction=True).query_prefix.startswith("Represent")
    seen = []
    model = types.SimpleNamespace(encode=lambda x, **k: seen.append(x), tokenizer=None)
    encoder = arms.PrefixEncoder(model, "passage: ")
    encoder.encode(["a"])
    encoder.encode("query: b")
    assert seen == [["passage: a"], "query: b"]


# --- cost --------------------------------------------------------------------

@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="limits of Linux")
def test_the_parser_stand_in_fills_up_to_its_limit():
    p = subprocess.Popen([sys.executable, "-c", cost.FULL_PARSER, str(96 << 20)], stdout=subprocess.PIPE)
    try:
        assert p.stdout.readline().strip() == b"full"
        with open(f"/proc/{p.pid}/status") as f:
            data = next(int(line.split()[1]) for line in f if line.startswith("VmData"))
        assert 80 << 10 < data <= 96 << 10
    finally:
        p.kill()
        p.wait()


# --- statistics --------------------------------------------------------------

QUESTIONS = [{"id": f"{g}{i}", "group": g, "type": "exact", "format": "md"} for g in ("de", "en") for i in range(30)]


def card(tag, found, keywords=False):
    pq = {}
    for q in QUESTIONS:
        rank = found(q)
        pq[q["id"]] = {"indexed": 1.0, "passage_mrr": 1 / rank if rank else 0.0, "visible": float(rank == 1),
                       **{f"{m}_recall@{k}": float(bool(rank) and rank <= k) for m in ("file", "passage") for k in (5, 10)}}
    return {"tag": tag, "meta": {"passages": 1, "tag": tag, "arm": {"keywords": keywords, "chunk_tokens": 512}}, "pq": pq}


TODAY = card("today", lambda q: 1 if q["group"] == "en" else None)
GOOD = card("good", lambda q: 1)
TRADE = card("trade", lambda q: 1 if q["group"] == "de" else 20)


def test_c5_needs_german_up_and_english_not_down():
    by = compare_arms.slices(QUESTIONS)
    assert compare_arms.meets_c5(GOOD, TODAY, by)
    assert not compare_arms.meets_c5(TRADE, TODAY, by)
    assert not compare_arms.meets_c5(TODAY, TODAY, by)


def test_exact_bound_is_near_the_drawn_one():
    won, lost, n = 6, 5, 64
    d = [1.0] * won + [-1.0] * lost + [0.0] * (n - won - lost)
    drawn = compare_arms.paired_bootstrap(d, [0.0] * n, n_resamples=10_000)["ci_low"]
    assert compare_arms.exact_low(n, won, lost) == -5 / 64 == pytest.approx(drawn, abs=1 / 64)
    assert compare_arms.exact_low(n, 0, 0) == 0.0


def test_chance_to_pass_grows_with_questions_and_agrees_with_drawing():
    share = 11 / 128
    few, many = (compare_arms.pass_chance(n, share, share) for n in (64, 560))
    assert few < 0.3 and 0.75 < many < 0.85
    draws = compare_arms.np.random.default_rng(1).multinomial(64, [share, share, 1 - 2 * share], 2000)
    passed = [compare_arms.exact_low(64, w, k) > compare_arms.EN_FLOOR for w, k, _ in draws]
    assert few == pytest.approx(sum(passed) / 2000, abs=0.04)


def test_unindexed_questions_are_left_out_of_the_second_bound():
    today, good = (card(t, f) for t, f in (("today", lambda q: 20), ("good", lambda q: 1)))
    for c in (today, good):
        c["pq"]["en0"].update(indexed=0.0, **{"passage_recall@10": 0.0})
    text = compare_arms.report(today, [good], QUESTIONS)
    assert "+90.0 (n=30) | +100.0 (n=29)" in text.split("### Lower bounds")[1].split("###")[0]


def test_places_and_losses():
    ids = [q["id"] for q in QUESTIONS]
    p = compare_arms.places(TRADE, ids)
    assert p["1-5"] == 30 and p["11-50"] == 30 and p["file in 10, passage not"] == 0
    assert len(compare_arms.lost_since(TODAY, TRADE, QUESTIONS)) == 30


def test_split_halves_finds_the_good_arm_and_no_gain_among_equals():
    by = compare_arms.slices(QUESTIONS)
    s = compare_arms.split_halves([TRADE, GOOD], TODAY, by, repeats=50)
    assert s["chosen"] == {"good": 50} and s["gain"]["group=de passage_recall@10"]["mean"] == 1.0
    same = compare_arms.split_halves([dict(TODAY, tag="twin")], TODAY, by, repeats=50)
    assert same["gain"]["all passage_recall@10"]["mean"] == 0.0


def test_effect_pairs_arms_that_differ_in_one_switch():
    ids = [q["id"] for q in QUESTIONS]
    n, d = compare_arms.effect([TODAY, card("k", lambda q: 1, keywords=True)], "keywords", True, False, ids)
    assert n == 1 and d["mean_diff"] == 0.5
    assert compare_arms.effect([TODAY, GOOD], "keywords", True, False, ids) is None


def test_report_has_every_part():
    text = compare_arms.report(TODAY, [GOOD, TRADE], QUESTIONS, before=GOOD)
    for want in ("### Scores", "### Difference to today", "by type", "by format", "### Place", "answers worse than good",
                 "### Choose on one half"):
        assert want in text, want
