"""The parser of uploaded documents (ADR 0013): a file goes in, blocks with text,
kind, page and heading come out. Papers do not come here, see
document_store._extract_pdf.

This file has the data types and their stored form, and nothing else: the child
process imports it too. ``run.parse`` is the way in.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

FORMAT = 1      # of the stored form below
PARSER = 1      # raise it whenever the output for some file changes
SHEETS = (".xlsx", ".xlsm", ".xls", ".csv", ".tsv")     # data files too, see document_store.is_data_file
EXTENSIONS = (".pdf", ".docx", ".txt", ".md", ".eml", *SHEETS)

MAX_PAGES = 2000
MAX_CHARS = 20_000_000
MAX_BLOCKS = 200_000    # each is an object in the service's memory
MAX_HEADING = 160       # every block repeats it; its own block has all of it
MAX_SHEET_NAME = 100    # Excel allows 31; every passage repeats it
MAX_HEADER = 1 << 12    # bytes
MAX_SCANS = 300         # pages of one file that are read with OCR, one to a few seconds each
MAX_NAMES = 2000        # bytes of it for the names of attachments

_FIELD, _LINE = "\x1f", "\x1e"
_ESCAPE = {0x1f: " ", 0x1e: " ", 0x0a: _LINE}

# "failed": the parser could not be started. It says nothing about the file, and
# neither does "busy", so neither is stored.
STATUSES = ("ok", "damaged", "password", "limit", "crashed", "busy", "failed")
NOT_STORED = ("busy", "failed")
KINDS = ("text", "heading", "table", "header")
# Of mails: the text is encrypted, or packed into the signature, or its plain version says
# something else than the HTML that is read.
WARNINGS = ("pages_cut", "text_cut", "page_failed", "plain", "encrypted", "sealed", "other_text")
META = ("pages", "pages_read", "scans", "scan_pages", "scans_unread", "scans_empty", "ocr", "ocr_by",
        "hidden", "mail", "attachments", "attachment_names")
REASONS = ("invisible", "colour", "tiny", "outside", "clipped", "transparent")


def table_row(cells: list[str]) -> str:
    """``LP-03 |  | 64 %``: an empty cell keeps the columns in their place. Behind the
    last filled one it says nothing."""
    while cells and not cells[-1]:
        cells = cells[:-1]
    return " | ".join(cells)


def ranges(pages: list[int]) -> str:
    """[3, 7, 8, 9] as "3,7-9". The pages are in order."""
    runs: list[list[int]] = []
    for n in pages:
        if runs and runs[-1][1] == n - 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def pages_in(written: str) -> set[int]:
    """The reverse of ``ranges``."""
    ends = [part.split("-") for part in written.split(",") if part]
    return {n for e in ends for n in range(int(e[0]), min(int(e[-1]), MAX_PAGES) + 1)}


@dataclass(slots=True)
class Block:
    """``text`` of a table: a row per line, ``cell | cell``, an empty cell stays
    empty. ``page`` counts from 1, PDF only. ``heading``: the last one before the
    block, cut to MAX_HEADING. ``sheet`` and ``cells`` (A3:F120): spreadsheets only, and so
    is the kind "header", the names of the columns of the table that follows."""
    text: str
    kind: str = "text"
    page: Optional[int] = None
    heading: Optional[str] = None
    sheet: Optional[str] = None
    cells: Optional[str] = None

    def __post_init__(self):
        if self.heading:
            self.heading = self.heading[:MAX_HEADING]
        if self.sheet:
            self.sheet = self.sheet[:MAX_SHEET_NAME]


@dataclass
class Parsed:
    """``meta``: ``pages`` and ``pages_read`` of a PDF, ``scans`` the pages to read with OCR
    ("3,7-9", "" if there are none; missing if an older version read the file) and
    ``scan_pages`` how many look like scans, also those beyond the limits; of these
    ``scans_unread`` were not read, and on ``scans_empty`` OCR found nothing. ``ocr`` if text of
    them is among the blocks, ``ocr_by`` once all of ``scans`` were read, and with what
    (doc_ocr.made_with). ``hidden`` with the number of characters left out per reason.
    ``mail`` if it is one, with the number of its ``attachments`` and as many
    ``attachment_names`` as fit."""
    status: str
    blocks: list[Block] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    parser: int = PARSER

    def text(self) -> str:
        """For the prompt."""
        return "\n\n".join(b.text for b in self.blocks)

    def index_text(self) -> str:
        """For chunk_text, which splits at blank lines: between two rows, never in one."""
        return "\n\n".join(b.text.replace("\n", "\n\n") if b.kind == "table" else b.text
                           for b in self.blocks)

    def header(self) -> dict:
        return {"format": FORMAT, "parser": self.parser, "status": self.status, **self.meta,
                "chars": sum(len(b.text) for b in self.blocks), "warnings": self.warnings}

    def dump(self) -> bytes:
        """The header as JSON, then a line per block: page, heading, sheet, cells, kind
        and text, with _FIELD between them and _LINE for a line break. Not JSON for the
        blocks: the service reads this from a child it does not trust, and nested JSON
        of a few megabytes can take a gigabyte. A list of documents reads one line."""
        def line(b: Block) -> str:
            fields = (str(b.page or ""), b.heading, b.sheet, b.cells, b.kind, b.text)
            return _FIELD.join((v or "").translate(_ESCAPE) for v in fields)
        head = json.dumps(self.header(), ensure_ascii=False)
        return "\n".join([head, *map(line, self.blocks), ""]).encode("utf-8", "replace")


def _is(value: Any, kind: type, optional: bool = True) -> bool:
    # bool is an int in Python, and no number here may be negative.
    if value is None:
        return optional
    return type(value) is kind and (kind is not int or value >= 0)


def load_header(line: bytes) -> dict:
    """The checked header, unknown keys left out. Raises ValueError."""
    h = json.loads(line)
    if not isinstance(h, dict) or h.get("format") != FORMAT:
        raise ValueError("not a stored document")
    hidden, warnings, names = h.get("hidden") or {}, h.get("warnings"), h.get("attachment_names") or []
    if not (_is(h.get("parser"), int, False) and h.get("status") in STATUSES
            and all(_is(h.get(k), int) for k in ("pages", "pages_read", "scan_pages", "scans_unread", "scans_empty", "attachments"))
            and _is(h.get("chars"), int, False)
            and _is(h.get("scans"), str) and re.fullmatch(r"([0-9]{1,6}(-[0-9]{1,6})?(,|$))*", h.get("scans") or "")
            and _is(h.get("ocr_by"), str) and _is(h.get("ocr"), bool) and _is(h.get("mail"), bool)
            and isinstance(names, list) and all(isinstance(n, str) for n in names)
            and isinstance(hidden, dict) and all(k in REASONS and _is(v, int, False) for k, v in hidden.items())
            and isinstance(warnings, list) and all(w in WARNINGS for w in warnings)):
        raise ValueError("a header with wrong values")
    return {k: h[k] for k in ("parser", "status", *META, "chars", "warnings") if h.get(k) is not None}


def load(data: bytes) -> Parsed:
    """The reverse of ``dump``. Raises ValueError: a damaged file may have made the
    child write anything. So every split has a limit."""
    first, *rest = data.split(b"\n", MAX_BLOCKS + 1)
    if len(first) > MAX_HEADER or rest[-1:] != [b""]:
        raise ValueError("a header that is too long, or an end that is missing")
    h = load_header(first)
    blocks = []
    for line in rest[:-1]:
        fields = [v.replace(_LINE, "\n") for v in line.decode().split(_FIELD, 5)]
        if len(fields) != 6 or fields[4] not in KINDS or not re.fullmatch(r"[0-9]{0,6}", fields[0]):
            raise ValueError("a block with wrong values")
        page, heading, sheet, cells, kind, text = fields
        blocks.append(Block(text, kind, int(page) if page else None, heading or None, sheet or None, cells or None))
    if sum(len(b.text) for b in blocks) != h["chars"]:
        raise ValueError("a part of the text is missing")
    return Parsed(h["status"], blocks, {k: h[k] for k in META if k in h},
                  h["warnings"], h["parser"])
