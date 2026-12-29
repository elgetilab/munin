"""Which rows of a spreadsheet go into the search, for every kind of file.

The rule: a row is taken as it stands, with its numbers, when a cell of it has words or
a name in it; in a table of more than SMALL rows only when fewer than REPEATS rows before
it had the same words. Rows of numbers and dates are not taken: the header above them is,
and a line that says how many rows there are. If a table does not fit, rows that differ from
others only in their numbering (P4720, P4721) give way to those with other words.

So a list of orders is searchable row by row, and an export of 100,000 measurements is one
or two passages. A row of more than WIDE cells gives only its words, each with the name of
its column. Nothing here is meant for calculating: that is what the file is for.

Tables end at an empty row. The first row without a number is the header, and so is a later
one that has more cells than every row above it: files often begin with a few lines about
the file. Tables side by side are read as one.
"""
from __future__ import annotations

import re
import time
from collections import Counter
from typing import Callable, Optional, Union

from . import Block, Parsed, table_row

SMALL = 1000
REPEATS = 20
WIDE = 20
# Characters. A file at the limit is about 400 passages, one of tiny sheets 800.
MAX_SHEET = 100_000
MAX_FILE = 200_000
A_SHEET = 250           # what a sheet counts beside its text: it begins a new passage

# A number as the file stores it, and the style that says how it is shown.
Number = tuple[str, int]
Cell = Union[str, Number]

_UNIT = r"(?:\s?[%‰€$£]|\s?°?[^\W\d_]{1,3}(?:/[^\W\d_]{1,3})?|\s[^\W\d_]{1,8}\.?(?:/[^\W\d_]{1,8})?)"
_NUMBER = re.compile(rf"[<>=~≈±]*\s*[-+−]?\s*[€$£]?\s?(?:\d[\d.,'’\u00a0\u202f]*|[.,]\d+)(?:[eE][-+]?\d+)?{_UNIT}?")
_TIME = r"\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:\s?[AaPp][Mm])?(?:Z|[+-]\d\d:?\d\d)?"
_DATE = re.compile(rf"(?:\d{{4}}-\d\d-\d\d|\d{{4}}/\d{{1,2}}/\d{{1,2}}|\d{{1,2}}\.\d{{1,2}}\.(?:\d{{4}}|\d\d)?|\d{{1,2}}/\d{{1,2}}/\d{{2,4}}"
                   rf"|\d\d-\d\d-\d{{4}}|\d{{1,2}}[ .-]+[^\W\d_]{{3,9}}\.?[ ,.-]+\d{{2,4}})(?:[T ,]\s*{_TIME})?|{_TIME}")
_YEAR = re.compile(r"(?:19|20)\d\d")
_NOTHING = {"nan", "na", "n/a", "inf", "-inf", "+inf", "true", "false", "wahr", "falsch", "null", "none"}
_DIGITS = re.compile(r"\d+")
_ERROR = re.compile(r"#[A-Z/0]+[!?]?")


def is_number(text: str) -> bool:
    """Also with a unit, and several of them in one cell. "Na" is sodium, not "no value"."""
    if text.lower() in _NOTHING and text != "Na" or _ERROR.fullmatch(text):
        return True
    if not any(c.isdigit() for c in text[:4]):
        return False
    return bool(_NUMBER.fullmatch(text)) or " " in text and all(map(_NUMBER.fullmatch, text.split()))


def is_words(text: str) -> bool:
    """Something to search for: two letters, or a number like C-038 or 4410-22. The
    wells of a plate, A1 to H12, are not."""
    if sum(map(str.isalpha, text[:40])) < 2 and sum(map(str.isalnum, text[:40])) < 4:
        return False
    return not is_number(text) and not _DATE.fullmatch(text)


def letters(column: int) -> str:
    """1 is A, 27 is AA."""
    out = ""
    while column > 0:
        column, rest = divmod(column - 1, 26)
        out = chr(65 + rest) + out
    return out


class _Table:
    def __init__(self, first: int, left: int):
        self.first, self.left = first, left     # the row and the column where it begins
        self.last, self.right = first, left
        self.header: list[str] = []
        self.names: dict[int, str] = {}
        self.most = 0           # cells in a row, so far
        self.count = 0          # rows below the header
        self.single = True      # no row has two cells: a title or notes
        self.rows: list[tuple[str, bool, bool]] = []    # are its words new, also without their digits
        self.size = self.rare_size = 0
        self.seen: Counter = Counter()
        self.shapes: Counter = Counter()
        self.comments: list[str] = []


class Taker:
    """Gets the rows of one sheet after the other and makes the blocks. ``show`` turns a
    number into its text, None when its format hides it."""

    def __init__(self, show: Callable[[Number], Optional[str]] = lambda n: n[0], until: float = float("inf")):
        self.show, self.until = show, until
        self.blocks: list[Block] = []
        self.hidden: Counter = Counter()
        self.cut = False
        self.size = 0
        self.sheet(None)

    def sheet(self, name: Optional[str], comments: Optional[dict] = None, merged: Optional[dict] = None,
              hidden_columns: frozenset = frozenset(), hidden: bool = False) -> None:
        """``comments``: {(row, column): text}. ``merged``: {(row, column): last row}, for
        cells merged downwards. ``hidden``: the whole sheet."""
        self.name, self.all_hidden, self.hidden_columns = name, hidden, hidden_columns
        self.before = len(self.blocks)
        self.room = min(MAX_SHEET, MAX_FILE - self.size)
        self.merged, self.open = merged or {}, {}
        self.comments: dict[int, dict[int, str]] = {}
        for (row, column), text in (comments or {}).items():
            self.comments.setdefault(row, {})[column] = text
        self.table: Optional[_Table] = None
        self.title: Optional[str] = None

    def late(self) -> bool:
        """The time is up. What was read stays."""
        if time.monotonic() <= self.until:
            return False
        self.cut = True
        return True

    def hide(self, value: Cell, why: str = "invisible") -> None:
        text = value if isinstance(value, str) else value[0]
        if count := len("".join(text.split())):
            self.hidden[why] += count

    # --- one row -----------------------------------------------------------------------

    def row(self, number: int, cells: list[tuple[int, Cell]], hidden: bool = False) -> None:
        """``cells``: (column, value) from left to right, columns count from 1."""
        if self.merged or self.open:
            cells = self._fill(number, cells)
        comments = self.comments.pop(number, {}) if self.comments else {}
        if hidden or self.all_hidden:
            for _, value in cells:
                self.hide(value)
            for text in comments.values():
                self.hide(text)
            return
        if self.hidden_columns:
            for column, value in cells:
                if column in self.hidden_columns:
                    self.hide(value)
            cells = [c for c in cells if c[0] not in self.hidden_columns]
        cells = [(c, v) for c, v in cells if not isinstance(v, str) or v and not v.isspace()]
        if cells:
            self._take(number, cells)
        for column, text in comments.items():
            if column in self.hidden_columns:
                self.hide(text)
            else:
                self._comment(number, column, text, cells)

    def _fill(self, number: int, cells: list) -> list:
        """A cell merged downwards stands in each of its rows, as in a DOCX. Only words:
        a sum over five rows is there once."""
        there = {c for c, _ in cells}
        for column, value in cells:
            if isinstance(value, str) and (last := self.merged.get((number, column))):
                self.open[column] = value, last
        more = []
        for column, (value, last) in list(self.open.items()):
            if number > last:
                del self.open[column]
            elif cells and column not in there:
                more.append((column, value))
        return sorted(cells + more, key=lambda c: c[0]) if more else cells

    def _take(self, number: int, cells: list) -> None:
        t = self.table
        if t is not None and number > t.last + 1:
            self.end()
            t = None
        words = [(c, " ".join(v.split())) for c, v in cells if isinstance(v, str)]
        if len(cells) > 1 and words and (t is None or len(cells) > t.most) and self._is_header(cells):
            if t is not None and t.header and not t.count and t.last == number - 1:
                pass            # a second line of the header, under merged cells for example
            else:
                self.end()
                t = None
            t = self.table = t or _Table(number, cells[0][0])
            t.header.append(self._line(t, cells))
            t.names.update(words)
            t.single, t.most, t.last = False, len(cells), number
            t.left, t.right = min(t.left, cells[0][0]), max(t.right, cells[-1][0])
            return
        if t is None:
            t = self.table = _Table(number, cells[0][0])
        t.last, t.most, t.count = number, max(t.most, len(cells)), t.count + 1
        t.left, t.right = min(t.left, cells[0][0]), max(t.right, cells[-1][0])
        t.single = t.single and len(cells) == 1
        if not words or t.rare_size > self.room:    # nothing to keep: only count it
            return
        full = t.size > self.room       # then only a rare row can still get a place
        new = rare = False
        words = [w for _, w in words if is_words(w)]
        for word in words:
            shape = _DIGITS.sub("0", word)
            t.shapes[shape] += 1
            rare = rare or t.shapes[shape] <= REPEATS
            if not full:
                t.seen[word] += 1
                new = new or t.seen[word] <= REPEATS
        if rare or new or words and t.count <= SMALL and not full:
            line = self._line(t, cells)
            t.rows.append((line, new or rare, rare))
            t.size += len(line) + 1 if new or rare else 0
            t.rare_size += len(line) + 1 if rare else 0

    def _is_header(self, cells: list) -> bool:
        """No number but a year, and not only dates."""
        texts = [v.strip() if isinstance(v, str) else self.show(v) or "" for _, v in cells]
        plain = [bool(_DATE.fullmatch(v) or _YEAR.fullmatch(v)) for v in texts]
        return not all(plain) and all(p or not is_number(v) for p, v in zip(plain, texts))

    def _line(self, t: _Table, cells: list) -> str:
        if len(cells) > WIDE or cells[-1][0] - min(t.left, cells[0][0]) > 2 * WIDE:
            out = []
            for column, value in cells:
                if isinstance(value, str) and not is_number(value.strip()):
                    name = t.names.get(column) if out else None     # the first one names the row
                    out.append((f"{name}: " if name else "") + " ".join(value.split()))
            return " | ".join(out)
        line = [""] * (cells[-1][0] - min(t.left, cells[0][0]) + 1)
        for column, value in cells:
            if not isinstance(value, str):
                shown = self.show(value)
                if shown is None:
                    self.hide(value)
                value = shown or ""
            line[column - min(t.left, cells[0][0])] = " ".join(value.split())
        return table_row(line)

    def _comment(self, number: int, column: int, text: str, cells: list) -> None:
        """With what stands in the row and above the cell, so that it says something alone."""
        t = self.table if cells else None
        about = [next((v for _, v in cells if isinstance(v, str)), ""), t.names.get(column, "") if t else ""]
        about = ", ".join(dict.fromkeys(a for a in about if a))
        line = f"Comment on {letters(column)}{number}{f' ({about})' if about else ''}: {' '.join(text.split())}"
        if t:
            t.comments.append(line)
        else:
            self._block(line, "text", None)

    # --- blocks -------------------------------------------------------------------------

    def end(self) -> None:
        """The table is complete."""
        t, self.table = self.table, None
        if t is None:
            return
        rows = [(line, rare) for line, new, rare in t.rows if new or t.count <= SMALL]
        title, where = self.title, f"{letters(t.left)}{t.first}:{letters(t.right)}{t.last}"
        if t.header:
            self._block("\n".join(t.header), "header", where, title)
        kept = self._fit(rows)
        if len(kept) < len(rows) or t.size > self.room:
            self.cut = True
        left_out = t.count - len(kept)
        if left_out > 5 or left_out and t.header:
            kept.append(f"[{left_out} {'more ' if kept else ''}rows are only in the file]")
        if kept:
            self._block("\n".join(kept), "text" if t.single else "table", where, title)
        if t.comments:
            self._block("\n".join(t.comments), "text", where, title)
        # Lines alone above a table are its title, also with an empty row between.
        self.title = " / ".join(line for line, _ in rows) if t.single and 0 < len(rows) <= 5 else None

    def _fit(self, rows: list[tuple[str, bool]]) -> list[str]:
        """The rare ones first, then the others from the top. In the order of the file."""
        size, kept = 0, set()
        for wanted in (True, False):
            for i, (line, rare) in enumerate(rows):
                if rare == wanted:
                    size += len(line) + 1
                    if size > self.room:
                        break
                    kept.add(i)
        return [line for i, (line, _) in enumerate(rows) if i in kept]

    def _block(self, text: str, kind: str, cells: Optional[str], title: Optional[str] = None) -> None:
        if self.room <= 0:
            self.cut = True
            return
        if len(text) > self.room + 200:     # the line about the rest may stand over it
            text, self.cut = text[:self.room], True
        self.blocks.append(Block(text, kind, heading=title, sheet=self.name, cells=cells))
        self.size += len(text)
        self.room -= len(text)

    def end_sheet(self) -> None:
        self.end()
        for number, comments in sorted(self.comments.items()):     # on cells without a value
            for column, text in comments.items():
                if self.all_hidden or column in self.hidden_columns:
                    self.hide(text)
                else:
                    self._comment(number, column, text, [])
        self.comments = {}
        if len(self.blocks) > self.before:
            self.size += A_SHEET

    def parsed(self) -> Parsed:
        return Parsed("ok", self.blocks, {"hidden": dict(self.hidden)} if self.hidden else {},
                      ["text_cut"] if self.cut else [])
