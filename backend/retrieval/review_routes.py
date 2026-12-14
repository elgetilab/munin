"""Admin read API for the weekly chat review (docs/agent-track/REVIEW-LOOP-PLAN.md).

The review job (backend/review, a host timer) writes
``<REVIEW_DIR>/<YYYY-Www>/metrics.json`` next to ``report.md`` and
``packets/``. These routes serve ``metrics.json`` only: counts, pseudonyms,
conversation-id prefixes and signal kinds. Packets (verbatim chat text) and
the pseudonym map are never read here, so nothing a route returns can carry
user text.

Mounted by main.py behind its admin check (``_require_admin_email``).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from fastapi import APIRouter, HTTPException

WEEK_RE = re.compile(r"^\d{4}-W\d{2}$")

# The per-week fields the trend charts need, so the list stays small.
TREND_KEYS = (
    "users", "conversations", "user_turns", "replies", "marker_rate", "tool_fail_rate",
    "latency_p50_s", "latency_p90_s", "claimed_action_notes", "cjk_leaks", "wrong_language",
    "complaint_candidates", "reports", "abandoned_after_failure", "tool_calls", "tool_failures",
)


def review_dir() -> Path:
    return Path(os.environ.get("REVIEW_DIR", "/data/reviews"))


def _load(week: str) -> dict:
    if not WEEK_RE.match(week):
        raise HTTPException(status_code=400, detail={"error": {"message": f"not an ISO week: {week!r}"}})
    path = review_dir() / week / "metrics.json"
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail={"error": {"message": f"no review for {week}"}})
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail={"error": {"message": f"review {week} unreadable: {type(exc).__name__}"}})


# The admin check is attached where main.py mounts this router
# (include_router(..., dependencies=[Depends(_require_admin_email)])), the same
# check the Metrics tab's Prometheus proxy uses.
router = APIRouter(prefix="/api/admin/review")


@router.get("/weeks")
async def list_weeks() -> dict:
    """Every reviewed week, oldest first, with the trend fields."""
    root = review_dir()
    weeks = []
    if root.is_dir():
        for d in sorted(p for p in root.iterdir() if p.is_dir() and WEEK_RE.match(p.name)):
            try:
                m = json.loads((d / "metrics.json").read_text())
            except (OSError, ValueError):
                continue
            real = m.get("real") or {}
            weeks.append({
                "week": d.name,
                "real": {k: real.get(k) for k in TREND_KEYS},
                "regressions": m.get("regressions") or [],
                "packets": m.get("packets", 0),
                # Stage 2: judged failures, None for a week that was not judged.
                "failures": (m.get("triage") or {}).get("failures"),
            })
    return {"weeks": weeks}


@router.get("/weeks/{week}")
async def get_week(week: str) -> dict:
    return _load(week)
