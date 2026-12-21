"""Path rules for job files (section 4.6) and file access that never follows a
symlink: every component is opened relative to its parent's descriptor with
O_NOFOLLOW, so a symlink anywhere in the path (planted by a job in work/, or
a race) is refused instead of followed."""
from __future__ import annotations

import errno
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from .errors import JobError
from .models import ENTRY_EXTENSIONS, MAX_PATH_CHARS, MAX_PATH_SEGMENTS, PATH_SEGMENT_RE

_SEGMENT = re.compile(PATH_SEGMENT_RE)
AREAS = ("in", "work", "out")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def bad_path(message: str = "That file path is not allowed.") -> JobError:
    return JobError(400, "invalid_path", message)


def split_rel(path: str) -> list[str]:
    """Validate a path below an area (no area prefix) and return its segments."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS:
        raise bad_path()
    segs = path.split("/")
    if len(segs) > MAX_PATH_SEGMENTS:
        raise bad_path()
    for s in segs:
        if not _SEGMENT.fullmatch(s):
            raise bad_path()
    return segs


def split_wire(path: str) -> tuple[str, list[str]]:
    """A wire path (``in/data/a.csv``): (area, segments below it). The whole
    path, area included, obeys the segment and length rules."""
    if not isinstance(path, str) or len(path) > MAX_PATH_CHARS:
        raise bad_path()
    area, sep, rest = path.partition("/")
    if area not in AREAS or not sep:
        raise bad_path()
    segs = split_rel(rest)
    if len(segs) + 1 > MAX_PATH_SEGMENTS:
        raise bad_path()
    return area, segs


# Reading an ended job's files: a job may write any name, so the upload rule
# would hide ordinary outputs ("plot(1).png", "Ergebnis_\u00e4.csv", ".hidden").
# Any segment without "/" or NUL that is not "." or "..", valid UTF-8, at
# most 255 bytes (a file system name); access stays descriptor-relative with
# O_NOFOLLOW, so the name cannot lead anywhere else.
MAX_READ_SEGMENTS = 64
MAX_READ_CHARS = 4096


def read_segment_ok(s: str) -> bool:
    if not s or s in (".", "..") or "/" in s or "\x00" in s:
        return False
    try:
        return len(s.encode("utf-8")) <= 255
    except UnicodeEncodeError:  # a surrogate: the name on disk is not UTF-8
        return False


def split_wire_read(path: str) -> tuple[str, list[str]]:
    """A wire path to read (``work/sub dir/plot(1).png``): (area, segments)."""
    if not isinstance(path, str) or len(path) > MAX_READ_CHARS:
        raise bad_path()
    area, sep, rest = path.partition("/")
    if area not in AREAS or not sep:
        raise bad_path()
    segs = rest.split("/")
    if len(segs) > MAX_READ_SEGMENTS or not all(read_segment_ok(s) for s in segs):
        raise bad_path()
    return area, segs


def check_entry(entry: str) -> str:
    """An entry is a path under in/ with a .py, .sh or .ipynb name."""
    segs = split_rel(entry)
    if len(segs) + 1 > MAX_PATH_SEGMENTS:
        raise bad_path()
    if not any(segs[-1].endswith(ext) and len(segs[-1]) > len(ext) for ext in ENTRY_EXTENSIONS):
        raise JobError(400, "invalid_entry", "The file to run must end in .py, .sh or .ipynb.")
    return "/".join(segs)


# ── descriptor-relative access ──────────────────────────────────────────────

@contextmanager
def open_dir(base: Path, segs: list[str], *, create: bool = False) -> Iterator[int]:
    """A descriptor for ``base/segs...``; every component must be a real
    directory (not a symlink). ``create`` makes missing ones (mode 0700)."""
    fd = os.open(str(base), _DIR_FLAGS)
    try:
        for s in segs:
            try:
                nfd = os.open(s, _DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(s, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                nfd = os.open(s, _DIR_FLAGS, dir_fd=fd)
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise bad_path() from e
                raise
            os.close(fd)
            fd = nfd
        yield fd
    finally:
        os.close(fd)


def open_file_read(base: Path, segs: list[str]) -> int:
    """A read descriptor for a regular file; FileNotFoundError when missing,
    invalid_path for symlinks and non-files."""
    with open_dir(base, segs[:-1]) as dfd:
        try:
            fd = os.open(segs[-1], os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=dfd)
        except OSError as e:
            if e.errno in (errno.ELOOP, errno.ENOTDIR):
                raise bad_path() from e
            raise
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise FileNotFoundError(segs[-1])
    return fd


def file_size(base: Path, segs: list[str]) -> Optional[int]:
    """Size of a regular file, None when missing."""
    try:
        with open_dir(base, segs[:-1]) as dfd:
            st = os.stat(segs[-1], dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise bad_path()
    if not stat.S_ISREG(st.st_mode):
        raise bad_path("A folder with that name already exists.")
    return st.st_size


def walk_files(top: Path, prefix: str) -> Iterator[tuple[str, int, float]]:
    """(wire path, size, mtime) of every regular file below ``top``, sorted,
    symlinks, special files and names that are not UTF-8 skipped, never followed."""
    def rec(dir_path: Path, rel: str) -> Iterator[tuple[str, int, float]]:
        try:
            entries = sorted(os.scandir(dir_path), key=lambda d: d.name)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            return
        for d in entries:
            if d.is_symlink() or not read_segment_ok(d.name):
                continue  # a name that is not UTF-8 could be neither listed nor fetched
            child = f"{rel}/{d.name}"
            if d.is_dir(follow_symlinks=False):
                yield from rec(Path(d.path), child)
            elif d.is_file(follow_symlinks=False):
                st = d.stat(follow_symlinks=False)
                yield child, st.st_size, st.st_mtime
    if top.is_symlink() or not top.is_dir():
        return iter(())
    return rec(top, prefix)
