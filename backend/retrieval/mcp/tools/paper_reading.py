"""How `source` reads a paper by its DOI or arXiv id: metadata, PDF, full text.

Both packs need it, so it is imported with either (mcp/tools/__init__.py). With the corpus
it finds our own papers and their files, with the science pack those of Semantic Scholar,
Crossref and Unpaywall.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Optional

import packs
import provenance as P
from agent_trace import AgentTrace

from . import evidence_parts as parts
from .source import _DOI_RE

logger = logging.getLogger(__name__)


def _normalize_doi(doi: str) -> str:
    return (doi or "").strip().lower()


def _doi_from_ref(ref: dict) -> Optional[str]:
    """Best-effort DOI for the non-fuzzy tags."""
    if ref.get("doi"):
        return str(ref["doi"]).strip()
    if ref.get("arxiv"):
        return f"10.48550/arXiv.{str(ref['arxiv']).strip()}"
    if ref.get("url"):
        m = _DOI_RE.search(str(ref["url"]))
        if m:
            return m.group(0)
    if ref.get("id") and _DOI_RE.search(str(ref["id"])):
        return str(ref["id"]).strip()
    return None


def _ref_was_seen(doi: str) -> Optional[bool]:
    """Was this DOI in a prior tool result this conversation? None = audit not
    wired (can't tell); True/False otherwise (confabulated-DOI audit, D16)."""
    try:
        from mcp.context import current_seen_dois
        seen = current_seen_dois.get()
    except Exception:
        seen = None
    if seen is None:
        return None
    return _normalize_doi(doi) in {_normalize_doi(d) for d in seen}


# ---------------------------------------------------------------------------
# Fetch + extract (reuses read_paper's building blocks; returns FULL text)
# ---------------------------------------------------------------------------

async def _fetch_and_extract(doi: str, tr: AgentTrace) -> dict:
    """Resolve a DOI to metadata + full extracted text, tagging the origin and
    honouring egress/corpus_scope. Never summarises.

    Returns {outcome, ref_resolved, source, full_text, abstract, ...}.
    """
    from mcp.tools.papers import paper_lookup, get_pdf_path
    from mcp.tools.read_paper import (
        _download_pdf, _read_cache, _write_cache, _warn_if_cache_bloated,
    )
    import document_store

    lookup = await paper_lookup(doi)
    if not isinstance(lookup, dict) or lookup.get("error"):
        return {"outcome": "unresolved",
                "reason": (lookup or {}).get("error", "paper_lookup failed"),
                "ref_resolved": {"doi": doi}}

    title = lookup.get("title") or ""
    authors = lookup.get("authors") or []
    abstract = lookup.get("abstract") or lookup.get("tldr") or ""
    ref_resolved = {"doi": doi, "title": title, "authors": authors[:10],
                    "internal_id": lookup.get("id")}

    # Locate the PDF, tagging where it came from (origin drives provenance).
    origin = url = None
    pdf_bytes = None
    local_path = await asyncio.to_thread(get_pdf_path, doi)
    if local_path and os.path.isfile(local_path):
        origin, url = P.ORIGIN_LOCAL_KB, local_path
        pdf_bytes = await asyncio.to_thread(Path(local_path).read_bytes)
    else:
        cached = await asyncio.to_thread(_read_cache, doi)
        if cached:
            origin, pdf_bytes = P.ORIGIN_OA_CACHE, cached
        elif packs.on("science") and P.may_fetch(P.NET_OA_DOWNLOAD):
            # Try OA PDF URLs until one yields a VALID pdf: the S2 lookup's URL,
            # then Unpaywall's (repository copies first). Each download is
            # magic-byte checked, so a publisher HTML interstitial is skipped
            # rather than mis-extracted - this is what turns OA papers from
            # abstract-only (abstain) into full-text reads.
            from mcp.tools import science_parts
            oa_urls: list[str] = []
            if lookup.get("open_access_pdf"):
                oa_urls.append(lookup["open_access_pdf"])
            for u in await science_parts._unpaywall_pdf_urls(doi):
                if u not in oa_urls:
                    oa_urls.append(u)
            for oa_url in oa_urls[:5]:
                fetched = await science_parts._download_valid_pdf(oa_url)
                if fetched:
                    origin, url, pdf_bytes = P.ORIGIN_OA_DOWNLOAD, oa_url, fetched
                    await asyncio.to_thread(_write_cache, doi, fetched)
                    await asyncio.to_thread(_warn_if_cache_bloated)
                    tr.decide("OA full-text fetched", url=oa_url)
                    break

    # Provenance gate: a source may exist but be out of the active corpus_scope
    # (e.g. an OA download under corpus_scope=curated_only). That is a distinct
    # outcome from "no source at all".
    if origin and not P.may_use(origin):
        tr.decide("blocked by corpus_scope", origin=origin,
                  scope=P.get_corpus_scope())
        return {"outcome": "out_of_scope", "reason": f"origin={origin} not in scope",
                "ref_resolved": ref_resolved, "abstract": abstract,
                "source": {"origin": origin, "url": url}}

    if pdf_bytes is None:
        # No in-scope full text. Abstract-only is a shallow read, not a full one.
        if abstract:
            return {"outcome": "resolved", "read_depth": "abstract",
                    "ref_resolved": ref_resolved, "abstract": abstract,
                    "full_text": abstract,
                    "source": {"origin": P.ORIGIN_LOCAL_KB if local_path else "s2_abstract",
                               "url": url, "extraction_method": "abstract"}}
        return {"outcome": "unresolved",
                "reason": "no in-scope PDF and no abstract",
                "ref_resolved": ref_resolved}

    try:
        text = await document_store._extract_pdf(pdf_bytes)
    except Exception as exc:
        logger.warning("source extraction failed for %s: %s", doi, exc)
        text = ""
    if not text or len(text) < 200:
        if abstract:
            return {"outcome": "resolved", "read_depth": "abstract",
                    "ref_resolved": ref_resolved, "abstract": abstract,
                    "full_text": abstract,
                    "source": {"origin": origin, "url": url,
                               "extraction_method": "abstract_fallback"}}
        return {"outcome": "extraction_failed",
                "reason": "PDF extraction empty (scanned image or GROBID failure)",
                "ref_resolved": ref_resolved,
                "source": {"origin": origin, "url": url}}

    tr.source(ref_resolved)
    return {"outcome": "resolved", "read_depth": "full_text",
            "ref_resolved": ref_resolved, "abstract": abstract,
            "full_text": text,
            "source": {"origin": origin, "url": url, "extraction_method": "pdf_text"}}


# ---------------------------------------------------------------------------
# For `source`
# ---------------------------------------------------------------------------

async def audited(doi: str, tr: AgentTrace, candidates: Any = None) -> parts.Settled:
    """The DOI with the confabulated-DOI audit."""
    ref_generated = bool(doi) and _ref_was_seen(doi) is False
    if ref_generated:
        tr.decide("DOI not seen in a prior tool result (possible confabulation)",
                  doi=doi)
    return parts.Settled(doi, ref_generated, candidates)


async def read(doi: str, ref: dict, tr: AgentTrace) -> dict:
    if not doi:
        # A blank DOI always ended as a page without an address, which says it was not read.
        from .source import _fetch_and_extract_web
        return await _fetch_and_extract_web(None, tr)
    ext = await _fetch_and_extract(doi, tr)
    if ref.get("url") and ext["outcome"] == "unresolved" and not packs.on("science"):
        # Not in the corpus, and nobody outside may be asked about the DOI: read the page.
        from .source import _fetch_and_extract_web
        ext = await _fetch_and_extract_web(ref["url"], tr)
    return ext


parts.add_resolver(parts.Resolver(kind="doi", order=10, paper=True, takes=_doi_from_ref, settle=audited, read=read))
