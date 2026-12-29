"""The child process: reads the document from stdin, writes Parsed.dump() to stdout.

    child.py <extension> <pid of the parent>

A document is not trusted, and the libraries that read it are large. So before
the first byte is read this process gives up everything it does not need: other
files, sockets, further processes, the user, and memory and time beyond a limit.
It shares the kernel and the container with the service, no more.
"""
from __future__ import annotations

import codecs
import ctypes
import os
import resource
import signal
import sys
import tempfile
import time

UID = 47013             # used by nobody else in the image, so nobody shares its limits
MEMORY = 768 * 1024 * 1024
CPU_S = 40
READ_S = 30.0           # then the child returns what it has, see run.LIMIT_S
EXIT_MEMORY = 4         # as in run.py
EXIT_NOT_READY = 5

_PR_SET_PDEATHSIG = 1
_PR_SET_NO_NEW_PRIVS = 38

# One page with "warm up" on it. Parsing it loads what the libraries load late: once
# locked down the process cannot open another file.
_SMALL = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
          b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>>>>>endobj\n"
          b"4 0 obj<</Length 44>>stream\nBT /F 12 Tf 20 100 Td (warm up) Tj ET        \nendstream endobj\n"
          b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\ntrailer<</Root 1 0 R>>\n")


def _zipped(parts: dict) -> bytes:
    import io
    import zipfile
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in parts.items():
            z.writestr(name, content)
    return out.getvalue()


def _small_docx() -> bytes:
    return _zipped({"word/document.xml": "<d><body><p><r><t>warm up</t></r></p></body></d>"})


def _small_xlsx() -> bytes:
    return _zipped({
        "_rels/.rels": '<r><a Id="a" Type="/officeDocument" Target="b.xml"/></r>',
        "_rels/b.xml.rels": '<r><a Id="s" Type="/worksheet" Target="s.xml"/></r>',
        "b.xml": '<workbook><sheets><sheet name="s" id="s"/></sheets></workbook>',
        "s.xml": '<w xmlns="x"><row><c t="inlineStr"><is><t>warm up</t></is></c></row></w>'})


_SMALL_MAIL = b"""Subject: =?utf-8?B?d2FybQ==?=
Date: Mon, 6 Oct 2025 09:12:00 +0200
Content-Type: text/html; charset=cp1252
Content-Transfer-Encoding: quoted-printable

<style>p {color: #000}</style><p>warm=20up</p>
"""


def lock_down(parent: int) -> None:
    """After the imports: /root, where the packages lie, is closed to other users."""
    with open("/proc/self/oom_score_adj", "w") as f:
        f.write("1000")         # when memory runs out this process goes, not the service
    changed = os.geteuid() == 0
    if changed:
        empty = tempfile.mkdtemp()
        os.chdir(empty)
        os.rmdir(empty)         # nobody can put anything into a folder that is gone
        os.chroot(".")
        os.setgroups([])
        os.setresgid(UID, UID, UID)
        os.setresuid(UID, UID, UID)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) or libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "prctl")
    if os.getppid() != parent:  # it ended before the line above
        raise OSError("the parent is gone")
    # NOFILE 0, not 3: what is open stays usable, and a closed one cannot be opened again.
    limits = [(resource.RLIMIT_DATA, MEMORY), (resource.RLIMIT_CPU, CPU_S), (resource.RLIMIT_FSIZE, 0),
              (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 0)]
    if changed:
        limits.append((resource.RLIMIT_NPROC, 0))
    for what, value in limits:
        resource.setrlimit(what, (value, value))


def main() -> int:
    ext, parent = sys.argv[1], int(sys.argv[2])
    started = time.monotonic()
    try:
        # Appended: a module of the service must not stand in for one of a library.
        sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from docparse import SHEETS
        for name in ("utf_16_le", "latin_1", "idna", "cp437"):
            codecs.lookup(name)
        if ext == ".pdf":
            from docparse import pdf
            lite = pdf.reader()
            if "warm up" not in pdf.parse(_SMALL, lite, time.monotonic() + 5).text():
                return EXIT_NOT_READY
            read = lambda data: pdf.parse(data, lite, started + READ_S)  # noqa: E731
        elif ext == ".docx":
            from docparse import word
            read = word.parse
            if read(_small_docx()).text() != "warm up":
                return EXIT_NOT_READY
        elif ext in SHEETS:
            for name in ("utf_8_sig", "utf_16", "utf_16_be", "ascii", "mac_roman", "mac_greek", "mac_cyrillic",
                         "mac_latin2", "mac_iceland", "mac_turkish"):
                codecs.lookup(name)
            # An XLS of Excel 95 or a small program names one of these for its texts.
            for page in (437, 850, 852, 855, 857, 860, 861, 862, 863, 865, 866, 869, 874,
                         932, 936, 949, 950, *range(1250, 1259)):
                codecs.lookup(f"cp{page}")
            from docparse import sheets
            if sheets.parse(_small_xlsx(), started + 5).text() != "warm up":
                return EXIT_NOT_READY
            read = lambda data: sheets.parse(data, started + READ_S)  # noqa: E731
        elif ext == ".eml":
            from docparse import mail
            mail.prepare()
            read = mail.parse
            if not read(_SMALL_MAIL).text().endswith("warm up"):
                return EXIT_NOT_READY
        else:
            from docparse import plain
            read = lambda data: plain.parse(data, ext)  # noqa: E731
        lock_down(parent)
    except Exception:
        return EXIT_NOT_READY
    started = time.monotonic()
    try:
        sys.stdout.buffer.write(read(sys.stdin.buffer.read()).dump())
        sys.stdout.buffer.flush()
    except MemoryError:
        return EXIT_MEMORY
    return 0


if __name__ == "__main__":
    # Not sys.exit: the libraries' own clean-up may trip over the limits.
    os._exit(main())
