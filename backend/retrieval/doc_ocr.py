"""Text recognition (OCR) for the scanned pages of uploaded PDFs: which languages, and the
one command that reads them. Which pages are scans is decided by docparse/pdf.py, and what
happens with the text by document_store.py.

Papers are not read here: scripts/pipeline/paper_pipeline.py has its own call, in English.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
from functools import lru_cache
from typing import Optional

import document_access
from docparse import pages_in, ranges

logger = logging.getLogger(__name__)

# Tesseract's names, joined with "+". The same variable is the build argument of the image,
# which installs them.
WANTED = os.getenv("OCR_LANGUAGES") or "deu+eng"
# Raise it when COMMAND changes in a way that changes the text: reread_scans.py then finds
# every document that was read with an older one.
VERSION = 2
# An A4 page takes 2 to 9 seconds, in colour at 600 dpi with paper grain 32. 300 of those are 2.7 hours.
TIMEOUT_SEC = int(os.getenv("USER_DOCS_OCR_TIMEOUT_SEC", "14400"))
PAGE_TIMEOUT_SEC = 120
PORTION = 10        # pages. After so many the next file has its turn, and they are not lost any more
MEMORY = 1024 * 1024 * 1024     # of each process: OCRmyPDF, Ghostscript, Tesseract

# --deskew: of a page turned by 2 degrees clockwise Tesseract alone loses half of the lines.
# --rotate-pages: of one that lies on its side it reads nothing. Both need --force-ocr, which
# draws the page anew, so document_store._take_scans keeps the text that was on it.
# --oversample: a page of 75 dpi lost 3 to 5 words in 100, now none. One job: two need twice the
# memory. A signature is invalid in the copy, which only the parser gets to see.
COMMAND = ("ocrmypdf", "--force-ocr", "--deskew", "--rotate-pages", "--oversample", "300",
           "--output-type", "pdf", "--optimize", "0",
           "--jobs", "1", "--invalidate-digital-signatures", "--tesseract-timeout", str(PAGE_TIMEOUT_SEC), "--quiet")


@lru_cache(maxsize=1)
def installed() -> frozenset[str]:
    """The languages Tesseract has data for. Empty without Tesseract or OCRmyPDF."""
    if not (shutil.which("ocrmypdf") and shutil.which("tesseract")):
        return frozenset()
    try:
        out = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    return frozenset(line.strip() for line in out.splitlines()[1:] if line.strip()) - {"osd"}


def languages() -> tuple[list[str], list[str]]:
    """Those that are used, in the order of the setting, and those that are not installed."""
    names = [n for n in re.split(r"[^A-Za-z0-9_]+", WANTED) if n]
    return [n for n in names if n in installed()], [n for n in names if n not in installed()]


def made_with() -> Optional[str]:
    """What the text of a scan depends on, for the name of its copy and for the stored text:
    ``deu+eng.2``. None: nothing can be read here."""
    used, _ = languages()
    return f"{'+'.join(used)}.{VERSION}" if used else None


def in_use() -> dict:
    """For /api/status."""
    used, missing = languages()
    return {"languages": used, "not_installed": missing}


def report() -> None:
    """At the start: say what will be read, and loudly what will not."""
    used, missing = languages()
    if not installed():
        logger.error("OCR: ocrmypdf or tesseract is not installed. Scanned documents will have no text.")
    elif missing:
        logger.error("OCR: no data for %s, named in OCR_LANGUAGES=%s. Installed: %s. %s "
                     "To install a language, build the retrieval image again with this OCR_LANGUAGES.",
                     ", ".join(missing), WANTED, ", ".join(sorted(installed())),
                     f"Scans are read as {'+'.join(used)} only." if used else "Scanned documents will have no text.")
    else:
        logger.info("OCR: %s", "+".join(used))


def ocr_available() -> bool:
    return made_with() is not None


def ocr_pdf(file_bytes: bytes, pages: str, seconds: float) -> Optional[str]:
    """Give the next PORTION of these pages ("3,7-9") a text layer, in a copy of the PDF.
    BLOCKING, for seconds to minutes. Returns the pages that are left, "" when all are done, and
    None when it failed; the portions before stay.

    The copy is kept under the hash of the file, the languages, VERSION and the last page that
    was read, so a retry goes on from there and the same file again costs nothing. Copies of the
    file made with other settings are removed.
    """
    made = made_with()
    if made is None:
        logger.error("OCR: a scan was not read, see the message at the start")
        return None
    before, last = document_access.ocr_copy(file_bytes, made)
    todo = sorted(n for n in pages_in(pages) if n > last)
    if not todo:
        return ""
    now, left = todo[:PORTION], todo[PORTION:]
    copy = document_access.ocr_cache_path(file_bytes, made, now[-1])
    langs = made.rpartition(".")[0]
    try:
        with tempfile.TemporaryDirectory(prefix="ocr-") as tmp:
            source, result = os.path.join(tmp, "in.pdf"), os.path.join(tmp, "out.pdf")
            if not before:
                with open(source, "wb") as f:
                    f.write(file_bytes)
            code, said = _run(["prlimit", f"--data={MEMORY}", *COMMAND, "-l", langs, "--pages", ranges(now),
                               before or source, result], tmp, seconds)
            if code != 0:
                logger.warning("ocrmypdf failed, rc=%s: %s", code, said[-300:])
                return None
            os.makedirs(document_access.OCR_CACHE_DIR, exist_ok=True)
            # First beside it: a service that stops now must not leave half a copy.
            shutil.copyfile(result, copy + ".part")
            document_access.evict_ocr_cache(file_bytes, but=copy + ".part")
            os.replace(copy + ".part", copy)
        return ranges(left)
    except OSError as e:
        logger.warning("OCR: no copy was made: %s", type(e).__name__)
        return None


def _run(command: list[str], tmp: str, seconds: float) -> tuple[Optional[int], str]:
    """The file is not trusted: the programs get no secrets of the service, and when the time is
    over all of them end, not only the first."""
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": tmp, "TMPDIR": tmp, "LANG": "C.UTF-8",
           "OMP_THREAD_LIMIT": "1"}
    proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
    try:
        said = proc.communicate(timeout=seconds)[1]
        return proc.returncode, said
    except subprocess.TimeoutExpired:
        return None, f"stopped after {seconds:.0f} s"
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
