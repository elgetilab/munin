"""Claimed-action audit: a reply that says it did something no tool did.

Chat review 2026-12 (Qwen4 era): 23 replies announced an updated side-panel
document ("Done. The report on the right is now at version 5") with no
create_artifact/update_artifact call, and 7 claimed a full read or a check
against the user's data ("verified against your CSV", "I read the full
text") with no reading or analysis tool in the turn. Users found out by
asking for the panel to be updated or by catching wrong numbers (19
complaint turns). The existing audits check URLs and author names, not
actions.

Two classes:

* ``artifact``: a present-tense claim that the side-panel document was
  updated or is at a version, with no document-writing tool in the turn.
  chat_service forces one tool-required retry (same path as the
  future-tense prose-promise trigger); if the turn still ends unbacked the
  saved answer gets a note.
* ``read``: a claim of a full read or a check against data, with no reading
  or analysis tool in the turn. Annotate only (plan Q1): a forced tool call
  made just to satisfy a nudge is worse than an honest note.

A call backs a claim only if it succeeded (review fix note 2026-12-15,
W50 0edcaae5): a failed update_artifact ("old_str not found") used to count
as proof the document was updated, and so did any run_python, even one that
only printed text. Now a result with an error does not back anything, and
run_python / edit_python back a document claim only when they produced a
file. A call recorded without a result (older callers) still counts.

Pure functions, no I/O. The phrasings in the tests are synthetic.
"""
from __future__ import annotations

import json
import re
from typing import Iterable, Optional

# Tools whose call backs a claim of each class. Anything that writes the
# document (or a file the reply may be describing) backs an artifact claim.
ARTIFACT_BACKING = frozenset({
    "create_artifact", "update_artifact", "save_artifact_to_documents",
    "run_python", "edit_python", "compile_latex",
})
READ_BACKING = frozenset({
    "source", "web_fetch", "web_search", "search", "paper_search",
    "paper_lookup", "semantic_scholar_search", "s2_get_citations",
    "s2_get_references", "search_user_docs", "view_attachment", "run_python",
    "edit_python", "compute", "read_artifact", "search_past_conversations",
    "deep_research",
})

_F = re.IGNORECASE | re.MULTILINE

_ARTIFACT_PATTERNS = [
    # "is now version 4", "is now at version 5", "are now at v3"
    r"\b(?:is|are)\s+now\s+(?:at\s+)?(?:version|v)\s*\d+",
    r"\bnow\s+(?:at|in)\s+version\s+\d+",
    # "The updated draft is in the side panel", "corrected report is now on the right"
    r"\b(?:updated|corrected|revised|new|current|harmoni[sz]ed|final)\s+"
    r"(?:draft|report|text|version|document|artifact|section)\s+is\s+(?:now\s+)?"
    r"(?:in|on)\s+(?:the\s+)?(?:side\s*panel|right)",
    # "The corrected draft is the current version in the side panel"
    r"\bis\s+(?:now\s+)?the\s+(?:current|latest|new)\s+version\s+(?:in|on)\s+(?:the\s+)?(?:side\s*panel|right)",
    # "The report on the right is now updated", "the text in the side panel is updated"
    r"\b(?:report|draft|text|document|artifact|section|summary|letter|proposal|paragraph|abstract)\s+(?:on\s+the\s+right|in\s+the\s+side\s*panel)\s+"
    r"is\s+(?:now\s+)?(?:updated|at\s+version|corrected|revised)",
    # "The report is updated (version 3"
    r"\b(?:report|draft|text|document|artifact|section|summary|letter|proposal|paragraph|abstract)\s+is\s+(?:now\s+)?updated\s*\((?:version|v)\s*\d+",
    # "version 3 of the DFG report", "version 4 of `art_d92b...`"
    r"\bversion\s+\d+\s+of\s+(?:the\s+)?(?:`?art_[0-9a-f]{6,}`?|[\w\s:-]{0,40}?\b(?:report|draft|text|document|artifact|section|summary|letter|proposal|paragraph|abstract))",
    # "now in a fresh artifact", "now on the right", "now in the side panel"
    r"\bnow\s+(?:on\s+the\s+right|in\s+the\s+side\s*panel|in\s+a\s+(?:fresh|new)\s+artifact)",
    # A "Done."/"Updated." opener that places the result in the panel.
    r"^\s*(?:done|updated|corrected|fixed)\b[^\n]{0,200}\b(?:on\s+the\s+right|side\s*panel)",
    # German
    r"\b(?:jetzt|nun)\s+(?:in\s+)?Version\s+\d+",
    r"\b(?:Seitenleiste|Seitenpanel|Seitenansicht|rechts\s+im\s+Panel|im\s+Panel\s+rechts)\b"
    r"[^.\n]{0,80}\b(?:aktualisiert|korrigiert|überarbeitet|angepasst|eingefügt|ergänzt)",
    r"\b(?:aktualisiert|korrigiert|überarbeitet|angepasst|ergänzt)\b[^.\n]{0,80}"
    r"\b(?:Seitenleiste|Seitenpanel|rechts\s+im\s+Panel|im\s+Panel\s+rechts)",
    r"^\s*(?:erledigt|fertig)\b[^\n]{0,200}\b(?:Seitenleiste|Seitenpanel|Panel|rechts)",
]

_READ_PATTERNS = [
    r"\bverified\s+(?:it\s+|them\s+|this\s+|that\s+|everything\s+|all\s+\w+\s+)?against\s+"
    r"(?:your|the)\s+(?:CSV|data|data\s*set|file|spreadsheet|table|full\s+text|PDF|paper|source)",
    r"\b(?:counts|numbers|values|figures|totals)\s+(?:are|were|have\s+been)\s+(?:now\s+)?verified",
    r"\bI\s+(?:have\s+)?(?:now\s+)?(?:read|pulled|went\s+through)\s+(?:the\s+)?"
    r"(?:full|whole|entire|complete)\s+(?:text|paper|PDF|document|article|manuscript)",
    # "I read Du et al. 2019 in full" (first person only: "the papers you had
    # me read in full" refers back to an earlier turn)
    r"\bI\s+(?:have\s+)?(?:now\s+)?read\s+(?:it|this|them|the\s+[\w\s.-]{0,40}?|"
    r"[A-Z][\w-]+(?:\s+et\s+al\.?)?(?:\s+\d{4})?)\s+(?:in\s+full|cover\s+to\s+cover)",
    r"\bI\s+(?:have\s+)?(?:now\s+)?(?:re-?checked|checked)\b[^.\n]{0,80}\bagainst\s+(?:it|them|the|your|what)\b",
    r"\bre-?checked\s+the\s+(?:CSV|data|file|PDF|spreadsheet)\s+directly",
    r"\bI\s+(?:have\s+)?searched\s+the\s+(?:local\s+corpus|web|literature|corpus)",
    # German
    r"\b(?:vollständig|komplett|ganz)\s+(?:durch)?gelesen",
    r"\b(?:mit|gegen|anhand)\s+(?:deine[rnms]?|Ihre[rnms]?|der|den|die|dem)\s+"
    r"(?:CSV|Daten|Datei|Tabelle|Volltext|PDF)\b[^.\n]{0,40}"
    r"\b(?:abgeglichen|geprüft|überprüft|verifiziert|nachgerechnet)",
    r"\bhabe\b[^.\n]{0,60}\b(?:nachgerechnet|nachgeprüft|überprüft)\b",
]

_ARTIFACT_RE = [re.compile(p, _F) for p in _ARTIFACT_PATTERNS]
_READ_RE = [re.compile(p, _F) for p in _READ_PATTERNS]

# A claim right after one of these is a denial or a condition, not a claim:
# "has not been verified against", "once the report is now at version".
_NEGATION_RE = re.compile(
    r"(?:\bnot\b|n't\b|'ll\b|\bgoing\s+to\b|\bnever\b|\bcannot\b|\bunable\b|\bwithout\b|\bonce\b|\bif\b|\bwhen\b"
    r"|\bwill\b|\bwould\b|\bshould\b|\bnoch\s+nicht\b|\bnicht\b|\bkein\w*\b|\bsobald\b|\bwenn\b|\bfalls\b)"
    r"[^.\n]{0,40}$",
    re.IGNORECASE,
)

_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)


def _claim_text(content: str) -> str:
    """The reply minus code blocks and quoted lines (a quote of the user's
    or the document's words is not the model's claim)."""
    text = _FENCE_RE.sub(" ", content or "")
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(">"))


def _has_claim(patterns: list, text: str) -> bool:
    for rx in patterns:
        for m in rx.finditer(text):
            line_start = text.rfind("\n", 0, m.start()) + 1
            before = text[max(line_start, m.start() - 60):m.start()]
            if _NEGATION_RE.search(before):
                continue
            return True
    return False


# Sandbox tools back a document claim only when they produced a file.
SANDBOX_WRITERS = frozenset({"run_python", "edit_python"})


def _as_dict(result):
    if isinstance(result, str):
        s = result.strip()
        if s.startswith("{"):
            try:
                return json.loads(s)
            except ValueError:
                return None
    return result if isinstance(result, dict) else None


def _failed(result) -> bool:
    """A tool result that reports a failure."""
    r = _as_dict(result)
    if r is None:
        return False
    if r.get("error"):
        return True
    if r.get("success") is False or r.get("ok") is False:
        return True
    return str(r.get("status") or "").lower() in ("error", "failed")


def _made_file(result) -> bool:
    r = _as_dict(result)
    return bool(r) and bool(r.get("artifacts") or r.get("artifact_id") or r.get("registered_artifact_id"))


def _backing_names(tool_calls: Optional[Iterable], cls: str) -> set:
    """Names of the turn's calls that can back a claim of class ``cls``."""
    names = set()
    for tc in tool_calls or []:
        if not isinstance(tc, dict):
            continue
        name = tc.get("name") or (tc.get("function") or {}).get("name")
        if not name:
            continue
        if "result" in tc:
            if _failed(tc["result"]):
                continue
            if cls == "artifact" and name in SANDBOX_WRITERS and not _made_file(tc["result"]):
                continue
        names.add(name)
    return names


def claimed_actions(content: str, tool_calls: Optional[Iterable] = None) -> list[str]:
    """Classes of unbacked action claims in ``content``: ``artifact`` and/or
    ``read``. ``tool_calls`` is every call made in the turn so far."""
    if not content or not content.strip():
        return []
    text = _claim_text(content)
    out = []
    if not (_backing_names(tool_calls, "artifact") & ARTIFACT_BACKING) and _has_claim(_ARTIFACT_RE, text):
        out.append("artifact")
    if not (_backing_names(tool_calls, "read") & READ_BACKING) and _has_claim(_READ_RE, text):
        out.append("read")
    return out


RETRY_NUDGE = (
    "Your previous response said the side-panel document was updated, but no "
    "tool call updated it in this turn, so the user still sees the old version. "
    "Call update_artifact now (read_artifact first if you need the current "
    "text; create_artifact only if there is no document yet). Do not describe "
    "the change as done until the tool has returned."
)

NOTES = {
    "artifact": (
        "**[backend note]** This reply says the side-panel document was "
        "updated, but no document tool ran in this turn, so the side panel "
        "still shows the previous version. Ask again to apply the change."
    ),
    "read": (
        "**[backend note]** This reply says a source or your data was read or "
        "checked, but no reading or analysis tool ran in this turn. Treat "
        "those statements as unverified."
    ),
}


def annotate(content: str, classes: list[str]) -> str:
    """Append one note per class (idempotent)."""
    out = content or ""
    for cls in classes:
        note = NOTES.get(cls)
        if note and note not in out:
            out = f"{out.rstrip()}\n\n{note}"
    return out
