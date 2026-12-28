"""Shared by the test_action_*.py files: a fresh chat database, the external tool
of sample_extension/stock_ext.py, held calls, and a scripted model."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE / "sample_extension")]
_DIR = tempfile.mkdtemp(prefix="munin-test-actions-")
os.environ["CHATS_DB_PATH"] = os.path.join(_DIR, "chats.db")
os.environ["MUNIN_SOURCE_LEDGER"] = "off"
os.environ["MUNIN_CITECHECK"] = "off"

import action_store  # noqa: E402
import chat_store  # noqa: E402
import extension_loader  # noqa: E402
import stock_ext  # noqa: E402
from mcp import action_gate  # noqa: E402
from mcp.context import ActionScope, current_action_scope, current_conversation_id, current_user_email  # noqa: E402
from mcp.executor import execute_mcp_tool  # noqa: E402

USER, OTHER = "u1", "u2"
ARGS = {"part_no": "A-100", "stock": 5}


def load_stock_ext() -> None:
    extension_loader.load_all("stock_ext")


def run(body):
    """Run an async test on an empty database."""
    async def go():
        stock_ext.reset()
        chat_store._db = None
        chat_store.CHATS_DB_PATH = tempfile.mktemp(suffix=".db", dir=_DIR)
        await chat_store.init_db()
        try:
            return await body()
        finally:
            await chat_store.close_db()
    return asyncio.run(asyncio.wait_for(go(), 60))


async def chat(user: str = USER) -> str:
    conv = await chat_store.create_conversation(user_email=user, persona="chat", title="t")
    await chat_store.add_message(conv["id"], "user", "set A-100 to 5")
    return conv["id"]


async def held(cid: str, *calls, tool: str = "update_stock", user: str = USER) -> ActionScope:
    """Put calls through the executor as the main loop does."""
    scope = ActionScope(user_key=user, conversation_id=cid, held=[])
    current_user_email.set(user)
    current_conversation_id.set(cid)
    for n, args in enumerate(calls or (ARGS,)):
        token = current_action_scope.set(ActionScope(user, cid, scope.held, f"tc{n}"))
        try:
            out = await execute_mcp_tool(tool, args)
        finally:
            current_action_scope.reset(token)
        assert out.get("status") == action_gate.AWAITING, out
    return scope


async def propose(cid: str, *calls, tool: str = "update_stock", user: str = USER) -> list[dict]:
    """Saved actions, as after a turn that proposed them."""
    scope = await held(cid, *calls, tool=tool, user=user)
    asked_by = [m["id"] for m in await messages(cid, user) if m["role"] == "user"][-1]
    _, rows = await action_store.save_answer(scope.held, user_key=user, asked_by=asked_by, message=dict(
        conversation_id=cid, role="assistant", content="May I?", persona="chat",
        tool_calls=[{"id": h.call_id, "name": h.tool, "arguments": json.loads(h.arguments),
                     "result": {"status": action_gate.AWAITING}} for h in scope.held]))
    return rows


async def rows(cid: str, user: str = USER) -> list[dict]:
    return await action_store.sweep(cid, user, busy=True)


async def execute_sql(sql: str, *params) -> None:
    async with chat_store.write_txn() as db:
        await db.execute(sql, params)


async def messages(cid: str, user: str = USER) -> list[dict]:
    return (await chat_store.get_conversation(cid, user))["messages"]


def main(namespace: dict) -> int:
    import traceback
    failed = 0
    for name, fn in list(namespace.items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"[PASS] {name}")
            except Exception:
                failed += 1
                print(f"[FAIL] {name}")
                traceback.print_exc()
    return 1 if failed else 0
