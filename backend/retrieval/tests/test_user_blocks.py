"""Blocking a user (user_blocks.py, ADR 0016): the gateway's list, the refusal, and
the end of everything that runs for the user without a request. The model is
scripted, the database is real."""
import ast
import asyncio
import json
import os
import re
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

TOKEN = "gateway-secret"
os.environ["MUNIN_GATEWAY_TOKEN"] = TOKEN      # before main builds its middleware

import action_testing as t
from action_testing import OTHER, USER, action_store, chat_store, stock_ext
from test_action_flow import model

import httpx  # noqa: E402

import action_runner  # noqa: E402
import chat_service  # noqa: E402
import deep_research_manager as dr  # noqa: E402
import document_store  # noqa: E402
import jobs_client  # noqa: E402
import main  # noqa: E402
import research_store  # noqa: E402
import stream_registry  # noqa: E402
import turn_runner  # noqa: E402
import user_blocks  # noqa: E402
from user_blocks import AccessBlocked, REASON  # noqa: E402

RETRIEVAL = Path(main.__file__).resolve().parent
BLOCKED = {"error": {"code": "user_blocked", "message": "Your access has been blocked by an admin."}}
URL = "/internal/user-blocks"


def flow(body):
    async def go():
        stream_registry.registry._streams.clear()
        action_runner._busy.clear()
        research_store._tables_ready = False
        dr._sem = None
        dr._tasks.clear()
        user_blocks._blocked.clear()
        user_blocks._unsaved.clear()
        user_blocks._tasks.clear()
        user_blocks._unknown = False
        try:
            await body()
        finally:
            left = [*action_runner._tasks, *(x for s in user_blocks._tasks.values() for x in s),
                    *(s.grace_task for s in stream_registry.registry._streams.values() if s.grace_task)]
            for task in left:
                task.cancel()
            await asyncio.gather(*left, return_exceptions=True)
            user_blocks._blocked.clear()
    t.run(go)


def head(user=USER, **more):
    return {"X-Munin-User": user, "X-Munin-Auth-Source": "browser", "X-Munin-Gateway-Token": TOKEN, **more}


async def ask(method, url, headers=None, **kw):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as c:
        return await c.request(method, url, headers=headers or {}, **kw)


async def put(blocked=True, user=USER):
    r = await ask("PUT", f"{URL}/{user}", {"X-Munin-Gateway-Token": TOKEN}, json={"blocked": blocked})
    assert r.status_code == 200, r.text
    return r.json()


async def soon(done, what=""):
    for _ in range(300):
        if done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"not in time: {what}")


def start(cid, text="set A-100 to 5", user=USER, **kw):
    return turn_runner.start_turn(user_email=user, conversation_id=cid, persona_id="chat",
                                  user_message={"role": "user", "content": text}, rag_config=None, **kw)


def refused(call):
    try:
        call()
    except AccessBlocked:
        return True
    return False


# --- the route of the gateway ---------------------------------------------------------

def test_only_the_gateway_reaches_the_list():
    async def body():
        good = {"X-Munin-Gateway-Token": TOKEN}
        for method, url in (("GET", URL), ("PUT", f"{URL}/{USER}")):
            for headers, status in (({}, 401), ({"X-Munin-Gateway-Token": "no"}, 401),
                                    ({**good, "X-Munin-User": "u9"}, 404), ({**good, "X-Munin-Role": "admin"}, 404),
                                    ({**good, "X-Munin-Auth-Source": "browser"}, 404)):
                r = await ask(method, url, headers, json={"blocked": True})
                assert r.status_code == status, (method, headers, r.text)
        assert not user_blocks.blocked_users()
        for path in ("/api/internal/user-blocks", "/api/user-blocks"):
            assert (await ask("GET", path, good)).status_code == 404
        with patch.dict(os.environ, {"MUNIN_GATEWAY_TOKEN": ""}):
            assert (await ask("GET", URL)).json() == {"blocked": []}
    flow(body)


def test_the_list_can_be_set_repeated_and_survives_a_restart():
    async def body():
        good = {"X-Munin-Gateway-Token": TOKEN}
        for _ in range(2):
            answer = await put()
            assert (answer["user_key"], answer["blocked"]) == (USER, True)
        for key in ("h-abc.d_e-1", "ann@example.org", "U7"):
            await put(user=key)
        listed = ["ann@example.org", "h-abc.d_e-1", USER, "u7"]
        assert (await ask("GET", URL, good)).json() == {"blocked": listed}
        user_blocks._blocked.clear()
        assert await user_blocks.load() and user_blocks.blocked_users() == listed
        for _ in range(2):
            assert await put(False) == {"user_key": USER, "blocked": False}
        user_blocks._blocked.clear()
        await user_blocks.load()
        assert USER not in user_blocks.blocked_users()
        for bad in ({}, {"blocked": "yes"}, {"blocked": 1}, [], "x"):
            assert (await ask("PUT", f"{URL}/u8", good, json=bad)).status_code == 400
        assert (await ask("PUT", f"{URL}/u%208", good, json={"blocked": True})).status_code == 400
    flow(body)


def test_a_failed_write_leaves_the_user_blocked():
    async def body():
        def broken():
            raise RuntimeError("disk full")
        await put()
        for blocked, user in ((True, OTHER), (False, USER)):
            with patch.object(chat_store, "write_txn", broken):
                try:
                    await user_blocks.put(user, blocked)
                    raise AssertionError("the failure was hidden")
                except RuntimeError:
                    pass
            assert user_blocks.is_blocked(user)
        # The gateway sends what is missing in the list: a block that is not stored
        # yet must be missing, also after the state was read again.
        good = {"X-Munin-Gateway-Token": TOKEN}
        assert await user_blocks.load() and user_blocks.is_blocked(OTHER)
        assert (await ask("GET", URL, good)).json() == {"blocked": [USER]}
        await research_store.create_job("dr_" + "d" * 16, None, OTHER, "left behind")
        with patch.object(research_store, "cancel_open", AsyncMock(side_effect=RuntimeError("locked"))):
            try:
                await user_blocks.put(OTHER, True)
            except RuntimeError:
                pass
        assert (await ask("GET", URL, good)).json() == {"blocked": [USER]}, "the jobs are still open"
        await put(user=OTHER)
        assert (await ask("GET", URL, good)).json() == {"blocked": sorted([USER, OTHER])}
        assert await status("dr_" + "d" * 16) == "cancelled"
        user_blocks._blocked.clear()
        assert await user_blocks.load() and user_blocks.is_blocked(OTHER)
    flow(body)


def test_a_version_5_database_gets_the_table():
    async def body():
        cid = await t.chat()
        await t.execute_sql("DROP TABLE user_blocks")
        await (await chat_store.get_db()).execute("PRAGMA user_version = 5")
        await chat_store.close_db()
        await chat_store.init_db()
        await put()
        assert len(await t.messages(cid)) == 1 and chat_store.SCHEMA_VERSION == 6
    flow(body)


# --- requests ------------------------------------------------------------------------------

def every_route(routes):
    """Newer FastAPI keeps an included router as one entry."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is None:
            yield route
        else:
            yield from every_route(inner.routes)


def test_every_route_refuses_a_blocked_user_and_nobody_else():
    async def body():
        await t.chat()
        await put()
        seen = set()
        for route in every_route(main.app.routes):
            for method in getattr(route, "methods", None) or ():
                if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                    continue
                r = await ask(method, re.sub(r"\{[^}]*\}", "x", route.path), head())
                assert (r.status_code, r.json()) == (403, BLOCKED), (method, route.path)
                seen.add(route.path)
        assert {"/api/jobs", "/api/research/start", "/api/voice/speak", "/mcp/call",
                "/api/chat/completions", "/paper/{doi:path}/pdf"} <= seen, seen
        assert (await ask("GET", "/api/chats", head("U1 "))).status_code == 403
        assert (await ask("GET", "/api/chats", head(OTHER))).status_code == 200
        assert (await ask("GET", "/")).status_code == 200, "nobody's request"
        assert (await ask("GET", "/api/chats", {"X-Munin-User": USER})).status_code == 401, "the token comes first"
        await put(False)
        assert len((await ask("GET", "/api/chats", head())).json()["conversations"]) == 1
    flow(body)


def test_a_state_that_cannot_be_read_lets_nobody_in():
    async def body():
        with patch.object(chat_store, "get_db", AsyncMock(side_effect=OSError("gone"))):
            assert not await user_blocks.load()
            r = await ask("GET", "/api/chats", head(OTHER))
            assert (r.status_code, r.json()["error"]["code"]) == (503, "block_state_unknown")
            r = await ask("GET", URL, {"X-Munin-Gateway-Token": TOKEN})
            assert r.status_code == 503, "not an empty list"
            assert (await ask("GET", "/")).status_code == 200
        assert (await ask("GET", "/api/chats", head())).status_code == 503, "not tried with every request"
        user_blocks._tried_at = float("-inf")
        assert (await ask("GET", "/api/chats", head())).status_code == 200
    flow(body)


def test_an_admin_can_still_cancel_the_users_cluster_job():
    async def body():
        await put()
        sent = []

        async def forward(request, method, target, headers, **kw):
            sent.append((method, target))
            return main.JSONResponse({"status": "cancelled"})
        job = "job_" + "a" * 12
        main.app.dependency_overrides[main._require_admin_email] = lambda: "admin@example.org"
        try:
            with patch.object(jobs_client, "forward_json", forward), \
                    patch.object(jobs_client, "job_id", lambda j: j):
                assert (await ask("POST", f"/api/admin/jobs/{job}/cancel", head(OTHER))).status_code == 200
                assert (await ask("POST", "/api/jobs", head(), json={})).status_code == 403
        finally:
            main.app.dependency_overrides.clear()
        assert sent == [("POST", f"/admin/jobs/{job}/cancel")]
    flow(body)


# --- turns ------------------------------------------------------------------------------------

@contextmanager
def stuck_in(where, reached):
    """A turn that has said something and then waits without end."""
    async def wait(*a, **k):
        reached.set()
        await asyncio.Event().wait()

    async def stream(messages, sampling, **kw):
        acc = chat_service._StreamAccumulator()
        acc.content_parts.append("Half an ans")
        yield "token", {"content": "Half an ans"}, acc
        await wait()
    with model(("Half an ans", [("calculate", {"expression": "1+1"})])):
        what = {"prompt": (chat_service, "_build_full_system_prompt", wait),
                "begin": (chat_service.own_model, "begin", wait),
                "model": (chat_service, "_stream_vllm_once", stream),
                "tool": (chat_service, "execute_mcp_tool", wait),
                "document": (chat_service, "_resolve_user_content_images", wait),
                "context": (chat_service.chat_context, "assemble_context", wait)}[where]
        with patch.object(*what):
            yield


def test_a_block_ends_a_turn_wherever_it_waits():
    async def body():
        for where in ("prompt", "begin", "model", "tool", "document", "context"):
            for watched in (True, False):
                cid, reached = await t.chat(), asyncio.Event()
                with stuck_in(where, reached):
                    stream = start(cid, "and now?", listener=watched)
                    stream.background = not watched
                    await asyncio.wait_for(reached.wait(), 5)
                    assert (await put())["stopped"] == {"turns": 1, "tasks": 1}
                    assert stream.cancel_event.is_set() and stream.cancel_reason == REASON
                    await soon(lambda: stream.done, where)
                await put(False)
                question, answer = (await t.messages(cid))[1:]
                assert (question["role"], question["content"]) == ("user", "and now?"), where
                said = "Half an ans\n\n" if where in ("model", "tool") else ""
                assert answer["content"] == f"{said}_(stream interrupted: {REASON})_", (where, answer["content"])
    flow(body)


def test_the_turns_of_others_go_on():
    async def body():
        cid, reached, go = await t.chat(OTHER), asyncio.Event(), asyncio.Event()

        async def slow(*a, **k):
            reached.set()
            await go.wait()
            return {"result": 2}
        with model(("", [("calculate", {"expression": "1+1"})]), ("It is 2.", [])), \
                patch.object(chat_service, "execute_mcp_tool", slow):
            stream = start(cid, user=OTHER)
            await reached.wait()
            assert (await put())["stopped"] == {"turns": 0, "tasks": 0}
            go.set()
            await stream.runner_task
        assert (await t.messages(cid, OTHER))[-1]["content"] == "It is 2."
    flow(body)


STOPPED = f"_(stream interrupted: {REASON})_"


def test_a_turn_blocked_before_its_first_step_is_done_and_keeps_the_question():
    async def body():
        cid = await t.chat()
        with model():
            stream = start(cid, "and now?")
            user_blocks.stop(USER)
            await soon(lambda: stream.done)
        assert [m["content"] for m in await t.messages(cid)][1:] == ["and now?", STOPPED]
        with model():
            theirs = await t.chat(OTHER)
            stream = start(theirs, "and now?")
            user_blocks.stop(USER)
            await soon(lambda: stream.done)
            stream = start(None, "not kept", ephemeral=True)
            user_blocks.stop(USER)
            await soon(lambda: stream.done)
        assert len((await chat_store.get_conversations(user_email=USER, limit=9, offset=0))["conversations"]) == 1
        assert len(await t.messages(theirs, OTHER)) == 1, "a chat of somebody else gets nothing"
    flow(body)


def test_a_retry_that_is_blocked_keeps_the_question_and_its_files():
    """The old question is deleted before the turn starts."""
    async def body():
        content = [{"type": "text", "text": "new question"},
                   {"type": "document", "document_id": "doc_1", "filename": "a.pdf"},
                   {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
                   {"type": "image_url", "image_url": {"url": "document:doc_3"}}]
        upload = AsyncMock(return_value={"document_id": "doc_2", "filename": "pasted.png"})
        real = action_store.user_moves_on

        async def blocked_during_the_commit(*a):
            await real(*a)
            await user_blocks.put(USER, True)
        for where in ("commit", "prompt", "document"):
            cid = await t.chat()
            old = await chat_store.add_message(cid, "user", "old question")
            await chat_store.add_message(cid, "assistant", "old answer")
            reached = asyncio.Event()
            with patch.object(document_store, "upload_document", upload), \
                    patch.object(chat_service.vision, "parse_inline_data_url", lambda url: (b"png", "png")), \
                    patch.object(document_store.document_access, "for_model", AsyncMock(return_value={
                        "doc_3": document_store.document_access.ForModel("ok", "b.jpg")})), \
                    stuck_in("prompt" if where == "commit" else where, reached), \
                    patch.object(action_store, "user_moves_on",
                                 blocked_during_the_commit if where == "commit" else real):
                call = asyncio.create_task(ask("POST", "/api/chat/completions", head(), json={
                    "persona": "chat", "conversation_id": cid, "replace_from": old["id"],
                    "messages": [{"role": "user", "content": content}]}))
                if where != "commit":
                    await asyncio.wait_for(reached.wait(), 5)
                    await put()
                r = await asyncio.wait_for(call, 5)
                assert r.status_code == (403 if where == "commit" else 200)
                await soon(lambda: all(s.done for s in stream_registry.registry._streams.values()))
            await put(False)
            first, question, answer = await t.messages(cid)
            assert (first["content"], question["content"], answer["content"]) == \
                ("set A-100 to 5", "new question", STOPPED), where
            assert [(a["document_id"], a["filename"], a["content_type"], a["source"])
                    for a in question["attachments"]] == [
                ("doc_1", "a.pdf", "application/pdf", "document"), ("doc_2", "pasted.png", "image/png", "inline"),
                ("doc_3", "b.jpg", "image/jpeg", "document")], where
    flow(body)


def test_the_first_question_of_a_new_chat_is_kept_once():
    async def body():
        real = chat_store.create_conversation
        for where in ("prompt", "create", "begin"):
            reached = asyncio.Event()

            async def slow(*a, **k):
                made = await real(*a, **k)
                reached.set()
                await asyncio.sleep(0.05)       # as if cut off during the commit
                return made
            with patch.object(chat_store, "create_conversation", slow) if where == "create" \
                    else stuck_in(where, reached):
                stream = start(None, f"first, {where}")
                await asyncio.wait_for(reached.wait(), 5)
                await put()
                await put()     # a repeat does not cut the saving off
                await soon(lambda: stream.done)
            await put(False)
        chats = (await chat_store.get_conversations(user_email=USER, limit=9, offset=0))["conversations"]
        kept = [[m["content"] for m in await t.messages(c["id"])] for c in chats]
        assert sorted(kept) == [[f"first, {w}", STOPPED] for w in ("begin", "create", "prompt")]
    flow(body)


def test_an_answer_that_is_being_saved_is_saved_once():
    async def body():
        cid, reached, real = await t.chat(), asyncio.Event(), chat_store.add_message

        async def slow(*a, **k):
            saved = await real(*a, **k)
            if k["role"] == "assistant":
                reached.set()
                await asyncio.sleep(0.05)       # as if cut off during the commit
            return saved
        with model(("All of it.", [])), patch.object(chat_store, "add_message", slow):
            stream = start(cid)
            await reached.wait()
            await put()
            await soon(lambda: stream.done)
        assert [m["content"] for m in await t.messages(cid)][-2:] == ["set A-100 to 5", "All of it."]
        assert stream.runner_task.cancelled(), "no title and no memory proposals after the block"
    flow(body)


def test_no_turn_starts_for_a_blocked_user():
    async def body():
        cid = await t.chat()
        await put()
        assert refused(lambda: start(cid)) and not stream_registry.registry._streams
        await put(False)
        with model(("Fine.", [])):
            await start(cid).runner_task
        assert (await t.messages(cid))[-1]["content"] == "Fine."
    flow(body)


def test_a_request_that_passed_just_before_the_block_changes_nothing():
    """The gap the copy is for: the block comes while the request is under way."""
    async def body():
        cid = await t.chat()
        [row] = await t.propose(cid)
        before = await t.messages(cid)

        async def policy(request):
            await user_blocks.put(USER, True)
            return main.safeguard.EXEMPT
        for more in ({}, {"replace_from": before[0]["id"]}):
            await put(False)
            with patch.object(main.safeguard, "policy_for", policy):
                r = await ask("POST", "/api/chat/completions", head(), json={
                    "persona": "chat", "conversation_id": cid,
                    "messages": [{"role": "user", "content": "again"}], **more})
            assert (r.status_code, r.json()) == (403, BLOCKED)
            assert await t.messages(cid) == before
            assert [r["status"] for r in await t.rows(cid)] == ["pending"]
        assert not stream_registry.registry._streams
    flow(body)


# --- Deep Research ---------------------------------------------------------------------------

@contextmanager
def research(reached):
    async def endless(*a, **k):
        reached.set()
        await asyncio.Event().wait()
    with patch.object(dr._dr, "deep_research", endless):
        yield


async def status(job):
    return (await research_store.get_job(job))["status"]


def test_running_queued_and_left_behind_research_is_cancelled():
    async def body():
        reached = asyncio.Event()
        await research_store.create_job("dr_" + "a" * 16, None, USER, "from before a restart")
        await research_store.create_job("dr_" + "b" * 16, None, OTHER, "of another user")
        await research_store.create_job("dr_" + "c" * 16, None, USER, "finished")
        await research_store.set_status("dr_" + "c" * 16, "done")
        with research(reached):
            running = await dr.start_job("q1", user_email=USER)
            queued = await dr.start_job("q2", user_email=USER)
            await reached.wait()
            await asyncio.sleep(0.05)
            assert (await status(running), await status(queued)) == ("running", "queued")
            fresh = await dr.start_job("q3", user_email=USER)       # not at its first step yet
            await put()
            await soon(lambda: not dr._tasks)
            for job in (running, queued, fresh, "dr_" + "a" * 16):
                assert await status(job) == "cancelled", job
            assert (await status("dr_" + "b" * 16), await status("dr_" + "c" * 16)) == ("queued", "done")
            jobs = len(await research_store.list_jobs(USER))
            for again in (None, running, "dr_" + "c" * 16):
                try:
                    await dr.start_job("q", user_email=USER, resume_job_id=again)
                    raise AssertionError("started")
                except AccessBlocked:
                    pass
            assert len(await research_store.list_jobs(USER)) == jobs
            assert await status("dr_" + "c" * 16) == "done", "a refused start does not touch the old job"
            await put(False)
            assert await dr.start_job("q", user_email=USER, resume_job_id=running) == running
    flow(body)


def test_research_blocked_while_it_starts_explains_itself():
    async def body():
        real = research_store.create_job

        async def create(*a):
            await user_blocks.put(USER, True)       # too late for it to find the row
            await real(*a)
        with research(asyncio.Event()), patch.object(research_store, "create_job", create):
            r = await ask("POST", "/api/research/start", head(), json={"question": "why?"})
        assert (r.status_code, r.json()) == (403, BLOCKED) and not dr._tasks
        [job] = await research_store.list_jobs(USER)
        assert job["status"] == "cancelled"
        assert [m["content"] for m in await t.messages(job["conversation_id"])] == ["why?", f"_(stopped: {REASON})_"]

        async def policy(request):
            await user_blocks.put(USER, True)
            return main.safeguard.EXEMPT
        await put(False)
        with patch.object(main.safeguard, "policy_for", policy):
            r = await ask("POST", "/api/research/start", head(), json={"question": "again?"})
        assert r.status_code == 403
        assert len((await chat_store.get_conversations(user_email=USER, limit=9, offset=0))["conversations"]) == 1
    flow(body)


# --- approved actions ---------------------------------------------------------------------------

def test_a_started_action_finishes_and_no_turn_follows():
    async def body():
        cid, reached, go = await t.chat(), asyncio.Event(), asyncio.Event()

        async def slow(args):
            reached.set()
            await go.wait()
            return {"ok": True}
        [row] = await t.propose(cid)
        stock_ext.behave["handler"] = slow
        with model():
            await action_runner.approve(row)
            await reached.wait()
            await put()
            go.set()
            await soon(lambda: not action_runner._tasks)
        [row] = await t.rows(cid)
        assert row["status"] == "done" and json.loads(row["result"]) == {"ok": True}
        assert not stream_registry.registry._streams and len(await t.messages(cid)) == 2
        # The model hears of it once the user is back.
        await put(False)
        await action_store.user_moves_on(cid, USER, None, lambda: False)
        assert "update_stock: done" in (await t.messages(cid))[-1]["content"]
    flow(body)


def test_an_action_that_has_not_started_does_not_start():
    async def body():
        cid = await t.chat()
        [row] = await t.propose(cid)
        real = action_store.still_running

        async def last_check(action_id):        # the last thing awaited before the handler
            ok = await real(action_id)
            await user_blocks.put(USER, True)
            return ok
        with model(), patch.object(action_store, "still_running", last_check):
            await action_runner.approve(row)
            await soon(lambda: not action_runner._tasks)
        [row] = await t.rows(cid)
        assert (row["status"], row["error"]) == ("failed", "It was not run: your access was blocked.")
        assert not stock_ext.CALLS and not stream_registry.registry._streams

        cid = await t.chat()
        [row] = await t.propose(cid)
        try:
            await action_runner.approve(row)
            raise AssertionError("approved")
        except AccessBlocked:
            pass
        assert (await t.rows(cid))[0]["status"] == "pending" and not action_runner.is_busy(USER, cid)
    flow(body)


def test_a_block_between_the_result_and_its_turn():
    async def body():
        cid = await t.chat()
        [row] = await t.propose(cid)
        real = action_store.tell_model

        async def tell(*a):
            message = await real(*a)
            await user_blocks.put(USER, True)
            return message
        with model(), patch.object(action_store, "tell_model", tell):
            await action_runner.approve(row)
            await soon(lambda: not action_runner._tasks)
        assert (await t.rows(cid))[0]["status"] == "done" and not stream_registry.registry._streams
        assert (await t.messages(cid))[-1]["content"] == f"_(stream interrupted: {REASON})_"
    flow(body)


# --- the rest that outlives a request --------------------------------------------------------------

def test_the_summary_made_after_a_turn_is_stopped():
    async def body():
        cid, reached, ended = await t.chat(), asyncio.Event(), asyncio.Event()

        async def summary(*a, **k):
            reached.set()
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()
        with model(("Fine.", [])), patch.object(chat_service.chat_context, "_maybe_precompact", summary):
            await start(cid).runner_task
            await asyncio.wait_for(reached.wait(), 5)
            await put()
            await asyncio.wait_for(ended.wait(), 5)
    flow(body)


def test_ocr_stops_after_the_pages_it_is_reading():
    async def body():
        reading, go, calls = threading.Event(), threading.Event(), []

        def ocr(raw, scans, left):
            calls.append(scans)
            reading.set()
            go.wait(10)
            return "2-9"        # more to do
        doc = document_store.docparse.Parsed("ok", meta={"scans": "1-9"})
        with patch.object(document_store, "parsed", AsyncMock(return_value=doc)), \
                patch.object(document_store, "scans_due", lambda meta: True), \
                patch.object(document_store, "ocr_pdf", ocr), \
                patch.object(document_store.document_access, "may_read", AsyncMock(return_value=True)), \
                patch.object(document_store.document_access, "file_path", AsyncMock(return_value=__file__ + ".pdf")), \
                patch("builtins.open", lambda *a, **k: __import__("io").BytesIO(b"%PDF")), \
                patch.object(document_store.os.path, "getmtime", lambda p: 0):
            document_store.start_ocr("doc_1", USER)
            await soon(reading.is_set)
            [task] = document_store._ocr_tasks
            user_blocks._blocked.add(USER)
            go.set()
            assert await task == {"document_id": "doc_1", "ocr": "skipped", "reason": REASON}
        assert len(calls) == 1 and "doc_1" not in document_store._reading
    flow(body)


def test_raw_v1_calls_end():
    async def body():
        for streams in (False, True):
            reached, dropped = asyncio.Event(), asyncio.Event()

            class Slow(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request):
                    reached.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        dropped.set()
            real, app = httpx.AsyncClient, httpx.ASGITransport(app=main.app)
            async with real(transport=app, base_url="http://t") as c:
                with patch.object(main.httpx, "AsyncClient", lambda **k: real(transport=Slow())), \
                        patch.object(main, "_vllm_max_model_len", AsyncMock(return_value=None), create=True):
                    call = asyncio.create_task(c.post("/api/chat/completions", headers=head(), json={
                        "messages": [{"role": "user", "content": "hi"}], "stream": streams, "max_tokens": 5}))
                    await asyncio.wait_for(reached.wait(), 5)
                    await user_blocks.put(USER, True)
                    r = await asyncio.wait_for(call, 5)
            assert (r.status_code, r.json()) == (403, BLOCKED) and dropped.is_set()
            await user_blocks.put(USER, False)
    flow(body)


def test_a_raw_v1_stream_ends():
    async def body():
        class Endless(httpx.AsyncByteStream):
            async def __aiter__(self):
                while True:
                    yield b"data: {}\n\n"
                    await asyncio.sleep(0.01)

        class Http(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                return httpx.Response(200, stream=Endless())
        real = httpx.AsyncClient
        async with real(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as c:
            with patch.object(main.httpx, "AsyncClient", lambda **k: real(transport=Http())):
                call = asyncio.create_task(c.post("/api/chat/completions", headers=head(), json={
                    "messages": [{"role": "user", "content": "hi"}], "stream": True, "max_tokens": 5}))
                await asyncio.sleep(0.2)
                assert not call.done()
                await user_blocks.put(USER, True)
                assert (await asyncio.wait_for(call, 5)).content.startswith(b"data: {}")
    flow(body)


# What may start a task by itself. Work for a user belongs into user_blocks.start,
# or needs a reason here why a block does not have to end it.
STARTS = {
    "user_blocks.py": 1,
    "action_runner.py": 1,          # an action that has started finishes; see _run
    "turn_runner.py": 2,            # the timer of a stream; saving the question of a stopped turn
    "stream_registry.py": 1,        # the janitor
    "chat_service.py": 3,           # inside a turn, which waits for them: tools, their stop, one write
    "document_store.py": 2,         # one parse, shared by all readers; OCR asks before every portion
    "document_access.py": 2,        # checks inside a request; the backfill at the start
    "accounts.py": 1,               # a question to the sign-in service, shared
    "contributors_sync.py": 1,
    "main.py": 1,                   # background.add_task: read_later, minutes, then OCR as above
}


def test_no_other_work_outlives_a_request():
    found = {}
    for path in sorted(RETRIEVAL.rglob("*.py")):
        name = path.relative_to(RETRIEVAL).as_posix()
        if name.startswith(("tests/", "evals/")):
            continue
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, (ast.Attribute, ast.Name)):
                called = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                if called in ("create_task", "ensure_future", "add_task", "Thread", "run_coroutine_threadsafe"):
                    found[name] = found.get(name, 0) + 1
    assert found == STARTS, found


if __name__ == "__main__":
    sys.exit(t.main(globals()))
