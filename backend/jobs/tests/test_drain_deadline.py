"""The Monday drain is enforced by SLURM, not only at dispatch (review
finding: a job that passes the dispatch check can pend behind people's jobs
and start just before the drain, then die in the reboot and be requeued
into a half-filled work dir). The broker submits with --no-requeue and
--deadline=<drain start>; a job SLURM drops on that deadline goes back to
the broker's queue and runs after the drain."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

from munin_jobs.config import Drain, JobsConfig
from munin_jobs.slurm import RunResult, SubmitSpec, SudoSlurm

from conftest import BOB

SPEC = SubmitSpec(job_id="j3f9a0c1b2d4e", pool_user="munin-job-007", job_dir="/srv/munin-jobs/j3f9a0c1b2d4e",
                  cpus=4, mem_gb=16, gpus=0, time_min=90, entry="fit.py", image="sci-python")


class _Runner:
    def __init__(self):
        self.calls = []

    async def run(self, argv, timeout):
        self.calls.append(argv)
        return RunResult(0, b"77\n", b"")


def test_argv_has_no_requeue_and_no_deadline_by_default():
    argv = SudoSlurm(_Runner(), sacct=True).submit_argv(SPEC)
    i = argv.index("--account=munin-jobs")
    assert argv[i + 1].startswith("--chdir=") and argv[i + 2] == "--no-requeue"
    assert not any(a.startswith("--deadline") for a in argv)


def test_argv_deadline_is_local_time_of_the_submit_host():
    dl = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
    argv = SudoSlurm(_Runner(), sacct=True).submit_argv(replace(SPEC, deadline=dl))
    want = "--deadline=" + dl.astimezone().strftime("%Y-%m-%dT%H:%M:%S")
    assert want in argv
    assert argv.index(want) < argv.index("--output=/srv/munin-jobs/j3f9a0c1b2d4e/out/log.txt")


def test_dispatch_passes_the_next_drain_start_as_deadline(h):
    seen = []
    real = h.slurm.submit

    async def spy(spec):
        seen.append(spec)
        return await real(spec)
    h.slurm.submit = spy
    h.submitted()
    h.tick()
    assert seen and seen[0].deadline == datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)


def test_no_deadline_when_the_drain_is_disabled(make_harness):
    h = make_harness(JobsConfig(drain=Drain(enabled=False)))
    seen = []
    real = h.slurm.submit

    async def spy(spec):
        seen.append(spec)
        return await real(spec)
    h.slurm.submit = spy
    h.submitted()
    h.tick()
    assert seen and seen[0].deadline is None


def _pool(h, user):
    return h.store.query("SELECT state, job_id FROM pool WHERE user=?", (user,))[0]


def test_job_dropped_on_the_deadline_goes_back_to_the_queue(make_harness):
    # Sunday 2026-12-27 22:00 Berlin = 21:00Z: a 4 h job passes the dispatch
    # check (it would end 01:00Z, the drain starts 03:00Z) ...
    h = make_harness(start=datetime(2026, 12, 27, 21, 0, tzinfo=timezone.utc))
    j = h.submitted(resources={"time_min": 240})
    h.slurm.hold(True)  # ... but sleipnir is full with people's jobs.
    h.tick()
    sid = h.row(j["id"])["slurm_job_id"]
    user = h.row(j["id"])["pool_user"]
    assert sid == "f1001" and user
    h.tick(1800)  # 21:30Z: still fits before 03:00Z, keeps pending
    assert h.row(j["id"])["slurm_job_id"] == sid
    h.tick(2 * 3600)  # 23:30Z: 23:30 + 4 h > 03:00Z, SLURM drops it (DEADLINE)
    r = h.job(j["id"])
    assert r["state"] == "queued" and r["wait_reason"] == "maintenance"
    row = h.row(j["id"])
    assert row["slurm_job_id"] is None and row["pool_user"] is None
    assert _pool(h, user)["state"] == "free"
    assert j["id"] not in h.jobdirs.leased
    assert h.mailer.sent == []
    # Not resubmitted before the drain is over, then it runs normally.
    h.slurm.hold(False)
    h.tick(1800)  # 00:00Z
    assert h.row(j["id"])["slurm_job_id"] is None
    h.tick(6 * 3600)  # 06:00Z Monday, after the drain
    assert h.row(j["id"])["slurm_job_id"] not in (None, sid)
    h.tick(10)
    h.tick(60)
    assert h.job(j["id"])["state"] == "done"


def test_deadline_drop_with_a_cancel_request_ends_cancelled(make_harness):
    h = make_harness(start=datetime(2026, 12, 27, 21, 0, tzinfo=timezone.utc))
    j = h.submitted(resources={"time_min": 240})
    h.slurm.hold(True)
    h.tick()
    sid = h.row(j["id"])["slurm_job_id"]
    # The user cancels; SLURM drops the job on its deadline before scancel lands.
    with h.store.tx() as c:
        h.store.update(c, j["id"], cancel_requested_by="user")
    h.slurm.jobs[sid].state = "DEADLINE"
    h.tick(60)
    assert h.job(j["id"])["state"] == "cancelled"


def test_running_job_reported_deadline_still_fails(make_harness):
    """DEADLINE for a job that had started is not a drain requeue."""
    h = make_harness(start=datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc))
    j = h.submitted(BOB, resources={"time_min": 60})
    h.tick()
    h.tick(10)
    assert h.job(j["id"], BOB)["state"] == "running"
    sid = h.row(j["id"])["slurm_job_id"]
    fj = h.slurm.jobs[sid]
    fj.state, fj.end = "DEADLINE", h.clock.now()
    h.tick(5)
    assert h.job(j["id"], BOB)["state"] == "failed"


def _deadline_drop_with_cancel_during_reclaim(make_harness, by):
    """SLURM drops the job on its deadline; while the poller takes the
    directory back, the user (or an admin) cancels it."""
    h = make_harness(start=datetime(2026, 12, 27, 21, 0, tzinfo=timezone.utc))
    j = h.submitted(resources={"time_min": 240})
    h.slurm.hold(True)
    h.tick()
    sid = h.row(j["id"])["slurm_job_id"]
    user = h.row(j["id"])["pool_user"]
    h.slurm.jobs[sid].state = "DEADLINE"
    real = h.jobdirs.reclaim
    seen = []

    async def reclaim(job_id):
        if job_id == j["id"] and not seen:
            seen.append(job_id)
            await h.broker.cancel(h.row(job_id), by, "admin@example.org" if by == "admin" else None)
        await real(job_id)
    h.jobdirs.reclaim = reclaim
    h.tick(60)
    assert seen
    return h, j, user


def test_cancel_during_the_deadline_reclaim_ends_cancelled(make_harness):
    h, j, user = _deadline_drop_with_cancel_during_reclaim(make_harness, "user")
    r = h.job(j["id"])
    assert r["state"] == "cancelled"
    row = h.row(j["id"])
    assert row["reason"] == "user" and row["ended_at"] and row["expires_at"]
    assert _pool(h, user)["state"] == "free"
    # Nothing is left for later ticks to find.
    h.tick(6 * 3600)
    assert h.job(j["id"])["state"] == "cancelled"


def test_admin_cancel_during_the_deadline_reclaim_mails_like_a_direct_cancel(make_harness):
    h, j, _ = _deadline_drop_with_cancel_during_reclaim(make_harness, "admin")
    row = h.row(j["id"])
    assert row["state"] == "cancelled" and row["reason"] == "admin"
    assert row["cancelled_by_admin"] == "admin@example.org"
    assert len(h.mailer.sent) == 1


def test_dispatch_ends_a_queued_job_with_a_cancel_request_and_no_lease(h):
    """However a queued row ends up with a cancel request and neither a SLURM
    id nor a uid, the next dispatch ends it."""
    j = h.submitted()
    with h.store.tx() as c:
        h.store.update(c, j["id"], cancel_requested_by="user")
    h.tick()
    assert h.job(j["id"])["state"] == "cancelled"
    assert h.row(j["id"])["slurm_job_id"] is None


def test_drain_rechecked_right_before_sbatch(make_harness):
    """The dispatch check passes, but preparing the job (writing the scripts,
    the chown on sleipnir) takes long enough that it now crosses the drain:
    no sbatch, the uid and the directory go back, the job waits."""
    # 22:30Z Sunday: a 240 min job ends 02:30Z, before the 03:00Z drain.
    h = make_harness(start=datetime(2026, 12, 27, 22, 30, tzinfo=timezone.utc))
    j = h.submitted(resources={"time_min": 240})
    real = h.jobdirs.lease
    submits = []
    real_submit = h.slurm.submit

    async def slow_lease(job_id, uid):
        await real(job_id, uid)
        h.clock.advance(45 * 60)    # sleipnir was slow

    async def submit(spec):
        submits.append(spec)
        return await real_submit(spec)
    h.jobdirs.lease = slow_lease
    h.slurm.submit = submit
    h.tick()
    assert submits == []
    row = h.row(j["id"])
    assert (row["state"], row["slurm_job_id"], row["pool_user"], row["wait_reason"]) == \
        ("queued", None, None, "maintenance")
    assert set(r["state"] for r in h.store.query("SELECT state FROM pool")) == {"free"}
    assert j["id"] not in h.jobdirs.leased
