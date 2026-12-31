"""Collections of uploaded documents, and who may read them (ADR 0014).

A collection belongs to one user and holds only that user's documents. Its readers are
accounts ("u12"), groups ("g3") or "everyone". No readers: private, as every document is that
is in no collection. Which documents are in it is in the ``documents`` table, so
document_access.py puts them in and takes them out, and is the only one to decide on a document.

The routes are in collection_routes.py. own_model.py keeps the text of shared documents from hosted
models and from the weekly review.

``readable`` is asked at every call, so a right that was taken away is gone at the next one.
Only a changed group membership can take accounts.KEEP_S.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Iterable, Optional

import accounts
import chat_store

EVERYONE = "everyone"
MAX_READERS = 200
MAX_NAME = 200
_ID = re.compile(r"col_[0-9a-f]{12}")


class Refused(Exception):
    """The change is not allowed. The text is for the user."""


class NotFound(Refused):
    """No such collection, or not one this user may change. The same for both."""

    def __init__(self) -> None:
        super().__init__("There is no such collection.")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _norm(user: str) -> str:
    return user.strip().lower()


def _view(row) -> dict:
    out = dict(row)
    try:
        readers = json.loads(out["readers"])
    except ValueError:
        readers = []
    out["readers"] = [r for r in readers if isinstance(r, str)] if isinstance(readers, list) else []
    return out


async def _all(where: str, *params) -> list[dict]:
    cur = await (await chat_store.get_db()).execute(
        f"SELECT * FROM collections WHERE {where} ORDER BY created_at, id", params)
    return [_view(r) for r in await cur.fetchall()]


async def ever_used() -> bool:
    """Whether there is or was a collection. Without one no document was ever shared."""
    cur = await (await chat_store.get_db()).execute("SELECT 1 FROM collections LIMIT 1")
    return await cur.fetchone() is not None


async def owned(user: str) -> list[dict]:
    return await _all("deleted_at IS NULL AND user_email = ?", _norm(user))


async def shared_by_others(user: str) -> list[dict]:
    """What other people share, for an admin. Who asks for it is checked by the caller."""
    return await _all("deleted_at IS NULL AND user_email != ? AND readers != '[]'", _norm(user))


async def readable(user: Optional[str]) -> dict[str, dict]:
    """``{id: collection}`` of other users' collections that this user may read."""
    if not user:
        return {}
    me = _norm(user)
    rows = await _all("deleted_at IS NULL AND user_email != ? AND readers != '[]'", me)
    mine = {me, EVERYONE}
    if any(accounts.GROUP_KEY.fullmatch(r) for c in rows if not mine & set(c["readers"]) for r in c["readers"]):
        if account := await accounts.known(me):
            mine |= account.groups
    return {c["id"]: c for c in rows if mine & set(c["readers"])}


async def manageable(user: Optional[str], collection_id: object) -> dict:
    """The collection, if this user may change it: its owner, and an admin if it is shared.
    A private one of somebody else is no more an admin's than any private document."""
    if user and isinstance(collection_id, str) and _ID.fullmatch(collection_id):
        for row in await _all("deleted_at IS NULL AND id = ?", collection_id):
            if row["user_email"] == _norm(user):
                return row
            if row["readers"] and (account := await accounts.known(user)) and account.admin:
                return row
    raise NotFound()


def _name(name: object) -> str:
    text = " ".join(name.split()) if isinstance(name, str) else ""
    if not text or len(text) > MAX_NAME:
        raise Refused(f"A collection needs a name of 1 to {MAX_NAME} characters.")
    return text


async def create(user: str, name: str) -> dict:
    """A new collection, private at first."""
    if not accounts.USER_KEY.fullmatch(_norm(user)):
        # An address can be given to somebody else, an account number cannot.
        raise Refused("Collections need an account of this installation's sign-in service.")
    now, new = _now(), f"col_{uuid.uuid4().hex[:12]}"
    async with chat_store.write_txn() as db:
        await db.execute("INSERT INTO collections (id, user_email, name, readers, created_at, updated_at) "
                         "VALUES (?,?,?,'[]',?,?)", (new, _norm(user), _name(name), now, now))
    return await manageable(user, new)


async def rename(user: str, collection_id: str, name: str) -> dict:
    row = await manageable(user, collection_id)
    async with chat_store.write_txn() as db:
        await db.execute("UPDATE collections SET name = ?, updated_at = ? WHERE id = ? AND deleted_at IS NULL",
                         (_name(name), _now(), row["id"]))
    return await manageable(user, collection_id)


async def _check_new(user: str, owner: str, new: set[str]) -> None:
    """Whether ``user`` may add these readers."""
    try:
        account = await accounts.lookup(user, fresh=True)
        if account is None:
            raise Refused("Sharing needs an account of this installation's sign-in service.")
        for reader in sorted(new):
            if reader == EVERYONE:
                if not account.admin:
                    raise Refused("Only an admin can share with everyone.")
            elif accounts.GROUP_KEY.fullmatch(reader):
                if reader not in account.groups:
                    raise Refused("You can share only with groups you are in.")
            elif not accounts.USER_KEY.fullmatch(reader) or reader == owner or not await accounts.lookup(reader):
                raise Refused("One of the people to share with was not found.")
    except accounts.Unavailable:
        raise Refused("It could not be checked who you may share with. Nothing was changed. Try again.") from None


async def share(user: str, collection_id: str, readers: Iterable[str]) -> dict:
    """Set the readers. Taking some away never needs the auth service, so it works for the
    owner when that is down. A reader who is there already is not questioned again."""
    row = await manageable(user, collection_id)
    readers = list(readers)
    if not all(isinstance(r, str) for r in readers):
        raise Refused("One of the people to share with was not found.")
    wanted = {_norm(r) for r in readers}
    if len(wanted) > MAX_READERS:
        raise Refused(f"A collection can have at most {MAX_READERS} readers. Use a group.")
    if new := wanted - set(row["readers"]):
        await _check_new(user, row["user_email"], new)
    async with chat_store.write_txn() as db:
        # Only over what was just looked at: else a reader that somebody took away comes back.
        cur = await db.execute(
            "UPDATE collections SET readers = ?, updated_at = ? WHERE id = ? AND deleted_at IS NULL AND readers = ?",
            (json.dumps(sorted(wanted)), _now(), row["id"], json.dumps(row["readers"])))
        if not cur.rowcount:
            raise Refused("Somebody changed this collection at the same moment. Look at it and try again.")
    return {**row, "readers": sorted(wanted)}
