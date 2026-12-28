"""GET/POST /api/chats/{id}/actions and the 409 of /api/chat/completions
(action_routes.py, BACKEND-API.md 4.11i). Turns are recorded, not run."""
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from unittest.mock import patch

import action_testing as t
from action_testing import ARGS, OTHER, USER, stock_ext

import httpx  # noqa: E402

import action_runner  # noqa: E402
import main  # noqa: E402
import stream_registry  # noqa: E402
import turn_runner  # noqa: E402

t.load_stock_ext()


def head(user=USER, source="browser"):
    return {"X-Munin-User": user, **({"X-Munin-Auth-Source": source} if source else {})}


@asynccontextmanager
async def client():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as c:
        yield c


def with_app(body):
    """body(client, turns): ``turns`` collects the arguments of started turns."""
    async def go():
        turns = []

        def start(**kw):
            turns.append(kw)
            s = stream_registry.Stream(kw["user_email"], kw["conversation_id"])
            s.record("done", "{}")
            s.mark_done()
            return s
        with patch.object(turn_runner, "start_turn", start):
            async with client() as c:
                await body(c, turns)
                await idle()
    t.run(go)


async def idle():
    while action_runner._tasks:
        await asyncio.gather(*list(action_runner._tasks))


def code(r):
    return r.status_code, r.json()["detail"]["error"].get("code")


def url(cid, row=None, what=""):
    return f"/api/chats/{cid}/actions" + (f"/{row['id']}/{what}" if row else "")


def test_approve_runs_the_stored_call_and_starts_one_turn():
    async def body(c, turns):
        cid = await t.chat()
        [row] = await t.propose(cid)
        listed = (await c.get(url(cid), headers=head(source=None))).json()
        assert [a["status"] for a in listed["actions"]] == ["pending"] and listed["poll"] is False
        r = await c.post(url(cid, row, "approve"), headers=head())
        assert r.status_code == 202, r.text
        assert r.json()["actions"][0]["status"] == "running" and r.json()["poll"] is True
        await idle()
        listed = (await c.get(url(cid), headers=head())).json()
        assert listed["actions"][0]["status"] == "done" and listed["poll"] is False
        assert '"stock": 5' in listed["actions"][0]["result_text"]
        assert stock_ext.CALLS == [(ARGS, row["id"])] and stock_ext.STOCK["A-100"] == 5
        assert len(turns) == 1 and turns[0]["saved_message"]["tool_calls"][0]["action_status"] == "done"
        assert turns[0]["listener"] is False and turns[0]["user_message"]["content"] == ""
        assert code(await c.post(url(cid, row, "approve"), headers=head())) == (409, "not_pending")
        assert code(await c.post(url(cid, row, "reject"), headers=head())) == (409, "not_pending")
        assert len(stock_ext.CALLS) == 1
    with_app(body)


def test_twenty_clicks_run_it_once():
    async def body(c, turns):
        cid = await t.chat()
        [row] = await t.propose(cid)
        out = await asyncio.gather(*(c.post(url(cid, row, "approve"), headers=head()) for _ in range(20)))
        await idle()
        assert sorted(r.status_code for r in out) == [202] + [409] * 19
        assert len(stock_ext.CALLS) == 1 and len(turns) == 1
    with_app(body)


def test_reject():
    async def body(c, turns):
        cid = await t.chat()
        [row] = await t.propose(cid)
        r = await c.post(url(cid, row, "reject"), headers=head())
        assert r.status_code == 200 and r.json()["actions"][0]["status"] == "rejected"
        assert not turns and not stock_ext.CALLS and not action_runner._busy
        assert code(await c.post(url(cid, row, "approve"), headers=head())) == (409, "not_pending")
        assert not stock_ext.CALLS
    with_app(body)


def test_only_a_browser_session_decides():
    async def body(c, turns):
        cid = await t.chat()
        [row] = await t.propose(cid)
        for what in ("approve", "reject"):
            for source in (None, "api_key", "", "Browser", "browser, api_key"):
                assert code(await c.post(url(cid, row, what), headers=head(source=source))) == (403, "browser_only")
            assert (await c.post(url(cid, row, what))).status_code == 401
        assert (await c.get(url(cid))).status_code == 401
        assert (await t.rows(cid))[0]["status"] == "pending" and not stock_ext.CALLS
    with_app(body)


def test_someone_elses_is_missing():
    async def body(c, turns):
        cid, theirs = await t.chat(), await t.chat(OTHER)
        [row] = await t.propose(cid)
        missing = {"id": "act_none"}
        for what in ("approve", "reject"):
            a = await c.post(url(cid, row, what), headers=head(OTHER))
            b = await c.post(url("no-chat", row, what), headers=head(OTHER))
            assert code(a) == (404, "not_found") and a.json() == b.json()
            a = await c.post(url(theirs, row, what), headers=head(OTHER))
            b = await c.post(url(theirs, missing, what), headers=head(OTHER))
            assert code(a) == (404, "not_found") and a.json() == b.json()
        assert code(await c.get(url(cid), headers=head(OTHER))) == (404, "not_found")
        r = await c.post("/api/chat/completions", headers=head(OTHER), json={
            "persona": "chat", "conversation_id": cid, "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 200 and (await t.rows(cid))[0]["status"] == "pending"
        assert not stock_ext.CALLS
    with_app(body)


def test_expired():
    async def body(c, turns):
        cid = await t.chat()
        [row] = await t.propose(cid)
        await t.execute_sql("UPDATE pending_actions SET expires_at = '2020-01-01T00:00:00.000Z'")
        assert code(await c.post(url(cid, row, "approve"), headers=head())) == (409, "not_pending")
        got = (await c.get(f"/api/chats/{cid}", headers=head())).json()
        assert got["actions"][0]["status"] == "expired" and got["actions_poll"] is False
        assert not turns and not stock_ext.CALLS
    with_app(body)


def test_approve_waits_for_a_turn_and_for_another_action():
    async def body(c, turns):
        cid = await t.chat()
        [a, b] = await t.propose(cid, ARGS, {**ARGS, "stock": 6})
        s = stream_registry.Stream(USER, cid)
        stream_registry.registry.register(s)
        assert code(await c.post(url(cid, a, "approve"), headers=head())) == (409, "turn_running")
        s.mark_done()
        go = asyncio.Event()

        async def slow(args):
            await go.wait()
            return {}
        stock_ext.behave["handler"] = slow
        assert (await c.post(url(cid, a, "approve"), headers=head())).status_code == 202
        assert code(await c.post(url(cid, b, "approve"), headers=head())) == (409, "action_running")
        got = (await c.get(f"/api/chats/{cid}", headers=head())).json()
        assert got["actions_poll"] is True and [x["status"] for x in got["actions"]] == ["running", "pending"]
        go.set()
        await idle()
        assert not turns, "the second one still waits"
        assert (await c.post(url(cid, b, "reject"), headers=head())).status_code == 200
        assert len(turns) == 1
        assert [x["action_status"] for x in turns[0]["saved_message"]["tool_calls"]] == ["done", "rejected"]
    with_app(body)


def test_a_tool_that_is_gone():
    async def body(c, turns):
        cid = await t.chat()
        [row] = await t.propose(cid)
        with patch.object(action_runner, "get_dispatcher", return_value=None):
            assert code(await c.post(url(cid, row, "approve"), headers=head())) == (409, "tool_unavailable")
        with patch.object(action_runner, "DISABLED_TOOLS", {"update_stock"}):
            assert code(await c.post(url(cid, row, "approve"), headers=head())) == (409, "tool_unavailable")
        assert (await t.rows(cid))[0]["status"] == "pending" and not action_runner._busy
    with_app(body)


def say(cid, **kw):
    return {"persona": "chat", "conversation_id": cid, "messages": [{"role": "user", "content": "hi"}], **kw}


def test_a_new_message_while_an_action_runs():
    async def body(c, turns):
        cid = await t.chat()
        [row] = await t.propose(cid)
        first = (await t.messages(cid))[0]["id"]
        go = asyncio.Event()

        async def slow(args):
            await go.wait()
            return {}
        stock_ext.behave["handler"] = slow
        await c.post(url(cid, row, "approve"), headers=head())
        for extra in ({}, {"replace_from": first}):
            assert code(await c.post("/api/chat/completions", json=say(cid, **extra), headers=head())) == \
                (409, "action_running")
        assert len(await t.messages(cid)) == 2, "nothing was deleted"
        go.set()
    with_app(body)


def test_a_new_message_withdraws_and_a_bad_retry_does_not():
    async def body(c, turns):
        cid = await t.chat()
        [row] = await t.propose(cid)
        r = await c.post("/api/chat/completions", json=say(cid, replace_from="nope"), headers=head())
        assert r.status_code == 404 and (await t.rows(cid))[0]["status"] == "pending"
        assert (await c.post("/api/chat/completions", json=say(cid), headers=head())).status_code == 200
        assert (await t.rows(cid))[0]["status"] == "withdrawn" and len(turns) == 1
        assert code(await c.post(url(cid, row, "approve"), headers=head())) == (409, "not_pending")
        assert not stock_ext.CALLS
    with_app(body)


def test_a_click_against_a_new_message():
    async def body(c, turns):
        for first in ("approve", "message") * 5:
            stock_ext.CALLS.clear()
            cid = await t.chat()
            [row] = await t.propose(cid)
            click = c.post(url(cid, row, "approve"), headers=head())
            message = c.post("/api/chat/completions", json=say(cid), headers=head())
            both = [click, message] if first == "approve" else [message, click]
            out = await asyncio.gather(*both)
            clicked, sent = out if first == "approve" else reversed(out)
            await idle()
            assert (clicked.status_code, sent.status_code) in ((202, 409), (409, 200)), out
            assert len(stock_ext.CALLS) == (clicked.status_code == 202)
    with_app(body)


def test_a_chat_without_actions_has_empty_fields():
    async def body(c, turns):
        cid = await t.chat()
        got = (await c.get(f"/api/chats/{cid}", headers=head())).json()
        assert got["actions"] == [] and got["actions_poll"] is False
        assert (await c.get(url(cid), headers=head())).json() == {"actions": [], "poll": False}
    with_app(body)


def test_values_are_shown_in_full():
    async def body(c, turns):
        cid = await t.chat()
        await t.propose(cid, {**ARGS, "stock": 12345678901234567890123, "note": "a\u202eb"})
        text = (await c.get(url(cid), headers=head())).text
        a = json.loads(text)["actions"][0]
        assert a["new_text"] == "12345678901234567890123" and a["new_text"] in a["arguments_text"]
        assert "\\u202e" in a["arguments_text"]
    with_app(body)


if __name__ == "__main__":
    sys.exit(t.main(globals()))
