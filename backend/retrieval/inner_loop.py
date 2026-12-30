"""
A bounded tool loop inside an agent (small-context harness, Phase 3.1).

The agents (`compute`, `source`, `search`, Deep Research) were one-shot: one
LLM call, no tools, no history. That is what kept them cheap, and why none of
them could do a job of a few steps (repair a script, fix a LaTeX build, gather
a citation list). `run_inner_loop` gives them that, sized for a small model:

- its own short system prompt and message list (no persona, no ambient
  blocks, no conversation history: the caller's brief is the only input);
- tools are plain async functions the agent passes in, not MCP tools, so an
  agent exposes exactly the few operations its job needs;
- hard bounds: ``max_steps`` model calls, ``token_cap`` prompt tokens (the
  role's window by default), a repeated identical tool error ("stuck"), and
  an optional ``stop`` check the agent writes (for example "the build is
  clean");
- the transcript goes to the trace and the result, never to the main
  conversation; the agent decides what comes back to the main loop.

The model is the one mapped to ``role`` (llm_roles), so the same loop runs on
Sage alone or with a stronger lead model. It is internal: no model-facing tool
calls it by name.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import outside_text
import vllm_client
from llm_roles import llm_for
from usage_tracker import record_usage

logger = logging.getLogger(__name__)

# Characters of one tool result kept in the loop's own context. The loop is
# for few-step jobs on bulky material; the agent keeps the full results.
RESULT_CHARS = 6000
TOOL_TIMEOUT_S = 300.0


@dataclass
class InnerTool:
    """One operation the inner model may call."""
    name: str
    description: str
    parameters: dict                       # JSON schema of the arguments
    fn: Callable[..., Awaitable[Any]]      # async fn(**arguments) -> JSON-able
    timeout_s: float = TOOL_TIMEOUT_S

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": self.parameters}}


@dataclass
class InnerResult:
    text: str                               # the model's final message ("" if none)
    stopped: str                            # answer | stop | max_steps | token_cap | stuck | error
    steps: int                              # model calls made
    calls: list = field(default_factory=list)   # [{"name", "arguments", "result"}] in order
    error: Optional[str] = None
    messages: list = field(default_factory=list)


def _signature(name: str, result: Any) -> Optional[str]:
    """A stable signature of a failed tool call, or None when it succeeded."""
    if not isinstance(result, dict):
        return None
    err = result.get("error")
    if not err:
        return None
    return hashlib.sha1(f"{name}|{str(err)[:300]}".encode()).hexdigest()[:12]


def _as_text(result: Any) -> str:
    text = result if isinstance(result, str) else json.dumps(result, default=str,
                                                             ensure_ascii=False)
    if len(text) > RESULT_CHARS:
        text = text[:RESULT_CHARS] + f" ... [{len(text) - RESULT_CHARS} more characters cut]"
    return text


async def _call_tool(tool: InnerTool, raw_args: Any) -> Any:
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else (raw_args or {})
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
    except ValueError as exc:
        return {"error": f"could not parse the arguments of {tool.name}: {exc}"}
    try:
        return await asyncio.wait_for(tool.fn(**args), timeout=tool.timeout_s)
    except asyncio.TimeoutError:
        return {"error": f"{tool.name} timed out after {tool.timeout_s:.0f}s"}
    except TypeError as exc:
        return {"error": f"bad arguments for {tool.name}: {exc}"}
    except Exception as exc:  # noqa: BLE001 - a tool failure is the model's to see
        return {"error": f"{tool.name} failed: {type(exc).__name__}: {exc}"}


async def run_inner_loop(
    role: str,
    system: str,
    task: str,
    tools: list[InnerTool],
    *,
    max_steps: int = 6,
    token_cap: Optional[int] = None,
    max_tokens: int = 4096,
    temperature: float = 0.2,
    thinking: bool = False,
    stop: Optional[Callable[[list], bool]] = None,
    purpose: str = "inner_loop",
    trace: Any = None,
) -> InnerResult:
    """Run ``task`` with ``tools`` on the model mapped to ``role``.

    ``stop(calls)`` is checked after every round of tool calls; True ends the
    loop with ``stopped="stop"`` (the agent's own success test). ``token_cap``
    bounds the loop's prompt; it defaults to three quarters of the role's
    window, leaving room for the output.
    """
    import chat_context  # lazy: chat_context -> vllm_client -> mcp -> tools would cycle
    prof = llm_for(role)
    cap = token_cap or int(prof.window * 0.75)
    by_name = {t.name: t for t in tools}
    schema = [t.schema() for t in tools]
    schema_tokens = chat_context.approx_tokens(json.dumps(schema)) if schema else 0
    messages: list = [{"role": "system", "content": f"{system}\n\n{outside_text.RULE}"},
                      {"role": "user", "content": task}]
    calls: list = []
    seen_errors: set[str] = set()
    steps = 0

    def done(text: str, stopped: str, error: Optional[str] = None) -> InnerResult:
        if trace is not None:
            trace.decide("inner loop finished", stopped=stopped, steps=steps,
                         tool_calls=len(calls))
        return InnerResult(text=text, stopped=stopped, steps=steps, calls=calls,
                           error=error, messages=messages)

    while steps < max_steps:
        used = chat_context.prompt_tokens(messages) + schema_tokens
        if used > cap:
            return done("", "token_cap")
        out = max(256, min(max_tokens, prof.window - used - chat_context.CTX_MARGIN))
        body: dict = {"messages": messages, "max_tokens": out,
                      "temperature": temperature, "stream": False}
        if schema:
            body["tools"] = schema
            body["tool_choice"] = "auto"
        body.update(prof.budget(out) if thinking else prof.thinking_off())
        try:
            data = await vllm_client.vllm_post_json(body, timeout=300.0, purpose=purpose,
                                                    role=role)
        except vllm_client.VLLMRequestError as exc:
            return done("", "error", str(exc))
        steps += 1
        if trace is not None:
            trace.llm(1)
        record_usage(purpose, data.get("usage"), data.get("model"))
        choices = data.get("choices") or []
        if not choices:
            return done("", "error", "the model returned no choices")
        msg = choices[0].get("message") or {}
        tool_calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         **({"tool_calls": tool_calls} if tool_calls else {})})
        if not tool_calls:
            return done((msg.get("content") or "").strip(), "answer")
        stuck = False
        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            tool = by_name.get(name)
            result = (await _call_tool(tool, fn.get("arguments")) if tool
                      else {"error": f"unknown tool {name!r}; available: {sorted(by_name)}"})
            calls.append({"name": name, "arguments": fn.get("arguments"), "result": result})
            messages.append({"role": "tool", "tool_call_id": tc.get("id") or name,
                             "content": outside_text.mark(_as_text(result))})
            sig = _signature(name, result)
            if sig is not None:
                if sig in seen_errors:
                    stuck = True
                seen_errors.add(sig)
        if stuck:
            return done("", "stuck")
        if stop is not None and stop(calls):
            return done("", "stop")
    return done("", "max_steps")
