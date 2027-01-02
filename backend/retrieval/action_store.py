"""Actions: stored calls of external tools and what became of them (ADR 0007).

A row is written with the answer that proposes the call and runs only after its
owner approved it. This module holds the table's reads and state changes, and
the texts for the user and the model. It never runs a tool (action_runner.py)
and never decides whether a call may be proposed (mcp/action_gate.py).

Every state change is one UPDATE that names the state it leaves, so of two
clicks, tabs or processes one wins.
"""
from __future__ import annotations

import hashlib
import json
import logging
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

import chat_store
import outside_text
import own_model
from metrics import observe_action
from site_config import PRODUCT_NAME
from tool_result import truncate_tool_result

logger = logging.getLogger(__name__)
audit = logging.getLogger("munin.audit")

EXPIRES_AFTER = timedelta(hours=24)
OPEN = ("pending", "running")
# The model has something to continue with. A rejection alone starts no turn.
RAN = ("done", "failed", "changed", "unknown")

NOTICE = f"[From {PRODUCT_NAME}, not typed by the user: what became of the proposed actions.]"
LOST = f"{PRODUCT_NAME} stopped before the action reported back. It may or may not have taken effect."


class ActionRunning(Exception):
    """An action of this chat is running, so nothing else may start."""


class MessageNotFound(Exception):
    """``replace_from`` names no message the user wrote in this chat."""


def _stamp(at: Optional[datetime] = None) -> str:
    # Always the same width: these are compared as text.
    at = at or datetime.now(timezone.utc)
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def in_seconds(seconds: float) -> str:
    return _stamp(datetime.now(timezone.utc) + timedelta(seconds=seconds))


def canonical(value: Any) -> str:
    """The one spelling of a JSON value that is hashed, stored and compared.
    Raises for what is no JSON or cannot be stored as UTF-8."""
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    text.encode("utf-8")
    return text


def args_hash(user_key: str, conversation_id: str, tool: str, arguments: dict) -> str:
    return hashlib.sha256(canonical([user_key, conversation_id, tool, arguments]).encode("utf-8")).hexdigest()


def note(event: str, *, tool: str, user: Optional[str], conversation_id: Optional[str],
         action_id: str = "-", digest: str = "-") -> None:
    """Count and log one event. No arguments, target or values: they are private."""
    observe_action(tool, event)
    audit.info("action event=%s id=%s user=%s conv=%s tool=%s hash=%s",
               event, action_id, user or "?", conversation_id or "?", tool, digest[:12])


def _note(event: str, row: dict) -> None:
    note(event, tool=row["tool"], user=row["user_email"], conversation_id=row["conversation_id"],
         action_id=row["id"], digest=row["args_hash"])


# --- reads ---------------------------------------------------------------------

async def _rows(db, conversation_id: str, user_key: str) -> list[dict]:
    cur = await db.execute(
        "SELECT * FROM pending_actions WHERE conversation_id = ? AND user_email = ? "
        "ORDER BY created_at, position", (conversation_id, user_key))
    return [dict(r) for r in await cur.fetchall()]


async def sweep(conversation_id: str, user_key: str, *, busy: bool) -> list[dict]:
    """All actions of the chat, after writing what time has decided: a pending
    one past its expiry, and a running one past its deadline, whose runner is
    gone. ``busy``: this process is running one, however long it takes."""
    db = await chat_store.get_db()
    rows = await _rows(db, conversation_id, user_key)
    now = _stamp()
    due = [r for r in rows if (r["status"] == "pending" and r["expires_at"] <= now)
           or (r["status"] == "running" and not busy and (r["deadline_at"] or "") <= now)]
    if not due:
        return rows
    moved = []
    async with chat_store.write_txn() as db:
        for r in due:
            if r["status"] == "pending":
                ok = await _move(db, r["id"], "pending", "expired")
            else:
                ok = await _move(db, r["id"], "running", "unknown", error=LOST, finished_at=now)
            if ok:
                moved.append(r)
        rows = await _rows(db, conversation_id, user_key)
    for r in moved:
        _note("expired" if r["status"] == "pending" else "unknown", r)
    return rows


# --- state changes ---------------------------------------------------------------

async def _move(db, action_id: str, old: str, new: str, **fields) -> bool:
    fields = {"status": new, "updated_at": _stamp(), **fields}
    cur = await db.execute(
        f"UPDATE pending_actions SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ? AND status = ?",
        (*fields.values(), action_id, old))
    return cur.rowcount == 1


async def save_answer(held: Iterable, *, user_key: str, asked_by: Optional[str],
                      message: dict) -> Optional[tuple[dict, list[dict]]]:
    """Store the answer and the calls it proposes, both or neither. ``held`` is
    ActionScope.held, ``asked_by`` the id of the message this turn answers,
    ``message`` the arguments of chat_store.add_message.

    None, and nothing stored, when that is no longer the chat's last user
    message: the user has written something else or replaced it meanwhile, so
    nobody is asked. A message stored after this withdraws the actions."""
    conversation_id = message["conversation_id"]
    now = datetime.now(timezone.utc)
    async with chat_store.write_txn() as db:
        cur = await db.execute(
            "SELECT id FROM messages WHERE conversation_id = ? AND role = 'user' "
            "ORDER BY index_in_conversation DESC LIMIT 1", (conversation_id,))
        last = await cur.fetchone()
        if last is None or last["id"] != asked_by:
            return None
        saved = await chat_store.add_message(**message)
        rows = []
        for position, h in enumerate(held):
            row = {"id": f"act_{uuid.uuid4().hex}", "user_email": user_key,
                   "conversation_id": conversation_id, "message_id": saved["id"], "position": position,
                   "tool_call_id": h.call_id, "tool": h.tool, "persona": message.get("persona"),
                   "arguments": h.arguments, "args_hash": h.args_hash, "preview": h.preview,
                   "status": "pending", "result": None, "error": None,
                   "created_at": _stamp(now), "updated_at": _stamp(now),
                   "expires_at": _stamp(now + EXPIRES_AFTER),
                   "decided_at": None, "finished_at": None, "deadline_at": None, "result_message_id": None,
                   "own_model_only": int(own_model.wished())}
            await db.execute(f"INSERT INTO pending_actions ({', '.join(row)}) "
                             f"VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
            rows.append(row)
    for row in rows:
        _note("proposed", row)
    return saved, rows


async def claim(row: dict, deadline_at: str) -> bool:
    """pending -> running, for the owner's Approve. False when it was decided or
    has expired meanwhile, or when another action of the chat is running.
    ``row`` then says so too."""
    now = _stamp()
    async with chat_store.write_txn() as db:
        cur = await db.execute(
            "UPDATE pending_actions SET status = 'running', decided_at = ?, updated_at = ?, deadline_at = ? "
            "WHERE id = ? AND status = 'pending' AND user_email = ? AND conversation_id = ? AND expires_at > ? "
            "AND NOT EXISTS (SELECT 1 FROM pending_actions r "
            "                WHERE r.conversation_id = ? AND r.status = 'running')",
            (now, now, deadline_at, row["id"], row["user_email"], row["conversation_id"], now,
             row["conversation_id"]))
        ok = cur.rowcount == 1
    if ok:
        row.update(status="running", decided_at=now, updated_at=now, deadline_at=deadline_at)
        _note("approved", row)
    return ok


async def reject(row: dict) -> bool:
    now = _stamp()
    async with chat_store.write_txn() as db:
        cur = await db.execute(
            "UPDATE pending_actions SET status = 'rejected', decided_at = ?, updated_at = ? "
            "WHERE id = ? AND status = 'pending' AND user_email = ? AND conversation_id = ? AND expires_at > ?",
            (now, now, row["id"], row["user_email"], row["conversation_id"], now))
        ok = cur.rowcount == 1
    if ok:
        _note("rejected", row)
    return ok


async def still_running(action_id: str) -> bool:
    """The last check before the handler: the row is there, claimed and in time.
    Written, not read, so that it is true at one moment for every process."""
    now = _stamp()
    async with chat_store.write_txn() as db:
        cur = await db.execute(
            "UPDATE pending_actions SET updated_at = ? WHERE id = ? AND status = 'running' AND deadline_at > ?",
            (now, action_id, now))
        return cur.rowcount == 1


async def finish(row: dict, status: str, *, result: Optional[str] = None, error: Optional[str] = None) -> None:
    async with chat_store.write_txn() as db:
        ok = await _move(db, row["id"], "running", status, result=result, error=error, finished_at=_stamp())
    if ok:
        _note(status, row)
    else:
        # The chat was deleted while the action ran.
        logger.warning("action %s ended as %s, but its row is gone or was closed", row["id"], status)


# --- telling the model --------------------------------------------------------------

def _loads(text: Optional[str]) -> Any:
    return json.loads(text) if text else None


def _as_call(row: dict) -> dict:
    status, result = row["status"], _loads(row["result"])
    if status == "changed":
        result = {"error": row["error"], "now": result}
    elif status != "done" and not (isinstance(result, dict) and result.get("error")):
        result = {"error": row["error"] or _NOT_RUN[status]}
    return {"id": row["tool_call_id"], "name": row["tool"], "arguments": _loads(row["arguments"]),
            "result": result, "action_id": row["id"], "action_status": status,
            "target": _loads(row["preview"])["target"]}


async def _tell(db, rows: list[dict]) -> Optional[dict]:
    """Write the result message for ``rows``. Its text is the server's own, so
    whatever reads what a user typed finds nothing from outside in it."""
    if not rows:
        return None
    message = await chat_store.add_message(
        conversation_id=rows[0]["conversation_id"], role="user",
        content="\n".join([NOTICE, *(f"{r['tool']}: {r['status']}" for r in rows)]),
        tool_calls=[_as_call(r) for r in rows], persona=rows[-1]["persona"])
    for r in rows:
        await db.execute("UPDATE pending_actions SET result_message_id = ?, updated_at = ? WHERE id = ?",
                         (message["id"], _stamp(), r["id"]))
    return message


def _untold(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["status"] not in OPEN and r["result_message_id"] is None]


async def tell_model(conversation_id: str, user_key: str) -> Optional[dict]:
    """The result message a new turn starts from, once nothing is open and at
    least one approved action has ended. None otherwise, and for the second of
    two callers."""
    async with chat_store.write_txn() as db:
        rows = await _rows(db, conversation_id, user_key)
        untold = _untold(rows)
        if any(r["status"] in OPEN for r in rows) or not any(r["status"] in RAN for r in untold):
            return None
        return await _tell(db, untold)


async def user_moves_on(conversation_id: str, user_key: str, replace_from: Optional[str],
                        is_busy: Callable[[], bool]) -> None:
    """The user sends a message: withdraw what waits, drop the messages a Retry
    or Edit replaces, and tell the model what it has not heard yet. All of it or
    nothing. Raises ActionRunning or MessageNotFound."""
    if not await sweep(conversation_id, user_key, busy=is_busy()) and replace_from is None:
        return
    async with chat_store.write_txn() as db:
        rows = await _rows(db, conversation_id, user_key)
        if is_busy() or any(r["status"] == "running" for r in rows):
            raise ActionRunning()
        withdrawn = [r for r in rows if r["status"] == "pending"]
        for r in withdrawn:
            await _move(db, r["id"], "pending", "withdrawn")
        if replace_from is not None and \
                await chat_store.delete_messages_from(conversation_id, replace_from) is None:
            raise MessageNotFound()
        await _tell(db, _untold(await _rows(db, conversation_id, user_key)))
    for r in withdrawn:
        _note("withdrawn", r)


async def withdraw_pending(conversation_id: str, user_key: str) -> None:
    """The user's new message is stored: withdraw what another turn of the chat
    proposed since user_moves_on. With the check in save_answer no action can
    outlive a newer message, whichever of the two is written first."""
    db = await chat_store.get_db()
    pending = [r for r in await _rows(db, conversation_id, user_key) if r["status"] == "pending"]
    if not pending:
        return
    async with chat_store.write_txn() as db:
        moved = [r for r in pending if await _move(db, r["id"], "pending", "withdrawn")]
    for r in moved:
        _note("withdrawn", r)


_NOT_RUN = {
    "rejected": "the user rejected it.",
    "expired": "the approval expired.",
    "withdrawn": "the user wrote something else instead.",
}


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 3] + "..."


def is_result_message(message: dict) -> bool:
    """Whether the server wrote this user message (_tell). No other user message
    has tool calls."""
    return message.get("role") == "user" and bool(message.get("tool_calls"))


def details_for_model(message: dict) -> str:
    """What the model reads after the stored text of a result message."""
    out = []
    for n, c in enumerate(message["tool_calls"], 1):
        status, result = c.get("action_status"), c.get("result") or {}
        error = shown(str(result.get("error") or ""))
        data = None
        if status == "done":
            what, data = "DONE. The server ran it once, as approved.", result
        elif status == "failed":
            what = f"FAILED: {_cut(error, 1000)}"
        elif status == "changed":
            what = ("NOT RUN: the target changed since the user was asked. It is now: "
                    f"{truncate_tool_result(result.get('now'), 4000)}. Propose again if it still makes sense.")
        elif status == "unknown":
            what = ("UNKNOWN: it may or may not have taken effect. Say so. Check with a reading "
                    "tool if there is one.")
        else:
            what = f"NOT RUN: {_NOT_RUN.get(status, 'it was not approved.')}"
        out.append(f'{n}. {c.get("name")} on "{shown(c.get("target") or "")}": {what}')
        out.append(f"Arguments: {_cut(canonical(c.get('arguments')), 2000)}")
        if data is not None:
            out.append("Result:\n" + outside_text.mark(truncate_tool_result(data, 4000)))
    out.append("Do not repeat a call that is DONE or UNKNOWN. Tell the user the outcome.")
    return "\n".join(out)


# --- showing the user -----------------------------------------------------------------

# Letters and marks that draw nothing, beside the categories below.
_BLANK = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0\U00016fe4\U0001d159") | {chr(c) for c in (
    *range(0x180b, 0x1810), *range(0xfe00, 0xfe10), *range(0xe0100, 0xe01f0))}


def shown(text: str, keep: str = "") -> str:
    """Text as the card shows it: characters that are invisible or turn the
    reading direction are spelled out, so what is approved is what is seen.
    Unassigned ones (Cn) too: some are reserved as invisible. And every space but
    the usual one, which would pass for it."""
    out = []
    for ch in text:
        if ch != " " and ch not in keep and (ch in _BLANK or unicodedata.category(ch) in (
                "Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp", "Zs")):
            units = ch.encode("utf-16-be", "surrogatepass").hex()
            out.extend(f"\\u{units[i:i + 4]}" for i in range(0, len(units), 4))
        else:
            out.append(ch)
    return "".join(out)


def _json_text(value: Any) -> str:
    return shown(json.dumps(value, ensure_ascii=False, indent=2), keep="\n")


def _value_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    return shown(value, keep="\n\t") if isinstance(value, str) else _json_text(value)


def view(row: dict) -> dict:
    """The Action of the API (BACKEND-API.md 4.11i). The server renders every
    value, so that a browser cannot round a number or hide a character."""
    preview = _loads(row["preview"])
    result = _loads(row["result"])
    return {
        **{k: row[k] for k in ("id", "message_id", "tool_call_id", "tool", "status")},
        "target": shown(preview["target"]),
        "old_text": _value_text(preview["old"]),
        "new_text": _value_text(preview["new"]),
        "arguments_text": _json_text(_loads(row["arguments"])),
        "result_text": None if result is None else _cut(_json_text(result), 4000),
        "error": None if row["error"] is None else shown(row["error"], keep="\n"),
        **{k: row[k] for k in ("created_at", "expires_at", "decided_at", "finished_at")},
    }


def view_list(rows: list[dict], *, busy: bool) -> dict:
    return {"actions": [view(r) for r in rows],
            "poll": busy or any(r["status"] == "running" for r in rows)}
