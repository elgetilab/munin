"""Calibrate stage 2 against hand labels (REVIEW-LOOP-PLAN.md section 4, phase 2 gate).

The gold file comes from the 2026-12 manual review (ids and turn indices, no
text):

    {"complaints": [{"conv": "0edcaae5", "turn": 24, "justified": "yes", "date": "..."}],
     "claims":     [{"conv": "0edcaae5", "turn": 21, "date": "..."}]}

`complaints` are user turns that pushed back on an answer, with whether the
push-back was justified; `claims` are assistant turns that claimed an action
no tool performed.

Measures, for Qwen4 alone and for Qwen4 plus Claude:
- complaint recall: justified gold complaints matched by a finding whose
  complaint_turn is within one turn, or whose failed turn is one to three
  turns before the complaint;
- justified precision: findings that call a complaint justified (yes/partly)
  and match a justified gold complaint, over all such findings inside the
  gold window;
- claim recall: gold claim turns matched by a claimed_action finding within
  one turn.
Gates: recall >= 0.85, precision >= 0.80, claim recall >= 0.90.
"""
from __future__ import annotations

import json
from pathlib import Path

GATES = {"complaint_recall": 0.85, "justified_precision": 0.80, "claim_recall": 0.90}


def _matches_complaint(f: dict, g: dict) -> bool:
    if f["conv"] != g["conv"]:
        return False
    ct = f.get("complaint_turn")
    if ct is not None and abs(ct - g["turn"]) <= 1:
        return True
    return 1 <= g["turn"] - f["turn"] <= 3


def score(findings: list[dict], gold: dict, convs_judged: set[str]) -> dict:
    """Metrics for one set of findings. Gold items in conversations that
    were never judged (no stage-1 signal, so no packet) count as misses:
    the gate is on the whole pipeline."""
    justified_gold = [g for g in gold["complaints"] if g["justified"] in ("yes", "partly")]
    hit = [g for g in justified_gold if any(_matches_complaint(f, g) for f in findings)]
    claimed = [f for f in findings if f.get("justified") in ("yes", "partly")
               and f.get("complaint_turn") is not None]
    good = [f for f in claimed if any(_matches_complaint(f, g) for g in justified_gold)]
    claim_hit = [g for g in gold["claims"]
                 if any(f["conv"] == g["conv"] and f["category"] == "claimed_action"
                        and abs(f["turn"] - g["turn"]) <= 1 for f in findings)]
    # A finding at the claim's turn under another category (the claim filed
    # as an invented citation, say) found the failure but not its kind.
    claim_turn = [g for g in gold["claims"]
                  if any(f["conv"] == g["conv"] and abs(f["turn"] - g["turn"]) <= 1 for f in findings)]
    unseen = [g for g in justified_gold if g["conv"] not in convs_judged]
    return {
        "complaint_recall": round(len(hit) / len(justified_gold), 3) if justified_gold else None,
        "justified_precision": round(len(good) / len(claimed), 3) if claimed else None,
        "claim_recall": round(len(claim_hit) / len(gold["claims"]), 3) if gold["claims"] else None,
        "claim_turn_recall": round(len(claim_turn) / len(gold["claims"]), 3) if gold["claims"] else None,
        "counts": {"justified_gold": len(justified_gold), "matched": len(hit),
                   "findings_calling_justified": len(claimed), "of_those_in_gold": len(good),
                   "claims_gold": len(gold["claims"]), "claims_matched": len(claim_hit),
                   "gold_in_conversations_without_packet": len(unseen)},
        "missed": [f"{g['conv']}:{g['turn']}" for g in justified_gold if g not in hit],
        # Findings calling a complaint justified that the gold does not have:
        # read these before trusting the precision, the gold can be incomplete.
        "justified_not_in_gold": [f"{f['conv']}:{f['turn']}->{f['complaint_turn']}" for f in claimed if f not in good],
        "claims_missed": [f"{g['conv']}:{g['turn']}" for g in gold["claims"] if g not in claim_hit],
    }


def gates(metrics: dict) -> dict:
    return {k: (metrics.get(k) is not None and metrics[k] >= v) for k, v in GATES.items()}


def in_window(findings: list[dict], packets: dict, start: str, end: str) -> list[dict]:
    """Only findings whose failed turn lies inside the gold window."""
    out = []
    for f in findings:
        p = packets.get(f["conv"])
        at = next((t["at"] for t in (p or {}).get("turns", []) if t["i"] == f["turn"]), None)
        if at and start <= at[:19] < end:
            out.append(f)
    return out


def load_gold(path: Path) -> dict:
    return json.loads(Path(path).read_text())


def decision_scores(out: Path, start: str, end: str) -> dict:
    """The judges against the operator's own decisions (plan 10d item 8):
    per judge, its findings kept (test case, fix) and called wrong, over the
    weeks start..end. Known / won't fix counts for neither."""
    from . import decisions
    judges: dict[str, dict] = {}
    for wdir in decisions.week_dirs(out):
        if not (start <= wdir.name <= end):
            continue
        rows = decisions.week_rows(wdir)
        for fid, d in decisions.latest(decisions.read_jsonl(wdir / "decisions.jsonl")).items():
            row = rows.get(fid)
            if not row or d.get("action") not in ("case", "fix", "wrong"):
                continue
            for j in row.get("judges") or []:
                s = judges.setdefault(j, {"kept": 0, "wrong": 0})
                s["wrong" if d["action"] == "wrong" else "kept"] += 1
    for s in judges.values():
        n = s["kept"] + s["wrong"]
        s["kept_rate"] = round(s["kept"] / n, 3) if n else None
    return judges
