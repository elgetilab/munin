"""DOCX, read from its XML.

In document order, so a table stays next to its prose. A cell merged across
columns appears once, one merged downwards in each of its rows. Tracked
insertions and content controls are read, tracked deletions are not.
Not read: headers, footers, footnotes, text boxes, tables inside a cell.

Hidden text is judged per run. What is unclear stays.
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
import zlib
from collections import Counter
from typing import Iterator, Optional

from lxml import etree

from . import MAX_BLOCKS, MAX_CHARS, Block, Parsed, table_row

# A part this large does not fit into the child's memory as a tree anyway.
MAX_PART = 400 * 1024 * 1024
MAX_HEADERS = 50    # a section has up to three
SAME = 16           # of 255, per channel
WHITE = (255, 255, 255)
UNCLEAR = object()  # a background nobody can name

_HIGHLIGHT = {
    "black": (0, 0, 0), "blue": (0, 0, 255), "cyan": (0, 255, 255), "green": (0, 255, 0),
    "magenta": (255, 0, 255), "red": (255, 0, 0), "yellow": (255, 255, 0), "white": WHITE,
    "darkBlue": (0, 0, 128), "darkCyan": (0, 128, 128), "darkGreen": (0, 128, 0),
    "darkMagenta": (128, 0, 128), "darkRed": (128, 0, 0), "darkYellow": (128, 128, 0),
    "darkGray": (128, 128, 128), "lightGray": (192, 192, 192)}
_HEADING_NAME = re.compile(r"(heading|überschrift) ?\d|title$|titel$", re.I)


def _tag(el) -> str:
    """The name without its namespace: the strict variant of the format has another
    one. Comments and processing instructions have no name."""
    return el.tag.rpartition("}")[2] if isinstance(el.tag, str) else ""


def _get(el, name: str) -> Optional[str]:
    return next((v for k, v in el.attrib.items() if k.rpartition("}")[2] == name), None)


def _child(el, *path: str):
    for name in path:
        el = next((c for c in el if _tag(c) == name), None) if el is not None else None
    return el


def _val(el, *path: str) -> Optional[str]:
    found = _child(el, *path)
    return _get(found, "val") if found is not None else None


def _rgb(value: Optional[str]):
    return tuple(bytes.fromhex(value)) if value and re.fullmatch(r"[0-9A-Fa-f]{6}", value) else None


def _same(a, b) -> bool:
    return all(abs(x - y) <= SAME for x, y in zip(a, b))


def _on(el) -> Optional[bool]:
    """A switch such as <w:vanish/>: absent is None."""
    return None if el is None else (_get(el, "val") or "true").lower() not in ("0", "false", "off", "none")


def _fill(props):
    """The background that rPr, pPr or tcPr sets: a colour, UNCLEAR for a pattern or a
    colour that only the theme knows, None."""
    mark = _HIGHLIGHT.get(_val(props, "highlight") or "")
    if mark:
        return mark
    shd = _child(props, "shd")
    if shd is None:
        return None
    if (_get(shd, "val") or "clear") not in ("clear", "nil"):
        return UNCLEAR
    return _rgb(_get(shd, "fill")) or (UNCLEAR if _get(shd, "themeFill") else None)


class _Styles:
    def __init__(self, root):
        self.by_id, self.default = {}, {}
        self.base = _child(root, "docDefaults", "rPrDefault", "rPr") if root is not None else None
        for s in root if root is not None else ():
            if _tag(s) == "style" and _get(s, "styleId"):
                self.by_id[_get(s, "styleId")] = s
                if (_get(s, "default") or "") in ("1", "true"):
                    self.default[_get(s, "type")] = _get(s, "styleId")

    def chain(self, style_id: Optional[str], kind: str) -> list:
        """The style and those it is based on, nearest first."""
        out, seen = [], set()
        style_id = style_id or self.default.get(kind)
        while style_id in self.by_id and style_id not in seen:
            seen.add(style_id)
            out.append(self.by_id[style_id])
            style_id = _val(out[-1], "basedOn")
        return out

    def is_heading(self, props, chain: list) -> bool:
        level = next((v for p in (props, *(_child(s, "pPr") for s in chain))
                      if p is not None and (v := _val(p, "outlineLvl"))), None)
        if level is not None:
            return level in "012345678"
        return any(_HEADING_NAME.match(_val(s, "name") or "") for s in chain)


class _Reader:
    def __init__(self, document, styles, headers=()):
        self.styles = _Styles(styles)
        self.hidden: Counter = Counter()
        self.blocks: list[Block] = []
        self.heading: Optional[str] = None
        self.size = 0
        self._looks: dict = {}
        # Behind any text there may be a page colour or a picture, also one from the header.
        self.paper = _child(document, "background") is not None or any(
            _tag(e) in ("anchor", "pict") for part in (document, *headers) for e in part.iter())

    # --- one run ----------------------------------------------------------------------

    def _look(self, para_style: Optional[str], run_style: Optional[str], table_style: Optional[str]) -> tuple:
        """What the styles say: hidden, colour, size, background."""
        key = para_style, run_style, table_style
        if key not in self._looks:
            run = [_child(s, "rPr") for s in (self.styles.chain(run_style, "character") if run_style else ())]
            para = self.styles.chain(para_style, "paragraph")
            rprs = [_child(s, "rPr") for s in para]
            # Outside a table no style, not the default one: that is what table_style None means.
            table = [_child(s, "rPr") for s in (self.styles.chain(table_style, "table") if table_style else ())]
            # A switch set by two of the styles is off again, one set by the defaults is on.
            vanish = False
            for group in (run, rprs, table):
                vanish ^= bool(next((v for p in group if p is not None
                                     and (v := _on(_child(p, "vanish"))) is not None), False))
            vanish = vanish or bool(_on(_child(self.styles.base, "vanish")))
            order = [p for p in (*run, *rprs, *table, self.styles.base) if p is not None]
            self._looks[key] = (
                vanish, next((v for p in order if (v := _val(p, "color"))), None),
                next((v for p in order if (v := _val(p, "sz"))), None),
                next((v for p in (*order, *(_child(s, "pPr") for s in para))
                      if p is not None and (v := _fill(p)) is not None), None))
        return self._looks[key]

    def _why_hidden(self, props, para_style, para_fill, around, table_style) -> Optional[str]:
        run_style = _val(props, "rStyle") if props is not None else None
        vanish, colour, size, fill = self._look(para_style, run_style, table_style)
        own = None
        if props is not None:
            direct = _on(_child(props, "vanish"))
            vanish = vanish if direct is None else direct
            colour, size, own = _val(props, "color") or colour, _val(props, "sz") or size, _fill(props)
        if vanish:
            return "invisible"
        if size and size.isdigit() and int(size) <= 2:      # half points
            return "tiny"
        if self._outlined(props, para_style, run_style):
            return None         # white letters with a dark edge can be read
        rgb = _rgb(colour)      # None for "auto", which Word turns to suit the background
        if rgb is None:
            return None
        behind = next((f for f in (own, para_fill, fill, around) if f is not None), None)
        if behind is None:
            behind = UNCLEAR if self.paper else WHITE
        return "colour" if behind is not UNCLEAR and _same(rgb, behind) else None

    def _outlined(self, props, para_style, run_style) -> bool:
        styles = [_child(s, "rPr") for s in ((self.styles.chain(run_style, "character") if run_style else [])
                                             + self.styles.chain(para_style, "paragraph"))]
        # "textOutline" is Word's newer form, with a line inside.
        return any(_on(_child(p, "outline")) or _child(p, "textOutline", "solidFill") is not None
                   or _child(p, "textOutline", "gradFill") is not None for p in (props, *styles) if p is not None)

    @staticmethod
    def _run_text(run) -> str:
        out = []
        for el in run:
            name = _tag(el)
            if name == "t":
                out.append(el.text or "")
            elif name in ("tab", "ptab"):
                out.append("\t")
            elif name == "cr" or name == "br" and (_get(el, "type") or "textWrapping") == "textWrapping":
                out.append("\n")
            elif name == "noBreakHyphen":
                out.append("-")
        return "".join(out)

    def _runs(self, el) -> Iterator:
        """The runs of a paragraph in order, inside links, insertions and content controls too."""
        for c in el:
            name = _tag(c)
            if name == "r":
                yield c
            elif name in ("hyperlink", "ins", "moveTo", "smartTag", "fldSimple", "customXml", "sdt",
                          "sdtContent", "dir", "bdo"):
                yield from self._runs(c)

    def paragraph(self, p, around=None, table_style=None) -> str:
        props = _child(p, "pPr")
        style = _val(props, "pStyle") if props is not None else None
        fill = _fill(props) if props is not None else None
        out = []
        for run in self._runs(p):
            text = self._run_text(run)
            if not text.strip():
                out.append(text)
                continue
            why = self._why_hidden(_child(run, "rPr"), style, fill, around, table_style)
            if why:
                self.hidden[why] += len("".join(text.split()))
            else:
                out.append(text)
        return "".join(out).strip()

    # --- tables -------------------------------------------------------------------------

    def _shaded_table(self, props) -> bool:
        """The style may colour single rows or columns, which is not worked out here."""
        return any(_tag(e) == "shd" and _fill([e]) is not None
                   for s in self.styles.chain(_val(props, "tblStyle") if props is not None else None, "table")
                   for e in s.iter())

    def table(self, tbl) -> str:
        props = _child(tbl, "tblPr")
        base = _fill(props) if props is not None else None
        if base is None and self._shaded_table(props):
            base = UNCLEAR
        style = (_val(props, "tblStyle") if props is not None else None) or self.styles.default.get("table")
        rows, above = [], {}        # column: text of the cell that is merged downwards from there
        for tr in self._inside(tbl, "tr"):
            column = int(_val(tr, "trPr", "gridBefore") or 0)
            # A row can have other table properties. Not every program draws their colour.
            own = _child(tr, "tblPrEx")
            around = UNCLEAR if own is not None and _fill(own) is not None else base
            cells = []
            for tc in self._inside(tr, "tc"):
                cp = _child(tc, "tcPr")
                merge = _child(cp, "vMerge") if cp is not None else None
                if merge is not None and _get(merge, "val") != "restart" and column in above:
                    text = above[column]
                else:
                    fill = _fill(cp) if cp is not None else None
                    # In a cell a line break would look like the end of the row.
                    text = " ".join(" ".join(self.paragraph(p, around if fill is None else fill, style)
                                             for p in self._inside(tc, "p")).split())
                    above.pop(column, None)
                    if merge is not None:
                        above[column] = text
                cells.append(text)
                column += int((_val(cp, "gridSpan") if cp is not None else None) or 1)
            rows.append(table_row(cells))
        return "\n".join(r for r in rows if r)

    def _inside(self, el, wanted: str) -> Iterator:
        """Children of one kind, through the wrappers Word puts around them."""
        for c in el:
            name = _tag(c)
            if name == wanted:
                yield c
            elif name in ("sdt", "sdtContent", "customXml", "ins", "moveTo"):
                yield from self._inside(c, wanted)

    # --- the document -------------------------------------------------------------------

    def body(self, el) -> bool:
        """False when a limit was reached."""
        for c in el:
            name = _tag(c)
            if name == "p":
                text, kind = self.paragraph(c), "text"
                props = _child(c, "pPr")
                style = _val(props, "pStyle") if props is not None else None
                if text and self.styles.is_heading(props, self.styles.chain(style, "paragraph")):
                    kind, self.heading = "heading", " ".join(text.split())
            elif name == "tbl":
                text, kind = self.table(c), "table"
            elif name in ("sdt", "sdtContent", "customXml", "ins", "moveTo"):
                if not self.body(c):
                    return False
                continue
            else:
                continue
            if text:
                if self.size + len(text) > MAX_CHARS or len(self.blocks) == MAX_BLOCKS:
                    return False
                self.size += len(text)
                self.blocks.append(Block(text, kind, heading=self.heading))
        return True


def _part(z: zipfile.ZipFile, name: str):
    if z.getinfo(name).file_size > MAX_PART:
        raise MemoryError(name)
    # No entities, no network: the file is not trusted.
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
                             remove_comments=True, remove_pis=True)
    return etree.fromstring(z.read(name), parser)


def _targets(z: zipfile.ZipFile, part: str, kind: str) -> list[str]:
    """The parts of this kind that belong to ``part``, "" for the whole package. Part
    names have no upper and lower case, and a path in them may go up."""
    names = {n.lower(): n for n in z.namelist()}
    folder, name = posixpath.split(part)
    rels = names.get(posixpath.join(folder, "_rels", name + ".rels").lower())
    out = []
    for r in _part(z, rels) if rels else ():
        if (_get(r, "Type") or "").endswith("/" + kind) and (_get(r, "TargetMode") or "") != "External":
            target = posixpath.normpath(posixpath.join("/", folder, _get(r, "Target") or "")).lstrip("/")
            if target.lower() in names:
                out.append(names[target.lower()])
    return out


def parse(data: bytes) -> Parsed:
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":     # an encrypted DOCX, or an old .doc
        return Parsed("password" if "EncryptedPackage".encode("utf-16-le") in data else "damaged")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            main = next(iter(_targets(z, "", "officeDocument")), "word/document.xml")
            root = _part(z, main)
            styles = next((_part(z, s) for s in _targets(z, main, "styles")), None)
            headers = []
            for name in _targets(z, main, "header")[:MAX_HEADERS]:
                try:
                    headers.append(_part(z, name))
                except (zipfile.BadZipFile, zlib.error, etree.XMLSyntaxError):
                    pass        # only asked for pictures, so no reason to refuse the document
    except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError, EOFError, ValueError,
            NotImplementedError, RuntimeError, OSError, zlib.error) as e:
        return Parsed("password" if "password" in str(e) else "damaged")
    body = _child(root, "body")
    if body is None:
        return Parsed("damaged")
    reader = _Reader(root, styles, headers)
    whole = reader.body(body)
    return Parsed("ok", reader.blocks, {"hidden": dict(reader.hidden)} if reader.hidden else {},
                  [] if whole else ["text_cut"])
