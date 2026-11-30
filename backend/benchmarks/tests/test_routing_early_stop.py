"""Runner early stop (settled()) and concurrency: decisions match a full-turn
score, and an early stop cancels the turn on the backend."""
import asyncio
import json

import httpx

from munin_bench.routing import routing_eval as re_
from munin_bench.routing import run as run_mod
from munin_bench.routing.routing_eval import (
    Expected, RoutingEvalItem, ToolExpectation, settled, _stream_id,
)


def _item(**exp):
    return RoutingEvalItem(id="x", category="planning", query="q",
                           expected=Expected(**exp), rationale="r")


def _calls(*names, step=0):
    return [{"name": n, "arguments": {}, "step": step} for n in names]


def test_first_tool_settles_on_first_call():
    it = _item(first_tool="set_plan", reward_basis=["first_tool"])
    assert not settled(it, [], False)
    assert settled(it, _calls("search"), False)


def test_solo_waits_for_the_first_step_to_close():
    it = _item(first_tool="ask_clarification", solo=True)
    assert not settled(it, _calls("ask_clarification"), False)
    assert settled(it, _calls("ask_clarification"), True)


def test_forbidden_settles_only_on_violation():
    it = _item(forbidden_tools=["set_plan"], reward_basis=["forbidden"])
    assert not settled(it, _calls("web_search"), True)
    assert settled(it, _calls("web_search", "set_plan"), True)


def test_first_tool_with_forbidden_needs_violation_or_end():
    it = _item(first_tool="web_search", forbidden_tools=["deep_research"])
    assert not settled(it, _calls("web_search"), True)
    assert settled(it, _calls("web_search", "deep_research"), True)


def test_no_tool_settles_on_any_call():
    it = _item(no_tool=True)
    assert not settled(it, [], False)
    assert settled(it, _calls("web_search"), False)


def test_whole_turn_checks_never_settle_early():
    for exp in (
        dict(first_tool="a", required_tools=[ToolExpectation(name="a")]),
        dict(first_tool="a", abstain=True),
        dict(first_tool="a", soft_max_calls=3),
    ):
        assert not settled(_item(**exp), _calls("a", "b"), True)


def test_stream_id_from_sse_id_line():
    raw = "event: routing\nid: 3f2a-11ee-9c1d-0042-7\ndata: {}\n\n"
    assert _stream_id(raw) == "3f2a-11ee-9c1d-0042"
    assert _stream_id("event: token\ndata: hi\n\n") is None


def _sse(sid, frames, crlf=False, split=False):
    out = []
    for i, (ev, data) in enumerate(frames):
        out.append(f"id: {sid}-{i}\nevent: {ev}\ndata: {json.dumps(data)}\n\n")
    if crlf:  # what the server actually sends
        out = [c.replace("\n", "\r\n") for c in out]
    if split:  # cut each frame inside its final "\r\n\r\n"
        cut = []
        for c in out:
            cut += [c[:-3], c[-3:]]
        out = cut
    return out


class _Stream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.sent = 0

    async def __aiter__(self):
        for c in self.chunks:
            self.sent += 1
            yield c.encode()


def _transport(chunks, log):
    def handler(request):
        log.append((request.method, request.url.path))
        if request.url.path.endswith("/cancel"):
            return httpx.Response(204)
        return httpx.Response(200, stream=_Stream(chunks),
                              headers={"content-type": "text/event-stream"})
    return httpx.MockTransport(handler)


TURN = [
    ("routing", {"profile": "chat"}),
    ("tool_call", {"name": "search", "arguments": {"q": "x"}}),
    ("tool_result", {"name": "search"}),
    ("tool_call", {"name": "set_plan", "arguments": {}}),
    ("tool_result", {"name": "set_plan"}),
    ("token", {"text": "done"}),
]


def _run(item, early_stop, **sse):
    log = []
    chunks = _sse("abc-123", TURN, **sse)

    async def go():
        async with httpx.AsyncClient(transport=_transport(chunks, log)) as c:
            return await re_.run_item(c, "http://t", "e@x", item, early_stop=early_stop)
    return asyncio.run(go()), log


def test_early_stop_matches_full_turn_and_cancels():
    stopped = 0
    for exp in (
        dict(first_tool="set_plan", reward_basis=["first_tool"]),
        dict(forbidden_tools=["set_plan"], reward_basis=["forbidden"]),
        dict(forbidden_tools=["deep_research"], reward_basis=["forbidden"]),
        dict(first_tool="search", solo=True),
    ):
        it = _item(**exp)
        full, full_log = _run(it, False)
        early, early_log = _run(it, True)
        assert (full.passed, full.checks) == (early.passed, early.checks), exp
        assert not full.stopped_early
        assert ("POST", "/api/chat/completions/abc-123/cancel") not in full_log
        if early.stopped_early:
            stopped += 1
            assert ("POST", "/api/chat/completions/abc-123/cancel") in early_log
    # first_tool, the forbidden violation and solo stop early; the forbidden
    # item that is never violated reads the whole turn.
    assert stopped == 3


def test_run_all_concurrency_keeps_rep_order(monkeypatch):
    seen = []

    async def fake_run_item(client, base, email, it, persona="chat", early_stop=False):
        seen.append(it.id)
        await asyncio.sleep(0)
        return re_.ItemResult(item_id=it.id, passed=True, checks={})

    monkeypatch.setattr(run_mod, "run_item", fake_run_item)
    items = [_item(first_tool="a"), RoutingEvalItem(
        id="y", category="planning", query="q",
        expected=Expected(first_tool="a"), rationale="r")]
    out = asyncio.run(run_mod.run_all(items, "http://t", "e", 3, "chat", concurrency=4))
    assert set(out) == {"x", "y"}
    assert all(len(v) == 3 and all(r is not None for r in v) for v in out.values())
    assert len(seen) == 6


def test_early_stop_with_crlf_frames_split_across_chunks():
    it = _item(first_tool="set_plan", reward_basis=["first_tool"])
    for sse in (dict(crlf=True), dict(crlf=True, split=True)):
        full, _ = _run(it, False, **sse)
        early, log = _run(it, True, **sse)
        assert early.stopped_early, sse
        assert (full.passed, full.checks) == (early.passed, early.checks)
        assert ("POST", "/api/chat/completions/abc-123/cancel") in log
