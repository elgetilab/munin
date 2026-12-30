"""May a document be given to a language model (ADR 0014)? One user, two of each
kind of document, and an extension that withholds one: the user lists and opens
both, and no request to a model carries the withheld one's text or image."""
import asyncio
import base64
import importlib
import json
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import document_testing as t
from document_testing import ANN, BEN, DA, DS, doc, extension_loader, withhold_ext

import httpx  # noqa: E402

extension_loader.load_all("withhold_ext")
REGISTERED = list(extension_loader.document_checks)

import chat_service  # noqa: E402
import test_action_flow as flow  # noqa: E402  the scripted model
import vision  # noqa: E402
from mcp.context import current_conversation_id, current_user_email  # noqa: E402
from mcp.tools import documents, equation, latex, sandbox  # noqa: E402

source = importlib.import_module("mcp.tools.source")     # the package exports the function
compute_agent = importlib.import_module("mcp.tools.compute_agent")

SECRET, OPEN = "QZSECRET", "QZOPEN"
ROWS = "".join(f"{i},{i * 1.37:.3f}\n" for i in range(40))
FILES = {      # number: (file, content, kind)
    21: ("secret.txt", f"zebra enzyme {SECRET} buffer".encode(), "withheld"),
    22: ("open.txt", f"zebra enzyme {OPEN} buffer".encode(), "ok"),
    23: ("secret.png", t.PNG + SECRET.encode() * 3, "withheld"),
    24: ("open.png", t.PNG + OPEN.encode() * 3, "ok"),
    25: ("secret.csv", (f"time,{SECRET}\n" + ROWS).encode(), "withheld"),
    26: ("open.csv", (f"time,{OPEN}\n" + ROWS).encode(), "ok"),
}
CLOSED = [doc(n) for n, f in FILES.items() if f[2] == "withheld"]


def has(what: str, anything) -> bool:
    """Whether the text, or an image with these bytes, is in a request."""
    text = json.dumps(anything, ensure_ascii=False, default=str)
    images = [base64.b64encode(data).decode() for name, data, _ in FILES.values()
              if name.endswith(".png") and what.encode() in data]
    return what in text or any(i in text for i in images)


def text_of(content) -> str:
    return content if isinstance(content, str) else "\n".join(b.get("text", "") for b in content)


class Sandbox:
    """The sandbox service, as far as inputs go. A run prints every input file."""

    def __init__(self):
        self.inputs, self.requests, self.runs, self.broken = {}, [], 0, None
        self.replaced = {}      # path: ids of the files it had before

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append((request.method, path))
        if self.broken == request.method:
            return httpx.Response(405)
        if path.startswith("/inputs/"):
            if request.method == "POST":
                name = request.url.params["name"]
                if name in self.inputs:
                    self.replaced.setdefault(name, []).append(self.inputs[name][0])
                self.inputs[name] = (request.url.params.get("document_id"), request.content)
                return httpx.Response(200, json={"added": [{"path": name}]})
            if request.method == "DELETE":
                for p in json.loads(request.content)["paths"]:
                    del self.inputs[p]
                self.replaced.clear()
                return httpx.Response(200, json={"removed": []})
            return httpx.Response(200, json={"inputs": [
                {"path": p, "document_id": i, "earlier_ids": self.replaced.get(p, [])}
                for p, (i, _) in self.inputs.items()]})
        if request.method == "POST":
            self.runs += 1
            out = b"\n".join(d for _, d in self.inputs.values()).decode("latin-1")
            return httpx.Response(200, json={"stdout": out, "stderr": "", "log_tail": out, "artifacts": []})
        return httpx.Response(200, json={})


@contextmanager
def sandbox_service():
    box, real = Sandbox(), httpx.AsyncClient

    def client(*a, **k):
        return real(transport=httpx.MockTransport(box))
    with patch.object(httpx, "AsyncClient", client):
        yield box


@contextmanager
def as_user(cid=None, user=ANN):
    tokens = current_user_email.set(user), current_conversation_id.set(cid)
    try:
        yield
    finally:
        current_user_email.reset(tokens[0])
        current_conversation_id.reset(tokens[1])


async def put_into_p1(n):
    async with t.chat_store.write_txn() as db:
        await db.execute("UPDATE documents SET project_id = 'p1' WHERE id = ?", (doc(n),))
    await DS._embed_chunks([DS.Passage(f"zebra {SECRET}")], ANN, doc(n), "secret.txt", "t", project_id="p1")


def run(body, *, check=True):
    async def go():
        for n, (name, data, _) in FILES.items():
            with patch.object(DA.uuid, "uuid4", lambda n=n: SimpleNamespace(hex=doc(n)[4:])):
                _, path = await DA.new_document(ANN, name)
            Path(path).write_bytes(data)
            if name.endswith(".txt"):
                assert await DS._embed_chunks([DS.Passage(data.decode())], ANN, doc(n), name, "2026-11-01T00:00:00Z")
        t.use_check(check)
        withhold_ext.WITHHELD.update(CLOSED)
        with patch.object(vision, "model_sees_images", lambda: True), sandbox_service() as box:
            return await body(box)
    try:
        return t.run(go, store=False)
    finally:
        t.use_check(False)


def attached(*numbers) -> list[dict]:
    return [{"type": "text", "text": "what is this?"}] + [
        {"type": "document", "document_id": doc(n), "filename": FILES[n][0]} for n in numbers]


async def resolve(content, cid="c1"):
    return await chat_service._resolve_user_content_images(
        content=content, user_email=ANN, conversation_id=cid, ephemeral=False)


# --- the user -------------------------------------------------------------------------

def test_the_check_comes_from_the_extension():
    assert REGISTERED == [withhold_ext.may_go_to_model]


def test_the_user_lists_and_opens_both():
    async def body(box):
        assert {d["document_id"] for d in await DS.list_documents(ANN)} == {doc(n) for n in FILES}
        for n, (name, data, _) in FILES.items():
            assert Path(await DA.file_path(ANN, doc(n))).read_bytes() == data
        assert not withhold_ext.ASKED, "asked about what the user does"
        assert await DA.delete(ANN, doc(21)) and not withhold_ext.ASKED
    run(body)


# --- every path to a model ----------------------------------------------------------------

def test_attached_files():
    async def body(box):
        for numbers in ((21, 22), (25, 26), (23, 24)):
            withhold_ext.ASKED.clear()
            blocks, atts = await resolve(attached(*numbers))
            assert len(withhold_ext.ASKED) == 1, "one question for the whole message"
            assert not has(SECRET, blocks) and has(OPEN, blocks), numbers
            assert f"[Attached file: {FILES[numbers[0]][0]}. {DA.WITHHELD}]" in text_of(blocks)
            assert [a["document_id"] for a in atts] == [doc(n) for n in numbers], "the user's row keeps both"
        assert {i for i, _ in box.inputs.values()} == {doc(22), doc(24), doc(26)}, "none reached the sandbox"

        blocks, atts = await resolve([{"type": "image_url", "image_url": {"url": f"document:{doc(n)}"}}
                                      for n in (23, 24)])
        assert not has(SECRET, blocks) and has(OPEN, blocks) and DA.WITHHELD in text_of(blocks)
        assert atts[0]["content_type"] == "image/png"
    run(body)


def test_a_pasted_image():
    async def body(box):
        async def no(user, docs):
            return {d.id: False for d in docs}
        pasted = [{"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(FILES[23][1]).decode()}}]
        assert has(SECRET, (await resolve(pasted))[0])
        withhold_ext.behave["check"] = no
        blocks, atts = await resolve(pasted)
        assert not has(SECRET, blocks) and DA.WITHHELD in text_of(blocks)
        assert await DA.may_read(ANN, atts[0]["document_id"]), "stored for the user"
    run(body)


def test_list_and_search():
    async def body(box):
        with as_user():
            listed = await documents.list_documents()
            assert {d["document_id"] for d in listed["documents"] if d.get("withheld")} == set(CLOSED)
            assert listed["note_withheld"] == f"3 of these are withheld. {DA.WITHHELD}"
            found = await documents.search_user_docs("zebra enzyme")
        assert not has(SECRET, found) and has(OPEN, found)
        assert found["withheld"] == [{"document_id": doc(21), "filename": "secret.txt"}]
        assert found["note"].endswith(DA.WITHHELD)

        # Many withheld passages do not push out the others.
        await DS._embed_chunks([DS.Passage(f"zebra {SECRET} {i}") for i in range(30)], ANN, doc(21), "secret.txt", "t")
        found = await DS.search_user_docs("zebra", ANN, top_k=3)
        assert [h["document_id"] for h in found["results"]] == [doc(22)]

        # A project in which everything is withheld is not answered from elsewhere.
        await put_into_p1(21)
        found = await DS.search_user_docs("zebra", ANN, project_id="p1")
        assert (found["results"], found["sources_used"]) == ([], ["project"]) and found["withheld"]
    run(body)


def test_view_attachment_and_the_image_read_again():
    async def body(box):
        with as_user():
            no, yes = await documents.view_attachment(doc(23)), await documents.view_attachment(doc(24))
        assert no == {"error": DA.WITHHELD, "withheld": True, "document_id": doc(23), "filename": "secret.png"}
        assert "error" not in yes
        # Allowed when the tool ran, withdrawn before the image is read again.
        calls = [{"name": "view_attachment", "result": {"document_id": doc(n), "filename": FILES[n][0]}}
                 for n in (23, 24)]
        both = await vision.build_view_attachment_followup(calls, ANN)
        assert not has(SECRET, both) and has(OPEN, both)
        assert f"(view_attachment: secret.png. {DA.WITHHELD})" in text_of(both["content"])
        alone = await vision.build_view_attachment_followup(calls[:1], ANN)
        assert alone == {"role": "user", "content": f"(view_attachment: secret.png. {DA.WITHHELD})"}
    run(body)


def test_transcribe_equation_and_source():
    async def body(box):
        sent = []

        async def post_chat(role, body, **k):
            sent.append(body)
            return httpx.Response(200, json={"choices": [{"message": {"content": "x^2"}, "finish_reason": "stop"}]})
        with as_user(), patch.object(equation, "post_chat", post_chat), patch.object(source, "post_chat", post_chat):
            assert (await equation.transcribe_equation(doc(24)))["latex"] == "x^2"
            assert (await equation.transcribe_equation(doc(23)))["error"] == DA.WITHHELD
            for mode in ("summary", "qa", "findings", "extract"):
                before = len(sent)
                got = await source.source([{"document_id": doc(21)}], mode=mode, question="zebra?", schema=["a"])
                assert got["outcome"] == "withheld" and got["reason"] == DA.WITHHELD, (mode, got)
                assert got["ref_resolved"] == {"document_id": doc(21), "title": "secret.txt"}
                assert len(sent) == before
            await source.source([{"document_id": doc(22)}], mode="qa", question="zebra?")
        assert not has(SECRET, sent) and has(OPEN, sent)
    run(body)


def test_code_does_not_find_an_input_that_was_withdrawn():
    async def body(box):
        cid = (await t.chat_store.create_conversation(user_email=ANN, persona="chat", title="t"))["id"]
        withhold_ext.WITHHELD.clear()
        await resolve(attached(25, 26), cid)
        box.inputs["from before C1.csv"] = (None, b"1")
        withhold_ext.WITHHELD.add(doc(21))     # something else: nothing to remove but the unknown one
        columns = lambda: json.dumps(sandbox._retype._cols.get(cid), default=str)  # noqa: E731
        assert "secret.csv" in columns()
        with as_user(cid):
            out = await sandbox.run_python("print(1)")
            assert has(SECRET, out) and "from before C1.csv" in out["inputs_note"]
            assert "inputs_note" not in await sandbox.run_python("print(1)")
            withhold_ext.WITHHELD.update(CLOSED)
            out = await sandbox.run_python("print(1)")
            assert not has(SECRET, out) and has(OPEN, out)
            assert out["inputs_note"].startswith("Removed from inputs/ before this run: inputs/secret.csv.")
            assert "secret.csv" not in columns()

            for tool in (lambda: sandbox.edit_python([{"old": "1", "new": "2"}]),
                         lambda: latex.compile_latex(r"\documentclass{article}\begin{document}x\end{document}")):
                await sandbox.put_input(cid, "again.csv", FILES[25][1], document_id=doc(25))
                out = await tool()
                assert not has(SECRET, out) and "inputs/again.csv" in out["inputs_note"], out

            # An older sandbox, or none: the code does not run.
            for method in ("GET", "DELETE"):
                await sandbox.put_input(cid, "again.csv", FILES[25][1], document_id=doc(25))
                box.broken, runs = method, box.runs
                out = await sandbox.run_python("print(1)")
                assert out == sandbox._INPUTS_UNCHECKED and box.runs == runs
                box.broken = None
    run(body)


def test_a_withdrawn_input_that_another_file_replaced():
    """Its data can still be in the kernel's variables."""
    async def body(box):
        cid = "c1"
        withhold_ext.WITHHELD.clear()
        await sandbox.put_input(cid, "data.csv", FILES[25][1], document_id=doc(25))
        await sandbox.put_input(cid, "data.csv", FILES[26][1], document_id=doc(26))
        with as_user(cid):
            assert await sandbox.drop_withheld_inputs(cid) == {} and box.replaced, "both allowed: no restart"
            withhold_ext.WITHHELD.update(CLOSED)
            told = await sandbox.drop_withheld_inputs(cid)
            assert "same name" in told["inputs_note"] and "Removed" not in told["inputs_note"]
            assert box.requests[-1][0] == "DELETE" and list(box.inputs) == ["data.csv"]
            assert await sandbox.drop_withheld_inputs(cid) == {}, "one restart is enough"
    run(body)


def bring(*ids, code="print(1)"):
    return sandbox.run_python(code, document_ids=list(ids))


def test_code_reads_documents_of_earlier_chats():
    async def body(box):
        with as_user("c1"):
            out = await bring(doc(26))
            assert out["inputs_added"] == [{"document_id": doc(26), "filename": "open.csv", "paths": ["inputs/open.csv"]}]
            assert OPEN in out["stdout"] and box.inputs["open.csv"][0] == doc(26)
            # Again: it is there, so nothing is sent. By its name, as code calls it, too.
            sent = len([r for r in box.requests if r[0] == "POST" and "/inputs/" in r[1]])
            for name in (doc(26), "open.csv", "inputs/open.csv", "OPEN.csv"):
                assert (await bring(name, name))["inputs_added"][0]["paths"] == ["inputs/open.csv"]
            assert sent == len([r for r in box.requests if r[0] == "POST" and "/inputs/" in r[1]]) == 1
            assert "inputs_added" not in await sandbox.run_python("print(1)")
            assert "inputs_added" not in await bring(" ")
    run(body)


def test_no_code_runs_when_a_document_is_not_there_for_it():
    async def body(box):
        with as_user("c1"):
            out = await bring(doc(26), doc(25))
            assert DA.WITHHELD in out["error"] and not has(SECRET, out) and not box.runs and not box.inputs
            assert DA.WITHHELD in (await bring("secret.csv"))["error"]
            assert "no uploaded document" in (await bring("doc_nothing"))["error"]
            assert "at most" in (await bring(*map(str, range(11))))["error"]
            for bad in ({"a": 1}, [1]):
                assert "must be a list" in (await sandbox.run_python("1", document_ids=bad))["error"]
            box.broken = "GET"
            assert await bring(doc(26)) == sandbox._INPUTS_UNCHECKED
            assert not box.runs and not box.inputs
        # Another user's document looks like none, by id and by name.
        with as_user("c2", BEN):
            box.broken = None
            for name in (doc(26), "open.csv"):
                assert (await bring(name))["error"] == (await bring("doc_x"))["error"].replace("doc_x", name)
            assert not box.runs and not box.inputs
        with as_user("ephemeral-1"):
            assert (await bring(doc(26))).get("error") and not box.runs
    run(body)


def test_withheld_between_the_copy_and_the_run():
    async def body(box):
        real = sandbox.put_input

        async def put(*a, **k):
            out = await real(*a, **k)
            withhold_ext.WITHHELD.add(doc(26))
            return out
        with as_user("c1"), patch.object(sandbox, "put_input", put):
            out = await bring(doc(26))
        assert OPEN not in out["stdout"] and "Removed from inputs/" in out["inputs_note"] and not box.inputs
    try:
        run(body)
    finally:
        withhold_ext.WITHHELD.discard(doc(26))


def test_files_with_the_same_name_stay_apart():
    async def body(box):
        two = (await DS.upload_document("Open.csv", b"time,SECOND\n1,2\n", ANN))["document_id"]
        with as_user("c1"):
            out = await bring("open.csv")
            assert "2 documents are named" in out["error"] and out["error"].index(two) < out["error"].index(doc(26))
            out = await bring(doc(26), two)
            paths = [a["paths"][0] for a in out["inputs_added"]]
            assert paths == ["inputs/open.csv", f"inputs/Open_{two[4:]}.csv"]
            assert OPEN in out["stdout"] and "SECOND" in out["stdout"] and not box.replaced
            assert [a["paths"][0] for a in (await bring(two, doc(26)))["inputs_added"]] == paths[::-1]
    run(body)


def test_code_that_misses_an_upload_is_told_how_to_get_it():
    async def body(box):
        async def failed(*_):
            return {"stdout": "", "stderr": "", "artifacts": [],
                    "error": f"FileNotFoundError: [Errno 2] No such file or directory: '{name}'"}
        with as_user("c1"), patch.object(sandbox, "_exec", failed):
            name = "inputs/open.csv"
            assert f"document_ids=['{doc(26)}']" in (await sandbox.run_python("1"))["inputs_hint"]
            name = "inputs/other.csv"
            assert "inputs_hint" not in await sandbox.run_python("1")
        with as_user("c1", BEN), patch.object(sandbox, "_exec", failed):
            name = "inputs/open.csv"
            assert "inputs_hint" not in await sandbox.run_python("1")
    run(body)


def test_a_check_is_not_asked_without_the_project_when_the_index_fails():
    """No record yet: only the index knows the project a check may go by."""
    async def not_from_p(user, docs):
        return {d.id: d.project_id != "p1" for d in docs}

    class Broken:
        def scroll(self, *a, **k):
            raise ConnectionError("index down")

    async def body(box):
        await put_into_p1(21)
        async with t.chat_store.write_txn() as db:
            await db.execute("DELETE FROM documents WHERE id != ?", (doc(24),))
        DA._delete_points(ANN, doc(22))
        withhold_ext.behave["check"] = not_from_p
        ids = [doc(n) for n in (21, 22, 24)]
        for index in (Broken(), None):
            with patch.object(DA, "get_qdrant", lambda: index):
                assert await DA.model_status(ANN, ids) == {doc(21): "withheld", doc(22): "withheld", doc(24): "ok"}
                assert not has(SECRET, (await resolve(attached(21), ""))[0])
                assert await DA.file_path(ANN, doc(21)), "the user still opens it"
                t.use_check(False)
                assert await DA.model_status(ANN, ids) == dict.fromkeys(ids, "ok"), "no check, nothing to ask"
                t.use_check()
                withhold_ext.behave["check"] = not_from_p
        # With the index back, a document without points is one without a project.
        ids = ids[1:]
        assert await DA.model_status(ANN, ids) == dict.fromkeys(ids, "ok")
    run(body)


def test_compute():
    async def body(box):
        cid = (await t.chat_store.create_conversation(user_email=ANN, persona="chat", title="t"))["id"]

        async def code(*a, **k):
            return "print(1)"
        with as_user(cid), tempfile.TemporaryDirectory() as tmp, \
             patch.object(compute_agent, "EXTRACT_DIR", tmp), patch.object(compute_agent, "_vllm_code", code):
            for name, i in (("closed", doc(21)), ("open", doc(22)), ("gone", doc(77))):
                Path(tmp, f"{name}.json").write_text(json.dumps(
                    {"rows": [{"a": SECRET}], "schema": ["a"], "provenance": {"document_id": i}}))
            for name in ("closed", "gone"):
                out = await compute_agent.compute("plot it", data_handle=name)
                assert out["error"] == DA.WITHHELD and out["withheld"] and box.runs == 0
            assert (await compute_agent.compute("plot it", data_handle="open")).get("ran") and box.runs == 1
            await sandbox.put_input(cid, "again.csv", FILES[25][1], document_id=doc(25))
            out = await compute_agent.compute("plot it")
            assert "inputs/again.csv" in out["inputs_note"] and not has(SECRET, out)
    run(body)


# --- whole turns -----------------------------------------------------------------------------

def test_whole_turns_and_a_right_withdrawn_between_two():
    async def body(box):
        cid = (await t.chat_store.create_conversation(user_email=ANN, persona="munin", title="t"))["id"]
        look = [("view_attachment", {"document_id": doc(23)}), ("view_attachment", {"document_id": doc(24)}),
                ("search_user_docs", {"query": "zebra enzyme"}), ("list_documents", {}),
                ("run_python", {"code": "print(1)"})]
        withhold_ext.WITHHELD.clear()
        withhold_ext.WITHHELD.add(doc(21))
        with flow.model(("", look), ("Done.", [])) as m:
            await flow.turn(cid, attached(21, 25))
        first = json.dumps(m.prompts[0])
        assert DA.WITHHELD in first and FILES[21][1].decode() not in json.dumps(m.prompts)
        assert has(SECRET, m.prompts[1]), "the image and the input file are allowed so far"

        withhold_ext.WITHHELD.update(CLOSED)
        with flow.model(("", look), ("Done.", [])) as m:
            await flow.turn(cid, attached(23, 26))
        for prompt in m.prompts:
            # Text of the turn before stays in the chat (ADR 0014), so look behind it.
            new = prompt[max(n for n, p in enumerate(prompt) if "what is this?" in json.dumps(p["content"])):]
            assert not has(SECRET, new)
            assert not has(base64.b64encode(FILES[23][1]).decode(), prompt)
        assert has(OPEN, m.prompts[1]) and "Removed from inputs/" in json.dumps(m.prompts[1])
        assert json.dumps(m.prompts[1]).count(DA.WITHHELD) >= 3
        await flow.settled()
    run(body)


# --- a check that misbehaves --------------------------------------------------------------------

def test_anything_but_a_clear_yes_withholds():
    async def raises(user, docs):
        raise RuntimeError("host is down")

    async def hangs(user, docs):
        await asyncio.sleep(60)

    async def ignores_cancellation(user, docs):
        until = time.monotonic() + 0.5
        while time.monotonic() < until:
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                pass
        return {d.id: True for d in docs}

    async def blocks(user, docs):
        time.sleep(0.3)
        return {d.id: True for d in docs}

    async def quits(user, docs):
        raise asyncio.CancelledError

    def says(answer):
        async def check(user, docs):
            return answer(docs) if callable(answer) else answer
        return check

    async def body(box):
        ids = [doc(22), doc(24)]
        for check in (raises, hangs, ignores_cancellation, blocks, quits, says(None), says([doc(22), doc(24)]), says(True),
                      says({}), says(lambda ds: {d.id: "yes" for d in ds}), says(lambda ds: {d.id: 1 for d in ds}),
                      says(lambda ds: {d.filename: True for d in ds})):
            withhold_ext.behave["check"] = check
            started = time.monotonic()
            with patch.object(DA, "CHECK_LIMIT_S", 0.2):
                assert await DA.model_status(ANN, ids) == dict.fromkeys(ids, "withheld"), check
                assert time.monotonic() - started < 0.45, check
                blocks_, _ = await resolve(attached(22), "")
            assert not has(OPEN, blocks_)
        # Silent about one: only that one.
        withhold_ext.behave["check"] = says({doc(22): True})
        assert await DA.model_status(ANN, ids) == {doc(22): "ok", doc(24): "withheld"}
        # Several checks: all must agree.
        withhold_ext.behave.clear()
        extension_loader.document_checks.append(says(lambda ds: {d.id: d.id != doc(24) for d in ds}))
        assert await DA.model_status(ANN, ids) == {doc(22): "ok", doc(24): "withheld"}
        await asyncio.sleep(0.5)
    run(body)


def test_a_check_only_hears_of_what_the_user_may_read():
    async def body(box):
        await DS.upload_document("ben.txt", b"zebra of ben", BEN)
        [bens] = [d["document_id"] for d in await DS.list_documents(BEN)]
        withhold_ext.ASKED.clear()
        assert await DA.model_status(ANN, [bens, "..", doc(99), None]) == {
            bens: "missing", "..": "missing", doc(99): "missing"}
        assert not withhold_ext.ASKED, "never with an empty list"
        up = await DS.upload_document("p.txt", b"zebra", ANN, "c1", "p1")
        await DA.model_status(ANN, [bens, up["document_id"]])
        [(user, [asked])] = withhold_ext.ASKED
        assert (user, asked.id, asked.filename, asked.owner_id, asked.conversation_id, asked.project_id) == (
            ANN, up["document_id"], "p.txt", ANN, "c1", "p1")

        async def yes(user, docs):
            return {i: True for i in [bens, *(d.id for d in docs)]}
        withhold_ext.behave["check"] = yes
        assert await DA.model_path(ANN, bens) is None, "a check cannot say yes to a foreign document"
        try:
            withhold_ext.behave.clear()
            await DA.model_path(ANN, doc(21))
            raise AssertionError("a path to a withheld document")
        except DA.Withheld as e:
            assert (e.doc_id, e.filename) == (doc(21), "secret.txt")
    run(body)


# --- without a check --------------------------------------------------------------------------

def test_without_a_check_nothing_is_asked_or_added():
    async def body(box):
        cid = (await t.chat_store.create_conversation(user_email=ANN, persona="chat", title="t"))["id"]
        limits = []
        real = DA.query_points
        with as_user(cid), patch.object(DA, "query_points", lambda q, v, w, limit: limits.append(limit) or real(q, v, w, limit)):
            blocks, _ = await resolve(attached(21, 23, 25), cid)
            box.requests.clear()
            run_ = await sandbox.run_python("print(1)")
            tex = await latex.compile_latex(r"\documentclass{article}\begin{document}x\end{document}")
            told = [blocks, run_, tex, await documents.list_documents(), await documents.view_attachment(doc(23)),
                    await documents.search_user_docs("zebra enzyme", top_k=4)]
        assert has(SECRET, run_) and has(SECRET, tex)
        assert has(SECRET, blocks) and not withhold_ext.ASKED and limits == [4]
        assert "withheld" not in json.dumps(told) and "inputs_note" not in json.dumps(told)
        assert not [r for r in box.requests if r[1].startswith("/inputs/")], box.requests
    run(body, check=False)


if __name__ == "__main__":
    sys.exit(t.main(globals()))
