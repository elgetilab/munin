"""Token-aware chunks for the C4 arms, and how much text today's chunks lose."""
from __future__ import annotations

import re

OVERLAP = 0.1   # as today: 50 of 512
_BREAKS = (re.compile(r"\n\s*\n"), re.compile(r"\n|(?<=[.!?])\s+"), re.compile(r"\s+"))


def _spans(tokenizer, text: str, special: bool = False) -> list[tuple[int, int]]:
    enc = tokenizer(text, add_special_tokens=special, return_offsets_mapping=True, verbose=False)
    return [tuple(o) for o in enc["offset_mapping"]]


def chunk_tokens(text: str, tokenizer, limit: int) -> list[str]:
    """Slices of the text with at most `limit` tokens. Each ends at the last
    paragraph break in its second half, else at a line or sentence end, else
    between words. The next one repeats about a tenth of it."""
    text = re.sub(r"\r\n?", "\n", text or "").strip()
    spans = [s for s in _spans(tokenizer, text) if s[1] > s[0]]
    out: list[str] = []
    first = 0
    while first < len(spans):
        start = spans[first][0]
        last = min(first + limit, len(spans))
        end = spans[last - 1][1]
        if last < len(spans):
            half = spans[first + limit // 2][0]
            for br in _BREAKS:
                cuts = [m.start() for m in br.finditer(text, half, min(end + 1, len(text)))]
                if cuts:
                    end = cuts[-1]
                    break
        out.append(text[start:end].strip())
        while last > first + 1 and spans[last - 1][1] > end:
            last -= 1
        if last >= len(spans):
            break
        # Step back for the overlap, then forward to the start of a word.
        back = max(first + 1, last - int(limit * OVERLAP))
        while back < last and not re.search(r"\s", text[spans[back][0] - 1:spans[back][0] + 1]):
            back += 1
        first = back
    return [c for c in out if c]


def room(tokenizer, max_tokens: int, prefix: str) -> int:
    """Tokens left for text. Two are kept free, because a slice can split into
    one token more than the same place inside the whole text."""
    return max_tokens - len(_spans(tokenizer, prefix, special=True)) - 2


def lost(tokenizer, max_tokens: int, prefix: str, chunk: str) -> int:
    """Characters at the end of the chunk that the encoder never sees."""
    spans = _spans(tokenizer, prefix + chunk, special=True)
    if len(spans) <= max_tokens:
        return 0
    seen = spans[max_tokens - 2][1]   # the last place is the end marker
    return len(prefix + chunk) - seen


def cut_report(tokenizer, max_tokens: int, prefix: str, chunks: list[dict]) -> dict:
    """`chunks`: dicts with text and labels. How many are cut, per label value."""
    out: dict[str, dict] = {}
    for c in chunks:
        gone = lost(tokenizer, max_tokens, prefix, c["text"])
        size = len(_spans(tokenizer, c["text"]))
        labels = ["all"] + [f"{k}={v}" for k, v in c.items() if k != "text" and v]
        for name in labels:
            r = out.setdefault(name, {"chunks": 0, "cut": 0, "chars": 0, "chars_lost": 0, "tokens": 0, "max_tokens": 0})
            r["chunks"] += 1
            r["cut"] += gone > 0
            r["chars"] += len(c["text"])
            r["chars_lost"] += gone
            r["tokens"] += size
            r["max_tokens"] = max(r["max_tokens"], size)
    return out
