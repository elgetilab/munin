"""Users whose access an admin has blocked (ADR 0016, D6).

The gateway holds the truth and refuses a blocked user itself. This is a copy,
kept in chats.db and in memory, for what the gateway cannot do: end work that
runs without a request, and refuse the request that passed the gateway just
before the block.

Work for a user that can outlive its request is started with ``start`` (or
``run``), so that ``put`` finds and cancels it. An approved action is not: once
its handler has started it has to finish (action_runner).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Coroutine, Optional

from starlette.datastructures import Headers

import chat_store
import research_store
import stream_registry
from site_config import PRODUCT_NAME
from user_key import request_user_key

logger = logging.getLogger(__name__)

REASON = "access blocked"       # shown in the chat where an answer was cut off
MESSAGE = "Your access has been blocked by an admin."
# How soon the state is read again after it could not be read.
RETRY_S = 5.0

_blocked: set[str] = set()
_unsaved: set[str] = set()      # blocked here, but storing it has failed so far
_unknown = False                # the state could not be read: nobody is let in
_tried_at = float("-inf")
_tasks: dict[str, set[asyncio.Task]] = {}
_lock: Optional[asyncio.Lock] = None
_lock_loop: Optional[asyncio.AbstractEventLoop] = None


class AccessBlocked(Exception):
    def __init__(self) -> None:
        super().__init__(MESSAGE)


def error_body() -> dict:
    return {"error": {"code": "user_blocked", "message": MESSAGE}}


def is_blocked(key: Optional[str]) -> bool:
    return bool(key) and key in _blocked


def check(key: Optional[str]) -> None:
    """Raise AccessBlocked. Whoever registers work calls this with no await in
    between, so that no block can fall into the gap."""
    if is_blocked(key):
        raise AccessBlocked()


def _one_at_a_time() -> asyncio.Lock:
    """One lock per event loop (tests run several loops in one process)."""
    global _lock, _lock_loop
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:
        _lock, _lock_loop = asyncio.Lock(), loop
    return _lock


# --- the copy --------------------------------------------------------------------

async def load() -> bool:
    """Read the copy from chats.db. False if that failed; it is then tried again
    with the next request, which gets a 503 until it works."""
    global _unknown, _tried_at
    _tried_at = time.monotonic()        # before the wait: one request tries, not all
    async with _one_at_a_time():
        try:
            db = await chat_store.get_db()
            rows = await (await db.execute("SELECT user_key FROM user_blocks")).fetchall()
        except Exception:
            logger.exception("the blocked users could not be read: no user is let in until they can be")
            _unknown = True
            return False
        _blocked.clear()
        _blocked.update(_unsaved, (r["user_key"] for r in rows))
        _unknown = False
        return True


async def readable() -> bool:
    if _unknown and time.monotonic() - _tried_at >= RETRY_S:
        await load()
    return not _unknown


def blocked_users() -> list[str]:
    """What the gateway compares with its own list. Without a block that is not
    stored yet, so that the gateway sends it again."""
    return sorted(_blocked - _unsaved)


async def put(key: str, blocked: bool) -> dict:
    """Set the state of one user; a block also stops what runs. Can be repeated."""
    async with _one_at_a_time():
        if not blocked:
            # Durable first: a failure leaves the user blocked, and it is sent again.
            async with chat_store.write_txn() as db:
                await db.execute("DELETE FROM user_blocks WHERE user_key = ?", (key,))
            _blocked.discard(key)
            _unsaved.discard(key)
            return {"user_key": key, "blocked": False}
        # Closed and stopped first, so that a locked database does not delay it.
        _blocked.add(key)
        _unsaved.add(key)
        stopped = stop(key)
        async with chat_store.write_txn() as db:
            await db.execute("INSERT OR IGNORE INTO user_blocks (user_key, at) VALUES (?, ?)",
                             (key, chat_store._iso_now()))
        # Also those a restart has left behind as running.
        await research_store.cancel_open(key)
        _unsaved.discard(key)
    logger.info("access of %s blocked, stopped: %s", key, stopped)
    return {"user_key": key, "blocked": True, "stopped": stopped}


# --- running work -----------------------------------------------------------------

def start(key: Optional[str], work: Coroutine[Any, Any, Any], name: Optional[str] = None) -> asyncio.Task:
    """asyncio.create_task for work of a user: refused for a blocked one, and
    cancelled by a block."""
    try:
        check(key)
    except AccessBlocked:
        work.close()
        raise
    task = asyncio.create_task(work, name=name)
    if key:
        mine = _tasks.setdefault(key, set())
        mine.add(task)

        def _ended(_: asyncio.Task) -> None:
            mine.discard(task)
            if not mine and _tasks.get(key) is mine:
                del _tasks[key]
        task.add_done_callback(_ended)
    return task


async def run(key: Optional[str], work: Coroutine[Any, Any, Any]) -> Any:
    """Await work inside a request that would run on although the client is gone.
    Raises AccessBlocked when a block ends it."""
    task = start(key, work)
    try:
        return await task
    except asyncio.CancelledError:
        if is_blocked(key) and not asyncio.current_task().cancelling():
            raise AccessBlocked() from None
        raise


def stop(key: str) -> dict:
    """Give the stop signal to all of the user's answers and tasks. Does not wait."""
    turns = 0
    for stream in stream_registry.registry.running(key):
        turns += 1
        stream.cancel_reason = REASON
        stream.cancel_event.set()
    # The event alone is looked at between the steps of a turn only. A turn that
    # waits for a tool, a document or the model ends by being cancelled.
    tasks = [t for t in _tasks.get(key, ()) if not t.done()]
    for task in tasks:
        task.cancel()
    return {"turns": turns, "tasks": len(tasks)}


# --- requests ----------------------------------------------------------------------

class BlockGuard:
    """403 for a request with the identity of a blocked user. A request without a
    user (cron, ingest) is not touched."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            key = request_user_key(Headers(scope=scope))
            if key:
                refusal = None
                if not await readable():
                    refusal = 503, {"error": {"code": "block_state_unknown",
                                              "message": f"{PRODUCT_NAME} cannot check your access at the moment."}}
                elif is_blocked(key):
                    refusal = 403, error_body()
                if refusal:
                    if scope["type"] == "websocket":
                        await send({"type": "websocket.close", "code": 1008})
                        return
                    body = json.dumps(refusal[1]).encode()
                    await send({"type": "http.response.start", "status": refusal[0],
                                "headers": [(b"content-type", b"application/json"),
                                            (b"content-length", str(len(body)).encode())]})
                    await send({"type": "http.response.body", "body": body})
                    return
        await self.app(scope, receive, send)
