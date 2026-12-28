"""What the turn loop has to know about a tool beyond its schema.

These facts used to be name lists in claim_audit.py, chat_service.py and
turn_results.py. A tool from an extension was in none of them, so its files did
not show up and a true "I saved the report" was flagged as unbacked. Core tools
are listed here; an extension states the same facts when it registers a tool
(munin_ext.register_tool).

Pure stdlib and no imports from the service: the weekly chat review imports
claim_audit.py, and with it this file, outside the container.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

# What a call can change (ADR 0006):
#   read       nothing.
#   workspace  only the user's own chat, artifacts, documents and sandbox.
#   external   anything else. The user approves each call first (ADR 0007). No
#              core tool is external, and a tool without a mark counts as
#              external.
EFFECTS = ("read", "workspace", "external")

# Seconds until the executor stops a call (ADR 0008). They end a call that
# hangs; they do not pace a slow one. Each sits well above the slowest calls of
# 30 days in production (munin_mcp_tool_duration_seconds, 2026-12-28): 99% of
# source, web_search and web_fetch calls and all of search ended within 60 s,
# while single calls of source and run_python took longer.
DEFAULT_TIMEOUT_S = 60       # lookups in stores and one or two web requests
_WEB_S = 180                 # several web requests with retries
_SANDBOX_S = 300             # one run is at most 120 s; plus the queue and a repair
_AGENT_S = 600               # several model calls, each with its own limit up to 300 s
_COMPUTE_S = 900             # three rounds of writing (120 s) and running (120 s) code

# Characters of a result that is streamed and stored; the model gets far less
# (tool_result.TOOL_RESULT_CHAR_LIMIT). Large enough that no result seen so far
# comes near it.
DEFAULT_MAX_OUTPUT = 400_000

_CORE = {
    # name: (effect, seconds)
    "ask_clarification": ("read", DEFAULT_TIMEOUT_S),
    "browse_tag_papers": ("read", DEFAULT_TIMEOUT_S),
    "calculate": ("read", DEFAULT_TIMEOUT_S),
    "check_papers_availability": ("read", DEFAULT_TIMEOUT_S),
    "compile_latex": ("workspace", _SANDBOX_S),
    "compute": ("workspace", _COMPUTE_S),
    "create_artifact": ("workspace", DEFAULT_TIMEOUT_S),
    "design_primers": ("workspace", _WEB_S),
    "edit_python": ("workspace", _SANDBOX_S),
    "export_citations": ("read", _WEB_S),
    "faq": ("read", DEFAULT_TIMEOUT_S),
    "get_author_papers": ("read", DEFAULT_TIMEOUT_S),
    "get_citations": ("read", DEFAULT_TIMEOUT_S),
    "get_current_project": ("read", DEFAULT_TIMEOUT_S),
    "get_paper_pdf": ("read", DEFAULT_TIMEOUT_S),
    "get_references": ("read", DEFAULT_TIMEOUT_S),
    "guide": ("read", DEFAULT_TIMEOUT_S),
    "list_artifacts": ("read", DEFAULT_TIMEOUT_S),
    "list_documents": ("read", DEFAULT_TIMEOUT_S),
    "list_projects": ("read", DEFAULT_TIMEOUT_S),
    "llm_summarize": ("read", _SANDBOX_S),
    "paper_lookup": ("read", _WEB_S),
    "paper_search": ("read", _WEB_S),
    "read_artifact": ("read", DEFAULT_TIMEOUT_S),
    "recall": ("read", DEFAULT_TIMEOUT_S),
    "run_python": ("workspace", _SANDBOX_S),
    "s2_get_citations": ("read", _WEB_S),
    "s2_get_references": ("read", _WEB_S),
    "sandbox_reset": ("workspace", _WEB_S),
    "save_artifact_to_documents": ("workspace", _WEB_S),
    "search": ("read", _AGENT_S),
    "search_past_conversations": ("read", DEFAULT_TIMEOUT_S),
    "search_user_docs": ("read", DEFAULT_TIMEOUT_S),
    "semantic_scholar_search": ("read", _WEB_S),
    "set_plan": ("workspace", DEFAULT_TIMEOUT_S),
    "show_protein": ("workspace", _WEB_S),
    "source": ("read", _AGENT_S),
    "tool_search": ("read", DEFAULT_TIMEOUT_S),
    "transcribe_equation": ("read", _WEB_S),
    "update_artifact": ("workspace", DEFAULT_TIMEOUT_S),
    "update_plan_item": ("workspace", DEFAULT_TIMEOUT_S),
    "view_attachment": ("read", DEFAULT_TIMEOUT_S),
    "web_fetch": ("read", _SANDBOX_S),
    "web_search": ("read", _WEB_S),
}

CLAIM_KINDS = frozenset({"artifact", "read"})

# The result IS an artifact record: {"id", "title", "content_type", ...}.
RECORD_TOOLS = frozenset({"create_artifact", "show_protein", "design_primers"})
# The result lists files: {"artifacts": [{"registered_artifact_id", ...}]}.
FILE_TOOLS = frozenset({"run_python", "edit_python", "compute", "compile_latex"})

# Tools whose call backs a claim of each class. Anything that writes the
# document (or a file the reply may be describing) backs an artifact claim.
_BACKS = {
    "artifact": frozenset({
        "create_artifact", "update_artifact", "save_artifact_to_documents",
        "run_python", "edit_python", "compile_latex",
    }),
    "read": frozenset({
        "source", "web_fetch", "web_search", "search", "paper_search",
        "paper_lookup", "semantic_scholar_search", "s2_get_citations",
        "s2_get_references", "search_user_docs", "view_attachment", "run_python",
        "edit_python", "compute", "read_artifact", "search_past_conversations",
        "deep_research",
    }),
}

# Tools that hand back text the model wrote itself: code output, documents it
# saved, memories, snippets of its earlier answers. An address in such a result
# is not one that somebody else supplied. Keep in step with MODEL_TEXT_TOOLS in
# frontend/webui/src/lib/knownAddresses.ts.
_MODEL_TEXT = frozenset({
    "run_python", "edit_python", "compute", "calculate", "compile_latex",
    "create_artifact", "update_artifact", "read_artifact", "list_artifacts",
    "save_artifact_to_documents", "llm_summarize", "recall",
    "search_past_conversations", "set_plan", "update_plan_item",
})
# An extension's tool marks each result instead, so that the web UI and stored
# chats see it without knowing the tool.
MODEL_TEXT_KEY = "model_text"


@dataclass(frozen=True)
class Traits:
    """What an extension stated about one of its tools."""
    extension: str
    effect: str
    timeout_s: float
    max_output: int
    resident: bool = False
    produces_artifact: bool = False
    backs_claims: frozenset = frozenset()
    # Only for an external tool: what the user is shown, and whether its target
    # makes one change of two calls with the same action id.
    preview: Optional[Callable[[dict], Awaitable[dict]]] = None
    recognises_repeats: bool = False


_EXTENSION_TOOLS: dict[str, Traits] = {}


def add(name: str, traits: Traits) -> None:
    _EXTENSION_TOOLS[name] = traits


def get(name: Optional[str]) -> Optional[Traits]:
    """The traits of an extension's tool; None for a core or unknown tool."""
    return _EXTENSION_TOOLS.get(name or "")


def effect(name: Optional[str]) -> str:
    t = get(name)
    return t.effect if t else _CORE.get(name or "", ("external",))[0]


def acts_outside(name: Optional[str]) -> bool:
    """Whether a call needs the user's approval. Everything that is not plainly
    read or workspace does."""
    return effect(name) not in ("read", "workspace")


def limits(name: Optional[str]) -> tuple[float, int]:
    """(seconds, characters of the stored result)."""
    t = get(name)
    if t:
        return t.timeout_s, t.max_output
    return _CORE.get(name or "", ("", DEFAULT_TIMEOUT_S))[1], DEFAULT_MAX_OUTPUT


def resident() -> frozenset:
    """Extension tools that are in the model's tool list from the start."""
    return frozenset(n for n, t in _EXTENSION_TOOLS.items() if t.resident)


def lists_files(name: Optional[str]) -> bool:
    t = get(name)
    return name in FILE_TOOLS or bool(t and t.produces_artifact)


def backs(name: Optional[str], claim: str) -> bool:
    t = get(name)
    return name in _BACKS[claim] or bool(t and claim in t.backs_claims)


def returns_model_text(name: Optional[str], result: object = None) -> bool:
    return name in _MODEL_TEXT or (isinstance(result, dict) and result.get(MODEL_TEXT_KEY) is True)


def reserved_names() -> frozenset:
    """Names with a meaning in the core even while the tool itself is off."""
    return (frozenset(_CORE) | RECORD_TOOLS | FILE_TOOLS | _BACKS["artifact"] | _BACKS["read"] | _MODEL_TEXT
            | {"labkit"})


def _clear_for_tests() -> None:
    _EXTENSION_TOOLS.clear()
