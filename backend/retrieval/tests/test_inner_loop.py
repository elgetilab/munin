"""The bounded inner tool loop (inner_loop, Phase 3.1)."""
from __future__ import annotations

import asyncio
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import inner_loop
import outside_text  # noqa: E402
import vllm_client  # noqa: E402
from inner_loop import InnerTool, run_inner_loop  # noqa: E402


def _call(name, args, i=0):
    return {"id": f"c{i}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def _reply(content="", tool_calls=None):
    msg = {"content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"choices": [{"message": msg}], "usage": {}, "model": "m"}


@pytest.fixture
def model(monkeypatch):
    """Script the model: a list of replies, one per call; records each body."""
    script: list = []
    bodies: list = []

    async def fake(body, **kw):
        bodies.append((copy.deepcopy(body), kw))    # the loop keeps appending to its list
        return script.pop(0)
    monkeypatch.setattr(vllm_client, "vllm_post_json", fake)
    return script, bodies


def _tool(name="add", fn=None):
    async def add(a, b):
        return {"sum": a + b}
    return InnerTool(name, "add two numbers",
                     {"type": "object", "properties": {"a": {"type": "number"},
                                                       "b": {"type": "number"}}},
                     fn or add)


def run(**kw):
    kw.setdefault("tools", [_tool()])
    return asyncio.run(run_inner_loop("repair", "sys", "task", **kw))


def test_a_direct_answer_ends_the_loop(model):
    script, bodies = model
    script.append(_reply("done"))
    r = run()
    assert (r.text, r.stopped, r.steps, r.calls) == ("done", "answer", 1, [])
    body, kw = bodies[0]
    assert kw["role"] == "repair" and body["tools"][0]["function"]["name"] == "add"
    assert body["messages"][0] == {"role": "system", "content": f"sys\n\n{outside_text.RULE}"}


def test_tool_results_go_back_to_the_model(model):
    script, bodies = model
    script += [_reply(tool_calls=[_call("add", {"a": 2, "b": 3})]), _reply("5")]
    r = run()
    assert r.stopped == "answer" and r.text == "5" and r.steps == 2
    assert r.calls[0]["result"] == {"sum": 5}
    tool_msg = bodies[1][0]["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["content"] == '<outside_text>\n{"sum": 5}\n</outside_text>'


def test_max_steps_bounds_the_loop(model):
    script, _ = model
    script += [_reply(tool_calls=[_call("add", {"a": i, "b": 1}, i)]) for i in range(5)]
    r = run(max_steps=3)
    assert r.stopped == "max_steps" and r.steps == 3 and len(r.calls) == 3


def test_a_repeated_identical_error_is_stuck(model):
    script, _ = model

    async def broken(a, b):
        raise RuntimeError("same failure")
    script += [_reply(tool_calls=[_call("add", {"a": 1, "b": 1})]) for _ in range(4)]
    r = run(tools=[_tool(fn=broken)], max_steps=6)
    assert r.stopped == "stuck" and r.steps == 2
    assert "same failure" in r.calls[0]["result"]["error"]


def test_bad_arguments_and_unknown_tools_are_reported_not_raised(model):
    script, _ = model
    bad_json = {"id": "x", "type": "function", "function": {"name": "add", "arguments": "{nope"}}
    script += [_reply(tool_calls=[bad_json, _call("mul", {}, 1)]), _reply("gave up")]
    r = run()
    assert "could not parse" in r.calls[0]["result"]["error"]
    assert "unknown tool 'mul'" in r.calls[1]["result"]["error"]
    assert r.stopped == "answer"


def test_the_agents_stop_check_ends_the_loop(model):
    script, _ = model
    script += [_reply(tool_calls=[_call("add", {"a": 1, "b": 1})]),
               _reply(tool_calls=[_call("add", {"a": 2, "b": 2}, 1)])]
    r = run(stop=lambda calls: calls[-1]["result"].get("sum") == 2)
    assert r.stopped == "stop" and r.steps == 1


def test_token_cap_and_model_errors(model, monkeypatch):
    script, _ = model
    assert run(token_cap=1).stopped == "token_cap"

    async def down(body, **kw):
        raise vllm_client.VLLMRequestError("unreachable", transient=True)
    monkeypatch.setattr(vllm_client, "vllm_post_json", down)
    r = run()
    assert r.stopped == "error" and "unreachable" in r.error


def test_long_results_are_cut_in_the_loop_context(model):
    script, bodies = model

    async def big():
        return "x" * (inner_loop.RESULT_CHARS + 500)
    tool = InnerTool("big", "d", {"type": "object", "properties": {}}, big)
    script += [_reply(tool_calls=[_call("big", {})]), _reply("ok")]
    r = run(tools=[tool])
    assert "500 more characters cut" in bodies[1][0]["messages"][-1]["content"]
    assert len(r.calls[0]["result"]) == inner_loop.RESULT_CHARS + 500
