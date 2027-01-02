"""What the science pack adds to the general tools (evidence_parts.py): Semantic Scholar as a
tier of `search`, open-access PDFs for `source`, and the references Deep Research follows."""

from __future__ import annotations

import logging
import os
import re
from typing import Optional

import httpx

import provenance as P
import site_config
from url_guard import guarded_client

from . import evidence_parts as parts
from . import paper_reading  # noqa: F401  (registers DOIs and arXiv ids)
from .evidence_parts import TIER_OA
from .search_agent import OA_RELEVANCE_FLOOR
from .source import _PDF_UA

logger = logging.getLogger(__name__)

OA_QUOTA = 4             # OA slots reserved within top_k (see search_agent._dedup_and_rank)

# Unpaywall is the canonical open-access PDF resolver (far broader coverage than
# Semantic Scholar's openAccessPdf field, and it returns direct PDF links). It is
# the OA full-text lever: without it, OA papers not in the local corpus fall back
# to abstract-only, which qa mode then abstains on. Requires a contact email per
# their API policy.
UNPAYWALL_EMAIL = os.getenv("UNPAYWALL_EMAIL") or site_config.CONTACT_EMAIL


async def _unpaywall_pdf_urls(doi: str) -> list[str]:
    """Candidate OA PDF URLs for a DOI via Unpaywall, best first. Repository
    copies (PMC, institutional) are ordered ahead of publisher copies, which
    frequently block scripted downloads with an HTML interstitial or 403."""
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            r = await client.get(f"https://api.unpaywall.org/v2/{doi}",
                                 params={"email": UNPAYWALL_EMAIL})
        if r.status_code != 200:
            return []
        locs = [l for l in (r.json().get("oa_locations") or []) if l.get("url_for_pdf")]
        # repository before publisher; PMC first within repositories.
        def rank(l: dict) -> tuple:
            host = l.get("host_type") or ""
            url = l.get("url_for_pdf") or ""
            return (0 if host == "repository" else 1, 0 if "ncbi.nlm.nih.gov" in url else 1)
        locs.sort(key=rank)
        return [l["url_for_pdf"] for l in locs]
    except Exception as exc:  # noqa: BLE001 - resolver failure is non-fatal
        logger.info("unpaywall lookup failed for %s: %s", doi, exc)
        return []


async def _download_valid_pdf(url: str) -> Optional[bytes]:
    """Download a URL with a browser UA and return the bytes only if they are an
    actual PDF (magic `%PDF-`). Publishers often return an HTML anti-bot page
    with a 200, which would otherwise be 'extracted' into garbage and abstained
    on; validating the magic bytes lets the caller skip to the next candidate."""
    try:
        async with guarded_client(timeout=60.0, follow_redirects=True,
                                  headers={"User-Agent": _PDF_UA}) as client:
            async with client.stream("GET", url) as resp:
                if resp.status_code != 200:
                    return None
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > 50 * 1024 * 1024:
                        break
        data = bytes(buf)
        return data if data[:5] == b"%PDF-" else None
    except Exception:  # noqa: BLE001
        return None


def _norm_oa(rows: list[dict], spans: bool = False) -> list[dict]:
    out = []
    for r in rows:
        snippet = (r.get("tldr") or r.get("abstract") or "")[:300]
        out.append({"source_type": TIER_OA, "title": r.get("title"),
                    "doi": r.get("doi"), "snippet": snippet,
                    "score": r.get("citation_count"), "year": r.get("year"),
                    "authors": (r.get("authors") or [])[:6],
                    "open_access_pdf": r.get("open_access_pdf"),
                    "local_pdf_available": r.get("local_pdf_available", False)})
        if spans:
            # S2's tldr is model-written: a verbatim span comes from the abstract only.
            out[-1]["span"] = (r.get("abstract") or "")[:600]
    return out


# Semantic Scholar's /paper/search is a KEYWORD endpoint, not a semantic one.
# Measured 2026-07-24: a long natural-language sub-question returns ZERO results
# from S2, while the same question reduced to its content words returns hits. The
# corpus (BGE dense) and Brave both handle natural language fine, so only the OA
# tier gets this treatment.
_KEYWORD_STOP = frozenset("""
a an the of for to in on by and or with without into from as at is are was were
be been being do does did how what which why when where that this these those it
its their there can could may might must should would will shall we you they he
she not no than then so such very more most other another each any all some
between among during through including within under over upon eg ie
""".split())
# Deliberately generous: truncating drops the trailing entity ("... kinase
# inhibitors"), and an entity-less keyword query is exactly what returns the
# broad off-topic papers this whole change exists to stop. Measured: dropping to
# 10 words returned 18 BROAD hits with the entity gone; keeping all 16 returned 4
# SPECIFIC hits with it intact. Four on-topic beats eighteen off-topic when the
# tier only has OA_QUOTA slots.
_KEYWORD_MAX_WORDS = 16


def _keywordize(q: str, max_words: int = _KEYWORD_MAX_WORDS) -> str:
    """Reduce a natural-language query to content words for a keyword backend.

    Preserves word order and de-duplicates. Returns "" when nothing meaningful
    survives, so the caller can fall back to the original string.
    """
    words = re.findall(r"[A-Za-z][A-Za-z0-9\-]+", q or "")
    seen: set[str] = set()
    out: list[str] = []
    for w in words:
        k = w.lower()
        if k in _KEYWORD_STOP or len(w) <= 2 or k in seen:
            continue
        seen.add(k)
        out.append(w)
        if len(out) >= max_words:
            break
    return " ".join(out)


def _oa_queries(variants: list[str]) -> list[str]:
    """Keyword-shaped queries for the OA tier, de-duplicated, order preserved.
    Falls back to the original variant when keywordization strips too much."""
    out: list[str] = []
    seen: set[str] = set()
    for v in variants:
        kw = _keywordize(v)
        q = kw if len(kw.split()) >= 2 else v
        if q and q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    return out


async def _ask(ask: parts.Ask) -> dict:
    """S2 is keyword-based and returns nothing for a full question, so it gets the content
    words. The relevance of its hits is still measured against the wordings themselves."""
    from mcp.tools.papers import semantic_scholar_search
    oa_variants = _oa_queries(ask.variants)
    ask.trace.decide("oa keyword queries", n=len(oa_variants), sample=oa_variants[:1])
    return await semantic_scholar_search(queries=oa_variants, top_k=ask.top_k, year=ask.year)


async def _references(doi: str, limit: int) -> dict:
    from mcp.tools.s2_citations import s2_get_references
    return await s2_get_references(doi, limit=limit)


parts.add_tier(parts.Tier(
    source_type=TIER_OA, name="oa", trust=1, network=P.NET_SCHOLARLY_API,
    quota=OA_QUOTA, floor=OA_RELEVANCE_FLOOR,
    ask=_ask, normalise=lambda rows, ask: _norm_oa(rows, spans=ask.spans),
    # Only what has a file to fetch is worth a read.
    ref=lambda hit: parts.hit_ref(hit) if hit.get("open_access_pdf") else None))
parts.set_references(_references)
# As it was before pages and uploads could be compared.
parts.compare_papers_only()
