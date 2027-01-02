"""
Paper-related MCP tools.

Provides:
- paper_search: Semantic search over papers using SPECTER (multi-query fan-out)
- semantic_scholar_search: Search Semantic Scholar API (200M+ papers, multi-query fan-out)
- paper_lookup: Look up paper by DOI
- get_citations: Get papers citing a paper
- get_references: Get papers cited by a paper
- get_author_papers: Get papers by an author
- get_paper_pdf: Check PDF availability and get download link
- check_papers_availability: Batch check PDF availability for multiple DOIs
"""

import asyncio
import logging
import os
from typing import Optional
from urllib.parse import quote

import httpx

import database
import packs
import site_config
from database import (
    get_qdrant, get_neo4j, get_paper_encoder,
    PAPER_QUERY_PREFIX, get_pdf_path,
)
from .query_expansion import expand_queries
from ..context import current_query_tags

try:
    from scihub import link as _scihub_link
except ModuleNotFoundError:     # an image built without it (Dockerfile, WITH_SCIHUB)
    def _scihub_link(doi: str) -> dict:
        return {}

logger = logging.getLogger(__name__)


def _build_tag_filter(tags: Optional[list[dict]]):
    """Translate `tags` (list of {kind, value}) into a Qdrant filter object,
    or None when no filter applies.

    - `topic`        → filter on payload.topic_slug (§15 writes this).
    - `group`        → filter on array-member payload.contributors[].group_slug.
    - `contributor`  → filter on array-member payload.contributors[].username
                       (for the #@username shortcut; papers without a
                       contributors[] array won't match, which is correct).

    Multiple tags AND-combine (Qdrant `must`). Unknown kinds are silently
    dropped so the model passing a malformed tag doesn't break the call.
    """
    if not tags:
        return None
    try:
        from qdrant_client.http import models as qm
    except Exception:
        return None
    conds: list = []
    for tag in tags:
        if not isinstance(tag, dict):
            continue
        kind = (tag.get("kind") or "").strip().lower()
        value = tag.get("value")
        if not isinstance(value, str) or not value.strip():
            continue
        value = value.strip().lower()
        if kind == "topic":
            conds.append(
                qm.FieldCondition(key="topic_slug", match=qm.MatchValue(value=value))
            )
        elif kind == "group":
            conds.append(
                qm.FieldCondition(
                    key="contributors[].group_slug",
                    match=qm.MatchValue(value=value),
                )
            )
        elif kind == "contributor":
            conds.append(
                qm.FieldCondition(
                    key="contributors[].username",
                    match=qm.MatchValue(value=value),
                )
            )
    if not conds:
        return None
    return qm.Filter(must=conds)

# Semantic Scholar API
SEMANTIC_SCHOLAR_API_KEY = os.getenv("SEMANTIC_SCHOLAR_API_KEY", "")
SEMANTIC_SCHOLAR_BASE_URL = "https://api.semanticscholar.org/graph/v1"
OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "")
OPENALEX_BASE_URL = "https://api.openalex.org"

# Public URL for download links (accessible from outside the cluster)
PUBLIC_URL = site_config.PUBLIC_URL


def get_citation_counts(dois: list[str]) -> dict:
    """
    Get citation and reference counts for a list of DOIs from Neo4j.

    Returns:
        Dict mapping DOI -> {citation_count, reference_count}
    """
    neo4j = get_neo4j()
    if not neo4j or not dois:
        return {}

    try:
        with neo4j.session() as session:
            result = session.run("""
                UNWIND $dois as doi
                OPTIONAL MATCH (p:Paper {doi: doi})
                OPTIONAL MATCH (citing:Paper)-[:CITES]->(p)
                OPTIONAL MATCH (p)-[:CITES]->(ref:Paper)
                RETURN doi,
                       count(DISTINCT citing) as citation_count,
                       count(DISTINCT ref) as reference_count
            """, dois=dois)

            return {
                r["doi"]: {
                    "citation_count": r["citation_count"],
                    "reference_count": r["reference_count"]
                }
                for r in result if r["doi"]
            }
    except Exception as e:
        logger.warning("Failed to get citation counts: %s", e)
        return {}


# get_pdf_path is re-exported from database so the HTTP route in main.py and
# these tools resolve identically. This module owned the only copy with a
# case-insensitive fallback, which is why read_paper could serve papers whose
# download link 404'd. See UPLOAD-INGEST-REPAIR-PLAN.md defect 3.


# --- fan-out merge ranking --------------------------------------------------
#
# A multi-query fan-out has to reconcile several ranked lists into one. The
# obvious knob is `matched_by`, how many variants surfaced the same paper, and
# using it as the PRIMARY sort key is what shipped until 2026-09-01. It is a
# frequency prior, and it overrides similarity outright: a user asking for a
# paper by its exact title matches that paper on the base query alone, while the
# generic paraphrases the expander invents agree with each other on survey
# papers, which then win on count. Measured on the live index, the paper a user
# named by title carried the HIGHEST cosine of the whole candidate set (0.821)
# and still sorted fifth, behind four lower-scoring papers, and fell out of the
# window entirely in a third of runs of the same query. The user was told it did
# not exist. `search_agent._dedup_and_rank` already learned this in 2026-07 and
# demotes each tier's legacy score to a tie-break; these call sites did not.
#
# Agreement is still real signal, so it survives as a bounded bonus that can
# break a near-tie and nothing more. Corpus cosines live in a narrow band
# (~0.74-0.83 on a typical query), so the cap is deliberately smaller than the
# spread: four extra variants buy +0.008, which cannot close the 0.017 gap in
# the example above.
AGREEMENT_BONUS = 0.002
AGREEMENT_BONUS_MAX_EXTRA = 4


def _agreement_adjusted_score(paper: dict) -> float:
    """Similarity first, with a capped bonus for cross-variant agreement."""
    extra = min(max(int(paper.get("matched_by", 1)) - 1, 0), AGREEMENT_BONUS_MAX_EXTRA)
    return float(paper.get("score") or 0.0) + AGREEMENT_BONUS * extra


def _reserve_base_query_slot(
    merged: list[dict], batches: list[list[dict]], seen: dict[str, dict], top_k: int
) -> list[dict]:
    """Guarantee the top hit of the CALLER'S OWN wording a place in the window.

    `expand_queries` always returns `[base, ...variants]`, so `batches[0]` is
    the literal query the caller asked. Ranking alone is not quite enough of a
    guarantee: the bonus above is bounded, but a genuinely close field can still
    push the exact hit past `top_k`, and this is the one result whose absence
    the model reports as "that paper does not exist". The expander's opinion may
    reorder the tail; it may not evict the literal query's best hit.

    The pinned row takes the LAST slot rather than the first: it has already
    been ranked on merit, and promoting it would trade one arbitrary ordering
    for another.
    """
    results = merged[:top_k]
    if top_k <= 0 or not batches or not batches[0]:
        return results
    base_key = _paper_dedupe_key(batches[0][0])
    if any(_paper_dedupe_key(r) == base_key for r in results):
        return results
    pinned = seen.get(base_key)
    if pinned is None:
        return results
    return results[: top_k - 1] + [pinned]


def _paper_dedupe_key(paper: dict) -> str:
    """Best-effort identifier for a paper to dedupe across queries."""
    doi = (paper.get("doi") or "").strip().lower()
    if doi:
        return f"doi:{doi}"
    pid = (paper.get("paper_id") or paper.get("semantic_scholar_id") or "").strip().lower()
    if pid:
        return f"id:{pid}"
    title = (paper.get("title") or "").strip().lower()
    return f"title:{title}" if title else f"unk:{id(paper)}"


def _local_download_fields(doi: str) -> dict:
    """
    Return {"download_url": ..., "local_pdf_available": True} when a PDF for
    this DOI exists in the local corpus, or an empty dict otherwise. Used by
    every search tool to surface clickable downloads on local hits without
    needing a follow-up `get_paper_pdf` tool call.
    """
    if not doi:
        return {}
    try:
        if get_pdf_path(doi):
            return {
                "download_url": f"{PUBLIC_URL}/paper/{quote(doi, safe='')}/pdf",
                "local_pdf_available": True,
            }
    except Exception:
        pass
    return {}


def _qdrant_search_one(
    qdrant, specter, q: str, top_k: int, query_filter=None
) -> list[dict]:
    """Run one SPECTER-embedded Qdrant query_points call and shape the
    payload. `query_filter` — a Qdrant `Filter` from `_build_tag_filter`
    — scopes the search to a topic/group/contributor tag (§28)."""
    try:
        # BGE prepends a query instruction (PAPER_QUERY_PREFIX); empty for SPECTER.
        vec = specter.encode(PAPER_QUERY_PREFIX + q).tolist()
        results = qdrant.query_points(
            collection_name=database.PAPERS_COLLECTION,
            query=vec,
            limit=top_k,
            query_filter=query_filter,
        )
        out: list[dict] = []
        for r in results.points:
            payload = r.payload or {}
            authors = payload.get("authors", [])
            if isinstance(authors, list):
                authors = [a if isinstance(a, str) else a.get("name", "") for a in authors][:5]
            doi = payload.get("doi")
            # Surface a short abstract excerpt (T1a): lets the model ground a
            # claim on real text AND judge relevance before a read_paper, rather
            # than synthesising from bare metadata. Kept short (280 chars) so the
            # result stays within the tool-result char budget.
            abstract = (payload.get("abstract") or "").strip()
            excerpt = (abstract[:280].rstrip() + "...") if len(abstract) > 280 else abstract
            row = {
                "title": payload.get("title"),
                "doi": doi,
                "year": payload.get("year"),
                "authors": authors,
                "score": round(float(r.score), 3),
                "matched_query": q,
            }
            if excerpt:
                row["excerpt"] = excerpt
            # Surface contributor attribution when present so the model
            # can cite it honestly ("a paper contributed by Zeitler Lab").
            contributors = payload.get("contributors")
            if contributors:
                # Keep the shape small for the tool result; the model
                # doesn't need emails or upload times.
                row["contributors"] = [
                    {
                        "display_name": c.get("display_name"),
                        "group_slug": c.get("group_slug"),
                        "group_display_name": c.get("group_display_name"),
                    }
                    for c in contributors
                    if isinstance(c, dict)
                ]
            topic_label = payload.get("topic_label")
            if topic_label and payload.get("topic_slug") != "unclustered":
                row["topic"] = {
                    "label": topic_label,
                    "slug": payload.get("topic_slug"),
                }
            # Local hits always have a PDF on disk (they came from the local
            # papers Qdrant collection). Surface the download link so the
            # model doesn't need a follow-up get_paper_pdf call.
            row.update(_local_download_fields(doi))
            out.append(row)
        return out
    except Exception as e:
        logger.warning("paper_search %r failed: %s", q, e)
        return []


async def paper_search(
    query: Optional[str] = None,
    queries: Optional[list[str]] = None,
    top_k: int = 5,
    tags: Optional[list[dict]] = None,
) -> dict:
    """
    Search the local papers corpus using SPECTER embeddings with multi-query
    fan-out.

    Behaviour:
        - If `queries` is a list: run exactly those queries (no expansion).
        - Elif `query` is a string: expand it to 3-5 variants and run them.
        - Results deduped by DOI/paper id/title; max Qdrant score across
          queries is kept; `matched_by` counts how many queries surfaced the
          paper.

    Args:
        query: Single query. Will be fanned out automatically.
        queries: Explicit list of queries. Takes precedence.
        top_k: Max number of deduped results to return.
        tags: Optional scope filter — list of {"kind": "topic"|"group"|
              "contributor", "value": str}. Tags AND-combine (paper must
              match all). Falls back to the `current_query_tags` ContextVar
              set by chat_service when omitted, so #zeitler in the chat
              input automatically scopes every paper_search call.

    Returns:
        Dict with queries_executed, total_hits, applied_tags, results.
    """
    qdrant = get_qdrant()
    specter = get_paper_encoder()
    if not qdrant or not specter:
        return {"error": "Paper search not available (database or model not loaded)"}

    if queries:
        query_list = [q.strip() for q in queries if q and q.strip()]
    elif query:
        query_list = await expand_queries(query, n=5)
    else:
        return {"error": "paper_search requires either 'query' or 'queries'"}

    if not query_list:
        return {"error": "paper_search got empty query list after normalization"}

    # §28: explicit `tags` argument overrides the ContextVar; None falls
    # back to the conversation's inherited tags.
    effective_tags = tags if tags is not None else current_query_tags.get()
    query_filter = _build_tag_filter(effective_tags)

    # SPECTER encoding + Qdrant queries are CPU-bound / blocking; run them in
    # a thread pool so multiple queries can progress in parallel.
    loop = asyncio.get_running_loop()
    per_query = max(top_k, 5)
    batches: list[list[dict]] = await asyncio.gather(
        *(
            loop.run_in_executor(
                None, _qdrant_search_one, qdrant, specter, q, per_query, query_filter
            )
            for q in query_list
        )
    )

    seen: dict[str, dict] = {}
    total_hits = 0
    for hits in batches:
        for p in hits:
            total_hits += 1
            key = _paper_dedupe_key(p)
            existing = seen.get(key)
            if existing is None:
                seen[key] = {**p, "matched_by": 1}
            else:
                existing["matched_by"] += 1
                if p.get("score", 0) > existing.get("score", 0):
                    existing["score"] = p["score"]

    merged = sorted(seen.values(), key=_agreement_adjusted_score, reverse=True)
    results = _reserve_base_query_slot(merged, batches, seen, top_k)

    response: dict = {
        "queries_executed": query_list,
        "total_hits": total_hits,
        "results": results,
    }
    if effective_tags:
        # Echo the applied filter so the model can be honest about scope
        # in its response ("I searched papers contributed by Zeitler Lab").
        response["applied_tags"] = effective_tags
    return response


def _openalex_abstract(inverted: Optional[dict]) -> str:
    """OpenAlex stores abstracts as {word: [positions]}."""
    if not inverted:
        return ""
    positions = {i: word for word, spots in inverted.items() for i in spots}
    return " ".join(positions[i] for i in sorted(positions))


def _openalex_year_filter(year: str) -> str:
    """Semantic Scholar's year syntax ("2020", "2020-2024", "2020-", "-2024")."""
    start, dash, end = (year or "").strip().partition("-")
    if not dash:
        end = start
    parts = []
    if start.isdigit():
        parts.append(f"from_publication_date:{start}-01-01")
    if end.isdigit():
        parts.append(f"to_publication_date:{end}-12-31")
    return ",".join(parts)


async def _openalex_one(
    client: httpx.AsyncClient,
    q: str,
    top_k: int,
    year: str,
) -> list[dict]:
    """Stand in for one failed Semantic Scholar query, with rows of the same
    shape. Its rate limit is the usual cause, and a shared address hits it even
    when the corpus is not there to answer instead."""
    params = {
        "search": q,
        "per-page": min(top_k, 100),
        "select": ("id,doi,title,publication_year,cited_by_count,authorships,"
                   "primary_location,open_access,abstract_inverted_index"),
    }
    year_filter = _openalex_year_filter(year)
    if year_filter:
        params["filter"] = year_filter
    if OPENALEX_API_KEY:
        params["api_key"] = OPENALEX_API_KEY

    try:
        response = await client.get(f"{OPENALEX_BASE_URL}/works", params=params)
        response.raise_for_status()
        works = response.json().get("results", [])
    except Exception as e:
        # The message would carry the request URL, and with it the key.
        logger.warning("openalex fallback %r failed: %s", q, type(e).__name__)
        return []

    logger.info("openalex fallback %r returned %d works", q, len(works))
    out: list[dict] = []
    for work in works:
        source = (work.get("primary_location") or {}).get("source") or {}
        out.append({
            "title": work.get("title") or "",
            "doi": (work.get("doi") or "").removeprefix("https://doi.org/"),
            "year": work.get("publication_year"),
            "authors": [
                name for name in (
                    (a.get("author") or {}).get("display_name")
                    for a in (work.get("authorships") or [])[:10]
                ) if name
            ],
            "citation_count": work.get("cited_by_count", 0),
            "abstract": _openalex_abstract(work.get("abstract_inverted_index"))[:500],
            "tldr": "",
            "journal": source.get("display_name") or "",
            "openalex_id": work.get("id", ""),
            "open_access_pdf": (work.get("open_access") or {}).get("oa_url") or None,
            "matched_query": q,
        })
    return out


async def _semantic_scholar_one(
    client: httpx.AsyncClient,
    q: str,
    top_k: int,
    year: str,
) -> list[dict]:
    """Run one Semantic Scholar /paper/search query and shape the results.

    Each returned row carries:
      * `download_url` + `local_pdf_available=True` if the DOI exists in
        our local corpus (model can render an immediate download link).
      * `open_access_pdf` if S2 reports an OA URL, even when the paper is
        not in our local corpus (model can render a "read online" link).
    """
    fields = (
        "paperId,title,authors,year,citationCount,abstract,externalIds,"
        "journal,tldr,publicationTypes,openAccessPdf"
    )
    params = {
        "query": q,
        "limit": top_k,
        "fields": fields,
    }
    if year:
        params["year"] = year

    headers = {}
    if SEMANTIC_SCHOLAR_API_KEY:
        headers["x-api-key"] = SEMANTIC_SCHOLAR_API_KEY

    try:
        response = await client.get(
            f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/search",
            params=params,
            headers=headers,
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 429:
            logger.warning("semantic_scholar_search %r rate limited", q)
        else:
            logger.warning(
                "semantic_scholar_search %r HTTP %d",
                q, e.response.status_code,
            )
        return await _openalex_one(client, q, top_k, year)
    except Exception as e:
        logger.warning("semantic_scholar_search %r failed: %s", q, e)
        return await _openalex_one(client, q, top_k, year)

    out: list[dict] = []
    for paper in data.get("data", []):
        external_ids = paper.get("externalIds") or {}
        doi = external_ids.get("DOI", "")

        authors: list[str] = []
        for author in (paper.get("authors") or [])[:10]:
            name = author.get("name", "")
            if name:
                authors.append(name)

        tldr = ""
        if paper.get("tldr") and paper["tldr"].get("text"):
            tldr = paper["tldr"]["text"]

        oa_pdf = (paper.get("openAccessPdf") or {}).get("url") or None

        row = {
            "title": paper.get("title", ""),
            "doi": doi,
            "year": paper.get("year"),
            "authors": authors,
            "citation_count": paper.get("citationCount", 0),
            "abstract": (paper.get("abstract") or "")[:500],
            "tldr": tldr,
            "journal": (paper.get("journal") or {}).get("name", ""),
            "semantic_scholar_id": paper.get("paperId", ""),
            "open_access_pdf": oa_pdf,
            "matched_query": q,
        }
        # If the DOI is also in our local corpus, surface a direct download
        # link so the model prefers it over the OA mirror. Local copies are
        # GROBID-parsed and SPECTER-embedded, often with cleaner extraction.
        row.update(_local_download_fields(doi))
        out.append(row)
    return out


async def semantic_scholar_search(
    query: Optional[str] = None,
    queries: Optional[list[str]] = None,
    top_k: int = 10,
    year: str = "",
) -> dict:
    """
    Search the Semantic Scholar API for academic papers with multi-query
    fan-out. 200M+ papers across all fields.

    Behaviour:
        - `queries` list → run exactly those queries in parallel, no expansion.
        - `query` string → expand via expand_queries, then fan out.
        - Results deduped by DOI/paperId; `matched_by` counts hits across
          queries, used as the primary sort key ahead of citation count.

    Args:
        query: Single query. Automatically expanded.
        queries: Explicit list of queries. Takes precedence.
        top_k: Max deduped results (max 100).
        year: Optional year filter applied to every query (e.g. "2020-2024").

    Returns:
        Dict with queries_executed, total, results.
    """
    # Egress guard (cost/privacy): skip the live S2 API when egress != full
    # (e.g. a benchmark run sending X-Munin-Egress: off) so eval load can't
    # trip S2 rate limits. Default egress "full" -> real users unaffected.
    import provenance
    if not provenance.may_fetch(provenance.NET_SCHOLARLY_API):
        return {"queries_executed": [], "total": 0, "results": [],
                "warning": "Semantic Scholar search is disabled for this "
                           "request (egress=off). Treat as tool failure."}
    top_k = min(top_k, 100)

    if queries:
        query_list = [q.strip() for q in queries if q and q.strip()]
    elif query:
        query_list = await expand_queries(query, n=5)
    else:
        return {"error": "semantic_scholar_search requires either 'query' or 'queries'"}

    if not query_list:
        return {"error": "semantic_scholar_search got empty query list after normalization"}

    per_query = max(top_k, 10)
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            batches = await asyncio.gather(
                *(_semantic_scholar_one(client, q, per_query, year) for q in query_list)
            )
    except Exception as e:
        return {"error": f"Semantic Scholar search failed: {str(e)}"}

    seen: dict[str, dict] = {}
    total_hits = 0
    for hits in batches:
        for rank, paper in enumerate(hits):
            total_hits += 1
            key = _paper_dedupe_key(paper)
            existing = seen.get(key)
            if existing is None:
                seen[key] = {**paper, "matched_by": 1, "_best_rank": rank}
            else:
                existing["matched_by"] += 1
                # Keep the higher citation count if they disagree.
                if (paper.get("citation_count") or 0) > (existing.get("citation_count") or 0):
                    existing["citation_count"] = paper.get("citation_count", 0)
                # Best position any variant put it in (see the ranking note).
                if rank < existing.get("_best_rank", rank):
                    existing["_best_rank"] = rank

    # S2 attaches no similarity score, so its OWN returned position is the only
    # relevance signal this tier has, and ranking on `matched_by` threw it away:
    # the paper S2 put first for the user's literal question sorted behind
    # whatever several paraphrases happened to agree on. Same defect as the
    # corpus merge above. Position first, agreement and citations as tie-breaks.
    merged = sorted(
        seen.values(),
        key=lambda r: (r.get("_best_rank", 0),
                       -r.get("matched_by", 1),
                       -(r.get("citation_count") or 0)),
    )
    results = _reserve_base_query_slot(merged, batches, seen, top_k)
    for row in results:
        row.pop("_best_rank", None)

    return {
        "queries_executed": query_list,
        "total": total_hits,
        "results": results,
    }


CROSSREF_BASE_URL = "https://api.crossref.org"


def _paper_lookup_local(doi: str) -> Optional[dict]:
    """
    Try the local Qdrant papers corpus. Returns None on miss. This is the
    fastest source and is the only one that carries citation-graph counts
    from our Neo4j mirror, so we prefer it when available.
    """
    qdrant = get_qdrant()
    if not qdrant:
        return None

    try:
        from qdrant_client.models import Filter, FieldCondition, MatchValue

        results = qdrant.scroll(
            collection_name=database.PAPERS_COLLECTION,
            scroll_filter=Filter(
                must=[FieldCondition(key="doi", match=MatchValue(value=doi))]
            ),
            limit=1,
            with_payload=True,
        )
        if not results[0]:
            return None

        payload = results[0][0].payload or {}
        citation_info = get_citation_counts([doi]).get(doi, {})

        authors = payload.get("authors", [])
        if isinstance(authors, list):
            authors = [a if isinstance(a, str) else a.get("name", "") for a in authors]

        return {
            "title": payload.get("title"),
            "doi": doi,
            "authors": authors,
            "year": payload.get("year"),
            "journal": payload.get("journal"),
            "abstract": payload.get("abstract"),
            "citation_count": citation_info.get("citation_count", 0),
            "reference_count": citation_info.get("reference_count", 0),
            "source": "local",
        }
    except Exception as e:
        logger.warning("local paper_lookup failed for %s: %s", doi, e)
        return None


async def _paper_lookup_semantic_scholar(doi: str) -> Optional[dict]:
    """
    Try Semantic Scholar's `/graph/v1/paper/DOI:{doi}` endpoint. Returns None
    on 404 or any error. S2 has the richest metadata (TLDR, abstract,
    citation counts, open-access PDF links) when it has the paper at all.
    """
    fields = (
        "paperId,title,authors,year,citationCount,abstract,externalIds,"
        "journal,tldr,venue,openAccessPdf,publicationTypes"
    )
    headers = {}
    if SEMANTIC_SCHOLAR_API_KEY:
        headers["x-api-key"] = SEMANTIC_SCHOLAR_API_KEY

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                f"{SEMANTIC_SCHOLAR_BASE_URL}/paper/DOI:{quote(doi, safe='')}",
                params={"fields": fields},
                headers=headers,
            )
            if response.status_code == 404:
                return None
            response.raise_for_status()
            paper = response.json()
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 429:
            logger.warning("semantic_scholar paper_lookup rate limited for %s", doi)
        else:
            logger.warning(
                "semantic_scholar paper_lookup HTTP %d for %s",
                e.response.status_code, doi,
            )
        return None
    except Exception as e:
        logger.warning("semantic_scholar paper_lookup failed for %s: %s", doi, e)
        return None

    if not paper or not paper.get("title"):
        return None

    authors: list[str] = []
    for author in (paper.get("authors") or [])[:15]:
        name = author.get("name", "")
        if name:
            authors.append(name)

    tldr = ""
    if paper.get("tldr") and paper["tldr"].get("text"):
        tldr = paper["tldr"]["text"]

    oa_pdf = (paper.get("openAccessPdf") or {}).get("url", "")
    journal_name = (paper.get("journal") or {}).get("name") or paper.get("venue") or ""

    return {
        "title": paper.get("title"),
        "doi": doi,
        "authors": authors,
        "year": paper.get("year"),
        "journal": journal_name,
        "abstract": (paper.get("abstract") or "").strip() or None,
        "tldr": tldr or None,
        "citation_count": paper.get("citationCount", 0),
        "open_access_pdf": oa_pdf or None,
        "semantic_scholar_id": paper.get("paperId"),
        "external_ids": paper.get("externalIds") or {},
        "source": "semantic_scholar",
    }


async def _paper_lookup_crossref(doi: str) -> Optional[dict]:
    """
    Try Crossref's `/works/{doi}` endpoint. Returns None on 404 or any error.
    Crossref is the most reliable source for recent DOIs (it's the DOI
    registry for most publishers) but has the sparsest metadata — no TLDR,
    abstracts are often missing or HTML-wrapped.
    """
    import re

    headers = {
        "User-Agent": site_config.bot_user_agent()
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                f"{CROSSREF_BASE_URL}/works/{quote(doi, safe='')}",
                headers=headers,
            )
            if response.status_code == 404:
                return None
            response.raise_for_status()
            data = response.json()
    except Exception as e:
        logger.warning("crossref paper_lookup failed for %s: %s", doi, e)
        return None

    msg = data.get("message") or {}
    title_list = msg.get("title") or []
    title = title_list[0] if title_list else None
    if not title:
        return None

    authors: list[str] = []
    for author in (msg.get("author") or [])[:15]:
        given = (author.get("given") or "").strip()
        family = (author.get("family") or "").strip()
        name = f"{given} {family}".strip()
        if name:
            authors.append(name)

    year = None
    for field in ("issued", "published-print", "published", "created"):
        date_parts = ((msg.get(field) or {}).get("date-parts") or [[None]])
        first = date_parts[0] if date_parts else None
        if first and first[0]:
            year = first[0]
            break

    container = msg.get("container-title") or []
    journal = container[0] if container else ""

    abstract = (msg.get("abstract") or "").strip()
    if abstract:
        # Crossref abstracts are wrapped in <jats:p> et al.
        abstract = re.sub(r"<[^>]+>", " ", abstract)
        abstract = re.sub(r"\s+", " ", abstract).strip()

    return {
        "title": title,
        "doi": doi,
        "authors": authors,
        "year": year,
        "journal": journal,
        "abstract": abstract or None,
        "citation_count": msg.get("is-referenced-by-count", 0),
        "type": msg.get("type"),
        "publisher": msg.get("publisher"),
        "source": "crossref",
    }


async def paper_lookup(doi: str) -> dict:
    """
    Look up detailed paper information by DOI, cascading through sources:

        1. Local Qdrant papers corpus (fast, has citation graph from Neo4j)
        2. Semantic Scholar /graph/v1/paper/DOI:{doi} (richest metadata)
        3. Crossref /works/{doi} (most reliable for recent DOIs)

    Returns the first successful lookup with the originating source marked
    in the `source` field. Fails only if all three sources miss.

    Args:
        doi: Paper DOI (case-insensitive, slashes preserved).

    Returns:
        Dict with paper metadata + source field, or {"error": "..."} if
        the DOI could not be resolved anywhere.
    """
    doi = (doi or "").strip()
    if not doi:
        return {"error": "paper_lookup requires a non-empty DOI"}

    if packs.on("corpus"):
        local = await asyncio.to_thread(_paper_lookup_local, doi)
        if local and local.get("title"):
            return local
    if not packs.on("science"):     # `source` asks here with the corpus alone
        return {"error": f"Paper not found in the local corpus, and this installation does not "
                         f"look papers up elsewhere: {doi}", "doi": doi}

    s2 = await _paper_lookup_semantic_scholar(doi)
    if s2 and s2.get("title"):
        return s2

    crossref = await _paper_lookup_crossref(doi)
    if crossref and crossref.get("title"):
        return crossref

    return {
        "error": (
            f"Paper not found in local corpus, Semantic Scholar, or Crossref: {doi}"
        ),
        "doi": doi,
    }


def _graph_rows(neo4j, query: str, **params) -> list[dict]:
    """Rows of a citation-graph query. Blocks: call it in a thread."""
    with neo4j.session() as session:
        return [dict(r) for r in session.run(query, **params)]


async def get_citations(doi: str, limit: int = 20) -> dict:
    """
    Get papers that cite the given paper.

    Args:
        doi: Paper DOI
        limit: Max results

    Returns:
        Dict with citing papers
    """
    neo4j = await asyncio.to_thread(get_neo4j)
    if not neo4j:
        return {"error": "Neo4j graph database not available"}

    try:
        citing_papers = await asyncio.to_thread(_graph_rows, neo4j, """
            MATCH (citing:Paper)-[:CITES]->(p:Paper {doi: $doi})
            RETURN citing.doi as doi,
                   citing.title as title,
                   citing.year as year
            ORDER BY citing.year DESC
            LIMIT $limit
        """, doi=doi, limit=limit)

        return {"doi": doi, "citation_count": len(citing_papers), "citing_papers": citing_papers}

    except Exception as e:
        return {"error": f"Failed to get citations: {str(e)}"}


async def get_references(doi: str, limit: int = 50) -> dict:
    """
    Get papers cited by the given paper.

    Args:
        doi: Paper DOI
        limit: Max results

    Returns:
        Dict with referenced papers
    """
    neo4j = await asyncio.to_thread(get_neo4j)
    if not neo4j:
        return {"error": "Neo4j graph database not available"}

    try:
        references = await asyncio.to_thread(_graph_rows, neo4j, """
            MATCH (p:Paper {doi: $doi})-[:CITES]->(ref:Paper)
            RETURN ref.doi as doi,
                   ref.title as title,
                   ref.year as year
            ORDER BY ref.year DESC
            LIMIT $limit
        """, doi=doi, limit=limit)

        return {"doi": doi, "reference_count": len(references), "references": references}

    except Exception as e:
        return {"error": f"Failed to get references: {str(e)}"}


async def get_author_papers(author_name: str, limit: int = 50) -> dict:
    """
    Get papers by an author (partial name match).

    Args:
        author_name: Author name (partial match supported)
        limit: Max results

    Returns:
        Dict with author's papers
    """
    neo4j = await asyncio.to_thread(get_neo4j)
    if not neo4j:
        return {"error": "Neo4j graph database not available"}

    try:
        papers = await asyncio.to_thread(_graph_rows, neo4j, """
            MATCH (a:Author)-[:AUTHORED]->(p:Paper)
            WHERE toLower(a.name) CONTAINS toLower($name)
            RETURN DISTINCT p.doi as doi,
                   p.title as title,
                   p.year as year,
                   a.name as author_name
            ORDER BY p.year DESC
            LIMIT $limit
        """, name=author_name, limit=limit)

        return {"author_query": author_name, "paper_count": len(papers), "papers": papers}

    except Exception as e:
        return {"error": f"Failed to get author papers: {str(e)}"}


async def get_paper_pdf(doi: str) -> dict:
    """
    Check if a PDF is available for the paper and get download link.

    Args:
        doi: Paper DOI (e.g., "10.1038/nature12373")

    Returns:
        Dict with pdf_available, download_url (public), and suggestions if not available
    """
    pdf_path = await asyncio.to_thread(get_pdf_path, doi)
    encoded_doi = quote(doi, safe='')

    if pdf_path:
        return {
            "doi": doi,
            "pdf_available": True,
            "download_url": f"{PUBLIC_URL}/paper/{encoded_doi}/pdf",
            "message": f"PDF available for download at {PUBLIC_URL}/paper/{encoded_doi}/pdf"
        }

    return {
        "doi": doi,
        "pdf_available": False,
        "message": "PDF not available in local knowledge base",
        "suggestions": {
            **_scihub_link(doi),
            "google_scholar": f"https://scholar.google.com/scholar?q={encoded_doi}"
        }
    }


async def check_papers_availability(dois: list[str]) -> dict:
    """
    Check PDF availability for multiple papers at once.

    Args:
        dois: List of DOIs to check (max 20)

    Returns:
        Dict with available and not_available lists, each with download info
    """
    if not dois:
        return {"error": "No DOIs provided"}

    if len(dois) > 20:
        return {"error": "Too many DOIs. Please check no more than 20 at a time."}

    available = []
    not_available = []

    for doi in dois:
        doi = doi.strip()
        if not doi:
            continue

        pdf_path = await asyncio.to_thread(get_pdf_path, doi)
        encoded_doi = quote(doi, safe='')

        if pdf_path:
            available.append({
                "doi": doi,
                "download_url": f"{PUBLIC_URL}/paper/{encoded_doi}/pdf"
            })
        else:
            not_available.append({
                "doi": doi,
                **_scihub_link(doi),
            })

    return {
        "total_checked": len(available) + len(not_available),
        "available_count": len(available),
        "not_available_count": len(not_available),
        "available": available,
        "not_available": not_available
    }
