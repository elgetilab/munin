"""The HTML of a mail as lines of text and tables, the way a person sees it.

Nothing is fetched: no picture, style sheet or link is opened, and the child process that
runs this has no network.

Text a person cannot see is judged as in word.py, and what is unclear stays. Styles count from
the element and from <style>, there without @media and only with selectors of names, classes
and ids. Not read: where an element is placed, layers, and text inside pictures.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from itertools import islice
from typing import Optional

from lxml import etree

from . import table_row
from .word import UNCLEAR, WHITE, _same

MAX_RULES = 5000        # of one mail, so that styles cannot use up the time
MAX_CELL = 400          # a longer cell is a part of the page, not of a table
NEVER = {"head", "title", "script", "style", "template", "object", "select", "textarea"}
LINE = {"address", "article", "blockquote", "center", "dd", "div", "dl", "dt", "footer", "form", "header", "li",
        "ol", "pre", "section", "table", "tr", "ul"}
APART = {"h1", "h2", "h3", "h4", "h5", "h6", "hr", "p"}     # with an empty line around
COLOURS = {"black": (0, 0, 0), "white": WHITE, "red": (255, 0, 0), "green": (0, 128, 0), "blue": (0, 0, 255),
           "yellow": (255, 255, 0), "gray": (128, 128, 128), "grey": (128, 128, 128), "silver": (192, 192, 192),
           "navy": (0, 0, 128), "whitesmoke": (245, 245, 245), "snow": (255, 250, 250), "ivory": (255, 255, 240)}
SIZES = {"px": 1, "pt": 4 / 3, "in": 96, "cm": 37.8, "mm": 3.78, "pc": 16}
_COMMENT = re.compile(r"/\*.*?\*/|<!--|-->", re.S)
_SIMPLE = re.compile(r"(\*|[\w-]+)?((?:[.#][\w-]+)*)")
_FONT_SIZE = re.compile(r"(?<!\S)(0|[\d.]+[a-z%]+)(?=[\s/])")
_NUMBER = re.compile(r"(-?[\d.]+)\s*([a-z%]*)")


@dataclass(frozen=True, slots=True)
class _Look:
    """What an element hands down to those inside it."""
    gone: Optional[str] = None      # the reason, for everything inside
    unseen: bool = False            # visibility, which an element inside can switch on again
    colour: object = (0, 0, 0)
    behind: object = WHITE
    size: float = 16
    pre: bool = False
    quote: int = 0
    never: bool = False             # not text at all


def _declarations(text: str) -> dict[str, tuple[str, bool]]:
    out = {}
    for part in _COMMENT.sub("", text.lower()).split(";"):
        name, colon, value = part.partition(":")
        name, important, value = name.strip(), "!important" in value, value.replace("!important", "").strip()
        if name == "font":      # the short form: "bold 12px/1.2 Arial"
            size = _FONT_SIZE.search(value)
            name, value = "font-size", size[1] if size else value if value == "inherit" else "medium"
        if colon and (important or not out.get(name, ("", False))[1]):
            out[name] = value, important
    return out


def _colour(value: Optional[str]):
    """A colour, None for one that is not known, "" for none at all."""
    value = (value or "").strip().lower()
    if value in COLOURS:
        return COLOURS[value]
    if value in ("transparent", "none"):
        return ""
    if m := re.fullmatch(r"#?([0-9a-f]{6})(?:ff)?", value):
        return tuple(bytes.fromhex(m[1]))
    if m := re.fullmatch(r"#([0-9a-f]{3})", value):
        return tuple(int(c * 2, 16) for c in m[1])
    if m := re.fullmatch(r"rgba?\((\d{1,3})[, ]+(\d{1,3})[, ]+(\d{1,3})(?:[,/ ]+(\d*\.?\d+%?))?\)", value):
        if m[4] and not float(m[4].rstrip("%")):
            return ""
        return tuple(int(c) for c in m.group(1, 2, 3)) if m[4] in (None, "1", "1.0", "100%") else None
    return None


def _length(value: Optional[str], base: float = 16) -> Optional[float]:
    m = _NUMBER.fullmatch(value or "")
    try:
        number = float(m[1]) if m else None
    except ValueError:
        return None
    if not number:
        return number           # 0 needs no unit
    return number * (SIZES.get(m[2]) or {"%": base / 100, "em": base, "rem": 16}.get(m[2], 1))


class _Sheet:
    """The rules of <style>."""

    def __init__(self, texts: list[str]):
        self.by_key: dict[str, list] = {}       # by the last name in the selector
        self.unclear = False                    # some background may be set that is not understood
        text, count = _COMMENT.sub("", " ".join(texts)), 0
        at = 0
        while count < MAX_RULES and (start := text.find("{", at)) >= 0:
            selectors, end = text[at:start].rpartition(";")[2].strip(), text.find("}", start)
            if selectors.startswith("@"):       # with all the rules inside
                depth, end = 1, start + 1
                while depth and (m := re.compile("[{}]").search(text, end)):
                    depth, end = depth + (1 if m[0] == "{" else -1), m.end()
                at = end if not depth else len(text)
                self.unclear |= "background" in text[start:at]
                continue
            end = len(text) if end < 0 else end
            props = _declarations(text[start + 1:end])
            for selector in selectors.split(","):
                count += 1
                if re.search(r":(hover|focus|active|visited)", selector):
                    continue
                parts = [_SIMPLE.fullmatch(p) for p in selector.replace(">", " ").split()]
                if not parts or not all(parts):
                    self.unclear |= any(p.startswith("background") for p in props)
                    continue
                parts = [((m[1] or "*").lower(), set(re.findall(r"[.#][\w-]+", m[2]))) for m in parts]
                weight = (sum(n[0] == "#" for _, names in parts for n in names),
                          sum(n[0] == "." for _, names in parts for n in names), sum(t != "*" for t, _ in parts), count)
                tag, names = parts[-1]
                self.by_key.setdefault(min(names) if names else tag, []).append((weight, parts, props))
            at = end + 1

    @staticmethod
    def names(el) -> set[str]:
        return {"." + c for c in (el.get("class") or "").split()} | ({"#" + el.get("id")} if el.get("id") else set())

    def props(self, el) -> dict[str, tuple[str, bool]]:
        names, out = self.names(el), {}
        found = [r for key in (*names, el.tag, "*") for r in self.by_key.get(key, ())] if self.by_key else []
        for _, parts, props in sorted(found, key=lambda r: r[0]):
            if self._fits(el, names, parts):
                for name, value in props.items():
                    if value[1] or not out.get(name, ("", False))[1]:
                        out[name] = value
        for name, value in _declarations(el.get("style") or "").items():
            if value[1] or not out.get(name, ("", False))[1]:
                out[name] = value
        return out

    def _fits(self, el, names: set, parts: list) -> bool:
        *above, (tag, wanted) = parts
        if tag not in ("*", el.tag) or not wanted <= names:
            return False
        for tag, wanted in reversed(above):     # "a > b" is taken as "a b"
            el = next((e for e in el.iterancestors() if tag in ("*", e.tag) and wanted <= self.names(e)), None)
            if el is None:
                return False
        return True


class _Reader:
    def __init__(self, sheet: _Sheet, pictures: dict[str, str]):
        self.sheet, self.pictures = sheet, pictures
        self.items: list[tuple[str, int, str]] = []      # "text" or "table", depth of the quote, text
        self.hidden: Counter = Counter()
        self.line = ""
        self.cells: Optional[list] = None       # of the table that is read as one
        self.data = None                        # its element

    # --- how it looks -------------------------------------------------------------------

    def look(self, el, above: _Look) -> _Look:
        if above.never or el.tag in NEVER:
            return replace(above, never=True)
        props = {k: v for k, (v, _) in self.sheet.props(el).items()}
        get = props.get
        size, given = above.size, get("font-size")
        if given:
            size = above.size if (n := _length(given, above.size)) is None else n
            if given[0].isalpha() and given != "inherit":       # small, large
                size = 16
        elif el.tag == "font" and el.get("size"):
            size = 16
        colour = above.colour
        if given := get("color") or el.tag == "font" and el.get("color") or el.tag == "body" and el.get("text"):
            colour = above.colour if given == "inherit" else _colour(given)
        elif el.tag == "a":
            colour = COLOURS["blue"]
        behind = above.behind
        picture = " ".join(get(n, "") for n in ("background", "background-image")) + (el.get("background") or "")
        if "url(" in picture or "gradient" in picture or el.get("background"):
            behind = UNCLEAR
        elif given := get("background-color") or get("background") or el.get("bgcolor"):
            found = next((c for word in (given, *given.split()) if (c := _colour(word)) is not None), None)
            behind = above.behind if found == "" else found or UNCLEAR
        unseen = get("visibility", "hidden" if above.unseen else "") in ("hidden", "collapse")
        # 1600: a percentage is one of the page, so "width:1%" is not a pixel.
        sides = [_length(get(n), 1600) for n in ("max-height", "height", "width")]
        cut = "hidden" in (get("overflow"), get("overflow-x"), get("overflow-y")) and any(
            n is not None and 0 <= n <= 1 for n in sides)
        opacity = _length(get("opacity"), 1)
        gone = above.gone or (
            "invisible" if get("display") == "none" or "display" not in props and el.get("hidden") is not None else
            "transparent" if opacity is not None and opacity < 0.05 else "clipped" if cut else
            "outside" if min(_length(get(n)) or 0 for n in ("text-indent", "left", "top", "margin-left")) <= -900 else None)
        return _Look(gone, unseen, colour, behind, size,
                     above.pre or el.tag == "pre" or get("white-space", "").startswith("pre"),
                     above.quote + (el.tag == "blockquote"))

    @staticmethod
    def why_hidden(look: _Look) -> Optional[str]:
        if look.gone or look.unseen:
            return look.gone or "invisible"
        if look.size <= 4 / 3:      # one point, as in word.py
            return "tiny"
        if isinstance(look.colour, tuple) and look.behind is not UNCLEAR and _same(look.colour, look.behind):
            return "colour"
        return None if look.colour != "" else "transparent"

    # --- text ----------------------------------------------------------------------------

    def text(self, words: Optional[str], look: _Look) -> None:
        if not words or look.never:
            return
        if words.strip(" \t\r\n\xa0") and (why := self.why_hidden(look)):
            self.hidden[why] += len("".join(words.split()))
            return
        if look.pre and self.cells is None:
            first, *more = words.replace("\r\n", "\n").split("\n")
            self.line += first
            for line in more:
                self.flush(look.quote)
                self.line = line
            return
        if len(self.line) > 50_000 and self.cells is None:     # adding to it gets slow
            self.flush(look.quote)
        words = re.sub(r"[ \t\r\n\xa0]+", " ", words)
        self.line += words[1:] if words[0] == " " and self.line[-1:] in ("", " ") else words

    def flush(self, quote: int, apart: bool = False) -> None:
        if self.line == "- ":           # its text comes in the next element
            return
        if self.line.strip():
            self.items.append(("text", quote, self.line.rstrip()))
        self.line = ""
        if apart and self.items and self.items[-1][2]:
            self.items.append(("text", quote, ""))

    # --- tables ---------------------------------------------------------------------------

    @staticmethod
    def _is_data(table) -> bool:
        """Mails use tables to place things. One with rows and columns of short cells is read
        as a table."""
        if (table.get("role") or "").lower() == "presentation" or next(islice(table.iter("table"), 1, 2), None) is not None:
            return False
        full = 0
        for row in table.iter("tr"):
            cells = [len(" ".join("".join(c.itertext()).split())) for c in row if c.tag in ("td", "th")]
            if max(cells, default=0) > MAX_CELL:
                return False
            full += sum(n > 0 for n in cells) > 1
        return full > 1

    def _table(self) -> str:
        rows, merged = [], {}       # column: rows left, text of the cell that reaches down
        for row in self.cells:
            cells, column = [], 0
            for text, wide, high in [*row, (None, 1, 1)]:
                while column in merged:
                    left, above = merged.pop(column)
                    cells.append(above)
                    if left > 1:
                        merged[column] = left - 1, above
                    column += 1
                if text is None:
                    break
                cells.append(text)
                if high > 1:
                    merged[-1 - column] = high - 1, text        # from the next row on
                column += wide
            merged = {c if c >= 0 else -1 - c: v for c, v in merged.items()}
            rows.append(table_row(cells))
        return "\n".join(r for r in rows if r)

    # --- the document ------------------------------------------------------------------------

    def read(self, root) -> None:
        looks = [_Look(behind=UNCLEAR if self.sheet.unclear else WHITE)]
        for event, el in etree.iterwalk(root, events=("start", "end")):
            tag = el.tag if isinstance(el.tag, str) else ""
            if event == "start":
                look = self.look(el, looks[-1]) if tag else replace(looks[-1], never=True)
                self.start(el, tag, look, looks[-1])
                looks.append(look)
                self.text(el.text, look)
            else:
                look = looks.pop()
                self.end(el, tag, look)
                self.text(el.tail, looks[-1])
        self.flush(0)

    def start(self, el, tag: str, look: _Look, above: _Look) -> None:
        if look.never:
            return
        if self.data is not None:       # inside a table a line break would look like the end of a row
            if tag == "tr":
                self.cells.append([])
            elif tag in ("td", "th"):
                self.line = ""
            elif tag == "br" or tag in LINE or tag in APART:
                self.line += " "
        elif tag == "br":
            if not self.line.strip():
                self.flush(look.quote, apart=True)
            self.flush(look.quote)
        elif tag in LINE or tag in APART:
            self.flush(above.quote, tag in APART)
            if tag == "table" and self._is_data(el):
                self.data, self.cells = el, []
            elif tag == "li":
                self.line = "- "
        elif tag in ("td", "th") and self.line:
            self.line += " "
        if tag == "img" and not self.why_hidden(look):
            name = self.pictures.get((el.get("src") or "").strip().removeprefix("cid:"))
            self.line += f"[picture: {name}]" if name else ""

    def end(self, el, tag: str, look: _Look) -> None:
        if look.never:
            return
        if self.data is not None:
            if tag in ("td", "th"):
                if not self.cells:
                    self.cells.append([])
                span = [int(v) if (v := el.get(n) or "").isdecimal() and len(v) < 4 else 1 for n in ("colspan", "rowspan")]
                self.cells[-1].append((" ".join(self.line.split()), max(1, span[0]), span[1]))
                self.line = ""
            elif tag == "caption":
                self.flush(look.quote)
            elif el is self.data:
                self.line, text = "", self._table()
                self.data = self.cells = None
                if text:
                    self.items.append(("table", look.quote, text))
            elif tag in LINE or tag in APART:
                self.line += " "
        elif tag in LINE or tag in APART:
            if tag == "li" and self.line == "- ":
                self.line = ""
            self.flush(look.quote, tag in APART)


def read(text: str, pictures: dict[str, str]) -> tuple[list[tuple[str, int, str]], Counter, bool]:
    """The lines and tables in order, how much was left out for which reason, and whether
    all of it was read. ``pictures``: the names of those that came with the mail, by id."""
    parser = etree.HTMLParser(encoding="utf-8", no_network=True, remove_comments=True, remove_pis=True, huge_tree=True)
    try:
        root = etree.fromstring(text.encode("utf-8", "replace"), parser)
    except etree.XMLSyntaxError:        # nothing in it
        return [], Counter(), True
    if root is None:
        return [], Counter(), True
    whole = not any("XML_PARSE_HUGE" in e.message or "xcessive" in e.message for e in parser.error_log)
    reader = _Reader(_Sheet([s.text or "" for s in root.iter("style")]), pictures)
    reader.read(root)
    return reader.items, reader.hidden, whole
