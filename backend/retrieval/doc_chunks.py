"""Token-aware passages of an uploaded document, each with its place in it.

For the indexes with chunk_tokens (doc_index.py). The others use document_store.chunk_text,
which papers need as it is.
"""
from __future__ import annotations

import os
import re
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Callable, Iterator

import doc_keywords
import docparse

# Kept free for the line that by_message adds. It has at most docparse.MAX_HEADING characters,
# and nearly always fewer tokens than this; if not, the encoder leaves out the end of a passage.
TITLE_TOKENS = 64
MAX_MESSAGES = 500      # of one mail that are cut on their own: each makes a passage or more
OVERLAP = 0.1   # as chunk_text: 50 of 512
# The tokenizer returns a Python object per token. For a 20 MB text that would be a gigabyte
# at once, so longer ones are cut in pieces of this many characters, without an overlap there.
WINDOW = 200_000
_BREAKS = (re.compile(r"\n\s*\n"), re.compile(r"\n|(?<=[.!?])\s+"), re.compile(r"\s+"))


@dataclass(slots=True)
class Passage:
    """``place``: ``start`` and ``end`` in ``Parsed.text()``, ``page`` and ``page_end``,
    ``heading`` and ``sheet``, each only if it is known."""
    text: str
    place: dict = field(default_factory=dict)


def token_spans(tokenizer, text: str, special: bool = False) -> list[tuple[int, int]]:
    enc = tokenizer(text, add_special_tokens=special, return_offsets_mapping=True, verbose=False)
    return [tuple(o) for o in enc["offset_mapping"]]


def room(tokenizer, max_tokens: int) -> int:
    """Tokens left for text. Two are kept free, because a slice can split into
    one token more than the same place inside the whole text."""
    return max_tokens - len(token_spans(tokenizer, "", special=True)) - 2


def cut(text: str, tokenizer, limit: int) -> Iterator[tuple[int, int]]:
    """Slices with at most `limit` tokens. Each ends at the last paragraph break in
    its second half, else at a line or sentence end, else between words. The next one
    repeats about a tenth of it."""
    spans = [s for s in token_spans(tokenizer, text) if s[1] > s[0]]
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
        piece = text[start:end]
        if piece.strip():
            yield start + len(piece) - len(piece.lstrip()), start + len(piece.rstrip())
        while last > first + 1 and spans[last - 1][1] > end:
            last -= 1
        if last >= len(spans):
            break
        # Step back for the overlap, then forward to the start of a word.
        back = max(first + 1, last - int(limit * OVERLAP))
        while back < last and not re.search(r"\s", text[spans[back][0] - 1:spans[back][0] + 1]):
            back += 1
        first = back


def _windows(text: str) -> Iterator[tuple[int, int]]:
    start = 0
    while len(text) - start > WINDOW:
        end = text.rfind("\n", start + WINDOW // 2, start + WINDOW)
        end = end if end > 0 else start + WINDOW
        yield start, end
        start = end
    yield start, len(text)


def _stretches(doc: docparse.Parsed) -> list[tuple[int, int, docparse.Block]]:
    """Where each stretch without a difference between index_text() and text() starts in
    the two: a whole block, or one row of a table, because index_text() puts a blank line
    between rows."""
    out, in_index, in_text = [], 0, 0
    for block in doc.blocks:
        rows = block.text.split("\n") if block.kind == "table" else [block.text]
        for row in rows:
            out.append((in_index, in_text, block))
            in_index += len(row) + 2
            in_text += len(row) + 1
        in_text += 1
    return out


def split(doc: docparse.Parsed, tokenizer, max_tokens: int) -> list[Passage]:
    """The passages of a document, each at most ``max_tokens`` long with the marks that
    the encoder adds."""
    text = doc.index_text().replace("\r\n", " \n").replace("\r", "\n")   # keeps its length
    limit, stretches = room(tokenizer, max_tokens), _stretches(doc)
    starts = [s[0] for s in stretches]
    out = []
    for window, until in _windows(text):
        piece = text[window:until]
        window += len(piece) - len(piece.lstrip())
        for start, end in cut(piece.strip(), tokenizer, limit):
            start, end = window + start, window + end
            a = stretches[bisect_right(starts, start) - 1]
            b = stretches[bisect_right(starts, end - 1) - 1]
            own = a[2].kind == "heading"    # Block.heading is the one before the block
            place = {"start": a[1] + start - a[0], "end": b[1] + end - b[0],
                     "page": a[2].page, "page_end": b[2].page,
                     "heading": a[2].text[:docparse.MAX_HEADING] if own else a[2].heading,
                     "sheet": a[2].sheet}
            out.append(Passage(text[start:end], {k: v for k, v in place.items() if v is not None}))
    return out


def _pieces(line: str, count: Callable[[str], int], limit: int) -> Iterator[tuple[int, str]]:
    """The line, in parts only if it does not fit. With the place of each in it."""
    if count(line) <= limit:
        yield 0, line
        return
    start = end = 0
    for word in re.finditer(r"\S+\s*", line):
        if end > start and count(line[start:word.end()]) > limit:
            yield start, line[start:end]
            start = end
        end = word.end()
        # One word that is too long. Not counted whole each time: it can have 100,000 characters.
        while end - start > 8 * limit or count(line[start:end]) > limit:
            yield start, line[start:start + limit // 2]
            start += limit // 2
    if start < end:
        yield start, line[start:end]


def split_rows(doc: docparse.Parsed, filename: str, count: Callable[[str], int], limit: int) -> list[Passage]:
    """The passages of a spreadsheet, for every index. A row is never cut if it fits. Each
    passage begins with the names of file and sheet and, inside a table, its title and header:
    a row alone does not say what its numbers are. ``count``: the size of a text, in the unit
    of ``limit``. ``start`` and ``end`` are the place of the rows, without what is repeated."""
    out: list[Passage] = []
    lines: list[str] = []
    place: dict = {}
    used = at = 0
    sheet, header = None, ""
    stem = os.path.splitext(filename)[0].replace("_", " ")
    share = limit // 4      # for each thing that is repeated, so that a row always has as much

    def close() -> None:
        nonlocal lines, used
        if lines:
            out.append(Passage("\n".join(lines), {k: v for k, v in place.items() if v is not None}))
        lines, used = [], 0

    def add(line: str, size: int) -> None:
        nonlocal used
        lines.append(line)
        used += size + 1

    for block in doc.blocks:
        if block.sheet != sheet:
            close()
        sheet = block.sheet
        if block.kind == "header" and used > 0.7 * limit:
            close()     # rather than a header without rows
        repeat = [r for r in (block.heading, header) if r and count(r) <= share] if block.kind == "table" else []
        name = next(p for _, p in _pieces(f"{stem}, sheet {sheet}" if sheet else stem, count, share))
        room = limit - sum(count(r) + 1 for r in (name, *repeat))
        for line in block.text.split("\n"):
            for offset, piece in _pieces(line, count, room):
                size = count(piece)
                if lines and used + size > limit:
                    close()
                if not lines:
                    for r in (name, *repeat):
                        add(r, count(r))
                    place = {"start": at + offset, "heading": block.heading, "sheet": sheet}
                add(piece, size)
                place["end"] = at + offset + len(piece)
            at += len(line) + 1
        at += 1
        header = block.text if block.kind == "header" else "" if block.kind != "table" else header
    close()
    return out


def by_message(doc: docparse.Parsed, cut: Callable[[docparse.Parsed], list[Passage]]) -> list[Passage]:
    """The passages of a mail. None spans two messages of a thread, and each says who wrote
    it, when and about what: the title of the message (Block.heading) goes before those that
    do not. ``start`` and ``end`` are the place of the text without the title. What comes
    after MAX_MESSAGES is cut like one text without a title."""
    messages: list[tuple[str, list]] = []
    for b in doc.blocks:
        if len(messages) <= MAX_MESSAGES and (not messages or messages[-1][0] != (b.heading or "")):
            messages.append((b.heading or "" if len(messages) < MAX_MESSAGES else "", []))
        messages[-1][1].append(b)
    out, at = [], 0
    for title, blocks in messages:
        message = docparse.Parsed("ok", blocks)
        for p in cut(message):
            if not set(doc_keywords.terms(title)) <= set(doc_keywords.terms(p.text)):
                p.text = f"{title}\n\n{p.text}"
            for end in ("start", "end"):
                if end in p.place:
                    p.place[end] += at
            out.append(p)
        at += len(message.text()) + 2
    return out


def joined(texts: list[str]) -> str:
    """The text that passages were cut from, for a document of which only these are left.
    Both splitters repeat the end of a passage at the start of the next one."""
    out = texts[0] if texts else ""
    for text in texts[1:]:
        # Below ten characters an equal end and start can be chance.
        shared = next((n for n in range(min(len(out), len(text), 2000), 9, -1) if out.endswith(text[:n])), 0)
        out += text[shared:] if shared else "\n\n" + text
    return out
