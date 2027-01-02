"""What `search`, `source` and Deep Research are put together from (ADR 0015, slice E4).

The general tools know no paper module. They go through what is registered here:

    Tier        one place `search` looks in: how it is asked, when, and how many hits it may fill
    Resolver    one kind of reference `source` can read
    passages    a search for single passages, for `source(mode="evidence")`
    references  the papers a paper cites, for Deep Research

Core registers the web (search_agent.py) and addresses and uploads (source.py), a pack its
own parts when mcp/tools/__init__.py imports it: corpus_parts.py and science_parts.py, and
paper_reading.py for both. Another source, the user's uploads as a tier for example, is one
more `add_tier`. Internal: extensions do not register here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

TIER_CORPUS = "corpus_paper"
TIER_OA = "oa_paper"
TIER_WEB = "web"
# The tiers an answer and its trace always name, also where their pack is off.
KNOWN_TIERS = {TIER_CORPUS: "corpus", TIER_OA: "oa", TIER_WEB: "web"}


@dataclass(frozen=True)
class Ask:
    """One call of `search`, as every tier gets it."""
    variants: list          # the wordings, the user's own first
    top_k: int
    trace: Any
    year: str = ""
    tags: Optional[list] = None     # None: the scope of the conversation
    language: Optional[str] = None
    spans: bool = False     # hits also carry text that may be quoted


@dataclass(frozen=True)
class Tier:
    source_type: str        # in every hit
    name: str               # in the trace
    trust: int              # lower is trusted more: kept of two copies, listed and read first
    ask: Callable[[Ask], Awaitable[dict]]           # {"results": [...]}
    normalise: Callable[[list, Ask], list]          # its rows as hits of `search`
    ref: Callable[[dict], Optional[dict]]           # what `source` reads for a hit; None: nothing to read
    first: bool = False     # asked before the others, which are asked only if it finds too little
    must_answer: bool = False   # an error of a first tier ends the search; else it found nothing
    only_deep: bool = False     # asked with the others at depth='deep', else only when nothing was found
    network: Optional[str] = None   # the kind of fetch it needs (provenance.NET_*)
    # Places kept for it; None: it fills what the others leave. Without a tier of papers the
    # least trusted one does that, whatever its quota.
    quota: Optional[int] = None
    floor: Optional[float] = None   # least relevance of a hit
    rated: bool = False     # its score already is the relevance the others are measured by
    scholarly: bool = True  # its hits count against thin_evidence
    takes_tags: bool = False
    # A sentence for coverage_note, from (ask, its answer, number of hits).
    coverage: Optional[Callable[[Ask, dict, int], Awaitable[Optional[str]]]] = None


@dataclass(frozen=True)
class Settled:
    """What a reference turned out to mean."""
    key: str
    generated: bool = False     # no tool result of this conversation named it
    candidates: Any = None


@dataclass(frozen=True)
class Resolver:
    kind: str               # the field that names the document in an answer
    order: int              # the first one that takes a reference reads it
    # The key in the reference, None when it is not for it. Empty: named, but left blank.
    takes: Callable[[dict], Optional[str]]
    # (key, reference, trace) -> {outcome, ref_resolved, full_text, source, ...}
    read: Callable[[str, dict, Any], Awaitable[dict]]
    # Before reading: what the key means, or a finished answer that says why that is open.
    settle: Optional[Callable[[str, Any], Awaitable["Settled | dict"]]] = None
    compares: bool = True   # also for mode='compare'
    paper: bool = False     # reads papers by their identifier


_tiers: dict[str, Tier] = {}
_resolvers: dict[str, Resolver] = {}
_passages: Optional[Callable[..., Awaitable[dict]]] = None
_references: Optional[Callable[..., Awaitable[dict]]] = None
_papers_only = False


def add_tier(tier: Tier) -> None:
    _tiers[tier.source_type] = tier


def tiers() -> list[Tier]:
    return sorted(_tiers.values(), key=lambda t: t.trust)


def tier(source_type: str) -> Tier:
    return _tiers[source_type]


def add_resolver(resolver: Resolver) -> None:
    _resolvers[resolver.kind] = resolver


def resolvers() -> list[Resolver]:
    return sorted(_resolvers.values(), key=lambda r: r.order)


def compare_papers_only() -> None:
    """mode='compare' takes papers and passes over every other reference."""
    global _papers_only
    _papers_only = True


def papers_only() -> bool:
    return _papers_only


def set_passages(search: Callable[..., Awaitable[dict]]) -> None:
    """``search(question, refs, tags, trace)``."""
    global _passages
    _passages = search


def passages() -> Optional[Callable[..., Awaitable[dict]]]:
    return _passages


def set_references(lookup: Callable[..., Awaitable[dict]]) -> None:
    """``lookup(doi, limit=...)`` -> {"references": [...]}."""
    global _references
    _references = lookup


def references() -> Optional[Callable[..., Awaitable[dict]]]:
    return _references


def hit_ref(hit: dict) -> dict:
    """The reference of a hit from its DOI, address and title."""
    return {k: v for k, v in (("doi", hit.get("doi")), ("url", hit.get("url")),
                              ("title", hit.get("title"))) if v}
