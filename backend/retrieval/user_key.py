"""Which user a request is for, as the key their data is stored under.

munin-auth gives every account a user key, "u" plus its id, and the gateway
forwards it as X-Munin-User. Every per-user column here (the ones named
user_email, which predate keys), the user_docs directory hash and the Qdrant
user_docs payload hold this value. Callers that predate user keys (scripts,
benchmarks, tests) send only X-Munin-Email; their address is their key. The
two forms cannot collide: a user key has no "@".

In embedded mode (ADR 0016) the users come from a host application. Their keys
are "h-" plus the host's id and their groups "hg-" plus the host's, so they
cannot equal one of munin-auth's.

X-Munin-Email itself is the user's primary address, for the few places that
need an address (mail when a job ends). A host's user may have none.
"""

from __future__ import annotations

import re
from typing import Mapping, Optional

_HOST_ID = r"[a-z0-9][a-z0-9._-]{0,63}"
USER_KEY = re.compile(rf"u[1-9]\d*|h-{_HOST_ID}")
GROUP_KEY = re.compile(rf"g[1-9]\d*|hg-{_HOST_ID}")


def request_user_key(headers: Mapping[str, str]) -> Optional[str]:
    key = (headers.get("X-Munin-User") or headers.get("X-Munin-Email") or "").strip().lower()
    return key or None


def role_subject(headers: Mapping[str, str]) -> Optional[str]:
    """Whom to ask the auth service about, for the caller's role: the user key
    when the request has one, else the address. A host can change an address or
    give it to somebody else, so with a key the address is never tried."""
    key = (headers.get("X-Munin-User") or "").strip().lower()
    if key and "@" not in key:
        return key
    return (headers.get("X-Munin-Email") or "").strip().lower() or None
