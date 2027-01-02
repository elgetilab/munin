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

An API client can ask for the same for a whole request, whatever is in it: the header
``X-Munin-Own-Model-Only``, or the switch of its key, which the gateway turns into the header.
That wish is kept in the context of the request. Every task started from there copies it, so it
holds for all work the request starts, also after the answer. It does not stay with the chat.
What goes on later without the request keeps it in its row: research_jobs, pending_actions. The
chat is noted (kind ``own_only``) for one purpose, the weekly review, which asks a hosted judge.

vllm_client and llm_roles ask ``required`` for every call. What LLM_BASE_URL names counts as
the own model, unless it is llm-claude or LLM_HOSTED=1 says that somebody else runs it: then
there is none, and shared text is withheld. Calls that must stay here carry the header too, and
llm-failover and llm-claude refuse it: a second lock for an address this module does not know.

With LLM_API_KEY and an empty LLM_HOSTED nobody has said who runs the model. A request with the wish
is refused then. Shared text still counts it as the own one, as it did before there was a wish.
"""
from __future__ import annotations

import json
import logging
import os
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Iterable, Optional

import httpx
from starlette.datastructures import Headers

import chat_store
from site_config import PRODUCT_NAME

log = logging.getLogger("own_model")

PROXY, HOSTED = "llm-failover", "llm-claude"
UNAVAILABLE = (
    "This chat contains text from a document that somebody shared with you. Such text goes only "
    f"to {PRODUCT_NAME}'s own model, which is not available right now. Try again later, or start a new chat."
)
REASON = "own_model_only"

HEADER = "X-Munin-Own-Model-Only"
MARK = {HEADER: "1"}
YES, NO = frozenset({"1", "true", "yes", "on"}), frozenset({"0", "false", "no", "off", ""})
BAD_HEADER = f"{HEADER} must be 1 or 0."
WISH_REASON = "own_model_unavailable"
_WISH = f"This request may only be answered by {PRODUCT_NAME}'s own model"
WISH_UNAVAILABLE = f"{_WISH}, which is not available right now. It was not sent to a hosted model."
WISH_NO_MODEL = f"{_WISH}, and this installation has none: a hosted model answers here."


class Unavailable(Exception):
    """A request with the wish cannot be served. main.py answers it with a 503."""


@dataclass
class Turn:
    """What the running turn or job has. Changed in place: a tool runs in a task of its own,
    and what is set there would not reach the turn."""
    conversation: Optional[str]
    shared: bool = False


_turn: ContextVar[Optional[Turn]] = ContextVar("own_model_turn", default=None)
_wished: ContextVar[bool] = ContextVar("own_model_wished", default=False)


# --- the wish of a request ---------------------------------------------------------------------

def parse(values: Iterable[str]) -> bool:
    """What the header says, sent once or more often. One yes is enough, so that a second one
    cannot loosen the first. Raises ValueError for anything that is neither yes nor no."""
    words = [w.strip().lower() for v in values for w in v.split(",")]
    if not YES.union(NO).issuperset(words):
        raise ValueError(BAD_HEADER)
    return not YES.isdisjoint(words)


def wished() -> bool:
    return _wished.get()


def wish() -> None:
    """For work that goes on without its request, and whose row has the wish."""
    _wished.set(True)


class WishReader:
    """Reads the header of every request, before anything can start work."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        try:
            token = _wished.set(parse(Headers(scope=scope).getlist(HEADER)))
        except ValueError:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            body = json.dumps({"error": {"message": BAD_HEADER, "type": "invalid_request_error",
                                         "code": "invalid_header"}}).encode()
            await send({"type": "http.response.start", "status": 400,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        try:
            await self.app(scope, receive, send)
        finally:
            _wished.reset(token)


def own_address() -> str:
    """The address for a request with the wish. Raises Unavailable."""
    own = address()
    if own is None:
        raise Unavailable(unavailable()[0])
    return own


async def ensure() -> None:
    """Before a request with the wish starts or changes anything: does the own model answer?
    Raises Unavailable. Without the wish nothing is asked."""
    if not wished():
        return
    import database
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{own_address()}/v1/models", timeout=5.0,
                                 headers={**database.LLM_HEADERS, **MARK})
    except httpx.HTTPError as e:
        raise Unavailable(WISH_UNAVAILABLE) from e
    if r.status_code >= 500:
        raise Unavailable(WISH_UNAVAILABLE)


def unavailable() -> tuple[str, str]:
    """(message, reason) for a call that was kept here and failed."""
    if not wished():
        return UNAVAILABLE, REASON
    if address():
        return WISH_UNAVAILABLE, WISH_REASON
    log.warning("own model only: refused, %s", _SAY_WHO if _nobody_said() else
                "LLM_HOSTED, LLM_BASE_URL or LLM_PRIMARY_URL says that the model is a hosted one")
    return WISH_NO_MODEL, WISH_REASON


# --- which address -----------------------------------------------------------------------------

def hosted_url(url: str) -> bool:
    """An address behind which a hosted model answers, always or at times."""
    return PROXY in url or HOSTED in url


_SAY_WHO = ("LLM_API_KEY is set and LLM_HOSTED is empty. Set LLM_HOSTED=1 if somebody else runs the "
            "model, LLM_HOSTED=0 if it is your own server")


def _nobody_said(env=None) -> bool:
    import database
    return bool(database.resolve_llm_headers(env)) and database.resolve_llm_hosted(env) is None


def report() -> None:
    """At the start, once: what an operator with a key has to decide."""
    if _nobody_said() and address():
        log.warning("%s. Until then requests for the own model only are refused, and texts of shared "
                    "documents go to this model as the own one.", _SAY_WHO)


def _chat_url(env=None) -> str:
    """Where the chat model is, past llm-failover."""
    env = os.environ if env is None else env
    chat = (env.get("LLM_BASE_URL") or env.get("VLLM_URL") or "").strip()
    if not chat:
        import database
        chat = database.DEFAULT_LLM_BASE_URL
    url = chat if PROXY not in chat else (
        (env.get("LLM_PRIMARY_URL") or "").strip() or "http://host.docker.internal:8000")
    return url.rstrip("/")


def address(env=None) -> Optional[str]:
    """The base URL of the own model, None if there is none. Stricter for a request with the wish."""
    import database
    url = _chat_url(env)
    if database.resolve_llm_hosted(env) or hosted_url(url) or (wished() and _nobody_said(env)):
        return None
    return url


def known_hosted(url: str) -> bool:
    """An address that is no own one: a hosted model's, or the chat model's when that is none."""
    return hosted_url(url) or (url.rstrip("/") == _chat_url() and address() is None)


def has_fallback(env=None) -> bool:
    """Whether the chat model has a hosted one behind it, which a protected call does without."""
    env = os.environ if env is None else env
    return PROXY in (env.get("LLM_BASE_URL") or env.get("VLLM_URL") or "")


def profiles(wanted: list) -> list:
    """Of the profiles of a role, those that may get shared text, at their own address. For a request
    with the wish also not those that LLM_API_KEY is sent to, unless their file says LLM_HOSTED=0."""
    own = address()
    mark = MARK if wished() or has_fallback() else {}       # without a hosted one there is nothing to lock
    return [replace(p, url=own if p.is_default else p.url, headers={**p.headers, **mark}) for p in wanted
            if (own if p.is_default else _ours(p))]


def _ours(p) -> bool:
    """Whether a role's model at an address of its own is ours."""
    if p.hosted or hosted_url(p.url):
        return False
    if p.unsure and p.url == _chat_url():       # the chat model again: what holds for that one
        return address() is not None
    return not (wished() and p.unsure and "Authorization" in p.headers)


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
    cur = await (await chat_store.get_db()).execute(
        f"SELECT 1 FROM shared_text WHERE kind != 'own_only' AND {where} LIMIT 1", params)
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
    await note_wish(conversation)


async def note_wish(conversation: Optional[str]) -> None:
    """Keep a stored chat that had the wish out of the weekly review. Without the user: an older
    version would take the row for shared text that this user got."""
    if wished() and _stored(conversation):
        await _mark("own_only", conversation, "")


async def required() -> bool:
    """Whether the running call may go to our own model only."""
    return wished() or await _has_shared_text()


async def _has_shared_text() -> bool:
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
    if await _has_shared_text():
        await _mark("document", document_id, _key(user))
