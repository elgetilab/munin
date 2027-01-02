"""Send the cases of answer_check_cases.py through whole chat turns and write down all
that comes of it: what the user sees, what is saved, what the model is told, which
registries are asked and what is counted.

    python answer_checks_probe.py out.json          # the code beside this folder
    MUNIN_APP=/other/backend/retrieval python answer_checks_probe.py out.json

data/answer_checks.json was written by the second form, with the code as it was before the
checks were split (ADR 0015, slice E5): commit 604a81c9. test_answer_checks.py compares.
"""
import asyncio
import json
import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
APP = os.environ.get("MUNIN_APP") or str(HERE.parent)
sys.path[:0] = [APP, str(HERE)]
os.environ["CHATS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "chats.db")
os.environ.update(MUNIN_PUBLIC_URL="https://search.lab.example", MUNIN_CONTACT_EMAIL="me@lab.example")
for name in ("MUNIN_SKILLS", "MUNIN_PRODUCT_NAME", "MUNIN_DOMAIN"):
    os.environ.pop(name, None)

import httpx  # noqa: E402
from answer_check_cases import CASES, REGISTRY  # noqa: E402

import chat_service  # noqa: E402
import chat_store  # noqa: E402
import metrics  # noqa: E402
import personas  # noqa: E402
import vllm_client  # noqa: E402

assert chat_service.__file__.startswith(APP), chat_service.__file__
for d in (personas.PERSONAS_DIR, "/app/personas", Path(APP).parents[1] / "shared" / "personas"):
    if Path(d).is_dir():
        personas.PERSONAS_DIR = d
        personas.load_personas()
        break

COUNTERS = ("phantom_url_total", "citation_claims_total", "citecheck_total", "claimed_action_total")
asked: list = []
told: list = []
logged: list = []
state: dict = {}


class Keep(logging.Handler):
    def emit(self, record):
        logged.append(record.getMessage())


for name in ("chat_service", "science_checks", "citecheck", "source_ledger"):
    log = logging.getLogger(name)
    log.addHandler(Keep(level=logging.WARNING))


def registry(request):
    url = httpx.URL(str(request.url))
    kind, doi = re.match(r"/(works|api/handles)/(.*)", url.path).groups()
    asked.append(f"{url.host} {doi}")
    answer = REGISTRY.get(doi.lower(), 404)
    if kind == "api/handles":
        return httpx.Response(200 if answer == "handle" else 404)
    if answer == "429":
        if asked.count(asked[-1]) == 1:
            return httpx.Response(429, headers={"retry-after": "0"})
        answer = REGISTRY["10.1000/fold.1"]
    if answer == "garbage":
        return httpx.Response(200, json={"message": {"author": "nobody", "issued": 3}})
    if isinstance(answer, dict):
        return httpx.Response(200, json={"message": answer})
    return httpx.Response(404 if answer == "handle" else answer)


class Client(httpx.AsyncClient):
    def __init__(self, **kw):
        super().__init__(**{**kw, "transport": httpx.MockTransport(registry)})


async def stream(messages, sampling, enable_tools=True, **kw):
    # What the model reads about sources, and every tool result.
    sources = re.findall(r"=== SOURCES.*?=== END SOURCES ===", str(messages[0]["content"]), re.S)
    told.append({"sources": sources, "tools": [m["content"] for m in messages if m.get("role") == "tool"],
                 "last": messages[-1]["content"] if messages[-1]["role"] == "user" else None})
    step = state["steps"].pop(0) if state["steps"] else {"text": ""}
    acc = chat_service._StreamAccumulator()
    if step.get("text"):
        acc.content_parts.append(step["text"])
        yield "token", {"content": step["text"]}, acc
    if state["breaks"] and not step.get("calls"):
        yield "error", {"message": state["breaks"]}, acc
        return
    for n, (tool, args, result) in enumerate(step.get("calls") or []):
        key = f"tc{len(told)}-{n}"
        state["results"][json.dumps([tool, args])] = result
        acc.tool_calls[n] = {"id": key, "name": tool, "arguments_raw": json.dumps(args)}
        yield "tool_call", {"id": key, "name": tool, "arguments": args}, acc
    acc.finish_reason = "tool_calls" if step.get("calls") else "stop"
    yield "usage", {}, acc


async def forced(messages, sampling, nudge, *a, **kw):
    told.append({"nudge": nudge})
    calls = state["forced"]
    if not calls:
        return None
    for tool, args, result in calls:
        state["results"][json.dumps([tool, args])] = result
    state["steps"] = [{"text": state["after_forced"]}]
    state["forced"] = None
    return [{"id": f"forced-{n}", "name": tool, "arguments": args} for n, (tool, args, _) in enumerate(calls)]


async def tool(name, args):
    return json.loads(json.dumps(state["results"][json.dumps([name, args])]))


async def post(body, **kw):
    told.append({"purpose": kw.get("purpose"), "messages": body["messages"], "max_tokens": body["max_tokens"]})
    if state["revised"] is None:
        raise vllm_client.VLLMRequestError("down")
    return {"choices": [{"message": {"content": state["revised"]}, "finish_reason": "stop"}]}


async def nothing(*a, **kw):
    return None


def counts() -> dict:
    return {f"{c} {' '.join(s.labels.values())}": s.value for c in COUNTERS
            for m in getattr(metrics, c).collect() for s in m.samples if s.name.endswith("_total")}


def same_every_time(value, ids):
    text = json.dumps(value, ensure_ascii=False, default=str)
    for n, one in enumerate(ids):
        text = text.replace(one, f"<id {n}>")
    text = re.sub(r'"(duration_ms|elapsed_ms|created_at|updated_at|first_turn)": [^,}]+', r'"\1": 0', text)
    return json.loads(text)


async def one(case: dict) -> dict:
    for seen in (asked, told, logged):
        seen.clear()
    if "citecheck" in sys.modules:
        sys.modules["citecheck"].cache_clear()
    os.environ["MUNIN_CITECHECK"] = case.get("citecheck", "warn")
    os.environ["MUNIN_SOURCE_LEDGER"] = "on" if case.get("ledger", True) else "off"
    before, ids, events = counts(), [], []
    conv = await chat_store.create_conversation(user_email="u1", persona="chat", title="t")
    state.update(results={}, breaks=case.get("breaks"), revised=case.get("revised"), forced=case.get("forced"),
                 after_forced=case.get("after_forced"))
    for turn in case["turns"]:
        state["steps"] = list(turn["steps"])
        async for e in chat_service.stream_chat_completion(
                user_email="u1", persona_id="chat", conversation_id=None if case.get("ephemeral") else conv["id"],
                ephemeral=bool(case.get("ephemeral")), user_message={"role": "user", "content": turn["user"]},
                rag_config=None):
            data = json.loads(e["data"])
            ids += [v for k, v in data.items() if k in ("stream_id", "id") and isinstance(v, str) and len(v) > 20]
            if e["event"] in ("token", "answer_revised", "error", "done"):
                events.append([e["event"], data])
    messages = (await chat_store.get_conversation(conv["id"], "u1"))["messages"]
    rows = await (await (await chat_store.get_db()).execute(
        "SELECT sid, kind, key, record FROM conversation_sources WHERE conversation_id = ? ORDER BY sid",
        (conv["id"],))).fetchall()
    ids = list(dict.fromkeys([conv["id"], *(str(m["id"]) for m in messages if len(str(m["id"])) > 8), *ids]))
    after = counts()
    return same_every_time({
        "events": events, "saved": messages, "sources": [list(r) for r in rows], "told": list(told),
        "asked": sorted(asked), "logged": list(logged),
        "counted": {k: v - before.get(k, 0) for k, v in after.items() if v != before.get(k, 0)}}, ids)


async def main() -> dict:
    await chat_store.init_db()
    with patch.object(chat_service, "_stream_vllm_once", stream), \
         patch.object(chat_service, "_force_required_tool_retry", forced), \
         patch.object(chat_service, "execute_mcp_tool", tool), \
         patch.object(chat_service, "ROUTER_ENABLED", False), \
         patch.object(chat_service.chat_context, "_maybe_precompact", nothing), \
         patch.object(chat_service.chat_context, "generate_title", nothing), \
         patch.object(vllm_client, "vllm_post_json", post), patch.object(httpx, "AsyncClient", Client):
        out = {}
        for case in CASES:
            assert case["name"] not in out, case["name"]
            out[case["name"]] = await one(case)
    await chat_store.close_db()
    return {"modules": sorted(m for m in ("bibref", "citecheck", "science_checks") if m in sys.modules), "cases": out}


if __name__ == "__main__":
    result = asyncio.run(main())
    Path(sys.argv[1]).write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", "utf-8")
