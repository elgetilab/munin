"""The cases for the document tools can be run, and the measurement picks real codes."""
from pathlib import Path

import pytest

from munin_bench.docsearch import tool_cases, tools_check
from munin_bench.userfail import cases as cs, checks as ck


@pytest.fixture
def folder(tmp_path):
    before = set(cs.CHECKS)
    tool_cases.write(tmp_path)
    ck.load_check_file(Path(tool_cases.__file__).with_name("tool_checks.py"))
    yield tmp_path
    for name in set(cs.CHECKS) - before:
        del cs.CHECKS[name], ck._REGISTRY[name]


def test_every_case_is_valid_and_needs_a_tool(folder):
    found = cs.load_outside(folder, "dt")
    assert len(found) == 15
    for c in found:
        for path in c.attachment_paths(folder):
            # Shorter ones are put into the prompt whole (doc_outline.outline_threshold).
            assert path.suffix not in (".md", ".txt") or path.name == "shed.txt" or path.stat().st_size > 44_000, path


def test_the_check_sees_the_mode(folder):
    record = {"turns": [{"answer": "a", "tool_results": [{"name": "search_user_docs", "result": '{"mode": "exact", "searched": 2}'}]}]}
    got = ck.run_checks([{"type": "used_mode", "tool": "search_user_docs", "mode": m} for m in ("exact", "files")], record)
    assert [g["pass"] for g in got] == [True, False]


def test_codes():
    for query, code in (("delivery note 88-10472", "88-10472"), ("resolution FB-6/112", "FB-6/112"), ("batch LP-2212", "LP-2212"),
                        ("How long is the lunch break?", None), ("core time 10:00 to 15:00", None), ("in 2026", None)):
        assert tools_check.code_of(query) == code, query


def test_the_table_counts_only_who_was_asked():
    questions = [{"id": "a", "group": "de"}, {"id": "b", "group": "en"}]
    out = tools_check.table({"a": {"x": 1.0, "y": 0.0}, "b": {"x": 0.0}}, questions)
    assert "| x | 1 of 2 | 1 of 1 | 0 of 1 |" in out and "| y | 0 of 1 | 0 of 1 | 0 of 0 |" in out
