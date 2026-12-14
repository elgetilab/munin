"""Harness hand-off hints (MUNIN_HANDOFF_HINTS, Phase 3.6): a web_fetch on a URL
an earlier web_search returned gets a note naming source on that URL."""
from __future__ import annotations

import ast
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("MUNIN_SOURCE_LEDGER", "off")   # not a ledger test

HERE = Path(__file__).resolve().parent
RETRIEVAL = HERE.parent
sys.path.insert(0, str(RETRIEVAL))
sys.path.insert(0, str(HERE))

import handoff_hints  # noqa: E402

URL = "https://example.org/paper/42"
OTHER = "https://elsewhere.net/page"


def _search(tid, urls):
    return ({"id": tid, "name": "web_search", "arguments": {"query": "q"}},
            {"id": tid, "name": "web_search",
             "result": {"results": [{"title": "t", "url": u, "snippet": "s"} for u in urls]}})


def _fetch(tid, url, result=None):
    return ({"id": tid, "name": "web_fetch", "arguments": {"url": url}},
            {"id": tid, "name": "web_fetch", "result": result or {"summary": "page"}})


def _step(turn, *pairs, decides="harness", source=True):
    calls = [c for c, _ in pairs]
    results = [r for _, r in pairs]
    return handoff_hints.after_tools(calls, results, turn, decides, lambda: source)


# -- the selector ------------------------------------------------------------------

def test_hint_on_fetch_of_a_returned_url():
    turn = handoff_hints.TurnHandoffs()
    assert _step(turn, _search("s1", [URL, OTHER])) == {}
    hints = _step(turn, _fetch("f1", URL))
    assert list(hints) == ["f1"]
    h = hints["f1"]
    assert "source(refs=" in h and json.dumps([{"url": URL}]) in h and 'mode="qa"' in h
    assert chr(0x2014) not in h and h.startswith("[Harness:")


def test_no_hint_for_a_url_not_in_results():
    turn = handoff_hints.TurnHandoffs()
    _step(turn, _search("s1", [URL]))
    assert _step(turn, _fetch("f1", "https://example.org/paper/43")) == {}


def test_once_per_url_per_turn():
    turn = handoff_hints.TurnHandoffs()
    _step(turn, _search("s1", [URL]))
    assert list(_step(turn, _fetch("f1", URL))) == ["f1"]
    assert _step(turn, _fetch("f2", URL + "/")) == {}           # same URL, normalised
    assert _step(turn, _fetch("f3", URL), _fetch("f4", URL)) == {}
    # a new turn starts fresh
    turn2 = handoff_hints.TurnHandoffs()
    _step(turn2, _search("s1", [URL]))
    assert list(_step(turn2, _fetch("f1", URL))) == ["f1"]


def test_two_fetches_of_one_url_in_one_step_hint_once():
    turn = handoff_hints.TurnHandoffs()
    _step(turn, _search("s1", [URL]))
    assert list(_step(turn, _fetch("f1", URL), _fetch("f2", URL))) == ["f1"]


def test_fetch_in_the_same_step_as_the_search_gets_no_hint():
    turn = handoff_hints.TurnHandoffs()
    assert _step(turn, _search("s1", [URL]), _fetch("f1", URL)) == {}
    assert list(_step(turn, _fetch("f2", URL))) == ["f2"]


def test_url_normalisation():
    turn = handoff_hints.TurnHandoffs()
    _step(turn, _search("s1", ["HTTPS://Example.ORG/paper/42/#sec2"]))
    hints = _step(turn, _fetch("f1", " https://example.org/paper/42 "))
    assert list(hints) == ["f1"] and json.dumps([{"url": URL}]) in hints["f1"]
    # the path keeps its case
    turn = handoff_hints.TurnHandoffs()
    _step(turn, _search("s1", ["https://example.org/Paper/42"]))
    assert _step(turn, _fetch("f1", URL)) == {}


def test_no_hint_when_the_fetch_failed_or_the_search_errored():
    turn = handoff_hints.TurnHandoffs()
    _step(turn, _search("s1", [URL]))
    assert _step(turn, _fetch("f1", URL, {"error": "blocked"})) == {}
    assert list(_step(turn, _fetch("f2", URL))) == ["f2"]      # not spent by the failure
    turn = handoff_hints.TurnHandoffs()
    handoff_hints.after_tools(
        [{"id": "s1", "name": "web_search", "arguments": {}}],
        [{"id": "s1", "name": "web_search", "result": {"error": "x", "results": [{"url": URL}]}}],
        turn, "harness", lambda: True)
    assert _step(turn, _fetch("f1", URL)) == {}


def test_no_hint_without_source():
    turn = handoff_hints.TurnHandoffs()
    _step(turn, _search("s1", [URL]))
    assert _step(turn, _fetch("f1", URL), source=False) == {}


def test_no_hint_when_the_model_decides():
    turn = handoff_hints.TurnHandoffs()
    _step(turn, _search("s1", [URL]))
    assert _step(turn, _fetch("f1", URL), decides="model") == {}
    assert list(_step(turn, _fetch("f1", URL), decides="harness")) == ["f1"]


def test_source_availability_is_only_checked_for_a_candidate():
    seen = []
    turn = handoff_hints.TurnHandoffs()
    handoff_hints.after_tools(*zip(*[_search("s1", [URL])]), turn, "harness",
                              lambda: seen.append(1) or True)
    handoff_hints.after_tools(*zip(*[_fetch("f1", OTHER)]), turn, "harness",
                              lambda: seen.append(1) or True)
    assert seen == []


def test_flag_values(monkeypatch):
    monkeypatch.delenv("MUNIN_HANDOFF_HINTS", raising=False)
    assert not handoff_hints.enabled()
    for v in ("off", "0", "", "no"):
        monkeypatch.setenv("MUNIN_HANDOFF_HINTS", v)
        assert not handoff_hints.enabled()
    for v in ("on", "1", "true", " ON "):
        monkeypatch.setenv("MUNIN_HANDOFF_HINTS", v)
        assert handoff_hints.enabled()


# -- the chat loop -----------------------------------------------------------------

def _drive(monkeypatch, flag, *, schema=None, decides=None):
    """A turn of web_search, web_fetch(URL), web_fetch(URL), web_fetch(OTHER),
    then an answer. Returns the messages the last model call saw."""
    import chat_service
    import llm_roles
    from chat_service import _StreamAccumulator
    import test_stream_error_persistence as harness

    if flag is None:
        monkeypatch.delenv("MUNIN_HANDOFF_HINTS", raising=False)
    else:
        monkeypatch.setenv("MUNIN_HANDOFF_HINTS", flag)
    if schema is not None:
        monkeypatch.setattr(chat_service, "_openai_tools_schema", lambda persona=None: schema)
    if decides is not None:
        monkeypatch.setattr(llm_roles, "_ORCH", llm_roles.OrchestratorConfig(decides=decides))

    steps = [("web_search", {"query": "q"}), ("web_fetch", {"url": URL}),
             ("web_fetch", {"url": URL}), ("web_fetch", {"url": OTHER})]
    seen: list = []

    async def fake_stream(*args: Any, **kwargs: Any):
        acc = _StreamAccumulator()
        seen.append(copy.deepcopy(kwargs.get("messages")))
        n = len(seen)
        if n > len(steps) or kwargs.get("enable_tools") is False:
            acc.content_parts.append("Answer.")
            acc.finish_reason = "stop"
            yield ("token", {"content": "Answer."}, acc)
            return
        name, args = steps[n - 1]
        acc.tool_calls[0] = {"id": f"tc{n}", "name": name, "arguments_raw": json.dumps(args)}
        acc.finish_reason = "tool_calls"
        yield ("tool_call", {"id": f"tc{n}", "name": name, "arguments": args}, acc)

    async def fake_run(tool_calls: list[dict], skip_results=None, **kw: Any):
        out = []
        for tc in tool_calls:
            if tc["name"] == "web_search":
                result = {"results": [{"title": "t", "url": URL, "snippet": "s"},
                                      {"title": "u", "url": "https://third.example/x", "snippet": "s"}]}
            else:
                result = {"url": tc["arguments"]["url"], "summary": "page text"}
            out.append({"id": tc["id"], "name": tc["name"], "result": result, "duration_ms": 1})
        return out

    harness._drive_stream_chat(fake_stream, fake_run, {})
    return seen[-1]


def _tool_contents(messages):
    return {m["tool_call_id"]: m["content"] for m in messages if m.get("role") == "tool"}


def test_loop_hint_on_first_fetch_only(monkeypatch):
    tools = _tool_contents(_drive(monkeypatch, "on"))
    assert set(tools) == {"tc1", "tc2", "tc3", "tc4"}
    assert tools["tc2"].endswith(handoff_hints.hint_text(URL))
    assert "[Harness:" not in tools["tc1"] + tools["tc3"] + tools["tc4"]


def test_loop_flag_off_is_byte_identical(monkeypatch):
    off = _drive(monkeypatch, None)
    assert all("[Harness:" not in json.dumps(m) for m in off)
    on = _drive(monkeypatch, "on")
    # the only difference with the flag on is the hint on tc2
    tools_on, tools_off = _tool_contents(on), _tool_contents(off)
    assert tools_on["tc2"] == f"{tools_off['tc2']}\n\n{handoff_hints.hint_text(URL)}"
    strip = [dict(m, content=tools_off["tc2"]) if m.get("tool_call_id") == "tc2" else m for m in on]
    assert json.dumps(strip, sort_keys=True) == json.dumps(off, sort_keys=True)


def test_loop_no_hint_without_source(monkeypatch):
    schema = [{"type": "function", "function": {"name": "web_fetch", "parameters": {}}}]
    msgs = _drive(monkeypatch, "on", schema=schema)
    assert all("[Harness:" not in json.dumps(m) for m in msgs)


def test_loop_no_hint_when_the_model_decides(monkeypatch):
    msgs = _drive(monkeypatch, "on", decides="model")
    assert all("[Harness:" not in json.dumps(m) for m in msgs)


# -- the flag leaves the catalog alone -----------------------------------------------

_PROBE = r"""
import contextvars, json, os, sys, types
sys.path.insert(0, ".")
if os.environ.get("PROBE_STUB"):
    # the pre-hints baseline: with the flag off only enabled() and the inert
    # TurnHandoffs() may be used
    stub = types.ModuleType("handoff_hints")
    stub.enabled = lambda: False
    stub.TurnHandoffs = lambda: None
    sys.modules["handoff_hints"] = stub
import capabilities, chat_service, personas
from mcp._dispatch import registered_names
from mcp.schemas import CORE_TOOLS, MCP_TOOLS
from mcp.context import current_unlocked_tools
def schema(pid):
    def build():
        current_unlocked_tools.set(set())
        return chat_service._openai_tools_schema(personas.get_persona(pid) or {"id": pid, "params": {}})
    return contextvars.copy_context().run(build)
print(json.dumps({
    "tools": MCP_TOOLS, "core": sorted(CORE_TOOLS), "registered": sorted(registered_names()),
    "schemas": {p: schema(p) for p in ("chat", "code", "research")},
    "capabilities": capabilities._tool_one_liners(),
}, sort_keys=True))
"""


def _probe(flag, stub=False):
    env = {k: v for k, v in os.environ.items() if k != "MUNIN_HANDOFF_HINTS"}
    if stub:
        env["PROBE_STUB"] = "1"
    if flag is not None:
        env["MUNIN_HANDOFF_HINTS"] = flag
    out = subprocess.run([sys.executable, "-c", _PROBE], cwd=str(RETRIEVAL), env=env,
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    return out.stdout.strip().splitlines()[-1]


def test_catalog_is_the_same_with_the_flag_off_on_and_stubbed():
    off = _probe(None)
    assert off == _probe(None, stub=True)
    assert off == _probe("on")


# Every use of handoff_hints outside its module, other than enabled() and the
# inert TurnHandoffs(), sits under `if handoff_hints.enabled():`.
def _is_enabled_test(node):
    return any(isinstance(n, ast.Attribute) and n.attr == "enabled"
               and isinstance(n.value, ast.Name) and n.value.id == "handoff_hints"
               for n in ast.walk(node))


def test_uses_are_behind_the_flag():
    tree = ast.parse((RETRIEVAL / "chat_service.py").read_text())
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    uses = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name) and n.value.id == "handoff_hints"
            and n.attr not in ("enabled", "TurnHandoffs")]
    assert uses
    for n in uses:
        p, guarded = n, False
        while p in parents:
            child, p = p, parents[p]
            if isinstance(p, ast.If) and child is not p.test and _is_enabled_test(p.test):
                guarded = True
                break
        assert guarded, f"chat_service.py:{n.lineno} handoff_hints.{n.attr} is not behind enabled()"
