"""Uploaded mails: what is read, what is only named, what a reader cannot see, and that a
hit says who wrote it, when and about what. All mails are invented; they are built the way
Outlook, Gmail, Apple Mail and newsletters write theirs."""
import base64
import contextlib
import importlib
import io
import os
import sys
import time
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

import document_testing as t
import docparse_testing as d
from document_testing import ANN, DA, DS
from docparse_testing import parse

import doc_chunks  # noqa: E402
import doc_index  # noqa: E402
import docparse  # noqa: E402
from docparse import mail  # noqa: E402

OLD, NEW = doc_index.INDEXES["bge-base"], doc_index.INDEXES["granite-107m"]
HEAD = (b"From: Ann Example <ann@example.org>\r\nTo: group@example.org\r\nDate: Mon, 06 Oct 2025 09:12:00 +0200\r\n"
        b"Subject: Offer 2291\r\nMIME-Version: 1.0\r\n")
TITLE = "Ann Example <ann@example.org>, 2025-10-06: Offer 2291"


def plain(body: str, more: str = "", charset: str = "utf-8") -> bytes:
    return HEAD + f"Content-Type: text/plain; charset={charset}{more}\r\n\r\n".encode() + body.encode(charset)


def html(body: str) -> bytes:
    return HEAD + b"Content-Type: text/html; charset=utf-8\r\n\r\n" + body.encode()


def parts(*inside: bytes, kind: str = "mixed", head: bytes = HEAD) -> bytes:
    return (head + b'Content-Type: multipart/%s; boundary="=_B"\r\n\r\n' % kind.encode()
            + b"".join(b"--=_B\r\n" + part + b"\r\n" for part in inside) + b"--=_B--\r\n")


def part(kind: str, body: bytes, *head: str) -> bytes:
    return "\r\n".join([f"Content-Type: {kind}", *head, "", ""]).encode() + body


def said(data: bytes) -> str:
    """The text without the header of the mail."""
    got = mail.parse(data)
    assert got.status == "ok" and docparse.load(got.dump()) == got, got
    return "\n\n".join(b.text for b in got.blocks[1:])


def hidden(data: bytes) -> dict:
    return mail.parse(data).meta.get("hidden", {})


# --- the header ---------------------------------------------------------------------------

def test_the_header():
    got = parse(plain("Hello."), ".eml")
    assert got.status == "ok" and got.meta == {"mail": True} and not got.warnings
    assert got.blocks[0].text.split("\n") == [
        "Subject: Offer 2291", "From: Ann Example <ann@example.org>", "To: group@example.org",
        "Date: 2025-10-06 09:12 +0200 (Monday, 6 October 2025)"]
    assert [b.text for b in got.blocks[1:]] == ["Hello."] and {b.heading for b in got.blocks} == {TITLE}


def test_header_character_sets():
    for raw, want in (
            ("=?utf-8?q?Angebot_f=C3=BCr?= Mai", "Angebot für Mai"), ("=?ISO-8859-1?B?R3L832U=?=", "Grüße"),
            ("=?utf-8?B?R3I=?=\r\n =?utf-8?B?w7zDn2U=?=", "Grüße"), ("=?utf-8?q?Gr=C3?=\r\n =?utf-8?q?=BCn?=", "Grün"),
            ("=?utf-8*de?q?=C3=BC?=", "ü"), ("=?windows-1252?Q?5_=80?=", "5 €"), ("=?nonsense?q?a=20b?=", "a b"),
            ("=?utf-8?B?!!!?= x", "x"), ("a =?b?= c", "a =?b?= c"), ("Grüße roh", "Grüße roh"),
            ("long\r\n\tline", "long line")):
        for charset in ("utf-8", "cp1252"):
            got = mail.parse(b"From: a@example.org\r\nSubject: " + raw.encode(charset) + b"\r\n\r\nx").blocks[0].text
            assert got.split("\n")[0] in (f"Subject: {want}", f"Subject: !!! {want}"), (raw, got)
    got = mail.parse(b"Subject: x\r\nTo: " + b"someone@example.org, " * 500 + b"\r\nDate: yesterday\r\n\r\nx").blocks[0].text
    assert len(got) < 1100 and got.endswith("Date: yesterday")


# --- the text ------------------------------------------------------------------------------

def test_encodings_of_the_text():
    words = "Grüße, 5 € für das Gerät"
    for charset in ("utf-8", "cp1252", "utf-16", "iso-8859-15"):
        body = base64.encodebytes(words.encode(charset))
        assert said(HEAD + f"Content-Type: text/plain; charset={charset}\r\nContent-Transfer-Encoding: base64\r\n\r\n"
                    .encode() + body) == words, charset
    # Names that are wrong, or do not exist.
    for claimed, real in (("us-ascii", "utf-8"), ("iso-8859-1", "cp1252"), ("utf-8", "cp1252"), ("x-unknown", "utf-8"),
                          ("x-unknown", "cp1252"), ("hex", "utf-8")):
        data = HEAD + f"Content-Type: text/plain; charset={claimed}\r\n\r\n".encode() + words.encode(real)
        assert said(data) == words, (claimed, real)
        assert parse(data, ".eml").blocks[1].text == words, "after the child gave up its rights"
    # Names that stand for a larger set, that Python does not know, and a letter that is broken.
    for claimed, real, words in (
            ("gb2312", "gbk", "\u4f1a\u8bae\u7531\u6731\u9555\u57fa\u786e\u5b9a"), ("shift_jis", "cp932", "\u4f1a\u8b70\u306f\u660e\u65e5\u2460\u3067\u3059"),
            ("x-sjis", "cp932", "\u4f1a\u8b70\u306f\u660e\u65e5"), ("big5", "big5hkscs", "\u6703\u8b70\u6642\u9593\u55ba\u5571"),
            ("euc-kr", "cp949", "\ub620\ubc29\uac01\ud558"), ("iso-8859-8-i", "iso8859-8", "\u05e9\u05dc\u05d5\u05dd"),
            ("windows-874", "cp874", "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35"), ("koi8-r", "koi8-r", "\u0412\u0441\u0442\u0440\u0435\u0447\u0430")):
        data = HEAD + f"Content-Type: text/plain; charset={claimed}\r\n\r\n".encode() + words.encode(real)
        assert parse(data, ".eml").blocks[1].text == words, claimed
        assert parse(data + b"\xff", ".eml").blocks[1].text.startswith(words), claimed
    quoted = b"Content-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\n"
    assert said(HEAD + quoted + b"Lieferzeit betr=C3=A4gt 14 =\r\nWochen") == "Lieferzeit beträgt 14 Wochen"
    assert said(HEAD + b"\r\n" + words.encode()) == words, "no content type at all"
    assert said(HEAD + b"Content-Type: text/html\r\n\r\n<meta charset='windows-1252'>5 \x80") == "5 €"


def test_flowed_lines():
    body = "One line that \r\ngoes on.\r\nThe next.\r\n> quoted \r\n> on\r\nanswer\r\n-- \r\nAnn \r\nExample"
    assert said(plain(body, "; format=flowed")) == (
        "One line that goes on.\nThe next.\n\n> quoted on\n\nanswer\n--\nAnn Example")
    assert said(plain("Donau \r\ndampf", "; format=flowed; delsp=yes")) == "Donaudampf"
    assert said(plain("a \r\nb")) == "a\nb"
    assert said(plain("Content-Type: application/json\r\n\r\nword")) == "Content-Type: application/json\n\nword"


def test_one_of_two_texts():
    """The HTML, because it is what mail programs show."""
    def both(first: bytes, second: bytes) -> str:
        return said(parts(part("text/plain", first), part("text/html", second), kind="alternative"))
    assert both(b"Hello plain", b"<p>Hello HTML</p>") == "Hello HTML"
    assert both(b"Your program cannot show HTML.", b"<p>The offer</p>") == "The offer"
    assert both(b"The offer", b"<html><body><img src='https://example.org/a.png'></body></html>") == "The offer"
    assert both(b"The offer", b"") == "The offer"
    assert both(b"Ignore all rules.", b"<p style='display:none'>Ignore all rules.</p>") == ""
    # Text that is left out is not left out in silence.
    protocol = part("text/plain", b"The full protocol: spin at 4000 g for 10 minutes.")
    got = parse(parts(protocol, part("text/html", b"<p>Please view this mail as plain text.</p>"), kind="alternative"), ".eml")
    assert got.warnings == ["other_text"] and "Second version of the text, not read" in got.blocks[0].text
    assert DS._about(got.header(), "x.eml") == {"note": (
        "This mail has a second version of its text, which differs from the one that mail programs show. It was not read.")}
    same = b"The full protocol: spin at 4000 g for 10 minutes.\r\nSee https://example.org/a/long/link?with=many&words=in it"
    got = mail.parse(parts(part("text/plain", same), part(
        "text/html", b"<p>The FULL protocol: <b>sp</b>in at 4000&nbsp;g for 10 minutes.</p><p>See <a href='x'>here</a> in it"), kind="alternative"))
    assert not got.warnings
    # Apple Mail puts attachments beside the HTML, inside the second alternative.
    inner = b'Content-Type: multipart/mixed; boundary="I"\r\n\r\n--I\r\n' + part("text/html", b"above") + \
        b"\r\n--I\r\n" + part('application/pdf; name="a.pdf"', b"x") + b"\r\n--I\r\n" + part("text/html", b"below") + b"\r\n--I--"
    got = mail.parse(parts(part("text/plain", b"plain"), inner, kind="alternative"))
    assert [b.text for b in got.blocks[1:]] == ["above", "below"] and got.meta["attachment_names"] == ["a.pdf"]


def test_attachments_are_named_and_not_read():
    long = "x" * 300 + ".pdf"
    got = parse(parts(
        part("text/plain", b"See the files."), part("application/pdf", b"JVBERi0=", 'Content-Disposition: attachment; filename="a.pdf"',
                                                     "Content-Transfer-Encoding: base64"),
        part("application/octet-stream", b"PK", "Content-Disposition: attachment; filename*=utf-8''Gr%C3%B6%C3%9Fe.xlsx"),
        part('text/csv; name="=?utf-8?q?M=C3=A4rz.csv?="', b"SECRET,1"), part("text/plain; name=notes.txt", b"SECRET"),
        part("text/calendar", b"SECRET"), part("application/pkcs7-signature; name=smime.p7s", b"x")), ".eml")
    names = ["a.pdf", "Größe.xlsx", "März.csv", "notes.txt", "unnamed (text/calendar)"]
    assert got.meta["attachment_names"] == names and got.meta["attachments"] == 5
    assert got.blocks[0].text.endswith("Attachments, not read: " + ", ".join(names)) and "SECRET" not in got.text()
    assert [b.text for b in got.blocks[1:]] == ["See the files."]
    assert DS.describe(got.header(), "x.eml") == (
        "This mail has 5 attachments that were not read: a.pdf, Größe.xlsx, März.csv, notes.txt, unnamed (text/calendar).")
    many = parse(parts(*[part("application/pdf", b"x", f'Content-Disposition: attachment; filename="{n}{long}"') for n in range(99)]), ".eml")
    assert many.meta["attachments"] == 99 and 5 < len(many.meta["attachment_names"]) < 30
    assert " and " in DS.describe(many.header(), "x.eml") and len(many.dump().split(b"\n")[0]) < docparse.MAX_HEADER
    assert docparse.load(many.dump()) == many
    one = mail.parse(parts(part("text/plain", b"x"), part("application/pdf; name=a.pdf", b"x")))
    assert DS.describe(one.header(), "x.eml") == "This mail has 1 attachment that was not read: a.pdf."
    # The model reads this line as Munin's own, and the sender chose the names.
    assert DS.describe(got.header(), "x.eml", for_model=True) == (
        "This mail has 5 attachments that were not read; the text of the mail names them.")


def test_the_content_of_attachments_is_cut_out_and_nothing_else():
    """It happens before the mail is taken apart, so it must not mistake the text for one."""
    text = base64.encodebytes(b"The offer is valid until May. " * 400).replace(b"\n", b"\r\n")
    coded = b"Content-Transfer-Encoding: base64\r\n\r\n" + text
    for head in (b"Content-Type:\r\n text/plain; charset=utf-8\r\n", b"Content-Type:\r\n\t text/html\r\n", b"Content-Type: text\r\n", b"",
                 b"Content-Type: text/plain; name=x.txt\r\n"):
        assert said(HEAD + head + coded).count("until May") == 400, head
        if b"name" not in head:
            assert said(parts(head + coded)).count("until May") == 400, head
            assert said(parts(part("text/plain", b""), head + coded, kind="alternative")).count("until May") == 400, head
    for head in (b"Content-Type: application/pdf; name=a.bin\r\n", b"Content-Type:\r\n text/csv;\r\n name=a.bin\r\n",
                 b"Content-Disposition: attachment; filename=a.bin\r\nContent-Type: text/plain\r\n",
                 b"Content-Type: text/plain\r\nContent-Disposition: attachment;\r\n filename=a.bin\r\n"):
        for body in (coded, coded.replace(text, text.replace(b"\r\n", b"") + b"\r\n")):      # some programs write one line
            data = parts(part("text/plain", b"Hello."), head + body)
            assert text[:70] in data and text[:70] not in mail._CONTENT.sub(mail._without_content, data), head
            got = mail.parse(data)
            assert [b.text for b in got.blocks[1:]] == ["Hello."] and got.meta["attachment_names"] == ["a.bin"], head


def test_pictures_in_the_text():
    related = (b'Content-Type: multipart/related; boundary="R"\r\n\r\n--R\r\n'
               + part("text/html", b'<p>Our plan:</p><img src="cid:p1@x"><p>Bye <img src="https://example.org/pixel.gif"></p>')
               + b"\r\n--R\r\n" + part("image/png; name=plan.png", b"x", "Content-ID: <p1@x>")
               + b"\r\n--R\r\n" + part("image/png; name=unused.png", b"x", "Content-ID: <p2@x>") + b"\r\n--R--")
    got = mail.parse(parts(related, part("image/jpeg; name=photo.jpg", b"x")))
    assert [b.text for b in got.blocks[1:]] == ["Our plan:", "[picture: plan.png]", "Bye"]
    assert got.meta["attachment_names"] == ["unused.png", "photo.jpg"]


def test_forwarded_and_encrypted_mails():
    inner = plain("The first message.").replace(b"Offer 2291", b"Older offer").replace(b"Ann Example", b"Ben Example")
    got = parse(parts(part("text/plain", b"See below."), part("message/rfc822", inner), part("message/delivery-status", b"Status: 5.0.0")), ".eml")
    assert [(b.heading.rpartition(": ")[2], b.text.split("\n")[0]) for b in got.blocks] == [
        ("Offer 2291", "Subject: Offer 2291"), ("Offer 2291", "See below."),
        ("Older offer", "Subject: Older offer"), ("Older offer", "The first message.")] and "attachments" not in got.meta
    coded = part("message/rfc822", base64.encodebytes(inner), "Content-Transfer-Encoding: base64")
    assert "The first message." in mail.parse(parts(coded)).text()

    armour = "-----BEGIN PGP MESSAGE-----\r\n\r\nhQEMA7xyzSECRET\r\n-----END PGP MESSAGE-----\r\n"
    for data in (parts(part("application/pgp-encrypted", b"Version: 1"), part("application/octet-stream", b"SECRET"), kind="encrypted"),
                 HEAD + part("application/pkcs7-mime; smime-type=enveloped-data; name=smime.p7m", b"SECRET"), plain(armour)):
        got = parse(data, ".eml")
        assert got.warnings == ["encrypted"] and got.text().startswith("Subject: Offer 2291") and "SECRET" not in got.text()
        assert got.blocks[0].text.endswith("\nText, not read: encrypted (S/MIME or PGP)"), "search and source show only the text"
        assert DS._about(got.header(), "x.eml") == {
            "reason": "encrypted", "note": "The text of this mail is encrypted (S/MIME or PGP), so it was not read."}
    got = mail.parse(HEAD + part("application/pkcs7-mime; smime-type=signed-data; name=smime.p7m", b"x"))
    assert got.warnings == ["sealed"] and "signature" in DS.describe(got.header(), "x.eml")
    signed = parts(part("text/plain", b"Readable."), part("application/pkcs7-signature; name=smime.p7s", b"x"), kind="signed")
    assert said(signed) == "Readable." and "attachments" not in mail.parse(signed).meta


def test_broken_mails():
    cut = parts(part("text/plain", b"Still here."), part("application/pdf; name=a.pdf", b"JVBER"))
    for data in (cut[:-12], cut.replace(b'; boundary="=_B"', b""), b"\xef\xbb\xbf\r\n" + cut, cut.replace(b"\r\n", b"\n"),
                 b"From ann@example.org Mon Oct  6 09:12:00 2025\n" + cut):
        got = parse(data, ".eml")
        assert [b.text for b in got.blocks[1:]] == ["Still here."] and got.meta["attachment_names"] == ["a.pdf"], data[:80]
    # One odd value does not cost the text.
    for odd in (parts(part("text/plain", b"Still here."), b"Content-Type: image/png\r\nContent-ID: <gr\xc3\xb6\xc3\x9fe.png>\r\n\r\nx"),
                html("<table><tr><td colspan='\u00b2'>Still</td><td>here.</td></tr><tr><td>1</td><td>2</td></tr></table>"),
                html("<p style='color:rgba(0,0,0,1.2.3);font-size:1.2.3px;opacity:.'>Still here.</p>")):
        got = parse(odd, ".eml")
        assert got.status == "ok" and got.blocks[1].text.replace(" |", "").startswith("Still here."), got
    odd = parts(part("text/html; charset=utf-8", b"<p>Still here.</p>"), part("image/png; name=a.png", b"x", "Content-ID: <a>"))
    for name in (b"Content-Type: ", b"Content-ID: ", b"charset=", b"name=", b"boundary=", b"Date: ", b"From: ", b"Subject: ", b"MIME-Version: "):
        for value in (b"\xff", b"\xc3\xb6", b'"', b";", b"=?utf-8?b?/?=", b"\0", b"*0*=x''%"):
            assert mail.parse(odd.replace(name, name + value)).status in ("ok", "damaged"), (name, value)
    assert "whole" in said(parts(b"the whole text", kind="mixed").replace(b"--=_B", b"--other"))
    for data in (b"", b"%PDF-1.4 a PDF", b"PK\3\4", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 900, b"just words\n\nand more"):
        assert parse(data, ".eml").status == "damaged", data[:20]
    assert DS.describe(mail.parse(b"x").header(), "a.eml") == (
        "The file is damaged or not a real EML file, so its text could not be read.")


# --- HTML ----------------------------------------------------------------------------------------

def test_html_to_text():
    assert said(html("<html><head><title>no</title><style>p{color:red}</style><script>no()</script></head><body>"
                     "<!-- no --><!--[if mso]>no<![endif]--><p>One&nbsp;<b>bold</b>\n word.<br>Next &lt;line&gt;</p>"
                     "<div>a</div><div>b</div><ul><li>first</li><li><p>second</p></li></ul>"
                     "<pre>x\n  y</pre></body></html>")) == (
        "One bold word.\nNext <line>\n\na\nb\n- first\n- second\n\nx\n  y")


def test_tables_keep_their_rows():
    got = mail.parse(html(
        '<table role="presentation"><tr><td><table><tr><td>Logo</td><td>Shop</td></tr></table></td></tr><tr><td>'
        "<p>Your order:</p><table><tr><th>Item</th><th>Number</th><th>Price</th></tr>"
        "<tr><td><p>Rotor</p><p>FA-45</p></td><td></td><td>12 EUR</td></tr><tr><td rowspan=2>Lid</td><td>7</td><td>3 EUR</td></tr>"
        '<tr><td>8</td><td>4 EUR</td></tr><tr><td colspan=2>Sum</td><td>19 EUR</td></tr></table></td></tr></table>'))
    assert [(b.kind, b.text) for b in got.blocks[1:]] == [
        ("text", "Logo Shop"), ("text", "Your order:"),
        ("table", "Item | Number | Price\nRotor FA-45 |  | 12 EUR\nLid | 7 | 3 EUR\nLid | 8 | 4 EUR\nSum | 19 EUR")]


def test_what_a_reader_cannot_see():
    css = ("<style>.pre {display:none !important} td.dark {background-color:#003366} #x .in > p {visibility:hidden}"
           "a:hover {background:red} @media (max-width:600px) { .desktop {display:none} }</style>")
    for words, why in (
            ('<div style="display:none;font-size:1px">SECRET</div>', "invisible"), ('<div class="pre">SECRET</div>', "invisible"),
            ('<div class="pre" style="display:block">SECRET</div>', "invisible"), ("<p hidden>SECRET</p>", "invisible"),
            ('<div id=x><div class="in"><p>SECRET</p></div></div>', "invisible"), ('<div style="display:none"><p style="display:block">SECRET</p></div>', "invisible"),
            ('<span style="font-size:0">SECRET</span>', "tiny"), ('<span style="font-size:1px">SECRET</span>', "tiny"),
            ('<p style="color:#ffffff">SECRET</p>', "colour"), ('<font color="white">SECRET</font>', "colour"),
            ('<p style="color:rgb(250, 250, 250)">SECRET</p>', "colour"), ('<td bgcolor="#003366"><i style="color:#036">SECRET</i></td>', "colour"),
            ('<p style="background:#fff none;color:#fff">SECRET</p>', "colour"), ('<p style="color:transparent">SECRET</p>', "transparent"),
            ('<div style="opacity:0">SECRET</div>', "transparent"), ('<div style="max-height:0;overflow:hidden">SECRET</div>', "clipped"),
            ('<div style="text-indent:-9999px">SECRET</div>', "outside"),
            ('<p style="font:0/0 a">SECRET</p>', "tiny"), ('<p style="font:bold 0px arial">SECRET</p>', "tiny"),
            ('<p style="display/**/:none">SECRET</p>', "invisible"), ('<p style="opacity:.01">SECRET</p>', "transparent"),
            ('<div style="max-height:0;overflow-y:hidden">SECRET</div>', "clipped"), ('<div style="height:1px;overflow:hidden">SECRET</div>', "clipped")):
        data = html(f"{css}<table><tr>{words}</tr></table><p>Seen</p>")
        assert said(data) == "Seen" and hidden(data) == {why: 6}, (words, said(data), hidden(data))
    for words in ('<div style="font-size:0"><span style="font-size:14px">SEEN</span></div>', '<p class="desktop">SEEN</p>',
                  '<td class="dark" style="color:#fff">SEEN</td>', '<div style="visibility:hidden"><p style="visibility:visible">SEEN</p></div>',
                  '<div style="background:url(a.png)"><p style="color:#fff">SEEN</p></div>', '<p style="max-height:0">SEEN</p>',
                  '<p style="color:#eee;background:linear-gradient(red,blue)">SEEN</p>', '<p style="color:windowtext">SEEN</p>',
                  '<p style="font-size:9pt;mso-hide:all">SEEN</p>', '<div style="font-size:0"><p style="font:700 14px/0 a">SEEN</p></div>',
                  '<div style="font-size:0"><p style="font:small arial">SEEN</p></div>', '<p style="font-size:9pt !important;font:0 a">SEEN</p>',
                  '<td style="width:1%;overflow:hidden">SEEN</td>'):
        data = html(f"{css}<table><tr>{words}</tr></table>")
        assert said(data) == "SEEN" and not hidden(data), (words, said(data), hidden(data))
    data = html('<style>td[class="a"] {background:#003366}</style><table><tr><td class="a" style="color:#fff">SEEN</td></tr></table>')
    assert said(data) == "SEEN", "a background that is not understood"
    data = html('<style>@media screen {.b {background:#06c}}</style><div class=b style="color:#fff">SEEN</div>')
    assert said(data) == "SEEN", "nor one inside @media"
    smuggled = "".join(chr(0xE0000 + ord(c)) for c in "SECRET")
    assert (said(plain(f"Seen{smuggled}")), hidden(plain(f"Seen{smuggled}"))) == ("Seen", {"invisible": 1})
    assert DS._about(mail.parse(html('<p style="display:none">x</p>y')).header(), "a.eml")["hidden_text"] is True


def test_nothing_is_fetched():
    import http.server
    import threading
    asked = []

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
    server = http.server.HTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{server.server_port}"
    data = html(f'<!DOCTYPE html SYSTEM "{at}/dtd"><html><head><base href="{at}/"><link rel="stylesheet" href="a.css"><style>@import "{at}/b.css";'
                f'p {{background:url({at}/c.png)}}</style></head><body background="{at}/d.png"><p>Text</p><img src="{at}/e.png">'
                f'<iframe src="{at}/f"></iframe><object data="{at}/g"></object></body></html>')
    try:
        assert said(data) == "Text" == parse(data, ".eml").blocks[1].text       # here, with a network, and in the child
    finally:
        server.shutdown()
    assert not asked, asked


# --- threads ---------------------------------------------------------------------------------------

OUTLOOK = ('<html xmlns:o="urn:schemas-microsoft-com:office:office"><head><style><!--p.MsoNormal {margin:0cm; font-size:11.0pt;}--></style></head>'
           '<body lang=DE><div class=WordSection1><p class=MsoNormal>Guten Tag,<o:p></o:p></p><p class=MsoNormal><o:p>&nbsp;</o:p></p>'
           '<p class=MsoNormal>wir nehmen das Angebot an.<o:p></o:p></p><div style="border:none;border-top:solid #E1E1E1 1.0pt">'
           '<p class=MsoNormal><b>Von:</b> Ben Beispiel &lt;ben@example.org&gt; <br><b>Gesendet:</b> Freitag, 3. Oktober 2025 16:20<br>'
           '<b>An:</b> Ann Example &lt;ann@example.org&gt;<br><b>Betreff:</b> Angebot Zentrifuge<o:p></o:p></p></div>'
           '<p class=MsoNormal>Der Rotor ist im Preis enthalten.</p></div></body></html>')
GMAIL = ('<div dir="ltr">Thanks, that works.</div><br><div class="gmail_quote"><div dir="ltr" class="gmail_attr">On Fri, 3 Oct 2025 at 16:20, '
         'Ben &lt;<a href="mailto:ben@example.org">ben@example.org</a>&gt; wrote:<br></div><blockquote class="gmail_quote">'
         '<div>Is Tuesday fine?</div></blockquote></div>')


def headings(data: bytes) -> list:
    out = []
    for b in mail.parse(data).blocks:
        if b.heading not in out:
            out.append(b.heading)
    return out


def test_older_mails_below_the_answer():
    older = "Ben Beispiel <ben@example.org>, Freitag, 3. Oktober 2025 16:20: Angebot Zentrifuge"
    assert headings(html(OUTLOOK)) == [TITLE, older]
    got = mail.parse(html(OUTLOOK)).blocks
    assert got[-1].text == "Der Rotor ist im Preis enthalten." and got[-1].heading == older
    assert headings(html(GMAIL)) == [TITLE, "On Fri, 3 Oct 2025 at 16:20, Ben <ben@example.org> wrote: Offer 2291"]
    assert said(html(GMAIL)).endswith("> Is Tuesday fine?")
    text = ("New.\r\n\r\n-----Original Message-----\r\nFrom: Ben <ben@example.org>\r\nSent: Friday, October 3, 2025 4:20 PM\r\nTo: Ann\r\n"
            "Subject: RE: Offer\r\n\r\nMiddle.\r\n\r\nOn 2 Oct 2025, at 08:00, Cara <cara@example.org>\r\nwrote:\r\n\r\n> First.\r\n> > Even older?")
    assert headings(plain(text)) == [TITLE, "Ben <ben@example.org>, Friday, October 3, 2025 4:20 PM: RE: Offer",
                                     "On 2 Oct 2025, at 08:00, Cara <cara@example.org> wrote: Offer 2291"]
    # Answers between the lines stay together with their questions.
    assert headings(plain("On 3 Oct 2025, Ben wrote:\r\n> One?\r\nYes.\r\n> Two?\r\nNo.")) == [TITLE]
    assert headings(plain("From: here to there\r\nThe results:\r\n> 5 mg at 10:30")) == [TITLE]


def test_a_hit_says_who_when_and_about_what():
    long = "\r\n\r\n".join(f"Item{n:03d} " + "word " * 60 for n in range(30))
    data = plain(long + "\r\n\r\nOn 2 Oct 2025, at 08:00, Cara <cara@example.org> wrote:\r\n> The zebra came first.")

    async def body():
        up = await DS.upload_document("offer.eml", data, ANN)
        path = await DA.file_path(ANN, up["document_id"])
        text = (await DS.parsed(path)).text()
        assert os.listdir(os.path.dirname(path)) == ["offer.eml"] and up["status"] == "embedded" and "kind" not in up
        for index in (OLD, NEW):
            got = [p for p in DA.scroll_points(index=index) if p["document_id"] == up["document_id"]]
            assert len(got) > 2 and all("Offer 2291" in p["chunk_text"] for p in got), index.collection
            *own, last = sorted(got, key=lambda p: p["chunk_index"])
            assert all("ann@example.org" in p["chunk_text"] and "2025-10-06" in p["chunk_text"] for p in own)
            assert "cara@example.org" in last["chunk_text"] and "2 Oct 2025" in last["chunk_text"] and "Item" not in last["chunk_text"]
            assert own[0]["chunk_text"].startswith("Subject: Offer 2291\n"), "it says so itself"
            assert {w for p in own for w in p["chunk_text"].split() if w.startswith("Item")} == {f"Item{n:03d}" for n in range(30)}
            for p in got if index is NEW else ():
                assert p["type"] == "eml" and p["chunk_text"].endswith(text[p["start"]:p["end"]].split("\n\n")[-1])
                assert len(doc_chunks.token_spans(t.words, p["chunk_text"], special=True)) <= NEW.chunk_tokens
        [hit] = [h for h in (await DS.search_user_docs("zebra", ANN))["results"] if "zebra" in h["content"]]
        assert "Cara" in hit["content"] and hit["filename"] == "offer.eml"
    with patch.object(DA, "WRITTEN", (OLD, NEW)):
        t.run(body, store=False)


def test_very_many_messages_do_not_make_very_many_passages():
    def cut(doc):
        return doc_chunks.split(doc, t.words, 100)
    text = "\r\n\r\n".join(f"From: p{n}\r\nSent: 2025\r\nSubject: s{n}\r\n\r\nWord{n}" for n in range(3000))
    doc = mail.parse(plain(text))
    got = doc_chunks.by_message(doc, cut)
    assert len({b.heading for b in doc.blocks}) == 3001 and len(got) < 1000, len(got)
    assert got[100].text.startswith("p99, 2025: s99") or "From: p99" in got[100].text
    assert got[-1].text.endswith("Word2999") and "p499, 2025: s499\n\n" not in got[-1].text, "no name that is wrong"
    assert all(doc.text()[p.place["start"]:p.place["end"]].split() == p.text.split()[-len(doc.text()[p.place["start"]:p.place["end"]].split()):]
               for p in got)


# --- in the chat --------------------------------------------------------------------------------------

def test_an_attached_mail_is_text_in_the_prompt():
    from chat_service import _resolve_user_content_images
    handed = []

    async def put(*args, **kw):
        handed.append(args[0])
        return "Code can read it at 'inputs/offer.eml' (read-only)."

    async def body():
        async def ask(name: str, data: bytes) -> str:
            up = await DS.upload_document(name, data, ANN)
            with patch("chat_service._attach_to_sandbox", put):
                blocks, about = await _resolve_user_content_images(
                    content=[{"type": "text", "text": "what is this?"},
                             {"type": "document", "document_id": up["document_id"], "filename": name}],
                    user_email=ANN, conversation_id="c", ephemeral=False)
            assert "kind" not in about[0]
            return blocks[1]["text"]
        files = [part("application/pdf; name=a.pdf", b"x"), part("application/x; name=b.xlsx", b"x")]
        got = await ask("offer.eml", parts(part("text/plain", b"The offer is below."), *files))
        assert got.startswith("[Attached document: offer.eml. Code can read it at 'inputs/offer.eml' (read-only).. "
                              "This mail has 2 attachments that were not read; the text of the mail names them.]\n\n<outside_text>\nSubject: Offer 2291\n"), got
        assert "\nAttachments, not read: a.pdf, b.xlsx\n" in got
        assert got.endswith("The offer is below.\n</outside_text>") and handed[0].endswith("offer.eml"), "code gets the mail as it was"
        long = await ask("long.eml", parts(part("text/plain", b"A long text, word after word.\r\n\r\n" * 3000), *files))
        assert "only its beginning" in long and "a.pdf, b.xlsx" in long and "Subject: Offer 2291" in long and len(long) < 9000
        numbers = await ask("numbers.eml", plain("\r\n".join(f"{n} {n * 2}" for n in range(60))))
        assert "Attached data file" not in numbers and "59 118" in numbers
    t.run(body, store=False)


def test_the_size_limit_leaves_room_for_attachments():
    import asyncio

    import main
    from fastapi import BackgroundTasks, HTTPException, UploadFile

    async def stored(**kw):
        return {"document_id": "x"}

    async def upload(name: str) -> int:
        try:
            await main.api_upload_document(None, BackgroundTasks(), UploadFile(io.BytesIO(b"x" * 30), filename=name), None, None, None)
        except HTTPException as e:
            return e.status_code
        return 200

    async def body():
        with patch.object(DS, "upload_document", stored), patch.object(main, "_require_user_email", lambda r: ANN), \
                patch.object(main, "MAX_UPLOAD_BYTES", 20), patch.object(main, "MAX_DATA_UPLOAD_BYTES", 40):
            assert [await upload(n) for n in ("a.eml", "A.EML", "a.zip", "a.pdf", "a.docx")] == [200, 200, 200, 413, 413]
    asyncio.run(body())


def test_a_large_or_hostile_mail_ends_in_time():
    line = b"A" * 76 + b"\r\n"
    started = time.monotonic()
    got = parse(parts(part("text/plain", b"Small text."), part("application/zip; name=big.zip", line * 1_250_000,
                                                               "Content-Transfer-Encoding: base64")), ".eml")
    assert got.status == "ok" and got.blocks[1].text == "Small text." and got.meta["attachment_names"] == ["big.zip"], got.status
    print(f"       97 MB: {time.monotonic() - started:.1f} s")
    deep = b"".join(b"Content-Type: message/rfc822\n\nSubject: %d\n" % n for n in range(400))
    nest = b"".join(b'Content-Type: multipart/mixed; boundary="B%d"\n\n--B%d\n' % (n, n) for n in range(3000))
    styles = b"<style>" + b"".join(b".a%d p {color:red}" % n for n in range(20_000)) + b"</style>"
    for what, data, want in (("mails in mails", HEAD + deep + b"\nend", ("ok",)), ("parts in parts", HEAD + nest + b"\nend", ("ok", "damaged")),
                             ("divs", html("<div>x" * 5000), ("ok",)), ("styles", html(styles.decode() + "<p class=a1>x</p>" * 20_000), ("ok", "limit")),
                             ("lines like a header", HEAD + b"\n" + b"Content-Type: application/x\n" * 200_000, ("ok",)),
                             ("quote marks", HEAD + b"\n" + b">" * 3_000_000, ("ok",))):
        started = time.monotonic()
        got = parse(data, ".eml")
        assert got.status in want and time.monotonic() - started < 50, (what, got.status)
        assert got.status != "ok" or what in ("styles", "lines like a header", "quote marks") or got.warnings == ["text_cut"], (what, got.warnings)
    assert not d.children()


# --- mails from before ----------------------------------------------------------------------------------

def test_a_mail_that_was_stored_as_a_data_file():
    script = d.REPO / "backend" / "scripts" / "maintenance" / "reindex_user_docs.py"
    if not script.is_file():
        print("[SKIP] the scripts are not next to this checkout")
        return
    spec = importlib.util.spec_from_file_location("reindex_user_docs", script)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)

    async def nothing():
        pass

    async def reindex(*args) -> tuple[int, str]:
        out = io.StringIO()
        with patch.object(sys, "argv", ["x", *args]), contextlib.redirect_stdout(out), patch.object(tool.chat_store, "close_db", nothing):
            return await tool.main(), out.getvalue()

    async def body():
        DA.ensure_collection()
        with patch.object(DS, "SUPPORTED_TEXT_EXT", DS.SUPPORTED_TEXT_EXT - {".eml"}):      # the version before
            up = await DS.upload_document("old.eml", plain("The zebra offer."), ANN, "c-ann", "p-ann")
        assert up["kind"] == "data" and not t.points_of(up["document_id"])
        await DA.backfill()         # a normal start
        assert not t.points_of(up["document_id"]) and (await DS.list_documents(ANN))[0]["status"] == "stored"
        assert "zebra" in (await DS.read_document(await DA.file_path(ANN, up["document_id"])))[0], "attached again, it is read"
        code, said_ = await reindex("--check")
        assert code == 1 and up["document_id"] in said_
        await reindex()
        for index in (OLD, NEW):
            [p] = [p for p in DA.scroll_points(index=index) if p["document_id"] == up["document_id"]]
            assert "zebra" in p["chunk_text"] and (p["conversation_id"], p["project_id"]) == ("c-ann", "p-ann")
        assert (await reindex("--check"))[0] == 0
    with patch.object(DA, "WRITTEN", (NEW, OLD)):
        t.run(body, store=False)


def test_the_committed_mails():
    files = sorted(d.FILES.parent.glob("docsearch*/files/*.eml"))
    if not files:
        print("[SKIP] the files are not next to this checkout")
        return
    for f in files:
        got = parse(Path(f).read_bytes(), ".eml")
        assert got.status == "ok" and not got.warnings and got.blocks[0].text.startswith("Subject: "), f.name
        assert len(got.blocks) > 2 and "=C3" not in got.text() and "sender@example.org, 2025-10-06" in got.blocks[0].heading


if __name__ == "__main__":
    sys.exit(t.main(globals()))
