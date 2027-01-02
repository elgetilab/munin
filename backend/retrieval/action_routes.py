"""/api/chats/{id}/actions: see, approve and reject proposed actions.

Contract: shared/docs/BACKEND-API.md 4.11i. Every lookup is by user key and chat
together, so another user's action answers like one that does not exist.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

import action_runner
import action_store
import chat_store
import own_model
from user_key import request_user_key

router = APIRouter(prefix="/api/chats/{conversation_id}/actions", tags=["actions"])

ACTION_RUNNING = "An action of this chat is still running. Try again when it has finished."


def fail(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": {"code": code, "message": message}})


def _user(request: Request, *, browser: bool = False) -> str:
    key = request_user_key(request.headers)
    if not key:
        raise fail(401, "unauthorized", "Missing authentication header")
    if browser and request.headers.get("X-Munin-Auth-Source") != "browser":
        # An API key can be held by a program, and approving is for a person.
        raise fail(403, "browser_only", "Actions can only be approved or rejected in the browser.")
    return key


async def _rows(conversation_id: str, user: str) -> list[dict]:
    if await chat_store._get_conversation_meta(conversation_id, user) is None:
        raise fail(404, "not_found", "Conversation not found")
    return await action_store.sweep(conversation_id, user, busy=action_runner.is_busy(user, conversation_id))


def _pending(rows: list[dict], action_id: str) -> dict:
    row = next((r for r in rows if r["id"] == action_id), None)
    if row is None:
        raise fail(404, "not_found", "Action not found")
    if row["status"] != "pending":
        raise fail(409, "not_pending", "This action was already decided or has expired.")
    return row


def _list(rows: list[dict], conversation_id: str, user: str) -> dict:
    return action_store.view_list(rows, busy=action_runner.is_busy(user, conversation_id))


@router.get("")
async def list_actions(conversation_id: str, request: Request) -> dict:
    user = _user(request)
    return _list(await _rows(conversation_id, user), conversation_id, user)


@router.post("/{action_id}/approve", status_code=202)
async def approve_action(conversation_id: str, action_id: str, request: Request) -> dict:
    user = _user(request, browser=True)
    rows = await _rows(conversation_id, user)
    try:
        await action_runner.approve(_pending(rows, action_id))
    except action_runner.CannotApprove as e:
        raise fail(409, e.code, e.message) from e
    # Nothing awaited since the run was started, so the answer says "running" and
    # the browser starts to poll, however quick the tool is.
    return _list(rows, conversation_id, user)


@router.post("/{action_id}/reject")
async def reject_action(conversation_id: str, action_id: str, request: Request) -> dict:
    user = _user(request, browser=True)
    row = _pending(await _rows(conversation_id, user), action_id)
    if not await action_store.reject(row):
        raise fail(409, "not_pending", "This action was already decided or has expired.")
    if row["own_model_only"]:
        own_model.wish()
    await action_runner.settle(user, conversation_id)
    return _list(await _rows(conversation_id, user), conversation_id, user)
