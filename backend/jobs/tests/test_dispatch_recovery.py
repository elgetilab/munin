"""A job must never stay queued with a leased uid and no SLURM id: sbatch
failing with an unexpected exception, or the broker dying between sbatch and
storing the id (finding: 'job and uid stuck forever')."""
from __future__ import annotations

import asyncio

from munin_jobs.slurm import SubmitSpec

from conftest import ALICE


def _usage(h) -> dict:
    return h.req("GET", "/jobs/options").json()["usage"]


def _pool_state(h, user: str = "munin-job-001") -> str:
    return h.store.query("SELECT state FROM pool WHERE user=?", (user,))[0]["state"]


def test_unexpected_submit_exception_fails_the_job_and_frees_the_uid(h, monkeypatch):
    async def boom(spec):
        raise FileNotFoundError("sudo")
    monkeypatch.setattr(h.slurm, "submit", boom)
    j = h.submitted()
    h.tick()
    r = h.job(j["id"])
    assert (r["state"], r["reason"]) == ("failed", "submit_error")
    assert _pool_state(h) == "free"
    assert h.row(j["id"])["pool_user"] == "munin-job-001"
    assert j["id"] not in h.jobdirs.leased
    assert _usage(h)["active"] == 0


def test_unexpected_exception_after_a_real_sbatch_adopts_the_job(h, monkeypatch):
    """sbatch went through but the call still raised (a timeout reading its
    output): the job is found by name and watched, not failed."""
    real = h.slurm.submit

    async def submit_then_raise(spec):
        await real(spec)
        raise TimeoutError("sbatch output")
    monkeypatch.setattr(h.slurm, "submit", submit_then_raise)
    j = h.submitted()
    h.tick()
    assert h.row(j["id"])["slurm_job_id"] == "f1001"
    h.tick(5)
    h.tick(30)
    assert h.job(j["id"])["state"] == "done"
    assert _pool_state(h) == "free"


def _crash_mid_dispatch(h, job_id: str, *, submitted: bool) -> None:
    """What the broker leaves when it dies after leasing (and maybe after
    sbatch) but before storing the SLURM id."""
    user, uid = h.broker.pool.lease(job_id)
    asyncio.run(h.jobdirs.lease(job_id, uid))
    if submitted:
        row = h.row(job_id)
        asyncio.run(h.slurm.submit(SubmitSpec(
            job_id=job_id, pool_user=user, job_dir=str(h.jobdirs.path(job_id)), cpus=row["cpus"],
            mem_gb=row["mem_gb"], gpus=row["gpus"], time_min=row["time_min"], entry=row["entry"],
            image=row["image"])))


def test_restart_after_sbatch_adopts_the_running_job(h):
    j = h.submitted()
    _crash_mid_dispatch(h, j["id"], submitted=True)
    h.tick(1)
    assert h.row(j["id"])["slurm_job_id"] is None  # too fresh to call it an orphan
    h.tick(180)
    assert h.row(j["id"])["slurm_job_id"] == "f1001"
    h.tick(30)
    r = h.job(j["id"])
    assert r["state"] == "done"
    assert _pool_state(h) == "free"


def test_restart_before_sbatch_fails_the_job_and_frees_the_uid(h):
    j = h.submitted()
    _crash_mid_dispatch(h, j["id"], submitted=False)
    for _ in range(3):
        h.tick(120)
    r = h.job(j["id"])
    assert (r["state"], r["reason"]) == ("failed", "submit_error")
    assert _pool_state(h) == "free"
    assert _usage(h)["active"] == 0


def test_cancel_of_an_orphan_ends_it(h):
    j = h.submitted()
    _crash_mid_dispatch(h, j["id"], submitted=False)
    assert h.req("POST", f"/jobs/{j['id']}/cancel", ALICE).status_code == 200
    h.tick(180)
    r = h.job(j["id"])
    assert (r["state"], r["reason"]) == ("cancelled", "user")
    assert _pool_state(h) == "free"
