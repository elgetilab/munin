"""
Paper fetch/parse/summarise building blocks (formerly the read_paper
MCP tool, §7).

The read_paper tool was retired once the `source` agent superseded it;
this module is kept because `source` (mcp/tools/paper_reading.py) reuses its
helpers: PDF resolution/cache (`_download_pdf`, `_read_cache`,
`_write_cache`, `_warn_if_cache_bloated`). The two summarisers moved to
source.py, which also uses them for pages and uploads. The top-level
`read_paper()` entry point is gone; the helpers below are the surface.

Chains infrastructure we already have:

  paper_lookup      → resolve DOI to title / authors / OA PDF URL
  /papers/pdf/      → local corpus for papers we've already crawled
  /data/papers_cached/ → on-disk cache for on-demand downloads
  document_store._extract_pdf → GROBID first, pypdf fallback
  llm_summarize     → vLLM-backed summariser

Two LLM calls per invocation:

  1. Narrative summary biased by the optional ``focus`` argument
  2. Bulleted key-findings list

Two calls (not one) by design: parsing a single structured response
for two fields is brittle; two calls are more expensive but every
call has a clean prompt and a clean parse. Latency is dominated by
PDF fetch + GROBID anyway.

Cache policy (§7 Stage A decisions 2026-04-14):
  - PDFs downloaded from an OA URL are stored at
    ``/data/papers_cached/{sanitised_doi}.pdf`` inside the
    retrieval container.
  - There is NO eviction. The directory grows forever until the
    operator intervenes. To help them notice growth, every write
    computes the total cache size and logs ``[WARN] papers_cached
    exceeded Ngb`` when it crosses ``PAPERS_CACHE_WARN_GB`` (default
    5 GB). The tool also returns ``cache_size_mb`` on every call
    so a diligent user can see it.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import Optional

import httpx

from url_guard import guarded_client

logger = logging.getLogger(__name__)

# Lazy imports for paper_lookup / document_store / llm_summarize are done
# at call time to avoid circular-init headaches.


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CACHE_DIR = os.environ.get("PAPERS_CACHE_DIR", "/data/papers_cached")
MAX_PDF_BYTES = 50 * 1024 * 1024  # 50 MB per PDF, matches /api/documents/upload
PAPERS_CACHE_WARN_GB = float(os.environ.get("PAPERS_CACHE_WARN_GB", "5"))


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------

def _sanitise_doi_for_filename(doi: str) -> str:
    """Turn a DOI into a safe filename. Matches the scheme paper_crawler.py
    uses in /papers/pdf/ (slashes and colons → underscores)."""
    return (doi or "").strip().replace("/", "_").replace(":", "_")


def _cache_path_for(doi: str) -> str:
    return os.path.join(CACHE_DIR, f"{_sanitise_doi_for_filename(doi)}.pdf")


def _compute_cache_size_bytes() -> int:
    try:
        total = 0
        for entry in os.listdir(CACHE_DIR):
            full = os.path.join(CACHE_DIR, entry)
            if os.path.isfile(full):
                try:
                    total += os.path.getsize(full)
                except OSError:
                    continue
        return total
    except FileNotFoundError:
        return 0
    except OSError:
        return 0


def _warn_if_cache_bloated() -> float:
    """Return cache size in MB. Print a warning to container logs if it
    exceeds the configured threshold so the operator notices growth
    without having to check proactively."""
    size_bytes = _compute_cache_size_bytes()
    size_mb = size_bytes / (1024 * 1024)
    threshold_bytes = PAPERS_CACHE_WARN_GB * 1024 * 1024 * 1024
    if size_bytes > threshold_bytes:
        logger.warning(
            "papers_cached exceeded %d GB (current: %.1f MB). No eviction "
            "runs automatically; manually clean %s if needed.",
            PAPERS_CACHE_WARN_GB, size_mb, CACHE_DIR,
        )
    return size_mb


def _write_cache(doi: str, pdf_bytes: bytes) -> None:
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = _cache_path_for(doi)
        tmp = f"{path}.{threading.get_ident()}.tmp"   # one per writer
        with open(tmp, "wb") as f:
            f.write(pdf_bytes)
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("papers_cached write failed for %s: %s", doi, exc)


def _read_cache(doi: str) -> Optional[bytes]:
    path = _cache_path_for(doi)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


# ---------------------------------------------------------------------------
# PDF fetch
# ---------------------------------------------------------------------------

async def _download_pdf(url: str) -> Optional[bytes]:
    """Download a PDF URL with a 50 MB cap. Streaming so a pathological
    huge URL can't OOM the container."""
    try:
        async with guarded_client(timeout=60.0, follow_redirects=True) as client:
            async with client.stream("GET", url) as response:
                if response.status_code != 200:
                    return None
                chunks: list[bytes] = []
                received = 0
                async for chunk in response.aiter_bytes():
                    received += len(chunk)
                    if received > MAX_PDF_BYTES:
                        return None
                    chunks.append(chunk)
                return b"".join(chunks)
    except httpx.RequestError:
        return None
    except Exception:
        return None
