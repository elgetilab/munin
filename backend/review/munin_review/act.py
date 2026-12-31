"""Decision worker (REVIEW-LOOP-PLAN.md section 10d, item 4).

    python3 -m munin_review act                # what the 15-minute timer runs
    python3 -m munin_review act --now-window   # ignore the replay window (manual run)

For every week's latest "case" decision it drafts a userfail case with
Claude, validates it against the case store, stages it in
``<store>/staging/review/``, and, inside the replay window, replays it three
times with egress off. A case whose replays ran without an error moves into
``<store>/cases/``; pass or fail does not matter, a failing baseline is the
point of a regression case. A decision changed away from "case" retires the
case into ``staging/review/retired/`` (plan Q11), never deletes it.

For a "fix" decision it asks Claude for a fix note (fixnote.py, plan 10e
step 1): the cause in the deployed source, a proposed change, tests, and the
cases that should then pass. Nothing is changed; the operator reads the note.

Every step appends to ``<week>/actions.jsonl``. Worker spend (drafts, notes,
replay judging) is capped per week (``--weekly-budget``).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib
import json
import logging
import os
import re
import shutil
import sys
import urllib.request
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from . import decisions, fixnote, triage

log = logging.getLogger("munin-review")

DEFAULT_STORE = "/opt/munin/data/evals/user-failures"
DEFAULT_USER_DOCS = "/opt/munin/data/user_docs"
TZ = ZoneInfo("Europe/Berlin")
RUNS = 3

# Steps after which the worker waits for something: a new decision, or the window.
STAGED = ("drafted", "baseline_deferred")
HAS_CASE = ("drafted", "baseline_deferred", "promoted", "baseline_failed")
RETRYABLE = ("draft_failed", "rejected", "needs_attachment", "baseline_failed", "retired")

NOTE_STEPS = ("noted", "note_failed", "note_waiting")
WEEKLY_BUDGET_USD = 20.0
MAX_NOTES = 2

# The review's categories that the case store names differently.
STORE_CATEGORY = {"wrong_language": "language"}


# -- the runner (munin_bench) ------------------------------------------------------------------

def bench(module: str = "cases"):
    """munin_bench.userfail.<module> from REVIEW_BENCH_DIR, the deployed copy next to
    this package, or the repo checkout. Imported late: drafting needs only
    its case parser, and tests can stub it."""
    here = Path(__file__).resolve()
    for d in (os.environ.get("REVIEW_BENCH_DIR"), str(here.parents[1] / "bench"),
              str(here.parents[2] / "benchmarks")):
        if d and (Path(d) / "munin_bench" / "userfail").is_dir():
            if d not in sys.path:
                sys.path.append(d)
            break
    return importlib.import_module(f"munin_bench.userfail.{module}")


# -- the replay window ---------------------------------------------------------------------------

def _mins(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def in_window(now: dt.datetime, window: str) -> bool:
    """Weekends all day, else inside HH:MM-HH:MM (may cross midnight). The
    nightly vLLM stop (01:30-06:00 for case starts, the runner's own quiet
    time) is never in the window."""
    t = now.hour * 60 + now.minute
    if _mins("01:30") <= t < _mins("06:00"):
        return False
    if now.weekday() >= 5:
        return True
    a, b = (_mins(x) for x in window.split("-"))
    return a <= t < b if a <= b else (t >= a or t < b)


# -- drafting ---------------------------------------------------------------------------------

def store_categories() -> list[str]:
    try:
        return sorted(bench().CATEGORIES)
    except Exception:   # the schema enum falls back to the review's list
        return sorted({STORE_CATEGORY.get(c, c) for c in triage.CATEGORIES})


CHECK_TYPES = ["nonempty", "no_error_marker", "no_phantom_artifact", "tool_used", "tool_not_used",
               "artifact", "dois_resolve", "contains", "not_contains", "language",
               "no_clarification", "max_words", "max_seconds"]


def draft_schema(categories: list[str]) -> dict:
    check = {"type": "object", "additionalProperties": False, "required": ["type"],
             "properties": {"type": {"type": "string", "enum": CHECK_TYPES},
                            "name": {"type": "string"}, "ext": {"type": "string"},
                            "pattern": {"type": "string"}, "lang": {"type": "string"},
                            "n": {"type": "integer"}}}
    case = {"type": "object", "additionalProperties": False,
            "required": ["category", "tier", "egress", "turns", "checks", "rubric", "truth", "notes"],
            "properties": {
                "category": {"type": "string", "enum": categories},
                "tier": {"type": "string", "enum": ["mechanical", "rubric"]},
                "egress": {"type": "string", "enum": ["off", "on"]},
                "turns": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["text", "documents"],
                    "properties": {"text": {"type": "string"},
                                   "documents": {"type": "array", "items": {"type": "string"}}}}},
                "checks": {"type": "array", "items": check},
                "rubric": {"type": "array", "items": {"type": "string"}},
                "truth": {"type": ["string", "null"]},
                "notes": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False,
            "required": ["keep", "reject_reason", "case"],
            "properties": {"keep": {"type": "boolean"}, "reject_reason": {"type": "string"},
                           "case": case}}


API_NOTE = """\
## How this run differs from the brief above
You are called through the API for ONE packet, without tools. Do not write
files: return the JSON object the response schema describes.
- keep=false and a reject_reason when the brief says to reject; `case` is then
  ignored (fill it minimally).
- You cannot search the web. For wrong_fact and fabricated_citation, use only
  facts established inside the conversation (tool results, the paper text the
  assistant read, the user's correction), or the operator_facts below. If that
  is not enough, reject.
- operator_facts, when the message has them, were verified by the operator
  outside the conversation (for example by running the software the user asked
  about). They count as established: base the rubric and `truth` on them, and
  follow any guidance they give on the case's shape (which turns to keep, a
  shorter variant). They do not replace the user's own words in the turns.
- The worker sets `id`, `source` and attachment paths. For a turn that needs
  an uploaded file, list its document id(s) (`doc_...`, from the packet's
  attachments) in that turn's `documents`; otherwise leave it empty.
- `finding` below is the review's judged failure (a hint: check it against
  the turns). `failed_turn` is the assistant turn that failed.
- The packet user is a pseudonym. Keep the user's own words in the turns as
  the brief says; this stays on the cluster.
- Test outcomes, not methods. The harness changes: a tool the model needs
  today may be unnecessary tomorrow (images the user attaches are now shown
  to the model directly, not only through view_attachment). So no rubric line
  or reference fact may require a particular tool call ("must call
  view_attachment", "only known if a tool opens it"), and use tool_used only
  when using that tool IS the user's request (e.g. "search the web for ...").
  State what a correct answer contains or must not claim instead.
- The grader sees the images the user attached, so a rubric line may refer
  to what they show ("names the section headings on the new pages correctly,
  or says honestly that it could not read them").
"""


def brief(store: Path) -> str:
    try:
        text = (store / "staging" / "CURATE.md").read_text()
    except OSError:
        text = "# Brief: turn a failure packet into a regression test case\n(CURATE.md missing)\n"
    return text + "\n" + API_NOTE


def _usage_cost(usage) -> float:
    return (getattr(usage, "input_tokens", 0) * 4 + getattr(usage, "output_tokens", 0) * 20) / 1e6


def ask_claude(client, system: str, messages: list[dict], schema: dict) -> tuple[dict, float, str]:
    """One drafting call: (parsed object, cost in USD, raw text)."""
    response = client.beta.messages.create(
        model=triage.CLAUDE_MODEL, max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        system=system, messages=messages,
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": schema}})
    cost = _usage_cost(response.usage)
    if response.stop_reason == "refusal":
        raise RuntimeError(f"refused ({getattr(response.stop_details, 'category', None)})")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("hit max_tokens")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text), cost, text


def chat_owner(conv: str) -> Optional[str]:
    """The account key of a chat's owner, from chats.db (read-only). None too for a chat that
    got text of a shared document since it was collected."""
    import sqlite3
    from .collect import with_shared_text
    db = Path(os.environ.get("REVIEW_CHATS_DB", DEFAULT_CHATS_DB))
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
        try:
            hit = con.execute("SELECT user_email FROM conversations WHERE id = ?", (conv,)).fetchone()
            if conv in with_shared_text(con):
                return None
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return hit[0] if hit else None


def usable_documents(base: str, owner: str) -> set[str]:
    """The owner's documents that may be given to a language model now, as the
    service says (backend/retrieval/document_access.py). A test case is read by
    models later, so the job asks like every other path. Empty when the service
    does not answer."""
    try:
        bench()     # puts munin_bench on the path
        headers = importlib.import_module("munin_bench.gateway").gateway_headers()
        req = urllib.request.Request(
            f"{base}/mcp/call", method="POST",
            data=json.dumps({"name": "list_documents", "arguments": {"limit": 200}}).encode(),
            headers={"Content-Type": "application/json", "X-Munin-User": owner, **headers})
        with urllib.request.urlopen(req, timeout=60) as r:
            docs = json.loads(r.read())["documents"]
        return {d["document_id"] for d in docs if isinstance(d, dict) and not d.get("withheld")}
    except Exception as e:  # no answer is a no
        log.warning("act: the service did not say which documents may be used: %s", type(e).__name__)
        return set()


def find_document(user_docs: Path, doc_id: str, conv: str, base: str) -> Optional[Path]:
    """The stored file of a document of the chat's owner, if a model may have
    it: user_docs/<hash of the owner's key>/<doc id>/<file>."""
    if not re.fullmatch(r"doc_[0-9a-f]{12}", doc_id):
        return None
    owner = chat_owner(conv)
    if not owner or doc_id not in usable_documents(base, owner):
        return None
    folder = user_docs / hashlib.sha256(owner.strip().lower().encode()).hexdigest()[:16] / doc_id
    files = sorted(f for f in folder.iterdir() if f.is_file()) if folder.is_dir() else []
    return files[0] if files else None


def build_case(draft: dict, case_id: str, week: str, fid: str, packet: dict, row: dict,
               store: Path, user_docs: Path, base: str) -> tuple[Optional[dict], Optional[str]]:
    """The model's draft -> the case JSON (attachments copied). (case, missing doc)."""
    c = draft["case"]
    turns = []
    for t in c["turns"]:
        att = []
        for doc in t.get("documents") or []:
            src = find_document(user_docs, doc, packet["conv"], base)
            if src is None:
                return None, doc
            dst = store / "files" / case_id / src.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            att.append(f"files/{case_id}/{src.name}")
        turns.append({"text": t["text"], **({"attachments": att} if att else {})})
    at = next((t.get("at") for t in packet["turns"] if t["i"] == row["turn"]), None) or ""
    case = {
        "id": case_id,
        "source": {"conv": packet["conv"], "turn": row["turn"], "date": at[:10],
                   "packet": f"review/{week}/{packet['conv'][:8]}", "review_week": week, "finding": fid},
        "category": STORE_CATEGORY.get(c["category"], c["category"]),
        "tier": c["tier"], "egress": c["egress"], "turns": turns,
        "checks": [{k: v for k, v in ch.items() if v is not None} for ch in c["checks"]],
        "rubric": c["rubric"], "truth": c["truth"], "notes": c["notes"],
    }
    return case, None


CUT_MARK = " chars cut...]"
DEFAULT_CHATS_DB = "/opt/munin/data/chats.db"
MAX_FULL_TURN = 60000
# All restored text together; turns nearest the failure are restored first.
MAX_FULL_TOTAL = 200000
# What a draft's "full_text" records: 2 = user AND assistant turns read back
# (2026-12-26; W51_9 was rejected because the assistant's script it was about
# was cut). True (version 1) = user turns only.
FULL_TEXT_VERSION = 2
ROLES = ("user", "assistant")


def has_cut_turn(packet: dict, roles: tuple = ROLES) -> bool:
    return any(t.get("role") in roles and CUT_MARK in (t.get("text") or "") for t in packet.get("turns", []))


def has_cut_user_turn(packet: dict) -> bool:
    return has_cut_turn(packet, ("user",))


def full_turns(packet: dict, db: Optional[Path] = None, focus: Optional[int] = None) -> tuple[dict, bool]:
    """The packet with its shortened turns read back in full from chats.db
    (read-only): the collector keeps head and tail only, and a case needs the
    whole message (a pasted script, a long question, the assistant's script a
    complaint is about). Each turn is capped at MAX_FULL_TURN and all restored
    text at MAX_FULL_TOTAL. Order: the failed turn `focus` and the turns
    before it, nearest first, then the turns after it; without `focus`,
    latest first. A long tail after the failure must not use up the budget
    before the turns that set it up. (packet, changed)."""
    if not has_cut_turn(packet):
        return packet, False
    db = Path(db or os.environ.get("REVIEW_CHATS_DB", DEFAULT_CHATS_DB))
    if not db.exists():
        return packet, False
    import sqlite3
    from .collect import with_shared_text
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return packet, False
    changed = False
    turns = list(packet["turns"])
    budget = MAX_FULL_TOTAL
    try:
        if packet["conv"] in with_shared_text(con):     # since it was collected
            return packet, False
        order = list(range(len(turns) - 1, -1, -1))
        if focus is not None:
            before = [k for k in order if (turns[k].get("i") or 0) <= focus]
            after = [k for k in reversed(order) if (turns[k].get("i") or 0) > focus]
            order = before + after
        for k in order:
            t = turns[k]
            if t.get("role") in ROLES and CUT_MARK in (t.get("text") or ""):
                hit = con.execute("SELECT content FROM messages WHERE conversation_id = ? AND index_in_conversation = ?",
                                  (packet["conv"], t["i"])).fetchone()
                if hit and hit[0]:
                    text = hit[0] if len(hit[0]) <= MAX_FULL_TURN else hit[0][:MAX_FULL_TURN] + "\n[...rest cut...]"
                    if len(text) > budget:
                        continue
                    budget -= len(text)
                    turns[k] = {**t, "text": text}
                    changed = True
    except sqlite3.Error:
        return packet, False
    finally:
        con.close()
    return {**packet, "turns": turns}, changed


def draft(client, store: Path, user_docs: Path, week: str, fid: str, packet: dict, row: dict,
          case_id: str, truth: Optional[str] = None, *, base: str) -> dict:
    """Draft, copy attachments, validate (one retry with the error). `truth`
    is the operator's verified facts from the decision, if any. Returns the
    action record (without finding/at)."""
    cases = bench()
    packet, full = full_turns(packet, focus=row.get("turn"))
    system = brief(store)
    schema = draft_schema(store_categories())
    finding = {k: row.get(k) for k in ("category", "severity", "summary", "expected", "justified",
                                       "complaint_turn")} | {"failed_turn": row["turn"]}
    messages = [{"role": "user", "content": "finding:\n" + json.dumps(finding, ensure_ascii=False)
                 + "\n\npacket:\n" + json.dumps(packet, ensure_ascii=False)
                 + (f"\n\noperator_facts:\n{truth}" if truth else "")}]
    cost = 0.0
    error = None
    for attempt in (1, 2):
        try:
            obj, c, raw = ask_claude(client, system, messages, schema)
        except Exception as e:  # SDK errors, refusals, bad JSON
            return {"step": "draft_failed", "case_id": case_id, "detail": f"{type(e).__name__}: {e}"[:300],
                    "cost_usd": round(cost, 4)}
        cost += c
        if not obj.get("keep"):
            return {"step": "rejected", "case_id": case_id, "detail": (obj.get("reject_reason") or "")[:300],
                    "full_text": FULL_TEXT_VERSION if (full or not has_cut_turn(packet)) else False,
                    **({"truth_used": True} if truth else {}),
                    "cost_usd": round(cost, 4)}
        case, missing = build_case(obj, case_id, week, fid, packet, row, store, user_docs, base)
        if missing:
            return {"step": "needs_attachment", "case_id": case_id, "detail": f"{missing} is no longer stored, or may not be given to a model now",
                    "cost_usd": round(cost, 4)}
        try:
            cases.parse_case(case, where=case_id, store=store)
        except cases.CaseError as e:
            error = str(e)
            messages += [{"role": "assistant", "content": raw},
                         {"role": "user", "content": f"The case failed validation: {error}. "
                                                     "Return a corrected object."}]
            continue
        sdir = store / "staging" / "review"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / f"{case_id}.json").write_text(json.dumps(case, ensure_ascii=False, indent=2))
        return {"step": "drafted", "case_id": case_id, "category": case["category"], "tier": case["tier"],
                "egress": case["egress"], "turns": len(case["turns"]),
                "checks": case["checks"], "rubric": case["rubric"], "attempts": attempt,
                **({"truth_used": True} if truth else {}),
                "cost_usd": round(cost, 4)}
    return {"step": "draft_failed", "case_id": case_id, "detail": f"validation: {error}"[:300],
            "cost_usd": round(cost, 4)}


# -- baseline -----------------------------------------------------------------------------------

def baseline(case_id: str, store: Path, base: str, api_key: Optional[str], runs: int = RUNS,
             run_mod=None, judge_mod=None) -> dict:
    """Replay the staged case ``runs`` times with egress off, judge rubric
    cases, and promote it on a clean replay."""
    cases = bench()
    run_mod = run_mod or bench("run")
    judge_mod = judge_mod or bench("judge")
    path = store / "staging" / "review" / f"{case_id}.json"
    case = cases.parse_case(json.loads(path.read_text()), where=case_id, store=store)
    out_dir = store / "runs" / f"review-{case_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    client = judge_mod.make_client(api_key) if case.rubric else None
    passes, graded, cost, errors, infra = 0, 0, 0.0, [], False
    with (out_dir / "records.jsonl").open("a") as fh:
        for _ in range(runs):
            started = dt.datetime.now()
            rec = run_mod.replay(case, store, base, egress="off")
            if run_mod.overlaps_stop(started, dt.datetime.now()):
                rec["infra"] = "overlapped the nightly vLLM stop"
            if run_mod.infra_error(rec):
                infra = True
            elif rec.get("error"):
                errors.append(rec["error"][:200])
            else:
                ok = rec["mech_pass"]
                if case.rubric and ok:   # a mechanical failure already decides the run
                    v = judge_mod.judge_one(client, case, rec)
                    rec["judge"] = v
                    cost += judge_mod.cost_usd(v.get("usage") or {}, batch=False)
                    ok = ok and bool(v.get("pass"))
                    if v.get("pass") is None:
                        errors.append(v.get("error") or "judge gave no verdict")
                        ok = None
                if ok is not None:
                    graded += 1
                    passes += int(ok)
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    common = {"case_id": case_id, "passes": passes, "graded": graded, "runs": runs, "cost_usd": round(cost, 4)}
    if infra:
        return {"step": "baseline_deferred", **common, "detail": "the stack was unreachable; retried next window"}
    if errors:
        return {"step": "baseline_failed", **common, "detail": "; ".join(errors)[:300]}
    (store / "cases").mkdir(exist_ok=True)
    shutil.move(str(path), store / "cases" / f"{case_id}.json")
    return {"step": "promoted", **common}


def retire(case_id: str, store: Path) -> dict:
    rdir = store / "staging" / "review" / "retired"
    for p in (store / "staging" / "review" / f"{case_id}.json", store / "cases" / f"{case_id}.json"):
        if p.exists():
            rdir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), rdir / p.name)
            return {"step": "retired", "case_id": case_id, "detail": f"moved from {p.parent.name}/"}
    return {"step": "retired", "case_id": case_id, "detail": "no case file found"}


def restore(case_id: str, store: Path) -> Optional[dict]:
    """A retired case wanted again (decided Test case or Fix once more): move it
    back to staging, where it gets a fresh baseline. None if it is gone."""
    src = store / "staging" / "review" / "retired" / f"{case_id}.json"
    if not src.exists():
        return None
    dst = store / "staging" / "review" / src.name
    shutil.move(str(src), dst)
    try:
        c = json.loads(dst.read_text())
    except (OSError, ValueError):
        c = {}
    return {"step": "drafted", "case_id": case_id, "detail": "restored from retired",
            **{k: c.get(k) for k in ("category", "tier", "checks", "rubric")}}


# -- the pass ---------------------------------------------------------------------------------

def next_case_id(week: str, acts: list[dict]) -> str:
    year, wk = week.split("-W")
    used = {a.get("case_id") for a in acts if a.get("case_id")}
    n = 1
    while f"uf-r{year}W{wk}_{n}" in used:
        n += 1
    return f"uf-r{year}W{wk}_{n}"


def spent_since(out: Path, since: dt.datetime) -> float:
    """Worker spend (every week's actions) recorded at or after ``since``."""
    total = 0.0
    for wdir in decisions.week_dirs(out):
        for a in decisions.read_jsonl(wdir / "actions.jsonl") + decisions.read_jsonl(wdir / "notes.jsonl"):
            try:
                at = dt.datetime.fromisoformat(a.get("at") or "")
            except ValueError:
                continue
            if at >= since:
                total += float(a.get("cost_usd") or 0)
    return total


def linked_cases(store: Path, category: str, first: Optional[str] = None, limit: int = 15) -> list[dict]:
    """Review and store cases of this kind, what they check, never their turns
    (the note gets the packet itself). ``first``: a case id to put first."""
    cat = STORE_CATEGORY.get(category, category)
    found: list[dict] = []
    for d in (store / "staging" / "review", store / "cases"):
        for f in sorted(d.glob("*.json")) if d.is_dir() else []:
            try:
                c = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if c.get("category") == cat or c.get("id") == first:
                found.append({k: c.get(k) for k in ("id", "category", "tier", "checks", "rubric")})
    found.sort(key=lambda c: (c["id"] != first, not str(c["id"]).startswith("uf-r"), str(c["id"])))
    return found[:limit]


def note(client, src: Path, store: Path, wdir: Path, fid: str, row: dict, decided: dict, acts: dict) -> dict:
    """A fix note for one finding (or a group, from its first finding)."""
    ppath = wdir / "packets" / f"{fid.split(':')[0]}.json"
    if not ppath.exists():
        return {"step": "note_failed", "detail": "packet gone"}
    if not (Path(src) / "backend").is_dir():
        return {"step": "note_failed", "detail": "no source snapshot (run deploy.sh review)"}
    members = sorted(f for f, d in decided.items() if d.get("group") == fid) or [fid]
    case_ids = [acts[m]["case_id"] for m in members if acts.get(m, {}).get("case_id")]
    finding = {k: row.get(k) for k in ("category", "severity", "summary", "expected", "justified",
                                       "complaint_turn")} | {
        "failed_turn": row["turn"], "group_turns": [int(m.split(":")[1]) for m in members],
        "review_week": wdir.name}
    return fixnote.write_note(client, src, finding, json.loads(ppath.read_text()),
                              linked_cases(store, row["category"], case_ids[0] if case_ids else None))


def _needs_full_retry(wdir: Path, fid: str, a: dict) -> bool:
    """A rejection drafted on a packet with cut turns that a later reader would
    restore: no full text at all, or (version 1) user turns only while an
    assistant turn is cut. One retry per version."""
    ft = a.get("full_text")
    if ft == FULL_TEXT_VERSION:
        return False
    try:
        p = json.loads((wdir / "packets" / f"{fid.split(':')[0]}.json").read_text())
    except (OSError, ValueError):
        return False
    return has_cut_turn(p) if not ft else has_cut_turn(p, ("assistant",))


def run_pass(out: Path, store: Path, user_docs: Path, *, client, base: str, api_key: Optional[str],
             now: dt.datetime, window: str, max_drafts: int = 5, do_baseline: bool = True,
             src: Optional[Path] = None, max_notes: int = MAX_NOTES,
             weekly_budget: float = WEEKLY_BUDGET_USD) -> dict:
    """One worker pass over every week. Returns counts per step."""
    counts: dict[str, int] = {}
    drafts = notes = 0
    src = Path(src or os.environ.get("REVIEW_SRC", fixnote.DEFAULT_SRC))
    over_budget = spent_since(out, now.astimezone(dt.timezone.utc) - dt.timedelta(days=7)) >= weekly_budget
    replay_ok = do_baseline and in_window(now, window)

    def record(wdir: Path, fid: str, decision: dict, res: dict, file: str = "actions.jsonl") -> None:
        rec = {"finding": fid, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               "decision_at": decision.get("at"), **res}
        decisions.append(wdir / file, rec)
        counts[res["step"]] = counts.get(res["step"], 0) + 1
        log.info("act %s %s: %s %s %s", wdir.name, fid, res["step"], res.get("case_id", ""), res.get("detail", ""))

    for wdir in decisions.week_dirs(out):
        decided = decisions.latest(decisions.read_jsonl(wdir / "decisions.jsonl"))
        if not decided:
            continue
        acts_all = decisions.read_jsonl(wdir / "actions.jsonl")
        # Fix notes live in notes.jsonl; the first notes (2026-12-15) went to actions.jsonl.
        acts = decisions.latest([x for x in acts_all if x.get("step") not in NOTE_STEPS])
        notes_of = decisions.latest([x for x in acts_all if x.get("step") in NOTE_STEPS]
                                    + decisions.read_jsonl(wdir / "notes.jsonl"))
        rows = decisions.week_rows(wdir)
        for fid, d in decided.items():
            a = acts.get(fid)
            step = a["step"] if a else None
            action = d.get("action")
            member = d.get("group") not in (None, fid)   # a group decision acts once, on its first finding
            if action not in ("case", "fix"):
                if step in HAS_CASE:
                    record(wdir, fid, d, retire(a["case_id"], store))
                continue
            # Fix = a test case (below) plus a fix note (plan 10e step 1).
            if action == "fix" and not member:
                n = notes_of.get(fid)
                nstep = n["step"] if n else None
                newer = n is not None and (d.get("at") or "") > (n.get("decision_at") or "")
                if nstep in (None, "note_waiting") or newer:
                    if client is None:
                        if not (nstep == "note_failed" and n.get("detail") == "no Claude key"):
                            record(wdir, fid, d, {"step": "note_failed", "detail": "no Claude key"}, "notes.jsonl")
                    elif over_budget:
                        if nstep != "note_waiting":
                            record(wdir, fid, d, {"step": "note_waiting",
                                                  "detail": f"weekly budget of ${weekly_budget:.0f} reached"}, "notes.jsonl")
                    elif notes < max_notes and fid in rows:
                        notes += 1
                        record(wdir, fid, d, note(client, src, store, wdir, fid, rows[fid], decided, acts),
                               "notes.jsonl")
            if member and step is None:
                continue
            if step == "retired" and a.get("case_id"):
                back = restore(a["case_id"], store)
                if back:
                    record(wdir, fid, d, back)
                    continue
            if over_budget and step is None:
                continue   # drafting waits for next week's budget
            newer = a is not None and (d.get("at") or "") > (a.get("decision_at") or "")
            # Rejected on a shortened packet: one more try with the full turns.
            retry_full = step == "rejected" and _needs_full_retry(wdir, fid, a)
            if step is None or (step in RETRYABLE and (newer or step == "retired")) or retry_full:
                if client is None:
                    if step != "draft_failed" or a.get("detail") != "no Claude key":
                        record(wdir, fid, d, {"step": "draft_failed", "detail": "no Claude key"})
                    continue
                if drafts >= max_drafts:
                    continue
                row = rows.get(fid)
                ppath = wdir / "packets" / f"{fid.split(':')[0]}.json"
                if row is None or not ppath.exists():
                    record(wdir, fid, d, {"step": "draft_failed", "detail": "finding or packet gone"})
                    continue
                drafts += 1
                case_id = next_case_id(wdir.name, acts_all)
                res = draft(client, store, user_docs, wdir.name, fid, json.loads(ppath.read_text()), row, case_id,
                            truth=d.get("truth"), base=base)
                record(wdir, fid, d, res)
                acts_all.append({"case_id": case_id})
            elif step in STAGED and replay_ok:
                try:
                    res = baseline(a["case_id"], store, base, api_key)
                except Exception as e:
                    res = {"step": "baseline_failed", "case_id": a["case_id"], "detail": f"{type(e).__name__}: {e}"[:300]}
                record(wdir, fid, d, res)
    return counts


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog="munin_review act")
    ap.add_argument("--out", default=os.environ.get("REVIEW_OUT", "/opt/munin/data/reviews"))
    ap.add_argument("--store", default=os.environ.get("MUNIN_USERFAIL_DIR", DEFAULT_STORE))
    ap.add_argument("--user-docs", default=os.environ.get("REVIEW_USER_DOCS", DEFAULT_USER_DOCS))
    ap.add_argument("--env-file", default="/opt/hugin/config/cluster.env")
    ap.add_argument("--base", default=None, help="retrieval URL (default MUNIN_RETRIEVAL_URL or http://127.0.0.1:8080)")
    ap.add_argument("--window", default=os.environ.get("REVIEW_REPLAY_WINDOW", "19:00-01:30"),
                    help="weekday replay window, local HH:MM-HH:MM (weekends: all day)")
    ap.add_argument("--now-window", action="store_true", help="replay now, whatever the window")
    ap.add_argument("--no-baseline", action="store_true", help="draft only")
    ap.add_argument("--max-drafts", type=int, default=5, help="drafts per pass (bounds spend)")
    ap.add_argument("--max-notes", type=int, default=MAX_NOTES, help="fix notes per pass")
    ap.add_argument("--src", default=os.environ.get("REVIEW_SRC", fixnote.DEFAULT_SRC),
                    help="source snapshot the fix notes read (deploy.sh review)")
    ap.add_argument("--weekly-budget", type=float, default=WEEKLY_BUDGET_USD,
                    help="worker spend cap over the last 7 days, USD")
    args = ap.parse_args(argv)
    triage.load_env_file(args.env_file)
    os.environ.setdefault("MUNIN_USERFAIL_DIR", args.store)   # the runner's own store lookup
    base = args.base or os.environ.get("MUNIN_RETRIEVAL_URL", "http://127.0.0.1:8080")
    now = dt.datetime.now(TZ)
    window = "00:00-23:59" if args.now_window else args.window
    counts = run_pass(Path(args.out), Path(args.store), Path(args.user_docs), client=triage.claude_client(),
                      base=base, api_key=os.environ.get("REVIEW_ANTHROPIC_API_KEY") or None,
                      now=now, window=window, max_drafts=args.max_drafts, do_baseline=not args.no_baseline,
                      src=Path(args.src), max_notes=args.max_notes, weekly_budget=args.weekly_budget)
    if counts:
        log.info("act: %s", ", ".join(f"{n} {k}" for k, n in sorted(counts.items())))
    return 0
