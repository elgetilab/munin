"""XLSX, XLSM, XLS, CSV and TSV. What a file is, its first bytes say: many instruments
write a text and call it .xls. Which rows are taken: rows.py.
"""
from __future__ import annotations

import codecs
import csv
import io
import itertools
import re
from collections import Counter
from typing import Iterator

from . import Parsed, xls, xlsx
from .rows import Taker, is_number

MAX_CELL = 1 << 20
SAMPLE = 500            # lines looked at to find out what separates the cells
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_COMMENT = ("#", "%", "//")


def parse(data: bytes, until: float) -> Parsed:
    if data[:4] == b"PK\x03\x04":
        return xlsx.parse(data, until)
    if data[:8] == _OLE:
        if "EncryptedPackage".encode("utf-16-le") in data:
            return Parsed("password")
        return xls.parse(data, until)
    if data[:2] == b"\x09\x08":     # an XLS of version 5, without its outer container
        return xls.parse(data, until)
    encoding = _encoding(data)
    if encoding is None or re.match(rb"(?:\xef\xbb\xbf)?\s*<(?:\?xml|!doctype|html|table|workbook)", data[:500], re.I):
        return Parsed("damaged")    # another binary file, or a web page called .xls
    # A quotation mark that is never closed takes the rest of the file into one cell. So
    # if that happens, they are read as ordinary characters.
    for quoting in (csv.QUOTE_MINIMAL, csv.QUOTE_NONE):
        try:
            return _text(data, encoding, quoting, until)
        except csv.Error:
            continue
    return Parsed("damaged")


def _encoding(data: bytes) -> str | None:
    """None: not a text."""
    for mark, name in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(mark):
            return name
    head = data[:4096]
    if b"\0" in head:
        # Without a mark: in a western text every second byte of UTF-16 is empty.
        for name, empty, full in (("utf-16-le", head[1::2], head[0::2]), ("utf-16-be", head[0::2], head[1::2])):
            if empty.count(0) > 0.7 * len(empty) and not full.count(0):
                return name
        return None
    decode = codecs.getincrementaldecoder("utf-8")().decode
    try:
        for start in range(0, len(data), 1 << 20):
            decode(data[start:start + (1 << 20)])
        decode(b"", True)
        return "utf-8"
    except UnicodeDecodeError:
        controls = sum(c < 9 or 13 < c < 32 for c in head)
        return "cp1252" if controls <= len(head) // 100 else None


def _lines(data: bytes, encoding: str) -> Iterator[str]:
    # A comma in a UTF-16 file cut in the middle is no reason to refuse the rest.
    yield from io.TextIOWrapper(io.BytesIO(data), encoding, errors="replace", newline="")


def _separator(lines: list[str], quoting: int) -> str:
    """The one that gives most lines the same number of cells, two or more. The comma
    comes last: in ``1,5;2,3`` it would do as well."""
    best, most = ",", 0.0
    for mark in "\t;|,":
        widths = Counter(len(row) for row in csv.reader(lines, delimiter=mark, quoting=quoting) if row)
        width, count = max(((w, n) for w, n in widths.items() if w > 1), key=lambda x: x[1], default=(1, 0))
        if count > 1.2 * most:
            best, most = mark, count
    return best


def _text(data: bytes, encoding: str, quoting: int, until: float) -> Parsed:
    csv.field_size_limit(MAX_CELL)
    taker = Taker(until=until)
    lines = _lines(data, encoding)
    start = [line for line in itertools.islice(lines, SAMPLE)]
    first = 0
    mark = None
    if start and (told := re.fullmatch(r"\ufeff?sep=(.)\r?\n?", start[0], re.I)):   # a line for Excel
        mark, first = told[1], 1
    notes = first
    while notes < len(start) and start[notes].startswith(_COMMENT):
        notes += 1
    if mark is None:
        mark = _separator(start[notes:], quoting)
    if first < notes < len(start):
        # The last comment can be the header: "# time;signal".
        above, below = (next(csv.reader([line], delimiter=mark, quoting=quoting), []) for line in start[notes - 1:notes + 1])
        if len(above) == len(below) > 1:
            notes -= 1
            start[notes] = start[notes].lstrip("#%/ \t")
    for n, line in enumerate(start[first:notes], first + 1):
        if note := line.strip().strip(mark):
            taker.row(n, [(1, note)])
    taker.end()
    number = notes + 1      # an empty row between
    for row in csv.reader(itertools.chain(start[notes:], lines), delimiter=mark, quoting=quoting):
        number += 1
        if not number % 512 and taker.late():
            break
        if any(cell.count("\n") > 50 for cell in row):
            raise csv.Error("a quotation mark that is not closed")
        cells = [(c, (v, 0) if is_number(v) else v) for c, value in enumerate(row, 1) if (v := value.strip())]
        taker.row(number, cells)
    taker.end_sheet()
    return taker.parsed()
