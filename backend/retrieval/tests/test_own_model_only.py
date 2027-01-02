"""A request for our own model only (header X-Munin-Own-Model-Only) never reaches a hosted one
(own_model.py). Every model server is a fake that writes down what it gets. Whatever a test does
with the header, the hosted ones get nothing at all, not even a question which models they have."""
import asyncio
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import test_own_model as own  # first: it names the model servers
from test_own_model import BEN, OWN, PROXY, chat, chat_store, doc, t

import httpx  # noqa: E402

import action_testing as actions  # noqa: E402
import chat_context  # noqa: E402
import chat_service  # noqa: E402
import citecheck  # noqa: E402
import database  # noqa: E402
import deep_research_agent  # noqa: E402
import deep_research_manager  # noqa: E402
import llm_roles  # noqa: E402
import main  # noqa: E402
import memory_extract  # noqa: E402
import own_model  # noqa: E402
import research_store  # noqa: E402
import safeguard  # noqa: E402
import stream_registry  # noqa: E402
import vllm_client  # noqa: E402

CLAUDE, API, JUDGE = "llm-claude", "api.example.org", "judge-proxy"
HOSTED = {PROXY, CLAUDE, API, JUDGE}
Client = httpx.AsyncClient              # the tests below replace it for everybody else
YES = {"X-Munin-Own-Model-Only": "1"}
ASK = {"model": "munin", "messages": [{"role": "user", "content": "hello"}]}


def streamed(r: httpx.Response) -> httpx.Response:
    """The same answer, as one that may be read chunk by chunk."""
    async def chunks():
        yield r.content

    class Body(httpx.AsyncByteStream):
        __aiter__ = staticmethod(chunks)
    return httpx.Response(r.status_code, headers=r.headers, stream=Body())


class Watch(own.Servers):
    """``status``: what our own model answers instead. ``wire``: every request to a model server."""

    def __init__(self, box):
        super().__init__(box)
        self.wire, self.status, self.fails = [], None, None

    def hosted(self) -> list:
        return [(r.url.host, r.url.path) for r in self.wire if r.url.host in HOSTED]

    def at_home(self) -> list:
        return [r for r in self.wire if r.url.host == OWN]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host not in HOSTED | {OWN}:
            return super().__call__(request)
        self.wire.append(request)
        if host == OWN and self.own_is_down:
            raise httpx.ConnectError("down")
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        if host == OWN and self.fails:
            raise self.fails
        if host == OWN and self.status:
            return httpx.Response(self.status, json={"error": {"message": "no"}})
        if host not in (OWN, PROXY):
            self.sent.append((host, json.loads(request.content)))
            return httpx.Response(200, json={"choices": [{"message": {"content": "hosted"}, "finish_reason": "stop"}]})
        return streamed(super().__call__(request))


_before: set = set()       # the tasks of the test itself


async def background():
    """Wait for everything a request has started: turns, titles, memory, actions."""
    for _ in range(10):
        for s in stream_registry.registry._streams.values():
            if s.grace_task:
                s.grace_task.cancel()
        rest = [x for x in asyncio.all_tasks() if x not in _before and "_shutdown_watcher" not in repr(x)]      # sse_starlette's own
        if not rest:
            return
        await asyncio.wait(rest, timeout=2)
    raise AssertionError(f"still running: {rest}")


def run(body, **env):
    async def go(servers):
        stream_registry.registry._streams.clear()
        _before.clear()
        _before.update(asyncio.all_tasks())
        token = own_model._wished.set(False)
        try:
            with patch.dict(os.environ, env):
                await body(servers)
                await background()
        finally:
            own_model._wished.reset(token)
    with patch.object(own, "Servers", Watch):
        own.run(go)


async def call(method, path, body=None, user=BEN, **headers) -> httpx.Response:
    async with Client(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as c:
        return await c.request(method, path, json=body,
                               headers={"X-Munin-User": user, **{k.replace("_", "-"): v for k, v in headers.items()}})


async def post(body, headers=YES, path="/api/chat/completions") -> httpx.Response:
    return await call("POST", path, body, **headers)


def refused(r: httpx.Response, message=own_model.WISH_UNAVAILABLE) -> dict:
    error = r.json()["error"]
    assert r.status_code == 503 and r.headers["x-should-retry"] == "false", r.text
    assert (error["code"], error["type"]) == ("own_model_unavailable", "service_unavailable"), error
    assert error["message"].startswith(message), error
    return error


def errors(r: httpx.Response) -> list:
    data = [line[6:] for line in r.text.splitlines() if line.startswith("data: ") and line != "data: [DONE]"]
    return [d for d in map(json.loads, data) if d.get("reason")]


# --- the header ---------------------------------------------------------------------------------

def test_what_the_header_may_say():
    for values, want in ((["1"], True), (["True"], True), (["yes"], True), ([" on "], True), (["0"], False),
                         (["false"], False), ([""], False), ([], False), (["0", "1"], True), (["1", "0"], True),
                         (["0, 1"], True)):
        assert own_model.parse(values) is want, values
    for values in (["maybe"], ["2"], ["1", "maybe"], ["1;0"], ["null"]):
        try:
            own_model.parse(values)
            raise AssertionError(values)
        except ValueError:
            pass


def test_a_header_that_is_not_understood_is_an_error_everywhere():
    async def body(servers):
        for method, path in (("POST", "/api/chat/completions"), ("POST", "/api/research/start"), ("GET", "/health")):
            r = await call(method, path, {**ASK, "question": "q"}, **{"X-Munin-Own-Model-Only": "please"})
            assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_header", path
        assert not servers.wire
    run(body)


def test_health_says_that_this_version_knows_the_header():
    async def body(servers):
        assert (await call("GET", "/health")).json()["own_model_only"] is True
    run(body)


def test_the_wish_ends_with_its_request():
    async def body(servers):
        await post(ASK)
        assert not own_model.wished() and not servers.hosted()
        await asyncio.gather(post(ASK), post(ASK, {}), post(ASK), post(ASK, {"X-Munin-Own-Model-Only": "0"}))
        assert len(servers.hosted()) == 2 and len(servers.at_home()) == 3
    run(body)


# --- raw: what /v1 is for an API client ---------------------------------------------------------

def test_raw_goes_to_our_own_model_with_the_mark():
    async def body(servers):
        for stream in (False, True):
            r = await post({**ASK, "stream": stream})
            assert r.status_code == 200 and "x^2 and done." in r.text, r.text
        assert [r.headers["x-munin-own-model-only"] for r in servers.at_home()] == ["1", "1"]
        assert not servers.hosted()
    run(body)


def test_without_the_header_raw_is_as_ever():
    async def body(servers):
        for stream in (False, True):
            await post({**ASK, "stream": stream}, {})
        assert servers.hosted() == [(PROXY, "/v1/chat/completions")] * 2 and not servers.at_home()
        assert not [r for r in servers.wire if "x-munin-own-model-only" in r.headers]
    run(body)


def test_raw_is_refused_when_our_own_model_is_not_there():
    async def body(servers):
        for stream in (False, True):
            servers.own_is_down = True
            assert "next_start" not in refused(await post({**ASK, "stream": stream}))
            servers.own_is_down = False
            for servers.status in (404, 502, 503, 504):
                refused(await post({**ASK, "stream": stream}))
            servers.status = None
            for servers.fails in (httpx.ReadError("cut"), httpx.RemoteProtocolError("cut"), httpx.ConnectTimeout("t")):
                refused(await post({**ASK, "stream": stream}))
            servers.fails = None
            for servers.status in (400, 429, 500):        # it is there, and says this itself
                assert (await post({**ASK, "stream": stream})).status_code == servers.status
            servers.status = None
        assert not servers.hosted()
    run(body)


def test_a_stream_that_breaks_is_not_continued_by_anybody():
    class Cut(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices": [{"index": 0, "delta": {"content": "Once"}}]}\n\n'
            raise httpx.ReadError("cut")

    async def body(servers):
        answer = Watch.__call__

        def half(self, request):
            whole = answer(self, request)
            return httpx.Response(200, stream=Cut()) if request.url.path.endswith("/completions") else whole
        with patch.object(Watch, "__call__", half):
            r = await post({**ASK, "stream": True})
            assert "Once" in r.text and "hosted" not in r.text
            r = await post({**ASK, "persona": "chat", "stream": True})
            assert "Once" in r.text and errors(r), r.text
        assert servers.at_home() and not servers.hosted()
    run(body)


def test_the_refusal_says_when_the_model_returns():
    back = datetime(2027, 1, 3, 7, 0, tzinfo=timezone.utc)

    async def body(servers):
        servers.own_is_down = True
        with patch.object(main, "_in_maintenance_window", lambda *_: True), \
             patch.object(main, "_next_vllm_start", lambda *_: back), \
             patch.object(main, "_schedule_now", lambda *_: back - timedelta(hours=2)):
            for path, what in (("/api/chat/completions", ASK), ("/api/chat/completions", {**ASK, "persona": "chat"}),
                               ("/api/research/start", {"question": "q"})):
                r = await post(what, path=path)
                assert refused(r)["next_start"] == back.isoformat() and r.headers["retry-after"] == "7200"
    run(body)


def test_no_own_model_at_all():
    for env in ({"LLM_BASE_URL": "http://llm-claude:8000"}, {"LLM_PRIMARY_URL": "http://llm-claude:8000"},
                {"LLM_BASE_URL": "https://api.example.org", "LLM_HOSTED": "1"}):
        async def body(servers):
            for what in (ASK, {**ASK, "stream": True}, {**ASK, "persona": "chat"}):
                refused(await post(what), own_model.WISH_NO_MODEL)
            refused(await post({"question": "q"}, path="/api/research/start"), own_model.WISH_NO_MODEL)
            assert not servers.wire
        run(body, **env)


@contextmanager
def chat_model_at(url, **headers):
    """What the service has in memory when it starts with this LLM_BASE_URL."""
    default = replace(llm_roles._DEFAULT_PROFILE, url=url, headers=headers)
    with patch.object(main, "VLLM_URL", url), patch.object(main, "LLM_HEADERS", headers), \
         patch.object(llm_roles, "_DEFAULT_PROFILE", default), \
         patch.object(llm_roles, "_ROLES", {r: default for r in llm_roles.ROLES}):
        yield


def test_a_setup_from_1_0_0_with_a_provider_and_its_key():
    """Its .env has no LLM_HOSTED. The wish is refused, shared documents are as before, and the
    log says what to set."""
    async def body(servers):
        os.environ.pop("LLM_HOSTED", None)
        with chat_model_at(f"https://{API}", Authorization="Bearer k"), \
             patch.object(own_model.log, "warning") as warned:
            own_model.report()
            [start] = [c.args[0] % c.args[1:] for c in warned.call_args_list]
            assert all(x in start for x in ("LLM_API_KEY", "LLM_HOSTED=1", "LLM_HOSTED=0", "shared documents"))
            for what in (ASK, {**ASK, "stream": True}, {**ASK, "persona": "chat"}):
                warned.reset_mock()
                refused(await post(what), own_model.WISH_NO_MODEL)
                assert "LLM_HOSTED=0" in str(warned.call_args), "the refusal is explained in the log"
            refused(await post({"question": "q"}, path="/api/research/start"), own_model.WISH_NO_MODEL)
            assert not servers.wire
            shared = [{"type": "text", "text": "what is this?"},
                      {"type": "document", "document_id": doc(21), "filename": "secret.txt"}]
            await post({"persona": "chat", "messages": [{"role": "user", "content": shared}], "stream": True}, {})
            assert own.right.has(own.SECRET, servers.to(API)) and not servers.at_home()
    run(body, LLM_BASE_URL=f"https://{API}", LLM_API_KEY="k")


def test_an_own_server_with_a_key():
    async def body(servers):
        for what in (ASK, {**ASK, "persona": "chat", "stream": True}):
            r = await post(what)
            assert r.status_code == 200 and not errors(r)
        assert servers.at_home() and not servers.hosted()
    run(body, LLM_API_KEY="k", LLM_HOSTED="0")


def test_no_warning_at_the_start_without_a_reason():
    for env in ({}, {"LLM_HOSTED": "1"}, {"LLM_API_KEY": "k", "LLM_HOSTED": "0"}, {"LLM_API_KEY": "k", "LLM_HOSTED": "1"},
                {"LLM_API_KEY": "k", "LLM_BASE_URL": "http://llm-claude:8000"}):
        with patch.dict(os.environ, {"LLM_API_KEY": "", "LLM_HOSTED": "", **env}), \
             patch.object(own_model.log, "warning") as warned:
            own_model.report()
        assert not warned.called, env


# --- turns with a persona -----------------------------------------------------------------------

def test_a_turn_with_everything_that_follows_it():
    """Tools, the title, the memory proposal and the next turn's summary, all after the answer too."""
    async def body(servers):
        # His own file: with a shared one the chat would stay with our model for that reason.
        servers.calls = [("search_user_docs", {"query": "zebra enzyme", "document_id": doc(22)})]
        long = "What do we know about the zebra enzyme? " * 8
        with patch.object(chat_service, "ROUTER_ENABLED", True):
            r = await post({"persona": "munin", "messages": [{"role": "user", "content": long}], "stream": True})
        assert r.status_code == 200 and not errors(r), r.text
        await background()
        purposes = [json.loads(x.content)["messages"][0]["content"] for x in servers.at_home() if x.content]
        assert chat_context.TITLE_PROMPT in purposes, "the title was not asked for"
        assert len(purposes) >= 3 and not servers.hosted()
        assert all(x.headers["x-munin-own-model-only"] == "1" for x in servers.at_home())
        [conv] = {i for k, i in await own.marks() if k == "own_only"}
        # It does not stay with the chat: the next message without it goes where it always did.
        await post({"conversation_id": conv, "messages": [{"role": "user", "content": "and now?"}], "stream": True}, {})
        assert servers.hosted()
    run(body)


def test_projects_temporary_chats_and_old_conversations():
    async def body(servers):
        cid = await chat()
        say = {"messages": [{"role": "user", "content": "hi"}], "stream": True}
        for more in ({"conversation_id": cid}, {"persona": "chat", "ephemeral": True}, {"persona": "munin"}):
            assert not errors(await post({**say, **more}))
        assert servers.at_home() and not servers.hosted()
    run(body)


def test_a_turn_is_refused_before_it_changes_anything():
    async def body(servers):
        cid = await chat()
        old = await chat_store.add_message(cid, "user", "first")
        servers.own_is_down = True
        refused(await post({"conversation_id": cid, "replace_from": old["id"], "stream": True,
                            "messages": [{"role": "user", "content": "other"}]}))
        refused(await post({"persona": "chat", "messages": [{"role": "user", "content": "new"}]}))
        assert [r["content"] for r in await t.rows("SELECT content FROM messages")] == ["first"]
        assert not servers.hosted()
    run(body)


def test_a_model_that_stops_during_the_turn_ends_it_with_its_own_reason():
    async def body(servers):
        servers.calls = [("search_user_docs", {"query": "zebra", "top_k": 3})]
        answer = Watch.__call__

        def once(self, request):
            self.own_is_down = any(r.url.path.endswith("completions") for r in self.at_home())
            return answer(self, request)
        with patch.object(Watch, "__call__", once):
            r = await post({"persona": "chat", "messages": [{"role": "user", "content": "q"}], "stream": True})
        [error] = errors(r)
        assert (error["message"], error["reason"]) == (own_model.WISH_UNAVAILABLE, "own_model_unavailable")
        assert not servers.hosted()
    run(body)


@contextmanager
def roles_at(url, api_key=""):
    """Every role on another profile."""
    other = llm_roles.profile_from("big", url, {"MODEL_NAME": "big"}, api_key=api_key)
    with patch.object(llm_roles, "_ROLES", {r: other for r in llm_roles.ROLES}), \
         patch.object(llm_roles, "_ORCH", SimpleNamespace(**{**vars(llm_roles._ORCH), "personas": None})):
        yield


def test_no_role_gets_to_a_hosted_model():
    async def body(servers):
        for url, key in ((f"https://{API}", "k"), (f"http://{CLAUDE}:8000", ""), (f"http://{PROXY}:8000", "")):
            with roles_at(url, key):
                for down in (False, True):
                    servers.own_is_down = down
                    own_model._wished.set(True)
                    for role in llm_roles.ROLES:
                        ask = {"messages": [{"role": "user", "content": role}]}
                        before = len(servers.at_home())
                        try:
                            await vllm_client.vllm_post_json(ask, role=role)
                            await llm_roles.post_chat(role, ask, timeout=5)
                            assert not down
                        except (vllm_client.VLLMRequestError, httpx.ConnectError) as e:
                            assert down, e
                        try:
                            async with vllm_client.vllm_post_stream({**ask, "stream": True}, role=role) as lines:
                                async for _ in lines:
                                    pass
                            assert not down
                        except vllm_client.VLLMRequestError as e:
                            assert down and vllm_client.user_error_message(e)[1] == "own_model_unavailable"
                        assert len(servers.at_home()) > before
                    own_model._wished.set(False)
                servers.own_is_down = False
                r = await post({"persona": "chat", "messages": [{"role": "user", "content": "q"}], "stream": True})
                assert not errors(r)
        assert not servers.hosted()
    run(body)


def test_whose_model_a_role_has():
    def role(url, file=(), key="", general=""):
        with patch.object(database, "LLM_HEADERS", database.resolve_llm_headers({"LLM_API_KEY": general})):
            return llm_roles.profile_from("big", url, {"MODEL_NAME": "big", **dict(file)}, api_key=key)
    other, chat_url = f"https://{API}", "http://own-model:8000"
    told, mine = {"LLM_HOSTED": "1"}, {"LLM_HOSTED": "0"}
    for n, (p, setting, shared, wish) in enumerate((    # may it get shared text, and the wish?
            (role(other), "", True, True),              # no key: nobody can know, its file has to say it
            (role(other, told), "", False, False),
            (role(other, general="k"), "", True, False),        # shared text as before
            (role(other, general="k"), "0", True, False),       # that is about the chat model
            (role(other, mine, general="k"), "", True, True),
            (role(other, key="k"), "", False, False),
            (role(other, mine, key="k"), "", True, True),
            (role("http://llm-claude:8000", mine), "", False, False),
            (role(chat_url), "1", False, False),        # the chat model again
            (role(chat_url, general="k"), "0", True, True))):
        general = "k" if p.unsure and p.headers else ""
        with patch.dict(os.environ, {"LLM_HOSTED": setting, "LLM_API_KEY": general}):
            for wished, want in ((False, shared), (True, wish)):
                token = own_model._wished.set(wished)
                try:
                    assert bool(own_model.profiles([p])) is want, (n, wished)
                finally:
                    own_model._wished.reset(token)
    try:
        role(other, {"LLM_HOSTED": "maybe"})
        raise AssertionError("started")
    except ValueError as e:
        assert "'big'" in str(e) and "LLM_HOSTED" in str(e)


def test_a_role_with_the_general_key_in_a_turn_and_in_a_resumed_job():
    other = replace(llm_roles.profile_from("big", f"https://{API}", {"MODEL_NAME": "big"}),
                    headers={"Authorization": "Bearer k"})

    async def body(servers):
        with patch.object(llm_roles, "_ROLES", {r: other for r in llm_roles.ROLES}), \
             patch.object(deep_research_manager._dr, "deep_research", _research):
            assert not errors(await post({"persona": "chat", "messages": ASK["messages"], "stream": True}))
            r = await post({"question": "what?"}, path="/api/research/start")
            await background()
            deep_research_manager._tasks.clear()
            before = len(servers.at_home())
            with patch.object(deep_research_manager, "check_resumable", lambda *a: asyncio.sleep(0)):
                await post({"question": "what?", "resume_job_id": r.json()["job_id"]}, {}, path="/api/research/start")
            await background()
            assert len(servers.at_home()) > before and not servers.hosted()
    run(body, LLM_HOSTED="0", LLM_API_KEY="k")


def test_the_guard_at_a_hosted_address_is_left_out():
    async def check(url, wished):
        own_model._wished.set(wished)
        try:
            with patch.object(safeguard, "GUARD_URL", url):
                return await safeguard.check("text", policy=safeguard.ENFORCE, point="input")
        finally:
            own_model._wished.set(False)

    async def body(servers):
        recorded = []
        with patch.object(safeguard, "_record", lambda d, **k: recorded.append((d.action, k.get("error")))):
            for closed, want in ((False, "allow"), (True, "unavailable")):
                with patch.object(safeguard, "FAIL_CLOSED", closed):
                    for host in (CLAUDE, PROXY, "no-guard-here"):       # the last one is simply down
                        d = await check(f"http://{host}:8000", True)
                        assert d.action == want and recorded[-1] == (want, "stage1_unavailable"), host
            assert not servers.hosted()
            # An address nobody told us about gets the mark, so that a proxy of ours can refuse.
            for wished, mark in ((True, "1"), (False, None)):
                await check(f"http://{JUDGE}:8000", wished)
                assert servers.wire[-1].headers.get("x-munin-own-model-only") == mark
    run(body)


def test_the_helpers_of_a_turn():
    """Each on its own, with our model there and not: none of them may look for another one."""
    async def body(servers):
        cid = await chat()
        said = [{"id": "a", "role": "user", "content": "I work on ferritin."}, {"id": "b", "role": "assistant", "content": "Yes."}]
        for servers.own_is_down in (False, True):
            own_model._wished.set(True)
            for name, work in {
                    "title": lambda: chat_context.generate_title("a long question " * 9, "yes"),
                    "summary": lambda: chat_context.summarize_messages(cid, None, said),
                    "memory": lambda: memory_extract.extract_memories("I work on ferritin and like it", "Noted, thank you.", []),
                    "citations": lambda: citecheck._correct("See doi.", [], ["Smith 2020"]),
                    "safeguard": lambda: safeguard._stage2("M", "text", "en")}.items():
                before = len(servers.at_home())
                try:
                    with patch.object(safeguard, "STAGE2_URL", f"http://{JUDGE}:8000"):
                        await work()
                except Exception as e:      # each has its own way to fail
                    assert servers.own_is_down or name == "safeguard", (name, e)
                assert len(servers.at_home()) > before, name
            own_model._wished.set(False)
        assert not servers.hosted()
    run(body)


# --- work that goes on without the request ------------------------------------------------------

async def _research(question, **k):
    await llm_roles.post_chat("dr_lead", {"messages": [{"role": "user", "content": question}]}, timeout=5)
    return {"error": "enough"}


def test_deep_research_and_its_later_runs():
    async def body(servers):
        with patch.object(deep_research_agent, "deep_research", _research), \
             patch.object(deep_research_manager._dr, "deep_research", _research):
            cid = await chat()
            r = await post({"question": "what?", "conversation_id": cid}, path="/api/research/start")
            job = r.json()["job_id"]
            await background()
            assert len(servers.to(OWN)) == 1 and not servers.hosted()
            # After a restart somebody resumes it, without the header: the row knows.
            deep_research_manager._tasks.clear()
            with patch.object(deep_research_manager, "check_resumable", lambda *a: asyncio.sleep(0)):
                await deep_research_manager.start_job("what?", conversation_id=cid, user_email=BEN, resume_job_id=job)
            await background()
            assert len(servers.to(OWN)) == 2 and not servers.hosted()
            assert (await research_store.get_job(job, BEN))["own_model_only"] == 1
            assert ("own_only", cid) in await own.marks()
            r = await post({"question": "what?", "conversation_id": await chat()}, {}, path="/api/research/start")
            await background()
            assert servers.hosted() == [(PROXY, "/v1/chat/completions")]
    run(body)


def test_deep_research_is_refused_before_it_starts():
    async def body(servers):
        servers.own_is_down = True
        refused(await post({"question": "what?"}, path="/api/research/start"))
        assert not servers.hosted() and not deep_research_manager._tasks
    run(body)


def test_an_action_and_the_turn_after_it():
    """The user approves or rejects later, in the browser, without the header."""
    async def body(servers):
        for decide in ("approve", "reject"):
            for wished in (True, False):
                cid = await chat()
                await chat_store.add_message(cid, "user", "set A-100 to 5")
                own_model._wished.set(wished)
                args = ({"part_no": "A-100", "stock": 5}, {"part_no": "A-100", "stock": 6})
                rows = await actions.propose(cid, *args, user=BEN)
                own_model._wished.set(False)
                assert {r["own_model_only"] for r in rows} == {int(wished)}
                servers.wire.clear()
                # The model is only told when one of them ran.
                for row, what in zip(rows, ("approve", decide)):
                    r = await call("POST", f"/api/chats/{cid}/actions/{row['id']}/{what}", {},
                                   **{"X-Munin-Auth-Source": "browser"})
                    assert r.status_code < 300, r.text
                    await background()
                assert servers.wire and bool(servers.hosted()) is not wished, (decide, wished)
    run(body)


def test_the_note_for_the_weekly_review_is_no_shared_text():
    async def body(servers):
        cid = await chat()
        await post({"conversation_id": cid, "messages": [{"role": "user", "content": "q"}], "stream": True})
        await background()
        rows = [dict(r) for r in await t.rows("SELECT kind, id, user_email FROM shared_text")]
        assert rows == [{"kind": "own_only", "id": cid, "user_email": ""}]
        assert not await own_model.chat_is_marked(cid) and not await own_model.required()
        assert await chat_store.delete_conversation(cid, BEN)
        assert not await t.rows("SELECT 1 FROM shared_text")
    run(body)


if __name__ == "__main__":
    sys.exit(t.main(globals()))
