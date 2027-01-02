"""
MCP Tool implementations.

Each module provides functions that implement MCP tools:
- web.py: web_search, web_fetch
- papers.py: paper_search, semantic_scholar_search, paper_lookup, get_citations, get_references, get_author_papers, get_paper_pdf, check_papers_availability
- llm.py: llm_summarize
- documents.py: search_user_docs, list_documents
- knowledge.py: browse_tag_papers
"""

import packs

from .web import web_search, web_fetch_content
from .llm import llm_summarize
from .documents import search_user_docs, list_documents, view_attachment
from .equation import transcribe_equation
from .faq import faq
from .source import source
from .search_agent import search
from .compute_agent import compute
from .structures import show_protein
from .primers import design_primers
from .chats import search_past_conversations
from .memory import recall
from .artifacts import (
    create_artifact,
    read_artifact,
    update_artifact,
    list_artifacts,
    save_artifact_to_documents,
)
from .projects import list_projects, get_current_project
from .calculator import calculate
from .sandbox import edit_python, run_python, sandbox_reset, sandbox_shutdown
from .latex import compile_latex
from .clarification import (
    ask_clarification,
    validate_clarification_payload,
    render_markdown_fallback,
)
from .tool_search import tool_search

# The paper modules come only with their pack (packs.py), after the general tools they
# register with (evidence_parts.py).
if packs.active():
    from .papers import (
        paper_search,
        semantic_scholar_search,
        paper_lookup,
        get_citations,
        get_references,
        get_author_papers,
        get_paper_pdf,
        check_papers_availability,
    )
if packs.on("corpus"):
    from . import corpus_parts  # noqa: F401
    from .knowledge import browse_tag_papers
if packs.on("science"):
    from . import science_parts  # noqa: F401
    from .s2_citations import s2_get_citations, s2_get_references
    from .citations import export_citations

__all__ = [
    "web_search",
    "web_fetch_content",
    "paper_search",
    "semantic_scholar_search",
    "paper_lookup",
    "source",
    "search",
    "compute",
    "get_citations",
    "get_references",
    "s2_get_citations",
    "s2_get_references",
    "get_author_papers",
    "get_paper_pdf",
    "check_papers_availability",
    "llm_summarize",
    "search_user_docs",
    "list_documents",
    "browse_tag_papers",
    "view_attachment",
    "transcribe_equation",
    "faq",
    "search_past_conversations",
    "recall",
    "create_artifact",
    "read_artifact",
    "update_artifact",
    "list_artifacts",
    "save_artifact_to_documents",
    "show_protein",
    "design_primers",
    "list_projects",
    "get_current_project",
    "export_citations",
    "calculate",
    "run_python",
    "edit_python",
    "sandbox_reset",
    "sandbox_shutdown",
    "compile_latex",
    "ask_clarification",
    "validate_clarification_payload",
    "render_markdown_fallback",
    "tool_search",
]
__all__ = [name for name in __all__ if name in globals()]     # without those of a missing pack
