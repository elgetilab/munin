"""
Per-request context for MCP tool execution.

Some tools need access to the authenticated user (e.g. search_user_docs must
filter Qdrant by user_email). Rather than threading context through every
tool signature, we expose it via a ContextVar that chat_service sets before
dispatching tool calls.
"""

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, Optional

current_user_email: ContextVar[Optional[str]] = ContextVar(
    "current_user_email", default=None
)
current_conversation_id: ContextVar[Optional[str]] = ContextVar(
    "current_conversation_id", default=None
)
current_project_id: ContextVar[Optional[str]] = ContextVar(
    "current_project_id", default=None
)
# Active persona id (e.g. "chat", "code", "research"). Set by
# chat_service.stream_chat_completion alongside the other request-scoped
# vars; read by logging_config so every log line in the request carries
# the persona without per-call-site plumbing.
current_persona: ContextVar[Optional[str]] = ContextVar(
    "current_persona", default=None
)

# Deferred-tool unlock set (P1 #7 / tool_search). The vLLM `tools` schema
# only carries a small core set; `tool_search` discovers other tools and
# adds their names here. `_openai_tools_schema` unions core + this set so
# a discovered tool stays in the schema for the rest of the request.
# chat_service binds a fresh set() per request; the tool_search handler
# mutates it in place. None means "no deferral wired" (the schema builder
# then falls back to core-only, which is still safe).
current_unlocked_tools: ContextVar[Optional[set]] = ContextVar(
    "current_unlocked_tools", default=None
)

# §28 Sprint B: tag-scoped search. chat_service.stream_chat_completion
# reads the `tags` field from the request body and sets this ContextVar
# before dispatching tool calls. Search tools (paper_search,
# semantic_scholar_search, search) read it to scope their Qdrant
# queries. Shape: a list of {"kind": "topic"|"group"|"contributor",
# "value": str}; empty list or None means unfiltered.
current_query_tags: ContextVar[Optional[list[dict]]] = ContextVar(
    "current_query_tags", default=None
)

# Synchronous push-style SSE emitter. Signature: `emit(event_name, data_dict)`.
# chat_service sets this before dispatching tool calls so that nested async
# work (notably the agent executor) can stream progress without changing tool
# return shapes. Expected to be non-blocking (put-no-wait on a queue).
EmitterFn = Callable[[str, dict], None]
current_sse_emitter: ContextVar[Optional[EmitterFn]] = ContextVar(
    "current_sse_emitter", default=None
)

# Provenance controls (design D29). Two config-not-inference levers the model
# never sets: `current_egress` (what the network layer may reach) and
# `current_corpus_scope` (which document provenances an answer may draw on).
# Defaults are permissive (full / all) to preserve current behaviour; a
# certification or benchmark run forces the strict pair (off / curated_only).
# Read + enforced via `provenance.py`; recorded in every agent trace. They are
# separate controls because egress-off is necessary but not sufficient for a
# private-corpus claim - a cached OA paper answers without touching the network.
current_egress: ContextVar[str] = ContextVar("current_egress", default="full")
current_corpus_scope: ContextVar[str] = ContextVar(
    "current_corpus_scope", default="all"
)

# Confabulated-ref audit (design D16 / §4.1). Search/paper tools add every DOI
# they surface here as they fan out; the `source` agent checks membership so a
# `{doi}` that was NEVER in a prior tool result this conversation is flagged as
# model-generated in the trace (a confabulated DOI can resolve to a real but
# WRONG paper with a perfect grounding envelope - the worst failure mode).
# `None` means "not wired" (no audit possible); chat_service binds a fresh set
# per request. This turns speculation into a log line.
current_seen_dois: ContextVar[Optional[set]] = ContextVar(
    "current_seen_dois", default=None
)

# URL allowlist for web_fetch (Bug 4b, 2026-06-01). web_search and
# paper_search add every result URL here as they fan out; web_fetch
# rejects URLs not in the set with a synthetic error nudging the model
# to search first. Seeded per request from the conversation's persisted
# tool_calls so URLs surfaced in earlier turns remain fetchable.
# `None` means "no gate wired" (open mode, no rejection); chat_service
# always binds a fresh set per request.
current_search_urls: ContextVar[Optional[set]] = ContextVar(
    "current_search_urls", default=None
)


@dataclass(frozen=True)
class ActionScope:
    """Where a call of an external tool may be put before the user (ADR 0007).
    ``held`` is shared by all calls of the turn: the calls waiting for the turn
    to end, when they are saved with the answer."""
    user_key: str
    conversation_id: str
    held: list
    call_id: str = ""


# None means that nobody can be asked, so an external tool is refused. Only the
# main loop of a saved chat sets it, around one call at a time; the executor
# clears it before it runs any tool code.
current_action_scope: ContextVar[Optional[ActionScope]] = ContextVar(
    "current_action_scope", default=None
)

# The approved action whose handler is running; action_runner sets it.
current_action_id: ContextVar[Optional[str]] = ContextVar(
    "current_action_id", default=None
)
