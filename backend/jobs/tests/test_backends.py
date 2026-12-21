"""The real backend pieces with a stubbed command runner (exact argv, output
parsing), job.sh as text, the state mapping, configuration and the drain."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from munin_jobs import config as config_mod
from munin_jobs import states
from munin_jobs.config import Drain, JobsConfig
from munin_jobs.jobdir import SudoJobDirs
from munin_jobs.jobscript import command, job_json, job_sh
from munin_jobs.slurm import BackendError, RunResult, SlurmStatus, SubmitError, SubmitSpec, SudoSlurm, parse_duration, parse_mem_mb


class StubRunner:
    def __init__(self, replies=None):
        self.calls: list[list[str]] = []
        self.replies = list(replies or [])

    async def run(self, argv, timeout):
        self.calls.append(list(argv))
        if self.replies:
            r = self.replies.pop(0)
            return r if isinstance(r, RunResult) else RunResult(0, r.encode() if isinstance(r, str) else r, b"")
        return RunResult(0, b"", b"")


def run(c):
    return asyncio.run(c)


SPEC = SubmitSpec(job_id="j3f9a0c1b2d4e", pool_user="munin-job-007", job_dir="/srv/munin-jobs/j3f9a0c1b2d4e",
                  cpus=4, mem_gb=16, gpus=1, time_min=90, entry="fit.py", image="pytorch-cuda")


# ── SudoSlurm ───────────────────────────────────────────────────────────────

def test_sbatch_argv_exact():
    r = StubRunner(["4242\n"])
    s = SudoSlurm(r, sacct=True)
    assert run(s.submit(SPEC)) == "4242"
    assert r.calls == [[
        "sudo", "-n", "-u", "munin-job-007", "/usr/bin/sbatch", "--parsable", "--partition=munin-jobs",
        "--account=munin-jobs", "--chdir=/srv/munin-jobs/j3f9a0c1b2d4e/work", "--no-requeue", "--job-name=munin-j3f9a0c1b2d4e", "--cpus-per-task=4", "--mem=16G", "--time=90",
        "--gres=gpu:batch:1", "--output=/srv/munin-jobs/j3f9a0c1b2d4e/out/log.txt",
        "/srv/munin-jobs/j3f9a0c1b2d4e/job.sh"]]
    cpu = replace(SPEC, gpus=0)
    assert not any(a.startswith("--gres") for a in s.submit_argv(cpu))


def test_sbatch_cluster_suffix_and_errors():
    s = SudoSlurm(StubRunner(["4243;hugin\n"]), sacct=True)
    assert run(s.submit(SPEC)) == "4243"
    s = SudoSlurm(StubRunner([RunResult(1, b"", b"sbatch: error: Invalid account")]), sacct=True)
    with pytest.raises(SubmitError, match="Invalid account"):
        run(s.submit(SPEC))
    s = SudoSlurm(StubRunner(["Submitted batch job 12\n"]), sacct=True)
    with pytest.raises(SubmitError):
        run(s.submit(SPEC))


def test_scancel_argv():
    r = StubRunner()
    run(SudoSlurm(r, sacct=True).cancel("4242", "munin-job-007"))
    assert r.calls == [["sudo", "-n", "-u", "munin-job-007", "/usr/bin/scancel", "4242"]]
    with pytest.raises(ValueError):
        run(SudoSlurm(r, sacct=True).cancel("1;rm -rf /", "munin-job-007"))


def test_poll_squeue_then_sacct():
    squeue = "10|RUNNING|None|2026-12-21T11:00:00\n11|PENDING|ReqNodeNotAvail|N/A\n"
    sacct = ("12|COMPLETED|0:0|2026-12-21T10:00:00|2026-12-21T10:05:00|300|00:10:00|\n"
             "12.batch|COMPLETED|0:0|2026-12-21T10:00:00|2026-12-21T10:05:00|300|00:10:00|2048K\n"
             "13|CANCELLED by 61007|0:15|2026-12-21T10:00:00|2026-12-21T10:01:00|60|00:00:30|\n")
    r = StubRunner([squeue, sacct])
    out = run(SudoSlurm(r, sacct=True).poll(["10", "11", "12", "13", "14"]))
    assert r.calls[0] == ["/usr/bin/squeue", "--noheader", "--jobs=10,11,12,13,14", "--format=%i|%T|%r|%S"]
    assert r.calls[1] == ["/usr/bin/sacct", "--noheader", "--parsable2", "--jobs=12,13,14",
                          "--format=JobID,State,ExitCode,Start,End,ElapsedRaw,TotalCPU,MaxRSS"]
    assert out["10"].state == "RUNNING" and out["10"].reason is None and out["10"].start is not None
    assert (out["11"].state, out["11"].reason) == ("PENDING", "ReqNodeNotAvail")
    assert (out["12"].state, out["12"].exit_code) == ("COMPLETED", 0)
    assert (out["13"].state, out["13"].exit_code) == ("CANCELLED", 128 + 15)
    assert out["14"].state == "GONE"


def test_find_by_name_squeue_then_sacct():
    r = StubRunner(["4242\n"])
    assert run(SudoSlurm(r, sacct=True).find("j3f9a0c1b2d4e")) == "4242"
    assert r.calls == [["/usr/bin/squeue", "--noheader", "--name=munin-j3f9a0c1b2d4e", "--format=%i"]]
    r = StubRunner(["", "4240\n4240.batch\n4241\n"])
    assert run(SudoSlurm(r, sacct=True).find("j3f9a0c1b2d4e")) == "4241"
    assert r.calls[1] == ["/usr/bin/sacct", "--noheader", "--parsable2", "--allusers",
                          "--name=munin-j3f9a0c1b2d4e", "--starttime=now-7days", "--format=JobID"]
    r = StubRunner([""])
    assert run(SudoSlurm(r, sacct=False).find("j3f9a0c1b2d4e")) is None and len(r.calls) == 1
    with pytest.raises(BackendError):
        run(SudoSlurm(StubRunner([RunResult(1, b"", b"down")]), sacct=True).find("j3f9a0c1b2d4e"))
    with pytest.raises(ValueError):
        run(SudoSlurm(StubRunner(), sacct=True).find("x,--all"))


def test_poll_squeue_failure_raises_not_gone():
    r = StubRunner([RunResult(1, b"", b"slurm_load_jobs error: Unable to contact slurm controller")])
    with pytest.raises(BackendError):
        run(SudoSlurm(r, sacct=True).poll(["10"]))
    # All ids unknown to squeue: an empty answer, then sacct decides.
    r = StubRunner([RunResult(1, b"", b"slurm_load_jobs error: Invalid job id specified"), ""])
    assert run(SudoSlurm(r, sacct=True).poll(["10"]))["10"].state == "GONE"


def test_poll_without_sacct():
    r = StubRunner([""])
    out = run(SudoSlurm(r, sacct=False).poll(["10"]))
    assert out["10"].state == "GONE" and len(r.calls) == 1


def test_accounting_parse():
    sacct = ("12|COMPLETED|0:0|2026-12-21T10:00:00|2026-12-21T10:05:00|300|1-00:10:00|\n"
             "12.batch|COMPLETED|0:0|x|y|300|00:10:00|1.5G\n12.extern|COMPLETED|0:0|x|y|300|00:00:00|512K\n")
    acct = run(SudoSlurm(StubRunner([sacct]), sacct=True).accounting("12"))
    assert (acct.elapsed_s, acct.cpu_seconds, acct.max_rss_mb) == (300, 86400 + 600, 1536)
    assert run(SudoSlurm(StubRunner(), sacct=False).accounting("12")) is None
    assert parse_duration("01:02.500") == 62 and parse_duration("2:03:04") == 7384
    assert parse_mem_mb("2048K") == 2 and parse_mem_mb("") is None


def test_node_info_parse():
    line = ("NodeName=sleipnir Arch=x86_64 CoresPerSocket=12 CPUAlloc=6 CPUEfctv=16 CPUTot=24 CPULoad=3.20 "
            "AvailableFeatures=(null) State=MIXED+DRAIN ThreadsPerCore=1\n")
    r = StubRunner([line])
    n = run(SudoSlurm(r, sacct=True).node_info())
    assert r.calls == [["/usr/bin/scontrol", "show", "node", "sleipnir", "--oneliner"]]
    assert (n.name, n.state, n.cpu_load, n.cpus_alloc, n.cpus_total) == ("sleipnir", "MIXED+DRAIN", 3.2, 6, 16)
    assert run(SudoSlurm(StubRunner([RunResult(1, b"", b"x")]), sacct=True).node_info()) is None


# ── SudoJobDirs ─────────────────────────────────────────────────────────────

def test_sudo_jobdirs_argv():
    r = StubRunner(["", "", "", "", b"12\nhello world!", "4096\n", RunResult(1, b"process left: 4242\n", b"")])
    d = SudoJobDirs("/srv/munin-jobs", r)
    jid = "j3f9a0c1b2d4e"
    run(d.create(jid))
    run(d.lease(jid, 61007))
    run(d.reclaim(jid))
    run(d.delete(jid))
    assert run(d.read_log(jid, 0, 12)) == (b"hello world!", 12)
    assert run(d.usage_bytes(jid, "work")) == 4096
    assert run(d.uid_clean(61007)) == (False, "process left: 4242")
    h = "/usr/local/sbin/munin-jobdir"
    assert r.calls == [
        ["sudo", "-n", h, "create", jid], ["sudo", "-n", h, "lease", jid, "61007"],
        ["sudo", "-n", h, "reclaim", jid], ["sudo", "-n", h, "delete", jid],
        ["sudo", "-n", h, "log", jid, "0", "12"], ["sudo", "-n", h, "du", jid, "work"],
        ["sudo", "-n", h, "check", "61007"]]
    with pytest.raises(ValueError):
        run(d.create("../etc"))
    with pytest.raises(ValueError):
        run(d.usage_bytes(jid, "../x"))


# ── job.sh ──────────────────────────────────────────────────────────────────

def test_job_sh_text():
    sh = job_sh(job_dir="/srv/munin-jobs/j3f9a0c1b2d4e", images_dir="/srv/munin-jobs/images", image="sci-python",
                entry="fit.py", args=["--n", "100"], gpus=0)
    assert sh == (
        "#!/bin/bash\n"
        "# Generated by the Munin jobs broker. Do not edit.\n"
        "apptainer exec --containall --cleanenv --no-home --no-mount tmp \\\n"
        "    --net --network none \\\n"
        "    --env PYTHONUNBUFFERED=1,MPLBACKEND=Agg \\\n"
        "    --bind /srv/munin-jobs/j3f9a0c1b2d4e/in:/in:ro,/srv/munin-jobs/j3f9a0c1b2d4e/work:/work,"
        "/srv/munin-jobs/j3f9a0c1b2d4e/tmp:/tmp \\\n"
        "    --pwd /work /srv/munin-jobs/images/sci-python.sif \\\n"
        "    env HOME=/tmp TMPDIR=/tmp MPLCONFIGDIR=/tmp/matplotlib python /in/fit.py --n 100\n"
        "rc=$?\n"
        "echo \"$rc\" > /srv/munin-jobs/j3f9a0c1b2d4e/out/exit_code\n"
        "exit \"$rc\"\n")
    gpu = job_sh(job_dir="/d/j3f9a0c1b2d4e", images_dir="/i", image="pytorch-cuda", entry="a.sh", args=[], gpus=1)
    assert "--net --network none --nv \\\n" in gpu and "/i/pytorch-cuda.sif \\\n    env HOME=/tmp TMPDIR=/tmp MPLCONFIGDIR=/tmp/matplotlib bash /in/a.sh\n" in gpu


def test_command_quoting_and_notebook():
    assert command("nb/an alysis.ipynb", ["ignored"]) == "papermill '/in/nb/an alysis.ipynb' '/work/an alysis.out.ipynb'"
    assert command("x.py", ["; rm -rf /", "$(id)", "a'b"]) == "python /in/x.py '; rm -rf /' '$(id)' 'a'\"'\"'b'"
    for bad in ("../x.py", "x.exe", ".x.py"):
        with pytest.raises(Exception):
            command(bad, [])
    with pytest.raises(ValueError):
        command("x.py", ["a\x00b"])


def test_job_json():
    j = {"id": "j3f9a0c1b2d4e", "image": "sci-python", "entry": "fit.py", "args": [], "cpus": 1, "mem_gb": 2,
         "gpus": 0, "time_min": 3, "created_at": "2026-12-21T10:00:00Z", "user_email": "person@example.org"}
    txt = job_json(j)
    assert '"resources": {' in txt and "person@example.org" not in txt


# ── states ──────────────────────────────────────────────────────────────────

def test_allowed_transitions():
    states.check("draft", "queued")
    states.check("queued", "done")
    states.check("oom", "expired")
    for a, b in (("draft", "running"), ("running", "queued"), ("done", "failed"), ("expired", "done"),
                 ("cancelled", "running"), ("draft", "expired")):
        with pytest.raises(states.InvalidTransition):
            states.check(a, b)


def test_transition_rejects_and_logs(h):
    from munin_jobs.db import Conflict
    j = h.create()
    with h.store.tx() as c:
        with pytest.raises(states.InvalidTransition):
            h.store.transition(c, j["id"], "running", h.clock.now())
    with h.store.tx() as c:
        with pytest.raises(Conflict):
            h.store.transition(c, j["id"], "queued", h.clock.now(), expect={"queued"})
    assert [e["to_state"] for e in h.store.events(j["id"])] == ["draft"]


@pytest.mark.parametrize("slurm,kw,expect", [
    ("PENDING", {}, ("queued", None, "slurm")),
    ("PENDING", {"pending_reason": "ReqNodeNotAvail"}, ("queued", None, "maintenance")),
    ("PENDING", {"pending_reason": "Reservation"}, ("queued", None, "maintenance")),
    ("PENDING", {"node_draining": True}, ("queued", None, "maintenance")),
    ("CONFIGURING", {}, ("queued", None, "slurm")),
    ("REQUEUED", {}, ("queued", None, "slurm")),
    ("RUNNING", {}, ("running", None, None)),
    ("COMPLETING", {}, ("running", None, None)),
    ("COMPLETED", {"exit_code": 0}, ("done", None, None)),
    ("COMPLETED", {"exit_code": 2}, ("failed", "exit_nonzero", None)),
    ("FAILED", {"exit_code": 1}, ("failed", "exit_nonzero", None)),
    ("TIMEOUT", {}, ("timeout", "time_limit", None)),
    ("OUT_OF_MEMORY", {}, ("oom", "memory_limit", None)),
    ("CANCELLED", {"cancel_requested_by": "user"}, ("cancelled", "user", None)),
    ("CANCELLED by 61007", {"cancel_requested_by": "admin"}, ("cancelled", "admin", None)),
    ("CANCELLED", {}, ("failed", "cancelled_externally", None)),
    ("NODE_FAIL", {}, ("failed", "node_fail", None)),
    ("BOOT_FAIL", {}, ("failed", "node_fail", None)),
    ("PREEMPTED", {}, ("failed", "node_fail", None)),
    ("DEADLINE", {}, ("failed", "node_fail", None)),
    ("GONE", {}, ("failed", "lost", None)),
])
def test_from_slurm(slurm, kw, expect):
    m = states.from_slurm(slurm, **kw)
    assert (m.state, m.reason, m.wait_reason) == expect


# ── config and drain ────────────────────────────────────────────────────────

def test_config_yaml_env_overrides(tmp_path):
    y = tmp_path / "jobs.yml"
    y.write_text("limits:\n  max_active: 3\nceiling:\n  cpus: 6\ndrain:\n  at: '05:00'\n"
                 "defaults:\n  cpus: 1\npool:\n  size: 4\npoll_seconds: 5\n")
    env = {"MUNIN_JOBS_ROOT": "/tmp/r", "MUNIN_JOBS_SACCT": "0", "SMTP_HOST": "smtp.example.org",
           "JOBS_SMTP_PORT": "2525", "MUNIN_DOMAIN": "example.org", "MUNIN_JOBS_BACKEND": "fake"}
    cfg = config_mod.load(str(y), env=env, db="/tmp/x.db")
    assert cfg.limits.max_active == 3 and cfg.limits.max_cpus == 8 and cfg.ceiling.cpus == 6
    assert cfg.drain.at == "05:00" and cfg.default_resources["cpus"] == 1 and cfg.default_resources["mem_gb"] == 8
    assert cfg.pool() == [(f"munin-job-00{i}", 61000 + i) for i in range(1, 5)]
    assert (cfg.root, cfg.sacct, cfg.smtp_host, cfg.smtp_port, cfg.db, cfg.backend, cfg.poll_seconds) == \
        ("/tmp/r", False, "smtp.example.org", 2525, "/tmp/x.db", "fake", 5)
    assert cfg.job_url("j1") == "https://chat.example.org/compute/j1"
    y.write_text("bogus: 1\n")
    with pytest.raises(ValueError):
        config_mod.load(str(y), env={})
    with pytest.raises(ValueError):
        config_mod.load(str(tmp_path / "missing.yml"), env={"MUNIN_JOBS_BACKEND": "docker"})


def test_repo_yaml_matches_defaults():
    from pathlib import Path
    y = Path(__file__).resolve().parents[2] / "config" / "munin-jobs.yml"
    cfg = config_mod.load(str(y), env={})
    d = JobsConfig()
    assert (cfg.limits, cfg.ceiling, cfg.drain, cfg.default_resources, cfg.pool(), cfg.log_keep_bytes) == \
        (d.limits, d.ceiling, d.drain, d.default_resources, d.pool(), d.log_keep_bytes)
    assert [i["id"] for i in cfg.images] == ["sci-python", "pytorch-cuda"]


def U(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_drain_window_and_crossing():
    d = Drain()
    # Winter (CET): Monday 04:00 Berlin = 03:00Z; summer (CEST) = 02:00Z.
    assert d.window(U(2026, 12, 21, 10)) == (U(2026, 12, 28, 3), U(2026, 12, 28, 5))
    assert d.window(U(2027, 6, 1, 10))[0] == U(2027, 6, 7, 2)
    assert d.window(U(2026, 12, 28, 4))[0] == U(2026, 12, 28, 3)  # draining now
    assert d.crosses(U(2026, 12, 28, 0, 30), 240) and not d.crosses(U(2026, 12, 28, 0, 30), 60)
    assert d.crosses(U(2026, 12, 28, 4), 1)
    assert not d.crosses(U(2026, 12, 28, 5), 240)
    assert Drain(enabled=False).window(U(2026, 12, 28, 4)) is None
