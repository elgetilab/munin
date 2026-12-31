"""Users of a host application (embedded mode, ADR 0016): keys "h-..." and "hg-...", which
the gateway answers for in munin-auth's form. And that nothing changes for munin-auth's own.

The directory here is a real HTTP server on a free port, so that the address, the token and
the query are what is really sent."""
import asyncio
import copy
import json
import os
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

os.environ["MUNIN_GATEWAY_TOKEN"] = "gateway-secret"     # before main builds its middleware

import document_testing as t
from document_testing import DA, DS

import httpx  # noqa: E402

import accounts  # noqa: E402
import collection_routes  # noqa: E402
import document_collections as DC  # noqa: E402
import jobs_client  # noqa: E402
import main  # noqa: E402
import metrics_proxy  # noqa: E402
import safeguard  # noqa: E402
import voice_routes  # noqa: E402
from user_key import GROUP_KEY, USER_KEY, role_subject  # noqa: E402

TOKEN = "kb-gate-secret"
MAYA, OMAR, LENA, BOSS = "h-maya", "h-omar..k", "h-lena_2", "h-0boss"


def person(key, name, *groups, email=None, role="user", aliases=()):
    return {"user": key, "email": email, "name": name, "role": role, "group": groups[0][1] if groups else None,
            "groups": [{"key": k, "name": n, "slug": k} for k, n in groups], "allowed_kb_contribution": False,
            "aliases": aliases}


OPTICS, LIPIDS = ("hg-optics.1", "光学グループ"), ("hg-lipids", "Группа липидов")
HOST = [person(MAYA, "Μαία Ωmega", OPTICS, LIPIDS, email="maya@host.example"),
        person(OMAR, "عمر الخطيب", OPTICS),                      # no address
        person(LENA, "Лена", email="shared@host.example"),
        person("h-zoe", "Zoë", email="shared@host.example"),
        person(BOSS, "Boss", role="admin")]                       # an admin without one
MUNIN = [person("u1", "Root", role="admin", email="root@lab.example", aliases=("root@old.example",)),
         person("u12", "Ann", ("g10", "Ten"), ("g2", "Two"), email="ann@lab.example")]


class Directory(ThreadingHTTPServer):
    def __init__(self, people):
        self.people, self.asked, self.down = {p["user"]: p for p in copy.deepcopy(people)}, [], False
        super().__init__(("127.0.0.1", 0), Handler)

    def find(self, who):
        found = [p for p in self.people.values() if who in (p["user"], p["email"], *p["aliases"])]
        return found[0] if len(found) == 1 else None    # an address of two people finds nobody


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url, d = urlsplit(self.path), self.server
        who = (parse_qs(url.query).get("email") or [""])[0]
        d.asked.append(who)
        found = d.find(who)
        if d.down:
            status, body = 503, {"error": "down"}
        elif self.headers.get("Authorization") != f"Bearer {TOKEN}":
            status, body = 401, {"error": "unauthorized"}
        elif url.path != "/host/check-role" or not found:
            status, body = 404, {"email": who, "role": None, "group": None, "allowed_kb_contribution": False}
        else:
            status, body = 200, {k: v for k, v in found.items() if k != "aliases"}
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def forget():
    accounts._known.clear()
    metrics_proxy._reset_cache_for_tests()


@contextmanager
def directory(people=HOST):
    d = Directory(people)
    threading.Thread(target=d.serve_forever, daemon=True).start()
    forget()
    try:
        with patch.object(metrics_proxy, "_AUTH_CHECK_ROLE_URL", f"http://127.0.0.1:{d.server_port}/host/check-role"), \
             patch.object(metrics_proxy, "_KB_GATE_TOKEN", TOKEN), \
             patch.dict(os.environ, {"JOBS_ENABLED": "admin", "MUNIN_JOBS_SOCKET": "/nonexistent/broker.sock"}), \
             patch.object(safeguard, "mode", lambda: "enforce"):
            yield d
    finally:
        d.shutdown()
        d.server_close()
        forget()


def head(user=None, email=None):
    return {"X-Munin-Gateway-Token": "gateway-secret", "X-Munin-Auth-Source": "browser",
            **({"X-Munin-User": user} if user else {}), **({"X-Munin-Email": email} if email else {})}


async def ask(method, path, headers, status=None, **kw):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as c:
        r = await c.request(method, path, headers=headers, **kw)
    assert status is None or r.status_code == status, (method, path, r.status_code, r.text)
    return r


class Req:
    def __init__(self, headers):
        self.headers = httpx.Headers(headers)


async def admin_everywhere(headers) -> dict:
    """What each of the four places that check for an admin says."""
    panel = (await ask("POST", "/api/admin/metrics/query", headers, json={})).status_code
    jobs = (await ask("GET", "/api/jobs/options", headers)).status_code
    return {"panel": {400: True, 403: False}.get(panel, panel),     # 400: past the check, no query
            "jobs": {503: True, 403: False}.get(jobs, jobs),        # 503: past the check, no broker
            "voice": await voice_routes._is_admin(Req(headers)),
            "safeguard": await safeguard.policy_for(Req(headers)) == safeguard.LOG_ONLY}


def everywhere(yes):
    return dict.fromkeys(("panel", "jobs", "voice", "safeguard"), yes)


# --- keys ------------------------------------------------------------------------------------

def test_the_form_of_the_keys():
    for ok in ("u1", "u120", "h-a", "h-7", "h-a.b_c-d", "h-a..b", "h-u12", "h-" + "x" * 64):
        assert USER_KEY.fullmatch(ok) and not GROUP_KEY.fullmatch(ok), ok
    for ok in ("g1", "g30", "hg-a", "hg-a.b_c-d", "hg-" + "x" * 64):
        assert GROUP_KEY.fullmatch(ok) and not USER_KEY.fullmatch(ok), ok
    for bad in ("", "u", "u0", "u01", "U1", "h-", "h-A", "h-.a", "h--a", "h-_a", "h-a b", "h-a/b", "h-a@b.org", "h-ä",
                "h-a\n", "h-" + "x" * 65, "ha", "g0", "hg-", "hg-A", "hg-.", "hg-a/b", "everyone", "a@b.org"):
        assert not USER_KEY.fullmatch(bad) and not GROUP_KEY.fullmatch(bad), bad
    assert accounts.USER_KEY is USER_KEY and accounts.GROUP_KEY is GROUP_KEY


def test_whom_the_role_is_asked_for():
    for headers, who in (({"X-Munin-User": "h-Maya ", "X-Munin-Email": "root@lab.example"}, "h-maya"),
                         ({"X-Munin-User": "u12", "X-Munin-Email": "a@b.org"}, "u12"),
                         ({"X-Munin-User": "u12"}, "u12"),
                         # Not a key we know: still not the address, which would give its rights.
                         ({"X-Munin-User": "h-!", "X-Munin-Email": "root@lab.example"}, "h-!"),
                         ({"X-Munin-Email": " A@b.org"}, "a@b.org"),
                         ({"X-Munin-User": "old@b.org", "X-Munin-Email": "a@b.org"}, "a@b.org"),
                         ({"X-Munin-User": "old@b.org"}, None), ({}, None)):
        assert role_subject(headers) == who, headers


def test_a_host_user_in_a_path_to_the_job_broker():
    assert jobs_client.user_key_param("h-a..b") == "h-a..b" and jobs_client.user_key_param("u12") == "u12"
    for bad in ("u1..", "..", "a@b..org", "h-a/../b", "h-..", ""):
        try:
            jobs_client.user_key_param(bad)
        except main.HTTPException as e:
            assert e.status_code == 400
        else:
            raise AssertionError(bad)
    # The record of who did it has no address to name.
    assert jobs_client.admin_headers(Req(head(BOSS))) == {"X-Munin-Admin-Email": BOSS}
    assert jobs_client.admin_headers(Req(head("u1", "Root@lab.example"))) == {"X-Munin-Admin-Email": "root@lab.example"}
    assert jobs_client.user_headers(Req(head(OMAR)), OMAR) == {"X-Munin-User": OMAR, "X-Munin-Email": ""}
    # What the gateway really sends for a user without an address. A job's mail must not go there.
    assert jobs_client.user_headers(Req(head(OMAR, OMAR)), OMAR) == {"X-Munin-User": OMAR, "X-Munin-Email": ""}
    assert jobs_client.user_headers(Req(head("u1", "a@b.org")), "u1") == {"X-Munin-User": "u1", "X-Munin-Email": "a@b.org"}


# --- admin rights ----------------------------------------------------------------------------

def test_a_host_admin_is_known_by_the_key():
    async def body():
        with directory() as d:
            assert await admin_everywhere(head(BOSS)) == everywhere(True)
            assert d.asked == [BOSS], "four checks, one question"
            assert await admin_everywhere(head(OMAR)) == everywhere(False)
            assert await admin_everywhere(head("h-nobody")) == everywhere(False)
    t.run(body, store=False)


def test_an_address_gives_no_rights_to_somebody_with_a_key():
    async def body():
        with directory() as d:
            d.people[BOSS]["email"] = "boss@host.example"
            # The host gave the admin's address to somebody else, and the entry is still the old one.
            assert await admin_everywhere(head(MAYA, "boss@host.example")) == everywhere(False)
            assert await admin_everywhere(head("h-nobody", "boss@host.example")) == everywhere(False)
            assert "boss@host.example" not in d.asked
            assert await admin_everywhere(head(BOSS, "maya@host.example")) == everywhere(True)
    t.run(body, store=False)


def test_without_an_answer_nobody_is_an_admin():
    async def body():
        with directory() as d:
            d.down = True
            assert await admin_everywhere(head(BOSS)) == {"panel": 502, "jobs": False, "voice": False, "safeguard": False}
            d.down = False
            assert await admin_everywhere(head(BOSS)) == everywhere(True), "a failure is not kept"
            d.people[BOSS]["role"] = "user"
            assert await admin_everywhere(head(BOSS)) == everywhere(True), "an answer is kept for 30 s"
            forget()
            assert await admin_everywhere(head(BOSS)) == everywhere(False)
            forget()
            with patch.object(metrics_proxy, "_KB_GATE_TOKEN", "wrong"):
                assert (await admin_everywhere(head(BOSS)))["panel"] == 502
    t.run(body, store=False)


def test_munins_own_users_have_the_rights_they_had():
    """The gateway and Caddy send the key and the address of one account. Asked by key,
    each check decides as it did when it was asked by address."""
    async def body():
        with directory(MUNIN) as d:
            for key, address, admin in (("u1", "root@lab.example", True), ("u1", "root@old.example", True),
                                        ("u12", "ann@lab.example", False), ("u99", "gone@lab.example", False)):
                before = d.find(address)
                assert bool(before and before["role"] == "admin") is admin
                assert await admin_everywhere(head(key, address)) == everywhere(admin), (key, address)
                forget()
                # Scripts that send only an address.
                assert await admin_everywhere(head(None, address)) == everywhere(admin), address
                forget()
            assert await admin_everywhere(head()) == {**everywhere(False), "panel": 401, "jobs": 401}
            got = (await ask("GET", "/api/collections", head("u12", "ann@lab.example"), 200)).json()
            assert got["groups"] == [{"key": "g2", "name": "Two"}, {"key": "g10", "name": "Ten"}]
    t.run(body, store=False)


# --- blocked ---------------------------------------------------------------------------------

def test_a_host_user_can_be_blocked():
    async def body():
        async def block(blocked):
            await ask("PUT", f"/internal/user-blocks/{OMAR}", {"X-Munin-Gateway-Token": "gateway-secret"}, 200,
                      json={"blocked": blocked})
        try:
            await ask("GET", "/api/chats", head(OMAR), 200)
            await block(True)
            await ask("GET", "/api/chats", head(OMAR), 403)
            await ask("GET", "/api/chats", head(MAYA), 200)
        finally:
            await block(False)
        await ask("GET", "/api/chats", head(OMAR), 200)
    t.run(body, store=False)


# --- sharing ---------------------------------------------------------------------------------

async def upload(user, text):
    return (await DS.upload_document("notes.txt", text.encode(), user))["document_id"]


async def opens(user, document):
    r = await ask("GET", f"/api/documents/{document}/file", head(user))
    assert r.status_code in (200, 404), r.text
    assert (r.status_code == 200) == (await DA.may_read(user, document))
    return r.status_code == 200


def test_sharing_between_host_users():
    async def body():
        collection_routes._finds.clear()
        with directory() as d:
            document = await upload(MAYA, "zebra kinetics")
            seen = (await ask("GET", "/api/collections", head(MAYA), 200)).json()
            assert seen["can_share"] and not seen["can_share_with_everyone"]
            assert seen["groups"] == [{"key": k, "name": n} for k, n in (LIPIDS, OPTICS)]
            col = (await ask("POST", "/api/collections", head(MAYA), 200, json={"name": "Protokolle"})).json()["id"]
            await ask("PUT", f"/api/documents/{document}/collection", head(MAYA), 200, json={"collection_id": col})
            assert [await opens(u, document) for u in (MAYA, OMAR, LENA, BOSS)] == [True, False, False, False]

            async def change(user, status=200, **json):
                return (await ask("PATCH", f"/api/collections/{col}", head(user), status, json=json)).json()

            # A group: its members, by the directory and not by anything in the request.
            got = await change(MAYA, add=[OPTICS[0]])
            assert got["readers"] == [{"key": OPTICS[0], "kind": "group", "name": OPTICS[1]}]
            assert await opens(OMAR, document) and not await opens(LENA, document)
            [doc] = (await ask("GET", "/api/documents/shared", head(OMAR), 200)).json()["documents"]
            assert (doc["owner"], doc["collection"]) == ("Μαία Ωmega", "Protokolle")
            d.people[OMAR]["groups"] = []
            forget()                    # accounts.KEEP_S has passed
            assert not await opens(OMAR, document)
            await change(MAYA, remove=[OPTICS[0]])

            # An address. One that two people have, and somebody without one, cannot be found.
            person = (await ask("POST", "/api/collections/people", head(OMAR), 200,
                                json={"email": "Maya@host.example"})).json()
            assert person == {"key": MAYA, "name": "Μαία Ωmega"}
            await ask("POST", "/api/collections/people", head(MAYA), 404, json={"email": "shared@host.example"})
            got = await change(MAYA, add=[LENA])
            assert got["readers"] == [{"key": LENA, "kind": "person", "name": "Лена"}]
            assert await opens(LENA, document)

            # Not: a group one is not in, a person who is not there, everyone.
            for reader in ("hg-other", "h-nobody", "h-Maya", DC.EVERYONE):
                await change(MAYA, 400, add=[reader])
            await change(BOSS, add=[DC.EVERYONE])
            assert await opens(OMAR, document)
            others = (await ask("GET", "/api/collections", head(BOSS), 200)).json()["others"]
            assert [(c["id"], c["owner"]) for c in others] == [(col, "Μαία Ωmega")]
    t.run(body, store=False)


def test_a_hosts_groups_are_listed_by_name():
    async def body():
        with directory() as d:
            d.people[MAYA]["groups"] = [{"key": f"hg-{k}", "name": n} for k, n in (
                ("a", "Workshop"), ("c", "office"), ("b", "office"), ("7", "Biology"), ("10", "Zoo"))]
            got = (await ask("GET", "/api/collections", head(MAYA), 200)).json()["groups"]
            assert [g["key"] for g in got] == ["hg-7", "hg-b", "hg-c", "hg-a", "hg-10"]
    t.run(body, store=False)


def test_a_wrong_address_is_named_in_the_log():
    async def body():
        with directory(), patch.object(metrics_proxy, "_AUTH_CHECK_ROLE_URL", "http://127.0.0.1:9/host/check-role"), \
             patch.object(accounts.logger, "warning") as warning:
            assert await accounts.known(MAYA) is None
        said = warning.call_args.args[0] % warning.call_args.args[1:]
        assert "http://127.0.0.1:9/host/check-role" in said and MAYA in said and TOKEN not in said
    t.run(body, store=False)


def test_the_directory_does_not_answer():
    async def body():
        with directory() as d:
            col = (await DC.create(MAYA, "Mine"))["id"]
            d.down = True
            assert not (await ask("GET", "/api/collections", head(MAYA), 200)).json()["can_share"]
            await ask("PATCH", f"/api/collections/{col}", head(MAYA), 400, json={"add": [OPTICS[0]]})
            assert (await DC.manageable(MAYA, col))["readers"] == []
    t.run(body, store=False)


def test_an_answer_about_somebody_else_is_no_answer():
    async def body():
        with directory() as d:
            d.people[MAYA]["user"], d.people[MAYA]["aliases"] = BOSS + "2", (MAYA,)
            assert await accounts.known(MAYA) is None
            d.people[OMAR]["groups"] += [{"key": "hg-Capital"}, {"key": "everyone"}, {"key": MAYA}]
            assert (await accounts.known(OMAR)).groups == {OPTICS[0]}
    asyncio.run(body())


if __name__ == "__main__":
    sys.exit(t.main(globals()))
