"""
Outline of a long attached document (small-context harness, Phase 2.3).

An attached document used to be inlined into the user message up to about
15k tokens, a quarter of Sage-A1.5's window, and it stayed in every later
turn. Above ``outline_threshold()`` tokens the message now carries the
document's beginning and an outline (headings with their first line); the
model reads the rest through ``source`` with a ``document_id`` ref, in that
agent's own context, or ``search_user_docs``.

A request that needs the whole text in the answer (translate, proofread,
rewrite...) still gets it inlined as before (``whole_document_request``):
an outline cannot be translated.
"""
from __future__ import annotations

import os
import re

import outside_text

# Requests whose answer is the document itself, transformed. English and
# German, as typed by the users. Matching is on the typed text only.
_WHOLE_DOC_RE = re.compile(
    r"\b("
    r"translat\w*|übersetz\w*|uebersetz\w*"
    r"|proof-?read\w*|copy-?edit\w*|lektor\w*|korrektur\w*|korrigier\w*"
    r"|rewrit\w*|re-write\w*|paraphras\w*|umschreib\w*|umformulier\w*"
    r"|rephras\w*|reword\w*|polish\w*|überarbeit\w*|ueberarbeit\w*"
    r"|reformat\w*|convert\w*|konvertier\w*|umwandel\w*"
    r"|grammar|spelling|typos?|rechtschreib\w*|grammatik"
    r"|line[- ]by[- ]line|word[- ]for[- ]word|verbatim|wörtlich"
    r"|(whole|entire|complete|full)\s+(document|text|file|paper|manuscript|thing)"
    r"|(ganze[nmrs]?|gesamte[nmrs]?|vollständige[nmrs]?)\s+(dokument|text|datei|manuskript)"
    r")\b",
    re.IGNORECASE,
)


def whole_document_request(typed: str) -> bool:
    """True when the user's request needs the full text in the prompt."""
    return bool(_WHOLE_DOC_RE.search(typed or ""))


def outline_threshold() -> int:
    """MUNIN_DOC_OUTLINE_TOKENS (default 8000). 0 turns outlining off."""
    try:
        return max(0, int(os.getenv("MUNIN_DOC_OUTLINE_TOKENS", "8000")))
    except ValueError:
        return 8000


_SECTION_WORDS = (
    "abstract", "summary", "introduction", "background", "methods", "materials",
    "materials and methods", "experimental", "results", "discussion",
    "results and discussion", "conclusion", "conclusions", "outlook",
    "references", "bibliography", "acknowledgements", "acknowledgments",
    "appendix", "supplementary", "supporting information",
    "zusammenfassung", "einleitung", "methoden", "ergebnisse", "diskussion",
    "fazit", "literatur", "literaturverzeichnis", "anhang", "danksagung",
)
_NUMBERED_RE = re.compile(r"^(\d{1,2}(\.\d{1,2}){0,3}\.?|[IVX]{1,5}\.|[A-H]\.)\s+\S")
_MD_RE = re.compile(r"^#{1,6}\s+\S")


def _is_heading(line: str) -> bool:
    s = line.strip()
    if not (2 < len(s) <= 90) or s.endswith((",", ";")):
        return False
    if _MD_RE.match(s):
        return True
    low = re.sub(r"^[\d.\sIVX]+", "", s).strip(" :").lower()
    if low in _SECTION_WORDS:
        return True
    words = s.split()
    if _NUMBERED_RE.match(s) and len(words) <= 12 and not s.endswith("."):
        return any(c.isalpha() for c in s) and s[len(words[0]):].strip()[:1].isupper()
    letters = [c for c in s if c.isalpha()]
    return (len(letters) >= 4 and all(c.isupper() for c in letters)
            and len(words) <= 10 and not s.endswith("."))


def _first_line(lines: list[str], start: int, cap: int) -> str:
    for ln in lines[start:start + 12]:
        t = ln.strip()
        if t and not _is_heading(t):
            return t[:cap] + (" ..." if len(t) > cap else "")
    return ""


def outline(text: str, head_chars: int = 1500, max_chars: int = 5000,
            line_chars: int = 160) -> tuple[str, str]:
    """``(beginning, outline)``: the beginning of ``text`` and one line per heading (with the first line
    under it), within about ``head_chars + max_chars`` characters. A text with
    no recognisable headings is outlined by position instead (the first line
    of each tenth)."""
    text = text or ""
    head = text[:head_chars].rstrip()
    if len(text) > head_chars:
        head += " ..."
    lines = text.splitlines()
    # Headings after the beginning shown above.
    pos, start_line = 0, 0
    for i, ln in enumerate(lines):
        if pos >= head_chars:
            start_line = i
            break
        pos += len(ln) + 1
    else:
        start_line = len(lines)
    entries = []
    for i in range(start_line, len(lines)):
        if _is_heading(lines[i]):
            first = _first_line(lines, i + 1, line_chars)
            entries.append(f"- {lines[i].strip()}" + (f": {first}" if first else ""))
    if len(entries) < 3:
        entries = []
        n = len(text)
        for k in range(1, 10):
            at = n * k // 10
            nl = text.find("\n", at)
            seg = text[(nl + 1 if 0 <= nl < at + 400 else at):].lstrip()
            first = seg.split("\n", 1)[0].strip()[:line_chars]
            if first:
                entries.append(f"- at {k * 10}%: {first}")
    body, used = [], 0
    for e in entries:
        if used + len(e) > max_chars:
            body.append(f"- ... {len(entries) - len(body)} more headings")
            break
        body.append(e)
        used += len(e) + 1
    return head, "\n".join(body)


def outline_block(filename_note: str, doc_id: str, text: str, n_tokens: int,
                  in_sandbox: bool) -> str:
    """The text block that stands in for a long attachment."""
    head, body = outline(text)
    reads = [
        f'source(refs=[{{"document_id": "{doc_id}"}}], mode="qa", question=...) '
        "answers a question from the full text",
        'mode="summary" summarises it, mode="findings" lists findings on a question',
        'mode="text" with "start" (a character) or "page" in refs shows the text itself, in parts',
        "search_user_docs finds passages",
    ]
    if in_sandbox:
        reads.append("the whole file is in the code sandbox for code")
    return (
        f"[Attached document: {filename_note}]\n"
        f"[This document is long (about {n_tokens:,} tokens), so only its beginning "
        f"and an outline are shown here. Read it with tools, do not guess its "
        f"content: {'; '.join(reads)}.]\n\n"
        + outside_text.mark(f"Beginning:\n{head}\n\nOutline:\n{body}")
    )
