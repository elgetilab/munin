"""Pure scoring for the document-search track. No services, no model."""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

KS = (5, 10)


def norm(s: str) -> str:
    """Letters and digits only, lower case. Extraction moves spaces, line
    breaks, hyphens and cell borders around; none of that is a wrong answer."""
    return re.sub(r"[\W_]+", "", (s or "").lower().replace("ß", "ss"))


def contains(text: str, quote: str, *, fuzzy: bool = False) -> bool:
    """Is the quote in the text? `fuzzy` (scans only) accepts OCR slips: at
    least 90% of the quote, in order, within a window of its own length."""
    t, q = norm(text), norm(quote)
    if q in t:
        return True
    if not fuzzy or not t or not q:
        return False
    m = SequenceMatcher(None, t, q, autojunk=False)
    a = m.find_longest_match(0, len(t), 0, len(q))
    lo = max(0, a.a - a.b - 5)
    window = t[lo:lo + len(q) + 10]
    got = sum(b.size for b in SequenceMatcher(None, window, q, autojunk=False).get_matching_blocks())
    return got >= 0.9 * len(q)


def rank_file(hits: list[dict], file: str) -> int | None:
    """Rank of the right file among the distinct files, 1 = first."""
    seen: list[str] = []
    for h in hits:
        if h["filename"] not in seen:
            seen.append(h["filename"])
            if h["filename"] == file:
                return len(seen)
    return None


def rank_passage(hits: list[dict], file: str, quote: str, fuzzy: bool) -> int | None:
    """Rank of the first passage from the right file that holds the quote."""
    for i, h in enumerate(hits, 1):
        if h["filename"] == file and contains(h["content"], quote, fuzzy=fuzzy):
            return i
    return None


def visible(tool_message: str, file: str, quote: str, fuzzy: bool) -> bool:
    """Does the model still see the answer once the tool result was cut?"""
    try:
        d = json.loads(tool_message)
    except ValueError:
        return False
    if isinstance(d, dict) and isinstance(d.get("results"), list):
        return rank_passage([{"filename": r.get("filename"), "content": r.get("content") or ""}
                             for r in d["results"] if isinstance(r, dict)], file, quote, fuzzy) is not None
    return contains(tool_message, quote, fuzzy=fuzzy)


def score_one(q: dict, hits: list[dict], tool_message: str, chunks: list[str]) -> dict:
    """`hits`: the ranked passages. `tool_message`: what the model gets from a
    default call. `chunks`: every indexed passage of the right file."""
    fuzzy = q["format"] == "scan"
    f, p = rank_file(hits, q["file"]), rank_passage(hits, q["file"], q["quote"], fuzzy)
    out = {"indexed": float(any(contains(c, q["quote"], fuzzy=fuzzy) for c in chunks))}
    for name, r in (("file", f), ("passage", p)):
        for k in KS:
            out[f"{name}_recall@{k}"] = float(r is not None and r <= k)
        out[f"{name}_mrr"] = 1.0 / r if r else 0.0
    out["visible"] = float(visible(tool_message, q["file"], q["quote"], fuzzy))
    return out


SLICES = ("group", "type", "format")


def slices(questions: list[dict]) -> dict[str, list[str]]:
    """{'all': ids, 'group=de': ids, 'type=table': ids, ...}"""
    out = {"all": [q["id"] for q in questions]}
    for key in SLICES:
        for v in sorted({q[key] for q in questions}):
            out[f"{key}={v}"] = [q["id"] for q in questions if q[key] == v]
    return out
