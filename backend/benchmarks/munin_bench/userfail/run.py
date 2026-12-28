"""CLI for the user-failure track: validate, run, judge, score, compare.

    PYTHONPATH=$HOME/.cache/munin_bench_deps_userfail:. python -m munin_bench.userfail.run validate
    ... run   --tag 2026-11-24_sage [--ids uf-f0001,uf-f0002] [--workers 2]
    ... judge --tag 2026-11-24_sage          (needs ANTHROPIC_API_KEY or an `ant auth login` profile)
    ... score --tag 2026-11-24_sage          -> scorecards/userfail/<tag>.json
    ... compare scorecards/userfail/A.json scorecards/userfail/B.json
                 (comma-separate replicates; read run_level, not the case-level p values)

Cases from another folder, own checks and another judge: --cases, --id-prefix,
--checks, --out and --judge-url, see "Your own cases" in benchmarks/README.md.

Records with answers stay in <store>/runs/<tag>/ (private; <out>/runs/<tag>/ with --out). The scorecard
holds case ids, categories, tiers and verdicts only.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

import httpx

from .cases import Case, load_cases, load_outside, store_dir
from .checks import load_check_file, run_checks

BENCH = Path(__file__).resolve().parents[2]
SCORECARDS = BENCH / "scorecards" / "userfail"
EVAL_USER = "eval-userfail@munin.local"
# Verdicts and scorecards from before the judge was recorded with them.
FIRST_JUDGE = {"model": "claude-opus-5-5", "effort": "high", "endpoint": "anthropic"}


@dataclass
class Places:
    """Where cases come from and where results go."""
    store: Path                     # holds cases/ and files/
    runs: Path
    cards: Path
    outside: bool = False
    prefix: Optional[str] = None

    def cases(self, ids: Optional[list[str]] = None) -> list[Case]:
        if self.outside:
            return load_outside(self.store, self.prefix, ids)
        return load_cases(self.store, ids)


def places(args) -> Places:
    store = args.cases or store_dir()
    return Places(store, (args.out or store) / "runs", args.out / "scorecards" if args.out else SCORECARDS,
                  outside=bool(args.cases), prefix=args.id_prefix)


# -- stamps -------------------------------------------------------------------

# Exceptions that mean the stack was unreachable (a redeploy, a restart), not
# that Munin failed the case. Such records are retried on resume and left out
# of the rates.
INFRA_ERRORS = ("RemoteProtocolError", "ReadError", "ConnectError", "ConnectTimeout",
                "ReadTimeout", "WriteError", "PoolTimeout")


def infra_error(rec: dict) -> bool:
    if rec.get("infra"):     # e.g. the case overlapped the nightly vLLM stop
        return True
    return bool(rec.get("error")) and rec["error"].split(":", 1)[0] in INFRA_ERRORS


# The nightly 02:00-06:00 vLLM stop (cron, local time). No case starts inside
# the quiet window, and a case whose run overlaps the stop is an infrastructure
# error: rerun on resume, left out of the rates.
VLLM_STOP = ("02:00", "06:00")


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def in_window(t: datetime, window: tuple[str, str]) -> bool:
    lo, hi, now = _minutes(window[0]), _minutes(window[1]), t.hour * 60 + t.minute
    return lo <= now < hi if lo <= hi else (now >= lo or now < hi)


def overlaps_stop(start: datetime, end: datetime, stop: tuple[str, str] = VLLM_STOP) -> bool:
    """True if [start, end] (local times) touches the stop window."""
    if in_window(start, stop) or in_window(end, stop):
        return True
    t = start.replace(second=0, microsecond=0)
    while t < end:                                   # cases are minutes long
        if in_window(t, stop):
            return True
        t = t.fromtimestamp(t.timestamp() + 600)
    return False


def wait_quiet(window: Optional[tuple[str, str]], log=print) -> None:
    """Sleep while the local time is inside ``window``."""
    said = False
    while window and in_window(datetime.now(), window):
        if not said:
            log(f"[run] quiet window {window[0]}-{window[1]}, waiting")
            said = True
        time.sleep(60)


def retrieval_image(container: str = "munin-retrieval") -> Optional[str]:
    try:
        img = subprocess.run(["docker", "inspect", "-f", "{{.Image}}", container],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        return img[:19] or None
    except OSError:
        return None


def stamps(base: str, container: str = "munin-retrieval") -> dict:
    out: dict = {"harness": {}, "model": {}}
    try:
        out["harness"]["git_sha"] = subprocess.run(
            ["git", "-C", str(BENCH), "rev-parse", "--short=12", "HEAD"],
            capture_output=True, text=True, timeout=10).stdout.strip() or None
    except OSError:
        out["harness"]["git_sha"] = None
    out["harness"]["retrieval_image"] = retrieval_image(container)
    out["harness"]["container"] = container
    try:
        facts = httpx.get(f"{base}/api/system", timeout=10).json()
        b = facts.get("backbone") or {}
        out["model"] = {"served_name": b.get("served_name"), "display": b.get("display"),
                        "revision": (b.get("revision") or "")[:12] or None,
                        "fallback_active": bool((facts.get("fallback") or {}).get("active")),
                        "context_window": b.get("context_window"),
                        "thinking_budget": b.get("thinking_budget"),
                        "vllm_version": b.get("vllm_version")}
        s = facts.get("serving") or {}
        out["serving"] = {k: s.get(k) for k in ("profile", "max_num_seqs", "max_output_tokens")}
        out["roles"] = facts.get("roles")
    except (httpx.HTTPError, ValueError):
        pass
    return out


# -- run ----------------------------------------------------------------------

def replay(case: Case, store: Path, base: str, keep: bool = False,
           egress: Optional[str] = None, container: str = "munin-retrieval") -> dict:
    """Replay one case. ``egress`` overrides the case's own setting ("off" for runs
    that must not spend the paid Brave key)."""
    from ..labanalysis.client import LabClient

    rec: dict = {"id": case.id, "turns": [], "artifacts": [], "error": None,
                 "conversation_id": None, "started": datetime.now(timezone.utc).isoformat(),
                 "retrieval_image": retrieval_image(container),
                 "prompts": [t.text for t in case.turns]}
    # persona "munin" = the router path the web UI uses; None would be raw model mode.
    client = LabClient(base=base, user=EVAL_USER, persona="munin", egress=egress or case.egress)
    cid: Optional[str] = None
    docs: list[dict] = []
    seen: set[str] = set()
    try:
        for i, turn in enumerate(case.turns, 1):
            tdocs = []
            for a in turn.attachments:
                p = store / a
                d = client.upload(p)
                tdocs.append({"document_id": d["document_id"], "filename": p.name})
            docs += tdocs
            cid, tr = client.turn(turn.text, cid, tdocs)
            rec["conversation_id"] = cid
            rec["turns"].append({"answer": tr.answer, "tools": tr.tools, "error": tr.error,
                                 "seconds": tr.seconds, "tool_results": tr.tool_results,
                                 "revision_notes": tr.revision_notes,
                                 "routing": tr.routing, "done": tr.done})
            if not cid:
                raise RuntimeError("no conversation id")
            for a in client.artifacts(cid):
                if a["id"] not in seen:
                    seen.add(a["id"])
                    rec["artifacts"].append({"id": a["id"], "filename": a.get("filename", ""),
                                             "turn": i})
        if cid:   # the stored answer is canonical (tokens can be lost on a reconnect)
            stored = client.persisted_answers(cid)
            for t, text in zip(rec["turns"], stored[-len(rec["turns"]):]):
                if text:
                    t["answer"] = text
    except Exception as exc:   # recorded, never raised
        rec["error"] = f"{type(exc).__name__}: {exc}"[:500]
    finally:
        if not keep:
            if cid:
                try:
                    client.delete_chat(cid)
                except httpx.HTTPError:
                    pass
            for d in docs:
                try:
                    client.delete_doc(d["document_id"])
                except httpx.HTTPError:
                    pass
        client.close()
    rec["checks"] = run_checks(case.checks, rec)
    rec["mech_pass"] = all(c["pass"] for c in rec["checks"])
    return rec


def _jsonl(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text().splitlines():
        if line.strip():
            d = json.loads(line)
            out[d["id"]] = d
    return out


def cmd_run(args) -> int:
    pl = places(args)
    store = pl.store
    cases = pl.cases(args.ids)
    out_dir = pl.runs / args.tag
    if args.out:   # answers can be private; the default store is closed by deploy.sh
        pl.runs.mkdir(mode=0o700, parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    rec_path = out_dir / "records.jsonl"
    done = {i: r for i, r in _jsonl(rec_path).items() if not infra_error(r)}
    todo = [c for c in cases if c.id not in done]
    meta_path = out_dir / "meta.json"
    if not meta_path.exists():
        meta_path.write_text(json.dumps({"tag": args.tag, **stamps(args.base, args.container),
                                         **({"egress_override": "off"} if args.no_egress else {}),
                                         "started": datetime.now(timezone.utc).isoformat()}, indent=1))
    print(f"[run] {len(cases)} cases, {len(done)} already done, {len(todo)} to run")

    quiet = None if args.quiet == "none" or args.always_on else tuple(args.quiet.split("-"))

    def one(c: Case):
        wait_quiet(quiet)
        if args.wait_url:
            from ..deep_research.ab import wait_backbone
            wait_backbone(args.wait_url)
        t0 = time.monotonic()
        started = datetime.now()
        r = replay(c, store, args.base, keep=args.keep,
                   egress="off" if args.no_egress else None, container=args.container)
        if not args.always_on and overlaps_stop(started, datetime.now()):
            r["infra"] = "overlapped the nightly vLLM stop"
        print(f"[run] {c.id} mech={'PASS' if r['mech_pass'] else 'FAIL'} "
              f"{time.monotonic() - t0:.0f}s {r['error'] or ''}", flush=True)
        return r

    with ThreadPoolExecutor(max_workers=args.workers) as pool, rec_path.open("a") as fh:
        for r in pool.map(one, todo):
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
    return 0


# -- judge --------------------------------------------------------------------

def judge_of(row: dict) -> dict:
    """The judge named in a verdict or a scorecard."""
    return {"endpoint": "anthropic", **(row.get("judge") or FIRST_JUDGE)}


def cmd_judge(args) -> int:
    from .judge import JudgeError, OutsideJudge, claude_record, cost_usd, judge_batch, judge_one, make_client

    pl = places(args)
    store = pl.store
    out_dir = pl.runs / args.tag
    recs = _jsonl(out_dir / "records.jsonl")
    cases = {c.id: c for c in pl.cases(list(recs))}   # only this run's cases
    judged_path = out_dir / "judged.jsonl"
    judged = _jsonl(judged_path)
    items = [(cases[i], r) for i, r in recs.items()
             if i in cases and cases[i].rubric and i not in judged and r.get("turns")
             and not infra_error(r)]
    print(f"[judge] {len(items)} to judge ({len(judged)} already judged)")
    if not items and not args.judge_url:
        return 0
    if args.judge_url:
        outside = OutsideJudge(args.judge_url, args.judge_model)
        record = outside.record()
    else:
        client = make_client()
        record = claude_record(client)
    if any(judge_of(v) != record for v in judged.values()):
        print("[judge] another judge graded part of this run; use a new tag, one run has one judge")
        return 1
    if args.judge_url:
        failed = 0
        with judged_path.open("a") as fh:
            for case, rec in items:
                try:
                    v = outside.grade(case, rec, store)
                except JudgeError as exc:   # not written, so the next `judge` tries it again
                    failed += 1
                    print(f"[judge] {case.id}: {exc}")
                    continue
                fh.write(json.dumps({"id": case.id, "judge": record, **v}, ensure_ascii=False) + "\n")
                fh.flush()
        print(f"[judge] wrote {len(items) - failed} verdicts, {failed} failed")
        return 1 if failed else 0
    verdicts = judge_batch(client, items, batch_id=args.batch, store=store)
    batch = verdicts.pop("_batch", {})
    retry = [i for i, v in verdicts.items() if v.get("pass") is None]
    for i in retry:   # refusals / errors: one synchronous retry with fallbacks
        try:
            verdicts[i] = {**judge_one(client, cases[i], recs[i], store), "retried": True}
        except Exception as exc:   # keep the batch result
            verdicts[i]["retry_error"] = str(exc)[:200]
    spent = 0.0
    with judged_path.open("a") as fh:
        for i, v in verdicts.items():
            spent += cost_usd(v.get("usage") or {}, batch=not v.get("retried"))
            fh.write(json.dumps({"id": i, "batch": batch.get("id"), "judge": record, **v}, ensure_ascii=False) + "\n")
    print(f"[judge] wrote {len(verdicts)} verdicts, about ${spent:.2f}")
    return 0


# -- score / compare ----------------------------------------------------------

def scorecard(tag: str, pl: Places) -> dict:
    out_dir = pl.runs / tag
    meta = json.loads((out_dir / "meta.json").read_text())
    recs = _jsonl(out_dir / "records.jsonl")
    cases = {c.id: c for c in pl.cases(list(recs))}   # only this run's cases
    judged = _jsonl(out_dir / "judged.jsonl")
    rows = []
    for cid, r in sorted(recs.items()):
        c = cases.get(cid)
        if c is None:
            continue
        j = judged.get(cid)
        judge_pass = None if not c.rubric else (j or {}).get("pass")
        if infra_error(r) or (c.rubric and judge_pass is None):
            verdict = None   # stack unreachable, or not judged yet: excluded from rates
        else:
            verdict = bool(r["mech_pass"] and (judge_pass if c.rubric else True))
        crit = [bool(x["pass"]) for x in (j or {}).get("criteria") or []] if c.rubric else []
        rows.append({"id": cid, "category": c.category, "tier": c.tier,
                     "mech_pass": r["mech_pass"], "judge_pass": judge_pass, "pass": verdict,
                     "criteria": crit,
                     "failed_checks": [x["type"] for x in r.get("checks") or [] if not x["pass"]]})

    def agg(sel):
        graded = [x for x in sel if x["pass"] is not None]
        return {"n": len(sel), "graded": len(graded), "pass": sum(x["pass"] for x in graded),
                "rate": round(sum(x["pass"] for x in graded) / len(graded), 3) if graded else None}

    cats = sorted({x["category"] for x in rows})
    return {"track": "userfail", "tag": tag,
            "date": datetime.now(timezone.utc).date().isoformat(),
            "harness": meta.get("harness"), "model": meta.get("model"),
            # More than one image means munin-retrieval was redeployed mid-run.
            "retrieval_images": sorted({r.get("retrieval_image") or "unknown" for r in recs.values()}),
            "infra_errors": sorted(i for i, r in recs.items() if infra_error(r)),
            # cmd_judge keeps a run to one judge, so any verdict names it.
            # An outside run nobody judged names none, not Claude.
            "judge": judge_of(next(iter(judged.values()), {})) if judged or not pl.outside else None,
            "overall": agg(rows),
            "by_tier": {t: agg([x for x in rows if x["tier"] == t]) for t in ("mechanical", "rubric")},
            "mechanical_only": agg([{**x, "pass": x["mech_pass"]} for x in rows]),
            # Rubric points met, over judged cases: more sensitive than the
            # all-points case pass, which hides partial improvement.
            "criteria": {"met": sum(sum(x["criteria"]) for x in rows),
                         "total": sum(len(x["criteria"]) for x in rows),
                         "rate": round(sum(sum(x["criteria"]) for x in rows)
                                       / max(1, sum(len(x["criteria"]) for x in rows)), 3)},
            "by_category": {k: agg([x for x in rows if x["category"] == k]) for k in cats},
            "cases": rows}


def cmd_score(args) -> int:
    pl = places(args)
    sc = scorecard(args.tag, pl)
    pl.cards.mkdir(parents=True, exist_ok=True)
    path = pl.cards / f"{args.tag}.json"
    path.write_text(json.dumps(sc, indent=1) + "\n")
    o = sc["overall"]
    print(f"[score] {path if args.out else path.relative_to(BENCH)}: {o['pass']}/{o['graded']} pass "
          f"(mechanical {sc['by_tier']['mechanical']}, rubric {sc['by_tier']['rubric']})")
    if len(sc["retrieval_images"]) > 1:
        print(f"[score] WARNING: munin-retrieval changed mid-run {sc['retrieval_images']}; "
              "rerun under a new tag before comparing")
    if sc["infra_errors"]:
        print(f"[score] {len(sc['infra_errors'])} cases hit a stack outage and are ungraded; "
              "`run` again with the same tag to retry them")
    return 0


def mcnemar_p(b: int, c: int) -> float:
    """Exact two-sided McNemar (binomial on discordant pairs)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def _means(cards: list[dict]):
    """Per-case pass rate and per-(case, criterion) met rate over replicates."""
    case_runs: dict[str, list] = {}
    crit_runs: dict[tuple, list] = {}
    tier: dict[str, str] = {}
    for sc in cards:
        for x in sc["cases"]:
            if x["pass"] is None:
                continue
            case_runs.setdefault(x["id"], []).append(bool(x["pass"]))
            tier[x["id"]] = x["tier"]
            for k, v in enumerate(x.get("criteria") or []):
                crit_runs.setdefault((x["id"], k), []).append(bool(v))
    mean = lambda d: {k: sum(v) / len(v) for k, v in d.items()}
    return mean(case_runs), mean(crit_runs), tier


def compare(a, b) -> dict:
    """a, b: one scorecard each, or lists of replicate scorecards per arm.

    A case is fixed when its pass rate over the replicates rises, regressed when
    it falls; the p value is an exact two-sided sign test over those (McNemar
    when each arm has one run). The same test runs over rubric points.

    These case-level p values treat cases and runs as independent and are far
    too optimistic: whole runs drift together (an A/A of identical code gave
    sign p=0.005). Decide on ``run_level`` (added by ``cmd_compare``), which
    judges the difference against same-code noise from noise_reference.json.
    """
    A_cards = a if isinstance(a, list) else [a]
    B_cards = b if isinstance(b, list) else [b]
    A, Ac, tier = _means(A_cards)
    B, Bc, _ = _means(B_cards)
    common = sorted(set(A) & set(B))

    def block(ids):
        fixed = [i for i in ids if B[i] > A[i]]
        regressed = [i for i in ids if B[i] < A[i]]
        return {"n": len(ids), "a_pass": round(sum(A[i] for i in ids), 2),
                "b_pass": round(sum(B[i] for i in ids), 2), "fixed": fixed, "regressed": regressed,
                "mcnemar_p": round(mcnemar_p(len(fixed), len(regressed)), 4)}

    ck = sorted(set(Ac) & set(Bc))
    up = sum(Bc[k] > Ac[k] for k in ck)
    down = sum(Bc[k] < Ac[k] for k in ck)
    first = lambda cards, k: [sc.get(k) for sc in cards][0]
    changed = {k: (first(A_cards, k), first(B_cards, k)) for k in ("harness", "model")
               if first(A_cards, k) != first(B_cards, k)}
    return {"a": [sc["tag"] for sc in A_cards], "b": [sc["tag"] for sc in B_cards],
            "replicates": [len(A_cards), len(B_cards)], "changed": changed, "all": block(common),
            "by_tier": {t: block([i for i in common if tier[i] == t])
                        for t in ("mechanical", "rubric")},
            "criteria": {"n": len(ck), "a_met": round(sum(Ac[k] for k in ck), 2),
                         "b_met": round(sum(Bc[k] for k in ck), 2), "up": up, "down": down,
                         "sign_p": round(mcnemar_p(up, down), 4)}}


# Same-code runs: lists of sets, each set a list of groups (one group = the
# replicate tags of one arm), all groups in a set run on identical code. Their
# spread is the noise a code change has to beat (see run_totals / noise_model).
NOISE_REFERENCE = SCORECARDS / "noise_reference.json"
_RUN_METRICS = ("pass", "mechanical", "rubric", "criteria")


def run_totals(sc: dict) -> dict:
    """One replicate's totals: passes (all, per tier) and rubric criteria met."""
    graded = [x for x in sc["cases"] if x["pass"] is not None]
    return {"pass": sum(bool(x["pass"]) for x in graded),
            "mechanical": sum(bool(x["pass"]) for x in graded if x["tier"] == "mechanical"),
            "rubric": sum(bool(x["pass"]) for x in graded if x["tier"] == "rubric"),
            "criteria": sum(sum(map(bool, x.get("criteria") or [])) for x in graded)}


def _var(xs: list[float]) -> float:
    m = sum(xs) / len(xs)
    return sum((x - m) ** 2 for x in xs) / (len(xs) - 1)


def noise_model(sets: list[list[list[dict]]]) -> dict:
    """Run-level noise from same-code runs, per metric.

    A group's mean is code effect + batch effect + replicate noise / n. The
    within-group variance (``within``) is replicate noise; the variance of
    group means in a set, less ``within / n``, is the batch variance
    (``between``): runs launched together drift together (the 2026-12-02 A/A
    put identical code 4.3 passes apart). Both pooled over sets."""
    out = {}
    for m in _RUN_METRICS:
        w_ss = w_df = b_ss = b_df = 0.0
        sizes = []
        for groups in sets:
            means = []
            for g in groups:
                xs = [run_totals(sc)[m] for sc in g]
                if len(xs) > 1:
                    w_ss += _var(xs) * (len(xs) - 1)
                    w_df += len(xs) - 1
                means.append(sum(xs) / len(xs))
                sizes.append(len(xs))
            if len(means) > 1:
                b_ss += _var(means) * (len(means) - 1)
                b_df += len(means) - 1
        within = w_ss / w_df if w_df else 0.0
        n_bar = sum(sizes) / len(sizes) if sizes else 1
        between = max(0.0, (b_ss / b_df if b_df else 0.0) - within / n_bar)
        out[m] = {"within": round(within, 3), "between": round(between, 3),
                  "df_within": int(w_df), "df_between": int(b_df)}
    return out


def run_level(A_cards: list[dict], B_cards: list[dict], noise: dict | None) -> dict:
    """Difference of arm means per metric, against the same-code noise.

    se = sqrt(2 between + within/na + within/nb); ``within_noise`` when
    |diff| < 2 se. Without a noise reference only the arms' own replicate
    spread is used, which understates the noise (no batch term)."""
    ta = [run_totals(sc) for sc in A_cards]
    tb = [run_totals(sc) for sc in B_cards]
    na, nb = len(ta), len(tb)
    res = {"a_runs": ta, "b_runs": tb}
    for m in _RUN_METRICS:
        xa, xb = [t[m] for t in ta], [t[m] for t in tb]
        diff = sum(xb) / nb - sum(xa) / na
        if noise:
            w, bt, basis = noise[m]["within"], noise[m]["between"], "reference"
        else:
            pooled = [v for v in ([_var(xa)] if na > 1 else []) + ([_var(xb)] if nb > 1 else [])]
            w, bt, basis = (sum(pooled) / len(pooled) if pooled else 0.0), 0.0, "own replicates (no batch term)"
        se = math.sqrt(2 * bt + w / na + w / nb)
        res[m] = {"a": round(sum(xa) / na, 2), "b": round(sum(xb) / nb, 2), "diff": round(diff, 2),
                  "se": round(se, 2), "z": round(diff / se, 2) if se else None,
                  "verdict": ("within noise" if abs(diff) < 2 * se or diff == 0
                              else ("b better" if diff > 0 else "b worse")),
                  "basis": basis}
    return res


def load_noise(path: Path = NOISE_REFERENCE) -> dict | None:
    """The noise model from the reference file, or None when it is missing."""
    if not path.exists():
        return None
    ref = json.loads(path.read_text())
    sets = [[[json.loads((SCORECARDS / f"{t}.json").read_text()) for t in g] for g in st["groups"]]
            for st in ref["sets"]]
    return noise_model(sets)


def cmd_compare(args) -> int:
    load = lambda arg: [json.loads(Path(x).read_text()) for x in arg.split(",")]
    if len({json.dumps(judge_of(sc), sort_keys=True) for sc in load(args.a) + load(args.b)}) > 1:
        print("[compare] these scorecards come from different judges and cannot be compared", file=sys.stderr)
        return 1
    if not (args.no_noise or args.noise) and any(
            judge_of(sc) != FIRST_JUDGE or any(not x["id"].startswith(("uf-", "gr-")) for x in sc["cases"])
            for sc in load(args.a) + load(args.b)):
        print("[compare] the noise reference holds only for Munin's own cases and the default judge; "
              "give --no-noise or your own --noise file", file=sys.stderr)
        return 1
    res = compare(load(args.a), load(args.b))
    noise = None if args.no_noise else load_noise(Path(args.noise) if args.noise else NOISE_REFERENCE)
    res["run_level"] = run_level(load(args.a), load(args.b), noise)
    print(json.dumps(res, indent=1))
    return 0


def cmd_recheck(args) -> int:
    """Re-run the mechanical checks on stored answers (after a checker fix), no replay."""
    pl = places(args)
    rec_path = pl.runs / args.tag / "records.jsonl"
    recs = _jsonl(rec_path)
    cases = {c.id: c for c in pl.cases(list(recs))}
    flips = []
    for i, r in recs.items():
        if i not in cases or infra_error(r):
            continue
        old = r["mech_pass"]
        r["checks"] = run_checks(cases[i].checks, r)
        r["mech_pass"] = all(c["pass"] for c in r["checks"])
        if r["mech_pass"] != old:
            flips.append(f"{i} {'FAIL->PASS' if r['mech_pass'] else 'PASS->FAIL'}")
    tmp = rec_path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs.values()))
    tmp.replace(rec_path)
    print(f"[recheck] {len(recs)} records, {len(flips)} changed" + "".join(f"\n  {f}" for f in flips))
    return 0


def cmd_validate(args) -> int:
    cases = places(args).cases()
    by = {}
    for c in cases:
        by.setdefault((c.tier, c.category), 0)
        by[(c.tier, c.category)] += 1
    print(f"[validate] {len(cases)} cases OK")
    for k, v in sorted(by.items()):
        print(f"  {k[0]:10} {k[1]:26} {v}")
    return 0


def _judge_url(s: str) -> str:
    """The messages leave the value out: it could hold a password."""
    try:
        u = urlsplit(s)
        ok = u.scheme in ("http", "https") and u.hostname
    except ValueError:
        ok = False
    if not ok:
        raise argparse.ArgumentTypeError("needs http://host or https://host")
    if "@" in u.netloc or u.query or u.fragment:
        raise argparse.ArgumentTypeError("must not hold a user, a password or a query; "
                                         "the key goes into MUNIN_JUDGE_API_KEY")
    return s.rstrip("/").removesuffix("/v1")


def _id_prefix(s: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", s):
        raise argparse.ArgumentTypeError("letters and digits only, without the dash")
    if s.lower() in ("uf", "gr"):   # the same id would name two cases in scorecards and `compare`
        raise argparse.ArgumentTypeError("uf and gr belong to Munin's own cases")
    return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="munin_bench.userfail.run")
    own = argparse.ArgumentParser(add_help=False)
    g = own.add_argument_group("your own cases")
    g.add_argument("--cases", type=Path, help="folder with cases/ and files/, instead of the private store")
    g.add_argument("--id-prefix", type=_id_prefix, help="what every case id in --cases starts with (required with it)")
    g.add_argument("--checks", type=Path, help="Python file that registers more checks and categories; it is run")
    g.add_argument("--out", type=Path, help="folder for answers, verdicts and scorecards (required with --cases)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate", parents=[own])
    r = sub.add_parser("run", parents=[own])
    r.add_argument("--tag", required=True)
    r.add_argument("--ids", type=lambda s: s.split(","), default=None)
    r.add_argument("--workers", type=int, default=2)
    r.add_argument("--base", default=os.environ.get("MUNIN_RETRIEVAL_URL", "http://127.0.0.1:8080"))
    r.add_argument("--keep", action="store_true", help="keep the eval chats (debugging)")
    r.add_argument("--container", default="munin-retrieval",
                   help="container behind --base, for the image stamp (a test arm)")
    r.add_argument("--wait-url", default=None,
                   help="wait before each case until this URL answers 200 (the backbone)")
    r.add_argument("--always-on", action="store_true",
                   help="the model server behind --base has no nightly stop (an instance on "
                        "another node): run through the night and keep those cases")
    r.add_argument("--quiet", default="01:30-06:00",
                   help="local HH:MM-HH:MM in which no case starts ('none' to disable)")
    r.add_argument("--no-egress", action="store_true",
                   help="force egress off for every case (no paid Brave or other web calls)")
    j = sub.add_parser("judge", parents=[own])
    j.add_argument("--tag", required=True)
    j.add_argument("--batch", help="collect this already submitted batch id instead of creating one")
    j.add_argument("--judge-url", type=_judge_url,
                   help="OpenAI-compatible server that grades instead of Claude (key: MUNIN_JUDGE_API_KEY)")
    j.add_argument("--judge-model", help="model name at --judge-url; it is written into the scorecard")
    rc = sub.add_parser("recheck", parents=[own])
    rc.add_argument("--tag", required=True)
    s = sub.add_parser("score", parents=[own])
    s.add_argument("--tag", required=True)
    c = sub.add_parser("compare")
    c.add_argument("a", help="scorecard, or comma-separated replicate scorecards")
    c.add_argument("b", help="scorecard, or comma-separated replicate scorecards")
    c.add_argument("--noise", help="noise reference JSON (default scorecards/userfail/noise_reference.json)")
    c.add_argument("--no-noise", action="store_true", help="judge run_level on the arms' own replicates only")
    args = ap.parse_args(argv)
    if args.cmd != "compare":
        if args.cases and not (args.cases / "cases").is_dir():
            ap.error("--cases: the folder has no cases/ in it")
        if bool(args.id_prefix) != bool(args.cases):
            ap.error("--cases and --id-prefix go together")
        # Otherwise answers would land in the case folder and the scorecard in Munin's repository.
        if args.cases and not args.out and args.cmd != "validate":
            ap.error("--cases needs --out")
        if args.checks:
            if not args.checks.is_file():
                ap.error("--checks: no such file")
            load_check_file(args.checks)
    if args.cmd == "judge":
        if bool(args.judge_url) != bool(args.judge_model):
            ap.error("--judge-url and --judge-model go together")
        if args.judge_url and args.batch:
            ap.error("--batch is for the default judge")
    return {"validate": cmd_validate, "run": cmd_run, "judge": cmd_judge,
            "recheck": cmd_recheck, "score": cmd_score, "compare": cmd_compare}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
