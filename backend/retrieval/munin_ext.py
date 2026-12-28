"""The interface for extensions. An extension imports this module and nothing
else from Munin; everything else may change in any release (docs/adr/0002, 0005).

An extension is a Python package named in ``MUNIN_EXTENSIONS``:

    import munin_ext

    MUNIN_EXT_API = "1.0"

    async def _lookup(args: dict) -> dict:
        return {"part": args["part_no"], "stock": 3}

    def register() -> None:
        munin_ext.register_tool(
            name="part_lookup",
            description="Look up a part by its number and return the stock.",
            input_schema={"type": "object", "required": ["part_no"],
                          "properties": {"part_no": {"type": "string"}}},
            handler=_lookup,
            effect="read", timeout_s=10, max_output=8000,
        )

Extensions are trusted code: they run inside the service with its rights. A
broken one stops the start with a message that names it. How to write, install
and test one: docs/EXTENSIONS.md.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable, Optional

import extension_loader as _loader
from hooks import HookContext

API_VERSION = _loader.API_VERSION
ExtensionError = _loader.ExtensionError
Document = _loader.Document

__all__ = [
    "API_VERSION", "Caller", "Document", "ExtensionError", "HookContext", "caller",
    "register_document_check", "register_hook", "register_router_example",
    "register_tool", "save_artifact",
]


def register_tool(
    name: str,
    *,
    description: str,
    input_schema: dict,
    handler: Callable[[dict], Awaitable[dict]],
    effect: str,
    timeout_s: float,
    max_output: int,
    resident: bool = False,
    parallel_safe: bool = False,
    produces_artifact: bool = False,
    backs_claims: Iterable[str] = (),
    returns_model_text: bool = False,
    preview: Optional[Callable[[dict], Awaitable[dict]]] = None,
    recognises_repeats: bool = False,
) -> None:
    """Add a tool. Only valid while ``register()`` runs.

    ``description``: what the model reads. Its first sentence is what
    ``tool_search`` and the capability list show.
    ``input_schema``: JSON Schema (draft 2020-12) of type ``object``. Arguments
    are checked against it before the handler runs.
    ``handler``: ``async def handler(args: dict) -> dict``. Return
    ``{"error": "..."}`` for a failure the model should react to.
    ``effect``: ``"read"``; ``"workspace"``, which changes only the user's own
    chat, artifacts, documents or sandbox; or ``"external"``, anything else.
    An external tool runs only after the user approved the exact call, and only
    in a saved chat. Its handler returns ``{"error": "..."}`` only when nothing
    was changed; when it cannot tell, it raises, and the user is told that the
    outcome is unknown.
    ``timeout_s``: after this many seconds the call is cancelled and the model
    gets an error. It only works if the handler does not block: run blocking
    code with ``asyncio.to_thread``. That code then runs on to its own end.
    ``max_output``: characters of the result as JSON. A larger one is shortened
    before it is stored. The model itself gets at most about 8,000.
    ``resident``: in the model's tool list from the start. Otherwise the model
    has to find the tool with ``tool_search``, which it often does not do. Each
    resident tool costs prompt space in every message.
    ``parallel_safe``: may run at the same time as other calls of the turn.
    ``produces_artifact``: results may carry ``{"artifacts": [...]}`` with
    entries from ``save_artifact``; they are then shown beside the chat.
    ``backs_claims``: ``"artifact"`` if a call justifies the reply saying that a
    document was written, ``"read"`` if it justifies saying that something was
    read. Without it such a sentence gets a note.
    ``returns_model_text``: the result repeats text the model wrote earlier.
    Web addresses in it then do not count as found.
    ``preview``: required for an external tool, not allowed for others.
    ``async def preview(args: dict) -> dict`` returns exactly ``target`` (text,
    1 to 500 characters), ``old`` and ``new`` (any JSON value or None, each at
    most 20,000 characters as JSON). The user sees all three. It only reads. It
    runs again after the approval, and the action runs only if nothing differs,
    so leave out times and other values that change by themselves. Return
    ``{"error": "..."}`` to refuse the call. It has 30 seconds.
    ``recognises_repeats``: the target makes one change of the same action sent
    twice, because the handler sends it ``caller().action_id`` as the key. Such
    an action is tried a second time when its outcome is unknown.
    """
    _loader.add_tool(
        name, description=description, input_schema=input_schema, handler=handler,
        effect=effect, timeout_s=timeout_s, max_output=max_output, resident=resident,
        parallel_safe=parallel_safe, produces_artifact=produces_artifact,
        backs_claims=backs_claims, returns_model_text=returns_model_text,
        preview=preview, recognises_repeats=recognises_repeats)


def register_hook(
    kind: str,
    func: Callable[..., Awaitable[Any]],
    *,
    match_tools: Optional[Iterable[str]] = None,
) -> None:
    """Add a hook. It runs after the core hooks of the same kind.

    ``"preToolUse"``: ``async (ctx, tool, args) -> dict | None``. A dict is used
    as the result and the tool does not run.
    ``"postToolUse"``: ``async (ctx, tool, args, result, duration_ms) -> dict |
    None``. A dict replaces the result.
    ``"stop"``: ``async (ctx, reason) -> None``, once per turn.
    ``match_tools`` limits a tool hook to these tools. ``ctx`` has ``user_id``,
    ``conversation_id``, ``persona_id`` and ``emit_sse``; rely on nothing else.

    An exception in a hook is logged and the turn goes on, and calls made
    directly to ``/mcp`` skip hooks. A hook is therefore not a safety gate. For
    an external tool the first kind runs when the call is proposed and the
    second after the approved call has run.
    """
    _loader.add_hook(kind, func, match_tools=match_tools)


def register_document_check(
    func: Callable[[str, list[Document]], Awaitable[dict[str, bool]]],
) -> None:
    """Add a check that can withhold uploaded documents from language models.

    ``async def check(user_id: str, documents: list[Document]) -> dict[str, bool]``
    says for each document id whether its text and images may be given to a
    model now. Only ``True`` lets a document through. It is asked before every
    such use and the answer is not kept, so it can change at any time. It can
    only withhold: documents the user may not read never get here.

    All checks together have 3 seconds, and all must agree. An exception, a
    late answer, a missing id or any other value withholds. The user still sees
    and manages the document; the model is told that it is withheld.
    """
    _loader.add_document_check(func)


def register_router_example(query: str, profile: str) -> None:
    """Add an example message for the choice of profile (persona id)."""
    _loader.add_router_example(query, profile)


@dataclass(frozen=True)
class Caller:
    """Who the running tool call is for. ``user_id`` is the account key data is
    stored under (``u<number>``), not an e-mail address. ``action_id`` names the
    approved action while its handler runs and is None otherwise."""
    user_id: Optional[str]
    conversation_id: Optional[str]
    action_id: Optional[str] = None


def caller() -> Caller:
    """The user and chat of the current call. Fields are None outside a chat."""
    return Caller(**_loader.current_caller())


async def save_artifact(title: str, content: str, content_type: str = "text/markdown") -> dict:
    """Save text as an artifact of the current chat. Put the returned entry in
    the ``artifacts`` list of the tool's result."""
    return await _loader.save_artifact(title, content, content_type)
