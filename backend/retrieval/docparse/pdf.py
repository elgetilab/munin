"""PDF. liteparse says which text item belongs to which block, table cell and
place in the reading order. PDFium has the characters and says, per text object,
whether a person sees them. liteparse's own texts are never used: they carry
Markdown marks, and in some files other characters than the page shows.
"""
from __future__ import annotations

import ctypes
import io
import logging
import math
import re
import time
from collections import Counter
from itertools import groupby
from typing import Callable, NamedTuple, Optional

import pypdfium2 as pdfium
import pypdfium2.raw as fz
from liteparse import LiteParse

from . import MAX_BLOCKS, MAX_CHARS, MAX_PAGES, MAX_SCANS, Block, Parsed, flow, grid, ranges, table_row

logger = logging.getLogger(__name__)

REOPEN = 25         # pages after which the file is opened anew: PDFium keeps every image and font it has seen
BATCH = 5           # pages liteparse holds at once; it cannot be stopped inside a batch
SAME = 16           # of 255, per channel
TINY = 1.5          # points
CLEAR = 5           # alpha of 255
MAX_SHEETS = 4
LATE_S = 5.0        # a page that has begun may take this much longer; the child has 40 s
WHITE = (255, 255, 255)
SCAN_AREA = 0.8     # of the page: a figure inside normal margins covers about 0.6
SCAN_LETTERS = 100  # a page number, a stamp or a header may stand on a scan
UNSEEN_LETTERS = 20 # so many are the layer of an earlier OCR. Some programs leave single unseen ones
SCAN_PIXELS = 50e6  # as OCR draws it. A4 with 600 dpi has 35 million and takes 0.7 GB
SCAN_DPI = 300      # OCR draws at least with this, see doc_ocr.COMMAND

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


def _letter_count(obj, tp) -> int:
    """How many letters and digits a text object has."""
    length = fz.FPDFTextObj_GetText(obj, tp, None, 0)
    text = (ctypes.c_ushort * (length // 2 + 1))()
    fz.FPDFTextObj_GetText(obj, tp, text, length)
    return sum(chr(c).isalnum() for c in text)


def _address(obj) -> int:
    return ctypes.cast(obj, ctypes.c_void_p).value or 0


class _Bands:
    """Which boxes lie at a height, without asking all of them."""
    STEP = 8.0      # points

    def __init__(self):
        self.at: dict[int, list] = {}

    def _range(self, low: float, high: float) -> range:
        # The limits are for a box far outside of any page.
        low, high = (max(-9999, min(9999, int(v // self.STEP))) for v in (low, high))
        return range(low, high + 1)

    def add(self, low: float, high: float, what) -> None:
        for n in self._range(low, high):
            self.at.setdefault(n, []).append(what)

    def near(self, low: float, high: float) -> list:
        """In the order in which they were added."""
        return sorted({what for n in self._range(low, high) for what in self.at.get(n, ())})


class _Page:
    """The objects of a page in drawing order, inside forms too."""

    def __init__(self, raw, paper: Box):
        self.paper = paper
        self.shapes: list[Shape] = []
        self.texts: list[tuple] = []        # order, object, matrix around it, clip around it
        self.paths: list[tuple] = []        # object, its matrix, filled, stroked
        self.images: list[tuple[int, Box]] = []     # order, place
        self.pixels = SCAN_DPI ** 2                 # of the finest image, per square inch
        self.order = 0
        self._walk(fz.FPDFPage_CountObjects(raw), lambda i: fz.FPDFPage_GetObject(raw, i), _PLAIN, None, 0)
        self.solid = [s.box for s in self.shapes if s.solid]
        # A page can have tens of thousands of shapes and as many labels on them.
        self.bands = _Bands()
        for n, s in enumerate(self.shapes):
            self.bands.add(s.box.bottom, s.box.top, n)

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
                if kind == fz.FPDF_PAGEOBJ_IMAGE:
                    self.images.append((self.order, box))
                    wide, high = ctypes.c_uint(), ctypes.c_uint()
                    if fz.FPDFImageObj_GetImagePixelSize(obj, wide, high) and box.right > box.left and box.top > box.bottom:
                        self.pixels = max(self.pixels, wide.value * high.value * 5184
                                          / ((box.right - box.left) * (box.top - box.bottom)))

    def _path(self, obj, outer: Matrix, around: Optional[Box]) -> None:
        fill, stroke = ctypes.c_int(), fz.FPDF_BOOL()
        if not fz.FPDFPath_GetDrawMode(obj, fill, stroke):
            return
        m = _matrix(obj).then(outer)
        self.paths.append((obj, m, bool(fill.value), bool(stroke.value)))
        if fill.value:
            count = fz.FPDFPath_CountSegments(obj)
            box = _corners(count, lambda i: fz.FPDFPath_GetPathSegment(obj, i), m)
            if box:
                self._flat(obj, box, fz.FPDFPageObj_GetFillColor, outer, around)
            elif box := _bounds(obj, outer):
                self.shapes.append(Shape(self.order, box, None, True))
        if stroke.value:
            wide = _stroke_width(obj, m)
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

    def is_scan(self, letters: int, tp) -> bool:
        """A picture as large as the page and next to no text, also not an unseen one: that is
        the layer of an earlier OCR, over the picture or behind it."""
        def area(b: Box) -> float:
            return max(0.0, b.right - b.left) * max(0.0, b.top - b.bottom)
        if letters >= SCAN_LETTERS or sum(area(b.cut(self.paper)) for _, b in self.images) < SCAN_AREA * area(self.paper):
            return False
        return UNSEEN_LETTERS > sum(
            _letter_count(obj, tp) for order, obj, outer, _ in self.texts
            if fz.FPDFTextObj_GetTextRenderMode(obj) == fz.FPDF_TEXTRENDERMODE_INVISIBLE
            or (box := _bounds(obj, outer)) and any(n > order and image.has(*_middle(box)) for n, image in self.images))

    def fits_ocr(self) -> bool:
        p = self.paper
        return self.pixels * (p.right - p.left) * (p.top - p.bottom) / 5184 <= SCAN_PIXELS

    def rules(self) -> list[Box]:
        """Drawn lines and the edges of filled rectangles, where they are upright."""
        out: list[Box] = []
        pieces = 0
        for obj, m, filled, stroked in self.paths:
            pieces += fz.FPDFPath_CountSegments(obj)
            if len(out) > grid.MANY or pieces > 10 * grid.MANY:
                return []           # a drawing
            if stroked:
                wide = _stroke_width(obj, m)
                for (thin, straight), (drawn, _) in zip(_strokes(obj, m, 0.0), _strokes(obj, m, wide / 2)):
                    if straight:    # a line can be wider than it is long
                        out.append(thin if max(thin.right - thin.left, thin.top - thin.bottom) >= wide else drawn)
            elif filled and (b := _corners(fz.FPDFPath_CountSegments(obj),
                                           lambda i: fz.FPDFPath_GetPathSegment(obj, i), m)):
                if min(b.right - b.left, b.top - b.bottom) < 3:
                    out.append(b)       # a line drawn as a thin rectangle
                else:
                    out += [b._replace(right=b.left), b._replace(left=b.right), b._replace(top=b.bottom),
                            b._replace(bottom=b.top)]
        return out

    def hidden(self, tp, until: float = math.inf) -> dict[int, list[Check]]:
        """The text objects that are hidden or partly hidden, by address."""
        out = {}
        for order, obj, outer, clip in self.texts:
            if time.monotonic() > until:
                raise TimeoutError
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
        colour = self._like_background(order, box, inks[0])
        # Some scanners write the text in white and lay the picture of the page over it.
        if colour and any(n > order and image.has(*_middle(box)) for n, image in self.images):
            colour = []
        return checks + colour

    def _like_background(self, order: int, box: Box, ink: tuple) -> list[Check]:
        white = _same(ink, WHITE)
        # What was drawn there before the text, the last one first: the text stands on it.
        near = [s for s in map(self.shapes.__getitem__, reversed(self.bands.near(box.bottom, box.top)))
                if s.order < order]
        if not white and not any(s.colour and _same(s.colour, ink) and _behind(s.box, box)
                                 and min(s.box.right - s.box.left, s.box.top - s.box.bottom) >= TINY for s in near):
            return []
        below: list[Shape] = []
        for s in near:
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


def _stroke_width(obj, m: Matrix) -> float:
    width = ctypes.c_float()
    return width.value * math.sqrt(abs(m.a * m.d - m.b * m.c)) if fz.FPDFPageObj_GetStrokeWidth(obj, width) else 0.0


def _strokes(obj, m: Matrix, half: float):
    """Every piece of a drawn line as a box, and whether it is upright and straight."""
    # Without a cap a line is not longer than its points say. Some programs draw a rule
    # over the whole page as a line of half a point that is 450 points wide.
    ends = 0.0 if fz.FPDFPageObj_GetLineCap(obj) == fz.FPDF_LINECAP_BUTT else half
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
            wide, high = box.right - box.left, box.top - box.bottom
            if bent or min(wide, high) >= 0.05:
                yield box.grown(half), False
            else:
                x, y = (ends, half) if wide > high else (half, ends)
                yield Box(box.left - x, box.bottom - y, box.right + x, box.top + y), True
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
    count = _letter_count(obj, tp)
    quad = fz.FS_QUADPOINTSF()
    if not count or not fz.FPDFPageObj_GetRotatedBounds(obj, quad):
        return False
    a, b, c = (outer.at(*p) for p in ((quad.x1, quad.y1), (quad.x2, quad.y2), (quad.x3, quad.y3)))
    return min(math.dist(b, c), 3 * math.dist(a, b) / count) < TINY


# ==============================================================================
# From items to blocks
# ==============================================================================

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


class _Seen(NamedTuple):
    """A visible character of a text page."""
    index: int
    text: str
    box: Optional[Box]
    space: bool         # a space or a line break stood before it
    line: bool          # a line break did
    object: int


def _seen(tp, hidden: dict[int, list[Check]], count: Counter):
    """The characters that show, in the order of the file. The others are counted."""
    left, right, bottom, top = (ctypes.c_double() for _ in range(4))

    def box_of(i: int) -> Optional[Box]:
        found = fz.FPDFText_GetCharBox(tp, i, left, right, bottom, top)
        return Box(left.value, bottom.value, right.value, top.value) if found else None

    hidden = _mostly_seen(tp, hidden, box_of)
    space = line = False
    for i in range(fz.FPDFText_CountChars(tp)):
        code = fz.FPDFText_GetUnicode(tp, i)
        c = chr(code) if 0 < code < 0x110000 else ""
        if not c.strip():
            space, line = True, line or c in "\r\n" and bool(c)
            continue
        obj = _address(fz.FPDFText_GetTextObject(tp, i))
        checks, box = hidden.get(obj, ()), box_of(i)
        why = next((why for why, shows in checks if shows is None or box and not shows(box)), None)
        if why:
            count[why] += 1
            continue
        yield _Seen(i, c, box, space, line, obj)
        space = line = False


def _placed(items: list, seen, paper: Box, turn: int):
    """Every character with the item it lies in, or None."""
    bands, last = _Bands(), None
    for n, i in enumerate(items):
        bands.add(i.y - 1, i.y + i.height + 1, n)

    def inside(n: int, x: float, y: float, slack: float) -> bool:
        i = items[n]
        return (i.x - slack <= x <= i.x + i.width + slack and i.y - slack <= y <= i.y + i.height + slack)

    for c in seen:
        n = None
        if items and c.box:
            x, y = _view(paper, turn, *_middle(c.box))
            if last is not None and inside(last, x, y, 0):
                n = last
            else:
                near = bands.near(y, y)
                n = next((k for k in near if inside(k, x, y, 0)), next((k for k in near if inside(k, x, y, 1)), None))
        yield c, n
        last = n


def _item_texts(items: list, placed) -> tuple[list[str], str]:
    """The text of every item from PDFium's characters, and the text that lies in no item."""
    texts = [""] * len(items)
    loose: list[str] = []
    last = None
    for c, n in placed:
        if n is None:
            loose.append(("\n" if c.line else " " if c.space or last is not None else "") + c.text)
        else:
            texts[n] += (" " if c.space and texts[n] else "") + c.text
        last = n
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


def _rows(block) -> list:
    return ([block.header] if block.header else []) + (block.rows or [])


def _once(rows: list[list], items: list) -> dict[int, int]:
    """liteparse can put an item into several cells. It belongs to the one in whose
    column it stands. Returned: the item and the number of its cell, counted through."""
    cells = [(column, cell) for row in rows for column, cell in enumerate(row)]
    count = Counter(n for _, cell in cells for n in set(cell.text_item_indices))
    middle = lambda n: items[n].x + items[n].width / 2      # noqa: E731
    columns: dict[int, list[float]] = {}
    for column, cell in cells:
        columns.setdefault(column, []).extend(middle(n) for n in cell.text_item_indices if count[n] == 1)
    centre = {column: sorted(v)[len(v) // 2] for column, v in columns.items() if v}
    best: dict[int, tuple[float, int]] = {}
    for at, (column, cell) in enumerate(cells):
        for n in cell.text_item_indices:
            far = abs(centre[column] - middle(n)) if column in centre else math.inf
            best[n] = min(best.get(n, (math.inf, at)), (far, at))
    return {n: at for n, (_, at) in best.items()}


def _table(block, items: list, texts: list[str]) -> str:
    """Cells that a neighbour covers are empty, so every column keeps its place."""
    rows = _rows(block)
    home, at = _once(rows, items), -1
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
            column, at = len(cells), at + 1
            text = _join(_lines([n for n in cell.text_item_indices if home[n] == at], items, texts, cell.text or ""))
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
# A page with justified text that was taken apart
# ==============================================================================

def _side_by_side(items: list) -> bool:
    """Whether two items share a line. Without that there is no table and no column."""
    end = -math.inf
    for i in sorted(items, key=lambda i: i.y + i.height / 2):
        if i.y + i.height / 2 < end:
            return True
        end = i.y + i.height / 2 + i.height / 4
    return False


def _flow_chars(tp, seen: list[_Seen], paper: Box, turn: int):
    loose, x, y = fz.FS_RECTF(), ctypes.c_double(), ctypes.c_double()
    upright, last = True, None
    for c in seen:
        # Should one of these fail, the character stays at the place of the one before.
        fz.FPDFText_GetLooseCharBox(tp, c.index, loose)
        fz.FPDFText_GetCharOrigin(tp, c.index, x, y)
        if c.object != last:        # a text object has one direction
            last = c.object
            upright = (round(math.degrees(fz.FPDFText_GetCharAngle(tp, c.index))) + turn) % 360 in (0, 1, 359)
        a, b = _view(paper, turn, loose.left, loose.bottom), _view(paper, turn, loose.right, loose.top)
        yield flow.Char(c.index, c.text.translate(_HYPHENS), min(a[0], b[0]), max(a[0], b[0]),
                        _view(paper, turn, x.value, y.value)[1], abs(a[1] - b[1]) or 1.0, upright, c.space, c.object)


def _islands(found: list, running: set[int]) -> list[list]:
    """What stands between the running text: the lines in which a table can be. One that
    goes on in the next column of the page is two."""
    sides = {(round(line.left), round(line.right)) for line in found if id(line) in running}

    def beside(island: list, line) -> bool:
        return line.y < island[0].y - line.height and any(
            island[-1].right < left + 1 and line.left > left - 1 and line.right < right + 4 for left, right in sides)
    out: list[list] = [[]]
    for line in found:
        if id(line) not in running:
            if out[-1] and beside(out[-1], line):
                out.append([])
            out[-1].append(line)
        elif out[-1]:
            out.append([])
    return [i for i in out if len(i) > 1 and any(line.gaps() for line in i)]


class _Sheet:
    """A copy of the page with some of the islands, none beside another. Each stands
    between lines of text as wide as itself: on an empty page liteparse would take the
    columns of a table for those of the page."""
    ABOVE = 4       # lines

    def __init__(self):
        self.islands: list[tuple[float, float, list]] = []      # from, to, lines

    def takes(self, island: list) -> bool:
        room = 1.5 * self.ABOVE * max(line.height for line in island)
        top, end = min(line.y for line in island) - room, max(line.y for line in island) + room
        if any(top < e and t < end for t, e, _ in self.islands):
            return False
        self.islands.append((top, end, island))
        return True

    def draw(self, copy, raw, places: dict[int, int], left: float, right: float, paper: Box, turn: int) -> None:
        keep = {places.get(c.object) for *_, island in self.islands for line in island for w in line.words for c in w}
        for i in range(fz.FPDFPage_CountObjects(raw) - 1, -1, -1):
            obj = fz.FPDFPage_GetObject(raw, i)
            if i not in keep and fz.FPDFPageObj_GetType(obj) == fz.FPDF_PAGEOBJ_TEXT \
                    and fz.FPDFPage_RemoveObject(raw, obj):
                fz.FPDFPageObj_Destroy(obj)
        for *_, island in self.islands:
            height = sorted(line.height for line in island)[len(island) // 2]
            top, end = min(line.y for line in island), max(line.y for line in island)
            for n in range(1, self.ABOVE + 1):
                for y in (top - height * (0.8 + 1.15 * n), end + height * (0.8 + 1.15 * n)):
                    _write(copy, raw, left, right, y, height, paper, turn)


def _write(copy, raw, left: float, right: float, y: float, height: float, paper: Box, turn: int) -> None:
    """A line of words of different lengths, so that their gaps do not line up."""
    words, length = "", int((right - left) / height * 2)
    while len(words) < length:
        words += "n" * (2 + (7 * len(words) + int(y)) % 8) + " "
    obj = fz.FPDFPageObj_NewTextObj(copy.raw, b"Helvetica", 0.8 * height)
    text = (words[:length].strip() + "n\0").encode("utf-16-le")
    fz.FPDFText_SetText(obj, ctypes.cast(text, fz.FPDF_WIDESTRING))
    box = _bounds(obj, _PLAIN)
    wide = (right - left) / (box.right - box.left) if box and box.right > box.left else 1
    sin, cos = {0: (0, 1), 90: (1, 0), 180: (0, -1), 270: (-1, 0)}[turn]
    at = {0: (paper.left + left, paper.top - y), 90: (paper.left + y, paper.bottom + left),
          180: (paper.right - left, paper.bottom + y), 270: (paper.right - y, paper.top - left)}[turn]
    fz.FPDFPageObj_Transform(obj, wide, 0, 0, 1, 0, 0)
    fz.FPDFPageObj_Transform(obj, cos, sin, -sin, cos, *at)
    fz.FPDFPage_InsertObject(raw, obj)


def _tables_between(pdf, page, number: int, lite: LiteParse, found: list, running: set[int],
                    seen: list[_Seen], paper: Box, turn: int) -> tuple[list[str], dict[int, int]]:
    """The tables outside the running text, and by character the table it is in."""
    sheets: list[_Sheet] = []
    tables, where = [], {}
    for island in _islands(found, running):
        rows, cells = flow.table(island)
        if rows:
            where.update((c.index, len(tables)) for line in rows for w in line.words for c in w)
            tables.append("\n".join(map(table_row, cells)))
            continue
        if not any(s.takes(island) for s in sheets) and len(sheets) < MAX_SHEETS:
            sheets.append(_Sheet())
            sheets[-1].takes(island)
    if not sheets:
        return tables, where
    places = {_address(fz.FPDFPage_GetObject(page.raw, i)): i for i in range(fz.FPDFPage_CountObjects(page.raw))}
    left, right = min(line.left for line in found), max(line.right for line in found)
    copy = pdfium.PdfDocument.new()
    try:
        for n, sheet in enumerate(sheets):
            copy.import_pages(pdf, [number - 1])
            drawn = copy[n]
            sheet.draw(copy, drawn.raw, places, left, right, paper, turn)
            drawn.gen_content()
            drawn.close()
        data = io.BytesIO()
        copy.save(data)
    finally:
        copy.close()
    for batch in lite.parse_batches(data.getvalue(), 1):
        for laid_out in batch.result.pages:
            items = laid_out.text_items
            mine = {c.index for *_, island in sheets[laid_out.page_num - 1].islands
                    for line in island for w in line.words for c in w}
            placed = list(_placed(items, (c for c in seen if c.index in mine), paper, turn))
            texts = [t.translate(_HYPHENS) for t in _item_texts(items, placed)[0]]
            for b in laid_out.blocks or []:
                if b.kind in ("table", "merged_table"):
                    held = {n for row in _rows(b) for cell in row for n in cell.text_item_indices}
                    where.update((c.index, len(tables)) for c, n in placed if n in held)
                    tables.append(_table(b, items, texts))
    return tables, where


def _drawn_tables(grids: list, found: list) -> tuple[list[str], dict[int, int]]:
    """The tables whose lines tell the cells, and by character the table it is in."""
    tables, where = [], {}
    for g in grids:
        chars = [c for line in found if g.has(*line.middle()) for w in line.words for c in w if c.index not in where]
        rows = g.rows(chars) if all(c.upright for c in chars) else None
        if rows:
            where.update((c.index, len(tables)) for c in chars)
            tables.append("\n".join(filter(None, (
                table_row([_join([flow.text(line.words) for line in cell]) for cell in row]) for row in rows))))
    return tables, where


def _again(pdf, page, number: int, lite: Optional[LiteParse], before, found: list, paragraphs: list,
           grids: list, seen: list[_Seen], paper: Box, turn: int, heading: Optional[str]) -> list[Block]:
    """The text in the order of the file, with the tables that lie between the running text.
    Without ``lite`` no tables are looked for."""
    running = {id(line) for p in paragraphs for line in p}
    tables, where = _drawn_tables(grids, found)
    ruled = {id(line) for line in found if any(c.index in where for w in line.words for c in w)}
    try:
        if lite:
            more, places = _tables_between(pdf, page, number, lite, found, running | ruled, seen, paper, turn)
            where.update((c, n + len(tables)) for c, n in places.items())
            tables += more
    except MemoryError:
        raise
    except BaseException as e:      # as in _layouts; the text is there without them
        logger.warning("no second look for tables: %s", type(e).__name__)

    pieces: list[list] = []         # table or None, line, words
    for line in found:
        for word in line.words:
            for n, part in groupby(word, key=lambda c: where.get(c.index)):
                if pieces and pieces[-1][0] == n and pieces[-1][1] is line:
                    pieces[-1][2].append(list(part))
                else:
                    pieces.append([n, line, [list(part)]])
    titles = [(b.bbox, flow.letters(b.text or "")) for b in (before.blocks or []) if b.kind == "heading" and b.bbox]

    def title(line, words: list) -> Optional[int]:
        """The heading this line belongs to."""
        said = flow.letters(flow.text(words))
        return next((n for n, (b, t) in enumerate(titles) if said and said in t
                     and b.y - 1 <= line.y <= b.y + b.height + 1 and b.x - 1 <= line.left <= b.x + b.width), None)

    out: list[Block] = []
    rows: list[str] = []        # finished pieces that stay in one block: labels, formulas
    run: list = []              # the lines of the piece at hand, their words
    now = None                  # "running", "other" or the number of a heading

    def close() -> None:
        nonlocal heading
        titled = isinstance(now, int)
        parts = rows + [_join([flow.text(w) for _, w in run])]
        said = (_join(parts) if titled else "\n".join(parts)).strip()
        rows.clear()
        run.clear()
        if said:
            heading = said if titled else heading
            out.append(Block(said, "heading" if titled else "text", number, heading))

    done = set()
    for n, line, words in pieces:
        if n is not None:
            if n not in done:
                close()
                done.add(n)
                if tables[n]:
                    out.append(Block(tables[n], "table", number, heading))
            continue
        kind = title(line, words)
        if kind is None:
            kind = "running" if id(line) in running else "other"
        before_it = [a for a, _ in run[-3:]]
        if kind != now and (isinstance(kind, int) or isinstance(now, int)):
            close()
        elif run and not flow.follows(before_it, line) and not flow.goes_on_above(before_it, line):
            if "running" in (kind, now):
                close()
            else:
                rows.append(_join([flow.text(w) for _, w in run]))
                run.clear()
        now = kind
        run.append((line, words))
    close()
    return out


# ==============================================================================
# The document
# ==============================================================================

def _layouts(lite: LiteParse, data: bytes, pages: int):
    """Per batch: the page numbers, liteparse's pages by number, and the seconds it took.
    After an error of the library as a whole the pages come without layout."""
    batches = None
    for start in range(0, pages, BATCH):
        found, began = {}, time.monotonic()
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
        yield range(start + 1, min(start + BATCH, pages) + 1), found, time.monotonic() - began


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
    columns: list[flow.Edges] = []
    scans: list[tuple[int, bool]] = []      # page, small enough for OCR
    drawn: list[tuple[int, bool]] = []      # the same for all pages with anything on them
    for numbers, found, seconds in _layouts(lite, data, min(total, MAX_PAGES)):
        if numbers[0] > 1 and numbers[0] % REOPEN == 1:
            pdf.close()
            pdf = pdfium.PdfDocument(data)
        for number in numbers:
            # Up to MAX_SHEETS more pages like this one, and liteparse cannot be stopped.
            in_time = time.monotonic() + MAX_SHEETS * seconds < until
            try:
                new, plain, picture = _page(pdf, number, found.get(number), hidden, heading,
                                   lite if in_time else None, max(until, time.monotonic()) + LATE_S, columns)
            except TimeoutError:
                break
            except pdfium.PdfiumError:
                warnings.add("page_failed")
                done = number
                continue
            if plain:
                warnings.add("plain")
            if picture:
                scan, fits = picture
                drawn.append((number, fits))
                if scan:
                    scans.append((number, fits))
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
    if not blocks:      # a file without any text can also be drawn letters or half a page of picture
        scans = drawn
    meta = {"pages": total, "pages_read": done, "scans": ranges([n for n, fits in scans if fits][:MAX_SCANS])}
    if scans:
        meta["scan_pages"] = len(scans)
    if hidden:
        meta["hidden"] = dict(hidden)
    return Parsed("ok", blocks, meta, sorted(warnings))


def _checked(pdf, page, tp, number: int, lite: Optional[LiteParse], laid_out, blocks: list[Block], drawn: _Page,
             seen: list[_Seen], paper: Box, turn: int, heading: Optional[str],
             columns: list[flow.Edges]) -> list[Block]:
    """The blocks, read again if justified text was taken apart. ``columns`` as in _page."""
    found = flow.lines(_flow_chars(tp.raw, seen, paper, turn))
    shown = [_around([_view(paper, turn, b.left, b.bottom), _view(paper, turn, b.right, b.top)])
             for b in drawn.rules()]
    grids = grid.grids([grid.Rule(*b) for b in shown])
    # What stands in the cells of a drawn table is no column of the page.
    paragraphs, columns[:] = flow.running(
        [line for line in found if not any(g.has(*line.middle()) for g in grids)], columns)
    prose = "".join(b.text for b in blocks if b.kind != "table")
    cells = [c for b in blocks if b.kind == "table" for c in re.split(r" \| |\n", b.text)]
    if flow.columns(paragraphs) or flow.torn(paragraphs, prose, cells):
        return _again(pdf, page, number, lite, laid_out, found, paragraphs, grids, seen, paper, turn, heading)
    return blocks


def _page(pdf, number: int, laid_out, hidden: Counter, heading: Optional[str],
          lite: Optional[LiteParse], until: float, columns: list[flow.Edges]) -> tuple[list[Block], bool, Optional[tuple[bool, bool]]]:
    """``columns``: those of the page before, then those of this one. Returned: the blocks, whether
    they are without layout, and of a page that is not empty whether it is a scan and small
    enough for OCR."""
    page = pdf[number - 1]
    try:
        tp = page.get_textpage()
        paper, turn = Box(*page.get_bbox()), page.get_rotation()
        drawn = _Page(page.raw, paper)
        unseen = drawn.hidden(tp.raw, until)
        items = laid_out.text_items if laid_out else []
        if not unseen and laid_out and _ink("".join(i.text for i in items)) == _ink(tp.get_text_range()):
            seen, texts, loose = None, [i.text.translate(_HYPHENS) for i in items], ""
        else:
            seen = list(_seen(tp.raw, unseen, hidden))
            texts, loose = _item_texts(items, _placed(items, seen, paper, turn))
            texts, loose = [t.translate(_HYPHENS) for t in texts], loose.translate(_HYPHENS)
        blocks = _page_blocks(number, laid_out, texts, loose, heading)
        if _side_by_side(items):
            if seen is None:        # nothing is hidden then
                seen = list(_seen(tp.raw, {}, hidden))
            try:
                blocks = _checked(pdf, page, tp, number, lite, laid_out, blocks, drawn, seen,
                                  paper, turn, heading, columns)
            except MemoryError:
                raise
            except Exception as e:      # better this page as liteparse has it than no document
                logger.warning("no second look at a page: %s", type(e).__name__)
        # Asked here: the objects are gone when the page is closed.
        scan = drawn.is_scan(sum(c.isalnum() for b in blocks for c in b.text), tp.raw)
        return blocks, laid_out is None, (scan, drawn.fits_ocr()) if drawn.order else None
    finally:
        page.close()
