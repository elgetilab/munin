"""Phase 3: decisions, status from decisions, and the decision worker (act.py)."""
from __future__ import annotations

import datetime as dt
import hashlib
import http.server
import json
import sqlite3
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))

from munin_review import act, calibrate, decisions  # noqa: E402

TZ = act.TZ


def week(out: Path, label: str, rows: list[dict], decs: list[dict] = (), packets: dict = None) -> Path:
    w = out / label
    (w / "packets").mkdir(parents=True)
    (w / "metrics.json").write_text(json.dumps({"week": label, "triage": {"rows": rows}}))
    for d in decs:
        decisions.append(w / "decisions.jsonl", d)
    for conv, p in (packets or {}).items():
        (w / "packets" / f"{conv[:8]}.json").write_text(json.dumps(p))
    return w


def row(conv="abcd1234", turn=5, category="wrong_fact", judges=("qwen",)):
    return {"conv": conv, "turn": turn, "category": category, "severity": "high", "summary": "s",
            "expected": "e", "justified": "yes", "complaint_turn": turn + 1, "judges": list(judges)}


def dec(fid="abcd1234:5", action="case", at="2026-12-15T10:00:00+00:00", reason=None):
    return {"finding": fid, "action": action, "reason": reason, "by": "u1", "at": at}


def packet(conv="abcd1234-0000", doc=None):
    turns = [{"i": 4, "role": "user", "at": "2026-12-10T10:00:00", "text": "question"},
             {"i": 5, "role": "assistant", "at": "2026-12-10T10:01:00", "text": "wrong answer"},
             {"i": 6, "role": "user", "at": "2026-12-10T10:02:00", "text": "that is wrong"}]
    if doc:
        turns[0]["attachments"] = json.dumps([{"document_id": doc, "filename": "a.pdf"}])
    return {"conv": conv, "stratum": "real", "user": "U1", "signals": [], "turns": turns}


GOOD_CASE = {"category": "wrong_fact", "tier": "rubric", "egress": "off",
             "turns": [{"text": "question", "documents": []}],
             "checks": [{"type": "nonempty"}, {"type": "no_error_marker"}],
             "rubric": ["States the right value"], "truth": "the value is 3", "notes": "said 4"}


class FakeClaude:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        reply = self.replies.pop(0)
        return SimpleNamespace(stop_reason="end_turn", stop_details=None,
                               usage=SimpleNamespace(input_tokens=10000, output_tokens=1000),
                               content=[SimpleNamespace(type="text", text=json.dumps(reply))])


@pytest.fixture
def env(tmp_path):
    out, store, docs = tmp_path / "reviews", tmp_path / "store", tmp_path / "user_docs"
    (store / "staging").mkdir(parents=True)
    (store / "cases").mkdir()
    (store / "staging" / "CURATE.md").write_text("# Brief\nwrite a case\n")
    docs.mkdir()
    return SimpleNamespace(out=out, store=store, docs=docs)


EVENING = dt.datetime(2026, 12, 15, 20, 0, tzinfo=TZ)     # a Tuesday
MORNING = dt.datetime(2026, 12, 15, 10, 0, tzinfo=TZ)


def run(env, client, now=MORNING, **kw):
    kw.setdefault("src", env.out.parent / "no-src")   # hermetic: never the deployed snapshot
    kw.setdefault("base", "http://x")
    return act.run_pass(env.out, env.store, env.docs, client=client, api_key=None,
                        now=now, window="19:00-01:30", **kw)


def actions(env, label="2026-W50"):
    return decisions.read_jsonl(env.out / label / "actions.jsonl")


# -- decisions and status ------------------------------------------------------------------------

def test_prior_status_from_earlier_weeks_latest_wins(env):
    week(env.out, "2026-W48", [row(category="wrong_fact")], [dec(action="known", reason="tracked")])
    week(env.out, "2026-W49", [row(category="wrong_fact", turn=7), row(category="code_error", turn=9)],
         [dec("abcd1234:7", "case"), dec("abcd1234:9", "wrong")])
    week(env.out, "2026-W50", [row(category="tool_failure")], [dec(action="known", reason="x")])
    prior = decisions.prior_status(env.out, "2026-W50")
    assert prior == {"wrong_fact": {"status": "RECURRING", "ref": "2026-W49 abcd1234:7"}}, \
        "wrong is no status; the current week's own decisions do not count"
    assert decisions.status_of("code_error", prior) == ("NEW", None)


def test_undecided_and_decision_scores(env):
    w = week(env.out, "2026-W50", [row(judges=("qwen", "claude")), row(turn=9, judges=("claude",))],
             [dec(action="wrong"), dec(action="case", at="2026-12-15T11:00:00+00:00")])
    assert decisions.undecided(w) == 1
    scores = calibrate.decision_scores(env.out, "2026-W01", "2026-W52")
    assert scores == {"qwen": {"kept": 1, "wrong": 0, "kept_rate": 1.0},
                      "claude": {"kept": 1, "wrong": 0, "kept_rate": 1.0}}, "the last decision wins"


@pytest.mark.parametrize("when,ok", [
    (dt.datetime(2026, 12, 15, 18, 59), False), (dt.datetime(2026, 12, 15, 19, 0), True),
    (dt.datetime(2026, 12, 16, 1, 0), True), (dt.datetime(2026, 12, 16, 1, 30), False),
    (dt.datetime(2026, 12, 19, 12, 0), True),     # Saturday
    (dt.datetime(2026, 12, 19, 3, 0), False),     # Saturday, but vLLM is stopped
])
def test_replay_window(when, ok):
    assert act.in_window(when, "19:00-01:30") is ok


# -- drafting ------------------------------------------------------------------------------------

def test_case_decision_is_drafted_validated_and_staged(env):
    week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    claude = FakeClaude({"keep": True, "reject_reason": "", "case": GOOD_CASE})
    assert run(env, claude) == {"drafted": 1}
    a = actions(env)[-1]
    assert a["step"] == "drafted" and a["case_id"] == "uf-r2026W50_1" and a["rubric"] == ["States the right value"]
    staged = json.loads((env.store / "staging" / "review" / "uf-r2026W50_1.json").read_text())
    assert staged["source"]["review_week"] == "2026-W50" and staged["source"]["finding"] == "abcd1234:5"
    assert staged["source"]["conv"] == "abcd1234-0000" and staged["source"]["date"] == "2026-12-10"
    call = claude.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["fallbacks"] == "default"
    assert "write a case" in call["system"] and "without tools" in call["system"]
    assert "claimed_action" in call["output_config"]["format"]["schema"]["properties"]["case"]["properties"]["category"]["enum"]
    assert run(env, claude) == {}, "a staged case waits for the replay window"


def test_validation_failure_gets_one_retry_with_the_error(env):
    week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    bad = {**GOOD_CASE, "tier": "rubric", "rubric": []}
    claude = FakeClaude({"keep": True, "reject_reason": "", "case": bad},
                        {"keep": True, "reject_reason": "", "case": GOOD_CASE})
    run(env, claude)
    assert actions(env)[-1]["step"] == "drafted" and actions(env)[-1]["attempts"] == 2
    retry = claude.calls[1]["messages"]
    assert retry[1]["role"] == "assistant" and "rubric" in retry[2]["content"]


def test_two_validation_failures_are_recorded(env):
    week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    bad = {**GOOD_CASE, "rubric": []}
    run(env, FakeClaude(*[{"keep": True, "reject_reason": "", "case": bad}] * 2))
    a = actions(env)[-1]
    assert a["step"] == "draft_failed" and a["detail"].startswith("validation:")
    assert not (env.store / "staging" / "review" / "uf-r2026W50_1.json").exists()
    assert run(env, FakeClaude()) == {}, "no retry until the operator decides again"


def test_rejection_and_redecision(env):
    week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    run(env, FakeClaude({"keep": False, "reject_reason": "cannot verify the value", "case": GOOD_CASE}))
    assert actions(env)[-1]["step"] == "rejected"
    decisions.append(env.out / "2026-W50" / "decisions.jsonl", dec(at="2026-12-15T12:00:00+00:00"))
    run(env, FakeClaude({"keep": True, "reject_reason": "", "case": GOOD_CASE}))
    assert actions(env)[-1]["step"] == "drafted" and actions(env)[-1]["case_id"] == "uf-r2026W50_2"


PAPER, HIDDEN, FOREIGN, GONE = ("doc_0000000000a%d" % n for n in range(4))


class Service(http.server.BaseHTTPRequestHandler):
    """The retrieval service as far as the worker asks it which documents it may use."""
    asked: list = []
    status = 200

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.asked.append((self.path, self.headers["X-Munin-User"], body))
        self.send_response(self.status)
        self.end_headers()
        self.wfile.write(json.dumps({"documents": [
            {"document_id": PAPER}, {"document_id": HIDDEN, "withheld": True}, {"document_id": GONE}]}).encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def service():
    server = http.server.HTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Service.asked, Service.status = [], 200
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_attachments_are_copied_or_the_case_stops(env, service, monkeypatch):
    """Only what the service lists for the chat's owner, without the withheld mark,
    and only from that owner's folder."""
    db = env.out.parent / "chats.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE conversations (id TEXT, user_email TEXT)")
    con.execute("INSERT INTO conversations VALUES ('abcd1234-0000', 'Ann@Example.org')")
    con.commit()
    con.close()
    monkeypatch.setenv("REVIEW_CHATS_DB", str(db))
    for owner, doc in (("ann@example.org", PAPER), ("ann@example.org", HIDDEN), ("other", FOREIGN), ("other", GONE)):
        folder = env.docs / hashlib.sha256(owner.encode()).hexdigest()[:16] / doc
        folder.mkdir(parents=True)
        (folder / "paper.pdf").write_bytes(b"%PDF " + doc.encode())

    def case(doc):
        return {"keep": True, "reject_reason": "", "case": {
            **GOOD_CASE, "turns": [{"text": "question", "documents": [doc]}]}}
    wanted = {5: PAPER, 7: HIDDEN, 9: FOREIGN, 11: GONE, 13: "../x"}
    week(env.out, "2026-W50", [row(turn=n) for n in wanted], [dec(f"abcd1234:{n}") for n in wanted],
         {"abcd1234": packet(doc=PAPER)})
    run(env, FakeClaude(*map(case, wanted.values())), base=service)
    steps = {a["finding"]: a for a in actions(env)}
    assert steps["abcd1234:5"]["step"] == "drafted"
    assert (env.store / "files" / "uf-r2026W50_1" / "paper.pdf").read_bytes() == b"%PDF " + PAPER.encode()
    staged = json.loads((env.store / "staging" / "review" / "uf-r2026W50_1.json").read_text())
    assert staged["turns"][0]["attachments"] == ["files/uf-r2026W50_1/paper.pdf"]
    for n, doc in list(wanted.items())[1:]:
        assert steps[f"abcd1234:{n}"]["step"] == "needs_attachment" and doc in steps[f"abcd1234:{n}"]["detail"]
    assert Service.asked[0] == ("/mcp/call", "Ann@Example.org",
                                {"name": "list_documents", "arguments": {"limit": 200}})
    assert [p.name for p in (env.store / "files").rglob("*") if p.is_file()] == ["paper.pdf"]

    # No answer is a no.
    Service.status = 503
    assert act.find_document(env.docs, PAPER, "abcd1234-0000", service) is None
    assert act.find_document(env.docs, PAPER, "abcd1234-0000", "http://127.0.0.1:1") is None
    Service.status = 200
    assert act.find_document(env.docs, PAPER, "another chat", service) is None
    assert act.find_document(env.docs, PAPER, "abcd1234-0000", service)


def test_no_key_is_recorded_once(env):
    week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    run(env, None)
    run(env, None)
    assert [a["step"] for a in actions(env)] == ["draft_failed"] and actions(env)[0]["detail"] == "no Claude key"


def test_draft_cap_bounds_spend(env):
    rows = [row(turn=t) for t in (1, 3, 5)]
    week(env.out, "2026-W50", rows, [dec(f"abcd1234:{t}") for t in (1, 3, 5)], {"abcd1234": packet()})
    claude = FakeClaude(*[{"keep": True, "reject_reason": "", "case": GOOD_CASE}] * 3)
    assert run(env, claude, max_drafts=2) == {"drafted": 2}
    assert run(env, claude, max_drafts=2) == {"drafted": 1}


def test_wrong_language_maps_to_the_store_category(env):
    week(env.out, "2026-W50", [row(category="wrong_language")], [dec()], {"abcd1234": packet()})
    run(env, FakeClaude({"keep": True, "reject_reason": "", "case": {**GOOD_CASE, "category": "wrong_language"}}))
    # wrong_language is not in the store's enum, so a real draft names "language";
    # a stray one is mapped rather than failing validation
    staged = json.loads((env.store / "staging" / "review" / "uf-r2026W50_1.json").read_text())
    assert staged["category"] == "language"


# -- baseline, promotion, retirement -------------------------------------------------------------

class FakeRun:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)

    def replay(self, case, store, base, egress=None):
        o = self.outcomes.pop(0)
        return {"id": case.id, "turns": [{"answer": "x"}], "error": o.get("error"), "mech_pass": o.get("mech", True),
                "infra": o.get("infra")}

    @staticmethod
    def overlaps_stop(a, b):
        return False

    @staticmethod
    def infra_error(rec):
        return bool(rec.get("infra")) or (rec.get("error") or "").startswith("ConnectError")


class FakeJudge:
    def __init__(self, *passes):
        self.passes = list(passes)

    @staticmethod
    def make_client(key):
        return object()

    def judge_one(self, client, case, rec):
        return {"pass": self.passes.pop(0), "usage": {"input": 1000, "output": 100}}

    @staticmethod
    def cost_usd(usage, batch=True):
        return 0.01


def staged(env, monkeypatch, run_fake, judge_fake):
    week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    run(env, FakeClaude({"keep": True, "reject_reason": "", "case": GOOD_CASE}))
    real = act.baseline
    monkeypatch.setattr(act, "baseline", lambda cid, store, base, key: real(
        cid, store, base, key, run_mod=run_fake, judge_mod=judge_fake))


def test_clean_baseline_promotes_in_the_window(env, monkeypatch):
    staged(env, monkeypatch, FakeRun({}, {}, {"mech": False}), FakeJudge(True, False))
    assert run(env, None, now=EVENING) == {"promoted": 1}
    a = actions(env)[-1]
    assert (a["passes"], a["graded"], a["runs"]) == (1, 3, 3), "pass 1: mech+judge; 2: judge no; 3: mech no"
    assert (env.store / "cases" / "uf-r2026W50_1.json").exists()
    assert not (env.store / "staging" / "review" / "uf-r2026W50_1.json").exists()
    recs = (env.store / "runs" / "review-uf-r2026W50_1" / "records.jsonl").read_text().splitlines()
    assert len(recs) == 3
    assert run(env, None, now=EVENING) == {}


def test_outage_defers_and_errors_fail(env, monkeypatch):
    staged(env, monkeypatch, FakeRun({}, {"error": "ConnectError: down"}, {}), FakeJudge(True, True))
    assert run(env, None, now=EVENING) == {"baseline_deferred": 1}
    assert (env.store / "staging" / "review" / "uf-r2026W50_1.json").exists()


def test_replay_error_is_a_failed_baseline(env, monkeypatch):
    staged(env, monkeypatch, FakeRun({}, {"error": "RuntimeError: no conversation id"}, {}), FakeJudge(True, True))
    assert run(env, None, now=EVENING) == {"baseline_failed": 1}
    assert "no conversation id" in actions(env)[-1]["detail"]


def test_changed_decision_retires_the_case_and_back_again_restores_it(env):
    week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    run(env, FakeClaude({"keep": True, "reject_reason": "", "case": GOOD_CASE}))
    decisions.append(env.out / "2026-W50" / "decisions.jsonl", dec(action="wrong", at="2026-12-15T12:00:00+00:00"))
    assert run(env, None) == {"retired": 1}
    assert (env.store / "staging" / "review" / "retired" / "uf-r2026W50_1.json").exists()
    assert run(env, None) == {}
    decisions.append(env.out / "2026-W50" / "decisions.jsonl", dec(at="2026-12-15T13:00:00+00:00"))
    assert run(env, FakeClaude()) == {"drafted": 1}, "no new draft, no spend"
    a = actions(env)[-1]
    assert a["case_id"] == "uf-r2026W50_1" and a["detail"] == "restored from retired" and a["rubric"] == GOOD_CASE["rubric"]
    assert (env.store / "staging" / "review" / "uf-r2026W50_1.json").exists()
    # gone for good: drafted afresh
    decisions.append(env.out / "2026-W50" / "decisions.jsonl", dec(action="wrong", at="2026-12-15T14:00:00+00:00"))
    run(env, None)
    (env.store / "staging" / "review" / "retired" / "uf-r2026W50_1.json").unlink()
    decisions.append(env.out / "2026-W50" / "decisions.jsonl", dec(at="2026-12-15T15:00:00+00:00"))
    run(env, FakeClaude({"keep": True, "reject_reason": "", "case": GOOD_CASE}))
    assert actions(env)[-1]["case_id"] == "uf-r2026W50_2"


def test_known_does_nothing_and_fix_drafts_a_case_and_asks_for_a_note(env):
    week(env.out, "2026-W50", [row(), row(turn=9)], [dec(action="fix"), dec("abcd1234:9", "known", reason="r")],
         {"abcd1234": packet()})
    assert run(env, FakeClaude({"keep": True, "reject_reason": "", "case": GOOD_CASE})) == {"note_failed": 1, "drafted": 1}
    assert [(a["finding"], a["step"]) for a in actions(env)] == [("abcd1234:5", "drafted")]
    notes = decisions.read_jsonl(env.out / "2026-W50" / "notes.jsonl")
    assert [(n["finding"], n["detail"]) for n in notes] == [("abcd1234:5", "no source snapshot (run deploy.sh review)")]


def test_group_case_decision_drafts_one_case_from_the_first_finding(env):
    rows = [row(turn=t, category="claimed_action") for t in (1, 3, 5)]
    decs = [dict(dec(f"abcd1234:{t}"), group="abcd1234:3") for t in (3, 1, 5)]
    week(env.out, "2026-W50", rows, decs, {"abcd1234": packet()})
    claude = FakeClaude({"keep": True, "reject_reason": "", "case": GOOD_CASE})
    assert run(env, claude) == {"drafted": 1}
    assert [a["finding"] for a in actions(env)] == ["abcd1234:3"]
    assert run(env, claude) == {}, "the other members never draft"
    # Fix on the group keeps the case (and asks for a note); Known retires it
    w = env.out / "2026-W50"
    for t in (3, 1, 5):
        decisions.append(w / "decisions.jsonl", dict(dec(f"abcd1234:{t}", "fix", at="2026-12-15T11:00:00+00:00"),
                                                     group="abcd1234:3"))
    assert run(env, claude) == {"note_failed": 1}
    for t in (3, 1, 5):
        decisions.append(w / "decisions.jsonl", dict(dec(f"abcd1234:{t}", "known", at="2026-12-15T12:00:00+00:00",
                                                         reason="r"), group="abcd1234:3"))
    assert run(env, claude) == {"retired": 1}


def test_shortened_user_turns_are_read_back_in_full(env, tmp_path, monkeypatch):
    import sqlite3
    db = tmp_path / "chats.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE messages (conversation_id TEXT, index_in_conversation INT, content TEXT)")
    full = "head " + "x" * 9000 + " tail"
    con.execute("INSERT INTO messages VALUES (?, ?, ?)", ("abcd1234-0000", 4, full))
    con.commit()
    con.close()
    monkeypatch.setenv("REVIEW_CHATS_DB", str(db))
    p = packet()
    p["turns"][0]["text"] = "head [...9000 chars cut...] tail"
    # an old rejection on the shortened packet gets one retry with the full text
    w = week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": p})
    decisions.append(w / "actions.jsonl", {"finding": "abcd1234:5", "step": "rejected", "case_id": "uf-r2026W50_1",
                                           "detail": "the packet cuts the script", "at": "2026-12-15T10:05:00+00:00",
                                           "decision_at": "2026-12-15T10:00:00+00:00"})
    claude = FakeClaude({"keep": False, "reject_reason": "still not reproducible", "case": GOOD_CASE})
    assert run(env, claude) == {"rejected": 1}
    sent = claude.calls[0]["messages"][0]["content"]
    assert full in sent and "chars cut" not in sent.split("packet:")[1].split('"i": 5')[0]
    assert actions(env)[-1]["full_text"] == act.FULL_TEXT_VERSION
    assert run(env, claude) == {}, "one retry only"


def _chats_db(tmp_path, monkeypatch, rows):
    import sqlite3
    db = tmp_path / "chats.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE messages (conversation_id TEXT, index_in_conversation INT, content TEXT)")
    con.executemany("INSERT INTO messages VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()
    monkeypatch.setenv("REVIEW_CHATS_DB", str(db))


def test_shortened_assistant_turns_are_read_back_and_a_user_only_rejection_retries_once(env, tmp_path, monkeypatch):
    script = "library(ggplot2) " + "y" * 9000 + " ylim(0, 100)"
    _chats_db(tmp_path, monkeypatch, [("abcd1234-0000", 5, script)])
    p = packet()
    p["turns"][1]["text"] = "library(ggplot2) [...9000 chars cut...] ylim(0, 100)"
    w = week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": p})
    # rejected by the version that restored user turns only (full_text True)
    decisions.append(w / "actions.jsonl", {"finding": "abcd1234:5", "step": "rejected", "case_id": "uf-r2026W50_1",
                                           "detail": "the script is truncated", "full_text": True,
                                           "at": "2026-12-15T10:05:00+00:00", "decision_at": "2026-12-15T10:00:00+00:00"})
    claude = FakeClaude({"keep": True, "reject_reason": "", "case": GOOD_CASE})
    assert run(env, claude) == {"drafted": 1}
    assert script in claude.calls[0]["messages"][0]["content"]
    assert run(env, claude) == {}


def test_user_only_rejection_without_cut_assistant_turn_is_not_retried(env):
    p = packet()
    p["turns"][0]["text"] = "head [...9000 chars cut...] tail"
    w = week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": p})
    decisions.append(w / "actions.jsonl", {"finding": "abcd1234:5", "step": "rejected", "case_id": "uf-r2026W50_1",
                                           "detail": "no", "full_text": True,
                                           "at": "2026-12-15T10:05:00+00:00", "decision_at": "2026-12-15T10:00:00+00:00"})
    assert run(env, FakeClaude()) == {}


def test_full_turns_puts_the_failure_and_earlier_turns_before_later_ones(tmp_path, monkeypatch):
    # 47d14165:115: 190k of cut turns after the failure used the budget and
    # the assistant script at turn 111 stayed cut.
    monkeypatch.setattr(act, "MAX_FULL_TOTAL", 25000)
    _chats_db(tmp_path, monkeypatch, [("c-1", 1, "a" * 10000), ("c-1", 2, "b" * 10000),
                                      ("c-1", 3, "c" * 10000), ("c-1", 4, "d" * 10000)])
    cut = lambda ch: f"{ch} [...9990 chars cut...] {ch}"
    p = {"conv": "c-1", "turns": [{"i": 1, "role": "user", "text": cut("a")},
                                  {"i": 2, "role": "assistant", "text": cut("b")},
                                  {"i": 3, "role": "user", "text": cut("c")},
                                  {"i": 4, "role": "assistant", "text": cut("d")}]}
    out, changed = act.full_turns(p, focus=2)
    assert changed
    assert out["turns"][1]["text"] == "b" * 10000, "the failed turn first"
    assert out["turns"][0]["text"] == "a" * 10000, "then the turn before it"
    assert "chars cut" in out["turns"][2]["text"] and "chars cut" in out["turns"][3]["text"], "later turns last"


def test_full_turns_restores_latest_first_within_the_total_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "MAX_FULL_TOTAL", 15000)
    _chats_db(tmp_path, monkeypatch, [("c-1", 1, "a" * 10000), ("c-1", 2, "b" * 10000)])
    p = {"conv": "c-1", "turns": [{"i": 1, "role": "user", "text": "a [...9990 chars cut...] a"},
                                  {"i": 2, "role": "assistant", "text": "b [...9990 chars cut...] b"}]}
    out, changed = act.full_turns(p)
    assert changed
    assert out["turns"][1]["text"] == "b" * 10000, "the turn nearest the failure first"
    assert "chars cut" in out["turns"][0]["text"], "over the budget stays cut"


def test_operator_facts_reach_the_drafter_and_a_newer_decision_redrafts(env):
    w = week(env.out, "2026-W50", [row()], [dec()], {"abcd1234": packet()})
    decisions.append(w / "actions.jsonl", {"finding": "abcd1234:5", "step": "rejected", "case_id": "uf-r2026W50_1",
                                           "detail": "answer not established", "full_text": 2,
                                           "at": "2026-12-15T10:05:00+00:00", "decision_at": "2026-12-15T10:00:00+00:00"})
    claude = FakeClaude({"keep": True, "reject_reason": "", "case": GOOD_CASE})
    assert run(env, claude) == {}, "nothing new: no retry"
    decisions.append(w / "decisions.jsonl", dict(dec(at="2026-12-15T11:00:00+00:00"),
                                                 truth="ImageJ clips 8-bit products at 255."))
    assert run(env, claude) == {"drafted": 1}
    sent = claude.calls[0]["messages"][0]["content"]
    assert sent.endswith("operator_facts:\nImageJ clips 8-bit products at 255.")
    assert "operator_facts" in claude.calls[0]["system"]
    assert actions(env)[-1]["truth_used"] is True


def test_decide_cli_records_a_decision_with_operator_facts(env, tmp_path, capsys):
    from munin_review import decide
    w = week(env.out, "2026-W50", [row()])
    facts = tmp_path / "facts.txt"
    facts.write_text("The product is clipped to 255.\n")
    assert decide.main(["2026-W50", "abcd1234:5", "--truth-file", str(facts), "--out", str(env.out)]) == 0
    rec = decisions.read_jsonl(w / "decisions.jsonl")[-1]
    assert (rec["action"], rec["truth"], rec["by"]) == ("case", "The product is clipped to 255.", "cli")
    with pytest.raises(SystemExit):
        decide.main(["2026-W50", "abcd1234:99", "--out", str(env.out)])
