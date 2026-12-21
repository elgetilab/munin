"""SLURM backends (section 3.1): the protocol, its data types and SudoSlurm,
the real one, which submits and cancels as the job's pool user through a
narrow sudo rule and reads state with squeue / sacct / scontrol."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Protocol

log = logging.getLogger("munin-jobs")


@dataclass(frozen=True)
class SubmitSpec:
    job_id: str
    pool_user: str            # "munin-job-007"
    job_dir: str              # "<root>/<job_id>"
    cpus: int
    mem_gb: int
    gpus: int                 # 0 or 1
    time_min: int
    entry: str                # path under in/
    image: str
    # Latest end SLURM may plan for (the next maintenance drain): passed as
    # --deadline, so a job pending behind people's jobs is dropped (state
    # DEADLINE) instead of starting into the drain. None: no deadline.
    deadline: Optional[datetime] = None


@dataclass(frozen=True)
class SlurmStatus:
    slurm_id: str
    state: str                # SLURM state name, upper case, or "GONE"
    reason: Optional[str]     # pending reason (squeue %r)
    exit_code: Optional[int]
    start: Optional[datetime]
    end: Optional[datetime]


@dataclass(frozen=True)
class Accounting:
    elapsed_s: int
    cpu_seconds: int
    max_rss_mb: Optional[int]


@dataclass(frozen=True)
class NodeInfo:
    name: str
    state: str
    cpu_load: Optional[float]
    cpus_alloc: int
    cpus_total: int


class SubmitError(Exception):
    """sbatch refused the job; the message is logged, not shown verbatim."""


class BackendError(Exception):
    """SLURM could not be asked (squeue failed, timeout): the poller skips
    this tick instead of concluding anything about the jobs."""


class SlurmBackend(Protocol):
    name: str

    async def submit(self, spec: SubmitSpec) -> str: ...
    async def cancel(self, slurm_id: str, pool_user: str) -> None: ...
    async def poll(self, slurm_ids: list[str]) -> dict[str, SlurmStatus]: ...
    async def accounting(self, slurm_id: str) -> Optional[Accounting]: ...
    async def node_info(self) -> Optional[NodeInfo]: ...
    async def find(self, job_id: str) -> Optional[str]:
        """The SLURM id of the job named ``munin-<job_id>``, None when SLURM
        knows none; BackendError when SLURM cannot be asked."""
        ...


# ── command runner ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class RunResult:
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def out(self) -> str:
        return self.stdout.decode("utf-8", "replace")

    @property
    def err(self) -> str:
        return self.stderr.decode("utf-8", "replace")


class CommandRunner(Protocol):
    async def run(self, argv: list[str], timeout: float) -> RunResult: ...


class SubprocessRunner:
    """Runs argv without a shell; a timeout kills the process and returns
    returncode -9."""

    async def run(self, argv: list[str], timeout: float) -> RunResult:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return RunResult(-9, b"", f"timeout after {timeout}s".encode())
        return RunResult(proc.returncode if proc.returncode is not None else -1, out, err)


# ── parsing helpers ─────────────────────────────────────────────────────────

def _time(v: str) -> Optional[datetime]:
    v = (v or "").strip()
    if not v or v in ("Unknown", "None", "N/A") or v.startswith("("):
        return None
    try:
        # SLURM prints local time without a zone; the controller runs on hugin.
        return datetime.fromisoformat(v).astimezone(timezone.utc)
    except ValueError:
        return None


def _exit(v: str) -> Optional[int]:
    """sacct ExitCode "2:0" -> 2; a signal "0:9" -> 128 + 9."""
    v = (v or "").strip()
    if not v:
        return None
    code, _, sig = v.partition(":")
    try:
        code_i, sig_i = int(code), int(sig or 0)
    except ValueError:
        return None
    return code_i if code_i or not sig_i else 128 + sig_i


def parse_duration(v: str) -> Optional[int]:
    """[DD-][HH:]MM:SS[.mmm] -> whole seconds."""
    v = (v or "").strip()
    if not v:
        return None
    days = 0
    if "-" in v:
        d, _, v = v.partition("-")
        days = int(d)
    parts = v.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    while len(nums) < 3:
        nums.insert(0, 0.0)
    h, m, s = nums[-3:]
    return int(days * 86400 + h * 3600 + m * 60 + s)


def parse_mem_mb(v: str) -> Optional[int]:
    """sacct MaxRSS ("2048K", "1.5G", "123") -> MiB."""
    v = (v or "").strip()
    if not v:
        return None
    m = re.fullmatch(r"([0-9.]+)([KMGT]?)", v)
    if not m:
        return None
    n = float(m.group(1))
    factor = {"": 1 / (1024 * 1024), "K": 1 / 1024, "M": 1, "G": 1024, "T": 1024 * 1024}[m.group(2)]
    return int(n * factor)


_SLURM_ID = re.compile(r"^[0-9]+$")
_JOB_NAME_ID = re.compile(r"^j[0-9a-f]{12}$")


class SudoSlurm:
    """The real backend. squeue, sacct and scontrol need no sudo; sbatch and
    scancel run as the job's pool user (``sudo -n -u munin-job-NNN``)."""

    name = "slurm"

    def __init__(self, runner: CommandRunner, *, sacct: bool, partition: str = "munin-jobs",
                 account: str = "munin-jobs", node: str = "sleipnir", gres_gpu: str = "gpu:batch:1",
                 sbatch: str = "/usr/bin/sbatch", scancel: str = "/usr/bin/scancel",
                 squeue: str = "/usr/bin/squeue", sacct_bin: str = "/usr/bin/sacct",
                 scontrol: str = "/usr/bin/scontrol"):
        self.runner = runner
        self.sacct = sacct
        self.partition, self.account, self.node, self.gres_gpu = partition, account, node, gres_gpu
        self.bin = {"sbatch": sbatch, "scancel": scancel, "squeue": squeue, "sacct": sacct_bin,
                    "scontrol": scontrol}

    @classmethod
    def from_config(cls, cfg, runner: CommandRunner) -> "SudoSlurm":
        return cls(runner, sacct=cfg.sacct, partition=cfg.partition, account=cfg.account, node=cfg.node,
                   gres_gpu=cfg.gres_gpu, sbatch=cfg.sbatch, scancel=cfg.scancel, squeue=cfg.squeue,
                   sacct_bin=cfg.sacct_bin, scontrol=cfg.scontrol)

    def submit_argv(self, spec: SubmitSpec) -> list[str]:
        # The fixed prefix up to --account is what the sudo rule allows. Pool
        # users have no home: without --chdir slurmd falls back to /tmp and
        # writes a warning into the job's log. --no-requeue: a job hit by a
        # node failure (the Monday reboot) must not rerun from the start in
        # a half-filled work dir; it ends as node_fail instead.
        argv = ["sudo", "-n", "-u", spec.pool_user, self.bin["sbatch"], "--parsable",
                f"--partition={self.partition}", f"--account={self.account}",
                f"--chdir={spec.job_dir}/work", "--no-requeue", f"--job-name=munin-{spec.job_id}",
                f"--cpus-per-task={spec.cpus}", f"--mem={spec.mem_gb}G", f"--time={spec.time_min}"]
        if spec.deadline is not None:
            # sbatch reads a bare time in the local zone of the host it runs
            # on, which is the broker's host.
            argv.append("--deadline=" + spec.deadline.astimezone().strftime("%Y-%m-%dT%H:%M:%S"))
        if spec.gpus:
            argv.append(f"--gres={self.gres_gpu}")
        argv += [f"--output={spec.job_dir}/out/log.txt", f"{spec.job_dir}/job.sh"]
        return argv

    async def submit(self, spec: SubmitSpec) -> str:
        r = await self.runner.run(self.submit_argv(spec), 60)
        if r.returncode != 0:
            raise SubmitError((r.err or r.out).strip()[:500] or f"sbatch exited {r.returncode}")
        # --parsable prints "<id>" or "<id>;<cluster>".
        sid = r.out.strip().split(";")[0].strip()
        if not _SLURM_ID.fullmatch(sid):
            raise SubmitError(f"unexpected sbatch output: {r.out.strip()[:200]!r}")
        return sid

    async def cancel(self, slurm_id: str, pool_user: str) -> None:
        if not _SLURM_ID.fullmatch(slurm_id):
            raise ValueError(f"bad SLURM id {slurm_id!r}")
        r = await self.runner.run(["sudo", "-n", "-u", pool_user, self.bin["scancel"], slurm_id], 30)
        if r.returncode != 0:
            log.warning("scancel %s as %s exited %d: %s", slurm_id, pool_user, r.returncode, r.err.strip()[:200])

    async def _squeue(self, ids: list[str]) -> dict[str, SlurmStatus]:
        r = await self.runner.run([self.bin["squeue"], "--noheader", f"--jobs={','.join(ids)}",
                                   "--format=%i|%T|%r|%S"], 30)
        if r.returncode != 0:
            # squeue errors out when every id in the list has left its memory.
            if "invalid job id" in r.err.lower():
                return {}
            raise BackendError(f"squeue exited {r.returncode}: {r.err.strip()[:200]}")
        out: dict[str, SlurmStatus] = {}
        for line in r.out.splitlines():
            parts = line.strip().split("|")
            if len(parts) < 4 or parts[0] not in ids:
                continue
            reason = parts[2].strip() or None
            if reason in ("None", "(null)"):
                reason = None
            out[parts[0]] = SlurmStatus(parts[0], parts[1].strip().upper(), reason, None, _time(parts[3]), None)
        return out

    async def _sacct_rows(self, ids: list[str]) -> dict[str, list[list[str]]]:
        r = await self.runner.run([self.bin["sacct"], "--noheader", "--parsable2", f"--jobs={','.join(ids)}",
                                   "--format=JobID,State,ExitCode,Start,End,ElapsedRaw,TotalCPU,MaxRSS"], 30)
        if r.returncode != 0:
            raise BackendError(f"sacct exited {r.returncode}: {r.err.strip()[:200]}")
        rows: dict[str, list[list[str]]] = {}
        for line in r.out.splitlines():
            parts = line.strip().split("|")
            if len(parts) < 8:
                continue
            base = parts[0].split(".")[0]
            if base in ids:
                rows.setdefault(base, []).append(parts)
        return rows

    async def poll(self, slurm_ids: list[str]) -> dict[str, SlurmStatus]:
        ids = [i for i in slurm_ids if _SLURM_ID.fullmatch(i)]
        result: dict[str, SlurmStatus] = {}
        if ids:
            result.update(await self._squeue(ids))
        missing = [i for i in ids if i not in result]
        if missing and self.sacct:
            rows = await self._sacct_rows(missing)
            for sid in missing:
                main = next((p for p in rows.get(sid, []) if p[0] == sid), None)
                if main is None:
                    continue
                result[sid] = SlurmStatus(sid, main[1].split()[0].upper() if main[1] else "GONE", None,
                                          _exit(main[2]), _time(main[3]), _time(main[4]))
        for sid in slurm_ids:
            result.setdefault(sid, SlurmStatus(sid, "GONE", None, None, None, None))
        return result

    async def accounting(self, slurm_id: str) -> Optional[Accounting]:
        if not self.sacct or not _SLURM_ID.fullmatch(slurm_id):
            return None
        try:
            rows = (await self._sacct_rows([slurm_id])).get(slurm_id, [])
        except BackendError as e:
            log.warning("accounting for %s: %s", slurm_id, e)
            return None
        main = next((p for p in rows if p[0] == slurm_id), None)
        if main is None:
            return None
        elapsed = int(main[5]) if main[5].strip().isdigit() else 0
        cpu = parse_duration(main[6]) or 0
        rss = [parse_mem_mb(p[7]) for p in rows if parse_mem_mb(p[7]) is not None]
        return Accounting(elapsed, cpu, max(rss) if rss else None)

    async def find(self, job_id: str) -> Optional[str]:
        if not _JOB_NAME_ID.fullmatch(job_id or ""):
            raise ValueError(f"bad job id {job_id!r}")
        name = f"--name=munin-{job_id}"
        r = await self.runner.run([self.bin["squeue"], "--noheader", name, "--format=%i"], 30)
        if r.returncode != 0:
            raise BackendError(f"squeue exited {r.returncode}: {r.err.strip()[:200]}")
        ids = [x.strip() for x in r.out.split() if _SLURM_ID.fullmatch(x.strip())]
        if not ids and self.sacct:
            r = await self.runner.run([self.bin["sacct"], "--noheader", "--parsable2", "--allusers", name,
                                       "--starttime=now-7days", "--format=JobID"], 30)
            if r.returncode != 0:
                raise BackendError(f"sacct exited {r.returncode}: {r.err.strip()[:200]}")
            ids = [x.strip() for x in r.out.split() if _SLURM_ID.fullmatch(x.strip())]
        return max(ids, key=int) if ids else None

    async def node_info(self) -> Optional[NodeInfo]:
        r = await self.runner.run([self.bin["scontrol"], "show", "node", self.node, "--oneliner"], 15)
        if r.returncode != 0:
            return None
        kv = dict(m.groups() for m in re.finditer(r"(\w+)=(\S*)", r.out))
        try:
            load = float(kv["CPULoad"]) if kv.get("CPULoad") not in (None, "", "N/A") else None
            total = int(kv.get("CPUEfctv") or kv.get("CPUTot") or 0)
            return NodeInfo(kv.get("NodeName", self.node), (kv.get("State") or "UNKNOWN").upper(), load,
                            int(kv.get("CPUAlloc") or 0), total)
        except ValueError:
            return None
