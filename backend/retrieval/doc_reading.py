"""Exact search in the stored texts of uploaded documents, and reading one in parts.

Both work on what docparse stored, which is all of a document's text, also what is not in
the search index. Nothing here decides who may see a document: the callers asked
document_access before.

What counts as the same in an exact search (the phrase is text, never a pattern):
  * capital and small letters, and the spellings that doc_keywords.fold makes equal:
    ä and ae, ß and ss, é and e, the ligature ﬁ and fi, ₂ and 2;
  * all kinds of dashes, and all kinds of quotation marks;
  * any white space, so a phrase may go over the end of a line or a page;
  * a word divided at a line end, with its hyphen or without: "Mess-/wert" is found as
    Messwert and "LP-/2201" as LP-2201.
A phrase is also found inside a longer word (Messwert in Messwerte), but a number not
inside a longer number (220 is not in 2201).
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from bisect import bisect_right
from functools import lru_cache
from itertools import accumulate
from typing import Callable, Iterable, Iterator, NamedTuple, Optional

import docparse
from doc_keywords import fold

MAX_PHRASE = 200
WINDOW = 50_000     # characters searched at once: a single call of re holds up all other threads
CONTEXT = 100       # characters shown before and after a place

_ALIKE = str.maketrans({**dict.fromkeys("\u200b\u200c\u200d\u2060\ufeff", ""),       # without a shape
                        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
                        **dict.fromkeys("\u2018\u2019\u201a\u201b\u2032\u00b4`", "'"),
                        **dict.fromkeys("\u201c\u201d\u201e\u201f\u00ab\u00bb", '"')})
_LETTER = re.compile("[^\u0300-\u036f][\u0300-\u036f]*|[\u0300-\u036f]")    # with its separate accents
_LINE_END = r"-[^\S\n]{0,9}\n\s{0,40}"


@lru_cache(maxsize=8192)
def _fold(letter: str) -> str:
    # The dashes first: fold would leave them, and turn the accent mark into a space.
    return fold(letter.translate(_ALIKE))


class _Table(dict):
    """For str.translate, filled as characters turn up."""
    def __missing__(self, code: int) -> str:
        self[code] = out = _fold(chr(code))
        return out


_TABLE = _Table()


def folded(text: str) -> str:
    return _folded(text)[0]


def _folded(text: str) -> tuple[str, Callable[[int], int]]:
    """The text in its one spelling, and where a place in it is in the original."""
    if text.isascii():
        return text.lower().replace("`", "'"), lambda at: at
    if unicodedata.is_normalized("NFC", text):
        letters: Iterable[str] = text
        out = text.translate(_TABLE)
    else:
        letters = _LETTER.findall(text)
        out = "".join(map(_fold, letters))
    ends: list[int] = []        # only made when something was found

    def original(at: int) -> int:
        if not ends:
            ends.extend(accumulate(len(_fold(c)) for c in letters))
            originals.extend(accumulate(map(len, letters), initial=0))
        return originals[bisect_right(ends, at)]
    originals: list[int] = []
    return out, original


class Wanted(NamedTuple):
    pattern: re.Pattern
    span: int       # no match is longer


def wanted(phrase: str) -> Wanted:
    """Raises ValueError with a sentence for the model."""
    phrase = " ".join(folded(phrase).split())
    if len(phrase) > 2 and phrase[0] == phrase[-1] == '"':
        phrase = phrase[1:-1].strip()
    if not any(c.isalnum() for c in phrase):
        raise ValueError("the exact search needs a word, number, code or phrase in `query`")
    if len(phrase) > MAX_PHRASE:
        raise ValueError(f"the exact search takes at most {MAX_PHRASE} characters: use a shorter part of the phrase")
    out, before = [r"(?<!\d)" if phrase[0].isdigit() else ""], " "
    for c, after in zip(phrase, phrase[1:] + "."):
        if before.isalnum() and c.isalnum():
            out.append(rf"(?:\xad\s{{0,40}}|{_LINE_END})?")
        # Before a space only the dash itself: two parts that can take the same white space
        # double the work with every "- ", and nothing stops a single call of re.
        out.append(r"\s{1,40}" if c == " " else rf"(?:{_LINE_END}|-)" if c == "-" and after != " " else re.escape(c))
        before = c
    return Wanted(re.compile("".join(out) + (r"(?!\d)" if before.isdigit() else "")), 60 * len(phrase))


class Places:
    """Names the page, heading and sheet of a place in ``doc.text()``."""

    def __init__(self, doc: docparse.Parsed):
        self.blocks = doc.blocks
        self.starts = list(accumulate((len(b.text) + 2 for b in doc.blocks), initial=0))[:-1]

    def number(self, at: int) -> int:
        return max(0, bisect_right(self.starts, at) - 1)

    def name(self, at: int) -> dict:
        block = self.blocks[self.number(at)]
        # The block of a heading names the heading before it.
        heading = block.text[:docparse.MAX_HEADING] if block.kind == "heading" else block.heading
        return {k: v for k, v in (("page", block.page), ("sheet", block.sheet), ("heading", heading)) if v is not None}

    def page_of(self, a: int, b: int) -> tuple[int, int]:
        """The text around from ``a`` to ``b`` that is on the same page or sheet, as far as needed."""
        first, last = self.number(a), self.number(b - 1)

        def same(x: int, y: int) -> bool:
            return (self.blocks[x].page, self.blocks[x].sheet) == (self.blocks[y].page, self.blocks[y].sheet)
        while first and self.starts[first] > a - CONTEXT and same(first, first - 1):
            first -= 1
        while last + 1 < len(self.blocks) and self.starts[last + 1] < b + CONTEXT and same(last, last + 1):
            last += 1
        return self.starts[first], self.starts[last] + len(self.blocks[last].text)


def find(doc: docparse.Parsed, phrase: Wanted, keep: int, until: float) -> tuple[int, list[dict], bool]:
    """How often the phrase is there, the first ``keep`` places, and whether the search
    came to the end before ``until`` (time.monotonic). BLOCKING."""
    text = doc.text()
    count, spans, done = 0, [], 0
    for start in range(0, len(text), WINDOW):
        if time.monotonic() > until:
            break
        left = max(0, start - 1)        # the pattern looks at the character before
        piece, original = _folded(text[left:start + WINDOW + phrase.span])
        for m in phrase.pattern.finditer(piece, len(folded(text[left:start]))):
            at = left + original(m.start())
            if at >= start + WINDOW:
                break
            if at < done:       # reaches in from the window before
                continue
            done = left + original(m.end() - 1) + 1
            count += 1
            if len(spans) < keep:
                spans.append((at, done))
    else:
        start = len(text)
    where = Places(doc) if spans else None
    return count, [{**where.name(a), **_snippet(text, a, b, where)} for a, b in spans], start >= len(text)


def _snippet(text: str, a: int, b: int, where: Places) -> dict:
    """The words around a place, on its own page. ``start`` is where they begin, to read
    on from there."""
    first, last = where.page_of(a, b)
    left, right = max(first, a - CONTEXT), min(last, b + CONTEXT)
    if left > first and (space := re.search(r"\s", text[left:a])):
        left += space.end()
    if right < last and (spaces := list(re.finditer(r"\s", text[b:right]))):
        right = b + spaces[-1].start()
    return {"start": left, "content": " ".join(text[left:right].split())}


def search(docs: dict[str, str], load: Callable[[str], Optional[docparse.Parsed]], phrase: Wanted,
           keep: int, until: float) -> Iterator[tuple[str, dict]]:
    """``docs``: {id: stored file}. For each, what was found or why it was not searched
    (``skipped``). One text is in memory at a time. BLOCKING."""
    for doc_id, path in docs.items():
        ext = os.path.splitext(path)[1].lower()
        if ext not in docparse.EXTENSIONS:
            yield doc_id, {"skipped": "no_text"}
        elif time.monotonic() > until:
            yield doc_id, {"skipped": "time"}
        elif (doc := load(path)) is None:
            yield doc_id, {"skipped": "not_read"}
        elif not doc.blocks:
            yield doc_id, {"skipped": "no_text" if doc.status == "ok" else "not_readable"}
        else:
            count, places, complete = find(doc, phrase, keep, until)
            yield doc_id, {"count": count, "places": places, "complete": complete, "about": doc.header()}


# ==============================================================================
# Reading in parts
# ==============================================================================

def _cost(text: str) -> list[int]:
    """The size of each beginning of the text in the JSON the model gets."""
    return list(accumulate(1 if " " <= c <= "~" and c not in '"\\' else len(json.dumps(c)) - 2 for c in text))


def _cut(text: str, room: int) -> int:
    """How much of the text fits, up to the end of a paragraph, line, sentence or word."""
    fits = bisect_right(_cost(text[:max(0, room)]), room)
    if fits >= len(text):
        return len(text)
    for end in ("\n\n", "\n", ". ", " "):
        at = text.rfind(end, fits // 2, fits)
        if at > 0:
            return at + len(end)
    return fits


def page_start(doc: docparse.Parsed, page: int) -> Optional[int]:
    """Where the page begins, or the next one with text. None: there is none."""
    where = Places(doc)
    return next((s for s, b in zip(where.starts, doc.blocks) if b.page and b.page >= page), None)


def part(doc: docparse.Parsed, start: int, room: int) -> tuple[str, int]:
    """The text from ``start`` on, as much as fits into ``room`` characters of JSON, and
    where it ends. A line in brackets says where a page or a sheet begins."""
    text, where = doc.text(), Places(doc)
    out, at, said = [], start, (None, None)
    for n in range(where.number(start), len(doc.blocks)):
        block = doc.blocks[n]
        end = where.starts[n + 1] if n + 1 < len(doc.blocks) else len(text)
        mark = ""
        if (block.page, block.sheet) != said and (block.page or block.sheet):
            mark = f"[page {block.page}]\n" if block.page else f"[sheet {block.sheet}]\n"
        said = (block.page, block.sheet)
        piece = text[at:end]
        size = _cut(piece, room - len(json.dumps(mark)))
        if size < len(piece) and out and size < 200:
            break       # rather than a few words of the next page
        out += [mark, piece[:size]]
        at += size
        room -= len(json.dumps(mark + piece[:size]))
        if size < len(piece):
            break
    return "".join(out).rstrip(), at
