"""Stage 3 of the weekly review: the report and the regression check
(REVIEW-LOOP-PLAN.md section 5). No user text appears here: findings are
pointers (conversation prefix, pseudonym, turn, signal kind)."""
from __future__ import annotations

from typing import Optional

# Real-user rates from the 2026-12 manual review (docs/chat-review-2026-12/,
# window 2026-10-16..12-14; latency on Qwen4 TP=2). Latency there came from
# the gateway; here it is the stored user-to-reply gap, so read it as a guide.
BASELINE = {
    "marker_rate": 0.009,
    "orphan_rate": 0.007,
    "tool_fail_rate": 0.102,
    "latency_p50_s": 8.5,
    "latency_p90_s": 43.0,
}

# Regression alarm (tuned 2026-12-14 on the 29 backfilled weeks W22-W50:
# week-over-week fired in 14 of them; these rules fire in 7, each a clearly bad
# week). A week is compared with the median of the previous 4 weeks that had
# at least MIN_HISTORY_REPLIES replies, and only alarms with MIN_REPLIES itself.
MIN_REPLIES = 50
MIN_HISTORY_REPLIES = 20
HISTORY_WEEKS = 4

# Signal weights for ranking packets in the report and the e-mail.
WEIGHT = {
    "report": 5, "claimed_update": 4, "claimed_read": 3, "abandoned": 3, "no_output": 3,
    "stream_error": 3, "empty_reply": 3, "invented_author": 2, "phantom_artifact_url": 2,
    "phantom_paper_url": 2, "complaint_candidate": 2, "context_full": 2, "wrong_language": 1,
    "cjk_leak": 1, "tool_failure": 1, "orphan": 1,
}


def _median(values: list) -> Optional[float]:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2


def regressions(cur: dict, history: list[dict]) -> list[str]:
    """Alarms on the real-user stratum against the median of recent weeks
    (oldest first in ``history``). Admin is test traffic and never alarms
    (plan Q7). Thresholds need both a relative jump and an absolute floor, so
    a small week's swing does not page anyone."""
    if cur.get("replies", 0) < MIN_REPLIES:
        return []
    hist = [h for h in history if (h or {}).get("replies", 0) >= MIN_HISTORY_REPLIES][-HISTORY_WEEKS:]
    if len(hist) < 2:
        return []
    med = lambda key: _median([h.get(key) for h in hist])  # noqa: E731
    out = []
    tf, tf_m = cur.get("tool_fail_rate"), med("tool_fail_rate")
    if tf is not None and tf_m is not None and tf - tf_m >= 0.07 and cur.get("tool_failures", 0) >= 15:
        out.append(f"tool failure rate {tf:.1%} (4-week median {tf_m:.1%})")
    markers = sum((cur.get("marker_counts") or {}).values())
    mr, mr_m = cur.get("marker_rate") or 0, med("marker_rate") or 0
    if markers >= 5 and mr >= 0.04 and mr >= 2 * mr_m:
        out.append(f"error markers on {mr:.1%} of replies, {markers} (4-week median {mr_m:.1%})")
    p90, p90_m = cur.get("latency_p90_s"), med("latency_p90_s")
    if p90 and p90_m and p90 >= 180 and p90 >= 2 * p90_m:
        out.append(f"p90 turn time {p90:.0f} s (4-week median {p90_m:.0f} s)")
    c, c_m = cur.get("claimed_action_notes", 0), med("claimed_action_notes") or 0
    if c >= 3 and c >= 2 * max(c_m, 1):
        out.append(f"claimed-action notes {c} (4-week median {c_m:g})")
    k, k_m = cur.get("cjk_leaks", 0), med("cjk_leaks") or 0
    if k >= 5 and k >= 3 * max(k_m, 1):
        out.append(f"replies with stray CJK characters {k} (4-week median {k_m:g})")
    return out


def _fmt(v, kind=""):
    if v is None:
        return "n/a"
    if kind == "%":
        return f"{v:.1%}"
    if kind == "s":
        return f"{v:.1f} s"
    return str(v)


ROWS = [
    ("Users", "users", ""), ("Conversations", "conversations", ""),
    ("New conversations", "new_conversations", ""), ("User turns", "user_turns", ""),
    ("Replies", "replies", ""), ("Error markers, share of replies", "marker_rate", "%"),
    ("Empty replies", "empty_replies", ""), ("Unanswered user turns", "orphan_turns", ""),
    ("Turn time p50", "latency_p50_s", "s"), ("Turn time p90", "latency_p90_s", "s"),
    ("Turns over 5 min", "turns_over_5min", ""), ("Tool calls", "tool_calls", ""),
    ("Tool failure rate", "tool_fail_rate", "%"), ("Claimed-action notes", "claimed_action_notes", ""),
    ("Stray CJK characters", "cjk_leaks", ""), ("German turn, English reply", "wrong_language", ""),
    ("Complaint candidates", "complaint_candidates", ""), ("Report-button filings", "reports", ""),
    ("Abandoned right after a failure", "abandoned_after_failure", ""),
]


def rank(packets: list[dict]) -> list[dict]:
    return sorted(packets, key=lambda p: sum(WEIGHT.get(s["kind"], 1) for s in p["signals"]), reverse=True)


def score(p: dict) -> int:
    return sum(WEIGHT.get(s["kind"], 1) for s in p["signals"])


def pointers(packets: list[dict]) -> list[dict]:
    """The ranked list for metrics.json and the dashboard: a conversation-id
    prefix, the pseudonym and signal counts. No text."""
    out = []
    for p in rank(packets):
        kinds: dict[str, int] = {}
        for s in p["signals"]:
            kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
        out.append({"conv": p["conv"][:8], "user": p["user"], "stratum": p["stratum"],
                    "signals": kinds, "score": score(p)})
    return out


def dashboard_url(week_label: str) -> str:
    """Where the e-mail links to: the admin dashboard's Review tab."""
    import os
    base = os.environ.get("REVIEW_DASHBOARD_URL", "https://chat.muninai.org/?admin=review&week={week}")
    return base.replace("{week}", week_label)


SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def failures(findings: list[dict]) -> list[dict]:
    """One row per failed turn: the findings of both judges on the same
    conversation and turn (within one turn) merged, Claude's wording first.
    `judges` says who found it; `agreed` is None when only one judge looked."""
    rows: list[dict] = []
    for f in sorted(findings, key=lambda f: (f["judge"] != "claude", f["conv"], f["turn"])):
        same = next((r for r in rows if r["conv"] == f["conv"] and abs(r["turn"] - f["turn"]) <= 1), None)
        if same:
            if f["judge"] not in same["judges"]:
                same["judges"].append(f["judge"])
            continue
        rows.append({k: f.get(k) for k in ("conv", "user", "turn", "category", "severity", "confidence",
                                           "complaint_turn", "justified", "summary", "expected",
                                           "status", "status_ref", "second_judge")}
                    | {"id": f"{f['conv']}:{f['turn']}", "judges": [f["judge"]]})
    for r in rows:
        r["agreed"] = (len(r["judges"]) == 2) if r["second_judge"] else None
    rows.sort(key=lambda r: (SEVERITY_ORDER.get(r["severity"], 3), -(r["confidence"] or 0)))
    return rows


def triage_summary(summary: dict, findings: list[dict]) -> dict:
    """What metrics.json (and so the dashboard) gets from stage 2: counts and
    the merged failures. Paraphrases only."""
    rows = failures(findings)
    by_cat: dict[str, int] = {}
    by_sev: dict[str, int] = {}
    for r in rows:
        by_cat[r["category"]] = by_cat.get(r["category"], 0) + 1
        by_sev[r["severity"]] = by_sev.get(r["severity"], 0) + 1
    both = [r for r in rows if r["second_judge"]]
    return {
        "packets": summary.get("packets", 0), "skipped": summary.get("skipped"),
        "qwen_model": summary.get("qwen_model"), "qwen_judged": summary.get("qwen_judged", 0),
        "claude_judged": summary.get("claude_judged", 0), "claude_available": summary.get("claude_available"),
        "claude_cost_usd": summary.get("claude_cost_usd", 0),
        "failures": len(rows), "by_category": by_cat, "by_severity": by_sev,
        "justified_complaints": sum(1 for r in rows if r["justified"] in ("yes", "partly")),
        "judge_agreement": (round(sum(1 for r in both if r["agreed"]) / len(both), 2) if both else None),
        "rows": rows,
    }


def _signal_summary(p: dict) -> str:
    kinds = {}
    for s in p["signals"]:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    return ", ".join(f"{k} x{n}" if n > 1 else k for k, n in sorted(kinds.items(), key=lambda kv: -WEIGHT.get(kv[0], 1)))


def render(week, cur: dict, prev: Optional[dict], admin: dict, harness: dict, packets: list[dict],
           alarms: list[str], findings: Optional[list[dict]] = None) -> str:
    end = week.end.date().fromordinal(week.end.date().toordinal() - 1)
    lines = [f"# Munin weekly review {week.label}",
             "",
             f"{week.start.date()} to {end} (Europe/Berlin). Browser chats only; temporary chats "
             "are never stored and API-key traffic is out of scope. Stage 1: counted, not judged. "
             "Complaint candidates are regex hits that stage 2 will judge.",
             ""]
    lines += ["## Regressions", ""]
    lines += [f"- {a}" for a in alarms] or ["- none" + ("" if prev else " (needs two earlier weeks to compare)")]
    lines += ["", "## Real users", "", "| Metric | This week | Last week | 2026-12 baseline |",
              "|---|---|---|---|"]
    for label, key, kind in ROWS:
        lines.append(f"| {label} | {_fmt(cur.get(key), kind)} | "
                     f"{_fmt((prev or {}).get(key), kind)} | {_fmt(BASELINE.get(key), kind) if key in BASELINE else ''} |")
    if cur.get("marker_counts"):
        lines += ["", "Error markers: " + ", ".join(f"{k} {v}" for k, v in cur["marker_counts"].items())]
    if cur.get("complaint_kinds"):
        lines += ["Complaint candidates by kind: " + ", ".join(f"{k} {v}" for k, v in cur["complaint_kinds"].items())]
    if cur.get("audits"):
        lines += ["Audit annotations: " + ", ".join(f"{k} {v}" for k, v in cur["audits"].items())]

    tools = [(n, t) for n, t in cur.get("tools", {}).items() if t["failed"]]
    lines += ["", "## Tools", ""]
    if tools:
        lines += ["| Tool | Calls | Failed | Rate |", "|---|---|---|---|"]
        for n, t in sorted(tools, key=lambda kv: -kv[1]["failed"])[:12]:
            lines.append(f"| {n} | {t['calls']} | {t['failed']} | {t['rate']:.0%} |")
        lines += ["", "Failure classes: " + ", ".join(f"{k} {v}" for k, v in cur["failure_classes"].items())]
    else:
        lines.append(f"{cur.get('tool_calls', 0)} calls, none failed.")

    ranked = rank([p for p in packets if p["stratum"] == "real"])
    lines += ["", f"## Conversations to look at ({len(ranked)})", "",
              "Ranked by signal weight. Packets with the full turns are next to this report "
              "(cluster only).", ""]
    for p in ranked:
        lines.append(f"- `{p['conv'][:8]}` {p['user']}: {_signal_summary(p)}")

    rows = failures(findings or [])
    lines += ["", f"## Judged failures ({len(rows)})", ""]
    if findings is None:
        lines.append("Not judged this week (stage 2 off or vLLM unreachable).")
    elif not rows:
        lines.append("The judges found no failures in the flagged conversations.")
    else:
        lines += ["Qwen4 judged every flagged real-user conversation; Claude judged again where Qwen4 "
                  "was unsure, rated a failure high, or found nothing despite a hard signal, plus a 10% "
                  "sample. Paraphrases, never quotes.", ""]
        for r in rows:
            who = " + ".join(r["judges"]) + ("" if r["agreed"] is None else
                                               (", both agree" if r["agreed"] else ", judges differ"))
            just = "" if r["justified"] == "no_complaint" else f", user complaint justified: {r['justified']}"
            lines.append(f"- **{r['severity']}** {r['category']} `{r['conv']}` {r['user']} turn {r['turn']} "
                         f"({who}{just}, {r['status']}): {r['summary']}")

    adm_packets = [p for p in packets if p["stratum"] == "admin"]
    lines += ["", "## Admin accounts (test traffic, data quality unknown)", "",
              "Not in the headline and never alarms. Packets only for hard signals.", "",
              f"Conversations {admin.get('conversations', 0)}, user turns {admin.get('user_turns', 0)}, "
              f"replies {admin.get('replies', 0)}, error markers {sum(admin.get('marker_counts', {}).values())}, "
              f"tool failure rate {_fmt(admin.get('tool_fail_rate'), '%')}, "
              f"claimed-action notes {admin.get('claimed_action_notes', 0)}."]
    for p in rank(adm_packets):
        lines.append(f"- `{p['conv'][:8]}` {p['user']}: {_signal_summary(p)}")
    lines += ["", "## Excluded", "",
              f"Harness and eval accounts: {harness.get('conversations', 0)} conversations.", "",
              f"Left out, with text of a shared document or for our own model only: {harness.get('with_shared_text', 0)} conversations.", ""]
    return "\n".join(lines)


def summary(week, cur: dict, alarms: list[str], packets: list[dict], report_path: str,
            findings: Optional[list[dict]] = None, undecided_before: Optional[tuple] = None) -> str:
    """Plain-text e-mail body. ``undecided_before`` is (week label, count)
    for the previous week's failures still waiting for a decision."""
    top = rank([p for p in packets if p["stratum"] == "real"])[:5]
    out = [f"Munin weekly review {week.label}", "",
           f"Full report with charts (admin login): {dashboard_url(week.label)}", "",
           f"Real users: {cur['users']} users, {cur['conversations']} conversations, "
           f"{cur['user_turns']} user turns.",
           f"Error markers {_fmt(cur['marker_rate'], '%')} of replies, tool failures "
           f"{_fmt(cur['tool_fail_rate'], '%')}, turn time p50 {_fmt(cur['latency_p50_s'], 's')} / "
           f"p90 {_fmt(cur['latency_p90_s'], 's')}.",
           f"Claimed-action notes {cur['claimed_action_notes']}, complaint candidates "
           f"{cur['complaint_candidates']}, reports {cur['reports']}.", ""]
    out += ["Regressions:"] + ([f"  - {a}" for a in alarms] or ["  none"]) + [""]
    if undecided_before and undecided_before[1]:
        out += [f"{undecided_before[1]} judged failure(s) from {undecided_before[0]} still await a decision "
                f"in the Review tab.", ""]
    if top:
        out += ["Top conversations:"] + [f"  - {p['conv'][:8]} {p['user']}: {_signal_summary(p)}" for p in top] + [""]
    rows = failures(findings or [])
    if rows:
        out += [f"Judged failures: {len(rows)} ("
                + ", ".join(f"{n} {s}" for s, n in sorted(
                    {r['severity']: sum(1 for x in rows if x['severity'] == r['severity']) for r in rows}.items(),
                    key=lambda kv: SEVERITY_ORDER.get(kv[0], 3))) + "). Worst:"]
        out += [f"  - {r['severity']} {r['category']} {r['conv']} {r['user']}: {r['summary']}" for r in rows[:5]]
        out += [""]
    out += [f"Report file and packets (on hugin): {report_path}"]
    return "\n".join(out)
