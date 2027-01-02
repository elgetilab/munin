"""search(mode="gather", target_n) on the inner loop (MUNIN_SEARCH_GATHER, Phase 3.6)."""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
RETRIEVAL = HERE.parent
sys.path.insert(0, str(RETRIEVAL))

import search_gather  # noqa: E402
import vllm_client  # noqa: E402
from mcp.tools import science_parts, search_agent  # noqa: E402
from source_ledger import Ledger  # noqa: E402

source_mod = importlib.import_module("mcp.tools.source")    # the package re-exports source()


def _call(name, args, i=0):
    return {"id": f"c{i}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def _reply(content="", calls=None):
    msg = {"content": content, **({"tool_calls": calls} if calls else {})}
    return {"choices": [{"message": msg}], "usage": {}, "model": "m"}


def _hit(i, **kw):
    h = {"source_type": "corpus_paper", "title": f"Paper {i}", "doi": f"10.1000/p{i}",
         "snippet": f"Excerpt of paper {i} as the corpus returned it.", "year": 2000 + i}
    h.update(kw)
    return h


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Stub the tiers (search_agent.search by query) and the gather model."""
    monkeypatch.setenv("MUNIN_SEARCH_GATHER", "on")
    monkeypatch.setattr(source_mod, "EXTRACT_DIR", str(tmp_path))
    monkeypatch.setattr("agent_trace.AGENT_TRACE_DIR", str(tmp_path / "traces"))
    by_query: dict = {}
    searched: list = []
    script: list = []
    roles: list = []

    async def fake_search(query, **kw):
        searched.append((query, kw))
        return {"ranked": by_query.get(query, []), "evidence": []} \
            if not isinstance(by_query.get(query), dict) else by_query[query]

    async def fake_model(body, **kw):
        roles.append(kw.get("role"))
        return script.pop(0) if script else _reply("DONE")
    monkeypatch.setattr(search_agent, "search", fake_search)
    monkeypatch.setattr(vllm_client, "vllm_post_json", fake_model)
    return by_query, searched, script, roles, tmp_path


def run(query, target_n=search_gather.TARGET_DEFAULT, **kw):
    return asyncio.run(search_gather.gather(query, target_n, **kw))


def test_reaches_target_n(env):
    by_query, searched, script, roles, tmp = env
    by_query["topic"] = [_hit(i) for i in range(3)]
    by_query["q2"] = [_hit(i) for i in range(2, 6)]          # 2 already seen
    by_query["q3"] = [_hit(i) for i in range(6, 12)]
    script += [_reply(calls=[_call("search", {"query": "q2"})]),
               _reply(calls=[_call("search", {"query": "q3"}, 1)])]
    out = run("topic", 8)
    assert out["found"] == 8 and out["complete"] and out["stopped"] == "target"
    assert out["queries"] == ["topic", "q2", "q3"]
    assert [i["doi"] for i in out["items"]] == [f"10.1000/p{i}" for i in range(8)]
    assert roles == ["gather", "gather"] and not script
    # the search kwargs ask for verbatim OA spans and pass the caller's tiers on
    assert all(kw["spans"] and kw["depth"] == "normal" for _, kw in searched)
    assert "Found 8 of 8" in out["note"] and "partial" not in out["note"]
    # the handle holds the list as rows, in the extract format compute reads
    blob = json.loads((tmp / f"{out['handle']}.json").read_text())
    assert out["handle"].startswith("ex_") and len(blob["rows"]) == 8
    assert blob["rows"][0]["doi"] == "10.1000/p0" and blob["provenance"]["queries"] == out["queries"]


def test_no_model_call_when_the_first_search_suffices(env):
    by_query, _, _, roles, _ = env
    by_query["topic"] = [_hit(i) for i in range(10)]
    out = run("topic", 5)
    assert out["found"] == 5 and out["complete"] and roles == []


def test_step_cap_returns_a_partial_list(env):
    by_query, _, script, roles, _ = env
    by_query["topic"] = [_hit(0)]
    for s in range(search_gather.MAX_STEPS + 2):
        by_query[f"q{s}"] = [_hit(100 + s)]
        script.append(_reply(calls=[_call("search", {"query": f"q{s}"}, s)]))
    out = run("topic", 20)
    assert out["stopped"] == "max_steps" and not out["complete"]
    assert len(roles) == search_gather.MAX_STEPS
    assert out["found"] == 1 + search_gather.MAX_STEPS
    assert "Found 7 of 20" in out["note"] and "partial" in out["note"]
    assert out["trace"]["outcome"] == "partial"


def test_repeated_query_is_refused_then_stuck(env):
    by_query, searched, script, _, _ = env
    by_query["topic"] = [_hit(0)]
    # a repeat is refused without running; the same refusal twice is "stuck"
    script += [_reply(calls=[_call("search", {"query": "Topic"})]),
               _reply(calls=[_call("search", {"query": "Topic"}, 1)])]
    out = run("topic", 5)
    assert out["stopped"] == "stuck" and len(searched) == 1 and out["queries"] == ["topic"]


def test_search_cap_ends_the_loop(env, monkeypatch):
    by_query, searched, script, roles, _ = env
    monkeypatch.setattr(search_gather, "MAX_SEARCHES", 3)
    by_query["topic"] = [_hit(0)]
    for s in range(5):
        by_query[f"q{s}"] = [_hit(10 + s)]
        script.append(_reply(calls=[_call("search", {"query": f"q{s}"}, s)]))
    out = run("topic", 10)
    assert out["stopped"] == "max_searches" and len(searched) == 3 and len(roles) == 2
    assert out["found"] == 3 and not out["complete"]


def test_dedupes_on_the_ledger_identity(env):
    by_query, _, script, _, _ = env
    by_query["topic"] = [
        _hit(1),
        _hit(1, doi="10.1000/P1", title="Paper 1 (preprint)"),         # same DOI, other case
        _hit(2, doi=None, url="https://doi.org/10.1000/p2", source_type="web"),
        _hit(2, title="Paper 2 again"),                              # DOI from the URL above
        _hit(3, doi=None),                                            # no key: not citable
        {"source_type": "web", "title": "Page", "url": "https://www.example.org/a/"},
        {"source_type": "web", "title": "Page", "url": "http://example.org/a"},
    ]
    script.append(_reply("DONE"))
    out = run("topic", 10)
    keys = [Ledger.source_of(i)[1] for i in out["items"]]
    assert keys == ["doi:10.1000/p1", "doi:10.1000/p2", "url:example.org/a"]
    assert out["found"] == 3 and out["stopped"] == "model_done"
    # every item gets its own ledger id when the chat loop annotates the result
    led = Ledger()
    ann = led.annotate(out)
    assert [i["sid"] for i in ann["items"]] == ["S1", "S2", "S3"]


def test_target_n_is_clamped(env):
    assert [search_gather.clamp_target(v) for v in (0, -3, 1, 12, "12", 50, None, "x")] \
        == [1, 1, 1, 12, 12, 20, 8, 8]
    by_query, _, _, _, _ = env
    by_query["topic"] = [_hit(i) for i in range(30)]
    assert run("topic", 100)["target_n"] == 20 and run("topic", 100)["found"] == 20
    assert run("topic", 0)["found"] == 1


def test_quotes_are_verbatim_spans(env):
    by_query, _, _, _, _ = env
    abstract = "We measured the rate constant of the reaction at room temperature."
    chunk = "Table 2 lists k = 3.1 per second for the wild type."
    by_query["topic"] = {"ranked": [
        _hit(1),
        {"source_type": "oa_paper", "title": "OA", "doi": "10.1000/oa", "year": 2020,
         "snippet": "TLDR written by a model.", "span": abstract},
        {"source_type": "oa_paper", "title": "OA no abstract", "doi": "10.1000/oa2",
         "snippet": "TLDR only.", "span": ""},
        {"source_type": "web", "title": "W", "url": "https://w.example/x",
         "snippet": "A <strong>web</strong>  snippet &amp; more."},
    ], "evidence": [{"quote": chunk, "ref": {"doi": "10.1000/P1"}}]}
    out = run("topic", 4)
    q = {i["title"]: i["quote"] for i in out["items"]}
    assert q == {"Paper 1": chunk, "OA": abstract, "OA no abstract": None,
                 "W": "A web snippet & more."}


def test_result_stays_small(env):
    by_query, _, _, _, _ = env
    long = "word " * 400
    by_query["topic"] = [_hit(i, snippet=long, title="A long title " * 8) for i in range(20)]
    out = run("topic", 20)
    out.pop("trace")
    text = json.dumps(Ledger().annotate(out), ensure_ascii=False)
    assert len(text) < 8000                     # TOOL_RESULT_CHAR_LIMIT: never cut
    assert all(i["quote"].endswith(" ...") and len(i["quote"]) <= 304 for i in out["items"])
    assert all(long.startswith(i["quote"][:-4]) for i in out["items"])


def _as_model_sees(out):
    import tool_result
    msg = tool_result.truncate_tool_result(
        tool_result.lean_result("search", Ledger().annotate(out)))
    return msg, json.loads(msg)


def test_whole_result_fits_with_long_titles_urls_and_queries(env):
    # web hits with long titles and URLs, non-ASCII (escaped by the tool message),
    # long model-written queries: the rendered result is never cut, and found
    # matches the items shown
    by_query, _, script, _, _ = env
    for s in range(6):
        q = f"q{s} " + " ".join(["very long query words"] * 20)
        by_query[q] = [{"source_type": "web", "title": "Ünïcödé títle " * 15,
                        "url": f"https://site{s}.example/{'path/' * 30}{i}",
                        "snippet": "Ä snippet " * 60} for i in range(4)]
        script.append(_reply(calls=[_call("search", {"query": q}, s)]))
    out = run("topic", 20)
    msg, seen = _as_model_sees(out)
    assert len(msg) <= search_gather.RESULT_CHARS and "_truncated" not in seen
    assert seen["found"] == len(seen["items"]) and all(i.get("sid") for i in seen["items"])
    assert 0 < seen["found"] < 20 and not seen["complete"] and seen["stopped"] == "size"
    assert "did not fit" in seen["note"] and "partial" in seen["note"]
    blob_rows = json.loads((env[4] / f"{out['handle']}.json").read_text())["rows"]
    assert len(blob_rows) == seen["found"]


def test_item_keeps_the_field_the_ledger_keyed_on(env):
    by_query, _, _, _, _ = env
    by_query["topic"] = [
        # a 3-digit registrant fails the DOI pattern: keyed and returned by URL
        {"source_type": "web", "title": "X", "url": "https://site/x", "doi": "10.123/abc"},
        {"source_type": "corpus_paper", "title": "Y", "paper_id": "p9", "snippet": "y"},
        _hit(1, doi="https://doi.org/10.1000/P1"),
    ]
    out = run("topic", 3)
    assert out["items"][0].get("url") == "https://site/x" and "doi" not in out["items"][0]
    assert out["items"][1]["paper_id"] == "p9"
    assert out["items"][2]["doi"] == "10.1000/p1"
    _, seen = _as_model_sees(out)
    assert [i["sid"] for i in seen["items"]] == ["S1", "S2", "S3"]


def test_note_mentions_sids_only_with_the_ledger(env, monkeypatch):
    by_query, _, _, _, _ = env
    by_query["topic"] = [_hit(1)]
    assert "sid" in run("topic", 1)["note"]
    monkeypatch.setenv("MUNIN_SOURCE_LEDGER", "off")
    assert "sid" not in run("topic", 1)["note"]


def test_first_search_error_is_returned(env):
    by_query, _, _, roles, _ = env
    by_query["topic"] = {"error": "search requires a non-empty query"}
    out = run("topic", 5)
    assert "error" in out and roles == []
    assert "error" in run("   ", 5)


def test_seeds_still_run_when_the_first_search_fails(env):
    by_query, searched, _, roles, _ = env
    by_query["topic"] = {"error": "expansion failed"}
    by_query["seed"] = [_hit(2)]
    out = run("topic", 1, seeds=["seed"])
    assert out["found"] == 1 and [q for q, _ in searched] == ["topic", "seed"] and roles == []
    by_query["seed"] = {"error": "down"}
    assert "error" in run("topic", 1, seeds=["seed"])


def test_public_roles_lists_gather_only_with_the_flag(monkeypatch):
    import llm_roles
    monkeypatch.delenv("MUNIN_SEARCH_GATHER", raising=False)
    assert "gather" not in llm_roles.public_roles()
    monkeypatch.setenv("MUNIN_SEARCH_GATHER", "on")
    assert "gather" in llm_roles.public_roles()


def test_seed_queries_run_before_the_loop(env):
    by_query, searched, _, roles, _ = env
    by_query["topic"] = [_hit(1)]
    by_query["seed"] = [_hit(2)]
    out = run("topic", 2, seeds=["topic", "seed"])
    assert out["queries"] == ["topic", "seed"] and out["found"] == 2 and roles == []


def test_spans_only_with_the_option():
    rows = [{"title": "T", "doi": "10.1/x", "tldr": "model text", "abstract": "real text"}]
    assert "span" not in science_parts._norm_oa(rows)[0]
    assert science_parts._norm_oa(rows, spans=True)[0]["span"] == "real text"


def test_dispatcher_flag_off_ignores_mode(monkeypatch):
    from mcp import dispatchers
    got: list = []

    async def fake(**kw):
        got.append(kw)
        return {"ranked": []}

    async def boom(*a, **kw):
        raise AssertionError("gather ran with the flag off")
    monkeypatch.setattr(dispatchers, "search", fake)
    monkeypatch.setattr(search_gather, "gather", boom)
    args = {"query": "x", "mode": "gather", "target_n": 5}
    monkeypatch.delenv("MUNIN_SEARCH_GATHER", raising=False)
    asyncio.run(dispatchers._search(dict(args)))
    assert got == [{"query": "x", "filters": None, "depth": "normal", "top_k": 10, "read": 0,
                    "language": None, "extra_queries": None}]
    monkeypatch.setenv("MUNIN_SEARCH_GATHER", "on")
    asyncio.run(dispatchers._search({"query": "x", "mode": "normal"}))
    assert len(got) == 2


# -- catalog: the flag decides whether mode/target_n exist --------------------------

_PROBE = r"""
import contextvars, json, os, sys, types
sys.path.insert(0, ".")
if os.environ.get("PROBE_STUB"):
    # the pre-gather baseline: other modules may use only enabled() with the flag off
    stub = types.ModuleType("search_gather")
    stub.enabled = lambda: False
    sys.modules["search_gather"] = stub
import asyncio
import capabilities, chat_service, personas
from mcp import executor
from mcp._dispatch import registered_names, verify_dispatch_registry
from mcp.schemas import CORE_TOOLS, MCP_TOOLS
from mcp.context import current_unlocked_tools
from mcp.tools.tool_search import tool_search
verify_dispatch_registry()
def schema(pid):
    def build():
        current_unlocked_tools.set(set())
        return chat_service._openai_tools_schema(personas.get_persona(pid) or {"id": pid, "params": {}})
    return contextvars.copy_context().run(build)
print(json.dumps({
    "tools": MCP_TOOLS,
    "core": sorted(CORE_TOOLS),
    "registered": sorted(registered_names()),
    "schemas": {p: schema(p) for p in ("chat", "code", "research")},
    "capabilities": capabilities._tool_one_liners(),
    "search": {q: [m["name"] for m in asyncio.run(tool_search(q)).get("matches", [])]
               for q in ("find papers on a topic", "literature list citations", "web search")},
}))
"""


def _probe(flag, stub=False):
    env = {k: v for k, v in os.environ.items() if k != "MUNIN_SEARCH_GATHER"}
    if stub:
        env["PROBE_STUB"] = "1"
    if flag is not None:
        env["MUNIN_SEARCH_GATHER"] = flag
    out = subprocess.run([sys.executable, "-c", _PROBE], cwd=str(RETRIEVAL), env=env,
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_catalog_flag_off_is_the_pre_gather_catalog():
    off, base, on_ = _probe(None), _probe(None, stub=True), _probe("on")
    assert json.dumps(off, sort_keys=True) == json.dumps(base, sort_keys=True)
    assert json.dumps(_probe("off"), sort_keys=True) == json.dumps(off, sort_keys=True)
    props = off["tools"]["search"]["inputSchema"]["properties"]
    assert "mode" not in props and "target_n" not in props
    # flag on: search gains mode and target_n and a sentence; nothing else changes
    s_on = on_["tools"]["search"]
    assert set(s_on["inputSchema"]["properties"]) - set(props) == {"mode", "target_n"}
    assert s_on["description"] == off["tools"]["search"]["description"] + search_gather.SCHEMA_NOTE
    rest = lambda d: {k: v for k, v in d["tools"].items() if k != "search"}  # noqa: E731
    assert json.dumps(rest(on_)) == json.dumps(rest(off))
    assert on_["core"] == off["core"] and on_["registered"] == off["registered"]
