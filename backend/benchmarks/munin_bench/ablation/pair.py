"""Paired LitQA2 comparison of two agentic arms over replicates (Phase 3.4).

    python -m munin_bench.ablation.pair A_r1,A_r2 B_r1,B_r2 [--out pair.json]

Each argument is a comma-separated list of ablation tags (ablation_runs/<tag>/
agentic.json), one per replicate of that arm. The primary measure is the
per-question accuracy averaged over each arm's replicates, compared with a
paired bootstrap over questions (B minus A). McNemar within each replicate
pair (r1 against r1, ...), abstain rate, precision of attempted answers and
deadline hits are secondary. A sensitivity analysis drops every question on
which either arm hit the deadline in any replicate, so a slower arm is not
scored down for a harness limit.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from typing import Optional

from ..metrics.bootstrap import paired_bootstrap
from . import runs_dir


def load_arm(tags: list[str]) -> list[dict]:
    """One {qid: row} map per replicate tag."""
    out = []
    for t in tags:
        path = os.path.join(runs_dir(t), "agentic.json")
        out.append({r["qid"]: r for r in json.load(open(path))["per_q"]})
    return out


def mcnemar_p(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def _correct(row: Optional[dict]) -> float:
    return 1.0 if row and row.get("verdict") == "correct" else 0.0


def arm_stats(reps: list[dict], qids: list[str]) -> dict:
    rows = [r[q] for r in reps for q in qids if q in r]
    n = len(rows) or 1
    attempted = [x for x in rows if x.get("verdict") in ("correct", "incorrect")]
    return {
        "replicates": len(reps),
        "accuracy": round(sum(_correct(x) for x in rows) / n, 4),
        "abstain_rate": round(sum(x.get("verdict") == "abstain" for x in rows) / n, 4),
        "unparseable_rate": round(sum(x.get("verdict") == "unparseable" for x in rows) / n, 4),
        "precision_attempted": round(sum(_correct(x) for x in attempted) / len(attempted), 4)
        if attempted else None,
        "deadline_hits": sum(bool(x.get("deadline_hit")) for x in rows),
        "cancelled": sum(x.get("cancelled") is True for x in rows),
        "orchestrator_fallbacks": sum(((x.get("orchestrator") or {}).get("fallbacks") or 0)
                                      for x in rows),
    }


def _per_question(reps: list[dict], qids: list[str]) -> list[float]:
    return [sum(_correct(r.get(q)) for r in reps) / len(reps) for q in qids]


def compare(a: list[dict], b: list[dict], *, seed: int = 42) -> dict:
    qids = sorted(set.intersection(*(set(r) for r in a + b)))
    if not qids:
        raise ValueError("the arms share no questions")
    out: dict = {"n_questions": len(qids), "a": arm_stats(a, qids), "b": arm_stats(b, qids)}
    pa, pb = _per_question(a, qids), _per_question(b, qids)
    boot = paired_bootstrap(pb, pa, seed=seed)                  # B minus A
    out["primary"] = {"delta_b_minus_a": round(boot["mean_diff"], 4),
                      "ci95": [round(boot["ci_low"], 4), round(boot["ci_high"], 4)],
                      "p": round(boot["p_value_two_sided"], 4)}
    out["mcnemar_by_replicate"] = []
    for i, (ra, rb) in enumerate(zip(a, b), 1):
        b_only = sum(_correct(rb.get(q)) > _correct(ra.get(q)) for q in qids)
        a_only = sum(_correct(ra.get(q)) > _correct(rb.get(q)) for q in qids)
        out["mcnemar_by_replicate"].append({"rep": i, "b_only": b_only, "a_only": a_only,
                                            "p": round(mcnemar_p(b_only, a_only), 4)})
    hit = {q for q in qids if any((r.get(q) or {}).get("deadline_hit") for r in a + b)}
    keep = [q for q in qids if q not in hit]
    if keep and hit:
        s = paired_bootstrap(_per_question(b, keep), _per_question(a, keep), seed=seed)
        out["sensitivity_no_deadline"] = {"n_questions": len(keep), "dropped": len(hit),
                                          "delta_b_minus_a": round(s["mean_diff"], 4),
                                          "ci95": [round(s["ci_low"], 4), round(s["ci_high"], 4)],
                                          "p": round(s["p_value_two_sided"], 4)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("a", help="arm A tags, comma-separated replicates")
    ap.add_argument("b", help="arm B tags, comma-separated replicates")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    res = compare(load_arm(args.a.split(",")), load_arm(args.b.split(",")))
    res["tags"] = {"a": args.a.split(","), "b": args.b.split(",")}
    text = json.dumps(res, indent=1)
    if args.out:
        with open(args.out, "w") as fh:
            fh.write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
