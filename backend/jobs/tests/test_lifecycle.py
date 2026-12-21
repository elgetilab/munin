"""State transitions end to end through the API and the poller on FakeSlurm:
done, failed, timeout, oom, cancel (queued and running), submit errors,
lost jobs, external cancels, oversize results."""
from __future__ import annotations

from dataclasses import replace

import pytest

from munin_jobs.config import GIB, JobsConfig, Limits
from munin_jobs.fake_slurm import Outcome

from conftest import ADMIN, ALICE, BOB


def test_draft_submit_run_done(h):
    job = h.create(entry="fit.py", args=["--n", "100"])
    assert job["state"] == "draft" and job["expires_at"] == "2026-12-22T10:00:00Z"
    assert job["resources"] == {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60}
    assert h.upload(job["id"], "fit.py", b"print(1)\n").json() == {"path": "in/fit.py", "size": 9, "input_bytes": 9}
    q = h.submit(job["id"]).json()
    assert q["state"] == "queued" and q["queue_position"] == 1 and q["expires_at"] is None
    assert q["submitted_at"] == "2026-12-21T10:00:00Z"
    h.tick()
    row = h.row(job["id"])
    assert row["slurm_job_id"] == "f1001" and row["pool_user"] == "munin-job-001"
    assert h.job(job["id"])["wait_reason"] == "slurm"
    # job.sh and job.json were written before the directory went to the uid.
    sh = (h.jobdirs.path(job["id"]) / "job.sh").read_text()
    assert "python /in/fit.py --n 100" in sh
    assert h.jobdirs.leased[job["id"]] == 61001
    h.tick(5)
    r = h.job(job["id"])
    assert r["state"] == "running" and r["started_at"] == "2026-12-21T10:00:05Z" and r["queue_position"] is None
    h.tick(10)
    log = h.req("GET", f"/jobs/{job['id']}/log").json()
    assert "[fake] t=10s" in log["text"] and not log["eof"]
    h.tick(30)
    r = h.job(job["id"])
    assert r["state"] == "done" and r["exit_code"] == 0 and r["reason"] is None
    assert r["ended_at"] == "2026-12-21T10:00:25Z"
    assert r["expires_at"] == "2026-12-24T10:00:25Z"
    assert r["usage"] == {"elapsed_s": 20, "cpu_seconds": 20, "max_rss_mb": 2048}
    assert r["output_bytes"] > 0
    # uid back in the pool, directory reclaimed.
    assert h.store.query("SELECT state FROM pool WHERE user='munin-job-001'")[0]["state"] == "free"
    assert job["id"] not in h.jobdirs.leased
    events = [(e["from_state"], e["to_state"]) for e in h.store.events(job["id"])]
    assert events == [(None, "draft"), ("draft", "queued"), ("queued", "running"), ("running", "done")]


@pytest.mark.parametrize("kind,state,reason,exit_code", [
    ("fail", "failed", "exit_nonzero", 1),
    ("timeout", "timeout", "time_limit", None),
    ("oom", "oom", "memory_limit", None),
])
def test_end_states(h, kind, state, reason, exit_code):
    job = h.draft(resources={"time_min": 1})
    h.slurm.set_outcome(job["id"], Outcome(kind))
    h.submit(job["id"])
    h.tick()
    h.tick(5)
    h.tick(100)
    r = h.job(job["id"])
    assert (r["state"], r["reason"], r["exit_code"]) == (state, reason, exit_code)
    if kind == "timeout":
        assert r["started_at"] == "2026-12-21T10:00:05Z" and r["ended_at"] == "2026-12-21T10:01:05Z"
    if kind == "oom":
        assert r["usage"]["max_rss_mb"] == 8 * 1024


def test_entry_name_drives_fake_outcome(h):
    j = h.submitted(entry="will_oom.py")
    h.tick()
    h.tick(60)
    assert h.job(j["id"])["state"] == "oom"


def test_queued_to_done_between_two_polls(h):
    j = h.submitted()
    h.tick()
    h.tick(3600)
    r = h.job(j["id"])
    assert r["state"] == "done" and r["started_at"] == "2026-12-21T10:00:05Z"
    assert [e["to_state"] for e in h.store.events(j["id"])] == ["draft", "queued", "done"]


def test_cancel_queued_without_slurm_id_ends_now(h):
    j = h.submitted()
    r = h.req("POST", f"/jobs/{j['id']}/cancel").json()
    assert r["state"] == "cancelled" and r["reason"] == "user" and r["ended_at"] is not None
    h.tick()
    assert h.slurm.jobs == {}
    assert h.mailer.sent == []  # no mail for one's own cancel


def test_cancel_running_waits_for_slurm(h):
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(10)
    r = h.req("POST", f"/jobs/{j['id']}/cancel").json()
    assert r["state"] == "running" and r["cancel_requested"] is True
    assert h.slurm.cancels == [("f1001", "munin-job-001")]
    h.tick(1)
    r = h.job(j["id"])
    assert r["state"] == "cancelled" and r["reason"] == "user" and r["cancel_requested"] is False
    assert h.mailer.sent == []
    # A second cancel on an ended job is refused.
    r2 = h.req("POST", f"/jobs/{j['id']}/cancel")
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "wrong_state"


def test_cancel_draft_is_wrong_state(h):
    j = h.create()
    r = h.req("POST", f"/jobs/{j['id']}/cancel")
    assert r.status_code == 409 and r.json()["error"] == {
        "code": "wrong_state", "message": r.json()["error"]["message"], "state": "draft"}


def test_hang_runs_into_time_limit(h):
    j = h.submitted(entry="hang.py", resources={"time_min": 2})
    h.tick()
    h.tick(5)
    h.tick(60)
    assert h.job(j["id"])["state"] == "running"
    h.tick(61)
    assert h.job(j["id"])["state"] == "timeout"


def test_submit_error_fails_job_and_frees_uid(h):
    j = h.submitted()
    h.slurm.fail_next_submit("sbatch: error: invalid account")
    h.tick()
    r = h.job(j["id"])
    assert (r["state"], r["reason"]) == ("failed", "submit_error")
    assert h.store.query("SELECT state FROM pool WHERE user='munin-job-001'")[0]["state"] == "free"
    assert len(h.mailer.sent) == 1 and "failed" in h.mailer.sent[0].subject


def test_lost_job(h):
    j = h.submitted()
    h.tick()
    h.slurm.forget("f1001")
    h.tick(5)
    r = h.job(j["id"])
    assert (r["state"], r["reason"]) == ("failed", "lost")


def test_without_sacct_end_state_comes_from_exit_code(make_harness):
    h = make_harness(replace(JobsConfig(), sacct=False))
    ok = h.submitted()
    bad = h.submitted(entry="hang.py")
    gone = h.submitted(BOB, entry="hang2.py", resources={"cpus": 1})
    h.tick()
    h.tick(5)
    assert h.job(bad["id"])["state"] == "running"
    # squeue forgets ended jobs; job.sh wrote out/exit_code (or nothing).
    (h.jobdirs.path(bad["id"]) / "out" / "exit_code").write_text("3\n")
    h.slurm.forget("f1002")
    h.slurm.forget("f1003")
    h.tick(30)
    assert h.job(ok["id"])["state"] == "done"
    r = h.job(bad["id"])
    assert (r["state"], r["reason"], r["exit_code"]) == ("failed", "exit_nonzero", 3)
    assert r["usage"] is None  # no accounting without sacct
    r = h.job(gone["id"], BOB)
    assert (r["state"], r["reason"]) == ("failed", "lost")


def test_cancelled_outside_munin(h):
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(5)
    h.slurm.jobs["f1001"].cancel_pending = True  # scancel by someone else
    h.tick(1)
    r = h.job(j["id"])
    assert (r["state"], r["reason"]) == ("failed", "cancelled_externally")


def test_output_too_large(make_harness):
    h = make_harness(replace(JobsConfig(), limits=replace(Limits(), max_output_bytes=100)))
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(5)
    (h.jobdirs.path(j["id"]) / "work" / "big.bin").write_bytes(b"x" * 500)
    h.tick(5000)
    r = h.job(j["id"])
    assert (r["state"], r["reason"]) == ("failed", "output_too_large")
    assert list((h.jobdirs.path(j["id"]) / "work").iterdir()) == []
    assert (h.jobdirs.path(j["id"]) / "out" / "log.txt").exists()


def test_admin_cancel_mails_once(h):
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(5)
    r = h.req("POST", f"/admin/jobs/{j['id']}/cancel", ADMIN).json()
    assert r["cancel_requested"] is True and r["cancelled_by_admin"] == "admin@example.org"
    assert r["user_key"] == "u12"
    h.tick(1)
    h.tick(1)
    r = h.job(j["id"])
    assert (r["state"], r["reason"]) == ("cancelled", "admin")
    assert len(h.mailer.sent) == 1
    assert h.mailer.sent[0].subject == 'Your Munin job "fit spectra" was cancelled by an admin'


def test_queue_positions_and_ceiling(h):
    # Ceiling 8 CPUs / 48 GiB / 1 GPU: two 6-CPU jobs cannot both be dispatched.
    a = h.submitted(ALICE, resources={"cpus": 6})
    b = h.submitted({"X-Munin-User": "u40", "X-Munin-Email": "c@example.org"}, resources={"cpus": 6})
    assert h.job(a["id"])["queue_position"] == 1
    h.tick()
    assert h.row(a["id"])["slurm_job_id"] and not h.row(b["id"])["slurm_job_id"]
    rb = h.req("GET", f"/jobs/{b['id']}", {"X-Munin-User": "u40"}).json()
    assert rb["wait_reason"] == "capacity" and rb["queue_position"] == 2
    cap = h.req("GET", "/jobs/options").json()["capacity"]
    assert cap["cpus_used"] == 6 and cap["queued"] == 2 and cap["running"] == 0
    h.tick(5)
    h.tick(30)  # a ends; b is dispatched in the same tick
    assert h.row(b["id"])["slurm_job_id"] == "f1002"


def test_global_close_holds_dispatch(h):
    d = h.draft()
    h.req("PUT", "/admin/jobs/settings", ADMIN, json={"accepting": False, "notice": "Maintenance today"})
    assert h.req("POST", "/jobs", json={"name": "x"}).json()["error"]["code"] == "jobs_closed"
    r = h.submit(d["id"])
    assert r.status_code == 503 and r.json()["error"] == {"code": "jobs_closed", "message": "Maintenance today"}
    h.req("PUT", "/admin/jobs/settings", ADMIN, json={"accepting": True})
    j = h.job(h.submit(d["id"]).json()["id"])
    h.req("PUT", "/admin/jobs/settings", ADMIN, json={"accepting": False})
    h.tick()
    assert h.job(j["id"])["wait_reason"] == "paused" and h.slurm.jobs == {}
    h.req("PUT", "/admin/jobs/settings", ADMIN, json={"accepting": True})
    h.tick()
    assert h.row(j["id"])["slurm_job_id"] == "f1001"


def test_input_limit_constant():
    assert Limits().max_input_bytes == 2 * GIB == 2147483648
    assert Limits().max_output_bytes == 10737418240


def test_cancel_is_resent_until_slurm_reports_it(h):
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(5)
    real_cancel = h.slurm.cancel

    async def lost_cancel(sid, user):
        h.slurm.cancels.append((sid, user))  # scancel "ran" but SLURM did not act
    h.slurm.cancel = lost_cancel
    h.req("POST", f"/jobs/{j['id']}/cancel")
    h.tick(1)
    assert h.job(j["id"])["state"] == "running" and len(h.slurm.cancels) == 2
    h.slurm.cancel = real_cancel
    h.tick(1)
    h.tick(1)
    assert (h.job(j["id"])["state"], h.job(j["id"])["reason"]) == ("cancelled", "user")
