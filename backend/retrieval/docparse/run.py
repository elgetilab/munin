"""The parent side: start the child, wait for it, stop it. See child.py for what
the child may do.

An upload waits for this, so everything here ends: WAIT_S for a place, then
LIMIT_S for the parse. One user has at most one of the places, so slow files of one
do not stop the uploads of everybody.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time

from . import Parsed, load

logger = logging.getLogger(__name__)

CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "child.py")
CHILDREN = 2
WAIT_S = 30.0
LIMIT_S = 45.0
MAX_OUTPUT = 64 * 1024 * 1024

# Exit codes of the child, beside 0.
EXIT_MEMORY = 4
EXIT_NOT_READY = 5      # it stopped before it read the document

_LIMIT_CODES = (EXIT_MEMORY, -signal.SIGXCPU, -signal.SIGABRT, -signal.SIGKILL)

_places = asyncio.Semaphore(CHILDREN)
_owners: dict[str, list] = {}       # a lock, and how many wait for it or have it


def child_env() -> dict[str, str]:
    """All the child gets to see. HOME: the packages lie in the user site there.
    Without the last one a 1 GB arena of liteparse's allocator counts as used
    memory and no parse fits under the limit."""
    return {"PATH": os.environ.get("PATH", os.defpath), "HOME": os.environ.get("HOME", "/"),
            "LANG": "C.UTF-8", "MIMALLOC_ARENA_EAGER_COMMIT": "0"}


async def parse(path: str, ext: str, owner: str = "") -> Parsed:
    """The text of a file. Never raises, except when it is cancelled: what went
    wrong is the status. ``owner``: whose file it is, any fixed name of the user."""
    started = time.monotonic()
    mine = _owners.setdefault(owner, [asyncio.Lock(), 0]) if owner else [asyncio.Lock(), 0]
    mine[1] += 1
    held: list = []

    async def places() -> None:
        for place in (mine[0], _places):
            await place.acquire()
            held.append(place)
    try:
        try:
            await asyncio.wait_for(places(), WAIT_S)
        except asyncio.TimeoutError:
            logger.warning("docparse: no place within %g s", WAIT_S)
            return Parsed("busy")
        try:
            parsed = await _run(path, ext)
        except Exception as e:      # its message may hold the file's name
            logger.error("docparse: could not run the parser: %s", type(e).__name__)
            parsed = Parsed("failed")
    finally:
        for place in held:
            place.release()
        mine[1] -= 1
        if owner and not mine[1]:
            _owners.pop(owner, None)
    logger.info("docparse: %s %s in %.1f s, %d blocks, %s", ext, parsed.status,
                time.monotonic() - started, len(parsed.blocks), {**parsed.meta, "warnings": parsed.warnings})
    return parsed


async def _run(path: str, ext: str) -> Parsed:
    with open(path, "rb") as document:
        # No preexec_fn: without one Python can use vfork, which does not copy the
        # page tables of a service with gigabytes in memory. stderr is dropped, it
        # could quote the document. -P: the folder of child.py is no import path.
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-P", CHILD, ext, str(os.getpid()), env=child_env(), stdin=document,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    try:
        output = await asyncio.wait_for(_read(proc), LIMIT_S)
    except asyncio.TimeoutError:
        return Parsed("limit")
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            # wait() also waits for the end of the pipe, and asyncio stops reading a
            # full one: without emptying it this could wait forever.
            while await proc.stdout.read(1 << 16):
                pass
            await proc.wait()
    if output is None:
        logger.warning("docparse: more than %d bytes of output", MAX_OUTPUT)
        return Parsed("crashed")
    if proc.returncode == EXIT_NOT_READY:
        logger.error("docparse: the child could not get ready, is a package missing?")
        return Parsed("failed")
    if proc.returncode in _LIMIT_CODES:
        return Parsed("limit")
    if proc.returncode != 0:
        logger.warning("docparse: the child ended with %s", proc.returncode)
        return Parsed("crashed")
    try:
        return await asyncio.to_thread(load, output)
    except (ValueError, RecursionError):
        logger.warning("docparse: the child's output is not valid")
        return Parsed("crashed")


async def _read(proc: asyncio.subprocess.Process) -> bytes | None:
    """All output, None if there is too much of it."""
    parts, size = [], 0
    while part := await proc.stdout.read(1 << 16):
        size += len(part)
        if size > MAX_OUTPUT:
            return None
        parts.append(part)
    await proc.wait()
    return b"".join(parts)
