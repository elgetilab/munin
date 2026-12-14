"""Operator decisions on judged failures (REVIEW-LOOP-PLAN.md section 10d).

The Review tab appends one line per click to ``<week>/decisions.jsonl``
(retrieval's review_routes.py writes it); the decision worker appends its
steps to ``<week>/actions.jsonl``. Both are append-only: the last line for a
finding wins.

A finding id is ``<conv8>:<turn>``, unique within a week's merged rows.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

ACTIONS = ("case", "fix", "known", "wrong")
WEEK_RE = re.compile(r"^\d{4}-W\d{2}$")


def finding_id(row: dict) -> str:
    return f"{row['conv']}:{row['turn']}"


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue   # a torn last line from a crash: skip it, keep the rest
    return out


def latest(records: list[dict]) -> dict[str, dict]:
    """The last record per finding."""
    out: dict[str, dict] = {}
    for r in records:
        if r.get("finding"):
            out[r["finding"]] = r
    return out


def append(path: Path, record: dict) -> None:
    with path.open("a") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def week_dirs(out: Path) -> list[Path]:
    """Every reviewed week, oldest first."""
    if not out.is_dir():
        return []
    return sorted(p for p in out.iterdir() if p.is_dir() and WEEK_RE.match(p.name))


def week_rows(wdir: Path) -> dict[str, dict]:
    """The week's merged failure rows by finding id."""
    try:
        m = json.loads((wdir / "metrics.json").read_text())
    except (OSError, ValueError):
        return {}
    return {finding_id(r): r for r in ((m.get("triage") or {}).get("rows") or [])}


def prior_status(out: Path, before: str) -> dict[str, dict]:
    """Category -> {"status", "ref"} from the operator's decisions in weeks
    before ``before`` (plan Q8: by category, with the decision it matched).

    KNOWN: marked known / won't fix. RECURRING: made a test case or a fix.
    A later decision for the same category replaces an earlier one."""
    out_map: dict[str, dict] = {}
    for wdir in week_dirs(out):
        if wdir.name >= before:
            break
        rows = week_rows(wdir)
        for fid, d in latest(read_jsonl(wdir / "decisions.jsonl")).items():
            row = rows.get(fid)
            if not row:
                continue
            status = {"known": "KNOWN", "case": "RECURRING", "fix": "RECURRING"}.get(d.get("action"))
            if status:
                out_map[row["category"]] = {"status": status, "ref": f"{wdir.name} {fid}"}
    return out_map


def status_of(category: str, prior: Optional[dict]) -> tuple[str, Optional[str]]:
    hit = (prior or {}).get(category)
    return (hit["status"], hit["ref"]) if hit else ("NEW", None)


def undecided(wdir: Path) -> int:
    rows = week_rows(wdir)
    done = latest(read_jsonl(wdir / "decisions.jsonl"))
    return sum(1 for fid in rows if fid not in done)
