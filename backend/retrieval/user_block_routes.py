"""/internal/user-blocks: the gateway's list of blocked users, sent here (ADR 0016, D6).

Outside /api on purpose: the gateway forwards any /api path for any user and
attaches its token. Second lock: a request with an identity header comes from a
user, and gets a 404.
"""
from __future__ import annotations

import hmac
import os
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

import user_blocks
from gateway_token_guard import HEADER, IDENTITY_HEADERS

router = APIRouter(prefix="/internal/user-blocks", include_in_schema=False)

# "u12", an address, and the form a host's users will have. Not only today's form.
_KEY = re.compile(r"[^\s/\x00-\x1f\x7f]{1,254}")


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _refused(request: Request) -> JSONResponse | None:
    if any(name in IDENTITY_HEADERS for name, _ in request.headers.raw):
        raise HTTPException(status_code=404)
    token = os.environ.get("MUNIN_GATEWAY_TOKEN", "").strip()
    sent = request.headers.get(HEADER.decode(), "")
    if token and not hmac.compare_digest(sent.encode(), token.encode()):
        return _error(401, "unauthorized", "gateway token required")
    return None


@router.get("")
async def list_blocks(request: Request):
    if refused := _refused(request):
        return refused
    if not await user_blocks.readable():
        # Not an empty list: the gateway would take it for the state.
        return _error(503, "block_state_unknown", "The blocked users cannot be read.")
    return {"blocked": user_blocks.blocked_users()}


@router.put("/{key}")
async def put_block(key: str, request: Request):
    if refused := _refused(request):
        return refused
    try:
        blocked = (await request.json())["blocked"]
    except (ValueError, KeyError, TypeError):
        blocked = None
    key = key.strip().lower()       # as request_user_key has it
    if not isinstance(blocked, bool) or not _KEY.fullmatch(key):
        return _error(400, "invalid_request", 'Expected a user key and {"blocked": true or false}.')
    return await user_blocks.put(key, blocked)
