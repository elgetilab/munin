"""Weekly review, phase 1 (REVIEW-LOOP-PLAN.md): collect, report, notify.

    python3 -m munin_review                 # last complete ISO week (Europe/Berlin)
    python3 -m munin_review --week 2026-W50 --no-mail

Writes <out>/<week>/metrics.json, report.md and packets/<conv>.json. The
week directory is created 0700: packets hold verbatim chat text.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import collect, notify, report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="munin_review")
    ap.add_argument("--week", help="ISO week, e.g. 2026-W50 (default: last complete week)")
    ap.add_argument("--db", default=os.environ.get("REVIEW_CHATS_DB", "/opt/munin/data/chats.db"))
    ap.add_argument("--reported", default=os.environ.get("REVIEW_REPORTED_DIR", "/opt/munin/data/reported"))
    ap.add_argument("--out", default=os.environ.get("REVIEW_OUT", "/opt/munin/data/reviews"))
    ap.add_argument("--admins", default=os.environ.get("REVIEW_ADMIN_USERS", "u1,u2"),
                    help="comma-separated user keys reported as the admin (test) stratum")
    ap.add_argument("--no-mail", action="store_true", help="write the report, send nothing")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("munin-review")

    week = collect.Week.of(args.week) if args.week else collect.Week.last_complete()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    pseudonyms = collect.Pseudonyms(out / "pseudonyms.json")
    admins = {a.strip() for a in args.admins.split(",") if a.strip()}

    got = collect.collect(Path(args.db), week, pseudonyms, admins, Path(args.reported))
    pseudonyms.save()
    cur = got.strata["real"].metrics()
    admin = got.strata["admin"].metrics()
    history = []  # oldest first, up to 8 weeks back
    w = week
    for _ in range(8):
        w = w.previous()
        path = out / w.label / "metrics.json"
        if path.exists():
            history.insert(0, json.loads(path.read_text())["real"])
    prev_path = out / week.previous().label / "metrics.json"
    prev = json.loads(prev_path.read_text())["real"] if prev_path.exists() else None
    alarms = report.regressions(cur, history)

    wdir = out / week.label
    (wdir / "packets").mkdir(parents=True, exist_ok=True)
    os.chmod(wdir, 0o700)
    for old in (wdir / "packets").glob("*.json"):  # a rerun replaces the week
        old.unlink()
    for p in got.packets:
        (wdir / "packets" / f"{p['conv'][:8]}.json").write_text(json.dumps(p, ensure_ascii=False, indent=1))
    (wdir / "metrics.json").write_text(json.dumps(
        {"week": week.label, "real": cur, "admin": admin, "harness": got.harness,
         "regressions": alarms, "packets": len(got.packets),
         "conversations": report.pointers(got.packets),
         "window": {"start": str(week.start.date()), "end": str(week.end.date())}}, indent=1))
    text = report.render(week, cur, prev, admin, got.harness, got.packets, alarms)
    (wdir / "report.md").write_text(text)
    log.info("review %s: %d real users, %d replies, %d packets, %d regressions -> %s",
             week.label, cur["users"], cur["replies"], len(got.packets), len(alarms), wdir)

    if not args.no_mail:
        subject = f"Munin weekly review {week.label}" + (f": {len(alarms)} regression(s)" if alarms else "")
        notify.send_mail(subject, report.summary(week, cur, alarms, got.packets, str(wdir / "report.md")))
        if alarms:
            notify.post_alarm(f"weekly review {week.label}: " + "; ".join(alarms))
    return 0


if __name__ == "__main__":
    sys.exit(main())
