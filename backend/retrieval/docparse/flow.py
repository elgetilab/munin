"""Running text of a PDF page, in the order the file writes it.

liteparse looks for tables by gaps that line up. In justified text the gaps between
words do that by chance, and most of all in narrow columns. A paragraph with two
straight edges is a witness against it: such a paragraph lies in no table, or as a
whole in one cell. Programs that set text write a column from top to bottom, so the
order of the characters in the file tells how to read it.
"""
from __future__ import annotations

from typing import Iterable, NamedTuple


NARROW = 4      # times the height of a line: no column of justified text has less


Edges = tuple[float, float]     # left and right


class Char(NamedTuple):
    """A visible character, measured on the page as it is shown, from the top left."""
    index: int
    text: str
    left: float
    right: float
    y: float            # of the line it stands on
    height: float       # of its font
    upright: bool
    spaced: bool        # a space or a line break stands before it
    object: int


class Line:
    """Characters written one after the other from left to right."""

    def __init__(self, c: Char):
        self.words: list[list[Char]] = [[c]]
        self.left, self.right, self.y, self.height, self.upright = c.left, c.right, c.y, c.height, c.upright

    def takes(self, c: Char) -> bool:
        if not self.upright or not c.upright:
            return self.upright == c.upright and not (c.spaced and abs(c.left - self.right) > 3 * self.height)
        last = self.words[-1][-1]
        return abs(c.y - self.y) < self.height / 2 and c.left > last.right - self.height

    def add(self, c: Char) -> None:
        last = self.words[-1][-1]
        if c.spaced or c.left - last.right > 0.3 * self.height:
            self.words.append([c])
        else:
            self.words[-1].append(c)
        if c.height > 1.1 * self.height:        # it began with a raised number
            self.y, self.height = c.y, c.height
        self.left, self.right = min(self.left, c.left), max(self.right, c.right)

    def settle(self) -> None:
        """Its height and place are those of most characters: a sign of a formula can be
        much taller than the text."""
        chars = [c for w in self.words for c in w]
        self.height = sorted(c.height for c in chars)[len(chars) // 2]
        self.y = sorted(c.y for c in chars)[len(chars) // 2]

    def middle(self) -> tuple[float, float]:
        return (self.left + self.right) / 2, self.y - self.height / 4

    def gaps(self) -> list[tuple[float, float]]:
        return [(a[-1].right, b[0].left) for a, b in zip(self.words, self.words[1:])]

    def dense(self) -> bool:
        """Whether its gaps are as between words, not as between the columns of a table."""
        wide = sorted(b - a for a, b in self.gaps())
        return not wide or wide[len(wide) // 2] < self.height

    def even(self) -> bool:
        """Justified text spreads its slack over all gaps, a table does not."""
        wide = [b - a for a, b in self.gaps()]
        return not wide or max(wide) - min(wide) < max(0.4 * self.height, 0.5 * max(wide))


def lines(chars: Iterable[Char]) -> list[Line]:
    out: list[Line] = []
    for c in chars:
        if out and out[-1].takes(c):
            out[-1].add(c)
        else:
            out.append(Line(c))
    for line in out:
        line.settle()
    return out


def text(words: Iterable[list[Char]]) -> str:
    return " ".join("".join(c.text for c in w) for w in words)


def _edge(line: Line) -> float:
    return 0.35 * line.height       # some programs let a hyphen or a full stop stick out


def _same_edges(a: Line, b: Line) -> bool:
    return abs(a.left - b.left) < _edge(a) and abs(a.right - b.right) < _edge(a)


def follows(run: list[Line], line: Line) -> bool:
    """Whether the line is the next one of a paragraph, as far as its place tells."""
    last, step = run[-1], line.y - run[-1].y
    if not (last.upright and line.upright and 0.5 * last.height < step < 2.2 * last.height
            and 0.8 < line.height / last.height < 1.25):
        return False
    if len(run) == 1:               # the first line may stand further in or out
        return abs(line.left - last.left) < 4 * last.height
    return abs(line.left - last.left) < _edge(line) and abs(step - (last.y - run[-2].y)) < 0.25 * last.height


def goes_on_above(run: list[Line], line: Line) -> bool:
    """Whether a paragraph goes on in the next column: its last line is a full one."""
    return (line.upright and line.y < run[-1].y and 0.8 < line.height / run[-1].height < 1.25
            and len(run) > 1 and abs(run[-1].right - run[-2].right) < _edge(line)
            and abs(line.right - line.left - (run[-1].right - run[-1].left)) < 2 * _edge(line))


def _tabular(run: list[Line]) -> bool:
    """Whether a strip stays free through all lines, as between the columns of a table."""
    whole = run[:-1] if len(run) > 2 else run
    free = whole[0].gaps()
    for line in whole[1:]:
        free = [(max(a, c), min(b, d)) for a, b in free for c, d in line.gaps()
                if min(b, d) - max(a, c) > 0.3 * line.height]
    return bool(free)


def _lined_up(a: Line, b: Line) -> bool:
    """Whether every gap of one line stands above or below one of the other. In a very
    narrow column many lines have two words, so one gap says nothing there."""
    one, two = a.gaps(), b.gaps()
    return len(one) > (a.right - a.left < 3 * NARROW * a.height) and len(one) == len(two) and all(
        min(p[1], q[1]) - max(p[0], q[0]) > 0.3 * a.height for p, q in zip(one, two))


def running(found: list[Line], before: list[Edges]) -> tuple[list[list[Line]], list[Edges]]:
    """The justified paragraphs: every line but the last one ends at the same edge. And the
    edges of the columns they stand in; ``before`` are those of the page before."""
    runs: list[list[Line]] = []
    for line in found:
        run = runs[-1] if runs else None
        if run and follows(run, line) and abs(run[-1].right - run[0].right) < _edge(line) \
                and line.right < run[0].right + _edge(line):
            run.append(line)
        elif run and len(run) == 2 and follows(run[1:], line) and _same_edges(run[1], line):
            runs.append([run.pop(), line])      # the one before was the last row of a table, or a title
        else:
            runs.append([line])

    def justified(left: float, right: float, height: float) -> bool:
        """Whether most lines that start there end there. A few ragged ones do by chance.
        Much longer ones are not of this column."""
        starts = [line for line in found if abs(line.left - left) < _edge(line) and 0.8 < line.height / height < 1.25
                  and line.right < right + 4 * line.height]
        return 2 * sum(abs(line.right - right) < _edge(line) for line in starts) > len(starts)

    sure = [r for r in runs if len(r) > 3 and r[0].right - r[1].left > NARROW * r[0].height and not _tabular(r)
            and justified(r[1].left, r[0].right, r[1].height)]
    # A narrow one can be a cell. Only three or more columns of one width are those of a page.
    wide = lambda r: r[0].right - r[1].left     # noqa: E731
    sure = [r for r in sure if wide(r) > 2 * NARROW * r[0].height or len(
        {round(o[1].left / r[0].height) for o in sure if abs(wide(o) - wide(r)) < 2 * _edge(r[0])}) > 2]
    columns = list({(round(r[1].left), round(r[0].right)): (r[1].left, r[0].right) for r in sure}.values())
    other = [(left, right) for left, right in before if all(max(abs(left - a), abs(right - b)) > 1 for a, b in columns)]
    if not columns or len(other) < len(before):     # the same layout
        columns = (columns + other)[:20]

    def fills(line: Line) -> bool:
        """From one edge of a known column to the other."""
        return line.upright and line.even() and any(
            abs(line.right - right) < _edge(line) and -_edge(line) < line.left - left < 4 * line.height
            for left, right in columns)

    def short(run: list[Line]) -> bool:
        """A paragraph of a few lines. The rows of a table can fill a column too, but their
        gaps are wide and stand below each other."""
        if not all(map(fills, run[:-1] or run)):
            return False
        if 2 * sum(line.dense() for line in run) >= len(run):
            return len(run) < 4 or not all(map(_lined_up, run, run[1:]))
        first, last = place[id(run[0])], place[id(run[-1])]
        near = found[max(0, first - 1):last + 2]
        rows = [a for a, b in zip(near, near[1:]) if _lined_up(a, b)]
        # Two lines of three words can stand like that by chance.
        return 2 * len(rows) < len(run) or sum(len(a.gaps()) for a in rows) < 3
    place = {id(line): n for n, line in enumerate(found)}
    safe = {id(r) for r in sure}
    return [r for r in runs if id(r) in safe or short(r)], columns


def table(found: list[Line]) -> tuple[list[Line], list[list[str]]]:
    """A table in which every row is one line and no cell is empty: its lines and its cells.
    Lines with one piece of text may stand above and below."""
    def cells(line: Line) -> list[list[list[Char]]]:
        out = [[line.words[0]]]
        for word, (a, b) in zip(line.words[1:], line.gaps()):
            if b - a > line.height:
                out.append([])
            out[-1].append(word)
        return out
    rows = [(line, cells(line)) for line in found]
    while rows and len(rows[0][1]) == 1:
        rows.pop(0)
    while rows and len(rows[-1][1]) == 1:
        rows.pop()
    if len(rows) < 3 or len({len(row) for _, row in rows}) > 1 or not all(
            0.5 * a.height < b.y - a.y < 4 * a.height for (a, _), (b, _) in zip(rows, rows[1:])):
        return [], []
    sides = [(min(cell[0][0].left for cell in column), max(cell[-1][-1].right for cell in column))
             for column in zip(*(row for _, row in rows))]
    if any(b[0] - a[1] < 0.3 * rows[0][0].height for a, b in zip(sides, sides[1:])):
        return [], []
    return [line for line, _ in rows], [[text(cell) for cell in row] for _, row in rows]


def columns(paragraphs: list[list[Line]]) -> bool:
    """Whether some of them stand side by side."""
    return min((p[0].right for p in paragraphs), default=0) < max((p[-1].left for p in paragraphs), default=0)


def letters(s: str) -> str:
    return "".join(filter(str.isalnum, s))


def torn(paragraphs: list[list[Line]], prose: str, cells: list[str]) -> bool:
    """Whether a paragraph is neither whole in the text nor whole in one cell."""
    said = "|".join([letters(prose), *map(letters, cells)])
    return any(letters(text(w for line in p for w in line.words)) not in said for p in paragraphs)
