"""Weekly review, phase 1: collection, report and notify on a synthetic
chats.db (REVIEW-LOOP-PLAN.md). No real chat text."""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from munin_review import __main__ as cli  # noqa: E402
from munin_review import collect, notify, report, signals  # noqa: E402

WEEK = collect.Week.of("2026-W50")  # Mon 2026-12-07 .. Sun 2026-12-13, Berlin


def _db(path: Path, convs: list[tuple], msgs: list[tuple]) -> Path:
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE conversations (id TEXT PRIMARY KEY, user_email TEXT, title TEXT,
            persona TEXT, created_at TEXT, updated_at TEXT);
        CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, index_in_conversation INT,
            role TEXT, content TEXT, thinking TEXT, tool_calls TEXT, rag_context TEXT,
            created_at TEXT, token_count INT, attachments TEXT, persona TEXT);
    """)
    for cid, user, created in convs:
        con.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?)", (cid, user, "t", "munin", created, created))
    for n, (cid, i, role, content, calls, at) in enumerate(msgs):
        con.execute("INSERT INTO messages VALUES (?,?,?,?,?,NULL,?,NULL,?,NULL,NULL,NULL)",
                    (f"m{n}", cid, i, role, content, json.dumps(calls) if calls else None, at))
    con.commit()
    con.close()
    return path


AT = "2026-12-09T10:00:{:02d}.000000Z"
FAIL = {"name": "web_fetch", "arguments": "{}", "result": {"error": "HTTP 403 from publisher"}}
OK = {"name": "search", "arguments": "{}", "result": {"ranked": [1]}}


@pytest.fixture
def db(tmp_path):
    return _db(tmp_path / "chats.db", [
        ("c-real-1", "u10", "2026-12-09T09:00:00Z"),
        ("c-real-2", "u11", "2026-12-01T09:00:00Z"),   # older conversation, active this week
        ("c-admin", "u2", "2026-12-09T09:00:00Z"),
        ("c-harness", "eval-x@munin.local", "2026-12-09T09:00:00Z"),
        ("c-out", "u12", "2026-11-01T09:00:00Z"),       # no activity this week
    ], [
        ("c-real-1", 0, "user", "Bitte fasse das Paper zusammen und erkläre mir die Methode, wie sie mit dem Ansatz für das ist", None, AT.format(0)),
        ("c-real-1", 1, "assistant", "Here is the summary of the paper and the method, as you asked for it in this chat 方法",
         [OK, FAIL], AT.format(10)),
        ("c-real-1", 2, "user", "That's wrong, you didn't read it", None, AT.format(20)),
        ("c-real-1", 3, "assistant", "_(stream interrupted: The model request failed. Please try again.)_", None, AT.format(50)),
        ("c-real-2", 0, "user", "old question", None, "2026-12-01T09:00:00Z"),
        ("c-real-2", 1, "assistant", "old answer", None, "2026-12-01T09:00:05Z"),
        ("c-real-2", 2, "user", "update the side panel please", None, AT.format(1)),
        ("c-real-2", 3, "assistant",
         "Done.\n\n**[backend note]** This reply says the side-panel document was updated, but no document tool ran.",
         None, AT.format(9)),
        ("c-real-2", 4, "user", "thanks", None, AT.format(30)),
        ("c-real-2", 5, "assistant", "You're welcome.", None, AT.format(32)),
        ("c-admin", 0, "user", "test 1", None, AT.format(0)),
        ("c-admin", 1, "assistant", "ok", [FAIL], AT.format(3)),
        ("c-admin", 2, "user", "that's wrong", None, AT.format(5)),
        ("c-admin", 3, "assistant", "ok again", None, AT.format(6)),
        ("c-harness", 0, "user", "q", None, AT.format(0)),
        ("c-harness", 1, "assistant", "a", None, AT.format(1)),
        ("c-out", 0, "user", "q", None, "2026-11-01T09:00:00Z"),
    ])


def _collect(db, tmp_path, reported=None):
    return collect.collect(db, WEEK, collect.Pseudonyms(tmp_path / "ps.json"), {"u1", "u2"}, reported)


# -- window and strata ---------------------------------------------------------------------

def test_week_bounds_follow_berlin_time_across_dst():
    assert WEEK.utc_bounds() == ("2026-12-06T23:00:00", "2026-12-13T23:00:00")  # CET, UTC+1
    summer = collect.Week.of("2026-W27")
    assert summer.utc_bounds()[0].endswith("T22:00:00")                          # CEST, UTC+2
    assert collect.Week.last_complete(dt.datetime(2026, 12, 14, 19, 0, tzinfo=collect.TZ)).label == "2026-W50"
    assert WEEK.previous().label == "2026-W49"
    # The timer fires Monday 00:15: the week just ended is the one reviewed.
    monday = dt.datetime(2026, 12, 21, 0, 15, tzinfo=collect.TZ)
    assert collect.Week.last_complete(monday).label == "2026-W51"


@pytest.mark.parametrize("key, want", [
    ("u10", "real"), ("u2", "admin"), ("eval-x@munin.local", "harness"),
    ("bench@localhost", "harness"), ("someone@uni.de", "real"),
])
def test_strata(key, want):
    assert collect.stratum(key, {"u1", "u2"}) == want


def test_pseudonyms_are_stable_and_the_file_is_private(tmp_path):
    p = collect.Pseudonyms(tmp_path / "ps.json")
    assert (p("u10"), p("u11"), p("u10")) == ("U1", "U2", "U1")
    p.save()
    assert oct(os.stat(tmp_path / "ps.json").st_mode)[-3:] == "600"
    assert collect.Pseudonyms(tmp_path / "ps.json")("u11") == "U2"


# -- signals ---------------------------------------------------------------------------------

def test_markers_and_audits():
    assert signals.markers("x _(stream interrupted: vLLM produced no output)_") == ["no_output"]
    assert signals.markers("_(stream interrupted: boom)_") == ["stream_error"]
    assert signals.markers("_(This conversation got too long for the model.)_") == ["context_full"]
    assert signals.audits("a\n\n**[backend warning]** This response attributes X") == ["invented_author"]
    assert signals.audits("see [unverified]") == ["citecheck_unverified"]
    assert signals.body_without_markers("_(stream interrupted: x)_") == ""


@pytest.mark.parametrize("call, cls", [
    (FAIL, "upstream_http"),
    ({"name": "update_plan_item", "result": {"error": "no plan item with id 'p-1'"}}, "plan_id"),
    ({"name": "run_python", "result": {"error": "ModuleNotFoundError: docx"}}, "sandbox_missing_package"),
    ({"name": "compile_latex", "result": {"success": False}}, "latex_compile_error"),
    (OK, None),
])
def test_tool_error_classes(call, cls):
    assert signals.tool_error_class(call) == cls


def test_language_signals():
    de = "Kannst du mir bitte sagen, wie das ist und was ich mit dem machen kann"
    en = "This is the answer and it is what you can do with the result of it"
    assert signals.wrong_language(de, en)
    assert not signals.wrong_language(en, en)
    assert signals.cjk_leak(de, "Antwort 方法")
    assert not signals.cjk_leak("什么", "答案")


# -- collection --------------------------------------------------------------------------------

def test_collect_counts_the_week_and_keeps_strata_apart(db, tmp_path):
    got = _collect(db, tmp_path)
    real = got.strata["real"].metrics()
    assert real["users"] == 2 and real["conversations"] == 2
    assert real["new_conversations"] == 1, "c-real-2 started the week before"
    assert real["user_turns"] == 4, "the 12-01 turn of c-real-2 is outside the week"
    assert real["marker_counts"] == {"stream_error": 1}
    assert real["tool_calls"] == 2 and real["tool_failures"] == 1
    assert real["claimed_action_notes"] == 1
    assert real["cjk_leaks"] == 1 and real["wrong_language"] == 1
    assert real["abandoned_after_failure"] == 1, "c-real-1 ends on the interrupted reply"
    assert got.harness == {"conversations": 1}
    assert got.strata["admin"].metrics()["user_turns"] == 2


def test_the_outcome_of_an_approved_action_is_not_a_user_turn(tmp_path):
    ran = {"id": "tc1", "name": "update_artifact", "arguments": {}, "result": {"ok": 1}, "action_status": "done"}
    db = _db(tmp_path / "chats.db", [("c1", "u10", "2026-12-09T09:00:00Z")], [
        ("c1", 0, "user", "set it to 5", None, AT.format(0)),
        ("c1", 1, "assistant", "May I?", [{**ran, "result": {"status": "awaiting_action_approval"}}], AT.format(1)),
        ("c1", 2, "user", "[From Munin] update_artifact: unknown, that's wrong", [ran], AT.format(30)),
        ("c1", 3, "assistant", "Done. The updated report is now in the side panel (version 4).", None, AT.format(31)),
        ("c1", 4, "user", "[From Munin] update_artifact: withdrawn", [ran], AT.format(40)),
        ("c1", 5, "user", "thanks", None, AT.format(40)),
        ("c1", 6, "assistant", "You're welcome.", None, AT.format(41)),
    ])
    st = _collect(db, tmp_path).strata["real"]
    assert st.metrics()["user_turns"] == 2 and st.orphans == 0 and st.complaint_turns == 0
    assert st.claims_detected == 0, "the approved run backs the claim"
    assert len(st.latencies) == 2, "the click is not a question the reply answers"


def test_admin_packets_only_on_hard_signals(db, tmp_path):
    got = _collect(db, tmp_path)
    by_conv = {p["conv"]: p for p in got.packets}
    assert set(by_conv) == {"c-real-1", "c-real-2", "c-admin"}
    admin_kinds = {s["kind"] for s in by_conv["c-admin"]["signals"]}
    assert admin_kinds == {"tool_failure"}, "the admin complaint candidate is test noise"
    real_kinds = {s["kind"] for s in by_conv["c-real-1"]["signals"]}
    assert {"complaint_candidate", "stream_error", "abandoned", "cjk_leak", "wrong_language"} <= real_kinds
    assert by_conv["c-real-1"]["user"].startswith("U") and "u10" not in json.dumps(by_conv["c-real-1"])


def test_a_report_filed_this_week_is_a_signal(db, tmp_path):
    rep = tmp_path / "reported"
    rep.mkdir()
    (rep / "rpt_x.json").write_text(json.dumps(
        {"conversation_id": "c-real-2", "reason": "wrong", "reported_at": "2026-12-09T12:00:00Z"}))
    (rep / "rpt_old.json").write_text(json.dumps(
        {"conversation_id": "c-real-1", "reason": "old", "reported_at": "2026-11-01T12:00:00Z"}))
    got = _collect(db, tmp_path, rep)
    assert got.strata["real"].metrics()["reports"] == 1
    p = next(p for p in got.packets if p["conv"] == "c-real-2")
    assert p["reported"]["reason"] == "wrong"


# -- report and regressions ----------------------------------------------------------------------

def _m(**kw):
    base = {"replies": 100, "tool_failures": 10, "tool_fail_rate": 0.10, "marker_counts": {},
            "marker_rate": 0.0, "claimed_action_notes": 0, "latency_p90_s": 40.0, "cjk_leaks": 0}
    return {**base, **kw}


def test_regressions_compare_with_the_median_of_recent_weeks():
    hist = [_m(), _m(tool_fail_rate=0.12), _m(), _m(replies=5, tool_fail_rate=0.9)]  # last one too small to count
    assert report.regressions(_m(), []) == [], "no history, no alarm"
    assert report.regressions(_m(tool_fail_rate=0.5, tool_failures=50), [_m()]) == [], "one week is not a baseline"
    assert report.regressions(_m(replies=40, tool_fail_rate=0.5, tool_failures=20), hist) == [], "too small a week"
    assert report.regressions(_m(tool_fail_rate=0.19, tool_failures=19), hist) == [
        "tool failure rate 19.0% (4-week median 10.0%)"]
    assert report.regressions(_m(tool_fail_rate=0.16, tool_failures=16), hist) == [], "+6 pts is a swing"


def test_each_alarm_needs_a_floor_as_well_as_a_jump():
    hist = [_m(), _m(), _m()]
    assert report.regressions(_m(marker_counts={"e": 4}, marker_rate=0.04), hist) == []      # under 5 markers
    assert report.regressions(_m(marker_counts={"e": 6}, marker_rate=0.06), hist) == [
        "error markers on 6.0% of replies, 6 (4-week median 0.0%)"]
    assert report.regressions(_m(latency_p90_s=150.0), hist) == [], "slower, but under 180 s"
    assert report.regressions(_m(latency_p90_s=200.0), hist) == ["p90 turn time 200 s (4-week median 40 s)"]
    assert report.regressions(_m(cjk_leaks=4), hist) == []
    assert len(report.regressions(_m(cjk_leaks=7, claimed_action_notes=3), hist)) == 2


@pytest.mark.parametrize("kind", ["chat", "own_only"])
def test_chats_for_our_own_model_only_stay_out(db, tmp_path, monkeypatch, kind):
    from munin_review import act
    monkeypatch.setenv("REVIEW_CHATS_DB", str(db))
    before = _collect(db, tmp_path)
    packet = next(p for p in before.packets if p["conv"] == "c-real-1")
    packet = {**packet, "turns": [{"i": 0, "role": "user", "text": f"Bitte [...9{act.CUT_MARK}"}]}
    assert act.chat_owner("c-real-1") == "u10" and act.full_turns(packet)[1]
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE shared_text (kind TEXT, id TEXT, user_email TEXT, at TEXT)")
    con.execute("INSERT INTO shared_text VALUES (?, 'c-real-1', 'u10', '')", (kind,))
    con.commit()
    con.close()
    got = _collect(db, tmp_path)
    assert not [p for p in got.packets if p["conv"] == "c-real-1"]
    assert got.strata["real"].metrics()["conversations"] == 1 and got.harness["with_shared_text"] == 1
    # Collected before it got the mark: nothing more is read from it.
    assert act.chat_owner("c-real-1") is None and act.full_turns(packet) == (packet, False)


def test_the_report_has_no_user_text(db, tmp_path):
    got = _collect(db, tmp_path)
    cur = got.strata["real"].metrics()
    text = report.render(WEEK, cur, None, got.strata["admin"].metrics(), got.harness, got.packets, [])
    for secret in ("fasse das Paper", "you didn't read it", "side panel please", "u10", "u11"):
        assert secret not in text
    assert "Admin accounts (test traffic" in text
    body = report.summary(WEEK, cur, [], got.packets, "/x/report.md")
    assert "you didn't" not in body and "Top conversations" in body
    assert "https://chat.muninai.org/?admin=review&week=2026-W50" in body


def test_mail_and_webhook_skip_quietly_when_unset(monkeypatch):
    for k in ("REVIEW_SMTP_HOST", "SMTP_HOST", "REVIEW_MAIL_TO", "MUNIN_ALERT_WEBHOOK"):
        monkeypatch.delenv(k, raising=False)
    assert notify.send_mail("s", "b") is False
    assert notify.post_alarm("x") is False


def test_cli_writes_the_week(db, tmp_path):
    out = tmp_path / "reviews"
    assert cli.main(["--week", "2026-W50", "--db", str(db), "--out", str(out),
                     "--reported", str(tmp_path / "none"), "--no-mail",
                     "--no-triage", "--env-file", str(tmp_path / "no-env")]) == 0
    w = out / "2026-W50"
    m = json.loads((w / "metrics.json").read_text())
    assert m["real"]["users"] == 2 and m["packets"] == 3
    # The dashboard reads metrics.json: pointers only, ranked, no text.
    convs = m["conversations"]
    assert [c["stratum"] for c in convs].count("admin") == 1
    assert set(convs[0]) == {"conv", "user", "stratum", "signals", "score"}
    assert convs[0]["score"] >= convs[-1]["score"]
    blob = json.dumps(m)
    for secret in ("fasse das Paper", "you didn't read it", "u10", "u11"):
        assert secret not in blob
    assert m["window"] == {"start": "2026-12-07", "end": "2026-12-14"}
    assert (w / "report.md").read_text().startswith("# Munin weekly review 2026-W50")
    assert len(list((w / "packets").glob("*.json"))) == 3
    assert oct(os.stat(w).st_mode)[-3:] == "700"
    # a rerun replaces the week rather than adding to it
    assert cli.main(["--week", "2026-W50", "--db", str(db), "--out", str(out),
                     "--reported", str(tmp_path / "none"), "--no-mail",
                     "--no-triage", "--env-file", str(tmp_path / "no-env")]) == 0
    assert len(list((w / "packets").glob("*.json"))) == 3
