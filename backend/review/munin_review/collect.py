"""Stage 1 of the weekly review: numbers and packets, no model
(REVIEW-LOOP-PLAN.md section 3).

Reads chats.db read-only. Browser conversations only: API-key traffic never
persists there (plan D3), temporary chats are never stored, and deleted
conversations are gone. Users appear only as pseudonyms outside the packets.
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import os
import re
import sqlite3
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from . import signals

TZ = ZoneInfo("Europe/Berlin")
HARNESS_DOMAINS = ("localhost", "munin.local", "munin.invalid")


# -- window -----------------------------------------------------------------------

@dataclass(frozen=True)
class Week:
    label: str            # 2026-W50
    start: dt.datetime    # Monday 00:00 Europe/Berlin, aware
    end: dt.datetime      # next Monday 00:00

    @classmethod
    def of(cls, label: str) -> "Week":
        year, wk = label.split("-W")
        monday = dt.date.fromisocalendar(int(year), int(wk), 1)
        start = dt.datetime.combine(monday, dt.time(), TZ)
        return cls(label, start, start + dt.timedelta(days=7))

    @classmethod
    def last_complete(cls, now: Optional[dt.datetime] = None) -> "Week":
        now = (now or dt.datetime.now(TZ)).astimezone(TZ)
        year, wk, _ = (now.date() - dt.timedelta(days=7)).isocalendar()
        return cls.of(f"{year}-W{wk:02d}")

    def previous(self) -> "Week":
        year, wk, _ = (self.start.date() - dt.timedelta(days=7)).isocalendar()
        return Week.of(f"{year}-W{wk:02d}")

    def utc_bounds(self) -> tuple[str, str]:
        f = "%Y-%m-%dT%H:%M:%S"
        return (self.start.astimezone(dt.timezone.utc).strftime(f),
                self.end.astimezone(dt.timezone.utc).strftime(f))


# -- who is who ---------------------------------------------------------------------

def stratum(user_key: str, admins: set[str]) -> str:
    """real | admin | harness. Admin accounts run tests, so their data is
    reported apart and is never in the headline (plan Q7)."""
    if user_key in admins:
        return "admin"
    if re.fullmatch(r"u\d+", user_key or ""):
        return "real"
    local, _, domain = (user_key or "").partition("@")
    if domain in HARNESS_DOMAINS or local.startswith(("eval", "probe", "smoke", "harness")):
        return "harness"
    return "real"  # a legacy e-mail key of a real user


class Pseudonyms:
    """Stable U<n> per user across weeks, kept in a root-only file."""

    def __init__(self, path: Path):
        self.path = path
        self.map: dict[str, str] = json.loads(path.read_text()) if path.exists() else {}
        self.dirty = False

    def __call__(self, user_key: str) -> str:
        if user_key not in self.map:
            self.map[user_key] = f"U{len(self.map) + 1}"
            self.dirty = True
        return self.map[user_key]

    def save(self) -> None:
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.map, indent=0, sort_keys=True))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)
        self.dirty = False


# -- collection ---------------------------------------------------------------------

def _ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _q(values: list[float], p: float) -> Optional[float]:
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * p
    f = int(k)
    c = min(f + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)


@dataclass
class Stratum:
    users: set = field(default_factory=set)
    conversations: set = field(default_factory=set)
    new_conversations: int = 0
    user_turns: int = 0
    replies: int = 0
    markers: Counter = field(default_factory=Counter)
    empty_replies: int = 0
    orphans: int = 0
    latencies: list = field(default_factory=list)
    tool_turns: int = 0
    calls_per_tool_turn: list = field(default_factory=list)
    tool_calls: Counter = field(default_factory=Counter)
    tool_failures: Counter = field(default_factory=Counter)
    failure_classes: Counter = field(default_factory=Counter)
    audits: Counter = field(default_factory=Counter)
    claims_detected: int = 0
    cjk_leaks: int = 0
    wrong_language: int = 0
    language_pairs: int = 0
    complaint_turns: int = 0
    complaint_kinds: Counter = field(default_factory=Counter)
    reports: int = 0
    abandoned_after_failure: int = 0

    def metrics(self) -> dict:
        calls = sum(self.tool_calls.values())
        fails = sum(self.tool_failures.values())
        per_tool = {
            name: {"calls": n, "failed": self.tool_failures[name],
                   "rate": round(self.tool_failures[name] / n, 3)}
            for name, n in self.tool_calls.most_common()
        }
        rate = lambda a, b: round(a / b, 4) if b else None  # noqa: E731
        lat = self.latencies
        return {
            "users": len(self.users),
            "conversations": len(self.conversations),
            "new_conversations": self.new_conversations,
            "user_turns": self.user_turns,
            "replies": self.replies,
            "marker_counts": dict(self.markers),
            "marker_rate": rate(sum(self.markers.values()), self.replies),
            "empty_replies": self.empty_replies,
            "orphan_turns": self.orphans,
            "orphan_rate": rate(self.orphans, self.user_turns),
            "latency_p50_s": round(_q(lat, 0.5), 1) if lat else None,
            "latency_p90_s": round(_q(lat, 0.9), 1) if lat else None,
            "turns_over_5min": sum(1 for x in lat if x > 300),
            "tool_calls": calls,
            "tool_failures": fails,
            "tool_fail_rate": rate(fails, calls),
            "calls_per_tool_turn_median": (statistics.median(self.calls_per_tool_turn)
                                           if self.calls_per_tool_turn else None),
            "tools": per_tool,
            "failure_classes": dict(self.failure_classes.most_common()),
            "audits": dict(self.audits),
            "claimed_action_notes": self.audits["claimed_update"] + self.audits["claimed_read"],
            "claims_detected": self.claims_detected,
            "cjk_leaks": self.cjk_leaks,
            "wrong_language": self.wrong_language,
            "language_pairs": self.language_pairs,
            "complaint_candidates": self.complaint_turns,
            "complaint_kinds": dict(self.complaint_kinds),
            "reports": self.reports,
            "abandoned_after_failure": self.abandoned_after_failure,
        }


HARD = {"context_full", "no_output", "stream_error", "empty_reply", "report", "tool_failure",
        "phantom_artifact_url", "phantom_paper_url", "invented_author", "claimed_update", "claimed_read"}


@dataclass
class Collected:
    week: Week
    strata: dict
    packets: list
    harness: dict


def _reports(reported_dir: Path, week: Week) -> dict[str, dict]:
    """conversation_id -> report (reason kept for the packet only)."""
    out = {}
    lo, hi = week.utc_bounds()
    for f in sorted(glob.glob(str(reported_dir / "rpt_*.json"))):
        try:
            d = json.loads(Path(f).read_text())
        except (OSError, ValueError):
            continue
        at = (d.get("reported_at") or "")[:19]
        if lo <= at < hi and d.get("conversation_id"):
            out[d["conversation_id"]] = {"reason": d.get("reason"), "at": d.get("reported_at")}
    return out


def with_shared_text(con: sqlite3.Connection) -> set[str]:
    """Chats with text of a document that somebody shared (retrieval's own_model.py). They stay
    out: the review goes to Claude, and to people it was not shared with. So do chats with a
    request for the installation's own model only (kind own_only). An older database has no
    such table."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'shared_text'").fetchone():
        return set()
    return {r[0] for r in con.execute("SELECT id FROM shared_text WHERE kind IN ('chat', 'own_only')")}


def collect(db_path: Path, week: Week, pseudonyms: Pseudonyms, admins: set[str],
            reported_dir: Optional[Path] = None) -> Collected:
    lo, hi = week.utc_bounds()
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        convs = con.execute(
            """SELECT c.id, c.user_email, c.title, c.persona, c.created_at FROM conversations c
               WHERE EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id
                             AND m.created_at >= ? AND m.created_at < ?)""", (lo, hi)).fetchall()
        protected = with_shared_text(con)
        reports = _reports(reported_dir, week) if reported_dir else {}
        strata = {"real": Stratum(), "admin": Stratum()}
        harness = Counter()
        packets = []
        for cid, user, title, persona, created in convs:
            if cid in protected:
                harness["with_shared_text"] += 1
                continue
            s = stratum(user, admins)
            if s == "harness":
                harness["conversations"] += 1
                continue
            st = strata[s]
            msgs = con.execute(
                """SELECT index_in_conversation, role, content, tool_calls, created_at, attachments
                   FROM messages WHERE conversation_id = ? ORDER BY index_in_conversation""",
                (cid,)).fetchall()
            pk = _conversation(st, cid, msgs, lo, hi, user)
            if lo <= (created or "")[:19] < hi:
                st.new_conversations += 1
            if cid in reports:
                st.reports += 1
                pk.append({"turn": None, "kind": "report"})
            # Admin traffic is test traffic: a packet only on hard signals.
            keep = [p for p in pk if s == "real" or p["kind"] in HARD]
            if keep:
                packets.append(_packet(cid, s, pseudonyms(user), title, persona, created,
                                       reports.get(cid), keep, msgs))
        return Collected(week, strata, packets, dict(harness))
    finally:
        con.close()


def _conversation(st: Stratum, cid: str, msgs: list, lo: str, hi: str, user: str) -> list[dict]:
    """Fold one conversation's in-window turns into the stratum; return its
    signals as [{turn, kind, detail}]."""
    sig: list[dict] = []
    last_user = None
    told: list = []         # calls the user approved and the server ran for the next reply
    in_window = [m for m in msgs if lo <= (m[4] or "")[:19] < hi]
    if not in_window:
        return sig
    st.users.add(user)
    st.conversations.add(cid)
    for pos, (idx, role, content, raw_calls, at, _att) in enumerate(msgs):
        inside = lo <= (at or "")[:19] < hi
        if role == "user" and raw_calls:
            # The outcome of approved actions, written by the server: no user
            # turn, and nothing for the next reply to be compared with.
            last_user, told = None, signals.parse_tool_calls(raw_calls)
            continue
        if role == "user":
            told = []
            last_user = (idx, content or "", at)
            if not inside:
                continue
            st.user_turns += 1
            nxt = msgs[pos + 1] if pos + 1 < len(msgs) else None
            if nxt is not None and nxt[1] == "user":
                st.orphans += 1
                sig.append({"turn": idx, "kind": "orphan"})
            if idx > 0:
                hits = signals.complaint_hits(content or "")
                if hits:
                    st.complaint_turns += 1
                    st.complaint_kinds.update(hits)
                    sig.append({"turn": idx, "kind": "complaint_candidate", "detail": hits})
            continue
        if role != "assistant" or not inside:
            continue
        st.replies += 1
        if last_user is not None:
            gap = (_ts(at) - _ts(last_user[2])).total_seconds()
            if gap >= 0:
                st.latencies.append(gap)
        kinds = signals.markers(content or "")
        st.markers.update(kinds)
        for k in kinds:
            sig.append({"turn": idx, "kind": k})
        if not signals.body_without_markers(content or "") and not kinds:
            st.empty_replies += 1
            sig.append({"turn": idx, "kind": "empty_reply"})
        noted = signals.audits(content or "")
        for a in noted:
            st.audits[a] += 1
            if a != "citecheck_unverified":
                sig.append({"turn": idx, "kind": a})
        calls = signals.parse_tool_calls(raw_calls)
        # The live audit's detector over the stored reply: catches claims made
        # before the audit annotated them (a note already present wins).
        for k in signals.claims(content or "", told + calls):
            st.claims_detected += 1
            if k not in noted:
                sig.append({"turn": idx, "kind": k})
        if calls:
            st.tool_turns += 1
            st.calls_per_tool_turn.append(len(calls))
        failed = []
        for c in calls:
            name = c.get("name") or "?"
            st.tool_calls[name] += 1
            cls = signals.tool_error_class(c)
            if cls:
                st.tool_failures[name] += 1
                st.failure_classes[cls] += 1
                failed.append(f"{name}:{cls}")
        if failed:
            sig.append({"turn": idx, "kind": "tool_failure", "detail": failed})
        if last_user is not None:
            pair_lang = signals.language(last_user[1][:1500]) and signals.language(content or "")
            if pair_lang:
                st.language_pairs += 1
            if signals.cjk_leak(last_user[1], content or ""):
                st.cjk_leaks += 1
                sig.append({"turn": idx, "kind": "cjk_leak"})
            if signals.wrong_language(last_user[1], content or ""):
                st.wrong_language += 1
                sig.append({"turn": idx, "kind": "wrong_language"})
    # Abandoned: the conversation (as stored now) ends on a reply that failed.
    last = msgs[-1]
    if last[1] == "assistant" and lo <= (last[4] or "")[:19] < hi:
        # A failed tool call inside a good answer is not a failed reply.
        bad = {"context_full", "no_output", "stream_error", "empty_reply",
               "claimed_update", "claimed_read"}
        if any(x["turn"] == last[0] and x["kind"] in bad for x in sig):
            st.abandoned_after_failure += 1
            sig.append({"turn": last[0], "kind": "abandoned"})
    return sig


def _packet(cid, s, who, title, persona, created, report, sig, msgs) -> dict:
    """Staging packet format (evals/user-failures/staging/BRIEF.md), plus the
    stage 1 signals. Verbatim text: stays on the cluster."""
    turns = []
    for idx, role, content, raw_calls, at, att in msgs:
        t = {"i": idx, "role": role, "at": at, "text": signals.short(content or "")}
        calls = signals.parse_tool_calls(raw_calls)
        if calls:
            t["tools"] = [{"name": c.get("name"),
                           "args": signals.short(c.get("arguments"), 400),
                           **({"error": signals.short(signals.tool_error(c), 300)} if signals.tool_error(c) else {})}
                          for c in calls]
        if att and att not in ("[]", "null"):
            t["attachments"] = signals.short(att, 600)
        turns.append(t)
    return {"conv": cid, "stratum": s, "user": who, "persona": persona, "created": created,
            "title": title, "reported": report, "signals": sig, "turns": turns}
