"""Time and size limits (ADR 0008) and effect marks (ADR 0006) of tools.

A time limit can only fire while the event loop runs, so the second half checks
that tools which wait for a database, an encoder or a parser do it in a thread.
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("CHATS_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="munin-test-limits-"), "chats.db"))
import database  # noqa: E402
import document_access  # noqa: E402
import document_store  # noqa: E402
import tool_traits  # noqa: E402
from mcp import executor  # noqa: E402
from mcp import _dispatch  # noqa: E402
from mcp.schemas import GUIDE_TOOL, MCP_TOOLS  # noqa: E402
import mcp.tools.papers  # noqa: E402,F401
import mcp.tools.source  # noqa: E402,F401
from mcp.context import current_user_email  # noqa: E402

papers = sys.modules["mcp.tools.papers"]
source_mod = sys.modules["mcp.tools.source"]
BLOCK_S = 0.4


def _call(handler, traits, name="limit_probe"):
    with patch.dict(_dispatch._REGISTRY, {name: handler}), \
         patch.dict(tool_traits._EXTENSION_TOOLS, {name: traits}):
        return asyncio.run(executor.execute_mcp_tool(name, {}))


def _traits(effect="read", timeout_s=5, max_output=1000):
    return tool_traits.Traits(extension="t", effect=effect, timeout_s=timeout_s, max_output=max_output)


# --- marks ------------------------------------------------------------------

def test_every_core_tool_is_marked():
    known = set(MCP_TOOLS) | {GUIDE_TOOL["name"]}
    assert set(tool_traits._CORE) == known, set(tool_traits._CORE) ^ known
    for name, (effect, seconds) in tool_traits._CORE.items():
        assert effect in ("read", "workspace"), f"{name}: no core tool acts outside Munin"
        assert 30 <= seconds <= 900, name


def test_what_changes_something_is_not_marked_read():
    for name, spec in MCP_TOOLS.items():
        if spec.get("is_concurrency_safe") is False:
            assert tool_traits.effect(name) == "workspace", name
    assert MCP_TOOLS["compute"]["is_concurrency_safe"] is False   # one kernel with run_python


def test_an_unknown_tool_counts_as_external():
    assert tool_traits.effect("no_such_tool") == tool_traits.effect(None) == "external"


# --- limits -----------------------------------------------------------------

def test_a_slow_tool_is_stopped():
    stopped = []

    async def slow(args):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.append(1)
            raise

    seen = []
    t0 = time.monotonic()
    with patch.object(executor, "observe_tool", lambda n, o, d: seen.append(o)):
        read = _call(slow, _traits(timeout_s=0.1))
        write = _call(slow, _traits("workspace", timeout_s=0.1))
    assert time.monotonic() - t0 < 5 and stopped == [1, 1] and seen == ["timeout", "timeout"]
    assert read["timed_out"] and "within 0.1 seconds" in read["error"]
    assert "may still have been made" in write["error"] and "may still" not in read["error"]


def test_a_tools_own_timeout_is_an_ordinary_error():
    async def inner(args):
        raise TimeoutError("host did not answer")
    out = _call(inner, _traits())
    assert "host did not answer" in out["error"] and "timed_out" not in out


def test_cancelling_the_turn_is_not_a_timeout():
    async def slow(args):
        await asyncio.sleep(30)

    async def main():
        with patch.dict(_dispatch._REGISTRY, {"limit_probe": slow}), \
             patch.dict(tool_traits._EXTENSION_TOOLS, {"limit_probe": _traits(timeout_s=60)}):
            task = asyncio.create_task(executor.execute_mcp_tool("limit_probe", {}))
            await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                return "cancelled"
    assert asyncio.run(main()) == "cancelled"


def test_a_large_result_is_shortened():
    size = lambda r: len(json.dumps(r, separators=(",", ":")))  # noqa: E731

    async def big(args):
        return {"text": "x" * 50_000, "artifacts": [{"registered_artifact_id": "a1"}]}

    async def deep(args):
        return {"error": "it broke", "nested": {str(i): {"v": i} for i in range(5000)}}

    out = _call(big, _traits())
    assert size(out) <= 1000 and out["artifacts"] == [{"registered_artifact_id": "a1"}] and "_truncated" in out
    out = _call(deep, _traits())
    assert out["error"] == "it broke" and size(out) <= 1600

    async def small(args):
        return {"text": "fine"}
    assert _call(small, _traits()) == {"text": "fine"}


# --- blocking work runs in threads -------------------------------------------

class _Blocks:
    """Stands in for Neo4j, Qdrant and an encoder; every call blocks."""
    def session(self): return self
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def run(self, *a, **k): time.sleep(BLOCK_S); return []
    def get_collection(self, *a): time.sleep(BLOCK_S)
    def encode(self, *a): time.sleep(BLOCK_S); return SimpleNamespace(tolist=lambda: [0.0])
    def query_points(self, **k): time.sleep(BLOCK_S); return SimpleNamespace(points=[])
    def scroll(self, **k): time.sleep(BLOCK_S); return [], None


async def _longest_stall(coro) -> float:
    """Seconds the event loop stood still while ``coro`` ran."""
    worst, done = 0.0, False

    async def tick():
        nonlocal worst
        while not done:
            t = time.monotonic()
            await asyncio.sleep(0.01)
            worst = max(worst, time.monotonic() - t)
    ticker = asyncio.create_task(tick())
    await asyncio.sleep(0.02)
    await coro
    done = True
    await ticker
    return worst


def test_lookups_do_not_block_the_event_loop():
    b = _Blocks()

    async def none(*a, **k):
        return None

    def slow_path(doi):
        time.sleep(BLOCK_S)

    calls = {
        "get_citations": lambda: papers.get_citations("10.1/x"),
        "get_references": lambda: papers.get_references("10.1/x"),
        "get_author_papers": lambda: papers.get_author_papers("Doe"),
        "paper_lookup": lambda: papers.paper_lookup("10.1/x"),
        "get_paper_pdf": lambda: papers.get_paper_pdf("10.1/x"),
        "check_papers_availability": lambda: papers.check_papers_availability(["10.1/x"]),
        "source evidence": lambda: source_mod.source([], mode="evidence", question="what"),
        "search_user_docs": lambda: document_store.search_user_docs("q", "u1"),
        "list_documents": lambda: document_store.list_documents("u1"),
    }
    with patch.object(papers, "get_neo4j", lambda: b), patch.object(papers, "get_qdrant", lambda: b), \
         patch.object(papers, "get_pdf_path", slow_path), \
         patch.object(papers, "_paper_lookup_semantic_scholar", none), \
         patch.object(papers, "_paper_lookup_crossref", none), \
         patch.object(database, "get_qdrant", lambda: b), \
         patch.object(database, "get_paper_encoder", lambda: b), \
         patch.object(document_access, "get_qdrant", lambda: b), \
         patch.object(document_store, "get_doc_encoder", lambda name: b):
        current_user_email.set("u1")
        for name, call in calls.items():
            t0 = time.monotonic()
            stall = asyncio.run(_longest_stall(call()))
            assert time.monotonic() - t0 >= BLOCK_S, f"{name}: the blocking stand-in was not used"
            assert stall < BLOCK_S * 0.6, f"{name} blocked the event loop for {stall:.2f} s"


if __name__ == "__main__":
    failed = 0
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            try:
                _fn()
                print(f"[PASS] {_name}")
            except Exception as e:
                failed += 1
                print(f"[FAIL] {_name}: {type(e).__name__}: {e}")
    import chat_store
    asyncio.run(chat_store.close_db())      # the search opened it, and its thread keeps the process alive
    sys.exit(1 if failed else 0)
