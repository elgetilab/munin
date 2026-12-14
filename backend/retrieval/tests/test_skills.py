"""Skills store, code-side selector and the guide tool (MUNIN_SKILLS, Phase 3.6)."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
RETRIEVAL = HERE.parent
sys.path.insert(0, str(RETRIEVAL))

import skills  # noqa: E402

STORE = HERE.resolve().parents[1] / "config" / "skills"


def _md(name, desc="Does a thing.", triggers="", body="Body text."):
    return f"---\nname: {name}\ndescription: {desc}\n{triggers}---\n{body}\n"


def _write(root, name, **kw):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(_md(name, **kw))
    return d


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("MUNIN_SKILLS_PATH", str(tmp_path))
    skills._reset_cache()
    yield tmp_path
    skills._reset_cache()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("MUNIN_SKILLS", "on")


# -- front matter ---------------------------------------------------------------

def test_parse_front_matter(tmp_path):
    folder = tmp_path / "x"
    folder.mkdir()
    (folder / "detail.md").write_text("more")
    (folder / "image.png").write_bytes(b"\x89PNG")
    text = _md("latex", desc="  Writing   LaTeX. ", triggers=(
        "# Source: somewhere.py\n"
        "triggers:\n  extensions: [tex, .BIB]\n  mime: [Application/X-TeX]\n"
        "  keywords: ['\\bbeamer\\b']\n  tools: [compile_latex]\n"), body="Line one.\n\nLine two.")
    s = skills.parse_skill(text, str(folder))
    assert s.name == "latex"
    assert s.description == "Writing LaTeX."
    assert s.extensions == (".tex", ".bib")
    assert s.mimes == ("application/x-tex",)
    assert s.tools == ("compile_latex",)
    assert s.keywords[0].search("A BEAMER deck")
    assert s.body == "Line one.\n\nLine two."
    assert s.files == ("detail.md",)          # only text detail files


@pytest.mark.parametrize("text", [
    "no front matter",
    _md("Bad Name"),
    _md("ok", desc=""),
    _md("ok", triggers="triggers:\n  keywords: ['(unclosed']\n"),
    _md("ok", triggers="triggers: [a, b]\n"),
    "---\nname: ok\ndescription: d\n---\n   \n",
])
def test_parse_rejects_malformed(text):
    with pytest.raises(ValueError):
        skills.parse_skill(text)


def test_load_skips_broken_and_missing(store):
    _write(store, "good")
    (store / "bad").mkdir()
    (store / "bad" / "SKILL.md").write_text("no front matter")
    (store / "empty").mkdir()
    assert list(skills.load_skills()) == ["good"]
    assert skills.load_skills(str(store / "nowhere")) == {}


def test_store_path_follows_config_dir(monkeypatch):
    monkeypatch.delenv("MUNIN_SKILLS_PATH", raising=False)
    monkeypatch.delenv("MUNIN_CONFIG_DIR", raising=False)
    assert skills.store_path() == "/app/config/skills"
    monkeypatch.setenv("MUNIN_CONFIG_DIR", "/etc/munin")
    assert skills.store_path() == "/etc/munin/skills"
    monkeypatch.setenv("MUNIN_SKILLS_PATH", "/x/skills")
    assert skills.store_path() == "/x/skills"


# -- the shipped skills ------------------------------------------------------------

def test_shipped_skills_parse_and_stay_small():
    found = skills.load_skills(str(STORE))
    assert set(found) == {"labkit", "latex", "citations", "epr"}
    for s in found.values():
        raw = (STORE / s.name / "SKILL.md").read_text()
        assert "# Source:" in raw, s.name             # cites where the text comes from
        assert len(s.body) / 4 <= 800, s.name          # about 800 tokens at most
        assert "\u2014" not in raw, s.name   # no em-dashes
        assert len(s.description.splitlines()) == 1


@pytest.mark.parametrize("atts, text, tools, want", [
    ([{"filename": "paper.tex"}], "", [], ["latex"]),
    ([{"filename": "sample.DSC"}], "", [], ["epr"]),
    ([], "Give me BibTeX for 10.1000/xyz", [], ["citations"]),
    ([], "fit a 4PL and report the EC50", [], ["labkit"]),
    ([], "make a beamer deck", [], ["latex"]),
    ([], "", ["export_citations"], ["citations"]),
    ([], "what is the capital of France?", [], []),
])
def test_shipped_selection(atts, text, tools, want):
    found = skills.load_skills(str(STORE))
    assert [m.name for m in skills.select(found, atts, text, tools)] == want


# -- selector ------------------------------------------------------------------

def _three(store):
    _write(store, "alpha", triggers="triggers:\n  extensions: [.tex]\n")
    _write(store, "beta", triggers="triggers:\n  keywords: ['\\bbeta\\b']\n")
    _write(store, "gamma", triggers="triggers:\n  tools: [compile_latex]\n")
    return skills.load_skills()


def test_select_by_attachment_keyword_and_tool(store):
    found = _three(store)
    assert [m.name for m in skills.select(found, [{"filename": "a/b/Main.TEX"}], "", [])] == ["alpha"]
    assert [m.name for m in skills.select(found, [], "about BETA here", [])] == ["beta"]
    assert [m.name for m in skills.select(found, [], "", ["compile_latex"])] == ["gamma"]
    # attachment outranks tool outranks keyword
    got = skills.select(found, [{"filename": "x.tex"}], "beta", ["compile_latex"])
    assert [m.name for m in got] == ["alpha", "gamma", "beta"]
    assert got[0].reasons == ["attachment"]


def test_select_by_mime(store):
    _write(store, "m", triggers="triggers:\n  mime: [application/x-tex]\n")
    found = skills.load_skills()
    att = [{"filename": "noext", "content_type": "application/x-tex; charset=utf-8"}]
    assert [m.name for m in skills.select(found, att, "", [])] == ["m"]


def test_select_caps_at_three(store):
    for n in ("a1", "a2", "a3", "a4", "a5"):
        _write(store, n, triggers="triggers:\n  keywords: ['common']\n")
    found = skills.load_skills()
    got = skills.select(found, [], "common word", [])
    assert [m.name for m in got] == ["a1", "a2", "a3"]


# -- turn notes ------------------------------------------------------------------

def _note(conv, atts, text, calls=(), turn=None, **kw):
    return skills.turn_note(conv, atts, text, list(calls), turn or skills.TurnSkills(), **kw)


def test_clear_winner_body_goes_in_once_per_conversation(store):
    _write(store, "solo", triggers="triggers:\n  extensions: [.solo]\n  keywords: ['solo']\n",
           body="SOLO BODY")
    state = skills.SkillState()
    att = [{"filename": "x.solo"}]
    turn = skills.TurnSkills()
    first = _note("c1", att, "solo please", turn=turn, state=state)
    assert "SOLO BODY" in first and first.startswith("[Skill: solo")
    # the turn failed or was stopped: not committed, so the body comes again
    assert "SOLO BODY" in _note("c1", att, "solo", state=state)
    skills.commit(turn, "c1", state=state)
    # next turn of the same conversation: an index line, not the body again
    again = _note("c1", att, "solo again", state=state)
    assert "SOLO BODY" not in again and "solo:" in again and "guide(name=" in again
    # another conversation gets the body
    assert "SOLO BODY" in _note("c2", att, "solo", state=state)
    # Retry or Edit drops turns: the body may come again
    skills.forget("c1", state=state)
    assert "SOLO BODY" in _note("c1", att, "solo", state=state)


def test_clear_winner_needs_two_signals_and_a_lead():
    M = skills.Match
    assert skills.clear_winner([]) is None
    assert skills.clear_winner([M("a", 1, ["keyword"])]) is None
    assert skills.clear_winner([M("a", 3, ["attachment"])]) is None
    assert skills.clear_winner([M("a", 4, ["attachment", "keyword"])]).name == "a"
    assert skills.clear_winner([M("a", 3, ["tool", "keyword"])]).name == "a"
    assert skills.clear_winner([M("a", 4, ["attachment", "keyword"]),
                                M("b", 3, ["attachment"])]) is None
    assert skills.clear_winner([M("a", 4, ["attachment", "keyword"]),
                                M("b", 1, ["keyword"])]).name == "a"


@pytest.mark.parametrize("atts, text, body", [
    # data uploads with a matching request get the body
    ([{"filename": "cu.DSC"}, {"filename": "cu.DTA"}],
     "Please fit the data and give me g values", "epr"),
    ([{"filename": "dose.csv"}], "fit a 4PL and report the EC50", "labkit"),
    ([{"filename": "main.tex"}], "fix my beamer deck", "latex"),
    # a word alone or a file alone gives at most an index line
    ([], "Find recent papers on NMR relaxation of intrinsically disordered proteins", None),
    ([], "Summarise EPR studies of copper proteins", None),
    ([], "What is the g-value of a free electron?", None),
    ([], "what is the IC50 of imatinib in the literature", None),
    ([], "write this as a nature style paper", None),
    ([{"filename": "sample.spc"}], "do a baseline correction", None),
    ([{"filename": "titles.csv"}], "summarise these", None),
])
def test_shipped_body_only_on_corroborated_evidence(atts, text, body):
    found = skills.load_skills(str(STORE))
    note = _note("c", atts, text, state=skills.SkillState(), skills=found)
    if body is None:
        assert note is None or note.startswith("[Skills that may apply:"), note
    else:
        assert note.startswith(f"[Skill: {body},"), note


def test_several_matches_give_one_index_line(store):
    for n in ("a1", "a2", "a3", "a4"):
        _write(store, n, desc="x" * 200, triggers="triggers:\n  keywords: ['common']\n")
    note = _note("c", [], "common", state=skills.SkillState())
    assert note.count("\n") == 0
    assert note.count(": " + "x") == 3 and "a4" not in note
    assert len(note) / 4 <= 150                     # about 150 tokens


def test_nothing_repeats_within_a_turn(store):
    found = _three(store)
    turn = skills.TurnSkills()
    state = skills.SkillState()
    start = _note("c", [{"filename": "x.tex"}], "", turn=turn, state=state, skills=found)
    assert "alpha" in start
    assert _note("c", [{"filename": "x.tex"}], "", turn=turn, state=state, skills=found) is None
    # a tool call later in the turn adds only the new skill, as an index
    mid = _note("c", [{"filename": "x.tex"}], "", [{"name": "compile_latex"}],
                turn=turn, state=state, skills=found)
    assert "gamma" in mid and "alpha" not in mid


def test_a_guide_call_counts_as_shown(store):
    _write(store, "solo", triggers="triggers:\n  tools: [run_python]\n")
    calls = [{"name": "guide", "arguments": {"name": "solo"}}, {"name": "run_python", "arguments": {}}]
    assert _note("c", [], "", calls, state=skills.SkillState()) is None


def test_body_with_index_of_the_rest(store):
    _write(store, "top", triggers="triggers:\n  extensions: [.tex]\n  keywords: ['deck']\n",
           body="TOP BODY")
    _write(store, "weak", triggers="triggers:\n  keywords: ['deck']\n")
    note = _note("c", [{"filename": "a.tex"}], "a deck", state=skills.SkillState())
    assert note.startswith("[Skill: top") and "TOP BODY" in note
    assert note.splitlines()[-1].startswith("[Skills that may apply: weak:")


def test_empty_store_gives_no_note(store):
    assert _note("c", [{"filename": "x.tex"}], "latex") is None


def test_apply_after_tools_appends_to_last_tool_result(store, on):
    _three(store)
    msgs = [{"role": "user", "content": "q"},
            {"role": "tool", "tool_call_id": "1", "content": "r1"},
            {"role": "tool", "tool_call_id": "2", "content": "r2"}]
    unlocked: set = set()
    note = skills.apply_after_tools(msgs, "conv-after", [], "", [{"name": "compile_latex"}],
                                    skills.TurnSkills(), unlocked)
    assert note and msgs[2]["content"] == f"r2\n\n{note}" and msgs[1]["content"] == "r1"
    assert unlocked == {"guide"}


def test_apply_turn_start_adds_note_and_unlocks(store, on):
    _write(store, "both", triggers="triggers:\n  extensions: [.tex]\n  keywords: ['hi']\n")
    _write(store, "beta", triggers="triggers:\n  keywords: ['\\bbeta\\b']\n")
    unlocked: set = set()
    msg = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    out = skills.apply_turn_start(msg, "conv-start", [{"filename": "x.tex"}], "hi",
                                  skills.TurnSkills(), unlocked)
    assert out is not msg and len(out["content"]) == 2 and len(msg["content"]) == 1
    assert out["content"][1]["text"].startswith("[Skill: both")
    assert unlocked == {"guide"}
    plain = skills.apply_turn_start({"role": "user", "content": "beta?"}, "conv-start2",
                                    [], "beta?", skills.TurnSkills(), None)
    assert plain["content"].startswith("beta?\n\n[Skills that may apply: beta:")


# -- flag off ---------------------------------------------------------------------

def test_flag_off_changes_nothing(store, monkeypatch):
    monkeypatch.delenv("MUNIN_SKILLS", raising=False)
    _three(store)
    msg = {"role": "user", "content": "beta"}
    unlocked: set = set()
    assert skills.apply_turn_start(msg, "c", [{"filename": "x.tex"}], "beta",
                                   skills.TurnSkills(), unlocked) is msg
    msgs = [{"role": "tool", "tool_call_id": "1", "content": "r"}]
    assert skills.apply_after_tools(msgs, "c", [], "", [{"name": "compile_latex"}],
                                    skills.TurnSkills(), unlocked) is None
    assert msgs == [{"role": "tool", "tool_call_id": "1", "content": "r"}]
    assert unlocked == set()
    for v in ("off", "0", "", "no"):
        monkeypatch.setenv("MUNIN_SKILLS", v)
        assert not skills.enabled()


# -- guide ---------------------------------------------------------------------------

def test_guide_body_file_and_unknown(store):
    d = _write(store, "solo", body="THE BODY")
    (d / "more.md").write_text("DETAIL")
    out = skills.guide("solo", conv_id="cg")
    assert out["body"] == "THE BODY" and out["files"] == ["more.md"]
    assert skills.STATE.has("cg", "solo")          # no direct injection after a load
    assert skills.guide("solo", "more.md")["content"] == "DETAIL"
    bad = skills.guide("solo", "../solo/SKILL.md")
    assert "error" in bad and bad["files"] == ["more.md"]
    unknown = skills.guide("nope")
    assert "unknown skill" in unknown["error"] and unknown["available"] == ["solo"]
    assert skills.guide("")["available"] == ["solo"]


# -- catalog: the flag decides whether guide exists ---------------------------------

_PROBE = r"""
import contextvars, json, os, sys, types
sys.path.insert(0, ".")
if os.environ.get("PROBE_STUB_SKILLS"):
    # the pre-skills baseline: the only thing the other modules may use with
    # the flag off is enabled(); any other attribute would fail here
    stub = types.ModuleType("skills")
    stub.enabled = lambda: False
    sys.modules["skills"] = stub
import asyncio
import capabilities, chat_service, personas
from mcp import executor
from mcp._dispatch import registered_names, verify_dispatch_registry
from mcp.schemas import CORE_TOOLS, MCP_TOOLS
from mcp.context import current_unlocked_tools
from mcp.tools.tool_search import tool_search
verify_dispatch_registry()
def schema(pid, unlocked):
    def build():
        current_unlocked_tools.set(set(unlocked))
        return chat_service._openai_tools_schema(personas.get_persona(pid) or {"id": pid, "params": {}})
    return contextvars.copy_context().run(build)
print(json.dumps({
    "tools": MCP_TOOLS,
    "core": sorted(CORE_TOOLS),
    "registered": sorted(registered_names()),
    "schemas": {p: schema(p, []) for p in ("chat", "code", "research")},
    "unlocked": schema("research", ["guide"]),
    "capabilities": capabilities._tool_one_liners(),
    "call": asyncio.run(executor.execute_mcp_tool("guide", {"name": "nope"})),
    "search": {q: [m["name"] for m in asyncio.run(tool_search(q)).get("matches", [])]
               for q in ("compile latex document", "EPR fit", "export citations bibtex",
                         "load a skill guide")},
}))
"""


def _probe(flag, stub=False):
    env = {k: v for k, v in os.environ.items() if k not in ("MUNIN_SKILLS", "MUNIN_SKILLS_PATH")}
    if stub:
        env["PROBE_STUB_SKILLS"] = "1"
    if flag is not None:
        env["MUNIN_SKILLS"] = flag
    env["MUNIN_SKILLS_PATH"] = str(STORE)
    out = subprocess.run([sys.executable, "-c", _PROBE], cwd=str(RETRIEVAL), env=env,
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_catalog_flag_off_is_flag_on_without_guide():
    off, on_ = _probe(None), _probe("on")
    # flag off is the pre-skills catalog: same as with skills.py stubbed out
    assert json.dumps(_probe(None, stub=True), sort_keys=True) == json.dumps(off, sort_keys=True)
    assert "guide" not in off["tools"] and "guide" not in off["registered"]
    assert all(t["function"]["name"] != "guide" for v in off["schemas"].values() for t in v)
    assert "Unknown tool: guide" in str(off["call"].get("error"))
    # flag off: unlocking guide has no effect, the schema is the plain one
    assert off["unlocked"] == off["schemas"]["research"]
    # flag on: the same catalog plus guide, deferred (not core, not resident)
    on_tools = dict(on_["tools"])
    assert on_tools.pop("guide")["name"] == "guide"
    assert json.dumps(on_tools) == json.dumps(off["tools"])
    assert on_["core"] == off["core"] and "guide" not in on_["core"]
    assert on_["schemas"] == off["schemas"]
    assert [t["function"]["name"] for t in on_["unlocked"]][-1] == "guide"
    assert [c for c in on_["capabilities"] if not c.startswith("  - guide")] == off["capabilities"]
    assert sorted(set(on_["registered"]) - set(off["registered"])) == ["guide"]
    assert on_["call"]["available"] == ["citations", "epr", "labkit", "latex"]
    # tool_search never returns guide, so it ranks the same either way
    assert on_["search"] == off["search"]


# Every use of skills outside skills.py, other than enabled() and the inert
# TurnSkills() bookkeeping, sits under `if skills.enabled():`, so with the flag
# off no prompt or message changes.
_CALLERS = ("chat_service.py", "main.py", "mcp/schemas.py", "mcp/dispatchers.py")


def _is_enabled_test(node):
    return any(isinstance(n, ast.Attribute) and n.attr == "enabled"
               and isinstance(n.value, ast.Name) and n.value.id == "skills"
               for n in ast.walk(node))


@pytest.mark.parametrize("rel", _CALLERS)
def test_skills_uses_are_behind_the_flag(rel):
    tree = ast.parse((RETRIEVAL / rel).read_text())
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    uses = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name) and n.value.id == "skills"
            and n.attr not in ("enabled", "TurnSkills")]
    for n in uses:
        p, guarded = n, False
        while p in parents:
            child, p = p, parents[p]
            if isinstance(p, ast.If) and child is not p.test and _is_enabled_test(p.test):
                guarded = True
                break
        assert guarded, f"{rel}:{n.lineno} skills.{n.attr} is not behind skills.enabled()"
