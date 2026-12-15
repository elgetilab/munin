"""Before and after for any branch (REVIEW-LOOP-PLAN.md section 10e, step 3).

    python3 -m munin_review measure --b http://127.0.0.1:8083 --cases claimed_action --label fix-abc123

Arm A is production (``--a``, default http://127.0.0.1:8080); arm B is a test
copy running the branch (``deploy.sh measure`` starts it and calls this). Each
case is replayed ``--runs`` times per arm with egress off. A and B replay the
same case at the same moment, so both see the same load. Rubric cases are
judged (Opus 5.5) when the mechanical checks pass.

Per case: passes of A and B. Overall: total passes, and an exact permutation
test that shuffles the arm labels within each case (runs of one case are not
independent across cases, so the shuffle never mixes cases). The result
advises; it never blocks anything (plan 10e: tests advise).

Results go to ``<reviews>/measure/<UTC stamp>-<label>.json``.
"""
from __future__ import annotations

import argparse
import datetime as dt
import itertools
import json
import logging
import os
import random
import re
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from . import act, triage

log = logging.getLogger("munin-review")

MC_DRAWS = 20000


# -- which cases ----------------------------------------------------------------------------------

def select_cases(store: Path, spec: str) -> list[Path]:
    """``spec``: comma-separated case ids, categories, ``review`` (the review
    cases in the set) or ``all``. Cases come from ``cases/``; a review case
    still in staging is included when named by id."""
    files = {p.stem: p for p in sorted((store / "cases").glob("*.json"))}
    staged = {p.stem: p for p in sorted((store / "staging" / "review").glob("*.json"))}
    out: dict[str, Path] = {}
    for part in [s.strip() for s in spec.split(",") if s.strip()]:
        if part == "all":
            out.update(files)
        elif part == "review":
            out.update({k: v for k, v in files.items() if k.startswith("uf-r")})
        elif part in files or part in staged:
            out[part] = files.get(part) or staged[part]
        else:
            hit = {}
            for k, p in files.items():
                try:
                    if json.loads(p.read_text()).get("category") == act.STORE_CATEGORY.get(part, part):
                        hit[k] = p
                except (OSError, ValueError):
                    continue
            if not hit:
                raise SystemExit(f"--cases: '{part}' is neither a case id nor a category with cases")
            out.update(hit)
    return [out[k] for k in sorted(out)]


# -- statistics -----------------------------------------------------------------------------------

def permutation_p(per_case: list[tuple[list[int], list[int]]], seed: int = 0) -> Optional[float]:
    """Two-sided p for "B passes more or fewer than A", shuffling the arm labels
    within each case. Exact when small, else Monte Carlo."""
    cases = [(a, b) for a, b in per_case if a and b]
    if not cases:
        return None
    observed = sum(sum(b) - sum(a) for a, b in cases)

    def options(a, b):
        pool, na = a + b, len(a)
        total = sum(pool)
        return [total - 2 * sum(pool[i] for i in idx) for idx in itertools.combinations(range(len(pool)), na)]

    opts = [options(a, b) for a, b in cases]
    space = 1
    for o in opts:
        space *= len(o)
    if space <= 200000:
        hits = sum(1 for combo in itertools.product(*opts) if abs(sum(combo)) >= abs(observed))
        return hits / space
    rng = random.Random(seed)
    hits = sum(1 for _ in range(MC_DRAWS) if abs(sum(rng.choice(o) for o in opts)) >= abs(observed))
    return (hits + 1) / (MC_DRAWS + 1)


def verdict(diff: int, p: Optional[float]) -> str:
    if p is None:
        return "no graded runs"
    if p < 0.05 and diff > 0:
        return "better"
    if p < 0.05 and diff < 0:
        return "worse"
    return "within noise"


def case_label(a: list[int], b: list[int]) -> str:
    """Per case, in words. A one-run swing out of three is common noise."""
    if not a or not b:
        return "not graded"
    d = sum(b) / len(b) - sum(a) / len(a)
    if d >= 2 / 3:
        return "flipped to pass"
    if d <= -2 / 3:
        return "flipped to fail"
    return "same" if d == 0 else "small change"


# -- why a run went the way it did ----------------------------------------------------------------

# Harness log lines worth counting per replay: which guards fired. Matched on
# the message text of the retrieval service's JSON log lines for the replay's
# conversation id. Counts only; no message text is kept.
SIGNALS = [
    ("claim_retry", re.compile(r"prose-action recovery firing \(trigger=claimed_action")),
    ("phantom_retry", re.compile(r"prose-action recovery firing \(trigger=phantom_url")),
    ("promise_retry", re.compile(r"prose-action recovery firing \(trigger=prose_action_promise")),
    ("repeat_retry", re.compile(r"prose-action recovery firing \(trigger=repeated_reply")),
    ("claim_note", re.compile(r"unbacked action claims")),
    ("tool_budget", re.compile(r"tool-call budget reached")),
    ("rerun_blocked", re.compile(r"verbatim rerun")),
    ("turn_budget", re.compile(r"turn budget \d+ exhausted")),
]


def docker_logs(container: str, since: dt.datetime) -> str:
    """The container's log lines since ``since`` ('' if docker is unavailable)."""
    try:
        p = subprocess.run(["docker", "logs", "--since", since.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            container], capture_output=True, text=True, timeout=60)
        return (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return ""


def log_signals(text: str, conversation_id: Optional[str]) -> dict:
    """Counts of SIGNALS plus warnings and errors in log lines of one conversation."""
    out = Counter()
    if not conversation_id:
        return {}
    for line in text.splitlines():
        if conversation_id not in line or not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("conversation_id") != conversation_id:
            continue
        msg = str(d.get("msg") or "")
        for name, rx in SIGNALS:
            if rx.search(msg):
                out[name] += 1
        lvl = str(d.get("level") or "").upper()
        if lvl in ("WARNING", "ERROR", "CRITICAL"):
            out["warning" if lvl == "WARNING" else "error"] += 1
            out[f"{lvl.lower()}: {warning_kind(msg)}"] += 1
    return dict(out)


def warning_kind(msg: str) -> str:
    """The first words of a log message, without numbers, ids or quoted text:
    enough to tell kinds apart ('ungrounded author attributions in'), never content."""
    head = re.split(r"[:(\[{'\"]", msg, maxsplit=1)[0]
    words = [w for w in head.split() if not re.search(r"\d", w)][:5]
    return " ".join(words).lower() or "?"


def _tool_failed(result) -> bool:
    r = result
    if isinstance(r, str):
        t = r.strip()
        if not t.startswith("{"):
            return False
        try:
            r = json.loads(t)
        except ValueError:
            return '"error":' in t[:300] and '"error": null' not in t[:300]
    if not isinstance(r, dict):
        return False
    return bool(r.get("error")) or r.get("success") is False or r.get("ok") is False


def tool_stats(rec: dict) -> dict:
    """Tool calls in the replay: how many, how many failed, failed ones by name."""
    calls, failed = 0, Counter()
    for t in rec.get("turns") or []:
        for r in t.get("tool_results") or []:
            calls += 1
            if _tool_failed(r.get("result")):
                failed[r.get("name") or "?"] += 1
    return {"calls": calls, "failed": sum(failed.values()), "failed_by_tool": dict(failed)}


# -- one replay -----------------------------------------------------------------------------------

def replay_one(case, store: Path, base: str, container: str, client, run_mod, judge_mod, logs=docker_logs) -> dict:
    started = dt.datetime.now()
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)
    rec = run_mod.replay(case, store, base, egress="off", container=container)
    if run_mod.overlaps_stop(started, dt.datetime.now()):
        rec["infra"] = "overlapped the nightly vLLM stop"
    out = {"pass": None, "error": None, "cost": 0.0, "seconds": round((dt.datetime.now() - started).total_seconds(), 1)}
    # Diagnostics, read while the container (and its logs) still exist.
    out["signals"] = log_signals(logs(container, since) if logs else "", rec.get("conversation_id"))
    out["tools"] = tool_stats(rec)
    if rec.get("checks"):
        out["failed_checks"] = [{"type": c.get("type"), "detail": str(c.get("detail") or "")[:300]}
                                for c in rec["checks"] if not c.get("pass")]
    if run_mod.infra_error(rec):
        out["error"] = "infra: " + str(rec.get("infra") or rec.get("error") or "unreachable")[:200]
        return out
    if rec.get("error"):
        out["error"] = str(rec["error"])[:200]
        return out
    ok = bool(rec["mech_pass"])
    out["mech_pass"] = ok
    if case.rubric:
        # Judged even when a mechanical check failed, so every run has a
        # rubric-point count (the finer measure next to pass/fail).
        v = judge_mod.judge_one(client, case, rec)
        out["cost"] = judge_mod.cost_usd(v.get("usage") or {}, batch=False)
        if v.get("pass") is None:
            out["error"] = (v.get("error") or "judge gave no verdict")[:200]
            return out
        crit = v.get("criteria") or []
        out["points"] = sum(1 for c in crit if c.get("pass"))
        out["points_of"] = len(case.rubric)
        ok = ok and bool(v["pass"])
        out["judge_pass"] = bool(v["pass"])
        # Kept in the saved file only (cluster, root-only); never printed.
        out["judge"] = {"criteria": [{"index": r.get("index"), "pass": bool(r.get("pass")),
                                      "reason": str(r.get("reason") or "")[:600]} for r in v.get("criteria") or []],
                        "summary": str(v.get("summary") or "")[:800]}
    out["pass"] = ok
    return out


def run(store: Path, files: list[Path], a: str, b: str, runs: int, api_key: Optional[str], *,
        a_container: str = "munin-retrieval", b_container: str = "munin-retrieval-measure",
        run_mod=None, judge_mod=None, cases_mod=None, logs=docker_logs) -> dict:
    cases_mod = cases_mod or act.bench()
    run_mod = run_mod or act.bench("run")
    judge_mod = judge_mod or act.bench("judge")
    parsed = [cases_mod.parse_case(json.loads(f.read_text()), where=f.stem, store=store) for f in files]
    client = judge_mod.make_client(api_key) if any(c.rubric for c in parsed) else None
    results = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for case in parsed:
            ra, rb = [], []
            for i in range(runs):
                log.info("measure %s run %d/%d", case.id, i + 1, runs)
                fa = pool.submit(replay_one, case, store, a, a_container, client, run_mod, judge_mod, logs)
                fb = pool.submit(replay_one, case, store, b, b_container, client, run_mod, judge_mod, logs)
                ra.append(fa.result())
                rb.append(fb.result())
            results.append({"id": case.id, "category": case.category, "tier": "rubric" if case.rubric else "mechanical",
                            "a": ra, "b": rb})
    return summarize(results)


def summarize(results: list[dict]) -> dict:
    per_case = []
    graded = []
    points = []
    cost = 0.0
    for r in results:
        a = [int(x["pass"]) for x in r["a"] if x["pass"] is not None]
        b = [int(x["pass"]) for x in r["b"] if x["pass"] is not None]
        cost += sum(x.get("cost") or 0 for x in r["a"] + r["b"])
        errors = [f"{arm}: {x['error']}" for arm in ("a", "b") for x in r[arm] if x.get("error")]
        pa = [x["points"] for x in r["a"] if x.get("pass") is not None and "points" in x]
        pb = [x["points"] for x in r["b"] if x.get("pass") is not None and "points" in x]
        of = next((x["points_of"] for x in r["a"] + r["b"] if x.get("points_of")), 0)
        points.append((pa, pb))
        why = {}
        for arm in ("a", "b"):
            mech = sum(1 for x in r[arm] if x.get("mech_pass") is False)
            crit = Counter(c["index"] for x in r[arm] for c in (x.get("judge") or {}).get("criteria") or []
                           if not c["pass"])
            checks = Counter(c["type"] for x in r[arm] for c in x.get("failed_checks") or [])
            why[arm] = {"mech_fail": mech, "judge_fail": sum(1 for x in r[arm] if x.get("judge_pass") is False),
                        "failed_criteria": dict(sorted(crit.items())), "failed_checks": dict(checks)}
        per_case.append({"id": r["id"], "category": r["category"], "tier": r["tier"],
                         "a_pass": sum(a), "a_graded": len(a), "b_pass": sum(b), "b_graded": len(b),
                         "change": case_label(a, b), "errors": errors[:6], "why": why,
                         "a_points": sum(pa), "a_points_of": of * len(pa),
                         "b_points": sum(pb), "b_points_of": of * len(pb)})
        graded.append((a, b))
    a_tot = sum(c["a_pass"] for c in per_case)
    b_tot = sum(c["b_pass"] for c in per_case)
    p = permutation_p(graded)
    pp = permutation_p(points)
    pts = {k: sum(c[k] for c in per_case) for k in ("a_points", "a_points_of", "b_points", "b_points_of")}
    signals = {}
    for arm in ("a", "b"):
        tot = Counter()
        for r in results:
            for x in r[arm]:
                tot.update(x.get("signals") or {})
                t = x.get("tools") or {}
                tot["tool_calls"] += t.get("calls", 0)
                tot["tool_failed"] += t.get("failed", 0)
        signals[arm] = dict(sorted(tot.items()))
    return {"signals": signals, **pts, "points_p": round(pp, 4) if pp is not None else None,
            "points_verdict": verdict(pts["b_points"] - pts["a_points"], pp), "cases": per_case, "a_pass": a_tot, "a_graded": sum(c["a_graded"] for c in per_case),
            "b_pass": b_tot, "b_graded": sum(c["b_graded"] for c in per_case),
            "p": round(p, 4) if p is not None else None, "verdict": verdict(b_tot - a_tot, p),
            "cost_usd": round(cost, 4), "runs": results}


def render(res: dict) -> str:
    lines = [f"{'case':<20} {'kind':<24} {'before (A)':>10} {'after (B)':>10}  {'points A':>9} {'points B':>9}  change"]
    for c in res["cases"]:
        pa = f"{c.get('a_points', 0)}/{c.get('a_points_of', 0)}" if c.get("a_points_of") else "-"
        pb = f"{c.get('b_points', 0)}/{c.get('b_points_of', 0)}" if c.get("b_points_of") else "-"
        lines.append(f"{c['id']:<20} {c['category']:<24} {c['a_pass']:>4} of {c['a_graded']:<3} "
                     f"{c['b_pass']:>4} of {c['b_graded']:<3}  {pa:>9} {pb:>9}  {c['change']}"
                     + (f"  ({len(c['errors'])} errors)" if c["errors"] else ""))
    lines.append("")
    lines.append("Why runs failed (mechanical checks / judge; judge criteria by number):")
    for c in res["cases"]:
        w = c.get("why") or {}
        if not w:
            continue
        def arm(k):
            x = w.get(k) or {}
            crit = ",".join(f"{i}x{n}" for i, n in (x.get("failed_criteria") or {}).items())
            chk = ",".join(f"{t}x{n}" for t, n in (x.get("failed_checks") or {}).items())
            return f"{x.get('mech_fail', 0)} mech{' [' + chk + ']' if chk else ''} / {x.get('judge_fail', 0)} judge{' [' + crit + ']' if crit else ''}"
        lines.append(f"  {c['id']:<18} A: {arm('a'):<38} B: {arm('b')}")
    sig = res.get("signals") or {}
    if sig:
        keys = sorted(set(sig.get("a", {})) | set(sig.get("b", {})))
        lines.append("")
        lines.append("Harness signals over all runs (before / after):")
        for k in keys:
            lines.append(f"  {k:<16} {sig.get('a', {}).get(k, 0):>5} / {sig.get('b', {}).get(k, 0):<5}")
    lines.append("")
    lines.append(f"Total: before {res['a_pass']} of {res['a_graded']}, after {res['b_pass']} of {res['b_graded']}; "
                 f"{res['verdict']} (p={res['p']}, permutation within cases); judge ${res['cost_usd']:.2f}.")
    if res.get("a_points_of") or res.get("b_points_of"):
        lines.append(f"Rubric points (each criterion the judge passed, every judged run): before {res['a_points']} "
                     f"of {res['a_points_of']}, after {res['b_points']} of {res['b_points_of']}; "
                     f"{res['points_verdict']} (p={res['points_p']}).")
    lines.append("This advises; nothing is blocked or merged by it.")
    return "\n".join(lines)


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog="munin_review measure")
    ap.add_argument("--a", default="http://127.0.0.1:8080", help="arm A, production")
    ap.add_argument("--b", required=True, help="arm B, the test copy")
    ap.add_argument("--b-container", default="munin-retrieval-measure")
    ap.add_argument("--cases", required=True, help="case ids, categories, 'review' or 'all', comma-separated")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--label", required=True, help="what B runs, e.g. the branch and commit")
    ap.add_argument("--ref", default=None, help="the git ref B was built from")
    ap.add_argument("--store", default=os.environ.get("MUNIN_USERFAIL_DIR", act.DEFAULT_STORE))
    ap.add_argument("--out", default=os.environ.get("REVIEW_OUT", "/opt/munin/data/reviews"))
    ap.add_argument("--env-file", default="/opt/hugin/config/cluster.env")
    args = ap.parse_args(argv)
    triage.load_env_file(args.env_file)
    store = Path(args.store)
    os.environ.setdefault("MUNIN_USERFAIL_DIR", str(store))
    files = select_cases(store, args.cases)
    if not files:
        log.error("no cases selected")
        return 2
    log.info("measure %s: %d cases x %d runs per arm", args.label, len(files), args.runs)
    started = dt.datetime.now(dt.timezone.utc)
    res = run(store, files, args.a, args.b, args.runs,
              os.environ.get("REVIEW_ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or None,
              b_container=args.b_container)
    res.update({"label": args.label, "ref": args.ref, "selection": args.cases, "runs_per_arm": args.runs,
                "started": started.isoformat(timespec="seconds"),
                "finished": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    mdir = Path(args.out) / "measure"
    mdir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", args.label)[:60]
    path = mdir / f"{started.strftime('%Y%m%dT%H%M%SZ')}-{safe}.json"
    path.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(render(res))
    print(f"\nSaved: {path}")
    return 0
