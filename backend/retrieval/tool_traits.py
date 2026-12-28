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
from typing import Optional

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


_EXTENSION_TOOLS: dict[str, Traits] = {}


def add(name: str, traits: Traits) -> None:
    _EXTENSION_TOOLS[name] = traits


def get(name: Optional[str]) -> Optional[Traits]:
    """The traits of an extension's tool; None for a core or unknown tool."""
    return _EXTENSION_TOOLS.get(name or "")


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
    return (RECORD_TOOLS | FILE_TOOLS | _BACKS["artifact"] | _BACKS["read"] | _MODEL_TEXT
            | {"guide", "labkit"})


def _clear_for_tests() -> None:
    _EXTENSION_TOOLS.clear()
