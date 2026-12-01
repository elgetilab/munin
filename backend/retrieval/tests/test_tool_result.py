"""
Standalone tests for tool-result truncation (tool_result.py, P1 #15).

Run inside the retrieval container:
    docker exec munin-retrieval python /app/tests/test_tool_result.py
Or locally:
    python backend/retrieval/tests/test_tool_result.py

The load-bearing guarantee: truncate_tool_result ALWAYS returns valid
JSON within the char limit. Every case round-trips the output through
json.loads to prove it.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["MUNIN_TOOL_RESULT_CUT"] = "shorten"   # the policy under test; `drop` is checked below
from tool_result import lean_result, truncate_tool_result  # noqa: E402


def _check(name: str, ok: bool, detail: str = "") -> bool:
    label = "PASS" if ok else "FAIL"
    print(f"[{label}] {name}{(' - ' + detail) if detail and not ok else ''}")
    return ok


def _valid_json_within(s: str, limit: int) -> bool:
    """Output must parse as JSON and respect the budget."""
    try:
        json.loads(s)
    except Exception:
        return False
    return len(s) <= limit


# ---------------------------------------------------------------------------
# Tier 1: fits unchanged
# ---------------------------------------------------------------------------

def test_small_result_passes_through() -> bool:
    result = {"papers": [{"title": "A short paper", "doi": "10.1/x"}]}
    out = truncate_tool_result(result, limit=8000)
    return _check(
        "small result serialised unchanged",
        out == json.dumps(result, default=str, separators=(",", ":")),
    )


def test_scalars_handled() -> bool:
    ok = True
    for scalar in (42, None, "a short string", True, 3.14):
        out = truncate_tool_result(scalar, limit=8000)
        if not _valid_json_within(out, 8000) or json.loads(out) != scalar:
            ok = False
    return _check("scalar results (int/None/str/bool/float) round-trip", ok)


# ---------------------------------------------------------------------------
# Tier 2: trim the dominant list
# ---------------------------------------------------------------------------

def test_dict_with_list_trims_items() -> bool:
    # 200 papers, each padded so the whole thing far exceeds the limit.
    result = {
        "query": "polymer crystallization",
        "papers": [
            {"title": f"Paper {i}", "abstract": "x" * 200, "doi": f"10.1/{i}"}
            for i in range(200)
        ],
    }
    limit = 8000
    out = truncate_tool_result(result, limit=limit)
    if not _valid_json_within(out, limit):
        return _check("dict-with-list trims items", False, "invalid/oversized")
    parsed = json.loads(out)
    kept = len(parsed.get("papers", []))
    return _check(
        "dict-with-list trims items, keeps valid JSON + _truncated note",
        0 < kept < 200
        and "_truncated" in parsed
        and parsed.get("query") == "polymer crystallization",
        f"kept={kept}, keys={list(parsed.keys())}",
    )


def test_bare_list_trims_items() -> bool:
    result = [{"n": i, "pad": "y" * 200} for i in range(200)]
    limit = 8000
    out = truncate_tool_result(result, limit=limit)
    if not _valid_json_within(out, limit):
        return _check("bare list trims items", False, "invalid/oversized")
    parsed = json.loads(out)
    # Last element is the truncation note string.
    has_note = isinstance(parsed[-1], str) and "omitted" in parsed[-1]
    return _check(
        "bare list trims items and appends a note element",
        isinstance(parsed, list) and 0 < len(parsed) < 201 and has_note,
        f"len={len(parsed)}",
    )


# ---------------------------------------------------------------------------
# Tier 3: generic preview wrap
# ---------------------------------------------------------------------------

def test_huge_string_field_wraps() -> bool:
    """A dict with no trimmable list, dominated by one giant string,
    falls through to the generic preview wrap."""
    result = {"status": "ok", "body": "z" * 50000}
    limit = 8000
    out = truncate_tool_result(result, limit=limit)
    if not _valid_json_within(out, limit):
        return _check("huge string field wraps", False, "invalid/oversized")
    parsed = json.loads(out)
    return _check(
        "huge non-list result falls back to generic preview wrap",
        parsed.get("_truncated") is True
        and "preview" in parsed
        and isinstance(parsed["preview"], str),
        f"keys={list(parsed.keys())}",
    )


def test_oversized_single_item_dropped_to_empty_list() -> bool:
    """A list whose single item alone exceeds the limit is dropped,
    leaving an empty list + note — still valid, correctly-typed JSON,
    and a better outcome than the generic wrap (the dict shape and the
    omission count survive)."""
    result = {"matches": [{"huge": "q" * 50000}]}
    limit = 8000
    out = truncate_tool_result(result, limit=limit)
    if not _valid_json_within(out, limit):
        return _check(
            "oversized single item dropped", False, "invalid/oversized"
        )
    parsed = json.loads(out)
    return _check(
        "a single over-budget list item is shortened and kept, with a note",
        len(parsed.get("matches") or []) == 1
        and "_truncated" in parsed
        and "shortened" in parsed["_truncated"],
        f"parsed={parsed}",
    )


def test_emptied_list_still_oversized_wraps() -> bool:
    """When even an emptied list can't save the structure (a huge
    non-list sibling field), the helper falls through to the generic
    preview wrap."""
    result = {"giant": "g" * 50000, "items": [{"a": 1}, {"b": 2}]}
    limit = 8000
    out = truncate_tool_result(result, limit=limit)
    if not _valid_json_within(out, limit):
        return _check("emptied list still oversized wraps", False, "bad")
    parsed = json.loads(out)
    return _check(
        "a huge non-list sibling is shortened, the list kept",
        parsed.get("items") == [{"a": 1}, {"b": 2}] and len(parsed.get("giant", "")) < 2000,
        f"keys={list(parsed.keys())}",
    )


def test_evidence_survives_a_search_envelope() -> bool:
    """Regression (2026-11 review): a search envelope with 12 hits and 8
    evidence passages of ~2,000 chars lost all 8 passages to the old cutter.
    Now every passage stays (shortened) and the top hits keep rank order."""
    result = {"query": "q",
              "results": [{"title": f"hit {i}", "doi": f"10.1/{i}", "snippet": "s" * 300} for i in range(12)],
              "evidence": [{"title": f"paper {i}", "text": f"FINDING-{i} " + "e" * 2000} for i in range(8)]}
    out = truncate_tool_result(result, limit=8000)
    parsed = json.loads(out)
    ev = parsed.get("evidence") or []
    hits = parsed.get("results") or []
    return _check(
        "a search envelope keeps all evidence passages (shortened) and its top hits in order",
        _valid_json_within(out, 8000) and len(ev) == 8 and all(f"FINDING-{i}" in e["text"] for i, e in enumerate(ev))
        and hits and hits[0]["title"] == "hit 0",
        f"evidence={len(ev)} hits={len(hits)} note={parsed.get('_truncated')}",
    )


def test_drop_mode_is_the_old_cutter() -> bool:
    result = {"evidence": [{"text": "e" * 2000} for _ in range(8)], "results": [{"t": "x"}]}
    os.environ["MUNIN_TOOL_RESULT_CUT"] = "drop"
    try:
        parsed = json.loads(truncate_tool_result(result, limit=8000))
    finally:
        os.environ["MUNIN_TOOL_RESULT_CUT"] = "shorten"
    return _check("MUNIN_TOOL_RESULT_CUT=drop keeps the old behaviour (largest list cut from the end)",
                  len(parsed["evidence"]) < 8 and all(len(e["text"]) == 2000 for e in parsed["evidence"]))


def test_huge_bare_string_wraps() -> bool:
    out = truncate_tool_result("w" * 50000, limit=8000)
    parsed_ok = _valid_json_within(out, 8000)
    return _check(
        "a huge bare string result wraps to valid JSON within limit",
        parsed_ok and json.loads(out).get("_truncated") is True,
    )


# ---------------------------------------------------------------------------
# Invariant sweep
# ---------------------------------------------------------------------------

def test_all_outputs_are_valid_json_within_limit() -> bool:
    """The core guarantee, swept across a range of shapes and limits."""
    cases = [
        {"a": 1},
        [1, 2, 3],
        {"results": [{"k": "v" * 100} for _ in range(500)]},
        {"text": "t" * 99999},
        ["item" * 5000 for _ in range(10)],
        "plain",
        12345,
    ]
    ok = True
    for c in cases:
        for limit in (500, 2000, 8000):
            out = truncate_tool_result(c, limit=limit)
            if not _valid_json_within(out, limit):
                ok = False
                print(f"  FAIL: shape={type(c).__name__} limit={limit} "
                      f"len(out)={len(out)}")
    return _check(
        "every output is valid JSON within the limit (shape x limit sweep)",
        ok,
    )


# ---------------------------------------------------------------------------
# Lean search envelopes (Phase 2.1)
# ---------------------------------------------------------------------------

WEB = {
    "results": [
        {"sid": "S1", "title": "Solid-State NMR 31P PRE...", "url": "https://x/1",
         "snippet": "PRE is used ...", "engine": "yandex", "matched_by": 3,
         "metadata_available": True,
         "bibliographic": {"title": "Solid-State NMR 31P PRE Membrane Protein Depth",
                           "authors": ["A", "B", "C", "D", "E", "F"], "year": 2014,
                           "journal": "J Phys Chem B", "doi": "10.1/jp", "pmid": "1"},
         "authors": ["A", "B", "C", "D", "E", "F"], "year": 2014, "doi": "10.1/jp"},
        {"sid": "S2", "title": "Plain page", "url": "https://x/2", "snippet": "s",
         "engine": "bing", "matched_by": 1, "metadata_available": False},
    ],
    "queries_executed": ["q1", "q2"], "engines_unresponsive": [], "total_hits": 40,
}

SEARCH_ENV = {
    "ranked": [{"sid": f"S{i}", "source_type": "corpus_paper", "title": f"P{i}",
                "doi": f"10.1/{i}", "snippet": "abc", "score": 0.8312, "relevance": 0.8312,
                "year": 2000, "authors": ["X", "Y", "Z", "W", "V"]} for i in range(12)],
    "evidence": [{"ref": "S0", "quote": "FINDING " * 50}],
    "answers": None, "coverage_note": None, "thin_evidence": False, "escalated": False,
    "counts": {"corpus_paper": 12}, "trace": {"trace_id": "t", "outcome": "resolved"},
}


def test_lean_web_search() -> bool:
    out = lean_result("web_search", WEB)
    h0, h1 = out["results"]
    ok = (len(out["results"]) == 2 and "queries_executed" not in out
          and "engines_unresponsive" not in out and out["total_hits"] == 40
          and not any(k in h for h in (h0, h1) for k in ("engine", "matched_by",
                                                         "metadata_available", "bibliographic"))
          and h0["sid"] == "S1" and h0["title"].endswith("Depth")
          and h0["journal"] == "J Phys Chem B" and len(h0["authors"]) == 6
          and h0["doi"] == "10.1/jp" and h1["title"] == "Plain page"
          and WEB["results"][0]["engine"] == "yandex")  # input untouched
    return _check("lean web_search: bookkeeping dropped, bibliographic merged, hits, "
                  "ids and full authors kept", ok, json.dumps(out)[:400])


def test_lean_search() -> bool:
    out = lean_result("search", SEARCH_ENV)
    failed = lean_result("search", {**SEARCH_ENV, "trace": {"outcome": "not_found"},
                                    "thin_evidence": True})
    ok = (len(out["ranked"]) == 12 and "trace" not in out and "outcome" not in out
          and not any(k in out for k in ("answers", "coverage_note", "thin_evidence", "escalated"))
          and "score" not in out["ranked"][0] and out["ranked"][0]["relevance"] == 0.83
          and len(out["ranked"][0]["authors"]) == 5 and out["evidence"] == SEARCH_ENV["evidence"]
          and failed["outcome"] == "not_found" and failed["thin_evidence"] is True)
    return _check("lean search: score/trace/empty fields dropped, a non-resolved outcome "
                  "and thin_evidence kept, evidence untouched", ok, json.dumps(out)[:400])


def test_lean_other_tools_and_off_switch() -> bool:
    other = {"stdout": "x", "error": None, "engine": "keep"}
    os.environ["MUNIN_LEAN_RESULTS"] = "off"
    try:
        off = lean_result("web_search", WEB)
    finally:
        del os.environ["MUNIN_LEAN_RESULTS"]
    return _check("lean_result leaves other tools and the off switch alone",
                  lean_result("calculate", other) is other and off is WEB
                  and lean_result("search", "not a dict") == "not a dict")


def test_lean_is_smaller_and_still_fits() -> bool:
    full = truncate_tool_result(WEB)
    lean = truncate_tool_result(lean_result("web_search", WEB))
    return _check("lean web_search serialises smaller and valid",
                  len(lean) < len(full) and _valid_json_within(lean, 8000))


def test_lean_run_python() -> bool:
    r = {"stdout": "ok", "conversation_id": "c1", "code_sha": "ab12", "exec_seq": 3,
         "edit_hint": "use edit_python",
         "artifacts": [{"id": "a1", "filename": "f.png", "sha256": "ff",
                        "display_url": "/api/artifacts/c1/a1", "external_url": "https://x/f.png",
                        "registered_artifact_id": "art_1", "figure_summary": "line plot"}]}
    out = lean_result("run_python", r)
    art = out["artifacts"][0]
    ed = lean_result("edit_python", {"stdout": "", "resulting_code": "print(1)", "code_sha": "x"})
    no_ext = lean_result("run_python", {"artifacts": [{"id": "a", "display_url": "/d"}]})
    return _check("lean run_python drops ids the model never uses, keeps what it links and edits",
                  "conversation_id" not in out and "code_sha" not in out and out["exec_seq"] == 3
                  and out["edit_hint"] and set(art) == {"id", "filename", "external_url",
                  "registered_artifact_id", "figure_summary"}
                  and ed == {"stdout": "", "resulting_code": "print(1)"}
                  and no_ext["artifacts"][0]["display_url"] == "/d"
                  and r["conversation_id"] == "c1" and "sha256" in r["artifacts"][0])


def test_lean_compile_latex() -> bool:
    tex = {"id": "t", "filename": "main.tex", "display_url": "/d/t", "external_url": "https://x/t"}
    pdf = {"id": "p", "filename": "main.pdf", "display_url": "/d/p", "external_url": "https://x/p"}
    ok = {"success": True, "errors": [], "log_tail": "L" * 50, "stdout_tail": "S" * 50,
          "tex_artifact": dict(tex), "pdf_artifact": dict(pdf), "artifacts": [dict(tex), dict(pdf)],
          "conversation_id": "c"}
    bad = {**ok, "success": False, "errors": [{"line": 3, "message": "Undefined"}],
           "pdf_artifact": None, "artifacts": [dict(tex)]}
    o, b = lean_result("compile_latex", ok), lean_result("compile_latex", bad)
    return _check("lean compile_latex: no duplicate artifact list, logs only on failure",
                  set(o) == {"success", "errors", "tex_artifact", "pdf_artifact"}
                  and "display_url" not in o["pdf_artifact"]
                  and b["log_tail"] == "L" * 50 and "stdout_tail" not in b
                  and "artifacts" not in b and bool(b["errors"]))


def test_lean_artifact_rows() -> bool:
    r = {"artifacts": [{"id": "a", "title": "T", "created_at": "2026", "updated_at": "2026",
                        "conversation_id": "c", "latest_version": 2}], "total": 1}
    out = lean_result("list_artifacts", r)
    up = lean_result("update_artifact", {"id": "a", "version": 3, "updated_at": "z",
                                         "conversation_id": "c"})
    return _check("lean artifact tools drop row timestamps and the conversation id",
                  out == {"artifacts": [{"id": "a", "title": "T", "latest_version": 2}], "total": 1}
                  and up == {"id": "a", "version": 3})


def test_lean_code_is_off_by_default() -> bool:
    r = {"stdout": "ok", "conversation_id": "c1", "code_sha": "ab"}
    return _check("code-tool projection is off unless MUNIN_LEAN_CODE=on",
                  lean_result("run_python", r) is r)


def _code_on(fn):
    def run() -> bool:
        os.environ["MUNIN_LEAN_CODE"] = "on"
        try:
            return fn()
        finally:
            del os.environ["MUNIN_LEAN_CODE"]
    run.__name__ = fn.__name__
    return run


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

TESTS = [
    test_small_result_passes_through,
    test_scalars_handled,
    test_dict_with_list_trims_items,
    test_bare_list_trims_items,
    test_huge_string_field_wraps,
    test_oversized_single_item_dropped_to_empty_list,
    test_emptied_list_still_oversized_wraps,
    test_evidence_survives_a_search_envelope,
    test_drop_mode_is_the_old_cutter,
    test_huge_bare_string_wraps,
    test_all_outputs_are_valid_json_within_limit,
    test_lean_web_search,
    test_lean_search,
    test_lean_other_tools_and_off_switch,
    test_lean_is_smaller_and_still_fits,
    _code_on(test_lean_run_python),
    _code_on(test_lean_compile_latex),
    _code_on(test_lean_artifact_rows),
    test_lean_code_is_off_by_default,
]


def main() -> int:
    passed = 0
    failed = 0
    for t in TESTS:
        try:
            ok = t()
        except Exception:
            ok = False
            print(f"[FAIL] {t.__name__} - exception:")
            traceback.print_exc()
        passed += int(ok)
        failed += int(not ok)
    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
