"""Drives real chat turns with a scripted model and keeps every request.

For test_prompt_stability.py. The turn loop, the prompt blocks, the history and the
trimming are the real code; the model, the tools' work, the router's choice and the clock
come from the script.

A conversation is a list of turns:

    {"text": ..., "profile": "chat", "steps": [step, ...], "minutes": 4}

A step is one answer of the model: a string (the final answer) or a dict with "calls":
[(tool, arguments, result)], optional "text", and an optional "effect", a coroutine
function called with (user, conversation_id) for what the tools stored.
"""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import ExitStack, asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import chat_context  # noqa: E402
import chat_service  # noqa: E402
import chat_store  # noqa: E402
import personas  # noqa: E402
import router  # noqa: E402

START = datetime(2027, 3, 1, 9, 58, tzinfo=timezone.utc)


def load_personas() -> None:
    for d in (personas.PERSONAS_DIR, Path(__file__).resolve().parents[3] / "shared" / "personas"):
        if Path(d).is_dir():
            personas.PERSONAS_DIR = str(d)
            personas.load_personas()
            return


class Clock(datetime):
    """The chat service's datetime; only now() is scripted."""
    at = START

    @classmethod
    def now(cls, tz=None):
        return cls.at.astimezone(tz) if tz else cls.at.replace(tzinfo=None)


def _chunk(**delta) -> str:
    return "data: " + json.dumps({"choices": [{"delta": delta}]})


async def run_conversation(turns: list[dict], user: str = "u1", project: dict | None = None) -> list[dict]:
    """The requests of the main loop, in order: {"turn", "call", "body"}. "call" is the
    number within the turn."""
    seen: list[dict] = []
    current: dict = {}

    @asynccontextmanager
    async def stream(body, **kw):
        seen.append({"turn": current["n"], "call": current["call"],
                     "body": json.loads(json.dumps(body))})
        current["call"] += 1
        # The wrap-up is the only call without tools: it gets the turn's last step.
        step = current["steps"].pop(0) if body.get("tools") else current["steps"][-1]
        step = {"text": step} if isinstance(step, str) else step
        current["step"] = step

        async def lines():
            if step.get("text"):
                yield _chunk(content=step["text"])
            for n, (name, args, _) in enumerate(step.get("calls", [])):
                yield _chunk(tool_calls=[{
                    "index": n, "id": f"call_{len(seen)}_{n}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)}}])
            yield "data: [DONE]"
        yield lines()

    async def post(body, **kw):
        return {"choices": [{"message": {"content": f"Summary {len(seen)}. " + "The user asked, "
                                         "Munin answered with values and sources. " * 20}}]}

    async def run_tools(tool_calls, *a, **kw):
        step = current["step"]
        if step.get("effect"):
            await step["effect"](user, current["conversation"])
        return [{"id": tc["id"], "name": tc["name"], "result": result, "duration_ms": 5}
                for tc, (_, _, result) in zip(tool_calls, step["calls"])]

    async def no_hooks(*a, **kw):
        return None

    def route(text, pin, *a, **kw):
        return router.RoutingDecision(profile=current["profile"], method="knn", confidence=1.0)

    background: list = []
    precompact = chat_context._maybe_precompact

    def keep(*a, **kw):   # awaited after the turn, so that it never outlives the database
        background.append(precompact(*a, **kw))
        return no_hooks()

    with ExitStack() as stack:
        for target, name, new in (
                (chat_service, "vllm_post_stream", stream), (chat_service, "vllm_post_json", post),
                (chat_context, "vllm_post_json", post), (chat_service, "_run_tool_calls", run_tools),
                (chat_service.hooks_module, "dispatch_stop", no_hooks),
                (chat_service.router_module, "route", route),
                (chat_service, "_get_router_index", lambda: None),
                (chat_service, "ROUTER_ENABLED", True), (chat_service, "datetime", Clock),
                (chat_context, "_maybe_precompact", keep)):
            stack.enter_context(patch.object(target, name, new))
        cid = (await chat_store.create_conversation(user, personas.AUTO_PERSONA_ID, title="t"))["id"]
        Clock.at = START
        for n, turn in enumerate(turns):
            Clock.at += timedelta(minutes=turn.get("minutes", 4))
            current.update(n=n, call=0, conversation=cid,
                           profile=turn.get("profile", "chat"), steps=list(turn["steps"]))
            async for event in chat_service.stream_chat_completion(
                    user_email=user, persona_id=personas.AUTO_PERSONA_ID, conversation_id=cid,
                    user_message={"role": "user", "content": turn["text"]}, rag_config=None,
                    project=project):
                assert event["event"] != "error", event
            for task in background:
                await task
            background.clear()
    return seen
