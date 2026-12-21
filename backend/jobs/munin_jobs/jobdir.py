"""Job directories (section 3.4): ``<root>/<job_id>/{in,work,out}``.

LocalJobDirs is plain filesystem access (tests, ``--fake``). SshJobDirs (the
cluster: the helper on sleipnir behind a forced-command key) and SudoJobDirs
(a single-host trial: the helper here through sudo) drive the root helper
``munin-jobdir`` for the steps the broker user cannot do itself: chown to the
pool uid and back, read the log while the job owns it, measure, delete, and
the cleanup checks on a uid."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Optional, Protocol

from .models import JOB_ID_RE
from .paths import open_file_read
from .slurm import CommandRunner, GpuLoad, RunResult, parse_gpus

log = logging.getLogger("munin-jobs")

_JOB_ID = re.compile(JOB_ID_RE)


class JobNodeUnreachable(OSError):
    """The call never reached the helper on the job node (ssh failed or
    timed out): a temporary condition, unlike an error from the helper."""


def check_job_id(job_id: str) -> str:
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise ValueError(f"bad job id {job_id!r}")
    return job_id


class JobDirs(Protocol):
    root: Path

    def path(self, job_id: str) -> Path: ...
    async def create(self, job_id: str) -> None: ...
    async def lease(self, job_id: str, uid: int) -> None: ...
    async def reclaim(self, job_id: str) -> None: ...
    async def delete(self, job_id: str) -> None: ...
    async def read_log(self, job_id: str, offset: int, length: int) -> tuple[bytes, int]: ...
    async def usage_bytes(self, job_id: str, area: str) -> int: ...
    async def uid_clean(self, uid: int) -> tuple[bool, str]: ...
    async def kill_uid(self, uid: int) -> tuple[bool, str]: ...
    async def whereami(self) -> dict[str, str]: ...
    async def gpus(self) -> Optional[tuple[GpuLoad, ...]]:
        """The job node's GPUs for the cluster load card; None when not
        known (no remote job node, or the call failed)."""
        ...


def _tree_bytes(top: Path) -> int:
    total = 0
    if top.is_symlink() or not top.is_dir():
        return 0
    for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
        for n in filenames:
            try:
                st = os.lstat(os.path.join(dirpath, n))
            except FileNotFoundError:
                continue
            if not os.path.islink(os.path.join(dirpath, n)):
                total += st.st_size
    return total


def _read_range(base: Path, offset: int, length: int) -> tuple[bytes, int]:
    try:
        fd = open_file_read(base, ["out", "log.txt"])
    except FileNotFoundError:
        return b"", 0
    try:
        size = os.fstat(fd).st_size
        if offset >= size or length <= 0:
            return b"", size
        return os.pread(fd, min(length, size - offset), offset), size
    finally:
        os.close(fd)


class LocalJobDirs:
    """Plain filesystem: ``lease``/``reclaim`` only record the uid (no chown);
    ``uid_clean`` passes unless a test put a note in ``unclean``."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.leased: dict[str, int] = {}
        self.unclean: dict[int, str] = {}
        self.stuck: dict[int, str] = {}
        self.calls: list[tuple[str, ...]] = []

    def path(self, job_id: str) -> Path:
        return self.root / check_job_id(job_id)

    async def create(self, job_id: str) -> None:
        d = self.path(job_id)
        d.mkdir(mode=0o700)
        for area in ("in", "work", "out"):
            (d / area).mkdir(mode=0o700)
        self.calls.append(("create", job_id))

    async def lease(self, job_id: str, uid: int) -> None:
        self.leased[job_id] = uid
        self.calls.append(("lease", job_id, str(uid)))

    async def reclaim(self, job_id: str) -> None:
        self.leased.pop(job_id, None)
        self.calls.append(("reclaim", job_id))

    async def delete(self, job_id: str) -> None:
        d = self.path(job_id)
        if d.is_symlink():
            d.unlink()
        elif d.exists():
            shutil.rmtree(d)
        self.calls.append(("delete", job_id))

    async def read_log(self, job_id: str, offset: int, length: int) -> tuple[bytes, int]:
        return _read_range(self.path(job_id), offset, length)

    async def usage_bytes(self, job_id: str, area: str) -> int:
        if area not in ("in", "work", "out"):
            raise ValueError(area)
        self.calls.append(("du", job_id, area))
        return _tree_bytes(self.path(job_id) / area)

    async def uid_clean(self, uid: int) -> tuple[bool, str]:
        self.calls.append(("check", str(uid)))
        note = self.unclean.get(uid)
        return (False, note) if note else (True, "")

    async def kill_uid(self, uid: int) -> tuple[bool, str]:
        """Nothing runs as a pool uid here; a test puts a note in ``stuck``
        to play a process that survives the kill."""
        self.calls.append(("kill", str(uid)))
        note = self.stuck.get(uid)
        return (False, note) if note else (True, "")

    async def whereami(self) -> dict[str, str]:
        return {"node": "local", "quota": "none"}

    async def gpus(self) -> Optional[tuple[GpuLoad, ...]]:
        return None


# Seconds the broker waits per verb with the sudo transport (the helper on
# this host, no ssh in between).
TIMEOUTS = {"create": 60, "lease": 120, "reclaim": 600, "delete": 600, "log": 30, "du": 300,
            "check": 120, "kill": 120, "whereami": 30, "gpus": 15}

# The forced command on sleipnir (Hugin scripts/munin-jobs/munin-jobs-node.sh)
# runs each verb under `timeout -k REMOTE_KILL_GRACE <T>` with these T. Over
# ssh the broker waits ConnectTimeout + T + grace + SSH_MARGIN, so the remote
# side never outlives the call even when connecting took all of
# ConnectTimeout (Hugin docs/MUNIN-JOBS-BUILD.md 1.3). The tests compare
# these with the wrapper when a Hugin checkout is beside this one.
REMOTE_TIMEOUTS = {"create": 55, "lease": 110, "reclaim": 590, "delete": 590, "log": 25, "du": 290,
                   "check": 110, "kill": 110, "whereami": 25, "gpus": 10}
# Verbs a job node's wrapper may not know yet: the caller copes with
# "unknown verb". Roll out the wrapper (Hugin) first; broker first works too,
# but the older wrapper then logs a refusal on the job node about every 15 s
# (each cache refresh) while Compute pages are open.
OPTIONAL_REMOTE_VERBS = frozenset({"gpus"})
REMOTE_KILL_GRACE = 2
SSH_MARGIN = 3
# Verbs that can run for minutes (a large tree to chown, delete or measure).
# They share all but one of SshJobDirs' slots, so log reads and the short
# verbs always find one free (review LOW 7).
LONG_VERBS = frozenset({"reclaim", "delete", "du"})
SLOW_CALL_S = 30.0  # a helper call slower than this is logged


class SudoJobDirs:
    """``sudo -n /usr/local/sbin/munin-jobdir <cmd> <job_id> [args]`` on this
    host. The helper validates ids, uids and refuses symlinks
    (backend/scripts/munin-jobdir). Only correct where this host is the job
    node (a single-host admin trial); the cluster uses SshJobDirs.

    Subclasses change how a call reaches the helper through ``_argv`` (and
    ``_exec``); the parsing of every verb stays here."""

    transport = "sudo"

    def __init__(self, root: str | Path, runner: CommandRunner, helper: str = "/usr/local/sbin/munin-jobdir"):
        self.root = Path(root)
        self.runner = runner
        self.helper = helper

    def path(self, job_id: str) -> Path:
        return self.root / check_job_id(job_id)

    def _argv(self, *args: str) -> list[str]:
        return ["sudo", "-n", self.helper, *args]

    def timeout(self, verb: str) -> int:
        return TIMEOUTS[verb]

    async def _exec(self, args: tuple[str, ...]) -> RunResult:
        return await self.runner.run(self._argv(*args), self.timeout(args[0]))

    def _unreachable(self, r: RunResult) -> bool:
        """True when the call never reached the helper (ssh: exit 255)."""
        return False

    @staticmethod
    def _ssh_note(r: RunResult, limit: int) -> str:
        err = r.err.strip()[:limit] or "cannot reach the job node"
        return err if err.startswith("ssh:") else f"ssh: {err}"

    async def _run(self, *args: str) -> bytes:
        r = await self._exec(args)
        if self._unreachable(r):
            raise JobNodeUnreachable(f"munin-jobdir {args[0]}: cannot reach the job node: {self._ssh_note(r, 200)}")
        if r.returncode != 0:
            raise OSError(f"munin-jobdir {args[0]} exited {r.returncode}: {r.err.strip()[:200]}")
        return r.stdout

    async def create(self, job_id: str) -> None:
        await self._run("create", check_job_id(job_id))

    async def lease(self, job_id: str, uid: int) -> None:
        await self._run("lease", check_job_id(job_id), str(int(uid)))

    async def reclaim(self, job_id: str) -> None:
        await self._run("reclaim", check_job_id(job_id))

    async def delete(self, job_id: str) -> None:
        await self._run("delete", check_job_id(job_id))

    async def read_log(self, job_id: str, offset: int, length: int) -> tuple[bytes, int]:
        out = await self._run("log", check_job_id(job_id), str(int(offset)), str(int(length)))
        head, _, data = out.partition(b"\n")
        return data, int(head.strip() or b"0")

    async def usage_bytes(self, job_id: str, area: str) -> int:
        if area not in ("in", "work", "out"):
            raise ValueError(area)
        out = await self._run("du", check_job_id(job_id), area)
        return int(out.strip() or b"0")

    async def uid_clean(self, uid: int) -> tuple[bool, str]:
        return await self._verdict("check", uid)

    async def kill_uid(self, uid: int) -> tuple[bool, str]:
        """SIGKILL every process of the uid and wait until none is left."""
        return await self._verdict("kill", uid)

    async def _verdict(self, cmd: str, uid: int) -> tuple[bool, str]:
        r = await self._exec((cmd, str(int(uid))))
        if self._unreachable(r):
            # Not clean as far as we know: the uid stays out of the pool.
            return False, self._ssh_note(r, 300)
        note = (r.out.strip() or r.err.strip())[:300]
        return (r.returncode == 0, "" if r.returncode == 0 else (note or f"{cmd} exited {r.returncode}"))

    async def whereami(self) -> dict[str, str]:
        out = await self._run("whereami")
        info: dict[str, str] = {}
        for line in out.decode("utf-8", "replace").splitlines():
            k, sep, v = line.partition("=")
            if sep:
                info[k.strip()] = v.strip()
        return info

    async def gpus(self) -> Optional[tuple[GpuLoad, ...]]:
        """With sudo the job node is this host: the backend's own nvidia-smi
        covers it, so nothing here."""
        return None


class SshJobDirs(SudoJobDirs):
    """munin-jobdir on the job node (sleipnir), through a root key on that
    node whose authorized_keys line forces ``/usr/local/sbin/munin-jobs-node``
    and allows only the cluster address of hugin (Hugin
    docs/MUNIN-JOBS-BUILD.md 1.1-1.3). The wrapper checks the verb and the
    argument count and runs munin-jobdir, which validates every argument
    again. Output and exit codes are munin-jobdir's; 255 is ssh's own
    failure (cannot reach sleipnir): an OSError for the plain verbs (the
    poller retries next tick), "not clean" for check/kill (the uid stays out
    of the pool).

    A semaphore bounds the calls in flight so log polling cannot exhaust
    sshd's MaxStartups; a ControlMaster socket in the broker's private
    directory (not /opt/munin/run/jobs, which retrieval mounts) reuses one
    connection."""

    transport = "ssh"
    UNREACHABLE = 255

    def __init__(self, root: str | Path, runner: CommandRunner, *, target: str, key: str, known_hosts: str,
                 control_dir: str, parallel: int = 4, connect_timeout: int = 10):
        super().__init__(root, runner)
        if not re.fullmatch(r"[a-z_][a-z0-9_-]*@[A-Za-z0-9.:-]+", target or ""):
            raise ValueError(f"bad ssh target {target!r}")
        self.target, self.key, self.known_hosts = target, key, known_hosts
        # ssh adds "cm-<40 hex>" and, while it binds, ".<16 random>"; a unix
        # socket path has room for 107 bytes. Fail here, not on every call.
        if len(control_dir.rstrip("/")) + len("/cm-") + 40 + 17 > 107:
            raise ValueError(f"ssh control directory {control_dir!r} is too long for a unix socket path")
        self.control_dir = control_dir
        self.connect_timeout = int(connect_timeout)
        self.parallel = max(1, int(parallel))
        self._sem: Optional[asyncio.Semaphore] = None
        self._long_sem: Optional[asyncio.Semaphore] = None
        self._sem_loop: Optional[asyncio.AbstractEventLoop] = None
        self.in_flight = 0          # for tests and the log
        self.max_in_flight = 0

    def _argv(self, *args: str) -> list[str]:
        return ["ssh", "-F", "none", "-i", self.key,
                "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                "-o", f"UserKnownHostsFile={self.known_hosts}", "-o", "GlobalKnownHostsFile=/dev/null",
                "-o", f"ConnectTimeout={self.connect_timeout}",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", "-o", "LogLevel=ERROR",
                "-o", "ControlMaster=auto", "-o", "ControlPersist=60",
                "-o", f"ControlPath={self.control_dir.rstrip('/')}/cm-%C",
                "-T", self.target, "--", *args]

    def timeout(self, verb: str) -> int:
        return REMOTE_TIMEOUTS[verb] + REMOTE_KILL_GRACE + self.connect_timeout + SSH_MARGIN

    def _semaphore(self) -> asyncio.Semaphore:
        # One per event loop: preflight runs in its own asyncio.run before
        # uvicorn's loop starts.
        loop = asyncio.get_running_loop()
        if self._sem is None or self._sem_loop is not loop:
            self._sem, self._sem_loop = asyncio.Semaphore(self.parallel), loop
            self._long_sem = asyncio.Semaphore(max(1, self.parallel - 1))
        return self._sem

    async def _exec(self, args: tuple[str, ...]) -> RunResult:
        sem = self._semaphore()
        if args[0] in LONG_VERBS:
            # the long gate first, so a waiting long call holds no shared slot
            async with self._long_sem:
                async with sem:
                    return await self._timed(args)
        async with sem:
            return await self._timed(args)

    async def _timed(self, args: tuple[str, ...]) -> RunResult:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        t0 = time.monotonic()
        try:
            return await super()._exec(args)
        finally:
            self.in_flight -= 1
            took = time.monotonic() - t0
            if took > SLOW_CALL_S:
                log.warning("munin-jobdir %s took %.0f s (%d of %d ssh slots busy)",
                            args[0], took, self.in_flight + 1, self.parallel)

    async def gpus(self) -> Optional[tuple[GpuLoad, ...]]:
        """``gpus`` on the job node (the wrapper runs nvidia-smi there). None
        on any failure: ssh, a wrapper that does not know the verb yet (exit
        2), nvidia-smi failing or printing something else."""
        try:
            r = await self._exec(("gpus",))
        except Exception as e:  # noqa: BLE001
            log.debug("gpus on the job node: %s", e)
            return None
        if r.returncode != 0:
            log.debug("gpus on the job node exited %d: %s", r.returncode, r.err.strip()[:200])
            return None
        return parse_gpus(r.out)

    def _unreachable(self, r: RunResult) -> bool:
        # 255: ssh's own failure; -9 "timeout after": the runner killed ssh
        # (sleipnir not answering, or the call outlived the broker's limit).
        return r.returncode == self.UNREACHABLE or (r.returncode == -9 and r.err.startswith("timeout after"))


def make_jobdirs(cfg, runner: CommandRunner) -> SudoJobDirs:
    """The real backend's job directories for ``cfg.jobdir_transport``."""
    if cfg.jobdir_transport == "ssh":
        return SshJobDirs(cfg.root, runner, target=cfg.jobdir_ssh_target, key=cfg.jobdir_ssh_key,
                          known_hosts=cfg.jobdir_ssh_known_hosts, control_dir=cfg.jobdir_ssh_control_dir,
                          parallel=cfg.jobdir_ssh_parallel)
    return SudoJobDirs(cfg.root, runner, cfg.jobdir_helper)


async def read_exit_code(jobdirs: JobDirs, job_id: str) -> Optional[int]:
    """``out/exit_code`` as written by job.sh; the directory must already be
    reclaimed (the broker's). None when missing or unreadable."""
    def _read() -> Optional[int]:
        try:
            fd = open_file_read(jobdirs.path(job_id), ["out", "exit_code"])
        except Exception:  # missing, a symlink, not a file
            return None
        try:
            raw = os.read(fd, 64).decode("ascii", "replace").strip()
        finally:
            os.close(fd)
        return int(raw) if raw.lstrip("-").isdigit() else None
    return await asyncio.to_thread(_read)
