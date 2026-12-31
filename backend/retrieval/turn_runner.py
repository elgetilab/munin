"""Start a chat turn as its own task that writes into a stream's log.

Used by POST /api/chat/completions and by action_runner, which starts a turn
that nobody has asked for over HTTP.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

import chat_service
import chat_store
import stream_registry
import user_blocks

logger = logging.getLogger(__name__)


async def explain_stop(conversation_id: Optional[str], user_key: str) -> None:
    """After a block: when the chat ends with a message nobody answered, say why.
    A turn that was stopped while it answered has saved its text with the reason
    itself (chat_service)."""
    if not conversation_id:
        return
    try:
        conversation = await chat_store.get_conversation(conversation_id, user_key)
        messages = (conversation or {}).get("messages") or []
        if messages and messages[-1]["role"] == "user":
            await chat_store.add_message(
                conversation_id=conversation_id, role="assistant", persona=messages[-1].get("persona"),
                content=chat_service.apply_stream_error_marker("", user_blocks.REASON))
    except Exception:
        logger.exception("the reason for a stopped turn could not be saved")


async def end_blocked(conversation_id: Optional[str], user_key: str, turn: dict,
                      question_saved: bool = False) -> None:
    """After a block: keep the question if the turn had not stored it (a Retry or
    Edit has already deleted the old one), and say why nobody answers."""
    if turn.get("ephemeral"):
        return
    if not question_saved and turn.get("saved_message") is None:
        try:
            conversation_id = await chat_service.keep_question(conversation_id, user_key, turn)
        except Exception:
            logger.exception("the question of a stopped turn could not be saved")
    await explain_stop(conversation_id, user_key)


def start_turn(*, user_email: str, conversation_id: Optional[str], listener: bool = True,
               **turn) -> stream_registry.Stream:
    """Register a stream and run chat_service.stream_chat_completion(**turn) into
    it. ``listener=False`` when no response will attach: the time limits of an
    unwatched stream start only once its listener has left. Raises
    user_blocks.AccessBlocked."""
    # No await from here to the end: a block finds the turn or prevents it.
    user_blocks.check(user_email)
    stream = stream_registry.Stream(user_email=user_email, conversation_id=conversation_id)
    stream_registry.registry.register(stream)
    if not listener:
        stream.detach_listener()

    async def _run_chat_into_log() -> None:
        try:
            async for event_dict in chat_service.stream_chat_completion(
                user_email=user_email,
                conversation_id=conversation_id,
                cancel_event=stream.cancel_event,
                stream_id=stream.stream_id,
                **turn,
            ):
                stream.record(event_dict["event"], event_dict["data"])
        except asyncio.CancelledError:
            if stream.cancel_reason == user_blocks.REASON:
                await asyncio.shield(end_blocked(stream.conversation_id, user_email, turn, stream.question_saved))
            raise
        except Exception:
            logger.exception("stream %s runner crashed", stream.stream_id)
        finally:
            stream.mark_done()

    stream.runner_task = user_blocks.start(user_email, _run_chat_into_log())

    async def _end_unstarted() -> None:
        try:
            await end_blocked(conversation_id, user_email, turn)
        finally:
            stream.mark_done()

    def _ended(_: asyncio.Task) -> None:
        if stream.done:
            return
        # Cancelled before its first step: it never reached its except and finally.
        if stream.cancel_reason == user_blocks.REASON:
            stream.runner_task = asyncio.create_task(_end_unstarted())
        else:
            stream.mark_done()
    stream.runner_task.add_done_callback(_ended)
    stream.grace_task = asyncio.create_task(stream_registry._grace_timer(stream))
    return stream
