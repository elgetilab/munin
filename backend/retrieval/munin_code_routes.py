"""
GET /api/munin-code/approved: the Munin Code version the gate last promoted.

The cluster-side gate (backend/munin_code/gate.py) writes approved.json after
an upstream Qwen Code release passes the compatibility suite. The VPS gateway
reads it here and mirrors the builds it names. Public like /api/system: it
carries a version, asset names and checksums, nothing else.
Contract: docs/agent-track/MUNIN-CODE-PLAN.md.
"""

from __future__ import annotations

import json
import logging
import os

from fastapi import APIRouter, HTTPException

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/munin-code", tags=["munin-code"])

# /opt/munin/data is mounted at /data in the retrieval container.
APPROVED_PATH = os.environ.get("MUNIN_CODE_APPROVED", "/data/munin-code/approved.json")
PLATFORMS = ("linux-x64", "linux-arm64", "win-x64")


def _valid(doc) -> bool:
    try:
        return (isinstance(doc["version"], str) and isinstance(doc["tag"], str)
                and all(isinstance(doc["assets"][p]["name"], str)
                        and len(doc["assets"][p]["sha256"]) == 64 for p in PLATFORMS))
    except (KeyError, TypeError):
        return False


@router.get("/approved")
async def approved():
    try:
        with open(APPROVED_PATH) as f:
            doc = json.load(f)
    except FileNotFoundError:
        raise HTTPException(404, "none approved")
    except (OSError, ValueError) as e:
        logger.warning("munin-code approved.json unreadable: %s", type(e).__name__)
        raise HTTPException(404, "none approved")
    if not _valid(doc):
        logger.warning("munin-code approved.json has an unexpected shape")
        raise HTTPException(404, "none approved")
    keep = ("version", "tag", "tested_at", "assets", "suite")
    return {k: doc.get(k) for k in keep}
