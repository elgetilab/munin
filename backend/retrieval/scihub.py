"""Everything the retrieval service knows about Sci-Hub, in one file (ADR 0015). An image
built with WITH_SCIHUB=0 does not have it. The crawler's part is crawler_scihub.py.

Off unless SCIHUB_ENABLED is set: whether pointing there is legal, and acceptable to the
institution running the instance, is the operator's call, not a default.
"""
from __future__ import annotations

import os


def enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return (env.get("SCIHUB_ENABLED") or "").strip().lower() in ("1", "true", "yes")


ENABLED = enabled()


def link(doi: str) -> dict:
    """What a paper tool adds to its answer about a PDF that is not in the corpus."""
    return {"sci_hub": f"https://sci-hub.st/{doi}"} if ENABLED else {}


def no_pdf_text() -> str:
    """The end of get_paper_pdf's description, empty while Sci-Hub is off. This is the text
    every published number used."""
    return "If not available, provides alternative sources like Sci-Hub." if ENABLED else ""
