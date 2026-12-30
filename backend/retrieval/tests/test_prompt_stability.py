"""The start of the prompt stays the same from call to call (ADR 0009).

vLLM keeps what it has read and goes on from the first changed token. A clock, a counter
or a changing order early in the prompt makes it read the whole chat again, and nothing
else shows it: the answers stay right, only slower. These tests drive real turns
(prompt_requests.py) and compare the requests.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["CHATS_DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="munin-test-stable-"), "chats.db")
os.environ["MUNIN_CITECHECK"] = "off"
sys.path.insert(0, str(Path(__file__).resolve().parent))

import prompt_requests as pr  # noqa: E402
import memory_store  # noqa: E402

pr.load_personas()

CODE_STEP = {"text": "I run it.", "calls": [("run_python", {"code": "print(1)"}, {"stdout": "1"})]}


def _run(turns, before=None, **kw) -> list[dict]:
    async def go():
        try:
            if before:
                await before()
            return [r["body"] for r in await pr.run_conversation(turns, **kw)]
        finally:
            await pr.chat_store.close_db()   # its thread would keep the process alive
    return asyncio.run(go())


def _continues(earlier: dict, later: dict) -> bool:
    n = len(earlier["messages"])
    return later["messages"][:n] == earlier["messages"] and later.get("tools") == earlier.get("tools")


def test_a_follow_up_turn_continues_the_last_prompt():
    first, second, third = _run([{"text": f"Question {n}", "steps": [f"Answer {n}."]} for n in range(3)])
    assert _continues(first, second) and _continues(second, third)


def test_the_calls_of_a_turn_continue_each_other():
    bodies = _run([{"text": "Compute it", "profile": "code", "steps": [CODE_STEP, CODE_STEP, "Done."]}])
    assert len(bodies) == 3
    assert _continues(bodies[0], bodies[1]) and _continues(bodies[1], bodies[2])


def test_another_profile_leaves_no_handoff_note():
    first, second, third = _run([{"text": "Hello", "steps": ["Hi."]},
                                 {"text": "Compute it", "profile": "code", "steps": ["Done."]},
                                 {"text": "Thanks", "steps": ["Welcome."]}])
    assert "[persona handoff]" not in second["messages"][0]["content"]
    assert _continues(first, third)


def test_only_the_date_line_changes_overnight():
    first, second = _run([{"text": "Hello", "steps": ["Hi."]},
                          {"text": "Again", "steps": ["Hi."], "minutes": 24 * 60}])
    old, new = (b["messages"][0]["content"].splitlines() for b in (first, second))
    changed = [n for o, n in zip(old, new) if o != n]
    assert len(old) == len(new) and len(changed) == 1
    assert changed[0].startswith("Current date: Tuesday, March 02, 2027 (2027-03-02, time zone UTC).")
    assert "run_python" in changed[0]   # where the exact time comes from


def test_a_fact_saved_again_keeps_its_place():
    async def facts():
        for key in ("one", "two"):
            await memory_store.remember("u-mem", key, "value")

    async def again(user, conversation_id):
        await memory_store.remember(user, "one", "value")
        await memory_store.remember(user, "three", "value")

    first, _, second = _run([{"text": "Hello", "profile": "code", "steps": [{**CODE_STEP, "effect": again}, "Hi."]},
                             {"text": "Again", "profile": "code", "steps": ["Hi."]}],
                            before=facts, user="u-mem")
    a, b = first["messages"][0]["content"], second["messages"][0]["content"]
    assert "- one: value\n- two: value\n=== END ===" in a
    assert "- one: value\n- two: value\n- three: value\n=== END ===" in b


def test_the_prompt_does_not_depend_on_the_order_of_sets():
    """Python orders sets of strings differently in every process."""
    seen = set()
    for seed in ("1", "2"):
        out = subprocess.run([sys.executable, __file__], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "PYTHONHASHSEED": seed})
        assert out.returncode == 0, out.stderr[-2000:]
        seen.add(out.stdout.split()[-1])
    assert len(seen) == 1


if __name__ == "__main__":
    print(hashlib.sha256(json.dumps(_run([{"text": "Hello", "profile": "research", "steps": ["Hi."]}])).encode())
          .hexdigest())
