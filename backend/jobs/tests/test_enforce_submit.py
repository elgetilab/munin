"""SLURM enforcement before every sbatch: the preflight checks
AccountingStorageEnforce once at startup, but it can be switched off while
the broker runs (the rollback of Hugin's step 7). SudoSlurm checks again
before each submit (cached) and refuses to sbatch without it; the poller
keeps such a job queued and tries again later."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import replace

import pytest

from munin_jobs import slurm as slurm_mod
from munin_jobs.config import JobsConfig
from munin_jobs.slurm import (ENFORCE_NEEDED, BackendError, EnforcementError, RunResult, SubmitSpec, SudoSlurm,
                              enforce_values)

SPEC = SubmitSpec(job_id="j3f9a0c1b2d4e", pool_user="munin-job-007", job_dir="/srv/munin-jobs/j3f9a0c1b2d4e",
                  cpus=4, mem_gb=16, gpus=0, time_min=90, entry="fit.py", image="sci-python")

GOOD = "ClusterName = hugin\nAccountingStorageEnforce = associations,limits,qos,safe\nAuthType = auth/munge\n"
NO_QOS = "AccountingStorageEnforce = associations,limits\n"
NONE = "AccountingStorageEnforce = none\n"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Runner:
    """Answers scontrol show config with ``config`` (or fails), sbatch with
    an id; records every call."""

    def __init__(self, config: str = GOOD, scontrol_rc: int = 0):
        self.config, self.scontrol_rc = config, scontrol_rc
        self.calls: list[list[str]] = []

    async def run(self, argv, timeout):
        self.calls.append(list(argv))
        if argv[:3] == ["/usr/bin/scontrol", "show", "config"]:
            if self.scontrol_rc:
                return RunResult(self.scontrol_rc, b"", b"slurm_load_ctl_conf error")
            return RunResult(0, self.config.encode(), b"")
        if "/usr/bin/sbatch" in argv:
            return RunResult(0, b"4242\n", b"")
        return RunResult(0, b"", b"")

    def count(self, what: str) -> int:
        return sum(1 for a in self.calls if what in a)


def make(runner: Runner, clock: Clock, **kw) -> SudoSlurm:
    return SudoSlurm(runner, sacct=True, check_enforce=True, monotonic=clock, **kw)


def run(c):
    return asyncio.run(c)


def test_enforce_values_shared_with_preflight():
    from munin_jobs import preflight
    assert preflight.enforce_values is enforce_values and preflight.ENFORCE_NEEDED is ENFORCE_NEEDED
    assert enforce_values(GOOD) == {"associations", "limits", "qos", "safe"}


def test_enforcement_present_runs_sbatch():
    r = Runner()
    assert run(make(r, Clock()).submit(SPEC)) == "4242"
    assert r.calls[0] == ["/usr/bin/scontrol", "show", "config"]
    assert r.count("/usr/bin/sbatch") == 1


@pytest.mark.parametrize("config", [NO_QOS, NONE, "ClusterName = hugin\n"])
def test_missing_value_refuses_without_sbatch(config, caplog):
    r = Runner(config)
    with caplog.at_level(logging.WARNING, logger="munin-jobs"):
        with pytest.raises(EnforcementError) as e:
            run(make(r, Clock()).submit(SPEC))
    # A BackendError: SLURM could not be used, nothing is known about the job.
    assert isinstance(e.value, BackendError)
    assert r.count("/usr/bin/sbatch") == 0
    assert "step 7" in caplog.text and "AccountingStorageEnforce" in caplog.text


def test_scontrol_failure_refuses_without_sbatch():
    r = Runner(scontrol_rc=1)
    with pytest.raises(EnforcementError):
        run(make(r, Clock()).submit(SPEC))
    assert r.count("/usr/bin/sbatch") == 0


def test_success_cached_for_ttl():
    r, clk = Runner(), Clock()
    s = make(r, clk, enforce_ttl_s=120)
    run(s.submit(SPEC))
    clk.t += 119
    run(s.submit(SPEC))
    assert r.count("/usr/bin/scontrol") == 1 and r.count("/usr/bin/sbatch") == 2
    # Past the TTL it asks again, and sees enforcement switched off.
    clk.t += 2
    r.config = NO_QOS
    with pytest.raises(EnforcementError):
        run(s.submit(SPEC))
    assert r.count("/usr/bin/scontrol") == 2 and r.count("/usr/bin/sbatch") == 2


def test_failure_cached_briefly_and_never_as_success():
    r, clk = Runner(NO_QOS), Clock()
    s = make(r, clk, enforce_ttl_s=120)
    with pytest.raises(EnforcementError):
        run(s.submit(SPEC))
    # Within the short retry window: refused again without asking scontrol.
    clk.t += slurm_mod.ENFORCE_RETRY_S - 1
    with pytest.raises(EnforcementError):
        run(s.submit(SPEC))
    assert r.count("/usr/bin/scontrol") == 1
    # Fixed, and the window is over: asks again and submits.
    r.config = GOOD
    clk.t += 2
    assert run(s.submit(SPEC)) == "4242"
    assert r.count("/usr/bin/scontrol") == 2 and r.count("/usr/bin/sbatch") == 1


def test_require_enforce_false_warns_and_submits(caplog):
    r = Runner(NONE)
    with caplog.at_level(logging.WARNING, logger="munin-jobs"):
        assert run(make(r, Clock(), require_enforce=False).submit(SPEC)) == "4242"
    assert "UNSAFE" in caplog.text and "step 7" in caplog.text
    assert r.count("/usr/bin/sbatch") == 1


def test_from_config_turns_the_check_on():
    cfg = replace(JobsConfig(), require_enforce=False, enforce_check_s=200)
    s = SudoSlurm.from_config(cfg, Runner())
    assert (s.check_enforce, s.require_enforce, s.enforce_ttl_s) == (True, False, 200)


def test_poller_keeps_a_refused_job_queued(h, monkeypatch):
    real = h.slurm.submit
    refuse = {"on": True}

    async def submit(spec):
        if refuse["on"]:
            raise EnforcementError("SLURM does not enforce associations,limits,qos")
        return await real(spec)
    monkeypatch.setattr(h.slurm, "submit", submit)
    j = h.submitted()
    h.tick()
    row = h.row(j["id"])
    assert (row["state"], row["slurm_job_id"], row["pool_user"], row["wait_reason"]) == \
        ("queued", None, None, "slurm")
    assert h.store.query("SELECT state FROM pool WHERE user='munin-job-001'")[0]["state"] == "free"
    assert j["id"] not in h.jobdirs.leased
    # Still queued on the next ticks, then submitted once SLURM enforces again.
    h.tick(30)
    assert h.row(j["id"])["state"] == "queued"
    refuse["on"] = False
    h.tick(30)
    row = h.row(j["id"])
    assert row["slurm_job_id"] is not None and row["pool_user"] is not None


def test_fake_backend_never_checks(h, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("FakeSlurm must not check enforcement")
    monkeypatch.setattr(slurm_mod, "enforce_values", boom)
    j = h.submitted()
    h.tick()
    assert h.row(j["id"])["slurm_job_id"] is not None


def _pool_states(h):
    return {r["user"]: r["state"] for r in h.store.query("SELECT user, state FROM pool")}


def test_dispatch_checks_enforcement_once_before_leasing_anything(h, monkeypatch):
    """Enforcement off: no uid is leased, no directory chowned and taken back
    on every tick; the jobs just wait (wait_reason slurm)."""
    asked = []

    async def ensure_enforced():
        asked.append(1)
        raise EnforcementError("SLURM does not enforce associations,limits,qos")
    monkeypatch.setattr(h.slurm, "ensure_enforced", ensure_enforced, raising=False)
    jobs = [h.submitted(), h.submitted()]
    before = len(asked)
    for _ in range(3):
        h.tick(30)
    assert len(asked) - before == 3          # once per tick, not per job
    assert not [c for c in h.jobdirs.calls if c[0] in ("lease", "reclaim")]
    assert set(_pool_states(h).values()) == {"free"}
    for j in jobs:
        row = h.row(j["id"])
        assert (row["state"], row["pool_user"], row["wait_reason"]) == ("queued", None, "slurm")
    monkeypatch.setattr(h.slurm, "ensure_enforced", lambda: asyncio.sleep(0), raising=False)
    h.tick(30)
    assert all(h.row(j["id"])["slurm_job_id"] for j in jobs)


def _refused_with_a_stuck_reclaim(h, monkeypatch):
    real_submit, real_reclaim = h.slurm.submit, h.jobdirs.reclaim
    state = {"refuse": True, "reclaim_fails": True}

    async def submit(spec):
        if state["refuse"]:
            raise EnforcementError("SLURM does not enforce associations,limits,qos")
        return await real_submit(spec)

    async def reclaim(job_id):
        if state["reclaim_fails"]:
            raise OSError("munin-jobdir reclaim: cannot reach the job node: ssh: timeout")
        await real_reclaim(job_id)
    monkeypatch.setattr(h.slurm, "submit", submit)
    monkeypatch.setattr(h.jobdirs, "reclaim", reclaim)
    j = h.submitted()
    h.tick()
    return j, state


def test_reclaim_failure_after_a_refused_submit_keeps_the_job_and_quarantines_the_uid(h, monkeypatch):
    j, state = _refused_with_a_stuck_reclaim(h, monkeypatch)
    row = h.row(j["id"])
    user = row["pool_user"]
    assert row["state"] == "queued" and row["slurm_job_id"] is None and user
    assert _pool_states(h)[user] == "quarantined"
    assert h.mailer.sent == []
    # While sleipnir stays away the job waits (reconcile tries again).
    h.tick(300)
    assert h.row(j["id"])["state"] == "queued"
    assert _pool_states(h)[user] == "quarantined"
    # Back: the directory comes home, the uid is checked and freed, the job runs.
    state["reclaim_fails"] = False
    state["refuse"] = False
    h.tick(300)
    assert _pool_states(h)[user] in ("free", "leased")
    h.tick(30)
    row = h.row(j["id"])
    assert row["slurm_job_id"] is not None
    h.tick(10)
    h.tick(60)
    assert h.job(j["id"])["state"] == "done"


def test_cancel_while_the_reclaim_is_stuck_ends_cancelled_once_it_works(h, monkeypatch):
    j, state = _refused_with_a_stuck_reclaim(h, monkeypatch)
    user = h.row(j["id"])["pool_user"]
    r = h.req("POST", f"/jobs/{j['id']}/cancel")
    assert r.status_code == 200, r.text
    assert h.row(j["id"])["state"] == "queued"
    state["reclaim_fails"] = False
    h.tick(300)
    assert h.job(j["id"])["state"] == "cancelled"
    assert _pool_states(h)[user] == "free"
