"""Weekly review (REVIEW-LOOP-PLAN.md): collect, judge, report, notify.

    python3 -m munin_review                          # last complete ISO week (Europe/Berlin)
    python3 -m munin_review --week 2026-W50 --no-mail
    python3 -m munin_review --week 2026-W50 --no-triage --no-mail
    python3 -m munin_review calibrate --from 2026-W42 --to 2026-W50 --gold gold.json
    python3 -m munin_review calibrate --from 2026-W51 --to 2027-W02 --decisions
    python3 -m munin_review act                      # the decision worker (15-minute timer)

Writes <out>/<week>/metrics.json, findings.json, report.md and
packets/<conv>.json. The week directory is 0700: packets hold verbatim chat
text. Settings come from the environment; a manual run as root also reads
/opt/hugin/config/cluster.env (--env-file), as the systemd unit does.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
from pathlib import Path

from . import act, calibrate, collect, decisions, notify, report, triage

DEFAULT_ENV = "/opt/hugin/config/cluster.env"


def _common(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--out", default=os.environ.get("REVIEW_OUT", "/opt/munin/data/reviews"))
    ap.add_argument("--env-file", default=DEFAULT_ENV,
                    help="KEY=VALUE file read for unset settings (skipped if unreadable)")
    ap.add_argument("--vllm", default=None, help="vLLM base URL (default REVIEW_VLLM_URL or http://localhost:8000)")
    ap.add_argument("--no-claude", action="store_true", help="Qwen4 only, no second judge")
    ap.add_argument("--concurrency", type=int, default=None,
                    help="vLLM requests in flight (default REVIEW_CONCURRENCY or 2; vLLM has 8 slots)")


def _settings(args) -> None:
    triage.load_env_file(args.env_file)
    if args.vllm is None:
        args.vllm = os.environ.get("REVIEW_VLLM_URL", "http://localhost:8000").rstrip("/")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # one line per API call buries the progress lines; the SDK still logs
    # retries (anthropic logger, INFO) and failures stay WARNING or above
    for name in ("httpx", "httpx2", "httpcore"):   # anthropic 2.x sends through httpx2
        logging.getLogger(name).setLevel(logging.WARNING)
    if argv[:1] == ["calibrate"]:
        return calibrate_main(argv[1:])
    if argv[:1] == ["act"]:
        return act.main(argv[1:])
    if argv[:1] == ["revise"]:
        from . import relabel
        return relabel.revise_main(argv[1:])
    if argv[:1] == ["relabel"]:
        from . import relabel
        return relabel.main(argv[1:])
    if argv[:1] == ["decide"]:
        from . import decide
        return decide.main(argv[1:])
    if argv[:1] == ["measure"]:
        from . import measure
        return measure.main(argv[1:])
    return run_main(argv)


def run_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="munin_review")
    ap.add_argument("--week", help="ISO week, e.g. 2026-W50 (default: last complete week)")
    ap.add_argument("--db", default=os.environ.get("REVIEW_CHATS_DB", "/opt/munin/data/chats.db"))
    ap.add_argument("--reported", default=os.environ.get("REVIEW_REPORTED_DIR", "/opt/munin/data/reported"))
    ap.add_argument("--admins", default=None,
                    help="comma-separated user keys reported as the admin (test) stratum")
    ap.add_argument("--no-mail", action="store_true", help="write the report, send nothing")
    ap.add_argument("--no-triage", action="store_true", help="stage 1 only, no model calls")
    _common(ap)
    args = ap.parse_args(argv)
    _settings(args)
    log = logging.getLogger("munin-review")

    week = collect.Week.of(args.week) if args.week else collect.Week.last_complete()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    pseudonyms = collect.Pseudonyms(out / "pseudonyms.json")
    admins_arg = args.admins or os.environ.get("REVIEW_ADMIN_USERS", "u1,u2")
    admins = {a.strip() for a in admins_arg.split(",") if a.strip()}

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

    judged = None
    if not args.no_triage and os.environ.get("REVIEW_TRIAGE", "on").lower() != "off":
        judged = triage.judge_week(
            got.packets, week.label, base_url=args.vllm, use_claude=not args.no_claude,
            concurrency=args.concurrency, prior=decisions.prior_status(out, week.label))
        (wdir / "findings.json").write_text(json.dumps(
            {"week": week.label, "summary": judged["summary"], "findings": judged["findings"]},
            ensure_ascii=False, indent=1))
        s = judged["summary"]
        log.info("triage %s: %d packets, qwen %d (%d errors), claude %d (%d errors), %d findings, $%.2f",
                 week.label, s["packets"], s["qwen_judged"], s["qwen_errors"], s["claude_judged"],
                 s["claude_errors"], s.get("findings", 0), s.get("claude_cost_usd", 0))

    findings = judged["findings"] if judged else []
    (wdir / "metrics.json").write_text(json.dumps(
        {"week": week.label, "real": cur, "admin": admin, "harness": got.harness,
         "regressions": alarms, "packets": len(got.packets),
         "conversations": report.pointers(got.packets),
         "window": {"start": str(week.start.date()), "end": str(week.end.date())},
         "triage": report.triage_summary(judged["summary"], findings) if judged else None},
        indent=1))
    text = report.render(week, cur, prev, admin, got.harness, got.packets, alarms, findings)
    (wdir / "report.md").write_text(text)
    log.info("review %s: %d real users, %d replies, %d packets, %d regressions -> %s",
             week.label, cur["users"], cur["replies"], len(got.packets), len(alarms), wdir)

    if not args.no_mail:
        subject = f"Munin weekly review {week.label}" + (f": {len(alarms)} regression(s)" if alarms else "")
        prev_dir = out / week.previous().label
        notify.send_mail(subject, report.summary(
            week, cur, alarms, got.packets, str(wdir / "report.md"), findings,
            undecided_before=(prev_dir.name, decisions.undecided(prev_dir))))
        if alarms:
            notify.post_alarm(f"weekly review {week.label}: " + "; ".join(alarms))
    return 0


def _next(week: collect.Week) -> collect.Week:
    year, wk, _ = (week.start.date() + dt.timedelta(days=7)).isocalendar()
    return collect.Week.of(f"{year}-W{wk:02d}")


def calibrate_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="munin_review calibrate")
    ap.add_argument("--from", dest="start", required=True, help="first ISO week, e.g. 2026-W42")
    ap.add_argument("--to", dest="end", required=True, help="last ISO week, e.g. 2026-W50")
    ap.add_argument("--gold", help="gold labels JSON (ids and turns only)")
    ap.add_argument("--decisions", action="store_true",
                    help="score the judges against the operator's decisions instead (no model calls)")
    ap.add_argument("--window", nargs=2, metavar=("START_UTC", "END_UTC"),
                    default=("2026-10-15T22:00:00", "2026-12-13T23:00:00"),
                    help="the gold labels' window; findings outside it are not scored")
    _common(ap)
    args = ap.parse_args(argv)
    _settings(args)
    log = logging.getLogger("munin-review")
    out = Path(args.out)
    if args.decisions:
        print(json.dumps(calibrate.decision_scores(out, args.start, args.end), indent=1))
        return 0
    if not args.gold:
        ap.error("--gold is required (or --decisions)")
    gold = calibrate.load_gold(Path(args.gold))

    weeks, w = [], collect.Week.of(args.start)
    last = collect.Week.of(args.end)
    while w.start <= last.start:
        weeks.append(w)
        w = _next(w)
    all_findings, packets, summaries = [], {}, []
    for w in weeks:
        pdir = out / w.label / "packets"
        week_packets = [json.loads(p.read_text()) for p in sorted(pdir.glob("*.json"))] if pdir.is_dir() else []
        for p in week_packets:
            packets[p["conv"][:8]] = p
        if not week_packets:
            continue
        res = triage.judge_week(week_packets, w.label, base_url=args.vllm, concurrency=args.concurrency,
                                use_claude=not args.no_claude)
        summaries.append({"week": w.label, **res["summary"]})
        all_findings += res["findings"]
        log.info("calibrate %s: %d findings", w.label, len(res["findings"]))

    start, end = args.window
    scored = calibrate.in_window(all_findings, packets, start, end)
    judged_convs = {c for c, p in packets.items() if p["stratum"] == "real"}
    result = {"gold": args.gold, "weeks": [w.label for w in weeks], "window": [start, end]}
    result["qwen"] = calibrate.score([f for f in scored if f["judge"] == "qwen"], gold, judged_convs)
    result["qwen"]["gates"] = calibrate.gates(result["qwen"])
    if any(s.get("claude_judged") for s in summaries):
        result["qwen_plus_claude"] = calibrate.score(scored, gold, judged_convs)
        result["qwen_plus_claude"]["gates"] = calibrate.gates(result["qwen_plus_claude"])
    result["claude_cost_usd"] = round(sum(s.get("claude_cost_usd", 0) for s in summaries), 2)
    result["summaries"] = summaries
    cdir = out / "calibration"
    cdir.mkdir(exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    (cdir / f"{stamp}.json").write_text(json.dumps(result, indent=1))
    (cdir / f"{stamp}-findings.json").write_text(json.dumps(scored, ensure_ascii=False, indent=1))
    printable = {}
    for k in ("qwen", "qwen_plus_claude"):
        if k in result:
            printable[k] = {kk: vv for kk, vv in result[k].items()
                            if kk not in ("missed", "claims_missed", "justified_not_in_gold")}
    printable["claude_cost_usd"] = result["claude_cost_usd"]
    print(json.dumps(printable, indent=1))
    print(f"full result: {cdir / (stamp + '.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
