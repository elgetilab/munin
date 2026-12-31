"""Who an account is, as the auth service knows it: name, role and groups.

Asked, not taken from a request header, because API keys, background turns, Deep Research
and approved actions need it too and have no header of their own (ADR 0014). Only the rules
for shared documents ask, and only when an answer can matter.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Optional

import httpx

import metrics_proxy

logger = logging.getLogger(__name__)

KEEP_S = 60.0           # so long a changed membership can take to arrive here
KEEP_FAILURE_S = 10.0   # not every document call waits for an auth service that is down
TIMEOUT_S = 3.0

USER_KEY = re.compile(r"u[1-9]\d*")
GROUP_KEY = re.compile(r"g[1-9]\d*")


class Unavailable(Exception):
    """The auth service gave no answer. Not the same as "no such account"."""


@dataclass(frozen=True)
class Account:
    key: str
    name: str = ""
    admin: bool = False
    groups: frozenset[str] = frozenset()


# key: (answer, until when). An answer is an Account, None (no such account) or Unavailable.
_known: dict[str, tuple[object, float]] = {}
_asking: dict[str, asyncio.Task] = {}


async def _fetch(key: str) -> Optional[Account]:
    url, token = metrics_proxy._AUTH_CHECK_ROLE_URL, metrics_proxy._KB_GATE_TOKEN
    if not url or not token:
        raise Unavailable("no auth service is configured")
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
        r = await client.get(url, params={"email": key}, headers={"Authorization": f"Bearer {token}"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    body = r.json()
    if body.get("user") != key:
        raise Unavailable("the answer is about somebody else")
    # An auth service from before the groups had numbers names none.
    groups = [g.get("key") for g in body.get("groups") or [] if isinstance(g, dict)]
    return Account(key, str(body.get("name") or ""), body.get("role") == "admin",
                   frozenset(g for g in groups if isinstance(g, str) and GROUP_KEY.fullmatch(g)))


async def _ask(key: str) -> object:
    try:
        answer: object = await _fetch(key)
    except Exception as e:
        logger.warning("the auth service did not say who %s is: %s", key, type(e).__name__)
        answer = Unavailable(str(e))
    keep = KEEP_FAILURE_S if isinstance(answer, Unavailable) else KEEP_S
    if len(_known) > 5000:
        _known.clear()
    _known[key] = (answer, time.monotonic() + keep)
    return answer


async def lookup(user: str, fresh: bool = False) -> Optional[Account]:
    """The account with this key, None if there is none. Raises Unavailable. ``fresh``: do
    not use a kept answer, for a change of rights."""
    key = user.strip().lower()
    if not USER_KEY.fullmatch(key):
        return None
    answer, until = _known.get(key, (None, 0.0))
    if fresh or time.monotonic() >= until:
        task = None if fresh else _asking.get(key)
        if task is None:
            task = asyncio.create_task(_ask(key))
            _asking[key] = task
            task.add_done_callback(lambda t: _asking.pop(key) if _asking.get(key) is t else None)
        answer = await asyncio.shield(task)     # others may wait for the same answer
    if isinstance(answer, Unavailable):
        raise answer
    return answer


async def known(user: str) -> Optional[Account]:
    """The same for reading: without an answer nothing is known, so there is no right."""
    try:
        return await lookup(user)
    except Unavailable:
        return None
