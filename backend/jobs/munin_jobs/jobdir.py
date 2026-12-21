"""Job directories (section 3.4): ``<root>/<job_id>/{in,work,out}``.

LocalJobDirs is plain filesystem access (tests, ``--fake``). SudoJobDirs
drives the root helper ``munin-jobdir`` for the steps the broker user cannot
do itself: chown to the pool uid and back, read the log while the job owns
it, measure, delete, and the cleanup checks on a uid."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path
from typing import Optional, Protocol

from .models import JOB_ID_RE
from .paths import open_file_read
from .slurm import CommandRunner

_JOB_ID = re.compile(JOB_ID_RE)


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


class SudoJobDirs:
    """``sudo -n /usr/local/sbin/munin-jobdir <cmd> <job_id> [args]``. The
    helper validates ids, uids and refuses symlinks (backend/scripts/munin-jobdir)."""

    def __init__(self, root: str | Path, runner: CommandRunner, helper: str = "/usr/local/sbin/munin-jobdir"):
        self.root = Path(root)
        self.runner = runner
        self.helper = helper

    def path(self, job_id: str) -> Path:
        return self.root / check_job_id(job_id)

    async def _run(self, *args: str, timeout: float = 120) -> bytes:
        r = await self.runner.run(["sudo", "-n", self.helper, *args], timeout)
        if r.returncode != 0:
            raise OSError(f"munin-jobdir {args[0]} exited {r.returncode}: {r.err.strip()[:200]}")
        return r.stdout

    async def create(self, job_id: str) -> None:
        await self._run("create", check_job_id(job_id))

    async def lease(self, job_id: str, uid: int) -> None:
        await self._run("lease", check_job_id(job_id), str(int(uid)))

    async def reclaim(self, job_id: str) -> None:
        await self._run("reclaim", check_job_id(job_id), timeout=600)

    async def delete(self, job_id: str) -> None:
        await self._run("delete", check_job_id(job_id), timeout=600)

    async def read_log(self, job_id: str, offset: int, length: int) -> tuple[bytes, int]:
        out = await self._run("log", check_job_id(job_id), str(int(offset)), str(int(length)), timeout=30)
        head, _, data = out.partition(b"\n")
        return data, int(head.strip() or b"0")

    async def usage_bytes(self, job_id: str, area: str) -> int:
        if area not in ("in", "work", "out"):
            raise ValueError(area)
        out = await self._run("du", check_job_id(job_id), area, timeout=300)
        return int(out.strip() or b"0")

    async def uid_clean(self, uid: int) -> tuple[bool, str]:
        return await self._verdict("check", uid)

    async def kill_uid(self, uid: int) -> tuple[bool, str]:
        """SIGKILL every process of the uid and wait until none is left."""
        return await self._verdict("kill", uid)

    async def _verdict(self, cmd: str, uid: int) -> tuple[bool, str]:
        r = await self.runner.run(["sudo", "-n", self.helper, cmd, str(int(uid))], 120)
        note = (r.out.strip() or r.err.strip())[:300]
        return (r.returncode == 0, "" if r.returncode == 0 else (note or f"{cmd} exited {r.returncode}"))

    async def whereami(self) -> dict[str, str]:
        out = await self._run("whereami", timeout=30)
        info: dict[str, str] = {}
        for line in out.decode("utf-8", "replace").splitlines():
            k, sep, v = line.partition("=")
            if sep:
                info[k.strip()] = v.strip()
        return info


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
