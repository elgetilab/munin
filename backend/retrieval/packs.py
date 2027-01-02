"""The packs: which parts of Munin this installation has (ADR 0015).

MUNIN_PACKS lists them, ``corpus,science`` when it is not set. Set but empty, or ``none``,
switches both off. MUNIN_CORPUS=0 stays and means "without corpus".

    corpus    our own collection of papers: search, citation graph, tags, map, ingest
    science   outside literature: scholarly search, DOI lookup and checks, citation
              export; and the tools for structures, primers and labkit

Everything else is core and always there. `source`, `search` and Deep Research are core
too: a pack registers its parts with them (mcp/tools/evidence_parts.py), and without it they
work on what is left, web pages and uploads, and say what they cannot do. MUNIN_DISABLED_TOOLS switches off single tools on top of this.

This table is the only place that says what belongs to a pack. Code asks with ``on`` or
``has``. What prompts and tool descriptions say without a pack is in pack_texts.py. An
extension's tools belong to no pack.

Only the standard library at import, so that tests and tools can read it anywhere.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


class PackError(RuntimeError):
    """A setting that names no pack. Stops the start."""


@dataclass(frozen=True)
class Pack:
    title: str
    tools: frozenset
    # Modules with a router. Their routes answer 404 without the pack.
    routes: frozenset = frozenset()
    # Work at the start: connections, encoders, indexes, background tasks.
    startup: frozenset = frozenset()
    # What runs around a tool call or an answer.
    hooks: frozenset = frozenset()
    # Modules that are imported only with the pack. Those of both packs come with either.
    modules: frozenset = frozenset()
    # Parts of the page. The page reads the active packs from /api/system (slice E6).
    interface: frozenset = frozenset()


_PAPER_MODULES = frozenset({"mcp.tools.papers", "mcp.tools.paper_reading", "mcp.tools.read_paper"})

PACKS = {
    "corpus": Pack(
        title="paper corpus",
        tools=frozenset({
            "paper_search", "get_citations", "get_references", "get_author_papers",
            "get_paper_pdf", "check_papers_availability", "browse_tag_papers",
        }),
        routes=frozenset({"corpus_routes", "paper_routes"}),
        startup=frozenset({"neo4j", "paper_encoders", "paper_indexes", "contributors_sync"}),
        hooks=frozenset({"scope_tags"}),
        modules=_PAPER_MODULES | {"mcp.tools.corpus_parts", "mcp.tools.knowledge"},
        interface=frozenset({"knowledge_page", "attach_knowledge", "paper_search_page", "paper_upload_page"}),
    ),
    "science": Pack(
        title="literature and lab tools",
        tools=frozenset({
            "semantic_scholar_search", "paper_lookup", "s2_get_citations", "s2_get_references",
            "export_citations", "show_protein", "design_primers",
        }),
        hooks=frozenset({"bibref", "citecheck", "science_checks", "labkit_hints"}),
        modules=_PAPER_MODULES | {"mcp.tools.science_parts", "mcp.tools.s2_citations", "mcp.tools.citations"},
    ),
}

# Every other tool of Munin's own. Written out, so that a new tool has to be put somewhere
# (tests/test_packs.py).
CORE_TOOLS = frozenset({
    "ask_clarification", "calculate", "compile_latex", "compute", "create_artifact",
    "edit_python", "faq", "get_current_project", "guide", "list_artifacts", "list_documents",
    "list_projects", "llm_summarize", "read_artifact", "recall", "run_python",
    "sandbox_reset", "save_artifact_to_documents", "search", "search_past_conversations",
    "search_user_docs", "set_plan", "source", "tool_search", "transcribe_equation",
    "update_artifact", "update_plan_item", "view_attachment", "web_fetch", "web_search",
})


def resolve(env=None) -> frozenset:
    """The active packs from the environment. Raises PackError."""
    env = os.environ if env is None else env
    raw = env.get("MUNIN_PACKS")
    if raw is None:
        names = set(PACKS)
    else:
        names = {n.strip().lower() for n in raw.split(",") if n.strip()}
        if names == {"none"}:
            names = set()
    if unknown := sorted(names - set(PACKS)):
        raise PackError(f"MUNIN_PACKS names {', '.join(map(repr, unknown))}. The packs are "
                        f"{' and '.join(PACKS)}; an empty value or none switches both off.")
    if env.get("MUNIN_CORPUS", "1") == "0":
        names.discard("corpus")
    return frozenset(names)


_ACTIVE = resolve()
_OWNER = {part: name for name, pack in PACKS.items()
          for part in (*pack.startup, *pack.hooks, *pack.routes)}


def active() -> list[str]:
    return [name for name in PACKS if name in _ACTIVE]


def on(name: str) -> bool:
    if name not in PACKS:
        raise PackError(f"there is no pack {name!r}; the packs are {' and '.join(PACKS)}")
    return name in _ACTIVE


def has(part: str) -> bool:
    """Whether the pack that owns this startup step, hook or router is on."""
    return on(_OWNER[part])


def tools_off() -> frozenset:
    return frozenset().union(*(p.tools for name, p in PACKS.items() if not on(name)))


def guard(module: str) -> list:
    """Dependencies for include_router: none while the pack is on, else one that answers
    every route of the module with 404."""
    name = _OWNER[module]
    if on(name):
        return []
    from fastapi import Depends, HTTPException

    async def refuse() -> None:
        raise HTTPException(status_code=404, detail={"error": {
            "code": "pack_off", "pack": name,
            "message": f"This installation has no {PACKS[name].title}."}})
    return [Depends(refuse)]
