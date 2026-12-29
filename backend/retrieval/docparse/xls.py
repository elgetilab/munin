"""XLS, the format of Excel 97 to 2003 (and 5.0/95), read by xlrd. Same rules as xlsx.py.

xlrd reads a whole sheet before it gives the first row, and nothing stops it but the
limits of the process. A sheet has at most 65,536 rows.
"""
from __future__ import annotations

import io
from typing import Optional

import xlrd

from . import Parsed, numfmt
from .rows import Number, Taker
from .word import _same
from .xlsx import HIDDEN_ROWS

NO_COLOUR = 0x7FFF      # "automatic"


def _unseen(book, style: int, font: Optional[int] = None) -> str:
    """``font``: of a part of the text, else that of the cell."""
    xf = book.xf_list[style]
    font = book.font_list[xf.font_index if font is None else font]
    if font.height <= 20:       # a twentieth of a point
        return "tiny"
    colour = book.colour_map.get(font.colour_index) if font.colour_index != NO_COLOUR else None
    pattern = xf.background.fill_pattern
    behind = (255, 255, 255) if pattern == 0 else book.colour_map.get(xf.background.pattern_colour_index) if pattern == 1 else None
    return "colour" if colour and behind and _same(colour, behind) else ""


def parse(data: bytes, until: float) -> Parsed:
    try:
        # Its messages would go to stdout, where the result goes.
        book = xlrd.open_workbook(file_contents=data, formatting_info=True, on_demand=True, logfile=io.StringIO())
        return _read(book, until)
    except MemoryError:
        raise
    except Exception as e:      # xlrd meets a damaged file with any kind of error
        return Parsed("password" if "encrypted" in str(e) else "damaged")


def _read(book, until: float) -> Parsed:
    formats, unseen = [], []
    for n, xf in enumerate(book.xf_list):
        own = book.format_map.get(xf.format_key)
        formats.append(numfmt.BUILTIN.get(xf.format_key) or (own.format_str if own else "General"))
        unseen.append(_unseen(book, n))
    no_text = {n for n, code in enumerate(formats) if numfmt.hides_text(code)}

    def show(number: Number):
        return numfmt.show(float(number[0]), formats[number[1]], bool(book.datemode))

    taker = Taker(show, until)
    states = [s != 0 for s in book._sheet_visibility]
    for n in sorted(range(book.nsheets), key=lambda n: states[n]):
        if taker.late():
            break
        _sheet(book, book.sheet_by_index(n), states[n], taker, unseen, no_text)
        book.unload_sheet(n)
    return taker.parsed()


def _sheet(book, sheet, hidden: bool, taker: Taker, unseen: list, no_text: set) -> None:
    columns = frozenset(c + 1 for c, info in sheet.colinfo_map.items() if info.hidden or info.width == 0)
    merged = {(top + 1, left + 1): bottom for top, bottom, left, right in sheet.merged_cells if bottom > top + 1}
    comments = {(r + 1, c + 1): note.text for (r, c), note in sheet.cell_note_map.items()}
    taker.sheet(sheet.name, comments, merged, columns, hidden)
    for r in range(min(sheet.nrows, HIDDEN_ROWS) if hidden else sheet.nrows):
        if not r % 512 and taker.late():
            break
        cells: list = []
        for c, (kind, value) in enumerate(zip(sheet.row_types(r), sheet.row_values(r))):
            if kind in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK) or value == "":
                continue
            style = sheet.cell_xf_index(r, c)
            if kind in (xlrd.XL_CELL_NUMBER, xlrd.XL_CELL_DATE):
                cell = repr(value), style
            elif kind == xlrd.XL_CELL_BOOLEAN:
                cell = "TRUE" if value else "FALSE"
            else:
                cell = xlrd.error_text_from_code.get(value, "#N/A") if kind == xlrd.XL_CELL_ERROR else value
            why = unseen[style] or ("invisible" if style in no_text and isinstance(cell, str) else "")
            runs = sheet.rich_text_runlist_map.get((r, c)) if kind == xlrd.XL_CELL_TEXT and why != "invisible" else None
            if runs:
                seen = ""
                starts = [(0, None), *runs, (len(cell), None)]
                for (start, font), (end, _) in zip(starts, starts[1:]):
                    if reason := why if font is None else _unseen(book, style, font):
                        taker.hide(cell[start:end], reason)
                    else:
                        seen += cell[start:end]
                cells.append((c + 1, seen))
            elif why:
                taker.hide(cell, why)
            else:
                cells.append((c + 1, cell))
        info = sheet.rowinfo_map.get(r)
        taker.row(r + 1, cells, bool(info and (info.hidden or info.height == 0)))
    taker.end_sheet()
