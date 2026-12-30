"""Shared documents (ADR 0014, slice D4): every path to a document is open to a reader of its
collection, to nobody else, and closed again at the next call however the right ended."""
import asyncio
import json
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import test_document_model_right as right
from document_testing import ANN, BEN, DA, DS, GHOST, chat_store, doc, withhold_ext
import document_testing as t
from test_document_access import EXPECTED, _opens

import accounts
import document_collections as DC
from mcp.tools import compute_agent, documents, sandbox

ADMIN, EVE = "u5", "u6"
ACCOUNTS = {}           # key: Account, as the auth service would say it
DOWN = [False]
ASKED: list = []
# What a reader does not get: the user's own list and the owner's rights.
OWNER_ONLY = {"manage", "list", "count"}


async def _fetch(key):
    ASKED.append(key)
    if DOWN[0]:
        raise accounts.Unavailable("down")
    return ACCOUNTS.get(key)


def account(key, *groups, admin=False, name=""):
    ACCOUNTS[key] = accounts.Account(key, name or f"Name of {key}", admin, frozenset(groups))


def forget():
    """As if accounts.KEEP_S had passed."""
    accounts._known.clear()


def run(body, runner=None):
    async def go(*a):
        ACCOUNTS.clear()
        ASKED.clear()
        DOWN[0] = False
        forget()
        accounts._asking.clear()
        account(ANN, "g1", "g2", name="Ann A.")
        account(BEN, "g1")
        account(GHOST)
        account(EVE, "g3")
        account(ADMIN, admin=True)
        if runner is None:
            await DA.backfill()
        with patch.object(accounts, "_fetch", _fetch):
            return await body(*a)
    return (runner or t.run)(go)


async def shared(*numbers, readers=(BEN,), user=ANN) -> str:
    """A collection of ``user`` with these documents."""
    col = (await DC.create(user, "Protocols"))["id"]
    for n in numbers:
        assert await DA.put_into(user, doc(n), col)
    if DC.EVERYONE in readers:      # an admin does that, for a collection that is shared already
        await DC.share(user, col, [GHOST])
        user = ADMIN
    if readers:
        await DC.share(user, col, readers)
    return col


async def refused(call, part=""):
    try:
        await call
    except DC.Refused as e:
        assert part in str(e), e
        return
    raise AssertionError("allowed")


async def nothing_open(user, *numbers):
    for n in numbers:
        got = await _opens(user, doc(n))
        assert not any(got.values()), (user, n, got)


async def all_open(user, text, image):
    a, b = await _opens(user, doc(text)), await _opens(user, doc(image))
    assert {k for k in a if not a[k] and not b[k]} == OWNER_ONLY, (a, b)
    assert not any(x[k] for x in (a, b) for k in OWNER_ONLY)


# --- every path ----------------------------------------------------------------------

def test_every_path_is_open_to_readers_and_to_nobody_else():
    for readers, others in (([BEN], (GHOST, EVE)), (["g1"], (GHOST, EVE)), ([DC.EVERYONE], ())):
        async def body():
            await shared(1, 2, readers=readers)
            for user in (BEN, GHOST, EVE):
                await (nothing_open if user in others else all_open)(user, 1, 2)
            got = await _opens(ADMIN, doc(1))
            assert got["manage"] and got["read"] is (not others), "an admin manages what is shared, and need not read it"
            await nothing_open(BEN, 4, 5)       # what is in no collection
            mine = await _opens(ANN, doc(1))
            assert mine["manage"] and mine["list"] and mine["count"] and mine["search"]
        run(body)


def test_every_way_to_end_a_right_closes_every_path_at_the_next_call():
    async def leave():
        account(BEN)
        forget()

    async def deleted_group():
        account(BEN, "g9")          # the slug was used again: another number
        forget()

    async def private(col):
        assert await DA.put_into(ANN, doc(1), (await DC.create(ANN, "x"))["id"])
        assert await DA.put_into(ANN, doc(2), (await DC.create(ANN, "y"))["id"])

    ways = {
        "no readers": lambda col: DC.share(ANN, col, []),
        "other readers": lambda col: DC.share(ANN, col, [GHOST]),
        "an admin ends it": lambda col: DC.share(ADMIN, col, []),
        "taken out": lambda col: asyncio.gather(DA.take_out(ANN, doc(1)), DA.take_out(ANN, doc(2))),
        "taken out by an admin": lambda col: asyncio.gather(DA.take_out(ADMIN, doc(1)), DA.take_out(ADMIN, doc(2))),
        "moved to a private one": private,
        "collection deleted": lambda col: DA.delete_collection(ANN, col),
        "document deleted": lambda col: asyncio.gather(DA.delete(ANN, doc(1)), DA.delete(ANN, doc(2))),
        "left the group": lambda col: leave(),
        "the group was made anew": lambda col: deleted_group(),
    }
    for name, end in ways.items():
        for index_works in (True, False):
            async def body():
                col = await shared(1, 2, readers=["g1"])
                await all_open(BEN, 1, 2)
                with patch.object(DA, "_file_points", DA._file_points if index_works else _broken):
                    await end(col)
                await nothing_open(BEN, 1, 2)
                own = await _opens(ANN, doc(1))
                assert own["search"] is own["read"] is own["list"] is (name != "document deleted"), (name, own)
            run(body)


def _broken(*a, **k):
    raise OSError("the index does not answer")


def test_nothing_changes_while_nothing_is_shared():
    async def body():
        with patch.object(DA, "query_points", wraps=DA.query_points) as asked:
            before = await t.snapshot()
        assert before == EXPECTED and not ASKED, "the auth service is not asked either"
        assert not [c for c in asked.call_args_list if "collection_id" in str(c)]
        await shared(1, 2, 5, readers=())       # private collections change nothing for anybody
        assert await t.snapshot() == EXPECTED and not ASKED
    run(body)


def test_the_auth_service_is_asked_only_for_groups_and_its_silence_is_no_right():
    async def body():
        await shared(1, 2, readers=["g1"])
        await shared(5, readers=[BEN])
        forget()
        DOWN[0] = True
        ASKED.clear()
        await nothing_open(BEN, 1, 2)
        assert sorted(ASKED) == [ANN, BEN], "one question each, for the name and the groups, not one per call"
        assert (await _opens(BEN, doc(5)))["read"] and (await _opens(BEN, doc(6)))["read"]
        DOWN[0] = False
        forget()
        await all_open(BEN, 1, 2)
    run(body)


# --- search and lists -----------------------------------------------------------------

def test_search_says_whose_document_it_is():
    async def body():
        await shared(1, readers=[BEN])
        for by_file in (False, True):
            hits = {h["document_id"]: h for h in (await DS.search_user_docs(t.QUERY, BEN, top_k=10, by_file=by_file))["results"]}
            assert (hits[doc(1)]["shared_by"], hits[doc(1)]["collection"]) == ("Ann A.", "Protocols")
            assert "project_id" not in hits[doc(1)], "the owner's project"
            assert "shared_by" not in hits[doc(6)] and doc(5) not in hits
        one = await DS.search_user_docs(t.QUERY, BEN, document_id=doc(1))
        assert [h["document_id"] for h in one["results"]] == [doc(1)]
        own = (await DS.search_user_docs(t.QUERY, ANN, top_k=10))["results"]
        assert own and not [h for h in own if "shared_by" in h]
        ACCOUNTS.pop(ANN)
        forget()
        hits = (await DS.search_user_docs(t.QUERY, BEN, document_id=doc(1)))["results"]
        assert hits[0]["shared_by"] == "another user"
    run(body)


def test_a_chat_or_project_has_only_own_documents():
    """Its id comes from the client that uploaded: Ben's file names Ann's project."""
    async def body():
        await shared(8, readers=[ANN], user=BEN)
        assert (await DS.search_user_docs(t.QUERY, ANN, top_k=10, document_id=doc(8)))["results"]
        for scope in ({"project_id": "p-ann", "project_fallback": False}, {"conversation_id": "c-ann"}):
            found = await DS.search_user_docs(t.QUERY, ANN, top_k=10, **scope)
            assert doc(8) not in [h["document_id"] for h in found["results"]], scope
        assert await DS.count_project_documents(ANN, "p-ann") == 1
        # What the search in a project falls back to is all of them.
        found = await DS.search_user_docs(t.QUERY, ANN, top_k=10, project_id="p-none")
        assert doc(8) in [h["document_id"] for h in found["results"]]
        try:
            DA.search_filter(ANN, project_id="p-ann", collections=["col_1"])
        except ValueError:
            return
        raise AssertionError("a filter over somebody else's project")
    run(body)


def test_a_point_that_names_a_collection_is_no_right():
    """Points can be old or wrong. One without a record belongs to whoever is on it."""
    async def body():
        col = await shared(1, readers=[BEN])
        from qdrant_client.http import models as qm
        DA.get_qdrant().set_payload(DA.WRITTEN[0].collection, {"collection_id": col}, points=qm.Filter(must=[]))
        async with chat_store.write_txn() as db:
            await db.execute("DELETE FROM documents WHERE id = ?", (doc(5),))
            await db.execute("UPDATE documents SET collection_id = ? WHERE id = ?", (col, doc(9)))    # Cara's
        for i in (5, 3, 9):
            assert not (await _opens(BEN, doc(i)))["search"], i
        assert (await _opens(BEN, doc(1)))["search"]
        assert not (await _opens(BEN, doc(9)))["read"], "in a collection of somebody else"
        await DA.backfill()
        assert {p["document_id"] for p in DA.scroll_points() if p.get("collection_id")} == {doc(1), doc(9)}
    run(body)


def test_what_the_model_is_told():
    async def body():
        await shared(1, 2, readers=[BEN, GHOST])
        with right.as_user(user=BEN):
            await DS.parsed(await DA.file_path(BEN, doc(1)))
            [hit] = (await documents.search_user_docs("kinetics", mode="exact"))["results"]
            assert (hit["document_id"], hit["shared_by"]) == (doc(1), "Ann A.")
            [hit] = (await documents.search_user_docs("kinetics", mode="exact", document_id=doc(1)))["results"]
            assert hit["shared_by"] == "Ann A."
            listed = await documents.list_documents()
            assert listed["total"] == len(EXPECTED[BEN]["list"]["all"]) and doc(1) not in [d["document_id"] for d in listed["documents"]]
            assert listed["shared_total"] == 2 and listed["shared_with_user"][0]["shared_by"] == "Ann A."
        with right.as_user(user=EVE):
            assert "shared_with_user" not in await documents.list_documents()
            assert not (await documents.search_user_docs("kinetics", mode="exact"))["results"]
        t.use_check()
        withhold_ext.WITHHELD.add(doc(1))
        with right.as_user(user=BEN):
            listed = {d["document_id"]: d for d in (await documents.list_documents())["shared_with_user"]}
            assert listed[doc(1)]["withheld"] and "withheld" not in listed[doc(2)]
            found = await documents.search_user_docs(t.QUERY)
            assert doc(1) not in [h["document_id"] for h in found["results"]]
            assert [d["document_id"] for d in found["withheld"]] == [doc(1)]
    run(body)


def test_a_check_is_told_the_owner():
    seen = []

    async def check(user, docs):
        seen.extend((user, d.id, d.owner_id) for d in docs)
        return {d.id: True for d in docs}

    async def body():
        await shared(1, readers=[BEN])
        t.extension_loader.document_checks[:] = [check]
        assert (await DA.for_model(BEN, [doc(1), doc(6)]))[doc(1)].status == "ok"
        assert sorted(seen) == [(BEN, doc(1), ANN), (BEN, doc(6), BEN)]
    run(body)


# --- who may change what ----------------------------------------------------------------

def test_who_may_share_with_whom():
    async def body():
        col = await shared(1, readers=())
        for user in (BEN, ADMIN, GHOST, "", None, "u77"):       # private: not even an admin sees that it is there
            for call in (DC.share(user, col, [BEN]), DC.rename(user, col, "x"), DA.delete_collection(user, col)):
                await refused(call, "no such collection")
        await refused(DC.share(ANN, col, [DC.EVERYONE]), "Only an admin")
        await refused(DC.share(ANN, col, ["g3"]), "groups you are in")
        for nobody in ("u77", "ben@example.org", "", "g0", "g", "Everybody", ANN):
            await refused(DC.share(ANN, col, [nobody]), "not found")
        await refused(DC.share(ANN, col, [5]), "not found")
        await refused(DC.share(ANN, col, [f"u{n}" for n in range(1000, 1300)]), "at most")
        assert (await DC.owned(ANN))[0]["readers"] == []
        assert (await DC.share(ANN, col, ["G1", BEN, BEN]))["readers"] == ["g1", BEN]
        await refused(DC.share(BEN, col, [BEN, GHOST]), "no such collection")       # a reader does not share on
        assert (await DC.share(ADMIN, col, ["g1", DC.EVERYONE]))["readers"] == [DC.EVERYONE, "g1"]
        # She left the group and is no admin: what is there stays, nothing new.
        account(ANN)
        forget()
        assert (await DC.share(ANN, col, ["g1", DC.EVERYONE, BEN]))["readers"] == [DC.EVERYONE, "g1", BEN]
        await DC.share(ANN, col, [BEN])
        await refused(DC.share(ANN, col, ["g1", BEN]), "groups you are in")
        for name in ("", "  ", None, "x" * 201):
            await refused(DC.rename(ANN, col, name), "name")
        await refused(DC.create("ann@example.org", "x"), "account")
    run(body)


def test_ending_a_right_works_without_the_auth_service():
    async def body():
        col = await shared(1, 2, readers=[BEN, GHOST])
        DOWN[0] = True
        forget()
        await refused(DC.share(ANN, col, [BEN, GHOST, "g1"]), "Nothing was changed")
        assert (await DC.share(ANN, col, [GHOST]))["readers"] == [GHOST]
        await nothing_open(BEN, 1, 2)
        await refused(DC.share(ADMIN, col, []), "no such collection")
        await DA.delete_collection(ANN, col)
        await nothing_open(GHOST, 1, 2)
    run(body)


def test_two_changes_at_once_bring_nobody_back():
    async def body():
        col = await shared(1, readers=[BEN])
        real = accounts._fetch

        async def slow(key):
            if key == EVE:
                await DC.share(ANN, col, [])        # meanwhile
            return await real(key)
        with patch.object(accounts, "_fetch", slow):
            await refused(DC.share(ANN, col, [BEN, EVE]), "same moment")
        assert (await DC.owned(ANN))[0]["readers"] == []
    run(body)


def test_a_deletion_by_an_older_version_ends_the_right_too():
    """Before schema 4 nobody took a deleted document out of its collection."""
    async def body():
        await shared(1, 2, readers=[BEN])
        async with chat_store.write_txn() as db:
            await db.execute("UPDATE documents SET deleted_at = '2026-12-31T00:00:00Z' WHERE id IN (?, ?)", (doc(1), doc(2)))
        await nothing_open(BEN, 1, 2)
        assert not await DA.shared_documents(BEN) and not await DA.may_manage(ADMIN, doc(1))
    run(body)


def test_only_own_documents_go_into_own_collections():
    async def body():
        col, bens = await shared(1), await shared(6, user=BEN, readers=[ANN])
        for user, n, to in ((BEN, 1, bens), (ANN, 6, col), (ANN, 1, bens), (BEN, 6, col), (ADMIN, 1, col),
                            (ANN, 12, col), (ANN, 99, col), (ANN, 1, "col_ffffffffffff"), (ANN, 1, None)):
            assert await DA.put_into(user, doc(n), to) is False, (user, n)
        assert not await DA.take_out(BEN, doc(1)) and not await DA.delete(BEN, doc(1)), "a reader"
        assert not await DA.take_out(ADMIN, doc(5)) and not await DA.delete(ADMIN, doc(5)), "a private one"
        await DA.delete_collection(ANN, col)
        assert await DA.put_into(ANN, doc(1), col) is False
        assert (await _opens(ANN, doc(1)))["read"]
    run(body)


def test_an_admin_deletes_a_shared_document_completely():
    async def body():
        await shared(1, readers=[BEN])
        assert await DA.delete(ADMIN, doc(1))
        assert not t.points_of(doc(1)) and not Path(t.stored(ANN, doc(1))).exists()
        await nothing_open(ANN, 1)
        await nothing_open(BEN, 1)
        [row] = await t.rows("SELECT * FROM documents WHERE id = ?", doc(1))
        assert (row["user_email"], row["filename"], row["collection_id"]) == (ANN, "", None) and row["deleted_at"]
    run(body)


# --- the index ----------------------------------------------------------------------------

def test_every_index_and_every_new_point_knows_the_collection():
    async def body():
        old, new = DA.WRITTEN[0], DA.doc_index.INDEXES["granite-107m"]
        with patch.object(DA, "WRITTEN", (old, new)):
            DA.ensure_collection()
            col = await shared(1, readers=[BEN])

            def on_points():
                return {i.collection: {p.get("collection_id") for p in DA.scroll_points(index=i)
                                       if p["document_id"] == doc(1)} for i in (old, new)}
            assert on_points() == {old.collection: {col}, new.collection: set()}
            # Written again, by OCR or a new index: the points come without it.
            for index in (old, new):
                assert await DS._embed_chunks([DS.Passage("zebra enzyme read again")], ANN, doc(1), "a.txt", "t",
                                              index=index)
            assert on_points() == {old.collection: {col}, new.collection: {col}}
            with patch.object(DA, "_file_points", _broken):
                assert await DA.take_out(ANN, doc(1))
            assert on_points()[old.collection] == {col}, "the index did not answer"
            assert (await DA.backfill())["collections_corrected"] == 1
            assert on_points()[old.collection] == {None}
            with patch.object(DA, "_file_points", _broken):
                assert await DA.put_into(ANN, doc(1), col)
            assert not (await _opens(BEN, doc(1)))["search"] and (await _opens(BEN, doc(1)))["read"]
            await DA.backfill()
            assert (await _opens(BEN, doc(1)))["search"]
            assert "collections_corrected" not in await DA.backfill()
    run(body)


def test_a_version_3_database_is_upgraded():
    async def body():
        db = await chat_store.get_db()
        columns = "id, user_email, filename, conversation_id, project_id, created_at, updated_at, deleted_at"
        for step in (f"CREATE TABLE kept AS SELECT {columns} FROM documents", "DROP TABLE documents",
                     "CREATE TABLE documents (id TEXT PRIMARY KEY, user_email TEXT NOT NULL, filename TEXT NOT NULL, "
                     "conversation_id TEXT, project_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
                     "deleted_at TEXT)", f"INSERT INTO documents SELECT {columns} FROM kept", "DROP TABLE kept",
                     "DROP TABLE collections", "PRAGMA user_version = 3"):
            await db.execute(step)
        await db.commit()
        await chat_store.close_db()
        await chat_store.init_db()
        assert await t.snapshot() == EXPECTED
        await shared(1, 2)
        await all_open(BEN, 1, 2)
    run(body)


# --- copies in the sandbox ------------------------------------------------------------------

def test_code_does_not_find_a_copy_after_the_right_ended():
    async def body(box):
        t.use_check(False)
        await sandbox.put_input("c1", "mine.csv", right.FILES[26][1], document_id=doc(26))
        with right.as_user("c1", BEN):
            assert await sandbox.drop_withheld_inputs("c1") == {} and not [r for r in box.requests if r[0] == "GET"]
            assert "no uploaded document" in (await right.bring(doc(25)))["error"]
        box.inputs.clear()
        col = await shared(25, 26, readers=[BEN])
        with right.as_user("c1", BEN), tempfile.TemporaryDirectory() as tmp, \
             patch.object(compute_agent, "EXTRACT_DIR", tmp):
            Path(tmp, "rows.json").write_text(json.dumps({"rows": [], "provenance": {"document_id": doc(25)}}))
            assert right.SECRET in (await right.bring("secret.csv"))["stdout"], "by its name too"
            box.inputs["pasted.csv"] = (None, b"1")
            assert await sandbox.drop_withheld_inputs("c1") == {}
            assert not await compute_agent._handle_withheld("rows")
            await DC.share(ANN, col, [])
            assert await compute_agent._handle_withheld("rows")
            out = await sandbox.run_python("print(1)")
            assert right.SECRET not in out["stdout"] and "inputs/secret.csv" in out["inputs_note"]
            assert list(box.inputs) == ["pasted.csv"]
        # The owner's own copies stay.
        with right.as_user("c2", ANN):
            assert right.SECRET in (await right.bring(doc(25)))["stdout"]
            assert await sandbox.drop_withheld_inputs("c2") == {}
    run(body, lambda go: right.run(go, check=False))


# --- the auth service's answer ---------------------------------------------------------------

@contextmanager
def auth_says(status, body):
    import httpx
    real, seen = httpx.AsyncClient, []

    def answer(request):
        seen.append(request)
        return httpx.Response(status, json=body)
    with patch.object(httpx, "AsyncClient", lambda *a, **k: real(transport=httpx.MockTransport(answer))), \
         patch.object(accounts.metrics_proxy, "_AUTH_CHECK_ROLE_URL", "http://auth/check"), \
         patch.object(accounts.metrics_proxy, "_KB_GATE_TOKEN", "tok"):
        yield seen


def test_the_answer_of_the_auth_service():
    async def ask(status, body, key="u2"):
        forget()
        with auth_says(status, body) as seen:
            got = await asyncio.gather(*(accounts.known(key) for _ in range(5)))
        assert len(set(got)) == 1 and len(seen) <= 1, "five at once ask once"
        return got[0]

    async def body():
        full = {"user": "u2", "name": "Ben", "role": "user", "groups": [
            {"key": "g1"}, {"key": "g12"}, {"key": "everyone"}, {"key": "u1"}, {"key": 3}, "g4", {}]}
        assert await ask(200, full) == accounts.Account("u2", "Ben", False, frozenset({"g1", "g12"}))
        assert (await ask(200, {**full, "role": "admin"})).admin
        assert (await ask(200, {"user": "u2", "role": "user", "group": "lab"})).groups == frozenset(), "an older auth"
        for status, answer in ((404, {}), (500, full), (401, full), (200, {**full, "user": "u3"}), (200, [])):
            assert await ask(status, answer) is None, (status, answer)
        assert await ask(200, full, "ben@example.org") is None
        forget()
        with patch.object(accounts.metrics_proxy, "_KB_GATE_TOKEN", ""):
            assert await accounts.known("u2") is None
    asyncio.run(body())


if __name__ == "__main__":
    sys.exit(t.main(globals()))
