"""PDF. liteparse says which text item belongs to which block, table cell and
place in the reading order. PDFium has the characters and says, per text object,
whether a person sees them. liteparse's own texts are never used: they carry
Markdown marks, and in some files other characters than the page shows.
"""
from __future__ import annotations

import ctypes
import logging
import math
import re
import time
from bisect import bisect_left
from collections import Counter
from typing import Callable, NamedTuple, Optional

import pypdfium2 as pdfium
import pypdfium2.raw as fz
from liteparse import LiteParse

from . import MAX_BLOCKS, MAX_CHARS, MAX_PAGES, Block, Parsed, table_row

logger = logging.getLogger(__name__)

BATCH = 5           # pages liteparse holds at once; it cannot be stopped inside a batch
SAME = 16           # of 255, per channel
TINY = 1.5          # points
CLEAR = 5           # alpha of 255
WHITE = (255, 255, 255)

# A hyphen at a line end is kept before these: "Kosten- und Zeitplan".
_AND = {"und", "oder", "bzw", "bzw.", "sowie", "bis", "and", "or", "to", "nor", "et", "ou"}
# Before a small letter it goes only after two letters or more: "2-propanol", "N-acetyl",
# "1,2-dichlor" and "state-of-the-art" keep theirs.
_SPLIT = re.compile(r"(?:.*[/(\[{\"'\u201e\u201c\u00ab\u00bb])?[^\W\d_]+[^\W\d_A-Z]-")
_HYPHENS = str.maketrans({"\x02": "-", "\ufffe": "-", "\u2010": "-", "\u2011": "-"})


def reader() -> LiteParse:
    """Built once, before the limits: it opens descriptors for its runtime."""
    return LiteParse(ocr_enabled=False, quiet=True, num_workers=1, max_pages=MAX_PAGES,
                     continue_on_page_error=True, extract_blocks=True, extract_links=False,
                     preserve_very_small_text=True, keep_clipped_text=True, keep_headers_footers=True,
                     normalize_punctuation=False)


# ==============================================================================
# What a person sees
# ==============================================================================

class Box(NamedTuple):
    left: float
    bottom: float
    right: float
    top: float

    def touches(self, o: "Box") -> bool:
        return self.left < o.right and o.left < self.right and self.bottom < o.top and o.bottom < self.top

    def holds(self, o: "Box", slack: float = 1.0) -> bool:
        return (self.left - slack <= o.left and o.right <= self.right + slack
                and self.bottom - slack <= o.bottom and o.top <= self.top + slack)

    def has(self, x: float, y: float) -> bool:
        return self.left <= x <= self.right and self.bottom <= y <= self.top

    def grown(self, by: float) -> "Box":
        return Box(self.left - by, self.bottom - by, self.right + by, self.top + by)

    def cut(self, o: "Box") -> "Box":
        return Box(max(self.left, o.left), max(self.bottom, o.bottom), min(self.right, o.right), min(self.top, o.top))


class Shape(NamedTuple):
    """Something drawn: an image, a filled path or a thick line. ``colour`` only for a
    plain opaque rectangle, None for all that is not one flat colour with straight sides."""
    order: int
    box: Box
    colour: Optional[tuple]
    solid: bool         # may be what an invisible text layer lies over


class Matrix(NamedTuple):
    a: float = 1.0
    b: float = 0.0
    c: float = 0.0
    d: float = 1.0
    e: float = 0.0
    f: float = 0.0

    def then(self, m: "Matrix") -> "Matrix":
        return Matrix(self.a * m.a + self.b * m.c, self.a * m.b + self.b * m.d,
                      self.c * m.a + self.d * m.c, self.c * m.b + self.d * m.d,
                      self.e * m.a + self.f * m.c + m.e, self.e * m.b + self.f * m.d + m.f)

    def at(self, x: float, y: float) -> tuple[float, float]:
        return self.a * x + self.c * y + self.e, self.b * x + self.d * y + self.f

    def box(self, b: Box) -> Box:
        return _around([self.at(x, y) for x in (b.left, b.right) for y in (b.bottom, b.top)])


_PLAIN = Matrix()

# Why a text object is hidden. With a function only a part of it is: the function says
# whether a character with this box shows.
Check = tuple[str, Optional[Callable[[Box], bool]]]


def _around(points: list) -> Box:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return Box(min(xs), min(ys), max(xs), max(ys))


def _same(a: tuple, b: tuple) -> bool:
    return all(abs(x - y) <= SAME for x, y in zip(a, b))


def _colour(getter, obj) -> tuple[Optional[tuple], int]:
    """Colour and alpha. No colour for a pattern."""
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    if not getter(obj, r, g, b, a):
        return None, 255
    return (r.value, g.value, b.value), a.value


def _matrix(obj) -> Matrix:
    m = fz.FS_MATRIX()
    return Matrix(m.a, m.b, m.c, m.d, m.e, m.f) if fz.FPDFPageObj_GetMatrix(obj, m) else _PLAIN


def _bounds(obj, outer: Matrix) -> Optional[Box]:
    l, b, r, t = (ctypes.c_float() for _ in range(4))
    if not fz.FPDFPageObj_GetBounds(obj, l, b, r, t):
        return None
    box = Box(l.value, b.value, r.value, t.value)
    return box if outer is _PLAIN else outer.box(box)


def _corners(count: int, segment, m: Matrix) -> Optional[Box]:
    """The box of a path that is an upright rectangle, None for any other path."""
    if not 4 <= count <= 6:
        return None
    points = []
    for i in range(count):
        s = segment(i)
        if fz.FPDFPathSegment_GetType(s) == fz.FPDF_SEGMENT_BEZIERTO:
            return None
        x, y = ctypes.c_float(), ctypes.c_float()
        if not fz.FPDFPathSegment_GetPoint(s, x, y):
            return None
        points.append(m.at(x.value, y.value))
    box = _around(points)
    near = lambda v, w: abs(v - w) < 0.05  # noqa: E731
    seen = {(near(x, box.left), near(y, box.bottom)) for x, y in points
            if (near(x, box.left) or near(x, box.right)) and (near(y, box.bottom) or near(y, box.top))}
    on_corners = all((near(x, box.left) or near(x, box.right)) and (near(y, box.bottom) or near(y, box.top))
                     for x, y in points)
    flat = near(box.left, box.right) or near(box.bottom, box.top)
    return box if on_corners and (len(seen) == 4 or flat) else None


def _clip(obj, outer: Matrix) -> tuple[Optional[Box], bool]:
    """What the clip path leaves: its box, and whether it is exactly that box."""
    path = fz.FPDFPageObj_GetClipPath(obj)
    box, exact = None, True
    for n in range(max(0, fz.FPDFClipPath_CountPaths(path)) if path else 0):
        count = fz.FPDFClipPath_CountPathSegments(path, n)
        one = _corners(count, lambda i: fz.FPDFClipPath_GetPathSegment(path, n, i), outer)
        if one is None:
            exact, points = False, []
            for i in range(max(0, count)):
                x, y = ctypes.c_float(), ctypes.c_float()
                if fz.FPDFPathSegment_GetPoint(fz.FPDFClipPath_GetPathSegment(path, n, i), x, y):
                    points.append(outer.at(x.value, y.value))      # control points only widen the box
            if not points:
                continue
            one = _around(points)
        box = one if box is None else box.cut(one)
    return box, exact


def _address(obj) -> int:
    return ctypes.cast(obj, ctypes.c_void_p).value or 0


class _Page:
    """The objects of a page in drawing order, inside forms too."""

    def __init__(self, raw, paper: Box):
        self.paper = paper
        self.shapes: list[Shape] = []
        self.texts: list[tuple] = []        # order, object, matrix around it, clip around it
        self.order = 0
        self._walk(fz.FPDFPage_CountObjects(raw), lambda i: fz.FPDFPage_GetObject(raw, i), _PLAIN, None, 0)
        self.solid = [s.box for s in self.shapes if s.solid]
        # By colour, and only those large enough to lie behind text: this is asked for
        # every text object, while a page can have tens of thousands of small shapes.
        self.flat: dict[tuple, list[Shape]] = {}
        for s in self.shapes:
            if s.colour and min(s.box.right - s.box.left, s.box.top - s.box.bottom) >= TINY:
                self.flat.setdefault(s.colour, []).append(s)

    def _walk(self, count: int, get, outer: Matrix, clip: Optional[Box], depth: int) -> None:
        for i in range(max(0, count)):
            obj = get(i)
            kind = fz.FPDFPageObj_GetType(obj)
            self.order += 1
            if kind == fz.FPDF_PAGEOBJ_TEXT:
                self.texts.append((self.order, obj, outer, clip))
            elif kind == fz.FPDF_PAGEOBJ_FORM:
                if depth < 15:
                    inner = _clip(obj, outer)[0]
                    if clip and inner:
                        inner = inner.cut(clip)
                    self._walk(fz.FPDFFormObj_CountObjects(obj), lambda n, f=obj: fz.FPDFFormObj_GetObject(f, n),
                               _matrix(obj).then(outer), inner or clip, depth + 1)
            elif kind == fz.FPDF_PAGEOBJ_PATH:
                self._path(obj, outer, clip)
            elif box := _bounds(obj, outer):
                self.shapes.append(Shape(self.order, box, None, kind == fz.FPDF_PAGEOBJ_IMAGE))

    def _path(self, obj, outer: Matrix, around: Optional[Box]) -> None:
        fill, stroke = ctypes.c_int(), fz.FPDF_BOOL()
        if not fz.FPDFPath_GetDrawMode(obj, fill, stroke):
            return
        m = _matrix(obj).then(outer)
        if fill.value:
            count = fz.FPDFPath_CountSegments(obj)
            box = _corners(count, lambda i: fz.FPDFPath_GetPathSegment(obj, i), m)
            if box:
                self._flat(obj, box, fz.FPDFPageObj_GetFillColor, outer, around)
            elif box := _bounds(obj, outer):
                self.shapes.append(Shape(self.order, box, None, True))
        width = ctypes.c_float()
        if stroke.value and fz.FPDFPageObj_GetStrokeWidth(obj, width):
            wide = width.value * math.sqrt(abs(m.a * m.d - m.b * m.c))
            if wide >= TINY:        # a bar behind a title can be a thick line
                for box, straight in _strokes(obj, m, wide / 2):
                    if straight and fz.FPDFPageObj_GetDashCount(obj) <= 0:
                        self._flat(obj, box, fz.FPDFPageObj_GetStrokeColor, outer, around)
                    else:
                        self.shapes.append(Shape(self.order, box, None, False))

    def _flat(self, obj, box: Box, getter, outer: Matrix, around: Optional[Box]) -> None:
        colour, alpha = _colour(getter, obj)
        left, exact = _clip(obj, outer)
        if left:
            box = box.cut(left)
        if around:
            box = box.cut(around)
        if alpha < 255 or not exact or fz.FPDFPageObj_HasTransparency(obj):
            colour = None
        self.shapes.append(Shape(self.order, box, colour, False))

    def hidden(self, tp) -> dict[int, list[Check]]:
        """The text objects that are hidden or partly hidden, by address."""
        out = {}
        for order, obj, outer, clip in self.texts:
            why = self._why(order, obj, outer, clip, tp)
            if why:
                out[_address(obj)] = why
        return out

    def _why(self, order: int, obj, outer: Matrix, around: Optional[Box], tp) -> list[Check]:
        box = _bounds(obj, outer)
        if box is None:
            return []
        if _tiny(obj, outer, tp):
            return [("tiny", None)]
        if box.right <= box.left or box.top <= box.bottom:
            return []           # nothing to see, a space for example
        mode = fz.FPDFTextObj_GetTextRenderMode(obj)
        checks: list[Check] = []
        if mode == fz.FPDF_TEXTRENDERMODE_INVISIBLE:
            # The text layer of a scan lies over its image, sometimes over strips of it or
            # over drawn outlines, and not always exactly.
            scan = [s for s in self.solid if s.grown(box.top - box.bottom).touches(box)]
            if not scan:
                return [("invisible", None)]
            if not any(s.holds(box) for s in scan):
                checks.append(("invisible", lambda c: any(s.grown(c.top - c.bottom).has(*_middle(c)) for s in scan)))
        left = _clip(obj, outer)[0]
        for why, area in (("outside", self.paper), ("clipped", left), ("clipped", around)):
            if area and not area.holds(box):
                if not area.touches(box):
                    return [(why, None)]
                checks.append((why, lambda c, area=area: area.has(*_middle(c))))
        if mode == fz.FPDF_TEXTRENDERMODE_INVISIBLE:
            return checks
        inks = []
        if mode in (fz.FPDF_TEXTRENDERMODE_FILL, fz.FPDF_TEXTRENDERMODE_FILL_STROKE,
                    fz.FPDF_TEXTRENDERMODE_FILL_CLIP, fz.FPDF_TEXTRENDERMODE_FILL_STROKE_CLIP):
            inks.append(_colour(fz.FPDFPageObj_GetFillColor, obj))
        if mode in (fz.FPDF_TEXTRENDERMODE_STROKE, fz.FPDF_TEXTRENDERMODE_FILL_STROKE,
                    fz.FPDF_TEXTRENDERMODE_STROKE_CLIP, fz.FPDF_TEXTRENDERMODE_FILL_STROKE_CLIP):
            inks.append(_colour(fz.FPDFPageObj_GetStrokeColor, obj))
        if not inks:
            return checks
        inks = [colour for colour, alpha in inks if alpha > CLEAR]
        if not inks:
            return [("transparent", None)]
        if None in inks or not all(_same(inks[0], c) for c in inks):
            return checks
        return checks + self._like_background(order, box, inks[0])

    def _like_background(self, order: int, box: Box, ink: tuple) -> list[Check]:
        white = _same(ink, WHITE)
        if not white and not any(s.order < order and _behind(s.box, box) for c, shapes in self.flat.items()
                                 if _same(c, ink) for s in shapes):
            return []
        # What was drawn there before the text, the last one first: the text stands on it.
        below: list[Shape] = []
        for i in range(bisect_left(self.shapes, order, key=lambda s: s.order) - 1, -1, -1):
            s = self.shapes[i]
            if s.box.touches(box):
                below.append(s)
                if s.box.holds(box):
                    break
        differs = [s.colour is None or not _same(s.colour, ink) for s in below]
        whole = bool(below) and below[-1].box.holds(box)
        if not any(differs) and (whole or white):
            return [("colour", None)]
        if whole and len(below) == 1:
            return []

        def shows(c: Box) -> bool:
            # At three heights: a thin line through white text does not make it readable,
            # and a background may be put together from strips.
            x, seen = (c.left + c.right) / 2, 0
            for part in (0.25, 0.5, 0.75):
                y = c.bottom + part * (c.top - c.bottom)
                seen += next((d for s, d in zip(below, differs) if s.box.has(x, y)), not white)
            return seen >= 2
        return [("colour", shows)]


def _middle(b: Box) -> tuple[float, float]:
    return (b.left + b.right) / 2, (b.bottom + b.top) / 2


def _behind(shape: Box, text: Box) -> bool:
    """Whether a shape could hide a character of the text, not only touch its edge."""
    both, height = shape.cut(text), min(text.top - text.bottom, text.right - text.left)
    return min(both.right - both.left, both.top - both.bottom) >= height / 2


def _strokes(obj, m: Matrix, half: float):
    """Every piece of a drawn line as a box, and whether it is upright and straight."""
    start = last = None
    curve: list = []
    for i in range(fz.FPDFPath_CountSegments(obj)):
        s = fz.FPDFPath_GetPathSegment(obj, i)
        x, y = ctypes.c_float(), ctypes.c_float()
        if not fz.FPDFPathSegment_GetPoint(s, x, y):
            continue
        point, kind = m.at(x.value, y.value), fz.FPDFPathSegment_GetType(s)
        if kind == fz.FPDF_SEGMENT_MOVETO or last is None:
            start = last = point
            continue
        if kind == fz.FPDF_SEGMENT_BEZIERTO:
            curve.append(point)
            if len(curve) < 3:
                continue
        pieces = [([last, *curve] if curve else [last, point], bool(curve))]
        if fz.FPDFPathSegment_GetClose(s):
            pieces.append(([point, start], False))
        for points, bent in pieces:
            box = _around(points)
            yield box.grown(half), not bent and min(box.right - box.left, box.top - box.bottom) < 0.05
        last, curve = point, []


def _tiny(obj, outer: Matrix, tp) -> bool:
    """Too small to read, in one direction or both."""
    size, m = ctypes.c_float(), _matrix(obj).then(outer)
    if not fz.FPDFTextObj_GetFontSize(obj, size):
        return False
    if abs(size.value) * min(math.hypot(m.a, m.b), math.hypot(m.c, m.d)) >= TINY:
        return False
    if fz.FPDFFont_GetBaseFontName(fz.FPDFTextObj_GetFont(obj), None, 0) > 1:
        return True
    # A Type 3 font has no name, and its size says nothing: dvips with ps2pdf writes 0.12
    # for normal text. So the drawn size counts. A dot is small in any font.
    length = fz.FPDFTextObj_GetText(obj, tp, None, 0)
    text = (ctypes.c_ushort * (length // 2 + 1))()
    fz.FPDFTextObj_GetText(obj, tp, text, length)
    count = sum(chr(c).isalnum() for c in text)
    quad = fz.FS_QUADPOINTSF()
    if not count or not fz.FPDFPageObj_GetRotatedBounds(obj, quad):
        return False
    a, b, c = (outer.at(*p) for p in ((quad.x1, quad.y1), (quad.x2, quad.y2), (quad.x3, quad.y3)))
    return min(math.dist(b, c), 3 * math.dist(a, b) / count) < TINY


# ==============================================================================
# From items to blocks
# ==============================================================================

class _Char(NamedTuple):
    text: str
    x: float
    y: float
    broken: bool    # a line break stood before it


def _view(paper: Box, turn: int, x: float, y: float) -> tuple[float, float]:
    """A point of the page as liteparse gives it: from the top left corner, turned
    as the page is shown."""
    if turn == 90:
        return y - paper.bottom, x - paper.left
    if turn == 180:
        return paper.right - x, y - paper.bottom
    if turn == 270:
        return paper.top - y, paper.right - x
    return x - paper.left, paper.top - y


def _ink(text: str) -> Counter:
    return Counter("".join(text.translate(_HYPHENS).split()))


def _mostly_seen(tp, hidden: dict[int, list[Check]], box_of) -> dict[int, list[Check]]:
    """White text of which a third or more lies on something dark stays whole: words
    with missing letters help nobody."""
    partly = {a: shows for a, checks in hidden.items() for why, shows in checks if why == "colour" and shows}
    if not partly:
        return hidden
    votes: Counter = Counter()
    for i in range(fz.FPDFText_CountChars(tp)):
        a = _address(fz.FPDFText_GetTextObject(tp, i))
        if a in partly and (box := box_of(i)) and box.right > box.left:
            votes[a] += 2 if partly[a](box) else -1
    return {a: [c for c in checks if c[0] != "colour" or votes[a] < 0 or not c[1]] for a, checks in hidden.items()}


def _item_texts(items: list, tp, paper: Box, turn: int, hidden: dict[int, list[Check]],
                count: Counter) -> tuple[list[str], str]:
    """The text of every item from PDFium's characters, without the hidden ones, and
    the text that lies in no item."""
    texts = [""] * len(items)
    loose: list[str] = []
    last, space, line = None, False, False

    def inside(n: int, x: float, y: float, slack: float) -> bool:
        i = items[n]
        return (i.x - slack <= x <= i.x + i.width + slack and i.y - slack <= y <= i.y + i.height + slack)

    left, right, bottom, top = (ctypes.c_double() for _ in range(4))

    def box_of(i: int) -> Optional[Box]:
        found = fz.FPDFText_GetCharBox(tp, i, left, right, bottom, top)
        return Box(left.value, bottom.value, right.value, top.value) if found else None

    hidden = _mostly_seen(tp, hidden, box_of)
    for i in range(fz.FPDFText_CountChars(tp)):
        code = fz.FPDFText_GetUnicode(tp, i)
        c = chr(code) if 0 < code < 0x110000 else ""
        if not c.strip():
            space, line = True, line or c in "\r\n" and bool(c)
            continue
        checks = hidden.get(_address(fz.FPDFText_GetTextObject(tp, i)), ())
        box = box_of(i) if items or checks else None
        why = next((why for why, shows in checks if shows is None or box and not shows(box)), None)
        if why:
            count[why] += 1
            continue
        n = None
        if items and box:
            x, y = _view(paper, turn, *_middle(box))
            if last is not None and inside(last, x, y, 0):
                n = last
            else:
                n = next((k for k in range(len(items)) if inside(k, x, y, 0)),
                         next((k for k in range(len(items)) if inside(k, x, y, 1)), None))
        if n is None:
            loose.append(("\n" if line else " " if space or last is not None else "") + c)
        else:
            texts[n] += (" " if space and texts[n] else "") + c
        last, space, line = n, False, False
    return texts, "".join(loose).strip()


def _join(lines: list[str]) -> str:
    """The lines of a paragraph as running text, words split at a line end put together."""
    out = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if out.endswith("\u00ad"):
            out = out[:-1] + line
        elif len(out) > 1 and out[-1] == "-" and out[-2].isalnum() and line[0].isalnum():
            if line.split()[0].rstrip(",;").lower() in _AND:
                out += " " + line
            elif line[0].islower() and _SPLIT.fullmatch(out.rsplit(None, 1)[-1]):
                out = out[:-1] + line
            else:
                out += line
        else:
            out += (" " if out else "") + line
    return out


def _letters(text: str) -> str:
    return "".join(filter(str.isalnum, re.sub(r"</?\w+>", "", text)))


def _columns(rows: list[list[int]], items: list, said: str) -> list[list[int]]:
    """liteparse can put two columns into one block. Its text of the block has them one
    after the other, but its list of items does not. So where a strip stays free between
    the items, the text decides whether they are read down or across."""
    if len(rows) < 2 or len(said) > 200_000:
        return rows
    said = _letters(said)
    known = {said[i:i + 16] for i in range(len(said))}

    def fits(order: list[list[int]]) -> int:
        """How many neighbours of this order are neighbours in liteparse's text."""
        text, ends = "", []
        for n in (n for row in order for n in row):
            text += _letters(items[n].text)
            ends.append(len(text))
        return sum(text[e - 8:e + 8] in known for e in ends[:-1] if e >= 8)

    def spans(row: list[int], others: list) -> list:
        """What the items cover from left to right, small gaps closed."""
        out: list = []
        for left, right in sorted([*others, *((items[n].x, items[n].x + items[n].width) for n in row)]):
            if out and left - out[-1][1] < items[row[0]].height / 2:
                out[-1] = (out[-1][0], max(out[-1][1], right))
            else:
                out.append((left, right))
        return out

    def finish(run: list[list[int]], covered: list) -> list[list[int]]:
        if len(covered) < 2:
            return run
        down = [[n for n in row if left <= items[n].x <= right] for left, right in covered for row in run]
        down = [row for row in down if row]
        return down if fits(down) > fits(run) else run

    out, run, covered = [], [], []
    for row in rows:
        both = spans(row, covered)
        if run and len(both) == 1 and (len(covered) > 1 or len(spans(row, [])) > 1):
            out += finish(run, covered)     # a line across the whole width begins or ends
            run, both = [], spans(row, [])
        run.append(row)
        covered = both
    return out + finish(run, covered)


def _lines(numbers: list[int], items: list, texts: list[str], said: str = "") -> list[str]:
    """The items as lines, left to right and top to bottom, column by column. ``said``:
    liteparse's text of them."""
    numbers = [n for n in numbers if 0 <= n < len(items) and texts[n].strip()]
    if any(abs(items[n].rotation) > 1 for n in numbers):
        return [texts[n] for n in numbers]      # turned text: liteparse's own order
    rows: list[list[int]] = []
    low = high = 0.0
    for n in sorted(numbers, key=lambda n: items[n].y + items[n].height / 2):
        i = items[n]
        shared = min(high, i.y + i.height) - max(low, i.y)
        if rows and shared > min(high - low, i.height) / 2:
            rows[-1].append(n)
        else:
            rows.append([n])
            low, high = i.y, i.y + i.height
    rows = [sorted(row, key=lambda n: items[n].x) for row in rows]
    out = []
    for row in _columns(rows, items, said):
        line, end = "", 0.0
        for n in row:
            i = items[n]
            gap = line and not line[-1].isspace() and i.x - end > 0.15 * i.height
            line += (" " if gap else "") + texts[n]
            end = i.x + i.width
        out.append(line)
    return out


def _table(block, items: list, texts: list[str]) -> str:
    """Cells that a neighbour covers are empty, so every column keeps its place."""
    rows = ([block.header] if block.header else []) + (block.rows or [])
    down: dict[int, int] = {}       # column: rows it is still covered from above
    out = []
    for row in rows:
        cells: list[str] = []

        def covered() -> None:
            while block.kind == "merged_table" and down.get(len(cells), 0) > 0:
                down[len(cells)] -= 1
                cells.append("")

        for cell in row:
            covered()
            column = len(cells)
            text = _join(_lines(cell.text_item_indices, items, texts, cell.text or ""))
            across = (cell.colspan or 1) if block.kind == "merged_table" else 1
            cells += [text] + [""] * (min(across, 100) - 1)
            for c in range(column, len(cells)):
                down[c] = (cell.rowspan or 1) - 1
        covered()
        out.append(table_row(cells))
    return "\n".join(r for r in out if r)


def _page_blocks(number: int, laid_out, texts: list[str], loose: str, heading: Optional[str]) -> list[Block]:
    items = laid_out.text_items if laid_out else []
    out, used = [], set()
    for b in (laid_out.blocks or []) if laid_out else []:
        used.update(b.text_item_indices)
        if b.kind in ("table", "merged_table"):
            kind, text = "table", _table(b, items, texts)
        else:
            lines = _lines(b.text_item_indices, items, texts, b.text or "")
            kind = "heading" if b.kind == "heading" else "text"
            text = "\n".join(s.strip() for s in lines) if b.kind in ("code", "grid_fallback") else _join(lines)
        if not text.strip():
            continue
        if kind == "heading":
            heading = text
        out.append(Block(text, kind, number, heading))
    # What is in no block must not get lost. On a scan's text layer the blocks can be
    # without items, but their text still tells columns.
    said = "".join(b.text or "" for b in (laid_out.blocks or []) if not b.text_item_indices) if laid_out else ""
    rest = _lines([n for n in range(len(items)) if n not in used], items, texts, said)
    text = "\n".join([s.strip() for s in rest] + ([loose] if loose else []))
    if text.strip():
        out.append(Block(text, "text", number, heading))
    return out


# ==============================================================================
# The document
# ==============================================================================

def _layouts(lite: LiteParse, data: bytes, pages: int):
    """Per batch: the last page, and liteparse's pages by number. After an error of
    the library as a whole the pages come without layout."""
    batches = None
    for start in range(0, pages, BATCH):
        found = {}
        try:
            if start == 0:
                batches = lite.parse_batches(data, BATCH)
            batch = next(batches, None) if batches else None
            if batch and batch.start_page == start + 1:
                found = {p.page_num: p for p in batch.result.pages}
        except MemoryError:
            raise
        except BaseException as e:      # a Rust panic is not an Exception
            logger.warning("liteparse failed: %s", type(e).__name__)
            batches = None
        yield range(start + 1, min(start + BATCH, pages) + 1), found


def parse(data: bytes, lite: LiteParse, until: float) -> Parsed:
    """``until``: when to stop and return what was read (time.monotonic)."""
    try:
        pdf = pdfium.PdfDocument(data)
        total = len(pdf)
    except pdfium.PdfiumError as e:
        return Parsed("password" if e.err_code == fz.FPDF_ERR_PASSWORD else "damaged")
    if not total:
        return Parsed("damaged")
    warnings: set[str] = set()
    hidden: Counter = Counter()
    blocks: list[Block] = []
    size, done, heading = 0, 0, None
    for numbers, found in _layouts(lite, data, min(total, MAX_PAGES)):
        for number in numbers:
            try:
                new, plain = _page(pdf, number, found.get(number), hidden, heading)
            except pdfium.PdfiumError:
                warnings.add("page_failed")
                done = number
                continue
            if plain:
                warnings.add("plain")
            for b in new:
                if size + len(b.text) > MAX_CHARS or len(blocks) == MAX_BLOCKS:
                    warnings.add("text_cut")
                    break
                size += len(b.text)
                blocks.append(b)
                heading = b.heading
            if "text_cut" in warnings:
                break
            done = number
            if time.monotonic() > until:
                break
        if "text_cut" in warnings or time.monotonic() > until:
            break
    if done < total and "text_cut" not in warnings:
        warnings.add("pages_cut")
    meta = {"pages": total, "pages_read": done}
    if hidden:
        meta["hidden"] = dict(hidden)
    return Parsed("ok", blocks, meta, sorted(warnings))


def _page(pdf, number: int, laid_out, hidden: Counter, heading: Optional[str]) -> tuple[list[Block], bool]:
    page = pdf[number - 1]
    try:
        tp = page.get_textpage()
        paper, turn = Box(*page.get_bbox()), page.get_rotation()
        unseen = _Page(page.raw, paper).hidden(tp.raw)
        items = laid_out.text_items if laid_out else []
        if not unseen and laid_out and _ink("".join(i.text for i in items)) == _ink(tp.get_text_range()):
            texts, loose = [i.text.translate(_HYPHENS) for i in items], ""
        else:
            texts, loose = _item_texts(items, tp.raw, paper, turn, unseen, hidden)
            texts, loose = [t.translate(_HYPHENS) for t in texts], loose.translate(_HYPHENS)
        return _page_blocks(number, laid_out, texts, loose, heading), laid_out is None
    finally:
        page.close()
