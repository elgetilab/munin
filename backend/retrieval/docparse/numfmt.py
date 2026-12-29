"""A number of a spreadsheet as its cell shows it: 45321 is a day, 0.19 is 19 %.

Not exactly what Excel draws. Thousands are not grouped, because the mark depends on
the reader's language, and so does the short date of format 14: it comes as 2026-02-28.
Fractions and formats with digits in several places are shown as a plain number.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Optional

BUILTIN = {
    0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 11: "0.00E+00",
    12: "General", 13: "General", 14: "yyyy-mm-dd", 15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy", 18: "h:mm AM/PM",
    19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss", 22: "yyyy-mm-dd h:mm", 37: "0", 38: "0", 39: "0.00",
    40: "0.00", 41: "0", 42: "0", 43: "0.00", 44: "0.00", 45: "mm:ss", 46: "[h]:mm:ss", 47: "mm:ss.0",
    48: "0.0E+0", 49: "@", **dict.fromkeys([*range(27, 37), *range(50, 59)], "yyyy-mm-dd")}

_TOKEN = re.compile(r"""
    "(?P<quoted>[^"]*)" | \\(?P<escaped>.) | (?P<skip>_.|\*.) | \[(?P<bracket>[^\]]*)\]
  | (?P<general>General) | (?P<half>AM/PM|A/P) | (?P<date>y+|m+|d+|h+|s+(?:\.0+)?)
  | (?P<digits>[0\#?][0\#?,.]*|\.0+)(?P<power>E[+-]0+)? | (?P<end>;) | (?P<other>.)""", re.X | re.I | re.S)
_MONTHS = {False: "January February March April May June July August September October November December".split(),
           True: "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split()}
_DAYS = {False: "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split(),
         True: "Montag Dienstag Mittwoch Donnerstag Freitag Samstag Sonntag".split()}


def general(value: float) -> str:
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.11g}"


@lru_cache(maxsize=1024)
def _sections(code: str) -> tuple[list, bool]:
    """The parts between the semicolons, each a list of (what, text), and whether
    its words are German."""
    out: list = [[]]
    german = False
    for m in _TOKEN.finditer(code[:500]):
        what, text = m.lastgroup, m[m.lastgroup]
        if what == "power":
            what, text = "digits", m["digits"] + text
        if what == "end":
            out.append([])
        elif what == "bracket":
            if text[:1] == "$":         # [$€-407]: a sign and a language
                sign, _, language = text[1:].partition("-")
                german = german or language.lower().endswith("07")
                out[-1].append(("text", sign))
            elif re.fullmatch(r"h+|m+|s+", text, re.I):
                out[-1].append(("elapsed", text.lower()))
        elif what == "skip":
            out[-1].append(("text", " " if text[0] == "_" else ""))
        elif what in ("quoted", "escaped", "other"):
            out[-1].append(("text", text))
        else:
            out[-1].append((what, text))
    return out, german


def hides_text(code: str) -> bool:
    """The fourth part is for text: ;;; shows nothing at all."""
    parts = _sections(code)[0]
    return len(parts) == 4 and not parts[3]


def show(value: float, code: str, from_1904: bool = False) -> Optional[str]:
    """None: the format hides the number."""
    parts, german = _sections(code)
    which = 1 if value < 0 and len(parts) > 1 else 2 if value == 0 and len(parts) > 2 else 0
    part = parts[which]
    if not part:
        return general(value) if len(parts) == 1 else "" if value == 0 else None
    kinds = [k for k, _ in part]
    if "general" not in kinds and "digits" not in kinds and ("date" in kinds or "elapsed" in kinds):
        return _date(value, part, german, from_1904) or general(value)
    if kinds.count("digits") != 1:
        return general(value) if "digits" in kinds or "general" in kinds or ("text", "@") in part else _literal(part)
    percent = _literal(part).count("%")
    number = _digits(abs(value) * 100 ** percent, next(t for k, t in part if k == "digits"))
    sign = "-" if value < 0 and which == 0 and re.search("[1-9]", number) else ""
    text = "".join(number if k == "digits" else t for k, t in part)
    return " ".join((sign + text.strip()).split())


def _literal(part: list) -> str:
    return "".join(t for k, t in part if k == "text")


def _digits(value: float, pattern: str) -> str:
    pattern, _, power = pattern.partition("E" if "E" in pattern else "e")
    while pattern.endswith(","):        # shown in thousands
        pattern, value = pattern[:-1], value / 1000
    whole, _, rest = pattern.replace(",", "").partition(".")
    if power:
        return f"{value:.{len(rest)}E}"
    text = f"{value:.{min(len(rest), 20)}f}"
    head, _, tail = text.partition(".")
    while len(tail) > rest.count("0") and tail.endswith("0"):
        tail = tail[:-1]
    return head.zfill(whole.count("0")) + ("." + tail if tail else "")


def _date(value: float, part: list, german: bool, from_1904: bool) -> Optional[str]:
    if not 0 <= value < 2958466:
        return None
    # The day 29.02.1900 exists only in Excel.
    start = datetime(1904, 1, 1) if from_1904 else datetime(1899, 12, 31 if value < 60 else 30)
    exact = any(k == "date" and "." in t for k, t in part)
    seconds = round((value - int(value)) * 86400, 3 if exact else 0)
    at = start + timedelta(days=int(value), seconds=seconds)
    total = int(value) * 86400 + seconds
    half = any(k == "half" for k, _ in part)
    out, before = [], ""
    for n, (kind, text) in enumerate(part):
        if kind == "half":
            text = "AM" if at.hour < 12 else "PM"
        elif kind == "elapsed":
            text, before = f"{int(total // {'h': 3600, 'm': 60, 's': 1}[text[0]]):0{len(text)}d}", text[0]
        elif kind == "date":
            letter, size = text[0].lower(), len(text)
            after = next((t[0].lower() for k, t in part[n + 1:] if k == "date"), "")
            if letter == "m" and (before == "h" or after == "s"):
                text = f"{at.minute:0{min(size, 2)}d}"
            elif letter == "m":
                name = _MONTHS[german][at.month - 1]
                text = f"{at.month:0{size}d}" if size < 3 else name[:3] if size == 3 else name
            elif letter == "d":
                name = _DAYS[german][at.weekday()]
                text = f"{at.day:0{size}d}" if size < 3 else name if size > 3 else name[:2 if german else 3]
            elif letter == "y":
                text = f"{at.year}" if size > 2 else f"{at.year % 100:02d}"
            elif letter == "h":
                text = f"{(at.hour - 1) % 12 + 1 if half else at.hour:0{min(size, 2)}d}"
            else:
                whole, _, rest = text.partition(".")
                text = f"{at.second:0{min(len(whole), 2)}d}" + (f".{at.microsecond:06d}"[:len(rest) + 1] if rest else "")
            before = letter
        out.append(text)
    return "".join(out).strip()
