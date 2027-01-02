"""Requests that only the installation's own model may answer.

While that model is off, llm-failover lets a hosted one answer, and while the cluster is off
the standby does. A client can refuse that for one request with the header
X-Munin-Own-Model-Only, or for every request of an API key with the switch of that key. The
stricter of the two holds: the header cannot loosen the switch.

The gateway sends its own value on, never the client's. Retrieval does the rest
(backend/retrieval/own_model.py); what the gateway has to do itself is here: never use the
standby for such a request, and never send it to a retrieval that is too old to know the header.
"""
import logging
import sqlite3

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from product import PRODUCT

log = logging.getLogger("api-gateway")

HEADER = "X-Munin-Own-Model-Only"
MARK = {HEADER: "1"}
YES, NO = frozenset({"1", "true", "yes", "on"}), frozenset({"0", "false", "no", "off", ""})
# None of these reaches a model, so they may go to the standby and to an older retrieval.
NO_MODEL = ("GET", "HEAD", "DELETE")

_WISH = f"This request may only be answered by {PRODUCT.name}'s own model"
UNREACHABLE = f"{_WISH}, which cannot be reached right now. It was not sent to a hosted model."
TOO_OLD = f"{_WISH}, and the server behind this address is too old to guarantee that. It was not sent on."


def asked(request: Request) -> bool:
    """What the client's header says. Sent more than once, one yes is enough. Raises ValueError for
    anything that is neither yes nor no: a wish that is not understood must not be passed over."""
    words = [w.strip().lower() for v in request.headers.getlist(HEADER) for w in v.split(",")]
    if not YES.union(NO).issuperset(words):
        raise ValueError(HEADER)
    return not YES.isdisjoint(words)


def set_switch(conn: sqlite3.Connection, key_id: str, user_key: str, on: bool) -> bool:
    """False when this user has no such key, or has revoked it."""
    return conn.execute("UPDATE api_keys SET own_model_only = ? WHERE id = ? AND user_email = ? "
                        "AND revoked_at IS NULL", (int(on), key_id, user_key)).rowcount == 1


def when_to_retry(upstream: httpx.Response) -> dict[str, str]:
    """Retrieval's refusal says whether and when to try again. A relayed answer keeps that."""
    return {k: v for k, v in upstream.headers.items() if k.lower() in ("retry-after", "x-should-retry")}


def bad_header() -> JSONResponse:
    return JSONResponse(status_code=400, content={"error": {
        "message": f"{HEADER} must be 1 or 0.", "type": "invalid_request_error", "code": "invalid_header"}})


def status_for(request: Request) -> int:
    """503, but 424 for Munin Code on /v1, which it uses. It is Qwen Code, which repeats every 503 for up to an hour, and
    with Retry-After says nothing until that time has come. Of a 424 it shows the message at once."""
    munin_code = request.headers.get("User-Agent", "").startswith("QwenCode/")
    return 424 if munin_code and request.url.path.startswith("/v1/") else 503


def relayed(request: Request, upstream: httpx.Response) -> int:
    """The status for a complete answer of retrieval to a request with the wish."""
    if upstream.status_code == 503 and b'"own_model_unavailable"' in upstream.content:
        return status_for(request)
    return upstream.status_code


def _refusal(request: Request, message: str) -> JSONResponse:
    # OpenAI's clients repeat a 503 on their own; x-should-retry tells them that it would not help.
    return JSONResponse(status_code=status_for(request), headers={"x-should-retry": "false"}, content={"error": {
        "message": message, "type": "service_unavailable", "param": None, "code": "own_model_unavailable"}})


def lost(request: Request, error: Exception) -> JSONResponse | None:
    """The refusal for a backend that went away after it was asked. Only when it never got the
    request: after that it may have begun to answer, and this is an error like any other."""
    if request.method in NO_MODEL or not isinstance(error, httpx.ConnectError):
        return None
    log.warning("own model only: the backend went away before the request")
    return _refusal(request, UNREACHABLE)


async def refusal(request: Request, client: httpx.AsyncClient, standby: bool) -> JSONResponse | None:
    """Why a request with the wish is not sent on, or None. ``client`` is the one it would be sent
    with, so that a change of the backend in between makes no difference."""
    if request.method in NO_MODEL:
        return None
    if standby:
        return _refusal(request, UNREACHABLE)
    try:
        r = await client.get("/health", timeout=10.0)
        known = r.status_code == 200 and r.json().get("own_model_only") is True
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        log.warning("own model only: the backend cannot be asked: %s", type(e).__name__)
        return _refusal(request, UNREACHABLE)
    if r.status_code != 200:
        return _refusal(request, UNREACHABLE)
    if not known:
        log.warning("own model only: the backend does not know %s; update retrieval", HEADER)
        return _refusal(request, TOO_OLD)
    return None
