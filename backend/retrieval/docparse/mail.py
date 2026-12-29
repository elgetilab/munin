"""EML, with Python's email package.

A mail becomes one text: its subject, people, date and the names of its attachments, then
what it says. Mails that were forwarded as a file follow in the same way. Attachments are
named and not read.

Of a text that comes twice the HTML is taken, because that is what mail programs show: the
plain one can hold words that no reader sees, and it has no table rows.

``Block.heading`` of every block says who wrote it, when and about what, also for older
mails quoted below, if it is clear where they start. doc_chunks.by_message uses it.
"""
from __future__ import annotations

import binascii
import codecs
import email
import encodings
import json
import pkgutil
import quopri
import re
from collections import Counter
from dataclasses import dataclass, field
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Optional

from . import MAX_BLOCKS, MAX_CHARS, MAX_NAMES, Block, Parsed, html

MAX_DEPTH = 20          # mails inside mails, and parts inside parts
MAX_FIELD = 1000        # characters of one header field: some mails have hundreds of receivers
FIELDS = ("Subject", "From", "To", "Cc", "Date")
KNOWN = {"from", "to", "subject", "date", "received", "message-id", "mime-version", "content-type", "return-path",
         "reply-to", "sender"}
SIGNATURES = {"application/pkcs7-signature", "application/x-pkcs7-signature", "application/pgp-signature"}
# For programs: about the delivery, or the same text once more.
MACHINE = {"message/delivery-status", "message/disposition-notification", "text/rfc822-headers", "text/x-amp-html"}

# The header of a part from its first "Content-" line on, and its lines of base64.
_CONTENT = re.compile(rb"^(content-[\w-]+:[^\n]*\n(?:[^\r\n][^\n]*\n){0,50}+\r?\n)(?:[A-Za-z0-9+/]{60,}\r?\n)++",
                      re.I | re.M)
_WORDS = re.compile(r"=\?([^?*\s]+)(?:\*[^?\s]*)?\?([bq])\?([^?]*)\?=", re.I)
_META = re.compile(r"<meta[^>]+charset=[\"']?([\w-]+)", re.I)
_ARMOUR = re.compile(r"-----BEGIN PGP MESSAGE-----.*?(?:-----END PGP MESSAGE-----|\Z)", re.S)
_CONTROL = re.compile("[\0-\x08\x0b\x0c\x0e-\x1f\x7f\xad\u034f\u200b\u2060\ufeff]|(?:(?<=\\s)|^)[\u200c-\u200f]+|[\u200c-\u200f]+(?=\\s|$)")
_LINK = re.compile(r"\w+://\S+")
_TAGS = re.compile("(?<!\U0001f3f4)[\U000e0000-\U000e007f]+")      # letters without a shape, except in flags
_QUOTE = re.compile(r"(?:>[ \t]?)+")
# The lines that Outlook, Gmail and others put above an older mail.
_FROM = re.compile(r"\W*(?:from|von|de|da|van)\W*:\W*(\S.*)", re.I)
_SUBJECT = re.compile(r"\W*(?:subject|betreff|objet|asunto|oggetto|onderwerp)\W*:[*\s]*(\S.*)", re.I)
_DATE = re.compile(r"\W*(?:sent|date|gesendet|datum|envoyé|enviado(?: el)?|inviato|verzonden|fecha|data)\W*:[*\s]*(\S.*)", re.I)

# Character sets whose name is used for a larger one, as in browsers.
LARGER = {"iso8859-1": "cp1252", "ascii": "utf-8", "gb2312": "gb18030", "gbk": "gb18030", "shift_jis": "cp932",
          "big5": "big5hkscs", "euc_kr": "cp949"}
# Warnings that are also a line of the text, because search and the source tool show only that.
NOT_READ = {"encrypted": "Text, not read: encrypted (S/MIME or PGP)",
            "sealed": "Text, not read: packed into its S/MIME signature",
            "other_text": "Second version of the text, not read: it differs from the one that mail programs show"}


def prepare() -> None:
    """Load all character sets: the child cannot open their files later."""
    for module in pkgutil.iter_modules(encodings.__path__):
        try:
            codecs.lookup(module.name)
        except LookupError:     # only there on Windows
            pass


def _decode(data: bytes, charset: Optional[str]) -> str:
    """Many mails name a character set that is wrong or does not exist."""
    # x-sjis, iso-8859-8-i and windows-874 are common, but not known to Python.
    name = re.sub(r"^x-|-[ie]$", "", (charset or "utf-8").strip("\"' ").lower())
    name = re.sub(r"^windows-(?=\d{3})", "cp", name)
    for name, errors in ((name, "strict"), ("utf-8", "strict"), (name, "replace"), ("utf-8", "replace")):
        try:
            name = codecs.lookup(name).name
            text = data.decode(LARGER.get(name, name), errors)
        except (LookupError, OSError, ValueError):      # OSError: an unknown name is searched on the disk
            continue
        broken = text.count("\ufffd") if errors == "replace" else 0
        if broken <= sum(c > "\x7f" for c in text) - broken:
            return text
    return data.decode("cp1252", "replace")


def _words(m: re.Match) -> bytes:
    if m[2] in "qQ":
        return quopri.decodestring(m[3].encode("ascii", "replace"), header=True)
    try:
        return binascii.a2b_base64(m[3] + "===")
    except (binascii.Error, ValueError):
        return m[3].encode("utf-8", "replace")


def _header(value: str) -> str:
    """A header as people see it, on one line."""
    value = value.encode("utf-8", "surrogateescape")[:20 * MAX_FIELD]
    value = re.sub(r"(\?=)\s+(?==\?)", r"\1", _decode(value, None))
    out, at, held, charset = [], 0, b"", None
    for m in _WORDS.finditer(value):
        if held and (m.start() > at or m[1].lower() != charset):
            out.append(_decode(held, charset))
            held = b""
        out.append(value[at:m.start()])
        held += _words(m)       # a letter can be divided between two of them
        charset, at = m[1].lower(), m.end()
    out += [_decode(held, charset) if held else "", value[at:]]
    return " ".join(_CONTROL.sub("", _TAGS.sub("", "".join(out))).split())


def _short(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most - 4].rstrip() + " ..."


@dataclass
class _Body:
    """What a part and those inside it say. ``items`` as from html.read."""
    items: list = field(default_factory=list)
    inside: list = field(default_factory=list)      # mails that came as a part
    attachments: list = field(default_factory=list)
    hidden: Counter = field(default_factory=Counter)
    warnings: set = field(default_factory=set)
    html: bool = False

    def add(self, other: "_Body") -> None:
        self.items += [("text", 0, "")] * bool(self.items and other.items) + other.items
        self.inside += other.inside
        self.attachments += other.attachments
        self.hidden += other.hidden
        self.warnings |= other.warnings
        self.html |= other.html


def _name(part: Message) -> str:
    try:
        name = part.get_filename()
    except (LookupError, OSError, ValueError, TypeError):
        name = None
    return _short(_header(name or ""), 100)


def _flowed(text: str, joined: bool) -> str:
    """format=flowed (RFC 3676): a space at the end says that the line goes on."""
    out: list[str] = []
    open_, depth = False, 0
    for line in text.split("\n"):
        marks = len(line) - len(line.lstrip(">"))
        words = line[marks:]
        words = words[1:] if words[:1] == " " else words
        if open_ and marks == depth and words != "-- ":
            out[-1] += words
        else:
            out.append(">" * marks + (" " if marks else "") + words)
        open_, depth = words.endswith(" ") and words != "-- ", marks
        if open_ and joined:
            out[-1] = out[-1][:-1]
    return "\n".join(out)


def _text(part: Message, pictures: dict[str, str]) -> _Body:
    body = _Body(html=part.get_content_type() == "text/html")
    data, charset = part.get_payload(decode=True) or b"", part.get_param("charset")
    charset = charset[2] if isinstance(charset, tuple) else charset
    text = _decode(data, charset)
    if body.html:
        if not charset and (m := _META.search(text[:4000])):
            text = _decode(data, m[1])
        body.items, body.hidden, whole = html.read(text, pictures)
        body.warnings |= set() if whole else {"text_cut"}
        return body
    text = re.sub(r"\r\n?", "\n", text)
    if str(part.get_param("format")).lower() == "flowed":
        text = _flowed(text, str(part.get_param("delsp")).lower() == "yes")
    text, sealed = _ARMOUR.subn("", text)
    if sealed:
        body.warnings.add("encrypted")
    for line in text.split("\n"):
        marks = _QUOTE.match(line)
        body.items.append(("text", marks[0].count(">") if marks else 0, line[marks.end():] if marks else line))
    return body


def _repaired(part: Message) -> Optional[Message]:
    """A multipart that does not say where its parts begin, but has parts."""
    data = part.get_payload(decode=True) or b""
    m = re.search(rb"^--([^\s\"]{1,70})\r?\nContent-", data, re.M | re.I)
    if not m:
        return None
    again = email.message_from_bytes(b'Content-Type: multipart/mixed; boundary="%s"\n\n%s' % (m[1], data))
    return again if again.is_multipart() else None


def _cid(part: Message) -> str:
    return str(part.get("Content-ID") or "").strip("<> \t\r\n")       # no str if it has raw 8-bit characters


def _says_more(plain: _Body, shown: _Body) -> bool:
    """Whether most words of the plain text are not in the HTML: "Please view this mail as
    plain text", or words that no reader was meant to see. Only the beginning is compared."""
    said = _LINK.sub("", "\n".join(text for *_, text in plain.items)[:100_000]).lower()
    words = list(dict.fromkeys(re.findall(r"\w{3,}", said)))[:300]
    seen = "".join("".join(text for *_, text in shown.items)[:1_000_000].lower().split())
    missing = sum(word not in seen for word in words)
    return missing >= 5 and missing > len(words) / 2


def _read(part: Message, pictures: dict[str, str], depth: int = 0) -> _Body:
    kind, name, body = part.get_content_type(), _name(part), _Body()
    if kind in SIGNATURES or kind in MACHINE:
        return body
    if depth > MAX_DEPTH:
        body.warnings.add("text_cut")
    elif kind == "multipart/encrypted":
        body.warnings.add("encrypted")
    elif kind in ("application/pkcs7-mime", "application/x-pkcs7-mime") or name.lower() == "smime.p7m":
        body.warnings.add("sealed" if "signed" in str(part.get_param("smime-type")).lower() else "encrypted")
    elif kind == "message/rfc822" and part.is_multipart():
        inner = part.get_payload(0)
        if not inner.keys() and str(part.get("Content-Transfer-Encoding")).strip().lower() == "base64":
            try:        # not allowed, but seen
                inner = email.message_from_bytes(binascii.a2b_base64(inner.get_payload()))
            except (binascii.Error, ValueError, TypeError):
                pass
        body.inside.append(inner)
    elif kind.startswith("multipart/") and part.is_multipart():
        parts = [_read(p, pictures, depth + 1) for p in part.get_payload()]
        if kind == "multipart/alternative":
            # HTML without any text, hidden or not, is a frame around a picture.
            said = [p for p in parts if any(text.strip() for *_, text in p.items) or p.hidden]
            best = max(said, key=lambda p: p.html, default=None)
            for p in parts:
                if p is not best:       # its files and mails are there all the same
                    if best and best.html and not p.html and _says_more(p, best):
                        body.warnings.add("other_text")
                    p.items, p.hidden = [], Counter()
        for p in parts:
            body.add(p)
    elif kind.startswith("multipart/") and (again := _repaired(part)):
        return _read(again, pictures, depth + 1)
    elif (kind in ("text/plain", "text/html") or kind.startswith("multipart/")) and (not name or not depth) \
            and part.get_content_disposition() != "attachment":
        return _text(part, pictures)
    elif _cid(part) not in pictures:
        body.attachments.append(name or f"unnamed ({kind})")
    return body


def _pictures(mail: Message) -> dict[str, str]:
    """Pictures that the HTML shows, by id. They are named where they stand, not listed as
    attachments: most are logos."""
    shown = set()
    for part in mail.walk():
        if part.get_content_type() == "text/html":
            shown |= set(re.findall(rb"cid:([^\"'\s>)]+)", part.get_payload(decode=True) or b""))
    out = {}
    for part in mail.walk():
        cid = _cid(part)
        if part.get_content_maintype() == "image" and cid and cid.encode("utf-8", "replace") in shown:
            out[cid] = _name(part) or "unnamed"
    return out


def _title(sender: str, date: str, subject: str) -> str:
    # The subject comes last: it is what may be cut off.
    who = ", ".join(filter(None, (_short(sender, 60), _short(date, 40))))
    return _short(": ".join(filter(None, (who, subject))), 160)


class _Reader:
    def __init__(self):
        self.blocks: list[Block] = []
        self.attachments: list[str] = []
        self.hidden: Counter = Counter()
        self.warnings: set[str] = set()
        self.size = 0

    def block(self, text: str, kind: str, title: str) -> None:
        if "text_cut" in self.warnings or not text.strip():
            return
        if len(self.blocks) == MAX_BLOCKS or self.size + len(text) > MAX_CHARS:
            self.warnings.add("text_cut")
            return
        self.size += len(text)
        self.blocks.append(Block(text, kind, heading=title or None))

    def mail(self, mail: Message, depth: int = 0) -> None:
        said: dict[str, str] = {}
        for name, value in mail.raw_items():
            if name.title() in FIELDS:
                said.setdefault(name.title(), _short(_header(str(value)), MAX_FIELD))
        day = said.get("Date", "")
        try:
            at = parsedate_to_datetime(day)
            day, said["Date"] = f"{at:%Y-%m-%d}", f"{at:%Y-%m-%d %H:%M %z}".strip() + f" ({at:%A}, {at.day} {at:%B %Y})"
        except (ValueError, TypeError, IndexError, OverflowError):
            pass
        title = _title(said.get("From", ""), day, said.get("Subject", ""))
        body = _read(mail, _pictures(mail))
        lines = [f"{name}: {said[name]}" for name in FIELDS if said.get(name)]
        if body.attachments:
            lines.append(_short("Attachments, not read: " + ", ".join(body.attachments), MAX_FIELD))
        lines += [line for why, line in NOT_READ.items() if why in body.warnings]
        self.block("\n".join(lines), "text", title)
        self.body(body.items, title, said.get("Subject", ""))
        self.attachments += body.attachments
        self.hidden += body.hidden
        self.warnings |= body.warnings
        for inner in body.inside:
            if depth < MAX_DEPTH:
                self.mail(inner, depth + 1)
            else:
                self.warnings.add("text_cut")

    def body(self, items: list, title: str, subject: str) -> None:
        """Paragraphs, each under the mail that it is from."""
        parts: list[tuple[str, int, list[str]]] = []
        open_ = False
        for kind, quote, text in items:
            text, unseen = _TAGS.subn("", text)
            self.hidden["invisible"] += unseen
            text = _CONTROL.sub("", text.replace("\xa0", " ")).rstrip()
            if kind == "table" or not text.strip():
                parts += [(kind, quote, [text])] if text.strip() else []
                open_ = False
            elif open_ and parts[-1][1] == quote:
                parts[-1][2].append(text)
            else:
                parts.append((kind, quote, [text]))
                open_ = True
        # An older mail starts where everything below is quoted too. Between answers that
        # stand inside a quote it does not: question and answer belong together.
        lowest, below = 1 << 30, []
        for _, quote, _ in reversed(parts):
            lowest = min(lowest, quote)
            below.append(lowest)
        below.reverse()
        for n, (kind, quote, lines) in enumerate(parts):
            if kind == "text":
                older = self.older(lines, quote, below[n], below[n + 1] if n + 1 < len(parts) else 0, subject)
                lines = [("> " * quote + line) for line in lines]
                if older:
                    self.block("\n".join(lines[:older[0]]), kind, title)
                    lines, title = lines[older[0]:], older[1]
            self.block("\n".join(lines), kind, title)

    @staticmethod
    def older(lines: list[str], quote: int, here: int, next_: int, subject: str) -> Optional[tuple[int, str]]:
        """In which line of this paragraph an older mail begins, and its title. None if none does."""
        if here >= quote:
            for start in [i for i, line in enumerate(lines) if _FROM.fullmatch(line)][:MAX_DEPTH]:
                found = [next((m[1] for line in lines[start:start + 12] if (m := p.fullmatch(line))), None)
                         for p in (_FROM, _DATE, _SUBJECT)]
                if found[1] and found[2]:
                    return start, _title(*(v.strip("* ") for v in found))
        # "On Monday ... wrote:", in any language: a year or a time, a colon at the end, a
        # quote below. Programs break this line into up to three.
        if next_ > quote and lines[-1].endswith(":"):
            for start in range(len(lines) - 1, max(-1, len(lines) - 4), -1):
                said = " ".join(lines[start:])
                if re.search(r"\b(19|20)\d\d\b|\d[:.]\d\d", said):
                    return start, _short(f"{_short(said, 100)} {subject}", 160)
        return None


def _without_content(m: re.Match) -> bytes:
    """A part without its content if that is not read anyway. A mail of 100 MB would not
    fit into the memory of the child otherwise."""
    if m.end() - m.end(1) < 2000:       # nothing gained, and a mail can have a million of these
        return m[0]
    part = email.message_from_bytes(m[1])
    kind = part.get_content_type()
    read = kind.startswith(("multipart/", "message/")) or (
        kind in ("text/plain", "text/html") and part.get_content_disposition() != "attachment")
    return m[0] if read else m[1]


def parse(data: bytes) -> Parsed:
    data = data.removeprefix(codecs.BOM_UTF8).lstrip(b"\r\n \t")
    reader = _Reader()
    try:
        mail = email.message_from_bytes(_CONTENT.sub(_without_content, data))
        if not KNOWN & {name.lower() for name in mail.keys()}:
            return Parsed("damaged")
        reader.mail(mail)
    except RecursionError:
        return Parsed("damaged")
    meta: dict = {"mail": True}
    if reader.attachments:
        names, room = [], MAX_NAMES
        for name in reader.attachments:
            room -= len(json.dumps(name, ensure_ascii=False).encode("utf-8", "replace")) + 2
            if room < 0:
                break
            names.append(name)
        meta |= {"attachments": len(reader.attachments), "attachment_names": names}
    if hidden := {why: n for why, n in reader.hidden.items() if n}:
        meta["hidden"] = hidden
    return Parsed("ok", reader.blocks, meta, sorted(reader.warnings))
