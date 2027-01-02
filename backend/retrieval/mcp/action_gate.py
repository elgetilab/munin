"""The gate in front of external tools (ADR 0006, 0007).

``hold`` puts a call aside for the user's approval or refuses it. It never calls
the handler and writes nothing: the turn saves what was held together with its
answer (chat_service, action_store), and only action_runner runs an approved
action.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

import action_store
import provenance
import tool_traits
from site_config import PRODUCT_NAME

from .context import current_action_scope, current_egress

logger = logging.getLogger(__name__)

PREVIEW_S = 30
# For the whole of hold(): the preview and a little more.
LIMIT_S = 60
MAX_HELD = 5
MAX_TARGET = 500
MAX_VALUE = 20_000        # characters of old, new and the arguments, as JSON

AWAITING = "awaiting_action_approval"


class Refused(Exception):
    """The reason, written for the model."""


@dataclass(frozen=True)
class Held:
    """A proposed call. Arguments and preview are canonical JSON."""
    call_id: str
    tool: str
    arguments: str
    args_hash: str
    preview: str


def refusal(tool: str, reason: str) -> dict:
    scope = current_action_scope.get()
    action_store.note("refused", tool=tool, user=scope.user_key if scope else None,
                      conversation_id=scope.conversation_id if scope else None)
    return {"error": f"{tool} did not run. {reason}", "action_refused": True}


async def run_preview(tool: str, arguments: dict) -> dict:
    """The tool's preview, checked. Raises Refused. Used for the proposal and
    again before the approved action runs."""
    traits = tool_traits.get(tool)
    if traits is None or traits.preview is None:
        raise Refused("It has no preview.")
    token = current_action_scope.set(None)
    try:
        async with asyncio.timeout(PREVIEW_S):
            out = await traits.preview(arguments)
    except Exception as e:
        logger.warning("preview of %s failed: %s", tool, type(e).__name__, exc_info=True)
        raise Refused("Its preview failed.") from e
    finally:
        current_action_scope.reset(token)
    if isinstance(out, dict) and out.get("error"):
        raise Refused(str(out["error"])[:1000])
    if not isinstance(out, dict) or set(out) != {"target", "old", "new"}:
        raise Refused("Its preview did not return target, old and new.")
    target = out["target"]
    if not isinstance(target, str) or not target.strip() or len(target) > MAX_TARGET:
        raise Refused(f"Its preview named no usable target (1 to {MAX_TARGET} characters).")
    try:
        if any(len(action_store.canonical(out[k])) > MAX_VALUE for k in ("old", "new")):
            raise Refused("The change is too large to show.")
        return json.loads(action_store.canonical(out))
    except (TypeError, ValueError, RecursionError) as e:
        raise Refused("Its preview returned something that is not JSON.") from e


async def hold(tool: str, arguments: dict) -> dict:
    """Keep the call for the user's approval, or say why it cannot be."""
    try:
        return await _hold(tool, arguments)
    except Refused as e:
        return refusal(tool, str(e))


async def _hold(tool: str, arguments: dict) -> dict:
    scope = current_action_scope.get()
    if scope is None or not scope.user_key or not scope.conversation_id:
        raise Refused(f"It changes something outside {PRODUCT_NAME} and needs the user's approval, which "
                      "is only possible in a saved chat.")
    if current_egress.get() != provenance.EGRESS_FULL:
        raise Refused("This chat may not reach outside systems.")
    try:
        text = action_store.canonical(arguments)
        # What the handler will get, also for the preview and the hash.
        arguments = json.loads(text)
        digest = action_store.args_hash(scope.user_key, scope.conversation_id, tool, arguments)
    except (TypeError, ValueError, RecursionError) as e:
        raise Refused("Its arguments are not plain JSON.") from e
    if len(text) > MAX_VALUE:
        raise Refused("Its arguments are too long to show.")
    if len(scope.held) >= MAX_HELD:
        raise Refused(f"{MAX_HELD} actions already wait for approval. Propose more after these.")
    if any(h.call_id == scope.call_id or h.args_hash == digest for h in scope.held):
        raise Refused("The same action already waits for approval.")
    preview = await run_preview(tool, json.loads(text))
    scope.held.append(Held(scope.call_id, tool, action_store.canonical(arguments), digest,
                           action_store.canonical(preview)))
    return {"status": AWAITING, "message": "Not run. The user is asked to approve it."}
