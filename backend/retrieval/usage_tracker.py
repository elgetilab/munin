"""
Per-request token usage aggregator.

A single chat request fires many vLLM calls — the main streaming turn (up
to MAX_TURNS), forced-clarification / forced-required retries, the wrap-up
synthesis, the specialised agents' internal vLLM calls, and the
non-streaming title + summary calls in chat_context. Before this module
existed, ``done.usage`` carried only the last call's usage and the rest
were invisible to quota accounting.

The aggregator is plumbed via ContextVar so call sites don't have to pass
a handle through every function signature. ``stream_chat_completion``
binds an empty dict at the top of the request; every vLLM helper folds
its own ``usage`` into a per-purpose slot. At ``done`` emission the
``aggregate_totals`` sum is what the gateway records, and the per-purpose
map ships alongside so the frontend / admin can see where the tokens went.

Purpose tags currently in use:
    main_turn             streaming chat turn inside the main loop
    wrap_up               final synthesis after the main loop ends
    forced_clarification  recovery retry that forces ask_clarification
    forced_required       recovery retry that forces any tool call
    summary               history compaction (chat_context.summarize_messages)
    title                 conversation auto-title (chat_context.generate_title)

Adding a new vLLM call site? Pick a stable short tag, call
``record_usage(tag, response["usage"])``, and it shows up in the
``done.usage_by_purpose`` map for free.

A call whose server says how much of the prompt came from its prefix cache
(vLLM with ``--enable-prompt-tokens-details``) also adds ``cached_tokens`` and
``cached_of``, the prompt tokens of the calls that said so. Without these keys
the figure is unknown, not zero. They stay out of ``aggregate_totals``: the
quota does not count them.
"""

from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Optional

# Bound by stream_chat_completion for the duration of one request. ``None``
# means "no aggregator wired" — record_usage becomes a no-op so unit tests
# and standalone callers (e.g. scripts) don't crash.
current_usage_aggregator: ContextVar[Optional[dict]] = ContextVar(
    "current_usage_aggregator", default=None
)

# Bound beside the aggregator: model name -> number of LLM calls it answered
# in this request, from each response's own ``model`` field. A turn served
# by the hosted fallback (llm-failover routing to llm-claude) reports the
# Claude model there, so the done event, the gateway's usage_log and the
# publication-usage summary say which model really answered.
current_model_tally: ContextVar[Optional[dict]] = ContextVar(
    "current_model_tally", default=None
)

# Bound beside the tally (Phase 3.4): model name -> summed tokens, so a turn
# whose main loop ran on one model and its workers on another reports what
# each model cost, not just which answered most calls.
current_model_usage: ContextVar[Optional[dict]] = ContextVar(
    "current_model_usage", default=None
)

_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")


def record_model(model: Optional[str]) -> None:
    """Count one LLM call answered by ``model`` (no-op without a tally)."""
    tally = current_model_tally.get()
    if tally is None or not model or not isinstance(model, str):
        return
    tally[model] = tally.get(model, 0) + 1


def primary_model(tally: Optional[dict]) -> Optional[str]:
    """The model that answered most calls of the request (None if none)."""
    if not tally:
        return None
    return max(tally.items(), key=lambda kv: kv[1])[0]


def cached_tokens(usage: dict) -> Optional[int]:
    """Prompt tokens the server took from its prefix cache; None if it did not
    say. vLLM before 0.33 leaves the field out for a prompt with no hit too."""
    details = usage.get("prompt_tokens_details")
    n = details.get("cached_tokens") if isinstance(details, dict) else None
    return n if type(n) is int and n >= 0 else None


# The calls of a turn's main loop; the wrap-up is apart because it is sent
# without the tools, so its prompt starts differently.
_LOOP_CALLS = ("main_turn", "forced_clarification", "forced_required")


def _which_call(purpose: str, agg: Optional[dict]) -> str:
    """first / later / wrap_up of a chat turn, or other (helpers, agents)."""
    if purpose.startswith("wrap_up"):
        return "wrap_up"
    if purpose not in _LOOP_CALLS or agg is None:
        return "other"
    return "later" if any(p in agg for p in _LOOP_CALLS) else "first"


def record_api_usage(payload: bytes) -> None:
    """Count the cache figure of an answered /v1 request. ``payload`` is the
    JSON answer or the end of the event stream. Metric only: the gateway counts
    the tokens. Never raises: the client already has its answer."""
    from metrics import observe_prompt_cache
    for line in reversed(payload.splitlines()):
        try:
            data = json.loads(line.removeprefix(b"data:"))
            usage = data.get("usage")
            if usage:
                observe_prompt_cache("api", data.get("model"), int(usage["prompt_tokens"]),
                                     cached_tokens(usage))
                return
        except (ValueError, TypeError, KeyError, AttributeError):
            continue   # not a data line, cut off, or not in the expected form


def record_usage(purpose: str, usage: Optional[dict], model: Optional[str] = None) -> None:
    """Fold ``usage`` into the current request's aggregator under ``purpose``.

    No-op if no aggregator is bound, or if ``usage`` is empty / None.
    Tolerates missing keys (some vLLM builds omit ``total_tokens``); the
    fallback recomputes it from ``prompt_tokens + completion_tokens`` so
    downstream consumers always see a populated ``total_tokens``.

    Also mirrors the per-call totals into the Prometheus
    ``munin_vllm_tokens_total`` counter (P1 #12). The Prometheus side
    fires even without an aggregator bound — it's process-wide, not
    request-scoped.
    """
    record_model(model)
    if not usage:
        return
    prompt = int(usage.get("prompt_tokens", 0) or 0)
    completion = int(usage.get("completion_tokens", 0) or 0)
    cached = cached_tokens(usage)
    agg = current_usage_aggregator.get()
    # Prometheus first — fires regardless of aggregator state.
    if prompt or completion:
        from metrics import observe_prompt_cache, observe_vllm_tokens
        observe_vllm_tokens(purpose, prompt, completion)
        observe_prompt_cache(_which_call(purpose, agg), model, prompt, cached)
    by_model = current_model_usage.get()
    if by_model is not None and model and isinstance(model, str):
        mslot = by_model.setdefault(model, {k: 0 for k in _KEYS})
        mslot["prompt_tokens"] += prompt
        mslot["completion_tokens"] += completion
        mslot["total_tokens"] += int(usage.get("total_tokens", 0) or 0) or (prompt + completion)
    if agg is None:
        return
    slot = agg.setdefault(purpose, {k: 0 for k in _KEYS})
    slot["prompt_tokens"] += prompt
    slot["completion_tokens"] += completion
    # Per call: a call without total_tokens adds prompt + completion. Summing
    # first and filling in the total only while it was still 0 dropped every
    # later call's tokens from the total.
    slot["total_tokens"] += int(usage.get("total_tokens", 0) or 0) or (prompt + completion)
    if cached is not None:
        slot["cached_tokens"] = slot.get("cached_tokens", 0) + cached
        slot["cached_of"] = slot.get("cached_of", 0) + prompt


def aggregate_totals(agg: dict) -> dict:
    """Sum each key across every purpose. Produces an OpenAI-shaped usage
    dict ready to drop into the ``done`` SSE event so the gateway scanner
    parses the cumulative total instead of just the last call."""
    totals = {k: 0 for k in _KEYS}
    for slot in agg.values():
        for k in _KEYS:
            totals[k] += int(slot.get(k, 0) or 0)
    if totals["total_tokens"] == 0 and (totals["prompt_tokens"] or totals["completion_tokens"]):
        totals["total_tokens"] = totals["prompt_tokens"] + totals["completion_tokens"]
    return totals
