"""The routes for sharing (collection_routes.py). Who may what is tested in
test_document_sharing.py; here: that the routes ask, and what they tell."""
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MUNIN_GATEWAY_TOKEN", "")

import test_document_sharing as s  # noqa: E402
from document_testing import ANN, BEN, DA, GHOST, chat_store, doc  # noqa: E402
import document_testing as t  # noqa: E402
from test_document_sharing import ADMIN, EVE  # noqa: E402

import httpx  # noqa: E402

import accounts  # noqa: E402
import collection_routes as R  # noqa: E402
import document_collections as DC  # noqa: E402
import main  # noqa: E402

ADDRESSES = {"ben@lab.example": BEN, "ann@lab.example": ANN}
NO = "doc_ffffffffffff"


class Client:
    def __init__(self, http):
        self.http = http

    async def __call__(self, user, method, path, json=None, status=200, **headers):
        r = await self.http.request(method, "/api" + path, json=json, headers={
            "X-Munin-User": user, "X-Munin-Auth-Source": "browser", **headers})
        assert r.status_code == status, (method, path, r.status_code, r.text)
        return r.json() if r.headers["content-type"].startswith("application/json") else r


@asynccontextmanager
async def _client():
    async def find(address):
        if s.DOWN[0]:
            raise accounts.Unavailable("down")
        return s.ACCOUNTS.get(ADDRESSES.get(address.strip().lower()))
    R._finds.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as http:
        with patch.object(accounts, "find", find):
            yield Client(http)


def run(body):
    async def go():
        s.ACCOUNTS[ANN] = accounts.Account(ANN, "Ann A.", False, frozenset({"g1", "g2"}), {"g1": "Lipids", "g2": "Optics"})
        async with _client() as call:
            await body(call)
    s.run(go)


def test_from_a_new_collection_to_an_opened_file_and_back():
    async def body(call):
        assert await call(ANN, "GET", "/collections") == {
            "collections": [], "can_share": True, "can_share_with_everyone": False,
            "groups": [{"key": "g1", "name": "Lipids"}, {"key": "g2", "name": "Optics"}]}
        col = await call(ANN, "POST", "/collections", {"name": "  Lab   protocols "})
        assert col == {"id": col["id"], "name": "Lab protocols", "documents": 0, "readers": []}
        at = f"/collections/{col['id']}"
        await call(ANN, "PUT", f"/documents/{doc(1)}/collection", {"collection_id": col["id"]})
        await call(BEN, "GET", f"/documents/{doc(1)}/file", status=404)

        found = await call(ANN, "POST", "/collections/people", {"email": " Ben@Lab.example"})
        assert found == {"key": BEN, "name": f"Name of {BEN}"}
        got = await call(ANN, "PATCH", at, {"add": [BEN, "g2"], "name": "Protocols"})
        assert got == {"id": col["id"], "name": "Protocols", "documents": 1, "readers": [
            {"key": "g2", "kind": "group", "name": "Optics"}, {"key": BEN, "kind": "person", "name": f"Name of {BEN}"}]}
        mine = {d["document_id"]: d.get("collection_id") for d in (await call(ANN, "GET", "/documents"))["documents"]}
        assert mine[doc(1)] == col["id"] and mine[doc(2)] is None

        [seen] = (await call(BEN, "GET", "/documents/shared"))["documents"]
        assert (seen["document_id"], seen["owner"], seen["collection"]) == (doc(1), "Ann A.", "Protocols")
        assert set(seen) == {"document_id", "filename", "upload_time", "owner", "collection"}, "no key, chat or project"
        file = await call(BEN, "GET", f"/documents/{doc(1)}/file")
        assert file.content == Path(await DA.file_path(ANN, doc(1))).read_bytes()
        assert file.headers["content-disposition"].startswith("attachment") and "sandbox" in file.headers["content-security-policy"]
        assert file.headers["x-content-type-options"] == "nosniff" and "no-store" in file.headers["cache-control"]

        got = await call(ANN, "PATCH", at, {"remove": [BEN]})
        assert [r["key"] for r in got["readers"]] == ["g2"]
        await call(BEN, "GET", f"/documents/{doc(1)}/file", status=404)
        assert (await call(BEN, "GET", "/documents/shared"))["documents"] == []
        await call(ANN, "PUT", f"/documents/{doc(1)}/collection", {"collection_id": None})
        await call(ANN, "DELETE", at)
        assert (await call(ANN, "GET", "/collections"))["collections"] == []
        await call(ANN, "GET", f"/documents/{doc(1)}/file")
    run(body)


def test_somebody_else_gets_the_answer_for_something_that_does_not_exist():
    async def body(call):
        col = await s.shared(1, readers=[BEN])
        private = await s.shared(2, readers=[])
        for user in (BEN, EVE, GHOST):
            for method, path, json in (
                    ("PATCH", "/collections/{}", {"name": "mine"}), ("PATCH", "/collections/{}", {"add": [user]}),
                    ("DELETE", "/collections/{}", None)):
                answers = [await call(user, method, path.format(i), json, 404) for i in (col, private, "col_000000000000", "x")]
                assert all(a == answers[0] for a in answers)
            for i in (doc(1), doc(2), NO):
                await call(user, "PUT", f"/documents/{i}/collection", {"collection_id": None}, 404)
                await call(user, "PUT", f"/documents/{i}/collection", {"collection_id": col}, 404)
        for user in (EVE, GHOST):
            assert await call(user, "GET", f"/documents/{doc(1)}/file", status=404) == \
                await call(user, "GET", f"/documents/{NO}/file", status=404)
        assert (await DC.manageable(ANN, col))["readers"] == [BEN]
        # An admin sees and ends what is shared, not what is private.
        seen = await call(ADMIN, "GET", "/collections")
        assert [(c["id"], c["owner"]) for c in seen["others"]] == [(col, "Ann A.")]
        assert seen["can_share_with_everyone"] and "others" not in await call(BEN, "GET", "/collections")
        await call(ADMIN, "GET", f"/documents/{doc(1)}/file", status=404)
        await call(ADMIN, "DELETE", f"/collections/{private}", status=404)
        got = await call(ADMIN, "PATCH", f"/collections/{col}", {"remove": [BEN]})
        assert got["readers"] == []
    run(body)


def test_refusals_say_why():
    async def body(call):
        col = await s.shared(1, readers=[])
        for json, text in (({"add": [DC.EVERYONE]}, "Only an admin"), ({"add": ["g3"]}, "groups you are in"),
                           ({"add": ["u77"]}, "not found"), ({"add": BEN}, "lists"), ({"name": " "}, "name"),
                           ({"remove": [1]}, "lists")):
            got = await call(ANN, "PATCH", f"/collections/{col}", json, 400)
            assert text in got["detail"]["error"]["message"], got
        await call(ANN, "POST", "/collections", {"name": None}, 400)
        await call(ANN, "POST", "/collections", ["x"], 400)
        await call(ANN, "PUT", f"/documents/{doc(1)}/collection", {}, 400)
        for address, status in (("nobody@lab.example", 404), ("ann@lab.example", 400), ("ben", 400), (None, 400)):
            await call(ANN, "POST", "/collections/people", {"email": address}, status)
        s.DOWN[0] = True
        s.forget()
        await call(ANN, "POST", "/collections/people", {"email": "ben@lab.example"}, 503)
        assert not (await call(ANN, "GET", "/collections"))["can_share"]
    run(body)


def test_an_api_key_reads_but_changes_nothing():
    async def body(call):
        col, key = await s.shared(1, readers=[BEN]), {"X-Munin-Auth-Source": "api_key"}
        for method, path, json in (
                ("POST", "/collections", {"name": "x"}), ("PATCH", f"/collections/{col}", {"add": ["g1"]}),
                ("DELETE", f"/collections/{col}", None), ("POST", "/collections/people", {"email": "ben@lab.example"}),
                ("PUT", f"/documents/{doc(2)}/collection", {"collection_id": col})):
            await call(ANN, method, path, json, 403, **key)
        assert (await call(BEN, "GET", "/documents/shared", **key))["documents"]
        await call(BEN, "GET", f"/documents/{doc(1)}/file", **key)
    run(body)


def test_addresses_cannot_be_tried_one_after_the_other():
    async def body(call):
        for _ in range(R.FINDS):
            await call(ANN, "POST", "/collections/people", {"email": "nobody@lab.example"}, 404)
        await call(ANN, "POST", "/collections/people", {"email": "ben@lab.example"}, 429)
        await call(BEN, "POST", "/collections/people", {"email": "ann@lab.example"})
        # Without an account of one's own nothing is found.
        await call("someone@else.example", "POST", "/collections/people", {"email": "ben@lab.example"}, 404)
    run(body)


def test_what_auth_answers():
    import asyncio

    async def ask(who, status, answer, find=False):
        class Http(httpx.AsyncClient):
            def __init__(self, **k):
                super().__init__(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=answer)))
        with patch.object(accounts.httpx, "AsyncClient", Http), \
             patch.object(accounts.metrics_proxy, "_AUTH_CHECK_ROLE_URL", "http://auth"), \
             patch.object(accounts.metrics_proxy, "_KB_GATE_TOKEN", "t"):
            try:
                return await (accounts.find(who) if find else accounts.lookup(who, fresh=True))
            except accounts.Unavailable:
                return "unavailable"
    ok = {"user": BEN, "name": "Ben", "role": "user", "groups": [{"key": "g1", "slug": "lip", "name": "Lipids"}, {"key": "x"}, 1]}

    async def body():
        got = await ask("ben@lab.example", 200, ok, find=True)
        assert (got.key, got.name, got.groups, got.group_names) == (BEN, "Ben", {"g1"}, {"g1": "Lipids"})
        assert await ask(BEN, 200, ok) == got and await ask(ANN, 200, ok) == "unavailable"
        for find in (True, False):
            assert await ask(BEN, 404, {}, find) is None
            assert await ask(BEN, 500, {}, find) == "unavailable" == await ask(BEN, 200, {"name": "?"}, find)
    asyncio.run(body())


if __name__ == "__main__":
    sys.exit(t.main(globals()))
