"""Run an approved action once and let the model go on (ADR 0007).

The only place that calls the handler of an external tool. It takes a stored
row, never arguments from a request or the model.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from typing import Optional

import action_store
import chat_store
import hooks
import own_model
import personas
import project_store
import stream_registry
import tool_traits
import turn_runner
import user_blocks
from mcp import action_gate
from mcp._dispatch import get_dispatcher
from mcp.context import (
    current_action_id,
    current_action_scope,
    current_conversation_id,
    current_persona,
    current_project_id,
    current_user_email,
)
from mcp.executor import _VALIDATORS
from mcp.schemas import DISABLED_TOOLS
from metrics import observe_tool
from site_config import PRODUCT_NAME
from tool_result import cap_stored_result

logger = logging.getLogger(__name__)

# Beside the handler's own limit: the second preview, the hooks and the database.
MARGIN_S = 120
# For all postToolUse hooks together. The action has run, and until its outcome
# is stored the chat takes no message.
HOOKS_S = 30
# How long to try again to start the turn after an action, and the pause.
SETTLE_S = 60
RETRY_PAUSE_S = 1.0

# (user key, chat) this process is running an action for or starting a turn
# for. Counted, because a Reject can settle while an action still runs.
_busy: Counter = Counter()
_tasks: set[asyncio.Task] = set()


class CannotApprove(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class _NotRun(Exception):
    """The handler was not called. The text is for the user."""


def is_busy(user_key: str, conversation_id: str) -> bool:
    return _busy[(user_key, conversation_id)] > 0


def _leave(key: tuple[str, str]) -> None:
    _busy[key] -= 1
    if _busy[key] <= 0:
        del _busy[key]


def _handler(tool: str):
    """The handler of an external tool that is installed, else None."""
    traits = tool_traits.get(tool)
    if traits is None or traits.effect != "external" or tool in DISABLED_TOOLS:
        return None
    return get_dispatcher(tool)


async def approve(row: dict) -> None:
    """Claim the owner's pending action and run it in a task of its own. ``row``
    is then marked as running. Raises CannotApprove and user_blocks.AccessBlocked."""
    user_blocks.check(row["user_email"])
    if _handler(row["tool"]) is None:
        raise CannotApprove("tool_unavailable", "This tool is not available at the moment.")
    key = (row["user_email"], row["conversation_id"])
    # No await between the checks and the mark: nothing can start in between.
    if is_busy(*key):
        raise CannotApprove("action_running", "Another action of this chat is still running.")
    if row["conversation_id"] in stream_registry.registry.in_flight_conversation_ids(row["user_email"]):
        raise CannotApprove("turn_running", f"{PRODUCT_NAME} is still answering in this chat.")
    _busy[key] += 1
    try:
        traits = tool_traits.get(row["tool"])
        tries = 2 if traits.recognises_repeats else 1
        if not await action_store.claim(row, action_store.in_seconds(MARGIN_S + tries * traits.timeout_s)):
            rows = await action_store.sweep(row["conversation_id"], row["user_email"], busy=True)
            if any(r["status"] == "running" for r in rows):
                raise CannotApprove("action_running", "Another action of this chat is still running.")
            raise CannotApprove("not_pending", "This action was already decided or has expired.")
        task = asyncio.create_task(_work(row, key))
    except BaseException:
        _leave(key)
        raise
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _insist(step, until: str):
    """Await ``step()``, again after an error until the time ``until``: the
    database can be locked by another process for longer than one write waits.
    Only for steps that do not call the handler."""
    while True:
        try:
            return await step()
        except Exception as e:
            if action_store.in_seconds(RETRY_PAUSE_S) >= until:
                raise
            logger.warning("the database refused a step of an action (%s); trying again", type(e).__name__)
            await asyncio.sleep(RETRY_PAUSE_S)


async def _finish(row: dict, status: str, **outcome) -> None:
    await _insist(lambda: action_store.finish(row, status, **outcome), row["deadline_at"])


async def _work(row: dict, key: tuple[str, str]) -> None:
    # Cancelled only when the process ends. Then nothing is written: the row says
    # "running" until its deadline and is reported as unknown after that.
    if row["own_model_only"]:
        own_model.wish()        # for the handler and the turn after it
    try:
        await _run(row)
        await settle(*key)
    except Exception:
        logger.exception("action %s: its outcome could not be stored or passed on", row["id"])
    finally:
        _leave(key)


async def _run(row: dict) -> None:
    current_user_email.set(row["user_email"])
    current_conversation_id.set(row["conversation_id"])
    current_persona.set(row["persona"])
    current_action_scope.set(None)
    try:
        project = await project_store.get_project_for_conversation(row["conversation_id"], row["user_email"])
        current_project_id.set((project or {}).get("id"))
        handler = await _check(row)
        if not await action_store.still_running(row["id"]):
            logger.warning("action %s was not run: its row is gone or overdue", row["id"])
            return
        # The last check, with no await before the handler starts. Once it has, a
        # block does not cut it off: its effect may already have happened.
        if user_blocks.is_blocked(row["user_email"]):
            raise _NotRun("It was not run: your access was blocked.")
    except _NotRun as e:
        await _finish(row, "failed", error=str(e))
        return
    except _Changed as e:
        await _finish(row, "changed", result=action_store.canonical(e.now),
                                  error="The target changed since you were asked.")
        return
    except Exception:
        logger.exception("action %s could not be prepared", row["id"])
        await _finish(row, "failed", error=f"It was not run: {PRODUCT_NAME} could not prepare it.")
        return

    traits = tool_traits.get(row["tool"])
    started = time.monotonic()
    result, error = await _call(handler, row, traits.timeout_s)
    if error and traits.recognises_repeats and await _insist(
            lambda: action_store.still_running(row["id"]), row["deadline_at"]):
        # No preview: the first try may have changed the old value.
        again, _ = await _call(handler, row, traits.timeout_s)
        if again is not None and not again.get("error"):
            result, error = again, None
    if error:
        await _finish(row, "unknown", error=error)
        return
    failed = result.get("error")
    stored = await _to_store(row, result, traits.max_output, int((time.monotonic() - started) * 1000))
    await _finish(row, "failed" if failed else "done", result=stored,
                              error=str(failed)[:1000] if failed else None)


class _Changed(Exception):
    def __init__(self, now: dict) -> None:
        super().__init__()
        self.now = now


async def _check(row: dict):
    """Everything that has to hold before the handler may run; returns it."""
    tool, arguments = row["tool"], json.loads(row["arguments"])
    if action_store.args_hash(row["user_email"], row["conversation_id"], tool, arguments) != row["args_hash"]:
        raise _NotRun("It was not run: the stored call is damaged.")
    handler, validator = _handler(tool), _VALIDATORS.get(tool)
    if handler is None or validator is None:
        raise _NotRun("It was not run: the tool is no longer available.")
    if not validator.is_valid(arguments):
        raise _NotRun("It was not run: the tool no longer accepts these arguments.")
    try:
        now = await action_gate.run_preview(tool, arguments)
    except action_gate.Refused as e:
        raise _NotRun(f"It was not run. {e}") from e
    if action_store.canonical(now) != row["preview"]:
        raise _Changed(now)
    return handler


async def _call(handler, row: dict, seconds: float) -> tuple[Optional[dict], Optional[str]]:
    """(result, None), or (None, why the outcome is unknown)."""
    unsure = "It may or may not have taken effect."
    token = current_action_id.set(row["id"])
    started, outcome = time.monotonic(), "error"
    try:
        async with asyncio.timeout(seconds) as clock:
            result = await handler(json.loads(row["arguments"]))
        outcome = "error" if result.get("error") else "success"
        return result, None
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise
        return None, f"It was interrupted. {unsure}"
    except Exception as e:
        if isinstance(e, TimeoutError) and clock.expired():
            outcome = "timeout"
            return None, f"It did not finish within {seconds:g} seconds. {unsure}"
        logger.warning("action %s: handler of %s raised", row["id"], row["tool"], exc_info=True)
        return None, f"It stopped with an error. {unsure}"
    finally:
        current_action_id.reset(token)
        observe_tool(row["tool"], outcome, time.monotonic() - started)


async def _to_store(row: dict, result: dict, limit: int, duration_ms: int) -> str:
    """The result as JSON after the postToolUse hooks. The handler has returned,
    so nothing that goes wrong here may change the outcome."""
    try:
        result = cap_stored_result(result, limit)
        try:
            async with asyncio.timeout(HOOKS_S):
                result = await hooks.dispatch_post_tool_use(
                    row["tool"], json.loads(row["arguments"]), result, duration_ms)
        except TimeoutError:
            logger.warning("action %s: the postToolUse hooks took too long; stored without them", row["id"])
        return action_store.canonical(result)
    except Exception:
        logger.exception("action %s: its result could not be stored", row["id"])
        return action_store.canonical({"note": "The tool returned a result that could not be stored."})


async def settle(user_key: str, conversation_id: str) -> None:
    """After a run or a rejection: when nothing is open any more, tell the model
    and start its turn. Of two callers one does. For a blocked user nobody does:
    the model hears of it with the user's next message (action_store.user_moves_on)."""
    if user_blocks.is_blocked(user_key):
        return
    key = (user_key, conversation_id)
    until = action_store.in_seconds(SETTLE_S)

    async def tell():
        await action_store.sweep(conversation_id, user_key, busy=True)
        return await action_store.tell_model(conversation_id, user_key)

    async def read():
        return (await chat_store.get_conversation(conversation_id, user_key),
                await project_store.get_project_for_conversation(conversation_id, user_key))
    _busy[key] += 1
    try:
        # Two steps: once the message is written, tell() would find nothing to say.
        message = await _insist(tell, until)
        if message is None:
            return
        conversation, project = await _insist(read, until)
        if conversation is None:
            return
        try:
            turn_runner.start_turn(
                user_email=user_key, conversation_id=conversation_id, listener=False,
                persona_id=conversation.get("persona") or personas.AUTO_PERSONA_ID,
                user_message={"role": "user", "content": ""},
                rag_config=None, saved_message=message, project=project)
        except user_blocks.AccessBlocked:       # since the message was written
            await turn_runner.explain_stop(conversation_id, user_key)
    finally:
        _leave(key)
