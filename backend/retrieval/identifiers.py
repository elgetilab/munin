"""Recognise a DOI, PMID, PMCID or arXiv id in an address, and keep to NCBI's rate limit.

Core: web.py needs both to open a page. Who wrote the work behind an identifier is asked in
bibref.py, which belongs to the packs.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Optional
from urllib.parse import unquote

import site_config

# NCBI asks every automated client to identify itself. Same identity the
# Crossref client in papers.py uses.
NCBI_TOOL = "munin"
NCBI_EMAIL = site_config.CONTACT_EMAIL
_NCBI_MIN_INTERVAL_S = 0.34        # <= 3 req/s, the keyless NCBI ceiling

_ncbi_lock = asyncio.Lock()
_ncbi_last_call = 0.0


# ---------------------------------------------------------------------------
# Identifier parsing
# ---------------------------------------------------------------------------
# DOIs: the 10.x/suffix form. Deliberately permissive on the suffix (DOIs
# legitimately contain parens, semicolons, angle brackets) but stops at
# whitespace and at markdown/HTML delimiters that are never part of a DOI in
# our inputs.
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>\)\]}]+)", re.I)
_PMID_URL_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d{4,9})", re.I)
_PMC_URL_RE = re.compile(r"(?:pmc\.ncbi\.nlm\.nih\.gov/articles/|/)(PMC\d{5,9})", re.I)
_ARXIV_URL_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5}|[a-z\-]+/\d{7})", re.I)
_BARE_PMID_RE = re.compile(r"\bPMID:?\s*(\d{4,9})\b", re.I)
_BARE_PMC_RE = re.compile(r"\b(PMC\d{5,9})\b", re.I)
_BARE_ARXIV_RE = re.compile(r"\barXiv:\s*(\d{4}\.\d{4,5})\b", re.I)

# Trailing punctuation that comes from prose, not from the DOI itself.
_DOI_TRAILING = ".,;:"


def extract_identifier(text: str) -> Optional[tuple[str, str]]:
    """Find the first resolvable identifier in ``text`` (a URL or free text).

    Returns ``(kind, value)`` with kind in {doi, pmid, pmcid, arxiv}, or
    None. Ordering matters: a PubMed URL is checked before the generic DOI
    pattern so ``pubmed.../23274277`` does not get mis-read, and DOIs inside
    publisher URLs are recognised so a Wiley or Elsevier link still resolves.
    """
    if not text or not isinstance(text, str):
        return None

    m = _PMID_URL_RE.search(text)
    if m:
        return ("pmid", m.group(1))

    m = _PMC_URL_RE.search(text)
    if m:
        return ("pmcid", m.group(1).upper())

    m = _ARXIV_URL_RE.search(text)
    if m:
        return ("arxiv", m.group(1))

    m = _DOI_RE.search(unquote(text))
    if m:
        doi = m.group(1).rstrip(_DOI_TRAILING)
        return ("doi", doi)

    m = _BARE_PMID_RE.search(text)
    if m:
        return ("pmid", m.group(1))

    m = _BARE_PMC_RE.search(text)
    if m:
        return ("pmcid", m.group(1).upper())

    m = _BARE_ARXIV_RE.search(text)
    if m:
        return ("arxiv", m.group(1))

    return None


async def ncbi_throttle() -> None:
    """Serialise NCBI calls to <= 3/s process-wide (keyless limit)."""
    global _ncbi_last_call
    async with _ncbi_lock:
        wait = _NCBI_MIN_INTERVAL_S - (time.monotonic() - _ncbi_last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        _ncbi_last_call = time.monotonic()
