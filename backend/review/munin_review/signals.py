"""Per-turn signals for the weekly review (REVIEW-LOOP-PLAN.md, stage 1).

Pure functions over stored message text and tool calls. The rules come from
the 2026-12 manual review (docs/chat-review-2026-12/, scratchpad scripts
01-failures/turns.py, 02-tools/classify.py, 03-user-spotted/shortlist.py and
lang.py), so the weekly numbers stay comparable with that baseline.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

# -- error markers persisted into assistant text ---------------------------------

_MARKER_RE = re.compile(r"_\((stream interrupted: .*?|This conversation got too long.*?)\)_", re.S)


def markers(content: str) -> list[str]:
    """Kinds of error marker in an assistant message: context_full,
    no_output, or stream_error."""
    out = []
    for m in _MARKER_RE.findall(content or ""):
        m = m.strip()
        if m.startswith("This conversation got too long"):
            out.append("context_full")
        elif "produced no output" in m:
            out.append("no_output")
        else:
            out.append("stream_error")
    return out


def body_without_markers(content: str) -> str:
    text = _MARKER_RE.sub("", content or "")
    text = re.sub(r"\*\*\[backend (?:warning|note)\]\*\*.*?(?:\n\n|$)", "", text, flags=re.S)
    return text.strip()


# -- post-turn audit annotations ---------------------------------------------------

_AUDITS = {
    "phantom_artifact_url": "**[backend warning]** This response references ",
    "phantom_paper_url": "**[backend warning]** This response cites ",
    "invented_author": "**[backend warning]** This response attributes ",
    "claimed_update": "**[backend note]** This reply says the side-panel document was",
    "claimed_read": "**[backend note]** This reply says a source or your data was",
}


def audits(content: str) -> list[str]:
    """Audit annotations the backend added to a saved reply."""
    text = content or ""
    out = [kind for kind, needle in _AUDITS.items() if needle in text]
    if "[unverified]" in text:
        out.append("citecheck_unverified")
    return out


# -- claimed actions (the live audit's detector, run over stored replies) -------------

def _claim_audit():
    """retrieval's claim_audit.py (pure stdlib), so stage 1 flags claimed
    actions in replies from before the live audit existed (2026-12-14).
    Looked up in REVIEW_RETRIEVAL_DIR, the deployed retrieval tree, or the
    repo checkout next to this package. None if not found."""
    import importlib
    import os
    import sys
    from pathlib import Path
    for d in (os.environ.get("REVIEW_RETRIEVAL_DIR"), "/opt/munin/services/retrieval",
              str(Path(__file__).resolve().parents[2] / "retrieval")):
        if d and (Path(d) / "claim_audit.py").is_file():
            if d not in sys.path:
                sys.path.append(d)
            try:
                return importlib.import_module("claim_audit")
            except ImportError:
                return None
    return None


_CLAIMS = None


def claims(content: str, tool_calls: list[dict]) -> list[str]:
    """claimed_update / claimed_read for a reply that claims an action no
    tool call in its turn performed."""
    global _CLAIMS
    if _CLAIMS is None:
        _CLAIMS = _claim_audit() or False
    if not _CLAIMS:
        return []
    names = {"artifact": "claimed_update", "read": "claimed_read"}
    return [names[c] for c in _CLAIMS.claimed_actions(content or "", tool_calls) if c in names]


# -- tool calls ---------------------------------------------------------------------

def parse_tool_calls(raw: Optional[str]) -> list[dict]:
    if not raw or raw in ("[]", "null"):
        return []
    try:
        calls = json.loads(raw)
    except ValueError:
        return [{"name": "__unparseable__", "result": {"error": "unparseable tool_calls"}}]
    return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []


def tool_error(call: dict) -> Optional[str]:
    r = call.get("result") if isinstance(call.get("result"), dict) else {}
    err = r.get("error")
    if call.get("name") == "compile_latex" and r.get("success") is False and not err:
        return "LATEX_FAIL"
    return str(err) if err else None


def tool_error_class(call: dict) -> Optional[str]:
    """Coarse class of a failed call (02-tools/classify.py), None if it
    succeeded."""
    e = tool_error(call)
    if e is None:
        return None
    name = call.get("name") or ""
    r = call.get("result") if isinstance(call.get("result"), dict) else {}
    if e == "LATEX_FAIL":
        return "latex_compile_error"
    if e.startswith("Unknown tool"):
        return "unknown_tool"
    if e.startswith("invalid arguments") or "is a required property" in e:
        return "schema_validation"
    if "no plan exists" in e or "no plan item with id" in e:
        return "plan_id"
    if "URL not from any prior tool result" in e:
        return "url_allowlist"
    if "'old_str' not found" in e or "'old' not found" in e or "is stale" in e:
        return "edit_mismatch"
    if re.search(r"HTTP (4\d\d|5\d\d)|rate-limited|anti-bot|Request timed out|Failed to fetch|connection attempts failed", e):
        return "upstream_http"
    if "Could not extract content" in e:
        return "extraction_failed"
    if re.search(r"not found in local corpus|Paper not found|document not found|artifact not found", e):
        return "not_found"
    if name in ("run_python", "edit_python"):
        if r.get("timed_out"):
            return "sandbox_timeout"
        if re.search(r"ModuleNotFoundError|pdftotext", e):
            return "sandbox_missing_package"
        if "MemoryError" in e:
            return "sandbox_memory"
        return "user_code_exception"
    if name == "calculate":
        return "calc_parse"
    return "other"


# -- the user's side ----------------------------------------------------------------

# A user turn that pushes back on the previous answer. Regex shortlist from
# 03-user-spotted/shortlist.py; in the manual review every hit was read, so
# these are candidates, not confirmed complaints (stage 2 judges them).
_COMPLAINT = {
    "wrong": r"\b(wrong|incorrect|not correct|isn'?t correct|false|mistake|falsch|fehler|stimmt nicht|nicht richtig|that'?s not|this is not|not what i|nope)\b",
    "asked": r"(not what i (asked|meant|want)|did ?n[o']t ask|read (the|my) (question|prompt)|habe (doch )?gefragt|meinte ich)",
    "citation": r"(hallucinat|made up|invent|fake (paper|ref)|does ?n[o']t exist|gibt es nicht|erfunden)",
    "stopped": r"(stopp?ed|stuck|froze|nothing happen|no (answer|response)|abgebrochen|hängt|keine antwort|didn'?t finish|cut off|unvollständig)",
    "resume": r"^\s*(resume|continue|go on|weiter|mach weiter|fortsetzen|try again|retry|nochmal|noch mal|hello\??|hallo\??|\?+)\s*[.!?]*\s*$",
    "did_not": r"(you didn'?t|du hast (nicht|kein)|still (not|wrong|the same)|immer noch|schon wieder|doesn'?t work|funktioniert nicht|klappt nicht|why did|warum hast)",
    "panel": r"(side ?panel|seitenleiste|not updated|nicht aktualisiert|old version|alte version)",
}
_COMPLAINT_RE = {k: re.compile(v, re.I) for k, v in _COMPLAINT.items()}


def complaint_hits(user_text: str) -> list[str]:
    text = re.sub(r"```.*?```", " ", user_text or "", flags=re.S)[:3000]
    return [k for k, rx in _COMPLAINT_RE.items() if rx.search(text)]


# -- language -------------------------------------------------------------------------

_DE = set("und der die das ist nicht ich du sie mit für auf ein eine wie was wenn auch oder bitte mir dem den zu im es sind habe kann".split())
_EN = set("the and is are not you with for on a an how what if also or please me to in it this that have can of".split())
_CJK = re.compile(r"[一-鿿぀-ヿ]")


def language(text: str) -> Optional[str]:
    t = re.sub(r"```.*?```", "", text or "", flags=re.S)
    t = re.sub(r"\[Attached[^\]]*\]", "", t)
    words = re.findall(r"[a-zäöüß]+", t.lower()[:3000])
    de = sum(w in _DE for w in words)
    en = sum(w in _EN for w in words)
    if de + en < 8:
        return None
    return "de" if de > en * 1.3 else ("en" if en > de * 1.3 else "mix")


def cjk_leak(user_text: str, reply: str) -> bool:
    """CJK characters in a reply to a user who wrote none."""
    return bool(_CJK.search(reply or "")) and not _CJK.search(user_text or "")


def wrong_language(user_text: str, reply: str) -> bool:
    """A German question answered in English (the reverse is usually asked for)."""
    return language(user_text[:1500]) == "de" and language(reply) == "en"


def short(value: Any, limit: int = 4000) -> str:
    """Head and tail of a long text, marked like the staging packets."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n[...{len(text) - limit} chars cut...]\n{text[-half:]}"
