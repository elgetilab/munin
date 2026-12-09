"""
Wrap-up after a call that thought until its output cap (uf-f0127, 2026-12-09).

Qwen4 at effort high sometimes spends the whole 16,384-token output on the
<think> trace: finish_reason "length", no text, no tool call. The wrap-up then
ran with the same settings and did the same, so the answer was empty (4 of 7
runs). The wrap-up after such a call now carries a thinking cap.

    docker exec munin-retrieval python /app/tests/test_wrap_up_thinking.py
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import traceback
from pathlib import Path

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import chat_service  # noqa: E402
import database  # noqa: E402


def _check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(': ' + detail) if detail and not ok else ''}")
    return bool(ok)


def test_budget_only_after_a_runaway() -> bool:
    f = chat_service._wrap_up_thinking_budget
    cases = [
        (("length", ""), chat_service.WRAP_UP_THINKING_BUDGET),
        (("length", "  \n"), chat_service.WRAP_UP_THINKING_BUDGET),
        (("length", "partial answer"), None),
        (("stop", ""), None),
        ((None, ""), None),
        (("tool_calls", ""), None),
    ]
    bad = [(a, f(*a), want) for a, want in cases if f(*a) != want]
    return _check("wrap-up budget only after length with no text", not bad, repr(bad))


def test_override_never_loosens_the_deployment_budget() -> bool:
    saved = database.LLM_THINKING_BUDGET
    try:
        database.LLM_THINKING_BUDGET = 0
        a = chat_service._call_thinking_budget(2048)
        database.LLM_THINKING_BUDGET = 8192
        b = chat_service._call_thinking_budget(2048)
        database.LLM_THINKING_BUDGET = 1024
        c = chat_service._call_thinking_budget(2048)
        d = chat_service._call_thinking_budget(None)
    finally:
        database.LLM_THINKING_BUDGET = saved
    return _check("override is the tighter of the two, None keeps the deployment's",
                  (a, b, c, d) == (2048, 2048, 1024, None), repr((a, b, c, d)))


def _bodies(thinking_budget, toggle=True, configured=0):
    sent = []
    lines = ["data: " + json.dumps({"choices": [{"delta": {"content": "ok"}}]}),
             "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
             "data: [DONE]"]

    @contextlib.asynccontextmanager
    async def fake_stream(body, purpose=None, **kw):
        sent.append(dict(body))

        async def it():
            for ln in lines:
                yield ln
        yield it()

    real = chat_service.vllm_post_stream
    saved = (database.LLM_THINKING_TOGGLE, database.LLM_THINKING_BUDGET)
    chat_service.vllm_post_stream = fake_stream
    database.LLM_THINKING_TOGGLE, database.LLM_THINKING_BUDGET = toggle, configured
    try:
        async def go():
            async for _ in chat_service._stream_vllm_once(
                messages=[{"role": "user", "content": "hi"}], sampling={},
                enable_tools=False, purpose="chat_wrap_up",
                thinking_budget=thinking_budget):
                pass
        asyncio.run(go())
    finally:
        chat_service.vllm_post_stream = real
        database.LLM_THINKING_TOGGLE, database.LLM_THINKING_BUDGET = saved
    return sent


def test_call_carries_the_budget() -> bool:
    sent = _bodies(2048)
    got = sent[0].get("thinking_token_budget") if sent else None
    return _check("a capped call sends thinking_token_budget", got == 2048, repr(got))


def test_uncapped_call_unchanged() -> bool:
    sent = _bodies(None)
    return _check("no override and no deployment budget sends no budget",
                  bool(sent) and "thinking_token_budget" not in sent[0], repr(sent[:1]))


def test_toggle_off_sends_nothing() -> bool:
    sent = _bodies(2048, toggle=False)
    return _check("passthrough gate off: no budget field even when capped",
                  bool(sent) and "thinking_token_budget" not in sent[0], repr(sent[:1]))


TESTS = [
    test_budget_only_after_a_runaway,
    test_override_never_loosens_the_deployment_budget,
    test_call_carries_the_budget,
    test_uncapped_call_unchanged,
    test_toggle_off_sends_nothing,
]


def main() -> int:
    failed = 0
    for fn in TESTS:
        try:
            if not fn():
                failed += 1
        except Exception:
            failed += 1
            print(f"[FAIL] {fn.__name__} raised:")
            traceback.print_exc()
    print(f"\n{len(TESTS) - failed}/{len(TESTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
