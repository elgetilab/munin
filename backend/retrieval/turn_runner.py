"""Start a chat turn as its own task that writes into a stream's log.

Used by POST /api/chat/completions and by action_runner, which starts a turn
that nobody has asked for over HTTP.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

import chat_service
import stream_registry

logger = logging.getLogger(__name__)


def start_turn(*, user_email: str, conversation_id: Optional[str], listener: bool = True,
               **turn) -> stream_registry.Stream:
    """Register a stream and run chat_service.stream_chat_completion(**turn) into
    it. ``listener=False`` when no response will attach: the time limits of an
    unwatched stream start only once its listener has left."""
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
        except Exception:
            logger.exception("stream %s runner crashed", stream.stream_id)
        finally:
            stream.mark_done()

    stream.runner_task = asyncio.create_task(_run_chat_into_log())
    stream.grace_task = asyncio.create_task(stream_registry._grace_timer(stream))
    return stream
