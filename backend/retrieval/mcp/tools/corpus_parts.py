"""What the corpus pack adds to the general tools (evidence_parts.py): our own papers as the
first tier of `search`, passages of their full text, and papers by their title."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any, Optional

import provenance as P
from agent_trace import AgentTrace

from . import evidence_parts as parts
from . import paper_reading
from .evidence_parts import TIER_CORPUS

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# The tier of `search`
# ---------------------------------------------------------------------------

async def _ask(ask: parts.Ask) -> dict:
    from mcp.tools.papers import paper_search
    return await paper_search(queries=ask.variants, top_k=ask.top_k, tags=ask.tags)


def _norm_corpus(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        # `paper_search` emits the abstract excerpt as `excerpt`, NOT `abstract`
        # (see papers.py::_qdrant_search_one, "Surface a short abstract excerpt").
        # Reading only `abstract` here meant EVERY corpus hit in `search` came
        # back with an empty snippet, so the model had a bare title and could
        # neither judge relevance nor extract a value without a follow-up
        # `source` read. That manufactured tool calls on every research turn.
        # Found 2026-08-27 on the iLOV reproducer. `abstract` stays as a
        # fallback so any other caller shape still works.
        snippet = (r.get("excerpt") or r.get("abstract") or "")[:300]
        out.append({"source_type": TIER_CORPUS, "title": r.get("title"),
                    "doi": r.get("doi"), "snippet": snippet,
                    "score": r.get("score"), "year": r.get("year"),
                    "authors": (r.get("authors") or [])[:6]})
    return out


async def _coverage(ask: parts.Ask, answer: dict, scoped_n: int) -> Optional[str]:
    """Coverage note (D18): if a sub-corpus scope is active, compare scoped vs
    unscoped corpus hits so a scoping artifact is never read as a corpus gap."""
    if not (answer or {}).get("applied_tags"):
        return None
    from mcp.tools.papers import paper_search
    # Same variants as the scoped call, or the comparison would be against a
    # different expansion (and would burn a fourth expansion call).
    unscoped = await paper_search(queries=ask.variants, top_k=ask.top_k, tags=[])
    unscoped_n = len((unscoped or {}).get("results", []))
    coverage_note = (f"{scoped_n} in the active scope; "
                     f"{unscoped_n} consortium-wide.")
    ask.trace.decide("scoped coverage", scoped=scoped_n, unscoped=unscoped_n)
    if scoped_n == 0 and unscoped_n > 0:
        coverage_note += (" The answer may be outside your current scope - "
                          "widen it to search the whole consortium corpus.")
    return coverage_note


# ---------------------------------------------------------------------------
# A paper by its title
# ---------------------------------------------------------------------------

async def _resolve_title(title: str, tr: AgentTrace) -> dict:
    """Fuzzy title -> {resolved_doi} or {ambiguous: [candidates]}."""
    from mcp.tools.papers import paper_search
    res = await paper_search(query=title, top_k=5)
    hits = (res or {}).get("results") or (res or {}).get("papers") or []
    cands = [{"doi": h.get("doi"), "title": h.get("title"),
              "score": h.get("score")} for h in hits if h.get("doi")]
    tr.decide("fuzzy title resolve", title=title, n_candidates=len(cands))
    if not cands:
        return {"ambiguous": []}
    # Clear winner only if the top score meaningfully beats the runner-up.
    top = cands[0]
    if len(cands) == 1:
        return {"resolved_doi": top["doi"]}
    s0, s1 = top.get("score") or 0, cands[1].get("score") or 0
    if isinstance(s0, (int, float)) and isinstance(s1, (int, float)) and s0 - s1 >= 0.05:
        return {"resolved_doi": top["doi"], "candidates": cands}
    return {"ambiguous": cands}


async def _settle_title(title: str, tr: AgentTrace) -> "parts.Settled | dict":
    r = await _resolve_title(title, tr)
    if "resolved_doi" in r:
        return await paper_reading.audited(r["resolved_doi"], tr, r.get("candidates"))
    return {"outcome": "ambiguous", "candidates": r.get("ambiguous", []),
            "ref_resolved": {"title": title}}


# ---------------------------------------------------------------------------
# mode="evidence": chunk-level retrieval with citable provenance
# ---------------------------------------------------------------------------
# Why this exists. `papers_bge` holds ONE vector per paper, built from title +
# abstract, so a measured value that lives in a methods section or a table is
# unreachable by paper-level retrieval. Measured 2026-08-27 on the iLOV
# reproducer: the model compensated by hand-fetching 11-14 documents per turn,
# ~60% of all its tool calls. This mode retrieves CHUNKS from `papers_chunks`
# instead, which is the missing depth axis (paper -> chunk -> scored evidence).
#
# It returns EVIDENCE, not prose: ranked passages, each carrying the identity
# and locator needed to cite it. Composing an answer is the caller's job.

CHUNKS_COLLECTION = os.getenv("CHUNKS_COLLECTION", "papers_chunks")
EVIDENCE_TOP_K = int(os.getenv("EVIDENCE_TOP_K", "8") or 8)
EVIDENCE_FETCH = int(os.getenv("EVIDENCE_FETCH", "40") or 40)
# At most N chunks from any one paper, so a single verbose document cannot
# occupy the whole evidence set and crowd out corroboration.
EVIDENCE_PER_PAPER = int(os.getenv("EVIDENCE_PER_PAPER", "2") or 2)

_EVIDENCE_SYSTEM = (
    "You score passages for whether they ANSWER a question. For each numbered "
    "passage return one line: the passage number, a colon, a score from 0 "
    "to 10 and a reason of at most 15 words, for example `3: 7 gives the "
    "value but for a different mutant`. 10 means the "
    "passage states the answer explicitly; 5 means it is on-topic but does not "
    "state it; 0 means irrelevant. Judge only what the passage SAYS. Never use "
    "outside knowledge. Return nothing but the numbered lines."
)


# `n: s`, `[n]: s`, `[n]. s`, and the angle-bracket shapes Sage-A1.5 copies
# from the old `<n>: <0-10>` prompt template: `<n>: s` and `<n: s>`. Measured
# 2026-12-06 in the Phase 3.3 Deep Research A/B: about 100 replies per 48 jobs
# came back that way and every one fell back to cosine order. A bracket or a
# delimiter must follow the number, so prose and `n s` stay unscored.
_SCORE_LINE = re.compile(
    r"\s*[\[<(]?\s*(\d+)\s*(?:[\]>)]\s*[:.)=-]?|[:.)=-])\s*(\d+(?:\.\d+)?)")


def _parse_scores(content: str, n: int) -> list[float]:
    """Scores from the judge, defaulting to -1 (unscored) on any malformed line.

    Degrades to the cosine order rather than raising: a scorer failure must
    never take out the retrieval it was only meant to reorder.

    The leading bracket is OPTIONAL because the judge intermittently echoes the
    `[n]` numbering it is shown in the passage block instead of the bare `n:`
    the system prompt asks for. Measured 2026-08-31 against the live index: 2 of
    4 identical calls came back as `[1]: 5 ...`, and because every line then
    failed to match, the whole result silently fell back to cosine order with
    score=null. That is the degrade path doing its job on a parser bug rather
    than a scorer failure, which is exactly why it went unnoticed: the result
    still looks well-formed, just unranked.
    """
    out = [-1.0] * n
    for line in (content or "").splitlines():
        m = _SCORE_LINE.match(line)
        if not m:
            continue
        i, sc = int(m.group(1)) - 1, float(m.group(2))
        if 0 <= i < n:
            out[i] = max(0.0, min(10.0, sc))
    return out


async def _mode_evidence(question: str, refs: list, tags, tr) -> dict:
    """Retrieve and score chunks.

    Returns {evidence, n_candidates, scored, n_scored, judge}. `scored` is True
    only when the judge's reply actually parsed, so a caller can tell a ranked
    result from a cosine-ordered fallback; `judge` says which of the two failure
    modes occurred. See the block above the return for why they are separate.
    """
    from qdrant_client import http as _qh  # noqa: F401  (import guard only)
    import database as _db
    from mcp.tools.papers import _build_tag_filter
    from ..context import current_query_tags
    from .source import _coerce_ref, _vllm_answer

    eff_tags = tags if tags is not None else current_query_tags.get()
    qfilter = _build_tag_filter(eff_tags)

    # Scope to specific papers when the caller named them.
    dois = [d for d in ((_coerce_ref(r) or {}).get("doi") for r in (refs or [])) if d]
    if dois:
        from qdrant_client import models as _m
        cond = _m.FieldCondition(key="doi", match=_m.MatchAny(any=dois))
        qfilter = (_m.Filter(must=[cond]) if qfilter is None
                   else _m.Filter(must=list(getattr(qfilter, "must", []) or []) + [cond]))

    def _retrieve():
        """The encoder and Qdrant both block, so this runs in a thread. None
        when the chunk index does not exist."""
        qc = _db.get_qdrant()
        try:
            qc.get_collection(CHUNKS_COLLECTION)
        except Exception:
            return None
        vec = _db.get_paper_encoder().encode(_db.PAPER_QUERY_PREFIX + question).tolist()
        return qc.query_points(collection_name=CHUNKS_COLLECTION, query=vec,
                               limit=EVIDENCE_FETCH, query_filter=qfilter).points

    hits = await asyncio.to_thread(_retrieve)
    if hits is None:
        return {"evidence": [], "n_candidates": 0,
                "reason": (f"{CHUNKS_COLLECTION} is not built yet; "
                           "chunk-level evidence is unavailable")}
    tr.decide("chunk retrieval", n=len(hits), scoped=bool(dois), tagged=bool(eff_tags))
    if not hits:
        return {"evidence": [], "n_candidates": 0}

    # Cap per paper BEFORE scoring so the judge's budget is spent on breadth.
    per: dict = {}
    cands = []
    for h in hits:
        pl = h.payload or {}
        key = pl.get("paper_id") or pl.get("doi") or ""
        if per.get(key, 0) >= EVIDENCE_PER_PAPER:
            continue
        per[key] = per.get(key, 0) + 1
        cands.append((h, pl))
    cands = cands[:EVIDENCE_FETCH]

    # ONE batched judge call, not one per candidate.
    numbered = "\n\n".join(
        f"[{i+1}] {(pl.get('chunk_text') or '')[:900]}" for i, (_h, pl) in enumerate(cands))
    res = await _vllm_answer(_EVIDENCE_SYSTEM,
                             f"Question: {question}\n\nPassages:\n{numbered}",
                             max_tokens=1200, enable_thinking=False)
    call_ok = not res.get("error")
    scores = _parse_scores(res.get("content", ""), len(cands)) if call_ok else [-1.0] * len(cands)
    # Cost accounting keys on the CALL, never on the parse: an unreadable reply
    # still cost a round trip and it must show up as one.
    tr.llm(1 if call_ok else 0)

    # `scored` reports whether the result is actually JUDGE-ranked, not whether
    # the judge was reachable. Until 2026-08-31 it keyed on the call, so the
    # bracketed-numbering parser bug shipped a cosine-ordered result that
    # announced itself as scored, with every passage carrying score=null. Three
    # outcomes, three different remedies, so keep them distinguishable:
    #   ok       judged and ranked
    #   unparsed judge answered but the reply could not be read -> PARSER bug
    #   error    judge never answered                           -> vLLM problem
    n_scored = sum(1 for s in scores if s >= 0)
    judge = "ok" if n_scored else ("error" if not call_ok else "unparsed")
    if call_ok and not n_scored:
        logger.warning(
            "evidence judge: 0/%d candidates parsed from %d reply lines; "
            "falling back to cosine order. First line: %r",
            len(cands), len((res.get("content") or "").splitlines()),
            ((res.get("content") or "").splitlines() or [""])[0][:120])

    out = []
    for (h, pl), sc in zip(cands, scores):
        quote = (pl.get("chunk_text") or "").strip()
        doi, pid = pl.get("doi"), pl.get("paper_id")
        # Evidence with no locator is not evidence: drop rather than return it
        # unattributed. bibref.py exists because invented attributions shipped.
        if not quote or not (doi or pid) or pl.get("chunk_index") is None:
            continue
        out.append({
            "quote": quote,                      # verbatim; never model-generated
            "relevance": round(float(h.score), 4),
            "score": None if sc < 0 else sc,
            "ref": {"doi": doi, "title": pl.get("title"), "authors": pl.get("authors"),
                    "year": pl.get("year"), "journal": pl.get("journal")},
            "locator": {"paper_id": pid, "chunk_index": pl.get("chunk_index"),
                        "total_chunks": pl.get("total_chunks")},
            "origin": P.ORIGIN_LOCAL_KB,
            "extraction_method": "grobid_chunk",
        })
    # Judge score first when we have one, cosine as the tie-break and fallback.
    out.sort(key=lambda e: (-(e["score"] if e["score"] is not None else -1),
                            -e["relevance"]))
    return {"evidence": out[:EVIDENCE_TOP_K], "n_candidates": len(cands),
            "scored": bool(n_scored), "n_scored": n_scored, "judge": judge}


async def _search_passages(question: str, refs: list, tags: Any, tr: AgentTrace) -> dict:
    return await _mode_evidence(question, refs, tags, tr)


# The papers are local full texts: trusted most, asked first, and the hits of the other
# tiers are measured on the scale of their scores.
parts.add_tier(parts.Tier(
    source_type=TIER_CORPUS, name="corpus", trust=0, first=True, must_answer=True, rated=True,
    takes_tags=True,
    ask=_ask, normalise=lambda rows, ask: _norm_corpus(rows), ref=parts.hit_ref, coverage=_coverage))
parts.add_resolver(parts.Resolver(
    kind="title", order=30, takes=lambda ref: ref.get("title") or None, settle=_settle_title,
    read=paper_reading.read, compares=False))
parts.set_passages(_search_passages)
