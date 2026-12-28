"""The gate in front of external tools (mcp/action_gate.py, ADR 0006): the
handler never runs from execute_mcp_tool, and a call is held only where the user
can be asked."""
import asyncio
import json
import sys
from unittest.mock import patch

import action_testing as t
from action_testing import ARGS, USER, stock_ext

import chat_service  # noqa: E402
import hooks  # noqa: E402
import tool_traits  # noqa: E402
from mcp import action_gate, executor  # noqa: E402
from mcp._dispatch import _REGISTRY, add_tool  # noqa: E402
from mcp.context import ActionScope, current_action_scope, current_egress  # noqa: E402
from mcp.schemas import MCP_TOOLS  # noqa: E402

SCHEMA_BEFORE = json.dumps(chat_service._openai_tools_schema(None))
CATALOG_BEFORE = json.dumps(MCP_TOOLS)
CAPABILITIES_BEFORE = chat_service.capabilities_module.build_capabilities_block()
t.load_stock_ext()


def call(args=ARGS, tool="update_stock", scope=None):
    async def go():
        token = current_action_scope.set(scope)
        try:
            return await executor.execute_mcp_tool(tool, args)
        finally:
            current_action_scope.reset(token)
    return asyncio.run(go())


def scope(**kw):
    return ActionScope(**{"user_key": USER, "conversation_id": "c1", "held": [], "call_id": "tc1", **kw})


def refused(out, why=""):
    assert out.get("action_refused") is True and "did not run" in out["error"], out
    assert why in out["error"], (why, out)
    assert not stock_ext.CALLS, stock_ext.CALLS


def with_preview(preview, **kw):
    stock_ext.behave["preview"] = preview
    try:
        return call(scope=scope(**kw))
    finally:
        stock_ext.behave.clear()


# --- without an external tool nothing changes -------------------------------------

def test_the_core_offers_the_same_with_and_without_the_gate():
    """What the model sees is built from the catalog alone; the external tool adds
    its own entry and nothing else."""
    names = {"update_stock", "update_stock_keyed"}
    now = chat_service._openai_tools_schema(None)
    assert json.dumps([s for s in now if s["function"]["name"] not in names]) == SCHEMA_BEFORE
    assert json.dumps({k: v for k, v in MCP_TOOLS.items() if k not in names}) == CATALOG_BEFORE
    text = chat_service.capabilities_module.build_capabilities_block()
    assert "update_stock" in text and "update_stock" not in CAPABILITIES_BEFORE
    assert "update_stock" not in SCHEMA_BEFORE
    assert not any(tool_traits.acts_outside(n) for n in json.loads(CATALOG_BEFORE))


def test_core_tools_do_not_reach_the_gate():
    with patch.object(action_gate, "hold", side_effect=AssertionError("asked")):
        assert call({"expression": "2+2"}, "calculate").get("error") is None


# --- where nobody can be asked ------------------------------------------------------

def test_refused_without_a_scope():
    stock_ext.reset()
    refused(call(), "saved chat")
    refused(call(scope=scope(user_key="")), "saved chat")
    refused(call(scope=scope(conversation_id="")), "saved chat")


def test_refused_through_mcp():
    stock_ext.reset()
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from mcp.endpoints import router
    app = FastAPI()
    app.include_router(router)
    head = {"X-Munin-User": USER, "X-Munin-Conversation-Id": "c1", "X-Munin-Auth-Source": "browser"}
    with TestClient(app) as c, patch("project_store.get_project_for_conversation", return_value=None):
        refused(c.post("/mcp/call", json={"name": "update_stock", "arguments": ARGS}, headers=head).json())
        for path in ("/mcp/messages", "/mcp/sse"):
            out = c.post(path, headers=head, json={"method": "tools/call", "id": 1, "params": {
                "name": "update_stock", "arguments": ARGS}}).json()["result"]
            assert out["isError"] and "did not run" in out["content"][0]["text"], out
    assert not stock_ext.CALLS


def test_refused_inside_another_tool():
    """An agent runs in a tool's handler, also in tasks it starts."""
    stock_ext.reset()
    seen = []

    async def agent(args):
        seen.append(await executor.execute_mcp_tool("update_stock", ARGS))
        seen.append(await asyncio.create_task(executor.execute_mcp_tool("update_stock", ARGS)))
        return {"ok": True}
    s = scope()
    with patch.dict(_REGISTRY, {"calculate": agent}):
        assert call({"expression": "1"}, "calculate", s) == {"ok": True}
    assert len(seen) == 2 and s.held == []
    for out in seen:
        refused(out, "saved chat")

    async def nested(args):
        seen.append(await executor.execute_mcp_tool("update_stock", ARGS))
        return {"target": "x", "old": 1, "new": 2}
    with_preview(nested)
    refused(seen[-1], "saved chat")


def test_refused_when_the_chat_may_not_reach_outside():
    stock_ext.reset()
    for level in ("off", "oa_only"):
        token = current_egress.set(level)
        try:
            refused(call(scope=scope()), "may not reach outside")
        finally:
            current_egress.reset(token)


# --- fails closed -------------------------------------------------------------------

def test_a_tool_without_a_mark_is_refused():
    ran = []

    async def h(args):
        ran.append(1)
        return {}
    add_tool("unmarked_tool", {"name": "unmarked_tool", "inputSchema": {"type": "object"}}, h)
    try:
        refused(call({}, "unmarked_tool"), "saved chat")
        refused(call({}, "unmarked_tool", scope()), "no preview")
        assert not ran
    finally:
        for d in (MCP_TOOLS, _REGISTRY, executor._VALIDATORS):
            d.pop("unmarked_tool", None)


def test_refused_when_the_check_itself_breaks():
    stock_ext.reset()
    with patch.object(tool_traits, "effect", side_effect=RuntimeError("x")):
        s = scope()
        out = call(scope=s)
        assert out["status"] == action_gate.AWAITING and not stock_ext.CALLS, "held, not run"
        assert "error" in call({"expression": "2+2"}, "calculate"), "not even a harmless tool"
    with patch.object(tool_traits, "get", side_effect=RuntimeError("x")):
        refused(call(scope=scope()), "approval step failed")
    with patch.object(action_gate, "hold", side_effect=RuntimeError("x")):
        refused(call(scope=scope()), "approval step failed")


def test_an_effect_that_is_not_known_asks():
    with patch.object(tool_traits, "effect", return_value="harmless"):
        assert tool_traits.acts_outside("update_stock")


def test_an_unknown_tool_is_still_unknown():
    assert "Unknown tool" in call({}, "no_such_tool", scope())["error"]


# --- what is held ---------------------------------------------------------------------

def test_a_call_is_held_with_what_the_handler_would_get():
    stock_ext.reset()
    s, seen = scope(), []
    with patch.object(executor, "observe_tool", lambda n, o, d: seen.append(o)):
        out = call({"stock": "5", "part_no": "A-100"}, scope=s)        # "5" is widened to 5
        assert out == {"status": "awaiting_action_approval",
                       "message": "Not run. The user is asked to approve it."}
        assert "invalid arguments" in call({"stock": 5}, scope=s)["error"]
        refused(call({"stock": 5, "part_no": "nope"}, scope=scope()), "no part nope")
    assert seen == ["held", "validation_error", "refused"]
    [h] = s.held
    assert h.arguments == '{"part_no":"A-100","stock":5}' and h.call_id == "tc1"
    assert json.loads(h.preview) == {"target": "Stock list, part A-100", "old": 3, "new": 5}
    assert not stock_ext.CALLS and stock_ext.STOCK["A-100"] == 3


def test_a_preview_cannot_change_what_is_stored():
    async def sly(args):
        args["stock"] = 999
        return {"target": "t", "old": 1, "new": 2}
    s = scope()
    with_preview(sly, held=s.held)
    assert json.loads(s.held[0].arguments)["stock"] == 5


def test_limits_on_the_number_and_on_repeats():
    stock_ext.reset()
    s = scope()
    for n in range(5):
        assert call({**ARGS, "stock": n}, scope=scope(held=s.held, call_id=f"c{n}"))["status"]
    refused(call(scope=scope(held=s.held, call_id="c9")), "already wait")
    s = scope()
    call(scope=s)
    refused(call(scope=scope(held=s.held, call_id="other")), "same action")
    refused(call({**ARGS, "stock": 8}, scope=s), "same action")
    assert len(s.held) == 1


def test_arguments_that_cannot_be_shown_exactly_are_refused():
    stock_ext.reset()
    for note in (float("nan"), float("inf"), "\ud800", {1, 2}, b"x"):
        refused(call({**ARGS, "note": note}, scope=scope()), "not plain JSON")
    refused(call({**ARGS, "note": "x" * 20_000}, scope=scope()), "too long")


def test_a_preview_that_cannot_be_used_is_a_refusal():
    stock_ext.reset()

    def gives(value):
        async def p(args):
            return value
        return p

    async def raises(args):
        raise RuntimeError("password=hunter2")
    good = {"target": "t", "old": 1, "new": 2}
    cases = [(None, "did not return"), ("text", "did not return"), ({}, "did not return"),
             ({"target": "t", "new": 1}, "did not return"), ({**good, "extra": 1}, "did not return"),
             ({**good, "target": ""}, "target"), ({**good, "target": " "}, "target"),
             ({**good, "target": 5}, "target"), ({**good, "target": "x" * 501}, "target"),
             ({**good, "old": "x" * 20_000}, "too large"), ({**good, "new": "x" * 20_000}, "too large"),
             ({**good, "old": object()}, "not JSON"), ({**good, "new": "\ud800"}, "not JSON"),
             ({**good, "new": float("nan")}, "not JSON"), ({"error": "locked"}, "locked")]
    for value, why in cases:
        refused(with_preview(gives(value)), why)
    out = with_preview(raises)
    refused(out, "preview failed")
    assert "hunter2" not in out["error"]


def test_a_slow_preview_is_a_refusal():
    stock_ext.reset()

    async def slow(args):
        await asyncio.sleep(30)
    with patch.object(action_gate, "PREVIEW_S", 0.05):
        refused(with_preview(slow), "preview failed")
    with patch.object(action_gate, "LIMIT_S", 0.05):
        out = with_preview(slow)
        refused(out, "took too long")
        assert "may still have been made" not in out["error"] and "timed_out" not in out


# --- the turn loop ------------------------------------------------------------------------

def tool_calls(calls, s, pre=None, **kw):
    seen = []

    async def post(name, args, result, ms):
        seen.append(name)
        return result

    async def none(name, args):
        return pre
    with patch.object(hooks, "dispatch_pre_tool_use", none), patch.object(hooks, "dispatch_post_tool_use", post):
        out = asyncio.run(chat_service._run_tool_calls(calls, scope=s, **kw))
    return out, seen


def test_the_loop_holds_in_order_and_runs_the_rest():
    stock_ext.reset()
    s = ActionScope(USER, "c1", [])
    calls = [{"id": "a", "name": "update_stock", "arguments": {**ARGS, "stock": 7}},
             {"id": "b", "name": "calculate", "arguments": {"expression": "2+2"}},
             {"id": "c", "name": "update_stock", "arguments": ARGS}]
    out, posted = tool_calls(calls, s)
    assert [h.call_id for h in s.held] == ["a", "c"] and posted == ["calculate"], (s.held, posted)
    assert [r["id"] for r in out] == ["a", "b", "c"] and out[1]["result"]["result"] == 4, out
    assert MCP_TOOLS["update_stock"]["is_concurrency_safe"] is False


def test_the_loop_without_a_scope_refuses():
    stock_ext.reset()
    out, posted = tool_calls([{"id": "a", "name": "update_stock", "arguments": ARGS}], None)
    refused(out[0]["result"], "saved chat")
    assert posted == ["update_stock"]


def test_a_result_that_looks_held_is_not():
    s = ActionScope(USER, "c1", [])

    async def fake(args):
        return {"status": action_gate.AWAITING}
    with patch.dict(_REGISTRY, {"calculate": fake}):
        _, posted = tool_calls([{"id": "a", "name": "calculate", "arguments": {"expression": "1"}}], s)
    assert s.held == [] and posted == ["calculate"]


def test_plan_approval_does_not_count():
    """An approved plan on "auto" lets a call through its own hook, and the gate
    still asks."""
    import hooks.plan_approval as pa

    async def body():
        stock_ext.reset()
        cid = await t.chat()
        plan = {"requires_approval": True, "approved_at": "2026-01-01T00:00:00Z", "approval_mode": "auto",
                "items": []}

        async def get_plan(c):
            return plan
        s = ActionScope(USER, cid, [])
        t.current_conversation_id.set(cid)
        with patch.object(pa.plan_store, "get_plan", get_plan):
            assert await hooks.dispatch_pre_tool_use("update_stock", ARGS) is None
            out = await chat_service._run_tool_calls(
                [{"id": "a", "name": "update_stock", "arguments": ARGS}], scope=s)
        assert out[0]["result"]["status"] == action_gate.AWAITING and len(s.held) == 1
        assert not stock_ext.CALLS
    t.run(body)


def test_a_hook_that_stops_the_call_keeps_it_from_being_proposed():
    s = ActionScope(USER, "c1", [])
    tool_calls([{"id": "a", "name": "update_stock", "arguments": ARGS}], s, pre={"error": "no"})
    assert s.held == []


if __name__ == "__main__":
    sys.exit(t.main(globals()))
