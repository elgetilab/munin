"""job.sh must end with the program's exit status: SLURM records the batch
script's status, so a script that ends in ``echo $? > out/exit_code`` would
report every failed program as COMPLETED 0:0 (finding: 'always exits 0')."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from munin_jobs import poller as poller_mod
from munin_jobs.fake_slurm import Outcome
from munin_jobs.jobscript import job_sh

STUB = "#!/bin/sh\nexit \"${STUB_EXIT:-0}\"\n"


def _run_job_sh(tmp_path: Path, code: int) -> tuple[int, str]:
    jd = tmp_path / "j3f9a0c1b2d4e"
    for a in ("in", "work", "out"):
        (jd / a).mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "apptainer").write_text(STUB)
    os.chmod(bin_dir / "apptainer", 0o755)
    sh = jd / "job.sh"
    sh.write_text(job_sh(job_dir=str(jd), images_dir="/i", image="sci-python", entry="fit.py", args=[], gpus=0))
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "STUB_EXIT": str(code)}
    r = subprocess.run(["bash", str(sh)], env=env, capture_output=True, timeout=30)
    return r.returncode, (jd / "out" / "exit_code").read_text().strip()


@pytest.mark.parametrize("code", [0, 1, 3, 137])
def test_generated_job_sh_exits_with_the_program_status(tmp_path, code):
    rc, written = _run_job_sh(tmp_path, code)
    assert written == str(code)
    assert rc == code


def test_fake_slurm_reports_what_job_sh_exits_with(h):
    """FakeSlurm runs the real job.sh (with a stub apptainer), so the SLURM
    state it reports is the one the script would give the real SLURM."""
    job = h.draft()
    h.slurm.set_outcome(job["id"], Outcome("fail", exit_code=3))
    h.submit(job["id"])
    h.tick()
    h.tick(5)
    h.tick(100)
    assert h.slurm.by_job_id(job["id"]).state == "FAILED"
    r = h.job(job["id"])
    assert (r["state"], r["reason"], r["exit_code"]) == ("failed", "exit_nonzero", 3)


def test_old_job_sh_shape_would_report_completed_and_broker_still_fails_it(h, monkeypatch):
    """A job.sh that swallows the status (the old shape) makes SLURM say
    COMPLETED 0:0. The broker reads out/exit_code and still ends it failed,
    and the mail does not say it finished successfully."""
    def swallowing(**kw):
        sh = job_sh(**kw)
        lines = [ln for ln in sh.splitlines() if not ln.startswith("exit ") and not ln.startswith("rc=")]
        d = kw["job_dir"].rstrip("/")
        lines = [ln if "out/exit_code" not in ln else f"echo $? > {d}/out/exit_code" for ln in lines]
        return "\n".join(lines) + "\n"
    monkeypatch.setattr(poller_mod, "job_sh", swallowing)
    job = h.draft(notify=True)
    h.slurm.set_outcome(job["id"], Outcome("fail", exit_code=3))
    h.submit(job["id"])
    h.tick()
    h.tick(5)
    h.tick(100)
    assert h.slurm.by_job_id(job["id"]).state == "COMPLETED"
    r = h.job(job["id"])
    assert (r["state"], r["reason"], r["exit_code"]) == ("failed", "exit_nonzero", 3)
    assert h.mailer.sent and not any("successfully" in m.subject + m.body for m in h.mailer.sent)


def test_success_still_done(h):
    job = h.submitted()
    h.tick()
    h.tick(5)
    h.tick(100)
    assert h.slurm.by_job_id(job["id"]).state == "COMPLETED"
    r = h.job(job["id"])
    assert (r["state"], r["exit_code"]) == ("done", 0)
