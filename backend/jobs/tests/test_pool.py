"""uid pool: lease at dispatch, never two live jobs on one uid, release only
after the cleanup checks pass, quarantine and the admin retry (section 2.5)."""
from __future__ import annotations

from dataclasses import replace

from munin_jobs.config import Ceiling, JobsConfig, Limits

from conftest import ADMIN


def users(n):
    return [{"X-Munin-User": f"u{200 + i}", "X-Munin-Email": "x@example.org"} for i in range(n)]


def live_pool_users(h):
    rows = h.store.query("SELECT pool_user FROM jobs WHERE state IN ('queued','running') "
                         "AND (slurm_job_id IS NOT NULL OR state='running')")
    return [r["pool_user"] for r in rows]


def test_pool_rows_and_uids(h):
    rows = h.store.query("SELECT user, uid, state FROM pool ORDER BY uid")
    assert len(rows) == 32
    assert (rows[0]["user"], rows[0]["uid"]) == ("munin-job-001", 61001)
    assert (rows[-1]["user"], rows[-1]["uid"]) == ("munin-job-032", 61032)
    assert {r["state"] for r in rows} == {"free"}


def test_uid_leased_at_dispatch_not_submit(h):
    j = h.submitted()
    assert h.row(j["id"])["pool_user"] is None
    h.tick()
    assert h.row(j["id"])["pool_user"] == "munin-job-001"


def test_free_longest_goes_first(h):
    a = h.submitted()
    h.tick()
    h.tick(5)
    h.tick(30)  # a done, munin-job-001 freed now
    b = h.submitted()
    h.tick()
    # munin-job-002 has been free since the start, longer than 001.
    assert h.row(a["id"])["pool_user"] == "munin-job-001"
    assert h.row(b["id"])["pool_user"] == "munin-job-002"


def test_never_two_live_jobs_on_one_uid(make_harness):
    # A big ceiling and many users so the pool, not the ceiling, is the limit.
    cfg = replace(JobsConfig(), ceiling=Ceiling(cpus=64, mem_gb=1024, gpus=1), pool_size=4,
                  limits=replace(Limits(), max_active=2))
    h = make_harness(cfg)
    h.slurm.ceiling = cfg.ceiling
    us = users(5)
    jobs = []
    for i, u in enumerate(us):
        jobs.append(h.submitted(u, entry="hang.py" if i % 2 else "fit.py", resources={"cpus": 1, "mem_gb": 1}))
    saw_pool_wait = False
    for step in range(40):
        h.tick(7)
        saw_pool_wait |= bool(h.store.query("SELECT 1 FROM jobs WHERE wait_reason='pool' AND state='queued'"))
        live = live_pool_users(h)
        assert len(live) == len(set(live)), f"uid shared at step {step}: {live}"
        leased = h.store.query("SELECT user, job_id FROM pool WHERE state='leased'")
        assert len(leased) <= 4
        # Keep submitting as slots free up.
        if step % 5 == 0:
            for u in us:
                d = h.draft(u, resources={"cpus": 1, "mem_gb": 1})
                if h.submit(d["id"], u).status_code != 200:
                    h.req("DELETE", f"/jobs/{d['id']}", u)
    assert saw_pool_wait
    waits = {r["wait_reason"] for r in h.store.query("SELECT wait_reason FROM jobs WHERE state='queued' "
                                                     "AND slurm_job_id IS NULL")}
    assert waits <= {"pool", None, "slurm"}


def test_pool_exhausted_waits(make_harness):
    cfg = replace(JobsConfig(), pool_size=1)
    h = make_harness(cfg)
    a = h.submitted(entry="hang.py", resources={"cpus": 1})
    b = h.submitted({"X-Munin-User": "u9"}, resources={"cpus": 1})
    h.tick()
    assert h.row(a["id"])["pool_user"] == "munin-job-001"
    assert h.row(b["id"])["pool_user"] is None and h.row(b["id"])["wait_reason"] == "pool"
    assert h.req("GET", f"/jobs/{b['id']}", {"X-Munin-User": "u9"}).json()["wait_reason"] == "pool"
    h.req("POST", f"/jobs/{a['id']}/cancel")
    h.tick(1)  # a ends, uid released, b dispatched in the same tick
    assert h.row(b["id"])["pool_user"] == "munin-job-001"


def test_unclean_uid_is_quarantined_then_released_by_admin(make_harness):
    h = make_harness(replace(JobsConfig(), pool_size=2))
    h.jobdirs.unclean[61001] = "process left: 4242"
    a = h.submitted()
    h.tick()
    h.tick(5)
    h.tick(30)
    assert h.job(a["id"])["state"] == "done"
    row = h.store.query("SELECT * FROM pool WHERE user='munin-job-001'")[0]
    assert row["state"] == "quarantined" and row["note"] == "process left: 4242"
    st = h.req("GET", "/admin/jobs/status", ADMIN).json()["pool"]
    assert st["size"] == 2 and st["free"] == 1 and st["leased"] == 0
    assert st["quarantined"][0]["user"] == "munin-job-001" and st["quarantined"][0]["uid"] == 61001
    assert st["quarantined"][0]["job_id"] == a["id"]
    # A quarantined uid is not leased again.
    b = h.submitted()
    h.tick()
    assert h.row(b["id"])["pool_user"] == "munin-job-002"
    # Still dirty: stays quarantined with the new note.
    h.jobdirs.unclean[61001] = "file left: /tmp/x"
    r = h.req("POST", "/admin/jobs/pool/munin-job-001/release", ADMIN).json()
    assert r == {"user": "munin-job-001", "state": "quarantined"}
    assert h.store.query("SELECT note FROM pool WHERE user='munin-job-001'")[0]["note"] == "file left: /tmp/x"
    del h.jobdirs.unclean[61001]
    r = h.req("POST", "/admin/jobs/pool/munin-job-001/release", ADMIN).json()
    assert r == {"user": "munin-job-001", "state": "free"}


def test_admin_release_never_frees_a_leased_uid(h):
    j = h.submitted(entry="hang.py")
    h.tick()
    r = h.req("POST", "/admin/jobs/pool/munin-job-001/release", ADMIN).json()
    assert r == {"user": "munin-job-001", "state": "leased"}
    assert h.row(j["id"])["pool_user"] == "munin-job-001"
    r = h.req("POST", "/admin/jobs/pool/nobody/release", ADMIN)
    assert r.status_code == 400


def test_release_refuses_while_job_is_live(h):
    j = h.submitted(entry="hang.py")
    h.tick()
    state = h.run(h.broker.pool.release("munin-job-001"))
    assert state == "leased"
    assert h.row(j["id"])["state"] == "queued"


def test_release_check_raising_quarantines(make_harness):
    h = make_harness()

    async def boom(uid):
        raise OSError("helper missing")
    h.jobdirs.uid_clean = boom
    j = h.submitted()
    h.tick()
    h.tick(5)
    h.tick(30)
    assert h.job(j["id"])["state"] == "done"
    row = h.store.query("SELECT state, note FROM pool WHERE user='munin-job-001'")[0]
    assert row["state"] == "quarantined" and "OSError" in row["note"]
