"""Record an operator decision from the command line (``munin_review decide``).

The Review tab posts decisions through the admin API. This writes the same
record to the week's decisions.jsonl, with one addition the tab does not have
yet: ``--truth-file``, facts the operator verified outside the conversation.
The decision worker passes them to the drafter as operator_facts, so a
wrong_fact case it rejected for lack of an established answer (2026-W51_4)
can be drafted once the answer is known. A newer decision makes the worker
draft again on its next pass.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path

from . import decisions

MAX_TRUTH = 8000   # same cap as the API's Decision.truth


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog="munin_review decide")
    ap.add_argument("week", help="e.g. 2026-W51")
    ap.add_argument("finding", help="<conversation prefix>:<turn>, e.g. 4d25e47b:9")
    ap.add_argument("--action", default="case", choices=("case", "fix", "known", "wrong"))
    ap.add_argument("--reason", default=None)
    ap.add_argument("--truth-file", default=None, help="text file with the verified facts (and any guidance)")
    ap.add_argument("--out", default=os.environ.get("REVIEW_OUT", "/opt/munin/data/reviews"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    wdir = Path(args.out) / args.week
    rows = decisions.week_rows(wdir)
    if args.finding not in rows:
        ap.error(f"no failure {args.finding} in {args.week}")
    if args.action == "known" and not (args.reason or "").strip():
        ap.error("known needs --reason")
    truth = Path(args.truth_file).read_text().strip() if args.truth_file else None
    if truth and len(truth) > MAX_TRUTH:
        ap.error(f"truth is {len(truth)} characters; the cap is {MAX_TRUTH}")
    rec = {"finding": args.finding, "action": args.action, "reason": (args.reason or "").strip() or None,
           **({"truth": truth} if truth else {}), "by": "cli",
           "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    prev = decisions.latest(decisions.read_jsonl(wdir / "decisions.jsonl")).get(args.finding)
    if prev and prev.get("group"):
        rec["group"] = prev["group"]
    if args.dry_run:
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0
    decisions.append(wdir / "decisions.jsonl", rec)
    print(f"recorded {args.action} for {args.finding} in {args.week}"
          + (f" with {len(truth)} characters of operator facts" if truth else ""))
    return 0
