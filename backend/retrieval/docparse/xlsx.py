"""XLSX and XLSM, read from their XML. Macros are not looked at.

A sheet is read row by row and never as a whole, so its size does not matter, and one that
claims a million rows costs nothing. Formulas count with the value that the last program
stored; a file written by a script may have none, and then the cell is empty.
Not read: charts, text boxes, headers and footers, names of ranges.

Hidden are sheets, rows (also by a filter) and columns, numbers and texts whose format shows
nothing, and white or tiny text, also a part of a cell. What is unclear stays, as in word.py.
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
import zlib
from typing import Iterator, Optional, Union

from lxml import etree

from . import Parsed, numfmt
from .rows import Number, Taker
from .word import _child, _get, _part, _rgb, _same, _tag

MAX_SHARED = 60_000_000     # characters of all texts, which stay in memory
MAX_MERGED = 100_000
HIDDEN_ROWS = 1000          # read of a hidden sheet, to know that there is something
MAX_COLUMN = 16_384
WHITE = (255, 255, 255)

# What stands behind the rows but is needed with them. Found without parsing the sheet twice.
_BEHIND = re.compile(rb'mergeCell [^>]{0,80}?ref="([A-Z]{1,3})(\d{1,7}):([A-Z]{1,3})(\d{1,7})"|(<(?:\w+:)?(?:tablePart|conditionalFormatting|picture)\b)')


def column_number(letters: str) -> int:
    n = 0
    for c in letters:
        n = n * 26 + ord(c) - 64
    return n


def _place(ref: str) -> tuple[int, int]:
    """(row, column) of B7."""
    m = re.fullmatch(r"([A-Z]{1,3})(\d{1,7})", ref)
    return (int(m[2]), column_number(m[1])) if m else (0, 0)


Runs = list[tuple[str, Optional[tuple]]]      # texts of one cell, and the _font of each; None: that of the cell


def _text(el) -> Union[str, Runs]:
    """Of a shared or inline text, without the reading aid of Japanese."""
    runs, plain = [], True
    for part in el:
        look = _child(part, "rPr") if _tag(part) == "r" else None
        plain = plain and look is None
        if _tag(part) in ("t", "r"):
            runs.append(("".join(t.text or "" for t in ([part] if _tag(part) == "t" else part) if _tag(t) == "t"),
                         _font(look) if look is not None else None))
    return "".join(text for text, _ in runs) if plain else runs


def _colour(el) -> Optional[tuple]:
    if el is None or float(_get(el, "tint") or 0):
        return None
    if _get(el, "theme") == "0" or _get(el, "indexed") in ("1", "9"):
        return WHITE
    return _rgb((_get(el, "rgb") or "")[-6:])


def _font(font) -> tuple:
    """(colour, whether it is too small to see)."""
    size = _get(_child(font, "sz"), "val") if _child(font, "sz") is not None else None
    return _colour(_child(font, "color")), bool(size) and float(size) <= 1


def _why(font: tuple, behind: Optional[tuple]) -> Optional[str]:
    colour, tiny = font
    return "tiny" if tiny else "colour" if colour and behind and _same(colour, behind) else None


def _elements(z: zipfile.ZipFile, name: str, *tags: str) -> Iterator:
    """The elements of these names, each gone from memory after its turn."""
    with z.open(name) as f:
        for _, el in etree.iterparse(f, events=("end",), tag=[f"{{*}}{t}" for t in tags], resolve_entities=False,
                                     no_network=True, load_dtd=False, huge_tree=False, remove_comments=True,
                                     remove_pis=True):
            yield el
            el.clear()
            parent = el.getparent()
            while parent is not None and el.getprevious() is not None:
                del parent[0]


class _Styles:
    """For the number of a style: its format, and why nobody sees a cell that has it."""

    def __init__(self, root):
        self.formats: list[str] = []
        self.unseen: dict[int, str] = {}
        self.behind: list[Optional[tuple]] = []
        self.no_text: set[int] = set()
        if root is None:
            return
        own = {_get(f, "numFmtId"): _get(f, "formatCode") or "" for f in _list(root, "numFmts")}
        fonts, fills = [_font(f) for f in _list(root, "fonts")], [self._fill(f) for f in _list(root, "fills")]
        for n, xf in enumerate(_list(root, "cellXfs")):
            key = _get(xf, "numFmtId") or "0"
            code = own.get(key) or numfmt.BUILTIN.get(int(key) if key.isdigit() else 0, "General")
            self.formats.append(code)
            if numfmt.hides_text(code):
                self.no_text.add(n)
            self.behind.append(_at(fills, _get(xf, "fillId"), None))
            if why := _why(_at(fonts, _get(xf, "fontId"), (None, False)), self.behind[-1]):
                self.unseen[n] = why

    def _fill(self, fill) -> Optional[tuple]:
        """The paper is white. None: a pattern or a colour that is not known."""
        pattern = _child(fill, "patternFill")
        kind = (_get(pattern, "patternType") or "none") if pattern is not None else ""
        return WHITE if kind == "none" else _colour(_child(pattern, "fgColor")) if kind == "solid" else None


def _list(root, name: str) -> list:
    found = _child(root, name)
    return list(found) if found is not None else []


def _at(items: list, index: Optional[str], default):
    n = int(index) if index and index.isdigit() else 0
    return items[n] if n < len(items) else default


def _related(z: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    """{id: (kind, part)} of what ``part`` refers to, "" for the whole package."""
    names = {n.lower(): n for n in z.namelist()}
    folder, name = posixpath.split(part)
    rels = names.get(posixpath.join(folder, "_rels", name + ".rels").lower())
    out = {}
    for r in _part(z, rels) if rels else ():
        target = posixpath.normpath(posixpath.join("/", folder, _get(r, "Target") or "")).lstrip("/").lower()
        if (_get(r, "TargetMode") or "") != "External" and target in names:
            out[_get(r, "Id") or ""] = (_get(r, "Type") or "").rpartition("/")[2], names[target]
    return out


class _Book:
    def __init__(self, z: zipfile.ZipFile, until: float):
        self.z = z
        self.main = next(p for k, p in _related(z, "").values() if k == "officeDocument")
        root = _part(z, self.main)
        if _tag(root) != "workbook":
            raise KeyError("no workbook")
        self.related = _related(z, self.main)
        by_kind = {k: p for k, p in self.related.values()}
        self.styles = _Styles(_part(z, by_kind["styles"]) if "styles" in by_kind else None)
        props = _child(root, "workbookPr")
        self.from_1904 = props is not None and _get(props, "date1904") in ("1", "true")
        self.taker = Taker(self.show, until)
        self.shared = self._shared(by_kind.get("sharedStrings"))
        self.sheets = [(_get(s, "name") or "", (_get(s, "state") or "visible") != "visible", self.related[_rel(s)][1])
                       for s in _list(root, "sheets") if self.related.get(_rel(s), ("",))[0] == "worksheet"]

    def show(self, number: Number) -> Optional[str]:
        raw, style = number
        try:
            return numfmt.show(float(raw), _at(self.styles.formats, str(style), "General"), self.from_1904)
        except (ValueError, OverflowError):
            return raw

    def _shared(self, part: Optional[str]) -> list[Union[str, Runs]]:
        out, size = [], 0
        for el in _elements(self.z, part, "si") if part else ():
            out.append(_text(el))
            size += len(out[-1]) + 50 if isinstance(out[-1], str) else sum(len(t) + 200 for t, _ in out[-1])
            if size > MAX_SHARED or not len(out) % 4096 and self.taker.late():
                self.taker.cut = True
                break
        return out

    def read(self) -> Parsed:
        # The visible ones first: they must not wait for what nobody sees.
        for name, hidden, part in sorted(self.sheets, key=lambda s: s[1]):
            if self.taker.late():
                break
            self._sheet(name, hidden, part)
        return self.taker.parsed()

    def _behind(self, part: str) -> tuple[dict, bool]:
        """Cells merged downwards, and whether something else may colour a cell."""
        merged, unclear, rest = {}, False, b""
        with self.z.open(part) as f:
            while (piece := f.read(1 << 20)) and not self.taker.late():
                for m in _BEHIND.finditer(rest + piece):
                    if m[5]:
                        unclear = True
                    elif m[2] != m[4] and len(merged) < MAX_MERGED:
                        merged[int(m[2]), column_number(m[1].decode())] = int(m[4])
                rest = piece[-200:]
        return merged, unclear

    def _comments(self, part: str) -> dict:
        """The newer form has the answers too, and the older one then only repeats it."""
        found: dict = {}
        for kind, name in sorted(_related(self.z, part).values(), key=lambda r: r[0] != "threadedComment"):
            if kind not in ("threadedComment", "comments"):
                continue
            newer = kind == "threadedComment"
            here: dict = {}
            for el in _part(self.z, name).iter():
                if _tag(el) == ("threadedComment" if newer else "comment"):
                    text = _child(el, "text")
                    if text is not None:
                        here.setdefault(_place(_get(el, "ref") or ""), []).append(
                            (text.text or "") if newer else self._seen(_text(text), None, None, True))
            found = {**{k: " / ".join(v) for k, v in here.items()}, **found}
        return found

    def _seen(self, runs: Union[str, Runs], why: Optional[str], behind: Optional[tuple], unclear: bool) -> str:
        """What a person sees of a text. ``why``: the reason to hide those without a format of their own."""
        if isinstance(runs, str):
            return runs
        out = []
        for text, font in runs:
            reason = why if font is None or why == "invisible" else _why(font, behind)
            if reason and not (reason == "colour" and unclear):
                self.taker.hide(text, reason)
            else:
                out.append(text)
        return "".join(out)

    def _sheet(self, name: str, hidden: bool, part: str) -> None:
        taker, shared, styles = self.taker, self.shared, self.styles
        merged, unclear = self._behind(part)
        unseen = {n: why for n, why in styles.unseen.items() if why == "tiny" or not unclear}
        hidden_columns: set[int] = set()
        started = False
        all_rows_hidden = False
        comments = self._comments(part)
        number, count, columns = 0, 0, {}
        for el in _elements(self.z, part, "row", "cols", "sheetFormatPr"):
            kind = _tag(el)
            if kind == "sheetFormatPr":
                all_rows_hidden = _get(el, "zeroHeight") in ("1", "true")
                continue
            if kind == "cols":
                for c in el:
                    if _get(c, "hidden") in ("1", "true") or _get(c, "width") in ("0", "0.0"):
                        first, last = int(_get(c, "min") or 0), int(_get(c, "max") or 0)
                        hidden_columns.update(range(first, min(last, MAX_COLUMN) + 1))
                continue
            if not started:
                taker.sheet(name, comments, merged, frozenset(hidden_columns), hidden)
                started = True
            count += 1
            if not count % 512 and taker.late() or hidden and count > HIDDEN_ROWS:
                break
            number = int(el.get("r") or number + 1)
            cells: list = []
            column = 0
            for c in el:
                ref = c.get("r")
                if ref:
                    letters = ref.rstrip("0123456789")
                    column = columns.get(letters) or columns.setdefault(letters, column_number(letters))
                else:
                    column += 1
                kind, value = c.get("t"), None
                for part_ in c:
                    tag = part_.tag
                    if tag.endswith("}v"):
                        value = part_.text
                    elif tag.endswith("}is"):
                        value = _text(part_)
                if not value:
                    continue
                style = int(c.get("s") or 0)
                if kind is None or kind == "n":
                    cell = value, style
                elif kind == "s":
                    index = int(value)
                    cell = shared[index] if index < len(shared) else ""
                else:
                    cell = value if kind != "b" else "TRUE" if value == "1" else "FALSE"
                why = unseen.get(style) or ("invisible" if style in styles.no_text and not isinstance(cell, tuple) else None)
                if isinstance(cell, list):
                    cells.append((column, self._seen(cell, why, _at(styles.behind, str(style), WHITE), unclear)))
                elif why:
                    taker.hide(cell, why)
                else:
                    cells.append((column, cell))
            own = el.get("hidden")
            taker.row(number, cells, own in ("1", "true") or own is None and all_rows_hidden or el.get("ht") == "0")
        if not started:
            taker.sheet(name, comments, hidden=hidden)
        taker.end_sheet()


def _rel(sheet) -> str:
    """r:id. The attribute sheetId has another name and is not it."""
    return _get(sheet, "id") or ""


def parse(data: bytes, until: float) -> Parsed:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return _Book(z, until).read()
    except (zipfile.BadZipFile, KeyError, StopIteration, etree.XMLSyntaxError, EOFError, ValueError,
            NotImplementedError, RuntimeError, OSError, zlib.error) as e:
        return Parsed("password" if "password" in str(e) else "damaged")
