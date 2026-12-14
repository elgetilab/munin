"""Stage 2 of the weekly review: judge the packets (REVIEW-LOOP-PLAN.md section 4).

Qwen4 (the production model, local vLLM) judges every real-user packet.
Claude (Opus 5.5, REVIEW_ANTHROPIC_API_KEY) judges again where Qwen4 is
unsure, rates a failure high, or finds nothing although a hard signal fired,
plus a 10% sample for measuring how the two judges drift apart. Both return
the same schema; nothing is merged away, the report shows both verdicts.

Admin packets are not judged (test traffic, plan Q7). Findings carry
paraphrases only: the prompt forbids quotes, and the report and dashboard
never see packet text.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import os
import random
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

log = logging.getLogger("munin-review")

# The userfail case store's categories (evals/user-failures/cases), plus the
# two the 2026-12 review added, so a finding can be matched to known cases.
CATEGORIES = [
    "wrong_fact", "fabricated_citation", "claimed_action", "incomplete_or_truncated",
    "tool_failure", "code_error", "instruction_not_followed", "file_or_attachment",
    "wrong_language", "over_refusal_or_abstain", "retrieval_miss", "rendering_or_format",
    "latency_or_timeout", "context_lost", "other",
]

SCHEMA = {
    "type": "object",
    "properties": {
        "conversation_ok": {"type": "boolean"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "turn": {"type": "integer"},
                    "category": {"type": "string", "enum": CATEGORIES},
                    "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                    "confidence": {"type": "number"},
                    "complaint_turn": {"type": ["integer", "null"]},
                    "justified": {"type": "string", "enum": ["yes", "no", "partly", "no_complaint"]},
                    "summary": {"type": "string"},
                    "expected": {"type": "string"},
                    "evidence_turns": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["turn", "category", "severity", "confidence", "complaint_turn",
                             "justified", "summary", "expected", "evidence_turns"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["conversation_ok", "findings"],
    "additionalProperties": False,
}

SYSTEM = """You review conversations between researchers and Munin, a research assistant for a \
DFG research network (physics, chemistry, biology). Munin is a chat agent with tools: literature \
search and reading (search, source, paper_lookup, web_search, web_fetch), a Python/LaTeX sandbox \
(run_python, compile_latex), side-panel documents (create_artifact, update_artifact, read_artifact), \
uploaded files (view_attachment, search_user_docs) and deep research.

You get one conversation as JSON: turns {i, role, at, text, tools?}, where tools list each call's \
name, arguments and error if it failed. `signals` are hints from a mechanical first pass (error \
markers, backend audit notes, word matches in user turns, tool failures). Treat them as hints and \
check them against the turns; a word match is often not a complaint.

Find the assistant turns that failed the user. A failure is any of: a wrong fact or number; a \
citation, author or paper that does not exist or does not say what was claimed; claiming an action \
no tool call performed (an updated document, a full read, a check against data); missing or \
ignoring what was asked; not using an uploaded file; a broken or truncated reply; a reply in the \
wrong language; a tool failure the reply hid or that blocked the task; refusing or abstaining \
without need.

Rules:
- Judge only assistant turns. `turn` is the index of the failed assistant turn.
- When a later user turn complains about it, set complaint_turn to that index and judge whether \
the complaint was justified (yes, no, partly) from the turns and tool results. Otherwise \
complaint_turn is null and justified is "no_complaint".
- An admitted error that the assistant then fixed is still a finding for the turn that failed.
- summary and expected: one sentence each, at most 200 characters, in English. Paraphrase. Never \
quote the user or the reply, and never write names, e-mail addresses or file contents.
- Category claimed_action covers every claim of an action that no tool call in that turn performed: an updated or created document, a paper "read in full", a value "verified against your data", a search that was not run. Use it even when the claimed content is also wrong; fabricated_citation is for sources, authors or papers that do not exist or say otherwise.
- complaint_turn must be the index of a user turn.
- confidence is your probability (0 to 1) that the finding is a real failure.
- severity: high when the user was misled or blocked (wrong facts they may rely on, invented \
sources, claimed actions, lost work); medium when the user had to repeat or work around it; low \
for cosmetic issues.
- If nothing failed, return conversation_ok true and an empty findings list.
Return only the JSON object."""

HARD_SIGNALS = {"report", "claimed_update", "claimed_read", "stream_error", "no_output",
                "empty_reply", "abandoned", "invented_author", "phantom_artifact_url",
                "phantom_paper_url"}

PACKET_CHAR_LIMIT = 120_000


def load_env_file(path: str) -> None:
    """KEY=VALUE lines (quotes stripped) into os.environ where unset, so a
    manual `sudo python3 -m munin_review` sees what the systemd unit's
    EnvironmentFile gives the timer run."""
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key, value)


CHUNK_TURNS = 20     # a long conversation is judged in pieces of this many turns
CHUNK_OVERLAP = 4    # ... overlapping by this many, so a complaint stays next to its turn
CHUNK_ABOVE = 24     # conversations up to this many turns go whole


def _limit(p: dict) -> str:
    """Serialised piece, trimmed to the turns around its signals when it is
    still over PACKET_CHAR_LIMIT."""
    text = json.dumps(p, ensure_ascii=False)
    if len(text) <= PACKET_CHAR_LIMIT:
        return text
    keep = {p["turns"][0]["i"]} if p["turns"] else set()
    for sgl in p["signals"]:
        if sgl.get("turn") is not None:
            keep.update(range(sgl["turn"] - 3, sgl["turn"] + 3))
    p = {**p, "turns": [t for t in p["turns"] if t["i"] in keep],
         "note": (p.get("note", "") + " Only the turns around the signals are shown.").strip()}
    return json.dumps(p, ensure_ascii=False)[:PACKET_CHAR_LIMIT]


def packet_pieces(packet: dict) -> list[str]:
    """What the judges see: the conversation whole, or for a long one
    overlapping pieces of CHUNK_TURNS turns. Judged whole, a 150-turn
    conversation came back with its five worst failures and none of the rest
    (calibration 2026-12-14: 26 of 36 claimed actions missed in two long
    conversations). Each piece carries the opening user turn for context and
    is told which turns to judge."""
    head = {"title": packet.get("title"), "reported": (packet.get("reported") or {}).get("reason")}
    turns = packet["turns"]
    if len(turns) <= CHUNK_ABOVE:
        return [_limit({**head, "signals": packet["signals"], "turns": turns})]
    pieces = []
    step = CHUNK_TURNS - CHUNK_OVERLAP
    for start in range(0, len(turns), step):
        window = turns[start:start + CHUNK_TURNS]
        if not window:
            break
        lo, hi = window[0]["i"], window[-1]["i"]
        shown = window if start == 0 else [turns[0]] + window
        sig = [x for x in packet["signals"] if x.get("turn") is None or lo <= x["turn"] <= hi]
        note = (f"Part {len(pieces) + 1} of a long conversation. Judge only the assistant turns "
                f"{lo} to {hi}; turn {turns[0]['i']} is the opening shown for context.")
        pieces.append(_limit({**head, "note": note, "signals": sig, "turns": shown}))
        if start + CHUNK_TURNS >= len(turns):
            break
    return pieces


def packet_for_judge(packet: dict) -> str:
    """The first piece (kept for callers that judge one text)."""
    return packet_pieces(packet)[0]


def merge_pieces(results: list[dict]) -> dict:
    """One verdict from a conversation's pieces: findings on the same turn
    (overlaps) keep the most confident one."""
    best: dict[int, dict] = {}
    for r in results:
        for f in r.get("findings", []):
            if f["turn"] not in best or f["confidence"] > best[f["turn"]]["confidence"]:
                best[f["turn"]] = f
    findings = [best[t] for t in sorted(best)]
    return {"conversation_ok": not findings, "findings": findings}


def _valid(result: dict) -> dict:
    """Clamp what the schema cannot: confidence range and text length."""
    for f in result.get("findings", []):
        f["confidence"] = max(0.0, min(1.0, float(f.get("confidence", 0))))
        f["summary"] = (f.get("summary") or "")[:240]
        f["expected"] = (f.get("expected") or "")[:240]
    if result.get("findings"):
        result["conversation_ok"] = False
    return result


# -- Qwen4 on the local vLLM ---------------------------------------------------------------

def qwen_judge(packet_text: str, base_url: str, model: str, timeout: float = 600) -> dict:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": packet_text}],
        "max_tokens": 12000,
        "temperature": 0.6, "top_p": 0.95, "top_k": 20,
        "chat_template_kwargs": {"enable_thinking": True},
        "thinking_token_budget": 6000,
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "review", "schema": SCHEMA, "strict": True}},
    }
    req = urllib.request.Request(f"{base_url}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **_vllm_auth()})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    content = data["choices"][0]["message"].get("content") or ""
    return _valid(json.loads(content))


def _vllm_auth() -> dict:
    key = os.environ.get("LLM_API_KEY", "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


def vllm_model(base_url: str) -> Optional[str]:
    """The served model's id, or None when vLLM is down (02:00-06:00, a restart)."""
    try:
        req = urllib.request.Request(f"{base_url}/v1/models", headers=_vllm_auth())
        with urllib.request.urlopen(req, timeout=10) as r:
            ids = [m["id"] for m in json.loads(r.read()).get("data", [])]
        return ids[0] if ids else None
    except (OSError, ValueError, KeyError):
        return None


# -- Claude (second judge) ----------------------------------------------------------------------

CLAUDE_MODEL = "claude-opus-5-5"


def claude_client():
    """None when the SDK or REVIEW_ANTHROPIC_API_KEY is missing: the review
    then runs with Qwen4 alone and says so."""
    key = os.environ.get("REVIEW_ANTHROPIC_API_KEY", "").strip()
    if not key:
        return None
    try:
        import anthropic
    except ImportError:
        log.warning("second judge off: the anthropic SDK is not installed")
        return None
    return anthropic.Anthropic(api_key=key, max_retries=3, timeout=600)


def claude_judge(client, packet_text: str) -> dict:
    """Opus 5.5 at effort high with the schema enforced (structured outputs).
    Server-side fallbacks ("default") re-run a declined request on Anthropic's
    recommended fallback model instead of returning the refusal."""
    response = client.beta.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=SYSTEM,
        messages=[{"role": "user", "content": packet_text}],
        output_config={"effort": "high",
                       "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    if response.stop_reason == "refusal":
        raise RuntimeError(f"refused ({getattr(response.stop_details, 'category', None)})")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("hit max_tokens")
    text = next(b.text for b in response.content if b.type == "text")
    out = _valid(json.loads(text))
    out["_usage"] = {"input": response.usage.input_tokens, "output": response.usage.output_tokens,
                     "model": response.model}
    return out


def needs_second_opinion(packet: dict, qwen: Optional[dict], rng: random.Random) -> Optional[str]:
    """Why Claude should judge this packet too, or None (plan Q3)."""
    if qwen is None:
        return "qwen_failed"
    if any(f["confidence"] < 0.7 for f in qwen["findings"]):
        return "low_confidence"
    if any(f["severity"] == "high" for f in qwen["findings"]):
        return "high_severity"
    hard = {s["kind"] for s in packet["signals"]} & HARD_SIGNALS
    if qwen["conversation_ok"] and hard:
        return "ok_despite_" + sorted(hard)[0]
    if rng.random() < 0.10:
        return "sample"
    return None


# -- the week ---------------------------------------------------------------------------------

def known_categories(cases_dir: Path) -> set[str]:
    cats = set()
    for f in cases_dir.glob("*.json"):
        try:
            c = json.loads(f.read_text()).get("category")
        except (OSError, ValueError):
            continue
        if c:
            cats.add(c)
    return cats


def judge_week(packets: list[dict], week_label: str, *, base_url: str, use_claude: bool = True,
               concurrency: Optional[int] = None, history_categories: Optional[set] = None,
               case_categories: Optional[set] = None) -> dict:
    """Judge a week's real-user packets. Returns {"findings": [...], "summary": {...}}."""
    real = [p for p in packets if p["stratum"] == "real"]
    model = vllm_model(base_url)
    out_findings: list[dict] = []
    summary = {"packets": len(real), "qwen_model": model, "qwen_judged": 0, "qwen_errors": 0,
               "claude_judged": 0, "claude_errors": 0, "second_opinion_reasons": {},
               "claude_tokens": {"input": 0, "output": 0}}
    if model is None:
        summary["skipped"] = "vLLM not reachable"
        log.warning("triage skipped: vLLM not reachable at %s", base_url)
        return {"findings": [], "summary": summary}

    # Requests in flight on vLLM at once. 2 of its 8 slots by default, so a
    # review never crowds out users; the 00:15 run and a calibration on an
    # empty evening can afford more (REVIEW_CONCURRENCY, --concurrency).
    concurrency = concurrency or int(os.environ.get("REVIEW_CONCURRENCY", "2"))
    summary["concurrency"] = concurrency
    texts = {p["conv"]: packet_pieces(p) for p in real}
    qwen: dict[str, Optional[dict]] = {}
    # Every piece of every conversation goes into one queue, so a long
    # conversation's pieces run side by side instead of one after another.
    jobs = [(p["conv"], i, t) for p in real for i, t in enumerate(texts[p["conv"]])]

    def run_piece(job):
        conv, i, text = job
        try:
            return conv, i, qwen_judge(text, base_url, model)
        except (OSError, ValueError, KeyError, urllib.error.HTTPError) as e:
            log.warning("qwen judge failed on %s piece %d: %s", conv[:8], i, type(e).__name__)
            return conv, i, None

    parts: dict[str, list] = {p["conv"]: [] for p in real}
    with cf.ThreadPoolExecutor(max_workers=concurrency) as pool:
        for conv, _i, res in pool.map(run_piece, jobs):
            parts[conv].append(res)
    summary["qwen_pieces"] = len(jobs)
    for conv, results in parts.items():
        ok = [r for r in results if r is not None]
        # All pieces failed: no verdict. Some failed: judge what came back.
        qwen[conv] = merge_pieces(ok) if ok else None
        summary["qwen_judged" if ok else "qwen_errors"] += 1
        if ok and len(ok) < len(results):
            summary["qwen_piece_errors"] = summary.get("qwen_piece_errors", 0) + len(results) - len(ok)

    client = claude_client() if use_claude else None
    summary["claude_available"] = client is not None
    rng = random.Random(week_label)  # the sample is reproducible per week
    claude: dict[str, dict] = {}
    if client is not None:
        todo = []
        for p in real:
            why = needs_second_opinion(p, qwen[p["conv"]], rng)
            if why:
                todo.append((p, why))
                key = why.split("_despite_")[0] if why.startswith("ok_despite_") else why
                summary["second_opinion_reasons"][key] = summary["second_opinion_reasons"].get(key, 0) + 1

        def run_claude(item):
            p, why = item
            try:
                parts = [claude_judge(client, t) for t in texts[p["conv"]]]
                merged = merge_pieces(parts)
                merged["_usage"] = {
                    "input": sum(x.get("_usage", {}).get("input", 0) for x in parts),
                    "output": sum(x.get("_usage", {}).get("output", 0) for x in parts),
                }
                return p["conv"], why, merged
            except Exception as e:  # SDK errors, refusals, bad JSON: never fail the week
                log.warning("claude judge failed on %s: %s: %s", p["conv"][:8], type(e).__name__, e)
                return p["conv"], why, None

        with cf.ThreadPoolExecutor(max_workers=4) as pool:
            for conv, why, res in pool.map(run_claude, todo):
                if res is None:
                    summary["claude_errors"] += 1
                    continue
                usage = res.pop("_usage", {})
                summary["claude_tokens"]["input"] += usage.get("input", 0)
                summary["claude_tokens"]["output"] += usage.get("output", 0)
                res["_why"] = why
                claude[conv] = res
                summary["claude_judged"] += 1

    history_categories = history_categories or set()
    case_categories = case_categories or set()
    for p in real:
        q, c = qwen.get(p["conv"]), claude.get(p["conv"])
        user_turns = {t["i"] for t in p["turns"] if t["role"] == "user"}
        for res in (q, c):
            for f in (res or {}).get("findings", []):
                # A complaint_turn that is not a user turn is the judge's slip.
                if f.get("complaint_turn") is not None and f["complaint_turn"] not in user_turns:
                    f["complaint_turn"], f["justified"] = None, "no_complaint"
        for judge, res in (("qwen", q), ("claude", c)):
            for f in (res or {}).get("findings", []):
                other = c if judge == "qwen" else q
                agreed = bool(other) and any(
                    abs(g["turn"] - f["turn"]) <= 1 for g in other.get("findings", []))
                status = ("RECURRING" if f["category"] in history_categories
                          else "KNOWN" if f["category"] in case_categories else "NEW")
                out_findings.append({
                    "conv": p["conv"][:8], "user": p["user"], "judge": judge,
                    "second_judge": bool(c) and bool(q), "agreed": agreed if (c and q) else None,
                    "why_second": c.get("_why") if c else None, "status": status, **f,
                })
    cost = (summary["claude_tokens"]["input"] * 4 + summary["claude_tokens"]["output"] * 20) / 1e6
    summary["claude_cost_usd"] = round(cost, 2)
    summary["findings"] = len(out_findings)
    by = {}
    for f in out_findings:
        by.setdefault(f["category"], 0)
        by[f["category"]] += 1
    summary["by_category"] = by
    return {"findings": out_findings, "summary": summary}
