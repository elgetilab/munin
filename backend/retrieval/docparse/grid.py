"""Tables that are drawn with lines: where they are, and what stands in which cell.

A place is measured on the page as it is shown, from the top left.
"""
from __future__ import annotations

from bisect import bisect
from collections import Counter
from typing import Iterable, NamedTuple, Optional

from . import flow

MANY = 2000     # lines or cells: more of them are a drawing
NEAR = 2.0      # points between lines that are meant to touch or to be one


class Rule(NamedTuple):
    """A line from left to right or from top to bottom."""
    left: float
    top: float
    right: float
    bottom: float

    def upright(self) -> bool:
        return self.bottom - self.top > self.right - self.left

    def touches(self, o: "Rule") -> bool:
        return (self.left - NEAR < o.right and o.left - NEAR < self.right
                and self.top - NEAR < o.bottom and o.top - NEAR < self.bottom)


class Grid:
    """Rules that touch each other, with at least one in each direction inside."""

    def __init__(self, rules: list[Rule]):
        self.rules = rules
        self.left, self.right = min(r.left for r in rules), max(r.right for r in rules)
        self.top, self.bottom = min(r.top for r in rules), max(r.bottom for r in rules)
        self.across = _places([self.left, self.right, *((r.left + r.right) / 2 for r in rules if r.upright())])
        self.down = _places([self.top, self.bottom, *((r.top + r.bottom) / 2 for r in rules if not r.upright())])

    def is_table(self) -> bool:
        return len(self.across) > 2 and len(self.down) > 2

    def has(self, x: float, y: float) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom

    def _homes(self) -> dict[tuple[int, int], tuple[int, int]]:
        """For every place in the grid the cell it belongs to: where no line stands between
        two neighbours, they are one cell."""
        rows, columns = _middles(self.down), _middles(self.across)
        walls, floors = set(), set()        # a line left of, or above, a place
        for rule in self.rules:
            if rule.upright():
                at = _nearest(self.across, (rule.left + rule.right) / 2)
                walls.update((r, at) for r, y in enumerate(rows) if rule.top <= y <= rule.bottom)
            else:
                at = _nearest(self.down, (rule.top + rule.bottom) / 2)
                floors.update((at, c) for c, x in enumerate(columns) if rule.left <= x <= rule.right)
        home: dict = {}
        for r in range(len(rows)):
            for c in range(len(columns)):
                if c and (r, c) not in walls:
                    home[r, c] = home[r, c - 1]
                elif r and (r, c) not in floors:
                    home[r, c] = home[r - 1, c]
                else:
                    home[r, c] = (r, c)
        return home

    def rows(self, chars: Iterable[flow.Char]) -> Optional[list[list[list[flow.Line]]]]:
        """The lines of text in every cell. None if it is a drawing, or if the lines do not
        divide all rows and columns: then the grid alone does not tell what belongs together."""
        high, wide = len(self.down) - 1, len(self.across) - 1
        if high * wide > MANY:
            return None
        home = self._homes()
        end = {at: self.across[c + 1] for (_, c), at in sorted(home.items(), key=lambda i: i[0][1])}
        inside: dict[tuple, list] = {}
        for char in chars:
            r = bisect(self.down, char.y - char.height / 4) - 1
            c = bisect(self.across, (char.left + char.right) / 2) - 1
            inside.setdefault(home[min(max(r, 0), high - 1), min(max(c, 0), wide - 1)], []).append(char)
        cells = {at: flow.lines(found) for at, found in inside.items()}
        filled = Counter(r for r, _ in cells)
        if 2 * len(cells) < len(end) or sum(n > 1 for n in filled.values()) < 2:
            return None         # a drawing with labels
        for c in range(wide):
            column = [found for (_, k), found in cells.items() if k == c]
            if len(column) > 1 and all(line.gaps() and not line.dense() for found in column for line in found):
                return None
        if any(_rows_in_one([(found, end[at]) for at, found in cells.items() if at[0] == r]) for r in range(high)):
            return None
        return [[cells.get((r, c), []) for c in range(wide)] for r in range(high)]


def _rows_in_one(cells: list[tuple[list[flow.Line], float]]) -> bool:
    """Whether cells side by side, each with its right edge, hold several rows of a table
    and not text that was wrapped."""
    cells = [(found, right) for found, right in cells if len(found) > 1]
    # A line that ends although the next word had room was not wrapped.
    short = sum(any(a.right + b.words[0][-1].right - b.left + 1.2 * a.height < right for a, b in zip(found, found[1:]))
                for found, right in cells)
    single = [len(found) for found, _ in cells if all(len(line.words) == 1 for line in found)]
    same = len(cells) > 1 and len({len(found) for found, _ in cells}) == 1
    return short > 1 or same and bool(short or single) or len(set(single)) < len(single)


def _middles(places: list[float]) -> list[float]:
    return [(a + b) / 2 for a, b in zip(places, places[1:])]


def _nearest(places: list[float], v: float) -> int:
    return min(range(len(places)), key=lambda n: abs(places[n] - v))


def _places(values: list[float]) -> list[float]:
    out: list[float] = []
    for v in sorted(values):
        if not out or v - out[-1] > 2 * NEAR:
            out.append(v)
    return out


def grids(rules: list[Rule]) -> list[Grid]:
    if len(rules) > MANY:
        return []
    out, left = [], sorted(rules, key=lambda r: r.top)
    while left:
        group = [left.pop()]
        for rule in group:          # it grows on the way
            near = [r for r in left if rule.touches(r)]
            if near:
                left = [r for r in left if not rule.touches(r)]
                group += near
        grid = Grid(group)
        if grid.is_table():
            out.append(grid)
    return out
