"""How much text the encoder never sees, because a passage is longer than it reads."""
from __future__ import annotations

from doc_chunks import token_spans


def lost(tokenizer, max_tokens: int, prefix: str, chunk: str) -> int:
    """Characters at the end of the chunk that the encoder never sees."""
    spans = token_spans(tokenizer, prefix + chunk, special=True)
    if len(spans) <= max_tokens:
        return 0
    seen = spans[max_tokens - 2][1]   # the last place is the end marker
    return len(prefix + chunk) - seen


def cut_report(tokenizer, max_tokens: int, prefix: str, chunks: list[dict]) -> dict:
    """`chunks`: dicts with text and labels. How many are cut, per label value."""
    out: dict[str, dict] = {}
    for c in chunks:
        gone = lost(tokenizer, max_tokens, prefix, c["text"])
        size = len(token_spans(tokenizer, c["text"]))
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
