"""Text of shared documents goes only to the installation's own model (ADR 0014).

A person shares a document with colleagues, not with a company that hosts a model. The chat
model can fall back to one: behind the llm-failover proxy a request goes to Claude while the
local model is down, and retrieval does not see it. So a call that may carry shared text does
not go through that proxy. It goes to the primary, and fails while that is down.

The first time shared text is handed to a chat, the chat is marked in the ``shared_text``
table, before the text leaves document_access. The mark stays: answers, summaries and titles
have the text too, also after the right ended. A marked chat is also left out of the weekly
review (backend/review). Marks travel with the text:

  chat      a chat that got some, also through a search in a marked chat
  document  a file saved from a marked chat, which would bring it into another one
  user      a user who got some outside a stored chat. A temporary chat sends its history
            back with every turn, and nothing else says what is in it

vllm_client and llm_roles ask ``required`` for every call. What LLM_BASE_URL names counts as
the own model, unless it is llm-claude: then there is none, and shared text is withheld.
"""
from __future__ import annotations

import os
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Iterable, Optional

import chat_store
from site_config import PRODUCT_NAME

PROXY, HOSTED = "llm-failover", "llm-claude"
UNAVAILABLE = (
    "This chat contains text from a document that somebody shared with you. Such text goes only "
    f"to {PRODUCT_NAME}'s own model, which is not available right now. Try again later, or start a new chat."
)
REASON = "own_model_only"


@dataclass
class Turn:
    """What the running turn or job has. Changed in place: a tool runs in a task of its own,
    and what is set there would not reach the turn."""
    conversation: Optional[str]
    shared: bool = False


_turn: ContextVar[Optional[Turn]] = ContextVar("own_model_turn", default=None)


def address(env=None) -> Optional[str]:
    """The base URL of the own model, None if there is none."""
    env = os.environ if env is None else env
    chat = (env.get("LLM_BASE_URL") or env.get("VLLM_URL") or "").strip()
    if not chat:
        import database
        chat = database.DEFAULT_LLM_BASE_URL
    url = chat if PROXY not in chat else (
        (env.get("LLM_PRIMARY_URL") or "").strip() or "http://host.docker.internal:8000")
    return None if PROXY in url or HOSTED in url else url.rstrip("/")


def has_fallback(env=None) -> bool:
    """Whether the chat model has a hosted one behind it, which a protected call does without."""
    env = os.environ if env is None else env
    return PROXY in (env.get("LLM_BASE_URL") or env.get("VLLM_URL") or "")


def profiles(wanted: list) -> list:
    """Of the profiles of a role, those that may get shared text, at their own address."""
    own = address()
    return [replace(p, url=own) if p.is_default else p for p in wanted
            if not p.hosted and (own or not p.is_default)]


def _here() -> tuple[Optional[str], Optional[str]]:
    """The chat of the running call and its user."""
    from mcp.context import current_conversation_id, current_user_email   # lazy: it loads every tool
    turn = _turn.get()
    return turn.conversation if turn else current_conversation_id.get(), _key(current_user_email.get())


def _key(user: Optional[str]) -> Optional[str]:
    return user.strip().lower() if user else None


def _stored(conversation: Optional[str]) -> bool:
    return bool(conversation) and not conversation.startswith("ephemeral-")


async def _marked(where: str, *params) -> bool:
    if not chat_store.is_open():
        return False        # a script without the chat store: no document was handed out here
    cur = await (await chat_store.get_db()).execute(f"SELECT 1 FROM shared_text WHERE {where} LIMIT 1", params)
    return await cur.fetchone() is not None


async def chat_is_marked(conversation: str) -> bool:
    return await _marked("kind = 'chat' AND id = ?", conversation)


async def marked_documents(ids: Iterable[str]) -> set[str]:
    """Those of ``ids`` that were saved from a marked chat."""
    ids, out, db = list(ids), set(), await chat_store.get_db()
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        cur = await db.execute("SELECT id FROM shared_text WHERE kind = 'document' "
                               f"AND id IN ({','.join('?' * len(part))})", part)
        out |= {r["id"] for r in await cur.fetchall()}
    return out


async def begin(conversation: Optional[str], user: Optional[str], has_history: bool = False) -> None:
    """At the start of a turn or job. ``has_history``: a chat that is not stored came with
    earlier answers, and those can contain what this user once got."""
    shared = (await chat_is_marked(conversation) if _stored(conversation)
              else bool(user) and has_history and await _marked("user_email = ?", _key(user)))
    _turn.set(Turn(conversation, shared))


async def required() -> bool:
    """Whether the running call may carry shared text. A call that belongs to no known turn
    counts as one as soon as its user ever got some."""
    turn = _turn.get()
    if turn and turn.shared:
        return True
    conversation, user = _here()
    if _stored(conversation):
        return await chat_is_marked(conversation)
    if turn:
        return False
    return await (_marked("user_email = ?", user) if user else _marked("1"))


async def _mark(kind: str, name: str, user: str) -> None:
    async with chat_store.write_txn() as db:
        await db.execute("INSERT OR IGNORE INTO shared_text (kind, id, user_email, at) VALUES (?,?,?,?)",
                         (kind, name, user, datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")))


async def mark(user: str) -> None:
    """The running chat gets shared text. Await it before the text goes anywhere."""
    user = _key(user)
    turn = _turn.get()
    if turn:
        turn.shared = True
    conversation, _ = _here()
    if _stored(conversation):
        if not await chat_is_marked(conversation):
            await _mark("chat", conversation, user)
    elif not await _marked("kind = 'user' AND user_email = ?", user):
        await _mark("user", user, user)


async def saved_from_chat(document_id: str, user: str) -> None:
    """A file was saved from the running chat."""
    if await required():
        await _mark("document", document_id, _key(user))
