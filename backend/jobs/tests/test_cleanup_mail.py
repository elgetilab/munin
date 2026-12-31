"""Cleanup (results 3 days after the end, drafts after a day), deleting
files, rerun, mail once per job, and the maintenance drain."""
from __future__ import annotations

from datetime import datetime, timezone

from munin_jobs.fake_slurm import Outcome

from conftest import ADMIN, ALICE, BOB

DAY = 86400


def finished(h, entry="fit.py", who=ALICE, **body):
    j = h.submitted(who, entry=entry, **body)
    h.tick()
    h.tick(5)
    h.tick(600)
    return h.job(j["id"], who)


# ── cleanup ─────────────────────────────────────────────────────────────────

def test_results_expire_after_three_days(h):
    j = finished(h)
    d = h.jobdirs.path(j["id"])
    assert d.exists() and j["expires_at"] == "2026-12-24T10:00:25Z"
    h.tick(3 * DAY - 700)
    assert h.job(j["id"])["state"] == "done" and d.exists()
    h.tick(200)
    r = h.job(j["id"])
    assert (r["state"], r["reason"], r["expires_at"]) == ("expired", "retention", None)
    assert not d.exists()
    assert r["ended_at"] is not None  # the row stays as history
    assert h.req("GET", "/jobs?state=ended").json()["jobs"][0]["id"] == j["id"]


def test_drafts_removed_after_a_day(h):
    d = h.create()
    path = h.jobdirs.path(d["id"])
    h.tick(DAY - 1)
    assert h.row(d["id"]) is not None
    h.tick(1)
    assert h.row(d["id"]) is None and not path.exists()
    assert h.req("GET", f"/jobs/{d['id']}").status_code == 404


def test_submitted_draft_is_not_cleaned_as_draft(h):
    d = h.draft(entry="hang.py")
    h.clock.advance(DAY - 10)
    h.submit(d["id"])
    h.tick(20)
    assert h.row(d["id"])["state"] in ("queued", "running")


def test_delete_states(h):
    d = h.create()
    r = h.req("DELETE", f"/jobs/{d['id']}")
    assert r.status_code == 204 and h.row(d["id"]) is None and not h.jobdirs.path(d["id"]).exists()
    q = h.submitted(entry="hang.py")
    r = h.req("DELETE", f"/jobs/{q['id']}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "wrong_state"
    j = finished(h, who=BOB)
    r = h.req("DELETE", f"/jobs/{j['id']}", BOB)
    assert r.status_code == 200 and (r.json()["state"], r.json()["reason"]) == ("expired", "deleted")
    assert not h.jobdirs.path(j["id"]).exists()
    again = h.req("DELETE", f"/jobs/{j['id']}", BOB)
    assert again.status_code == 200 and again.json() == r.json()


def test_rerun_copies_inputs(h):
    j = h.create(entry="fit.py", args=["--n", "3"], resources={"cpus": 4})
    h.upload(j["id"], "fit.py", b"print(3)\n")
    h.upload(j["id"], "data/a.csv", b"1,2\n")
    h.submit(j["id"])
    h.tick()
    h.tick(5)
    h.tick(60)
    r = h.req("POST", f"/jobs/{j['id']}/rerun")
    assert r.status_code == 201
    n = r.json()
    assert n["state"] == "draft" and n["rerun_of"] == j["id"] and n["id"] != j["id"]
    assert (n["name"], n["entry"], n["args"], n["resources"]["cpus"]) == ("fit spectra", "fit.py", ["--n", "3"], 4)
    assert n["input_bytes"] == 13
    files = [f["path"] for f in h.req("GET", f"/jobs/{n['id']}/files").json()["files"]]
    assert files == ["in/data/a.csv", "in/fit.py"]
    assert h.submit(n["id"]).status_code == 200
    h.req("DELETE", f"/jobs/{j['id']}")
    r = h.req("POST", f"/jobs/{j['id']}/rerun")
    assert r.status_code == 409 and r.json()["error"]["code"] == "files_expired"


def test_rerun_of_active_job_and_drafts_limit(h):
    a = h.submitted(entry="hang.py")
    assert h.req("POST", f"/jobs/{a['id']}/rerun").json()["error"]["code"] == "wrong_state"
    h.req("POST", f"/jobs/{a['id']}/cancel")
    for _ in range(3):
        h.create()
    r = h.req("POST", f"/jobs/{a['id']}/rerun")
    assert r.status_code == 409 and r.json()["error"]["code"] == "limit_drafts"


# ── mail ────────────────────────────────────────────────────────────────────

def test_mail_once_per_job(h):
    j = finished(h)
    for _ in range(5):
        h.tick(60)
    assert len(h.mailer.sent) == 1
    m = h.mailer.sent[0]
    assert m.to == "person@example.org"
    assert m.subject == 'Your Munin job "fit spectra" finished'
    assert f"https://chat.example.org/compute/{j['id']}" in m.body
    assert "2026-12-24 10:00:25 UTC" in m.body
    assert "[fake]" not in m.body and "ok " not in m.body  # no log, no output
    # Expiry sends nothing.
    h.tick(4 * DAY)
    assert h.job(j["id"])["state"] == "expired" and len(h.mailer.sent) == 1


def test_mail_subjects_per_end_state(h):
    for entry, words in (("x_fail.py", "failed"), ("x_timeout.py", "failed"), ("x_oom.py", "failed")):
        finished(h, entry=entry, resources={"time_min": 1})
    subjects = [m.subject for m in h.mailer.sent]
    assert subjects == ['Your Munin job "fit spectra" failed'] * 3
    bodies = [m.body for m in h.mailer.sent]
    assert "exit code 1" in bodies[0] and "time limit" in bodies[1] and "out of memory" in bodies[2]


def test_no_mail_when_notify_off_or_user_cancel(h):
    finished(h, notify=False)
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(5)
    h.req("POST", f"/jobs/{j['id']}/cancel")
    h.tick(1)
    assert h.job(j["id"])["state"] == "cancelled"
    assert h.mailer.sent == []


def test_mail_failure_does_not_break_poller(h):
    def boom(*a):
        raise RuntimeError("smtp down")
    h.mailer.send = boom
    j = finished(h)
    assert j["state"] == "done"
    assert h.row(j["id"])["notified_at"] is not None


def test_mail_address_refreshed_on_submit(h):
    d = h.draft()
    h.req("POST", f"/jobs/{d['id']}/submit", {"X-Munin-User": "u12", "X-Munin-Email": "new@example.org"})
    h.tick()
    h.tick(5)
    h.tick(60)
    assert h.mailer.sent[0].to == "new@example.org"


def test_a_host_user_without_an_address(h):
    """Works without mail. And an address the host took away is not used again: it can be
    somebody else's by now."""
    omar, before = {"X-Munin-User": "h-omar..k", "X-Munin-Email": ""}, {"X-Munin-User": "h-omar..k", "X-Munin-Email": "o@example.org"}
    j = finished(h, who=omar)
    assert j["state"] == "done" and h.mailer.sent == []
    first = finished(h, who=before)
    assert [m.to for m in h.mailer.sent] == ["o@example.org"]
    again = h.req("POST", f"/jobs/{first['id']}/rerun", omar).json()
    h.submit(again["id"], omar)
    d = h.draft(before)
    h.submit(d["id"], omar)
    for _ in range(4):
        h.tick(60)
    assert {h.job(i, omar)["state"] for i in (again["id"], d["id"])} == {"done"} and len(h.mailer.sent) == 1
    seen = h.req("GET", "/admin/jobs/users/h-omar..k", ADMIN).json()
    assert (seen["user_key"], seen["user_email"], seen["jobs_30d"]) == ("h-omar..k", None, 4)
    # A caller of ours that sends no address keeps the one from before.
    again = h.req("POST", f"/jobs/{finished(h)['id']}/rerun", {"X-Munin-User": "u12"}).json()
    assert h.row(again["id"])["user_email"] == "person@example.org"


def test_admin_cancel_of_queued_job_mails(h):
    j = h.submitted()
    r = h.req("POST", f"/admin/jobs/{j['id']}/cancel", ADMIN).json()
    assert (r["state"], r["reason"], r["cancelled_by_admin"]) == ("cancelled", "admin", "admin@example.org")
    assert len(h.mailer.sent) == 1 and "cancelled by an admin" in h.mailer.sent[0].subject
    assert h.req("POST", "/admin/jobs/j000000000000/cancel", ADMIN).status_code == 404


# ── maintenance drain ──────────────────────────────────────────────────────

def test_job_crossing_monday_drain_waits(make_harness):
    # Monday 2026-12-28 01:30 Berlin = 00:30Z; the drain starts 03:00Z.
    h = make_harness(start=datetime(2026, 12, 28, 0, 30, tzinfo=timezone.utc))
    long = h.submitted(resources={"time_min": 240})
    short = h.submitted(BOB, resources={"time_min": 60})
    assert h.job(long["id"])["wait_reason"] == "maintenance"
    h.tick()
    assert h.row(long["id"])["slurm_job_id"] is None
    assert h.job(long["id"])["wait_reason"] == "maintenance"
    assert h.row(short["id"])["slurm_job_id"] == "f1001"  # fits before the drain
    opts = h.req("GET", "/jobs/options").json()
    assert opts["next_drain"] == "2026-12-28T03:00:00Z"
    # During the drain everything waits; after it (05:00Z) the long job goes.
    h.tick(3 * 3600)  # 03:30Z
    assert h.row(long["id"])["slurm_job_id"] is None
    h.tick(2 * 3600)  # 05:30Z
    assert h.row(long["id"])["slurm_job_id"] is not None
    assert h.req("GET", "/jobs/options").json()["next_drain"] == "2027-01-04T03:00:00Z"


def test_slurm_pending_on_drained_node_is_maintenance(h):
    j = h.submitted()
    h.slurm.hold(True)
    h.tick()
    h.tick(10)
    assert h.job(j["id"])["state"] == "queued" and h.job(j["id"])["wait_reason"] == "maintenance"
    st = h.req("GET", "/admin/jobs/status", ADMIN).json()
    assert st["node"]["state"] == "DRAIN"
    h.slurm.hold(False)
    h.tick(10)
    assert h.job(j["id"])["state"] == "running"


def test_set_outcome_overrides_name(h):
    d = h.draft(entry="fail.py")
    h.slurm.set_outcome(d["id"], Outcome("done", run_s=3))
    h.submit(d["id"])
    h.tick()
    h.tick(10)
    assert h.job(d["id"])["state"] == "done"
