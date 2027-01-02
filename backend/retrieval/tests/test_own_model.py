"""Text of a shared document never reaches a hosted model (own_model.py, ADR 0014). The model
servers are two addresses: the failover proxy, behind which Claude may answer, and our own.
Whatever a test does, no request to the proxy may have SECRET in it."""
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

os.environ["LLM_BASE_URL"] = "http://llm-failover:8000"
os.environ["LLM_PRIMARY_URL"] = "http://own-model:8000"
os.environ.pop("SAFEGUARD_STAGE2_URL", None)

import test_document_model_right as right  # noqa: E402
import test_document_sharing as sharing  # noqa: E402
from document_testing import ANN, BEN, DA, DS, chat_store, doc  # noqa: E402
import document_testing as t  # noqa: E402

import httpx  # noqa: E402

import artifact_store  # noqa: E402
import database  # noqa: E402
import chat_service  # noqa: E402
import deep_research_manager  # noqa: E402
import document_collections as DC  # noqa: E402
import llm_roles  # noqa: E402
import own_model  # noqa: E402
import research_store  # noqa: E402
import vision  # noqa: E402
import vllm_client  # noqa: E402
from hooks import HookContext, memory_extract  # noqa: E402
from mcp.tools import artifacts, chats, compute_agent, documents, equation, sandbox  # noqa: E402

source = importlib.import_module("mcp.tools.source")
SECRET, OPEN = right.SECRET, right.OPEN
PROXY, OWN = "llm-failover", "own-model"


class Servers:
    """Both model servers, and the sandbox. ``calls``: tools to call before the answer."""

    def __init__(self, box):
        self.box, self.sent, self.own_is_down, self.calls = box, [], False, []

    def to(self, host) -> list:
        return [body for h, body in self.sent if h == host]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/chat/completions"):
            return self.box(request) if request.url.host not in (PROXY, OWN) else httpx.Response(404)
        body = json.loads(request.content)
        self.sent.append((request.url.host, body))
        assert request.url.host in (PROXY, OWN), request.url
        assert request.url.host != PROXY or not right.has(SECRET, body), "shared text went to the proxy"
        if request.url.host == OWN and self.own_is_down:
            raise httpx.ConnectError("down")
        message = {"role": "assistant", "content": "x^2 and done."}
        if body.get("tools") and self.calls:
            name, args = self.calls.pop(0)
            message = {"role": "assistant", "content": None, "tool_calls": [
                {"index": 0, "id": f"tc{len(self.sent)}", "type": "function",
                 "function": {"name": name, "arguments": json.dumps(args)}}]}
        end = "tool_calls" if message.get("tool_calls") else "stop"
        if not body.get("stream"):
            return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": end}]})
        chunks = [{"choices": [{"index": 0, "delta": message}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": end}]}]
        return httpx.Response(200, text="".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n")


@contextmanager
def no_waiting():
    async def no_precompact(*a, **k):       # would outlive the test's database
        pass
    with patch.object(vllm_client, "BASE_DELAY_S", 0), patch.object(chat_service, "ROUTER_ENABLED", False), \
         patch.object(chat_service.chat_context, "_maybe_precompact", no_precompact):
        yield


def run(body):
    """Ann's files, some with SECRET: those are shared with Ben. The others are Ben's own."""
    async def go(box):
        t.use_check(False)
        for n in (22, 24, 26):
            os.makedirs(os.path.dirname(t.stored(BEN, doc(n))), exist_ok=True)
            os.rename(t.stored(ANN, doc(n)), t.stored(BEN, doc(n)))
        async with chat_store.write_txn() as db:
            await db.execute("UPDATE documents SET user_email = ? WHERE id IN (?,?,?)", (BEN, doc(22), doc(24), doc(26)))
        DA._in_every_index(lambda c: DA.get_qdrant().set_payload(c, {"user_email": BEN}, DA.search_filter(ANN, document_id=doc(22))))
        await sharing.shared(21, 23, 25, readers=[BEN])
        servers, real = Servers(box), right.httpx.AsyncClient

        def client(*a, **k):
            made = real(*a, **k)
            made._transport = httpx.MockTransport(servers)
            made._mounts = {}
            return made
        with patch.object(httpx, "AsyncClient", client), no_waiting():
            own_model._turn.set(None)
            research_store._tables_ready = False       # each test has a new database
            await body(servers)
    sharing.run(go, lambda go: right.run(go, check=False))


async def chat(user=BEN) -> str:
    return (await chat_store.create_conversation(user_email=user, persona="chat", title="t"))["id"]


async def turn(cid, content="what is it?", user=BEN, **kw) -> list:
    events = []
    async for e in chat_service.stream_chat_completion(
            user_email=user, persona_id="chat", conversation_id=cid,
            user_message={"role": "user", "content": content}, rag_config=None, **kw):
        events.append((e["event"], json.loads(e["data"])))
    return events


async def marks() -> set:
    return {(r["kind"], r["id"]) for r in await t.rows("SELECT kind, id FROM shared_text")}


# --- every way in ---------------------------------------------------------------------------

async def _ways(n_text, n_image, n_table) -> dict:
    """Every way the text or image of a document reaches the model, as a call to make."""
    async def followup():
        return await vision.build_view_attachment_followup(
            [{"name": "view_attachment", "result": {"document_id": doc(n_image), "filename": "x.png"}}], BEN)

    async def rows():
        with tempfile.TemporaryDirectory() as tmp, patch.object(compute_agent, "EXTRACT_DIR", tmp):
            Path(tmp, "h.json").write_text(json.dumps({"rows": [], "provenance": {"document_id": doc(n_table)}}))
            return await compute_agent._handle_withheld("h")

    async def exact():
        await DS.parsed(await DA.file_path(BEN, doc(n_text)))
        found = await documents.search_user_docs("zebra", mode="exact", document_id=doc(n_text))
        assert found["results"]

    def attach(block):
        return chat_service._resolve_user_content_images(content=[block], user_email=BEN, conversation_id="c", ephemeral=True)
    ref = [{"document_id": doc(n_text)}]
    return {
        "attached": lambda: attach({"type": "document", "document_id": doc(n_text), "filename": "x"}),
        "attached image": lambda: attach({"type": "image_url", "image_url": {"url": f"document:{doc(n_image)}"}}),
        "view": lambda: documents.view_attachment(doc(n_image)), "image again": followup,
        "equation": lambda: equation.transcribe_equation(doc(n_image)),
        "source": lambda: source.source(ref, mode="qa", question="zebra?"),
        "source text": lambda: source.source(ref, mode="text"),
        "search": lambda: documents.search_user_docs("zebra enzyme", document_id=doc(n_text)),
        "search files": lambda: documents.search_user_docs("zebra enzyme", document_id=doc(n_text), mode="files"),
        "search exact": exact,
        "code": lambda: right.bring(doc(n_table)), "rows for code": rows,
    }


def test_every_way_marks_the_chat_and_only_for_shared_documents():
    async def body(servers):
        for numbers, want in (((21, 23, 25), True), ((22, 24, 26), False)):
            for name, call in (await _ways(*numbers)).items():
                cid = await chat()
                with right.as_user(cid, BEN):
                    await call()
                    assert await own_model.chat_is_marked(cid) is want, (name, want)
                    assert await own_model.required() is want, (name, want)
        assert {h for h, _ in servers.sent} == {PROXY, OWN}
        # Names and counts are not text, and a search that finds none has none.
        cid = await chat()
        with right.as_user(cid, BEN):
            assert (await documents.list_documents())["shared_total"] == 3
            await documents.search_user_docs("nothing like it", mode="exact")
            await sandbox.drop_withheld_inputs(cid)
            assert not await own_model.chat_is_marked(cid)
        # The owner's own text is the owner's.
        cid = await chat(ANN)
        with right.as_user(cid, ANN):
            await documents.search_user_docs("zebra enzyme", document_id=doc(21))
            await documents.view_attachment(doc(23))
            assert not await own_model.chat_is_marked(cid)
    run(body)


def test_nothing_is_handed_out_when_the_mark_cannot_be_written():
    async def body(servers):
        async def broken(*a):
            raise OSError("disk full")
        with patch.object(own_model, "_mark", broken):
            for name, call in (await _ways(21, 23, 25)).items():
                with right.as_user(await chat(), BEN):
                    try:
                        got = await call()
                    except OSError:
                        continue
                    assert not right.has(SECRET, got) and "error" in json.dumps(got, default=str), (name, got)
        assert not servers.sent
    run(body)


# --- whole turns ------------------------------------------------------------------------------

def test_a_chat_with_shared_text_never_goes_to_the_proxy_again():
    async def body(servers):
        cid = await chat()
        await turn(cid)
        assert servers.sent and not servers.to(OWN), "nothing shared yet: as ever"
        servers.sent.clear()
        servers.calls = [("search_user_docs", {"query": "zebra enzyme", "top_k": 9})]
        await turn(cid)
        assert not right.has(SECRET, servers.to(PROXY)) and right.has(SECRET, servers.to(OWN))
        # The own model stops. The right ends too, but the text stays in the chat.
        await DC.share(ANN, (await DC.owned(ANN))[0]["id"], [])
        servers.sent.clear()
        servers.own_is_down = True
        events = await turn(cid)
        assert servers.sent and not servers.to(PROXY)
        [error] = [d for n, d in events if n == "error"]
        assert (error["message"], error["reason"]) == (own_model.UNAVAILABLE, "own_model_only")
        # Any other chat goes on.
        servers.sent.clear()
        other = await turn(await chat())
        assert servers.to(PROXY) and not servers.to(OWN) and not [d for n, d in other if n == "error"]
        servers.own_is_down = False
        servers.sent.clear()
        assert not [d for n, d in await turn(cid) if n == "error"]
        assert servers.to(OWN) and not servers.to(PROXY)
    run(body)


def test_an_attached_shared_document_in_the_first_turn():
    async def body(servers):
        block = [{"type": "text", "text": "what is this?"},
                 {"type": "document", "document_id": doc(21), "filename": "secret.txt"}]
        await turn(None, block)
        assert right.has(SECRET, servers.to(OWN)) and not servers.to(PROXY)
    run(body)


def test_a_temporary_chat_sends_its_history_again():
    async def body(servers):
        history = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
        await turn(None, ephemeral=True, prior_messages=history)
        assert not servers.to(OWN), "this user never got shared text"
        servers.sent.clear()
        servers.calls = [("search_user_docs", {"query": "zebra enzyme", "top_k": 9})]
        await turn(None, ephemeral=True)
        assert right.has(SECRET, servers.to(OWN)) and await marks() == {("user", BEN)}
        servers.sent.clear()
        history[1]["content"] = f"It says {SECRET}."
        await turn(None, ephemeral=True, prior_messages=history)
        assert servers.to(OWN) and not servers.to(PROXY)
        servers.sent.clear()
        await turn(None, ephemeral=True)
        assert not servers.to(OWN), "a new one has nothing yet"
    run(body)


# --- text that moves on ------------------------------------------------------------------------

def test_a_search_in_a_marked_chat_marks_this_one():
    async def body(servers):
        first, plain, second = await chat(), await chat(), await chat()
        await chat_store.add_message(first, "assistant", f"The buffer is {SECRET}.")
        await chat_store.add_message(plain, "assistant", "Something about ferritin.")
        with right.as_user(first, BEN):
            await own_model.mark(BEN)
        with right.as_user(second, BEN):
            await chats.search_past_conversations("ferritin")
            assert not await own_model.required()
            assert (await chats.search_past_conversations(SECRET))["results"]
            assert await own_model.chat_is_marked(second)
    run(body)


def test_a_file_saved_from_a_marked_chat_marks_the_next_one():
    async def body(servers):
        for shared in (True, False):
            cid, later = await chat(), await chat()
            with right.as_user(cid, BEN):
                if shared:
                    await own_model.mark(BEN)
                made = await artifact_store.create_artifact(
                    user_email=BEN, conversation_id=cid, title="notes", content="zebra enzyme notes", content_type="text/markdown")
                saved = await artifacts.save_artifact_to_documents(made["artifact_id"])
                assert saved.get("saved"), saved
            with right.as_user(later, BEN):
                await documents.search_user_docs("zebra enzyme notes", document_id=saved["document_id"])
                assert await own_model.chat_is_marked(later) is shared
    run(body)


def test_no_memory_is_proposed_from_a_marked_chat():
    async def body(servers):
        for shared in (False, True):
            cid = await chat()
            for role in ("user", "assistant"):
                await chat_store.add_message(cid, role, "I work on ferritin.")
            asked = []

            async def extract(*a, **k):
                asked.append(1)
                return []
            with right.as_user(cid, BEN), patch.object(memory_extract.memory_extract, "extract_memories", extract):
                if shared:
                    await own_model.mark(BEN)
                await memory_extract.extract_memories_at_turn_end(
                    HookContext(user_email=BEN, conversation_id=cid, persona_id=None), "done")
            assert bool(asked) is not shared
    run(body)


def test_deep_research_from_a_marked_chat():
    async def body(servers):
        async def research(question, **k):
            await llm_roles.post_chat("dr_lead", {"messages": [{"role": "user", "content": question}]}, timeout=5)
            return {"error": "enough"}
        for shared, host in ((False, PROXY), (True, OWN), (False, PROXY)):
            cid = await chat()
            if shared:
                with right.as_user(cid, BEN):
                    await own_model.mark(BEN)
            servers.sent.clear()
            with patch.object(deep_research_manager._dr, "deep_research", research):
                job = await deep_research_manager.start_job("what?", conversation_id=cid, user_email=BEN)
                await deep_research_manager._tasks[job]
            assert [h for h, _ in servers.sent] == [host]
    run(body)


def test_a_call_that_belongs_to_no_chat():
    async def ask():
        await vllm_client.vllm_post_json({"messages": []})

    async def body(servers):
        await ask()
        with right.as_user(None, BEN):
            await ask()
        assert not servers.to(OWN)
        with right.as_user(await chat(), BEN):
            await own_model.mark(BEN)
        servers.sent.clear()
        await ask()                         # whose it is, is not known
        with right.as_user(None, BEN):
            await ask()
        assert len(servers.to(OWN)) == 2 and not servers.to(PROXY)
        with right.as_user(None, ANN):      # she never got any
            await ask()
        assert len(servers.to(PROXY)) == 1
    run(body)


def test_deleting_the_chat_keeps_what_is_known_about_the_user():
    async def body(servers):
        one, two = await chat(), await chat()
        for cid in (one, two):
            with right.as_user(cid, BEN):
                await own_model.mark(BEN)
        for cid in (one, two):
            assert await chat_store.delete_conversation(cid, BEN)
        assert await marks() == {("user", BEN)}
    run(body)


# --- which address ------------------------------------------------------------------------------

def test_the_own_address():
    for env, want in (
            ({"LLM_BASE_URL": "http://llm-failover:8000", "LLM_PRIMARY_URL": "http://gpu:8000/"}, "http://gpu:8000"),
            ({"VLLM_URL": "http://llm-failover:8000"}, "http://host.docker.internal:8000"),
            ({"VLLM_URL": "http://llm-failover:8000", "LLM_PRIMARY_URL": "http://llm-failover:8000"}, None),
            ({"LLM_BASE_URL": "http://llm-failover:8000", "LLM_PRIMARY_URL": "http://llm-claude:8000"}, None),
            ({"LLM_BASE_URL": "http://llm-claude:8000", "VLLM_URL": "http://gpu:8000"}, None),
            ({"LLM_BASE_URL": "https://api.example.org", "LLM_HOSTED": "1"}, None),
            ({"LLM_BASE_URL": "http://gpu:8000", "LLM_HOSTED": "0"}, "http://gpu:8000"),
            ({"LLM_BASE_URL": "http://gpu:8000"}, "http://gpu:8000"), ({}, "http://127.0.0.1:8000")):
        assert own_model.address(env) == want, env


def test_llm_hosted_is_understood_or_stops_the_start():
    for raw, want in (("1", True), (" Yes ", True), ("0", False), ("off", False), ("", None), (None, None)):
        assert database.resolve_llm_hosted({} if raw is None else {"LLM_HOSTED": raw}) is want, raw
    for raw in ("2", "maybe", "hosted"):
        r = subprocess.run([sys.executable, "-c", "import database"], cwd=Path(own_model.__file__).parent,
                           env={**os.environ, "LLM_HOSTED": raw}, capture_output=True, text=True)
        assert r.returncode and "LLM_HOSTED=" in r.stderr and "to 0 when it is your own server" in r.stderr
    # A key alone changes nothing for shared text.
    assert own_model.address({"LLM_BASE_URL": "https://api.example.org", "LLM_API_KEY": "k"}) == "https://api.example.org"


def test_without_an_own_model_shared_text_is_withheld():
    async def body(servers):
        with patch.dict(os.environ, {"LLM_BASE_URL": "http://llm-claude:8000"}):
            for name, call in (await _ways(21, 23, 25)).items():
                cid = await chat()
                with right.as_user(cid, BEN):
                    got = await call() if name != "search exact" else None
                    assert not right.has(SECRET, got), name
            with right.as_user(await chat(), BEN):
                found = await documents.search_user_docs("zebra enzyme")
                assert right.has(OPEN, found) and not right.has(SECRET, found)
                assert [d["document_id"] for d in found["withheld"]] == [doc(21)]
                await own_model.mark(BEN)       # from before the change
                try:
                    await vllm_client.vllm_post_json({"messages": []})
                    raise AssertionError("sent")
                except vllm_client.VLLMRequestError as e:
                    assert vllm_client.user_error_message(e)[1] == "own_model_only"
        assert not [b for _, b in servers.sent if right.has(SECRET, b)]
    run(body)


def test_a_role_on_a_hosted_model_is_left_out():
    default = llm_roles.default_profile()
    hosted = llm_roles.profile_from("big", "https://api.example.org", {"MODEL_NAME": "big"}, api_key="k")
    second = llm_roles.profile_from("flash", "http://gpu:8003", {"MODEL_NAME": "flash"})
    claude = llm_roles.profile_from("c", "http://llm-claude:8000", {"MODEL_NAME": "c"})
    proxy = llm_roles.profile_from("p", "http://llm-failover:8000", {"MODEL_NAME": "p"})
    assert [p.url for p in own_model.profiles([hosted, claude, proxy, default])] == ["http://own-model:8000"]
    assert [p.url for p in own_model.profiles([second, default])] == ["http://gpu:8003", "http://own-model:8000"]


def test_model_calls_are_made_only_where_the_rule_is_asked():
    """vllm_client and llm_roles ask it. The others send what never has shared text."""
    fine = {"vllm_client.py", "llm_roles.py",
            "main.py",          # /v1: what an API client sends, with no tool or document of ours
            "safeguard.py"}     # its own small model, and the own model by address
    root = Path(own_model.__file__).parent
    found = {str(p.relative_to(root)) for p in root.rglob("*.py")
             if not {"tests", "evals"} & set(p.relative_to(root).parts)
             and re.search(r"""(post|stream|request)\([^)]*chat/completions|\+ ["']/v1/chat/completions|\}/v1/chat/completions""",
                           p.read_text("utf-8"))}
    assert found == fine, found


if __name__ == "__main__":
    sys.exit(t.main(globals()))
