"""Admin read API for the weekly chat review (docs/agent-track/REVIEW-LOOP-PLAN.md).

The review job (backend/review, a host timer) writes
``<REVIEW_DIR>/<YYYY-Www>/metrics.json`` next to ``report.md`` and
``packets/``. These routes serve ``metrics.json`` (counts, pseudonyms, conversation-id
prefixes, signal kinds, the judges' paraphrases), the operator's decisions
(``decisions.jsonl``, written here) and the decision worker's steps
(``actions.jsonl``). Packets (verbatim chat text), cases and the pseudonym
map are never read here.

Mounted by main.py behind its admin check (``_require_admin_email``).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

WEEK_RE = re.compile(r"^\d{4}-W\d{2}$")

# The per-week fields the trend charts need, so the list stays small.
TREND_KEYS = (
    "users", "conversations", "user_turns", "replies", "marker_rate", "tool_fail_rate",
    "latency_p50_s", "latency_p90_s", "claimed_action_notes", "cjk_leaks", "wrong_language",
    "complaint_candidates", "reports", "abandoned_after_failure", "tool_calls", "tool_failures",
)


def review_dir() -> Path:
    return Path(os.environ.get("REVIEW_DIR", "/data/reviews"))


def _jsonl(path: Path) -> list[dict]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _latest(records: list[dict]) -> dict[str, dict]:
    """Last record per finding: decisions and worker steps are append-only."""
    out: dict[str, dict] = {}
    for r in records:
        if isinstance(r, dict) and r.get("finding"):
            out[r["finding"]] = r
    return out


def _rows(m: dict) -> list[dict]:
    """The week's judged failure rows, each with its id (weeks judged before
    ids existed get them here)."""
    rows = (m.get("triage") or {}).get("rows") or []
    for r in rows:
        r.setdefault("id", f"{r.get('conv')}:{r.get('turn')}")
    return rows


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
    judges: dict[str, dict] = {}
    if root.is_dir():
        for d in sorted(p for p in root.iterdir() if p.is_dir() and WEEK_RE.match(p.name)):
            try:
                m = json.loads((d / "metrics.json").read_text())
            except (OSError, ValueError):
                continue
            real = m.get("real") or {}
            rows = _rows(m)
            decided = _latest(_jsonl(d / "decisions.jsonl"))
            for r in rows:
                dec = decided.get(r["id"])
                if dec and dec.get("action") in ("case", "fix", "wrong"):
                    for j in r.get("judges") or []:
                        kept = judges.setdefault(j, {"kept": 0, "wrong": 0})
                        kept["wrong" if dec["action"] == "wrong" else "kept"] += 1
            weeks.append({
                "week": d.name,
                "real": {k: real.get(k) for k in TREND_KEYS},
                "regressions": m.get("regressions") or [],
                "packets": m.get("packets", 0),
                # Stage 2: judged failures, None for a week that was not judged.
                "failures": (m.get("triage") or {}).get("failures"),
                "undecided": sum(1 for r in rows if r["id"] not in decided) if m.get("triage") else None,
            })
    # Per judge, its findings the operator kept (test case, fix) or called wrong.
    return {"weeks": weeks, "judges": judges}


@router.get("/weeks/{week}")
async def get_week(week: str) -> dict:
    m = _load(week)
    _rows(m)
    wdir = review_dir() / week
    m["decisions"] = _latest(_jsonl(wdir / "decisions.jsonl"))
    acts = _jsonl(wdir / "actions.jsonl")
    # Fix notes live in notes.jsonl; the first ones (2026-12-15) went to actions.jsonl.
    note_steps = ("noted", "note_failed", "note_waiting")
    m["actions"] = _latest([a for a in acts if a.get("step") not in note_steps])
    m["notes"] = _latest([a for a in acts if a.get("step") in note_steps] + _jsonl(wdir / "notes.jsonl"))
    return m


class Decision(BaseModel):
    finding: Optional[str] = Field(default=None, max_length=40)
    # A group decision (one conversation, one kind): every listed finding gets
    # the decision, tagged with the group's first finding. The worker drafts
    # one test case per group, from that first finding.
    findings: Optional[list[Annotated[str, Field(max_length=40)]]] = Field(default=None, max_length=500)
    action: Literal["case", "fix", "known", "wrong"]
    reason: Optional[str] = Field(default=None, max_length=500)
    # Facts the operator verified outside the conversation (for example by
    # running the software the user asked about). The drafter may treat them
    # as established for a test case's rubric and reference facts.
    truth: Optional[str] = Field(default=None, max_length=8000)


@router.post("/weeks/{week}/decisions")
async def post_decision(week: str, body: Decision, request: Request) -> dict:
    """The operator's decision on one judged failure, or on a group of them
    (one conversation, one kind), plan 10d. Appended to
    the week's decisions.jsonl; the last one per finding wins. The decision
    worker on the cluster acts on "case" (drafts a test case) and retires a
    case whose decision changes."""
    m = _load(week)
    ids = list(dict.fromkeys(body.findings or ([body.finding] if body.finding else [])))
    if not ids:
        raise HTTPException(status_code=422, detail={"error": {"message": "name a finding or findings"}})
    known_ids = {r["id"] for r in _rows(m)}
    missing = [i for i in ids if i not in known_ids]
    if missing:
        raise HTTPException(status_code=404, detail={"error": {"message": f"no failure {missing[0]} in {week}"}})
    reason = (body.reason or "").strip() or None
    if body.action == "known" and not reason:
        raise HTTPException(status_code=422, detail={"error": {"message": "known / won't fix needs a reason"}})
    truth = (body.truth or "").strip() or None
    base = {"action": body.action, "reason": reason, **({"truth": truth} if truth else {}),
            # the numeric user key, never the e-mail address
            "by": (request.headers.get("X-Munin-User") or "admin").strip()[:40],
            "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    group = ids[0] if body.findings and len(ids) > 1 else None
    recs = [{"finding": i, **base, **({"group": group} if group else {})} for i in ids]
    # One write, so a group lands whole or (on a crash) as a torn last line.
    with (review_dir() / week / "decisions.jsonl").open("a") as fh:
        fh.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
    return {"decision": recs[0], "decisions": recs}
