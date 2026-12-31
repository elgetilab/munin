"""HTTP routes for sharing documents (ADR 0014, slice D5): collections, who reads them, and
the documents of others.

The rules are in document_collections.py and document_access.py; nothing is decided here. A
refusal is 400 with a text for the user. What the caller may not know about is 404, as if it
did not exist.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Iterable, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

import accounts
import document_access
import document_collections as collections
from user_key import request_user_key

router = APIRouter(prefix="/api", tags=["sharing"])

# Who asks for one address after the other could find out who has an account.
FINDS, FINDS_PER_S = 60, 600.0
_finds: dict[str, deque] = {}


def _error(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": {"message": message}})


def _user(request: Request) -> str:
    key = request_user_key(request.headers)
    if not key:
        raise _error(401, "Missing X-Munin-User header")
    return key


def _person(request: Request) -> str:
    """For every change: a signed-in browser, not an API key. The key can be in the hands of a
    program that reads other people's text, and that text must not be able to share files."""
    user = _user(request)
    if request.headers.get("X-Munin-Auth-Source") != "browser":
        raise _error(403, "Sharing can only be changed in the browser.")
    return user


async def _body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise _error(400, "The request needs a JSON object.")
    return body


@asynccontextmanager
async def _refusals():
    try:
        yield
    except collections.NotFound as e:
        raise _error(404, str(e)) from None
    except collections.Refused as e:
        raise _error(400, str(e)) from None


async def _views(rows: Iterable[dict], viewer: str, account: Optional[accounts.Account]) -> list[dict]:
    """Collections with names in place of keys, for someone who may change them."""
    rows = list(rows)
    people = {r for c in rows for r in c["readers"] if accounts.USER_KEY.fullmatch(r)}
    people |= {c["user_email"] for c in rows if c["user_email"] != viewer}
    order = sorted(people)
    known = dict(zip(order, await asyncio.gather(*(accounts.known(p) for p in order))))
    counts = await document_access.count_in_collections(c["id"] for c in rows)

    def reader(key: str) -> dict:
        if key == collections.EVERYONE:
            return {"key": key, "kind": "everyone", "name": "Everyone"}
        if accounts.GROUP_KEY.fullmatch(key):
            name = account.group_names.get(key) if account else None
            return {"key": key, "kind": "group", "name": name or "A group you are not in"}
        return {"key": key, "kind": "person", "name": _name(known.get(key))}

    return [{"id": c["id"], "name": c["name"], "documents": counts.get(c["id"], 0),
             "readers": [reader(r) for r in c["readers"]],
             **({} if c["user_email"] == viewer else {"owner": _name(known.get(c["user_email"]))})}
            for c in rows]


def _group_order(group: tuple[str, str]) -> tuple[int, str, str]:
    """(key, name). g2 before g10. The ids of a host say nothing to people: by name."""
    key, name = group
    return (int(key[1:]), "", "") if key[1:].isdigit() else (0, name.casefold(), key)


def _name(account: Optional[accounts.Account]) -> str:
    return account.name if account and account.name else "Unknown person"


async def _one(user: str, row: dict) -> dict:
    return (await _views([row], user, await accounts.known(user)))[0]


@router.get("/collections")
async def list_collections(request: Request) -> dict:
    """The caller's collections, and with whom they may share. ``others``, for an admin: what
    other people share."""
    user = _user(request)
    account = await accounts.known(user)
    out = {
        "collections": await _views(await collections.owned(user), user, account),
        # False too while the auth service does not answer: then nobody can be added.
        "can_share": account is not None,
        "can_share_with_everyone": bool(account and account.admin),
        "groups": [{"key": k, "name": n} for k, n in sorted(
            ((k, account.group_names.get(k) or k) for k in account.groups), key=_group_order)] if account else [],
    }
    if account and account.admin:
        out["others"] = await _views(await collections.shared_by_others(user), user, account)
    return out


@router.post("/collections")
async def create_collection(request: Request) -> dict:
    user, body = _person(request), await _body(request)
    async with _refusals():
        return await _one(user, await collections.create(user, body.get("name")))


@router.post("/collections/people")
async def find_person(request: Request) -> dict:
    """The account with exactly this address. The address is in the body, so that it is in no
    access log here."""
    user, body = _person(request), await _body(request)
    address = body.get("email")
    if not isinstance(address, str) or not re.fullmatch(r"[^\s@]+@[^\s@]+", address.strip()):
        raise _error(400, "Enter the full e-mail address.")
    now, asked = time.monotonic(), _finds.setdefault(user, deque())
    while asked and now - asked[0] > FINDS_PER_S:
        asked.popleft()
    if len(asked) >= FINDS:
        raise _error(429, "That were many addresses. Try again in a few minutes.")
    asked.append(now)
    try:
        # Only for people with an account themselves.
        me, found = await accounts.lookup(user), await accounts.find(address)
    except accounts.Unavailable:
        raise _error(503, "The accounts could not be checked right now. Try again.") from None
    if me is None or found is None:
        raise _error(404, "Nobody here signs in with this address.")
    if found.key == me.key:
        raise _error(400, "This is your own address.")
    return {"key": found.key, "name": _name(found)}


@router.patch("/collections/{collection_id}")
async def change_collection(collection_id: str, request: Request) -> dict:
    """``name``, or readers to ``add`` and ``remove``. Not the whole list: an old page would
    bring back a reader that somebody took away."""
    user, body = _person(request), await _body(request)
    add, remove = body.get("add", []), body.get("remove", [])
    if not all(isinstance(x, list) and all(isinstance(r, str) for r in x) for x in (add, remove)):
        raise _error(400, "add and remove are lists of readers.")
    async with _refusals():
        row = await collections.manageable(user, collection_id)
        if "name" in body:
            row = await collections.rename(user, collection_id, body["name"])
        if add or remove:
            row = await collections.share(user, collection_id, (set(row["readers"]) - set(remove)) | set(add))
        return await _one(user, row)


@router.delete("/collections/{collection_id}")
async def delete_collection(collection_id: str, request: Request) -> dict:
    """Its documents stay, and are private again."""
    async with _refusals():
        await document_access.delete_collection(_person(request), collection_id)
    return {"deleted": True}


@router.put("/documents/{document_id}/collection")
async def file_document(document_id: str, request: Request) -> dict:
    """Put a document into a collection, or with ``null`` out of it."""
    user, body = _person(request), await _body(request)
    if "collection_id" not in body:
        raise _error(400, "collection_id is required.")
    target = body["collection_id"]
    done = await (document_access.take_out(user, document_id) if target is None
                  else document_access.put_into(user, document_id, target))
    if not done:
        raise _error(404, "Document or collection not found")
    return {"document_id": document_id, "collection_id": target}


@router.get("/documents/shared")
async def list_shared(request: Request) -> dict:
    """What others share with the caller."""
    user = _user(request)
    docs = await document_access.shared_documents(user)
    whose = await document_access.shared_from(user, docs)
    return {"documents": [
        {"document_id": i, "filename": d["filename"], "upload_time": d["created_at"],
         "owner": whose[i].owner, "collection": whose[i].collection} for i, d in docs.items() if i in whose]}


@router.get("/documents/{document_id}/file")
async def open_document(document_id: str, request: Request) -> FileResponse:
    """The file, for its owner and for readers. Always as a download: what somebody else
    uploaded must not run as a page of this site."""
    path = await document_access.file_path(_user(request), document_id)
    if path is None or not os.path.isfile(path):
        raise _error(404, "Document not found")
    return FileResponse(path, media_type="application/octet-stream", filename=os.path.basename(path),
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "sandbox; default-src 'none'"})
