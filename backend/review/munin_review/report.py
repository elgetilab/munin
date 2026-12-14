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

MIN_REPLIES = 20  # below this a week is too small to call a regression

# Signal weights for ranking packets in the report and the e-mail.
WEIGHT = {
    "report": 5, "claimed_update": 4, "claimed_read": 3, "abandoned": 3, "no_output": 3,
    "stream_error": 3, "empty_reply": 3, "invented_author": 2, "phantom_artifact_url": 2,
    "phantom_paper_url": 2, "complaint_candidate": 2, "context_full": 2, "wrong_language": 1,
    "cjk_leak": 1, "tool_failure": 1, "orphan": 1,
}


def regressions(cur: dict, prev: Optional[dict]) -> list[str]:
    """Week-over-week alarms on the real-user stratum (admin is test traffic
    and never alarms, plan Q7)."""
    if not prev or cur.get("replies", 0) < MIN_REPLIES or prev.get("replies", 0) < MIN_REPLIES:
        return []
    out = []
    tf, ptf = cur.get("tool_fail_rate"), prev.get("tool_fail_rate")
    if tf is not None and ptf is not None and tf - ptf >= 0.05 and cur["tool_failures"] >= 5:
        out.append(f"tool failure rate {ptf:.1%} -> {tf:.1%}")
    m, pm = sum(cur["marker_counts"].values()), sum(prev["marker_counts"].values())
    if m >= 3 and cur["marker_rate"] >= 2 * (prev["marker_rate"] or 0) and m > pm:
        out.append(f"error markers {pm} -> {m} ({cur['marker_rate']:.1%} of replies)")
    c, pc = cur["claimed_action_notes"], prev["claimed_action_notes"]
    if c >= 3 and c >= 2 * pc:
        out.append(f"claimed-action notes {pc} -> {c}")
    p90, pp90 = cur.get("latency_p90_s"), prev.get("latency_p90_s")
    if p90 and pp90 and p90 >= 1.5 * pp90 and p90 - pp90 >= 20:
        out.append(f"p90 turn time {pp90:.0f}s -> {p90:.0f}s")
    k, pk = cur["cjk_leaks"], prev["cjk_leaks"]
    if k >= 3 and k >= 2 * max(pk, 1):
        out.append(f"replies with stray CJK characters {pk} -> {k}")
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


def _signal_summary(p: dict) -> str:
    kinds = {}
    for s in p["signals"]:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    return ", ".join(f"{k} x{n}" if n > 1 else k for k, n in sorted(kinds.items(), key=lambda kv: -WEIGHT.get(kv[0], 1)))


def render(week, cur: dict, prev: Optional[dict], admin: dict, harness: dict, packets: list[dict],
           alarms: list[str]) -> str:
    end = week.end.date().fromordinal(week.end.date().toordinal() - 1)
    lines = [f"# Munin weekly review {week.label}",
             "",
             f"{week.start.date()} to {end} (Europe/Berlin). Browser chats only; temporary chats "
             "are never stored and API-key traffic is out of scope. Stage 1: counted, not judged. "
             "Complaint candidates are regex hits that stage 2 will judge.",
             ""]
    lines += ["## Regressions", ""]
    lines += [f"- {a}" for a in alarms] or ["- none" + ("" if prev else " (no previous week to compare)")]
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
              f"Harness and eval accounts: {harness.get('conversations', 0)} conversations.", ""]
    return "\n".join(lines)


def summary(week, cur: dict, alarms: list[str], packets: list[dict], report_path: str) -> str:
    """Plain-text e-mail body."""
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
    if top:
        out += ["Top conversations:"] + [f"  - {p['conv'][:8]} {p['user']}: {_signal_summary(p)}" for p in top] + [""]
    out += [f"Report file and packets (on hugin): {report_path}"]
    return "\n".join(out)
