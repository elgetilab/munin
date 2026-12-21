"""End of a job: the uid's processes are killed (and gone) before the
directory is reclaimed and measured, and the broker refuses the real SLURM
backend unless the helper runs on the job node (finding: 'uid release checks
run on hugin, directory reclaimed before leftover processes are killed')."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from munin_jobs.config import JobsConfig
from munin_jobs.jobdir import SudoJobDirs
from munin_jobs.preflight import PreflightError, preflight
from munin_jobs.slurm import RunResult


def _job_calls(h, job_id: str) -> list[str]:
    return [c[0] for c in h.jobdirs.calls if job_id in c or (c[0] == "kill")]


def test_kill_comes_before_reclaim_and_measure(h):
    j = h.submitted()
    h.tick()
    h.tick(5)
    h.jobdirs.calls.clear()
    h.tick(30)
    assert h.job(j["id"])["state"] == "done"
    names = _job_calls(h, j["id"])
    assert names.index("kill") < names.index("reclaim") < names.index("du")


def test_processes_left_keep_the_job_and_directory_until_they_are_gone(h):
    j = h.submitted()
    h.tick()
    h.tick(5)
    h.jobdirs.stuck[61001] = "process left: 4242"
    h.tick(30)
    assert h.job(j["id"])["state"] == "running"
    assert h.jobdirs.leased.get(j["id"]) == 61001      # not reclaimed
    assert "reclaim" not in _job_calls(h, j["id"])
    del h.jobdirs.stuck[61001]
    h.tick(15)
    assert h.job(j["id"])["state"] == "done"
    assert h.store.query("SELECT state FROM pool WHERE user='munin-job-001'")[0]["state"] == "free"


class Runner:
    def __init__(self, out: str, rc: int = 0):
        self.out, self.rc, self.calls = out, rc, []

    async def run(self, argv, timeout):
        self.calls.append(list(argv))
        return RunResult(self.rc, self.out.encode(), b"")


def _check(cfg, out, rc=0):
    """Only the node and quota checks; test_remote.py covers the others."""
    cfg = replace(cfg, jobdir_transport="sudo", require_helper_match=False, require_enforce=False)
    runner = Runner(out, rc)
    jd = SudoJobDirs("/srv/munin-jobs", runner, cfg.jobdir_helper)
    pool = {name: uid for name, uid in cfg.pool()}
    return asyncio.run(preflight(cfg, jd, runner, lookup_user=lambda n: SimpleNamespace(pw_uid=pool[n])))


def test_preflight_refuses_a_helper_off_the_job_node():
    cfg = JobsConfig()
    with pytest.raises(PreflightError, match="hugin"):
        _check(cfg, "node=hugin\nquota=xfs\n")


def test_preflight_refuses_no_quota():
    with pytest.raises(PreflightError, match="quota"):
        _check(JobsConfig(), "node=sleipnir\nquota=none\n")


def test_preflight_refuses_an_unreachable_helper():
    with pytest.raises(PreflightError):
        _check(JobsConfig(), "", rc=1)


def test_preflight_passes_on_the_job_node_with_quota():
    assert _check(JobsConfig(), "node=sleipnir\nquota=xfs\n") == {"node": "sleipnir", "quota": "xfs"}


def test_preflight_opt_outs_are_explicit():
    cfg = replace(JobsConfig(), require_job_node=False, require_quota=False)
    assert _check(cfg, "node=hugin\nquota=none\n")["node"] == "hugin"


def test_sudo_jobdirs_kill_and_whereami_argv():
    r = Runner("node=sleipnir\nquota=xfs\n")
    jd = SudoJobDirs("/srv/munin-jobs", r)
    assert asyncio.run(jd.kill_uid(61007)) == (True, "")
    asyncio.run(jd.whereami())
    assert r.calls == [["sudo", "-n", "/usr/local/sbin/munin-jobdir", "kill", "61007"],
                       ["sudo", "-n", "/usr/local/sbin/munin-jobdir", "whereami"]]
    bad = SudoJobDirs("/srv/munin-jobs", Runner("process left: 1 2", rc=1))
    assert asyncio.run(bad.kill_uid(61007)) == (False, "process left: 1 2")
