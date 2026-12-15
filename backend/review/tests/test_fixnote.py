"""Fix notes (REVIEW-LOOP-PLAN.md 10e step 1): the read-only tool loop and the worker rules."""
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from munin_review import act, decisions, fixnote

from test_act import EVENING, MORNING, actions, dec, packet, row, week  # noqa: F401


NOTE = {"kind": "harness_fix", "summary": "The edit tool's failure is not passed on.",
        "cause": "chat_service drops the error", "locations": [{"path": "backend/retrieval/chat_service.py",
                                                               "line": 2, "why": "error swallowed"}],
        "change": "surface the error", "tests": ["test_edit_error_surfaces"], "cases": ["uf-r2026W50_1"],
        "risk": "low", "measurable_by_replay": True, "hands_off": False, "confidence": "medium"}


def tool_use(name, args, i):
    return SimpleNamespace(type="tool_use", name=name, input=args, id=f"tu_{i}")


class FakeAgent:
    """Replies with scripted content lists; records each request."""

    def __init__(self, *turns, usage=(10000, 500)):
        self.turns = list(turns)
        self.calls = []
        self.usage = usage
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        if "tools" not in kw:   # a case draft (a Fix also drafts a case): reject it, cheaply
            reply = {"keep": False, "reject_reason": "test", "case": {}}
            return SimpleNamespace(stop_reason="end_turn", stop_details=None,
                                   usage=SimpleNamespace(input_tokens=0, output_tokens=0),
                                   content=[SimpleNamespace(type="text", text=json.dumps(reply))])
        self.calls.append(json.loads(json.dumps(kw["messages"], default=lambda o: o.__dict__)))
        content = self.turns.pop(0)
        stop = "tool_use" if any(b.type == "tool_use" for b in content) else "end_turn"
        return SimpleNamespace(stop_reason=stop, stop_details=None, content=content,
                               usage=SimpleNamespace(input_tokens=self.usage[0], output_tokens=self.usage[1],
                                                     cache_creation_input_tokens=0, cache_read_input_tokens=0))


@pytest.fixture
def src(tmp_path):
    root = tmp_path / "src"
    (root / "backend" / "retrieval").mkdir(parents=True)
    (root / "backend" / "retrieval" / "chat_service.py").write_text("def edit():\n    swallow_error()\n    return 'ok'\n")
    (root / "backend" / "review").mkdir()
    (root / "backend" / "review" / "hands-off.txt").write_text("# comment\nfrontend/webui/src/*\n")
    (root / "COMMIT").write_text("abc1234\n")
    (tmp_path / "secret.txt").write_text("outside")
    return root


# -- the snapshot ---------------------------------------------------------------------------------

def test_snapshot_tools_read_inside_and_refuse_outside(src):
    s = fixnote.Snapshot(src)
    assert "backend/" in s.list_dir(".")
    assert s.read_file("backend/retrieval/chat_service.py", 2, 2) == "2:     swallow_error()\n(lines 2-2 of 3)"
    assert s.grep("swallow", ".", "*.py") == "backend/retrieval/chat_service.py:2: swallow_error()"
    for bad in ("../secret.txt", "/../secret.txt", "backend/../../secret.txt"):
        with pytest.raises(ValueError, match="outside"):
            s.read_file(bad)
    with pytest.raises(ValueError, match="bad pattern"):
        s.grep("(")
    (src / "link").symlink_to(src.parent / "secret.txt")
    with pytest.raises(ValueError, match="outside"):
        s.read_file("link")


def test_hands_off_and_commit(src):
    assert fixnote.hands_off(src) == ["frontend/webui/src/*"]
    assert fixnote.commit_of(src) == "abc1234"


# -- the loop -------------------------------------------------------------------------------------

def test_note_loop_runs_tools_then_submits(src):
    agent = FakeAgent(
        [tool_use("grep", {"pattern": "swallow"}, 1), tool_use("read_file", {"path": "../secret.txt"}, 2)],
        [tool_use("submit_note", NOTE, 3)])
    res = fixnote.write_note(agent, src, {"category": "claimed_action"}, packet(), [{"id": "uf-r2026W50_1"}])
    assert res["step"] == "noted" and res["note"] == NOTE and res["commit"] == "abc1234" and res["turns"] == 2
    assert res["cost_usd"] == round(2 * (10000 * 4 + 500 * 20) / 1e6, 4)
    first = agent.calls[0][0]["content"]
    assert "frontend/webui/src/*" in first and "abc1234" in first and "uf-r2026W50_1" in first
    results = agent.calls[1][-1]["content"]
    assert "chat_service.py:2" in results[0]["content"]
    assert results[1]["is_error"] and "outside" in results[1]["content"]


def test_note_loop_nudges_once_then_fails(src):
    text = SimpleNamespace(type="text", text="I think it is the tool.")
    assert fixnote.write_note(FakeAgent([text], [tool_use("submit_note", NOTE, 1)]), src, {}, packet(), [])["step"] == "noted"
    res = fixnote.write_note(FakeAgent([text], [text]), src, {}, packet(), [])
    assert res["step"] == "note_failed" and res["detail"] == "no note submitted"


def test_note_loop_stops_at_the_budget(src):
    grep = [tool_use("grep", {"pattern": "x"}, 1)]
    agent = FakeAgent(*[grep] * 10, usage=(280000, 1000))     # $1.14 per turn: warned after 1, stopped after 2
    res = fixnote.write_note(agent, src, {}, packet(), [], budget=1.50)
    assert res["step"] == "note_failed" and "budget" in res["detail"] and res["turns"] == 2
    warned = agent.calls[1][-1]["content"][-1]
    assert warned["type"] == "text" and "submit_note" in warned["text"]


def test_note_loop_turn_cap_and_refusal(src):
    grep = [tool_use("grep", {"pattern": "x"}, 1)]
    assert fixnote.write_note(FakeAgent(*[grep] * 5), src, {}, packet(), [], max_turns=3)["detail"] == "no note after 3 turns"
    refusing = FakeAgent([])
    refusing.create = lambda **kw: SimpleNamespace(stop_reason="refusal", content=[], stop_details=SimpleNamespace(category="cyber"),
                                                   usage=SimpleNamespace(input_tokens=1, output_tokens=1))
    refusing.beta = SimpleNamespace(messages=SimpleNamespace(create=refusing.create))
    assert fixnote.write_note(refusing, src, {}, packet(), [])["detail"] == "refused (cyber)"


# -- the worker -----------------------------------------------------------------------------------

@pytest.fixture
def wenv(tmp_path, src):
    out, store, docs = tmp_path / "reviews", tmp_path / "store", tmp_path / "user_docs"
    (store / "staging" / "review").mkdir(parents=True)
    (store / "cases").mkdir()
    (store / "cases" / "uf-001.json").write_text(json.dumps(
        {"id": "uf-001", "category": "wrong_fact", "tier": "rubric", "checks": [], "rubric": ["r"], "turns": [{"text": "user words"}]}))
    (store / "cases" / "uf-002.json").write_text(json.dumps({"id": "uf-002", "category": "code_error"}))
    docs.mkdir()
    return SimpleNamespace(out=out, store=store, docs=docs, src=src)


def notes(e, label="2026-W50"):
    return decisions.read_jsonl(e.out / label / "notes.jsonl")


def run(e, client, now=MORNING, **kw):
    return act.run_pass(e.out, e.store, e.docs, client=client, base="http://x", api_key=None, now=now,
                        window="19:00-01:30", src=e.src, **kw)


def test_fix_decision_gets_one_note_redone_on_a_new_decision(wenv):
    week(wenv.out, "2026-W50", [row()], [dec(action="fix")], {"abcd1234": packet()})
    agent = FakeAgent([tool_use("submit_note", NOTE, 1)], [tool_use("submit_note", NOTE, 2)])
    assert run(wenv, agent) == {"noted": 1, "rejected": 1}, "a Fix also drafts a case"
    a = notes(wenv)[-1]
    assert a["finding"] == "abcd1234:5" and a["note"]["kind"] == "harness_fix" and a["commit"] == "abc1234"
    intro = agent.calls[0][0]["content"]
    assert '"uf-001"' in intro and "uf-002" not in intro, "linked cases are this kind only"
    assert "user words" not in intro.split("packet:")[0], "case turns are never sent"
    assert run(wenv, agent) == {}, "one note per decision"
    decisions.append(wenv.out / "2026-W50" / "decisions.jsonl", dec(action="fix", at="2026-12-15T11:00:00+00:00"))
    assert run(wenv, agent) == {"noted": 1, "rejected": 1}, "a new decision redoes both"


def test_group_fix_is_one_note_with_the_group_turns(wenv):
    rows = [row(turn=t) for t in (3, 5, 9)]
    decs = [dict(dec(f"abcd1234:{t}", "fix"), group="abcd1234:5") for t in (5, 3, 9)]
    week(wenv.out, "2026-W50", rows, decs, {"abcd1234": packet()})
    agent = FakeAgent([tool_use("submit_note", NOTE, 1)])
    assert run(wenv, agent) == {"noted": 1, "rejected": 1}
    assert [a["finding"] for a in notes(wenv)] == ["abcd1234:5"] and [a["finding"] for a in actions(wenv)] == ["abcd1234:5"]
    assert '"group_turns": [3, 5, 9]' in agent.calls[0][0]["content"]


def test_notes_per_pass_no_key_and_no_snapshot(wenv):
    week(wenv.out, "2026-W50", [row(turn=t) for t in (1, 3, 5)], [dec(f"abcd1234:{t}", "fix") for t in (1, 3, 5)],
         {"abcd1234": packet()})
    assert run(wenv, None) == {"note_failed": 3, "draft_failed": 3}
    assert run(wenv, None) == {}, "the missing key is recorded once"
    agent = FakeAgent(*[[tool_use("submit_note", NOTE, i)] for i in range(3)])
    for t in (1, 3, 5):
        decisions.append(wenv.out / "2026-W50" / "decisions.jsonl", dec(f"abcd1234:{t}", "fix", at="2026-12-15T11:00:00+00:00"))
    assert run(wenv, agent, max_notes=2) == {"noted": 2, "rejected": 3}
    wenv.src = wenv.src.parent / "missing"
    assert run(wenv, agent) == {"note_failed": 1}
    assert notes(wenv)[-1]["detail"] == "no source snapshot (run deploy.sh review)"


def test_weekly_budget_holds_drafts_too(wenv):
    w = week(wenv.out, "2026-W50", [row(turn=3)], [dec("abcd1234:3", "case")], {"abcd1234": packet()})
    recent = (MORNING - dt.timedelta(days=2)).astimezone(dt.timezone.utc).isoformat()
    decisions.append(w / "actions.jsonl", {"finding": "old", "step": "promoted", "at": recent, "cost_usd": 19.5})
    from test_act import FakeClaude
    assert run(wenv, FakeClaude(), weekly_budget=19) == {}, "over the cap: the draft waits"
    assert actions(wenv)[-1]["finding"] == "old"


def test_budget_cap_waits_once(wenv):
    w = week(wenv.out, "2026-W50", [row(turn=1)], [dec("abcd1234:1", "fix")], {"abcd1234": packet()})
    recent = (MORNING - dt.timedelta(days=2)).astimezone(dt.timezone.utc).isoformat()
    decisions.append(w / "actions.jsonl", {"finding": "old", "step": "promoted", "at": recent, "cost_usd": 25})
    agent = FakeAgent([tool_use("submit_note", NOTE, 1)])
    assert run(wenv, agent) == {"note_waiting": 1}, "the case draft waits too"
    assert run(wenv, agent) == {}, "waiting is recorded once"
    later = MORNING + dt.timedelta(days=6)
    assert run(wenv, agent, now=later) == {"noted": 1, "rejected": 1}, "old spend falls out of the 7 days"


def test_case_then_fix_keeps_the_case_and_adds_a_note(wenv):
    w = week(wenv.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    decisions.append(w / "actions.jsonl", {"finding": "abcd1234:5", "step": "drafted", "case_id": "uf-r2026W50_1",
                                           "at": "2026-12-15T10:05:00+00:00", "decision_at": "2026-12-15T10:00:00+00:00"})
    (wenv.store / "staging" / "review" / "uf-r2026W50_1.json").write_text(json.dumps({"id": "uf-r2026W50_1", "category": "wrong_fact"}))
    decisions.append(w / "decisions.jsonl", dec(action="fix", at="2026-12-15T11:00:00+00:00"))
    agent = FakeAgent([tool_use("submit_note", NOTE, 1)])
    assert run(wenv, agent) == {"noted": 1}, "the case stays"
    assert (wenv.store / "staging" / "review" / "uf-r2026W50_1.json").exists()
    assert '"uf-r2026W50_1"' in agent.calls[0][0]["content"].split("hands-off")[0], "its own case comes first"


def test_case_retired_by_the_old_fix_rule_comes_back(wenv):
    """2026-12-15: before Fix meant case + note, a Fix click retired the case."""
    w = week(wenv.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    retired = wenv.store / "staging" / "review" / "retired"
    retired.mkdir()
    (retired / "uf-r2026W50_1.json").write_text(json.dumps({"id": "uf-r2026W50_1", "category": "wrong_fact", "rubric": ["r"]}))
    for rec in ({"step": "drafted", "case_id": "uf-r2026W50_1", "at": "2026-12-15T10:05:00+00:00"},
                {"step": "retired", "case_id": "uf-r2026W50_1", "at": "2026-12-15T11:05:00+00:00"},
                {"step": "noted", "note": NOTE, "at": "2026-12-15T11:06:00+00:00", "decision_at": "2026-12-15T11:00:00+00:00"}):
        decisions.append(w / "actions.jsonl", {"finding": "abcd1234:5", **rec})
    decisions.append(w / "decisions.jsonl", dec(action="fix", at="2026-12-15T11:00:00+00:00"))
    assert run(wenv, FakeAgent()) == {"drafted": 1}, "restored, and the old note still counts"
    assert (wenv.store / "staging" / "review" / "uf-r2026W50_1.json").exists()
