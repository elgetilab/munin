"""Change the category of a test case (``munin_review relabel``).

A case drafted under one kind can turn out to fail on something else: the
measure diagnostics (2026-12-15) showed four W50 "claimed_action" cases no
longer fail on a claim but on content. Filed under the wrong kind they blur
what that kind measures. This moves the label only; the turns, checks and
rubric stay, and the change is recorded in the case under ``relabelled``.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path

from . import act


def find_case(store: Path, case_id: str) -> Path | None:
    for d in (store / "cases", store / "staging" / "review", store / "staging" / "review" / "retired"):
        p = d / f"{case_id}.json"
        if p.is_file():
            return p
    return None


def relabel(store: Path, case_id: str, category: str, why: str, *, dry_run: bool = False) -> str:
    cats = act.store_categories()
    if category not in cats:
        raise ValueError(f"unknown category {category!r}; one of: {', '.join(cats)}")
    path = find_case(store, case_id)
    if path is None:
        raise FileNotFoundError(f"{case_id}: not in cases/ or staging/review/")
    data = json.loads(path.read_text())
    old = data.get("category")
    if old == category:
        return f"{case_id}: already {category}"
    data["category"] = category
    data.setdefault("relabelled", []).append({
        "from": old, "to": category, "why": why[:300],
        "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    if not dry_run:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        os.replace(tmp, path)
    return f"{case_id}: {old} -> {category} ({path.parent.name}){' [dry run]' if dry_run else ''}"


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog="munin_review relabel")
    ap.add_argument("pairs", nargs="+", help="<case id>=<category>, e.g. uf-r2026W50_19=over_refusal_or_abstain")
    ap.add_argument("--why", required=True, help="one line, kept in the case")
    ap.add_argument("--store", default=os.environ.get("MUNIN_USERFAIL_DIR", act.DEFAULT_STORE))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    rc = 0
    for pair in args.pairs:
        cid, _, cat = pair.partition("=")
        try:
            print(relabel(Path(args.store), cid.strip(), cat.strip(), args.why, dry_run=args.dry_run))
        except (ValueError, FileNotFoundError) as exc:
            print(f"[ERROR] {exc}")
            rc = 1
    return rc
