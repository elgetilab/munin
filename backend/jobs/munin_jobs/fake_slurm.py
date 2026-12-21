"""FakeSlurm (section 3.2): a deterministic SLURM for tests and for running
the whole stack on a laptop. No randomness, time only from the injected
clock, and state changes only inside poll()."""
from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from .clock import Clock
from .config import Ceiling
from .jobdir import JobDirs
from .slurm import Accounting, ClusterNodes, GpuLoad, NodeInfo, NodeLoad, SlurmStatus, SubmitError, SubmitSpec

KINDS = ("done", "fail", "timeout", "oom", "hang")
MAX_LOG_LINES_PER_POLL = 600


@dataclass(frozen=True)
class Outcome:
    kind: str
    run_s: Optional[int] = None
    exit_code: Optional[int] = None
    start_after_s: Optional[int] = None


@dataclass
class FakeJob:
    slurm_id: str
    spec: SubmitSpec
    kind: str
    run_s: int
    start_after_s: int
    exit_code_override: Optional[int]
    submitted: datetime
    state: str = "PENDING"
    reason: Optional[str] = "Priority"
    not_before: Optional[datetime] = None
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    exit_code: Optional[int] = None
    cancel_pending: bool = False
    logged_s: int = 0
    forgotten: bool = False
    events: list[str] = field(default_factory=list)


def kind_from_entry(entry: str) -> str:
    name = entry.rsplit("/", 1)[-1].lower()
    for k in ("fail", "timeout", "oom", "hang"):
        if k in name:
            return k
    return "done"


class FakeSlurm:
    name = "fake"

    def __init__(self, clock: Clock, jobdirs: JobDirs, *, start_after_s: int = 5, run_s: int = 20,
                 ceiling: Ceiling = Ceiling(cpus=8, mem_gb=48, gpus=1)):
        self.clock = clock
        self.jobdirs = jobdirs
        self.start_after_s = start_after_s
        self.run_s = run_s
        self.ceiling = ceiling
        self.jobs: dict[str, FakeJob] = {}
        self._outcomes: dict[str, Outcome] = {}
        self._fail_next: Optional[str] = None
        self._held = False
        self._next_id = 1001
        self.cancels: list[tuple[str, str]] = []
        self._stub: Optional[str] = None

    # ── test controls ───────────────────────────────────────────────────

    def set_outcome(self, job_id: str, outcome: Outcome) -> None:
        if outcome.kind not in KINDS:
            raise ValueError(outcome.kind)
        self._outcomes[job_id] = outcome

    def fail_next_submit(self, message: str) -> None:
        self._fail_next = message

    def forget(self, slurm_id: str) -> None:
        self.jobs[slurm_id].forgotten = True

    def hold(self, held: bool) -> None:
        if self._held and not held:
            now = self.clock.now()
            for j in self.jobs.values():
                if j.state == "PENDING":
                    j.not_before = max(j.not_before or now, now)
        self._held = held

    def by_job_id(self, job_id: str) -> Optional[FakeJob]:
        return next((j for j in self.jobs.values() if j.spec.job_id == job_id), None)

    # ── SlurmBackend ────────────────────────────────────────────────────

    async def submit(self, spec: SubmitSpec) -> str:
        if self._fail_next is not None:
            msg, self._fail_next = self._fail_next, None
            raise SubmitError(msg)
        o = self._outcomes.get(spec.job_id) or Outcome(kind_from_entry(spec.entry))
        sid = f"f{self._next_id}"
        self._next_id += 1
        self.jobs[sid] = FakeJob(
            slurm_id=sid, spec=spec, kind=o.kind,
            run_s=o.run_s if o.run_s is not None else self.run_s,
            start_after_s=o.start_after_s if o.start_after_s is not None else self.start_after_s,
            exit_code_override=o.exit_code, submitted=self.clock.now())
        return sid

    async def cancel(self, slurm_id: str, pool_user: str) -> None:
        self.cancels.append((slurm_id, pool_user))
        j = self.jobs.get(slurm_id)
        if j and j.state in ("PENDING", "RUNNING"):
            j.cancel_pending = True

    def _fits(self, job: FakeJob) -> bool:
        running = [j for j in self.jobs.values() if j.state == "RUNNING"]
        cpus = sum(j.spec.cpus for j in running) + job.spec.cpus
        mem = sum(j.spec.mem_gb for j in running) + job.spec.mem_gb
        gpus = sum(j.spec.gpus for j in running) + job.spec.gpus
        return cpus <= self.ceiling.cpus and mem <= self.ceiling.mem_gb and gpus <= self.ceiling.gpus

    def _planned_end(self, j: FakeJob) -> tuple[datetime, str, Optional[int]]:
        assert j.start is not None
        limit = j.start + timedelta(seconds=j.spec.time_min * 60)
        if j.kind == "hang" or j.kind == "timeout":
            return limit, "TIMEOUT", None
        if j.kind == "oom":
            end = j.start + timedelta(seconds=j.run_s / 2)
            return (end, "OUT_OF_MEMORY", None) if end < limit else (limit, "TIMEOUT", None)
        end = j.start + timedelta(seconds=j.run_s)
        if end >= limit and j.run_s > 0:
            return limit, "TIMEOUT", None
        if j.kind == "fail":
            return end, "FAILED", j.exit_code_override if j.exit_code_override is not None else 1
        code = j.exit_code_override if j.exit_code_override is not None else 0
        return end, ("COMPLETED" if code == 0 else "FAILED"), code

    def _write_log(self, j: FakeJob, upto: datetime) -> None:
        if j.start is None:
            return
        target = int((upto - j.start).total_seconds())
        n = min(target - j.logged_s, MAX_LOG_LINES_PER_POLL)
        if n <= 0:
            return
        out = self.jobdirs.path(j.spec.job_id) / "out"
        if not out.is_dir() or out.is_symlink():
            return
        lines = "".join(f"[fake] t={j.logged_s + i + 1}s\n" for i in range(n))
        fd = os.open(out / "log.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, lines.encode())
        finally:
            os.close(fd)
        j.logged_s += n

    def _write_results(self, j: FakeJob) -> None:
        d = self.jobdirs.path(j.spec.job_id)
        if (d / "work").is_dir():
            (d / "work" / "result.txt").write_text(f"ok {j.spec.job_id}\n")
            (d / "work" / "table.csv").write_text("x,y\n1,2\n")

    def _write_exit_code(self, j: FakeJob) -> None:
        d = self.jobdirs.path(j.spec.job_id) / "out"
        if d.is_dir() and j.exit_code is not None:
            (d / "exit_code").write_text(f"{j.exit_code}\n")

    def _stub_dir(self) -> str:
        """A directory with a stub ``apptainer`` that exits with $FAKE_EXIT."""
        if self._stub is None:
            d = tempfile.mkdtemp(prefix="munin-fake-slurm-")
            atexit.register(shutil.rmtree, d, True)
            p = os.path.join(d, "apptainer")
            with open(p, "w") as f:
                f.write('#!/bin/sh\nexit "${FAKE_EXIT:-0}"\n')
            os.chmod(p, 0o755)
            self._stub = d
        return self._stub

    def _run_job_sh(self, j: FakeJob, program_code: int) -> Optional[int]:
        """Run the job's real job.sh with a stub apptainer that exits with the
        program's code, and return the script's own status: that is what the
        real SLURM records. None when there is no job.sh (direct backend use)."""
        sh = self.jobdirs.path(j.spec.job_id) / "job.sh"
        if sh.is_symlink() or not sh.is_file():
            return None
        env = {"PATH": f"{self._stub_dir()}:/usr/bin:/bin", "FAKE_EXIT": str(program_code)}
        r = subprocess.run(["bash", str(sh)], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        return r.returncode

    def _finish(self, j: FakeJob, end: datetime, state: str, code: Optional[int]) -> None:
        self._write_log(j, end)
        ran = None
        if state in ("COMPLETED", "FAILED") and code is not None:
            ran = self._run_job_sh(j, code)
        if ran is not None:
            # The program's results exist whatever the script reports.
            if code == 0:
                self._write_results(j)
            state, code = ("COMPLETED" if ran == 0 else "FAILED"), ran
        j.state, j.end, j.exit_code, j.reason = state, end, code, None
        if ran is None:
            if state == "COMPLETED":
                self._write_results(j)
            if state in ("COMPLETED", "FAILED"):
                self._write_exit_code(j)

    def _advance(self) -> None:
        now = self.clock.now()
        # Cancels first, then ends (they free capacity), then starts in submit order.
        for j in self.jobs.values():
            if j.cancel_pending and j.state in ("PENDING", "RUNNING"):
                if j.state == "RUNNING":
                    self._write_log(j, now)
                j.state, j.end, j.cancel_pending, j.reason = "CANCELLED", now, False, None
                j.exit_code = 0 if j.start is None else 143
        for j in self.jobs.values():
            if j.state == "RUNNING":
                end, st, code = self._planned_end(j)
                if end <= now:
                    self._finish(j, end, st, code)
                else:
                    self._write_log(j, now)
        for j in sorted(self.jobs.values(), key=lambda x: int(x.slurm_id[1:])):
            if j.state != "PENDING":
                continue
            if j.spec.deadline is not None and now + timedelta(minutes=j.spec.time_min) > j.spec.deadline:
                # sbatch --deadline: SLURM drops a pending job that can no
                # longer end before its deadline.
                j.state, j.end, j.reason = "DEADLINE", now, None
                continue
            eligible = j.submitted + timedelta(seconds=j.start_after_s)
            if j.not_before and j.not_before > eligible:
                eligible = j.not_before
            if eligible > now:
                continue
            if self._held or not self._fits(j):
                j.reason = "ReqNodeNotAvail" if self._held else "Resources"
                j.not_before = now
                continue
            j.state, j.start, j.reason = "RUNNING", eligible, None
            end, st, code = self._planned_end(j)
            if end <= now:
                self._finish(j, end, st, code)
            else:
                self._write_log(j, now)

    async def poll(self, slurm_ids: list[str]) -> dict[str, SlurmStatus]:
        self._advance()
        out: dict[str, SlurmStatus] = {}
        for sid in slurm_ids:
            j = self.jobs.get(sid)
            if j is None or j.forgotten:
                out[sid] = SlurmStatus(sid, "GONE", None, None, None, None)
            else:
                out[sid] = SlurmStatus(sid, j.state, j.reason if j.state == "PENDING" else None,
                                       j.exit_code, j.start, j.end)
        return out

    async def accounting(self, slurm_id: str) -> Optional[Accounting]:
        j = self.jobs.get(slurm_id)
        if j is None or j.forgotten or j.end is None:
            return None
        elapsed = int((j.end - j.start).total_seconds()) if j.start else 0
        rss = j.spec.mem_gb * 1024 if j.state == "OUT_OF_MEMORY" else j.spec.mem_gb * 1024 // 4
        return Accounting(elapsed, elapsed * j.spec.cpus // 2, rss)

    async def find(self, job_id: str) -> Optional[str]:
        j = self.by_job_id(job_id)
        return j.slurm_id if j is not None and not j.forgotten else None

    async def node_info(self) -> Optional[NodeInfo]:
        running = [j for j in self.jobs.values() if j.state == "RUNNING"]
        state = "DRAIN" if self._held else ("MIXED" if running else "IDLE")
        return NodeInfo("sleipnir", state, None, sum(j.spec.cpus for j in running), 16)

    async def cluster_nodes(self) -> ClusterNodes:
        """A plausible two-node cluster: sleipnir carries the fake jobs, and
        a hugin that always runs one job (the model server) on both GPUs."""
        running = [j for j in self.jobs.values() if j.state == "RUNNING"]
        pending = [j for j in self.jobs.values() if j.state == "PENDING" and not j.forgotten]
        state = "DRAIN" if self._held else ("MIXED" if running else "IDLE")
        gpu_jobs = sum(j.spec.gpus for j in running)
        rtx = "NVIDIA GeForce RTX 5090"
        sleipnir_gpus = tuple(GpuLoad(i, rtx, 1200 + (20000 if i < gpu_jobs else 0), 32607,
                                      85 if i < gpu_jobs else 0) for i in range(2))
        sleipnir = NodeLoad("sleipnir", state, round(0.07 + sum(j.spec.cpus for j in running) * 0.9, 2),
                            sum(j.spec.cpus for j in running), 16,
                            sum(j.spec.mem_gb for j in running) * 1024, 125000, gpu_jobs, 2, sleipnir_gpus)
        hugin = NodeLoad("hugin", "MIXED", 0.35, 12, 20, 65536, 122000, 2, 2,
                         tuple(GpuLoad(i, rtx, 29355, 32607, 4) for i in range(2)))
        return ClusterNodes((sleipnir, hugin), len(running) + 1, len(pending))
