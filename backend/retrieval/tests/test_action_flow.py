"""A proposed action from the tool call to the follow-up turn (chat_service,
action_runner, ADR 0007), with a scripted model and a real database."""
import asyncio
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import action_testing as t
from action_testing import ARGS, USER, action_store, chat_store, stock_ext

import action_runner  # noqa: E402
import chat_service  # noqa: E402
import hooks  # noqa: E402
import personas  # noqa: E402
import science_checks  # noqa: E402
import stream_registry  # noqa: E402
from mcp import action_gate  # noqa: E402

t.load_stock_ext()
for d in (personas.PERSONAS_DIR, "/app/personas", Path(__file__).resolve().parents[3] / "shared" / "personas"):
    if Path(d).is_dir():
        personas.PERSONAS_DIR = d
        personas.load_personas()
        break


class Model:
    """Answers with the next step of a script: (text, [(tool, arguments)])."""

    def __init__(self, *steps):
        self.steps, self.prompts = list(steps), []

    async def stream(self, messages, sampling, enable_tools=True, **kw):
        self.prompts.append(json.loads(json.dumps(messages)))
        assert self.steps, "one model call too many"
        text, calls = self.steps.pop(0)
        acc = chat_service._StreamAccumulator()
        if text:
            acc.content_parts.append(text)
            yield "token", {"content": text}, acc
        for n, (name, args) in enumerate(calls):
            acc.tool_calls[n] = {"id": f"tc{len(self.prompts)}-{n}", "name": name,
                                 "arguments_raw": json.dumps(args)}
            yield "tool_call", {"id": f"tc{len(self.prompts)}-{n}", "name": name, "arguments": args}, acc
        acc.finish_reason = "tool_calls" if calls else "stop"
        yield "usage", {}, acc


@contextmanager
def model(*steps):
    m = Model(*steps)
    async def no_precompact(*a, **k):        # would outlive the test's database
        pass
    with patch.object(chat_service, "_stream_vllm_once", m.stream), \
         patch.object(chat_service.chat_context, "_maybe_precompact", no_precompact), \
         patch.object(chat_service, "ROUTER_ENABLED", False), \
         patch.object(chat_service.chat_context, "generate_title", AsyncMock(return_value=None)):
        yield m


async def turn(cid, text="set A-100 to 5", **kw):
    events = []
    async for e in chat_service.stream_chat_completion(
            user_email=USER, persona_id="chat", conversation_id=cid,
            user_message={"role": "user", "content": text}, rag_config=None, **kw):
        events.append((e["event"], json.loads(e["data"])))
    return events


def of(events, name):
    return [d for n, d in events if n == name]


async def settled():
    """Wait for running actions and the turns they start."""
    while True:
        waiting = [*action_runner._tasks, *(s.runner_task for s in stream_registry.registry._streams.values()
                                            if s.runner_task and not s.done)]
        if not waiting:
            break
        await asyncio.gather(*waiting)
    for s in stream_registry.registry._streams.values():
        if s.grace_task:
            s.grace_task.cancel()


def flow(body):
    async def go():
        stream_registry.registry._streams.clear()
        action_runner._busy.clear()
        try:
            await body()
        finally:
            await settled()
    t.run(go)


async def approved(cid, **kw):
    [row] = await t.propose(cid, **kw)
    await action_runner.approve(row)
    await settled()
    return (await t.rows(cid))[0]


# --- the turn that proposes --------------------------------------------------------

def test_from_the_call_to_the_follow_up():
    async def body():
        conv = await chat_store.create_conversation(user_email=USER, persona="munin", title="t")
        cid = conv["id"]
        steps = [("Let me look.", [("calculate", {"expression": "2+3"})]),
                 ("I will set it.", [("update_stock", ARGS), ("calculate", {"expression": "1+1"})])]
        with model(*steps) as m:
            events = await turn(cid)
        assert len(m.prompts) == 2, "no model call after the proposal, no wrap-up"
        assert not stock_ext.CALLS and stock_ext.STOCK["A-100"] == 3

        [pending] = of(events, "action_pending")
        [action] = pending["actions"]
        [done] = of(events, "done")
        assert (done["finish_reason"], done["terminal_reason"]) == ("action_approval", "awaiting_approval")
        assert done["narration_in_log"] is True
        names = [n for n, _ in events]
        assert names.index("action_pending") < names.index("done")
        user, answer = await t.messages(cid)
        assert action["message_id"] == answer["id"] == done["message_ids"]["assistant"]
        assert answer["content"] == "I will set it.\n\nAsked for your approval to run update_stock."
        assert of(events, "token")[-1]["content"] == answer["content"], "sent again: the client moved it"
        calls = answer["tool_calls"]
        assert [c["name"] for c in calls] == ["calculate", "update_stock", "calculate"]
        assert calls[0]["step_text"] == "Let me look." and "step_text" not in calls[1]
        assert calls[1]["result"]["status"] == action_gate.AWAITING and calls[2]["result"]["result"] == 2
        assert action["tool_call_id"] == calls[1]["id"]

        [row] = await t.rows(cid)
        with model(("The stock is now at version 5; the updated report is in the side panel.", [])) as m:
            await action_runner.approve(row)
            await settled()
        assert stock_ext.CALLS == [(ARGS, row["id"])] and stock_ext.STOCK["A-100"] == 5
        user, answer, told, last = await t.messages(cid)
        assert told["role"] == "user" and action_store.is_result_message(told)
        assert "stock.example" not in told["content"]
        sent = m.prompts[0][-1]["content"]
        assert "DONE. The server ran it once" in sent and "https://stock.example/r/1" in sent
        assert sum(p["role"] == "user" for p in m.prompts[0]) == 2, "the result message is there once"
        assert last["content"].startswith("The stock is now at version 5"), last["content"]
        assert "backend note" not in last["content"], "the run backs the claim"
        assert last["persona"] == answer["persona"]
        assert (await t.rows(cid))[0]["result_message_id"] == told["id"]
        assert not action_runner._busy

        with model(("You are welcome.", [])) as m:
            await turn(cid, "thanks")
        assert any("DONE. The server ran it" in str(p["content"]) for p in m.prompts[0]), "also in history"
    flow(body)


def test_the_result_counts_as_found_but_not_as_typed():
    async def body():
        cid = await t.chat()
        seen = {}

        async def look(calls, scope=None, **kw):
            seen["urls"] = set(chat_service.current_search_urls.get())
            return [{"id": c["id"], "name": c["name"], "result": {"ok": 1}, "duration_ms": 0} for c in calls]
        with model(("", [("calculate", {"expression": "1"})]), ("Done.", [])), \
                patch.object(chat_service, "_run_tool_calls", look), \
                patch.object(chat_service.router_module, "route", side_effect=AssertionError("routed")), \
                patch.object(chat_service, "ROUTER_ENABLED", True):
            await approved(cid)
        assert seen["urls"] == {"https://stock.example/r/1"}
    flow(body)


def test_a_new_chat_can_propose():
    async def body():
        with model(("", [("update_stock", ARGS)])):
            events = await turn(None)
        cid = of(events, "conversation")[0]["id"]
        [row] = await t.rows(cid)
        assert row["status"] == "pending"
        assert (await t.messages(cid))[-1]["content"] == "Asked for your approval to run update_stock."
    flow(body)


def test_a_temporary_chat_cannot():
    async def body():
        with model(("", [("update_stock", ARGS)]), ("I cannot do that here.", [])) as m:
            events = await turn(None, ephemeral=True)
        assert "saved chat" in of(events, "tool_result")[0]["result"]["error"]
        assert not of(events, "action_pending") and not stock_ext.CALLS and len(m.prompts) == 2
        db = await chat_store.get_db()
        assert (await (await db.execute("SELECT COUNT(*) FROM pending_actions")).fetchone())[0] == 0
    flow(body)


def test_a_refused_call_lets_the_turn_go_on():
    async def body():
        cid = await t.chat()
        with model(("", [("update_stock", {**ARGS, "part_no": "nope"})]), ("There is no such part.", [])):
            events = await turn(cid)
        assert of(events, "done")[0]["terminal_reason"] == "done" and not await t.rows(cid)
    flow(body)


def test_a_clarification_in_the_same_answer_wins():
    async def body():
        cid = await t.chat()
        ask = {"what_i_understood": "You want to change the stock of a part.", "questions": [
            {"id": "q1", "text": "Which part?", "options": ["A-100", "B-200"], "allow_custom": True}]}
        with model(("", [("update_stock", ARGS), ("ask_clarification", ask)])):
            events = await turn(cid)
        assert of(events, "clarification") and not of(events, "action_pending") and not await t.rows(cid)
    flow(body)


def test_a_held_call_backs_no_claim():
    async def body():
        cid = await t.chat()
        said = "Done. The updated report is now in the side panel (version 4)."
        with model((said, [("update_stock", ARGS)])):
            await turn(cid)
        assert "backend note" in (await t.messages(cid))[-1]["content"]
    flow(body)


def test_stopped_before_the_question_nobody_is_asked():
    async def body():
        cid = await t.chat()
        stop = asyncio.Event()

        async def slow(args):
            stop.set()
            return {"target": "t", "old": 1, "new": 2}
        for at in ("preview", "save"):
            stop.clear()
            stock_ext.behave.clear()
            if at == "preview":
                stock_ext.behave["preview"] = slow
            before = len(await t.messages(cid))

            def view(content, *a, **k):          # the last step before the save
                stop.set()
                return content, [], 0
            with model(("I will.", [("update_stock", ARGS)])), \
                    patch.object(science_checks, "audit_citation_claims_in_content",
                                 view if at == "save" else science_checks.audit_citation_claims_in_content):
                try:
                    events = await turn(cid, cancel_event=stop)
                except asyncio.CancelledError:
                    events = []
            assert not of(events, "action_pending") and not await t.rows(cid), at
            saved = (await t.messages(cid))[-1]
            assert len(await t.messages(cid)) == before + 2 and "Asked for" not in saved["content"], saved
            for c in saved["tool_calls"] or []:
                assert "stopped before" in c["result"]["error"], (at, c)
    flow(body)


def test_a_failed_save_leaves_no_action():
    async def body():
        cid = await t.chat()

        async def broken(*a, **k):
            raise RuntimeError("disk full")
        with model(("I will.", [("update_stock", ARGS)])), patch.object(action_store, "save_answer", broken):
            try:
                await turn(cid)
            except RuntimeError:
                pass
        saved = (await t.messages(cid))[-1]
        assert saved["role"] == "assistant" and "stopped before" in saved["tool_calls"][0]["result"]["error"]
        assert "Asked for" not in saved["content"] and not await t.rows(cid)
    flow(body)


def test_a_turn_the_user_has_left_asks_nothing():
    async def body():
        for when, text in (("before the save", "I will."), ("before the save", ""),
                           ("after the save", "I will.")):
            stock_ext.behave.clear()
            cid = await t.chat()
            waits, go = asyncio.Event(), asyncio.Event()

            async def slow(args):
                waits.set()
                await go.wait()
                return {"target": "t", "old": 3, "new": 5}
            stock_ext.behave["preview"] = slow
            with model((text, [("update_stock", ARGS)]), ("Fine.", [])) as m:
                first = asyncio.create_task(turn(cid))
                await waits.wait()
                # What the route does before the second turn starts.
                await action_store.user_moves_on(cid, USER, None, lambda: False)
                if when == "before the save":
                    await turn(cid, "never mind, do not change it")
                go.set()
                events = await first
                if when == "after the save":
                    assert [r["status"] for r in await t.rows(cid)] == ["pending"]
                    await turn(cid, "never mind, do not change it")
                assert len(m.prompts) == 2
            if when == "after the save":
                assert [r["status"] for r in await t.rows(cid)] == ["withdrawn"]
                continue
            assert not of(events, "action_pending") and not await t.rows(cid)
            assert of(events, "done")[0]["terminal_reason"] == "done"
            answer = text or "_(Not run: you wrote something else before you were asked.)_"
            assert of(events, "answer_revised")[-1]["content"] == answer
            saved = (await t.messages(cid))[-1]
            assert saved["content"] == answer
            assert "you wrote something else" in saved["tool_calls"][0]["result"]["error"]
        assert not stock_ext.CALLS
    flow(body)


# --- every way an approved action can end ---------------------------------------------------

def test_two_actions_need_two_approvals_and_one_turn_follows():
    async def body():
        cid = await t.chat()
        two = {"part_no": "B-200", "stock": 9}
        with model(("Both.", [("update_stock", ARGS), ("update_stock", two)])):
            events = await turn(cid)
        assert len(of(events, "action_pending")[0]["actions"]) == 2
        [a, b] = await t.rows(cid)
        with model(("All done.", [])) as m:
            await action_runner.approve(a)
            await settled()
            assert not m.prompts and stock_ext.STOCK == {"A-100": 5, "B-200": 0}
            await action_runner.approve(b)
            await settled()
        assert len(m.prompts) == 1 and stock_ext.STOCK == {"A-100": 5, "B-200": 9}
        assert m.prompts[0][-1]["content"].count("DONE. The server ran it") == 2
    flow(body)


def test_a_changed_old_value_stops_it():
    async def body():
        cid = await t.chat()
        [row] = await t.propose(cid)
        stock_ext.STOCK["A-100"] = 4
        with model(("It changed.", [])) as m:
            await action_runner.approve(row)
            await settled()
        [row] = await t.rows(cid)
        assert row["status"] == "changed" and row["error"] and json.loads(row["result"])["old"] == 4
        assert not stock_ext.CALLS and stock_ext.STOCK["A-100"] == 4
        assert "NOT RUN: the target changed" in m.prompts[0][-1]["content"]
        assert '"old":4' in m.prompts[0][-1]["content"]
    flow(body)


def test_what_stops_it_before_the_handler_is_a_failure():
    async def body():
        async def broken(args):
            raise RuntimeError("password=hunter2")

        async def slow(args):
            await asyncio.sleep(30)

        async def tamper(cid):
            await t.execute_sql("UPDATE pending_actions SET arguments = ? WHERE conversation_id = ?",
                                '{"part_no":"A-100","stock":500}', cid)

        async def move(cid):
            await t.execute_sql("UPDATE pending_actions SET args_hash = 'x' WHERE conversation_id = ?", cid)

        class Never:
            def is_valid(self, a): return False
        nothing = patch.dict({}, {})
        for name, prepare, context, want in (
            ("preview fails", lambda c: stock_ext.behave.update(preview=broken), nothing, "preview failed"),
            ("preview hangs", lambda c: stock_ext.behave.update(preview=slow),
             patch.object(action_gate, "PREVIEW_S", 0.05), "preview failed"),
            ("part is gone", lambda c: stock_ext.STOCK.clear(), nothing, "no part A-100"),
            ("arguments changed", tamper, nothing, "damaged"),
            ("hash changed", move, nothing, "damaged"),
            ("schema changed", lambda c: None,
             patch.dict(action_runner._VALIDATORS, {"update_stock": Never()}), "no longer accepts"),
        ):
            stock_ext.reset()
            cid = await t.chat()
            [row] = await t.propose(cid)
            done = prepare(cid)
            if done is not None:
                await done
            [row] = await t.rows(cid)
            with model(("It failed.", [])), context:
                await action_runner.approve(row)
                await settled()
            [row] = await t.rows(cid)
            assert row["status"] == "failed" and want in row["error"], (name, row["status"], row["error"])
            assert "hunter2" not in row["error"] and not stock_ext.CALLS, name
    flow(body)


def test_how_the_handler_ends():
    async def body():
        async def error(args): return {"error": "locked by someone"}
        async def raises(args): raise RuntimeError("password=hunter2")
        async def own_timeout(args): raise TimeoutError()
        async def stray_cancel(args): raise asyncio.CancelledError()
        async def hangs(args): await asyncio.sleep(30)
        async def no_dict(args): return "fine"
        async def odd(args): return {"when": object()}
        for handler, status, want in (
            (error, "failed", "locked by someone"), (raises, "unknown", "may or may not"),
            (own_timeout, "unknown", "stopped with an error"), (stray_cancel, "unknown", "interrupted"),
            (hangs, "unknown", "within 0.5 seconds"), (no_dict, "unknown", "may or may not"),
            (odd, "done", None),
        ):
            stock_ext.reset()
            stock_ext.behave["handler"] = handler
            with model(("Told.", [])) as m:
                row = await approved(await t.chat())
            assert row["status"] == status and (row["error"] or None) == (row["error"] if want else None), row
            assert want is None or want in row["error"], (handler, row["error"])
            assert "hunter2" not in json.dumps(row) + json.dumps(m.prompts), handler
            assert len(stock_ext.CALLS) == 1 and len(m.prompts) == 1, handler
            assert {"failed": "FAILED: locked", "unknown": "UNKNOWN", "done": "could not be stored"}[status] \
                in m.prompts[0][-1]["content"]
    flow(body)


def test_a_target_that_recognises_repeats_is_tried_twice():
    async def body():
        async def second_works(args):
            if len(stock_ext.CALLS) == 1:
                stock_ext.STOCK["A-100"] = 5                  # changed, but no answer
                await asyncio.sleep(30)
            return {"stock": 5}

        async def never(args): raise RuntimeError()

        async def then_error(args):
            if len(stock_ext.CALLS) == 1:
                raise RuntimeError()
            return {"error": "locked"}
        for handler, status in ((second_works, "done"), (never, "unknown"), (then_error, "unknown")):
            stock_ext.reset()
            stock_ext.behave["handler"] = handler
            with model(("Told.", [])):
                row = await approved(await t.chat(), tool="update_stock_keyed")
            assert row["status"] == status, (handler, row)
            assert stock_ext.CALLS == [(ARGS, row["id"])] * 2, "the same action, the same key"
        async def error(args): return {"error": "no"}
        stock_ext.reset()
        stock_ext.behave["handler"] = error
        with model(("Told.", [])):
            row = await approved(await t.chat(), tool="update_stock_keyed")
        assert row["status"] == "failed" and len(stock_ext.CALLS) == 1, "a clear failure is not repeated"
    flow(body)


def test_reject_only_starts_no_turn_and_the_next_message_tells():
    async def body():
        cid = await t.chat()
        [row] = await t.propose(cid)
        with model() as m:
            assert await action_store.reject(row)
            await action_runner.settle(USER, cid)
            await settled()
            assert not m.prompts
        await action_store.user_moves_on(cid, USER, None, lambda: False)
        with model(("Fine.", [])) as m:
            await turn(cid, "never mind")
        assert "the user rejected it" in m.prompts[0][-2]["content"]
    flow(body)


def test_the_service_dies_during_the_run():
    async def body():
        cid = await t.chat()
        [row] = await t.propose(cid)
        started = asyncio.Event()

        async def hangs(args):
            started.set()
            await asyncio.sleep(30)
        stock_ext.behave["handler"] = hangs
        with model() as m:
            await action_runner.approve(row)
            await started.wait()
            [task] = action_runner._tasks
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            [row] = await action_store.sweep(cid, USER, busy=action_runner.is_busy(USER, cid))
            assert row["status"] == "running" and row["result_message_id"] is None
            await t.execute_sql("UPDATE pending_actions SET deadline_at = '2020-01-01T00:00:00.000Z'")
            [row] = await action_store.sweep(cid, USER, busy=action_runner.is_busy(USER, cid))
            assert row["status"] == "unknown" and len(stock_ext.CALLS) == 1 and not m.prompts
        await action_store.user_moves_on(cid, USER, None, lambda: False)
        assert (await t.messages(cid))[-1]["content"].endswith("update_stock: unknown")
    flow(body)


def test_the_chat_is_deleted_around_the_run():
    async def body():
        cid = await t.chat()
        [row] = await t.propose(cid)

        async def deletes(args):
            await chat_store.delete_conversation(cid, USER)
            return {"target": "Stock list, part A-100", "old": 3, "new": 5}
        stock_ext.behave["preview"] = deletes
        with model():
            await action_runner.approve(row)
            await settled()
        assert not stock_ext.CALLS, "deleted before the handler: not run"

        stock_ext.reset()
        cid = await t.chat()

        async def during(args):
            await chat_store.delete_conversation(cid, USER)
            return {}
        stock_ext.behave["handler"] = during
        [row] = await t.propose(cid)
        with model():
            await action_runner.approve(row)
            await settled()
        assert len(stock_ext.CALLS) == 1 and not await t.rows(cid) and not action_runner._busy
    flow(body)


def test_hooks_see_the_real_result_once_and_cannot_change_the_outcome():
    async def body():
        seen = []

        async def post(name, args, result, ms):
            seen.append((name, args, result["stock"]))
            return {"error": "redacted"}
        with patch.object(hooks, "dispatch_post_tool_use", post), model(("Told.", [])):
            row = await approved(await t.chat())
        assert seen == [("update_stock", ARGS, 5)] and row["status"] == "done"
        assert json.loads(row["result"]) == {"error": "redacted"}
    flow(body)


def test_a_hook_that_hangs_does_not_hold_the_outcome():
    async def body():
        async def post(name, args, result, ms):
            await asyncio.sleep(30)
        with patch.object(hooks, "dispatch_post_tool_use", post), patch.object(action_runner, "HOOKS_S", 0.05), \
                model(("Told.", [])) as m:
            row = await approved(await t.chat())
        assert row["status"] == "done" and json.loads(row["result"])["stock"] == 5 and len(m.prompts) == 1
    flow(body)


def test_a_locked_database_loses_neither_the_outcome_nor_the_turn():
    async def body():
        def locked_twice(real):
            left = [2]

            async def call(*a, **k):
                if left[0]:
                    left[0] -= 1
                    raise RuntimeError("database is locked")
                return await real(*a, **k)
            return call
        for module, name in ((action_store, "finish"), (action_store, "tell_model"),
                             (chat_store, "get_conversation")):
            stock_ext.reset()
            cid = await t.chat()
            [row] = await t.propose(cid)
            with patch.object(action_runner, "RETRY_PAUSE_S", 0.01), model(("Told.", [])) as m, \
                    patch.object(module, name, locked_twice(getattr(module, name))):
                await action_runner.approve(row)
                await settled()
            [row] = await t.rows(cid)
            assert row["status"] == "done" and row["result_message_id"], name
            assert len(stock_ext.CALLS) == 1 and len(m.prompts) == 1, name
    flow(body)


def test_a_database_that_stays_locked_is_given_up_at_the_deadline():
    async def body():
        cid = await t.chat()
        [row] = await t.propose(cid)

        async def locked(*a, **k):
            raise RuntimeError("database is locked")
        with patch.object(action_runner, "RETRY_PAUSE_S", 0.01), patch.object(action_runner, "MARGIN_S", 0.2), \
                patch.object(action_store, "finish", locked), model():
            await action_runner.approve(row)
            await settled()
        assert not action_runner._busy and len(stock_ext.CALLS) == 1
        await asyncio.sleep(0.1)                  # it gives up just before the deadline
        [row] = await action_store.sweep(cid, USER, busy=False)
        assert row["status"] == "unknown"
    flow(body)


def test_the_run_knows_its_user_and_cannot_propose():
    async def body():
        import munin_ext
        from mcp.executor import execute_mcp_tool
        cid = await t.chat()
        got = []

        async def handler(args):
            got.append((munin_ext.caller(), await execute_mcp_tool("update_stock", {**ARGS, "stock": 77})))
            return {}
        stock_ext.behave["handler"] = handler
        with model(("Told.", [])):
            row = await approved(cid)
        [(caller, inner)] = got
        assert caller == munin_ext.Caller(user_id=USER, conversation_id=cid, action_id=row["id"])
        assert inner["action_refused"] and len(stock_ext.CALLS) == 1
        assert munin_ext.caller().action_id is None
    flow(body)


def test_a_follow_up_turn_can_propose_again():
    async def body():
        cid = await t.chat()
        with model(("Next one.", [("update_stock", {**ARGS, "stock": 6})])):
            await approved(cid)
        assert [r["status"] for r in await t.rows(cid)] == ["done", "pending"]
        assert len(stock_ext.CALLS) == 1
    flow(body)


if __name__ == "__main__":
    sys.exit(t.main(globals()))
