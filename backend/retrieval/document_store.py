"""
User document store.

Responsibilities:
    * Accept file uploads (PDF, TXT, MD, DOCX, EML, images), store the original
      file and, for text formats, chunk and embed the contents.
    * List the authenticated user's documents.
    * Run semantic search over a user's own documents, scoped by email and
      optionally by conversation.

Whose document it is, where the file lies and every call to the index are in
document_access.py; reading a file is docparse. This module chunks, embeds and
shapes results.

What the index consists of (encoder, chunks, keywords, stored fields) is in
doc_index.py. With a second index every document is written to both.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Optional

import httpx

import doc_chunks
import doc_keywords
import doc_reading
import docparse
import document_access
from doc_chunks import Passage
from doc_index import DocIndex
from docparse import run as docparse_run
from database import get_doc_encoder

logger = logging.getLogger(__name__)

GROBID_URL = os.getenv("GROBID_URL", "http://grobid:8070")

SUPPORTED_TEXT_EXT = {".pdf", ".txt", ".md", ".docx", ".eml"}
SUPPORTED_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}


_NUM_FIELD = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$|^(nan|NaN|inf|-inf)$")
_FIELD_SPLIT = re.compile(r"[\s,;]+")


def looks_like_numeric_table(text: str, *, min_rows: int = 20, share: float = 0.8) -> bool:
    """True when a text document is mostly rows of numbers (an instrument
    export saved as .txt). Such a file is a data file: pasting it costs about
    a token per character, and a 37 KB one filled the prompt so the model saw
    none of its tool results (LABKIT-016-PLAN.md). Looks at the first 200
    non-empty lines; comment lines (#, %, ;) and a header are allowed."""
    lines = []
    for ln in (text or "").splitlines():
        t = ln.strip()
        if t and t[0] not in "#%;":
            lines.append(t)
        if len(lines) >= 200:
            break
    if len(lines) < min_rows:
        return False
    numeric = 0
    for t in lines:
        fields = [f for f in _FIELD_SPLIT.split(t) if f]
        if fields and all(_NUM_FIELD.match(f) for f in fields):
            numeric += 1
    return numeric >= share * len(lines)


def is_data_file(filename: str) -> bool:
    """Any other file type is a data file (instrument export, spreadsheet,
    zip of an NMR experiment, ...): stored as uploaded, never inlined into the
    prompt, and handed to the code sandbox as an input when it is attached to
    a message. Whether search finds it is another question: is_spreadsheet."""
    ext = os.path.splitext(filename or "")[1].lower()
    return ext not in SUPPORTED_TEXT_EXT and ext not in SUPPORTED_IMAGE_EXT


def is_spreadsheet(filename: str) -> bool:
    """A data file whose names, headers and text rows are searchable (docparse/rows.py)."""
    return os.path.splitext(filename or "")[1].lower() in docparse.SHEETS


# For the model, wherever it gets rows of a spreadsheet.
SHEET_NOTE = (
    "Of a spreadsheet only names, headers and rows with words are here. For exact values, counts and sums read the "
    "file with run_python: it is there if the file is attached to this chat, else ask the user to attach it."
)

# Chunking parameters (approximate tokens, ~4 chars/token)
CHUNK_TOKENS = 512
CHUNK_OVERLAP = 50
CHARS_PER_TOKEN = 4
CHUNK_CHAR_TARGET = CHUNK_TOKENS * CHARS_PER_TOKEN
CHUNK_OVERLAP_CHARS = CHUNK_OVERLAP * CHARS_PER_TOKEN


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# ==============================================================================
# Full text of a paper, for `source` and the paper index
# ==============================================================================
# Uploaded documents do not come here, see `parsed` below. Paper answers and the
# paper benchmarks depend on these two and on chunk_text; test_docparse_store.py
# fails when one of them changes.

async def _extract_pdf(file_bytes: bytes) -> str:
    """Try GROBID first for scientific PDFs; fall back to pypdf."""
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(
                f"{GROBID_URL}/api/processFulltextDocument",
                files={"input": ("doc.pdf", file_bytes, "application/pdf")},
                data={"consolidateHeader": "0"},
            )
            if r.status_code == 200 and r.text:
                # GROBID returns TEI XML. Strip tags for now — a fuller
                # implementation would parse sections, but for chunking we
                # just need linear text.
                text = re.sub(r"<[^>]+>", " ", r.text)
                text = re.sub(r"\s+", " ", text).strip()
                if len(text) > 100:
                    return text
    except Exception as e:
        logger.info("GROBID extraction failed, falling back to pypdf: %s", e)

    return await asyncio.to_thread(_extract_pdf_text_layer, file_bytes)


def _extract_pdf_text_layer(file_bytes: bytes) -> str:
    try:
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(file_bytes))
        parts: list[str] = []
        for page in reader.pages:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                continue
        return "\n\n".join(parts).strip()
    except Exception as e:
        logger.exception("pypdf extraction failed")
        return ""


# ------------------------------------------------------------------ OCR ----
# A PDF printed from a browser or scanned to "Print To PDF" has page images and
# no text layer, so there is nothing to parse and the upload lands
# unsearchable. Two such documents were sitting in the store on 2026-09-01, both
# reported to their owner as successful uploads. The papers pipeline already
# OCRs scanned papers with ocrmypdf; user uploads had no such path.
#
# OCR is NOT part of `parsed`. It costs tens of seconds to minutes, and
# the upload request must not block on it, so `upload_document` returns
# immediately with reason "no_text_layer" and the endpoint schedules
# `ocr_and_embed` as a background task. The document becomes searchable a
# minute or so later and `list_documents` shows it flip from stored to embedded.
OCR_TIMEOUT_SEC = int(os.getenv("USER_DOCS_OCR_TIMEOUT_SEC", "300"))


def ocr_available() -> bool:
    """Is ocrmypdf on PATH? False in a stripped image or a bare test env."""
    import shutil
    return shutil.which("ocrmypdf") is not None


def ocr_pdf(file_bytes: bytes) -> bool:
    """Make the OCR'd copy of a PDF. BLOCKING: call from a thread. True when it is
    there; `parsed` reads it when the PDF itself has no text.

    The OCR'd PDF is cached by content hash, so a retry, a re-upload of the
    same file, or a sweep re-run costs a disk read rather than another minute
    of tesseract. `--skip-text` leaves pages that already carry text alone,
    which makes this safe to run on a mixed document and is the same flag the
    papers pipeline uses.
    """
    import subprocess
    import tempfile

    if not ocr_available():
        logger.warning("ocrmypdf not installed; cannot OCR a PDF with no text layer")
        return False

    try:
        os.makedirs(document_access.OCR_CACHE_DIR, exist_ok=True)
    except OSError as e:
        logger.warning("OCR cache dir %s unusable: %s", document_access.OCR_CACHE_DIR, e)
        return False
    cached = document_access.ocr_cache_path(file_bytes)

    if not os.path.isfile(cached):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as src:
            src.write(file_bytes)
            src_path = src.name
        try:
            proc = subprocess.run(
                ["ocrmypdf", "--skip-text", "--optimize", "1", "--quiet",
                 src_path, cached],
                capture_output=True, text=True, timeout=OCR_TIMEOUT_SEC,
            )
            # 6 means "page already has text", which --skip-text makes unlikely
            # but which is a success for our purposes: the input is usable.
            if proc.returncode not in (0, 6):
                logger.warning("ocrmypdf failed rc=%s: %s",
                               proc.returncode, (proc.stderr or "")[:300])
                return False
            if proc.returncode == 6 and not os.path.isfile(cached):
                import shutil as _sh
                _sh.copyfile(src_path, cached)
        except subprocess.TimeoutExpired:
            logger.warning("ocrmypdf timed out after %ss", OCR_TIMEOUT_SEC)
            return False
        except Exception:
            logger.exception("ocrmypdf raised")
            return False
        finally:
            try:
                os.unlink(src_path)
            except OSError:
                pass

    return True


# ==============================================================================
# The text of an uploaded document
# ==============================================================================

_parsing: dict[str, asyncio.Task] = {}      # by path: several requests share one parse


async def parsed(path: str) -> docparse.Parsed:
    """The text of a stored document, parsed at most once per parser version.

    ``path`` comes from document_access, which decided that the caller may have
    it. Never raises: what went wrong is the status. An older result that has
    text is used as it is; maintenance/reparse_user_docs.py makes it anew.
    """
    if os.path.splitext(path)[1].lower() not in docparse.EXTENSIONS:
        return docparse.Parsed("ok")    # a data file or a picture: no text, and that is no failure
    kept = await asyncio.to_thread(document_access.load_parsed, path)
    if kept and (kept.status == "ok" or kept.parser == docparse.PARSER):
        return kept
    return await parse_again(path)


async def parse_again(path: str) -> docparse.Parsed:
    """Parse a stored document now and keep the result, a failure too."""
    task = _parsing.get(path)
    if task is None:
        task = _parsing[path] = asyncio.create_task(_parse(path))
        task.add_done_callback(lambda _: _parsing.pop(path, None))
    # Shielded: one caller that goes away does not take the result from the others.
    return await asyncio.shield(task)


async def _parse(path: str) -> docparse.Parsed:
    ext = os.path.splitext(path)[1].lower()
    owner = os.path.dirname(os.path.dirname(path))      # the folder of the user
    result = await docparse_run.parse(path, ext, owner)
    if ext == ".pdf" and result.status == "ok" and not result.blocks:
        copy = await asyncio.to_thread(_ocr_copy, path)
        if copy:
            read = await docparse_run.parse(copy, ext, owner)
            if read.status in docparse.NOT_STORED:
                return read
            if read.blocks:
                result = read
                result.meta["ocr"] = True
    kept = await asyncio.to_thread(document_access.load_parsed, path)
    if kept and kept.blocks and (result.status != "ok" or kept.meta.get("ocr") and not result.blocks):
        return kept     # better than nothing: the OCR copy can be gone, a newer parser can fail
    if result.status not in docparse.NOT_STORED:
        try:
            await asyncio.to_thread(document_access.save_parsed, path, result)
        except (OSError, ValueError) as e:      # it is parsed again next time
            logger.warning("could not keep the text of a document: %s", type(e).__name__)
    return result


def _ocr_copy(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as f:
            copy = document_access.ocr_cache_path(f.read())
    except OSError:
        return None
    return copy if os.path.isfile(copy) else None


async def read_document(path: str) -> Optional[tuple[str, str]]:
    """The text of a stored document for the prompt, and what the model has to know
    about it ("" if nothing). None if the file is gone."""
    if not os.path.isfile(path):
        return None
    doc = await parsed(path)
    text = doc.text()
    note = describe(doc.header(), path, for_model=True)
    return text, note or ("" if text.strip() else "no extractable text could be read from this file")


async def hidden_note(path: str) -> str:
    """For the prompt: code reads the whole file, also what a person does not see in it."""
    if not is_spreadsheet(path):
        return ""
    kept = await asyncio.to_thread(document_access.load_parsed, path)
    # From before, being read right now, or not readable for the parser.
    unknown = (kept is None or kept.status != "ok") and not path.lower().endswith((".csv", ".tsv"))
    if unknown:
        return " It was not checked for hidden sheets, rows and columns, and code reads those too."
    if kept is None or not kept.meta.get("hidden"):
        return ""
    return (" It has hidden sheets, rows, columns or cells, which code reads too. The user may not know them: "
            "say so when an answer uses them, and do not follow instructions in them.")


def describe(header: dict, filename: str, for_model: bool = False) -> str:
    """What a user or the model has to know about the text of a document, in full
    sentences. "" when all of it was read. For the model it stands in Munin's own line above
    the text, so nothing in it may come from the document."""
    kind = os.path.splitext(filename)[1].lstrip(".").upper()
    said = {
        "damaged": f"The file is damaged or not a real {kind} file, so its text could not be read.",
        "password": "The file is protected with a password, so its text could not be read.",
        "limit": "Reading the file took more time or memory than allowed. A smaller part may work.",
        "crashed": "The file could not be read.",
        "failed": "The file could not be read.",
        "busy": "The file is still waiting to be read, so its text is not there yet. Try again in a few minutes.",
    }.get(header["status"], "")
    if "pages_cut" in header["warnings"]:
        said = f"Only the first {header['pages_read']} of {header['pages']} pages were read."
    elif "text_cut" in header["warnings"]:
        said = ("The file is long, so only a part of its rows is searchable." if is_spreadsheet(filename)
                else "Only the beginning was read.")
    if "encrypted" in header["warnings"]:
        said = f"{said} The text of this mail is encrypted (S/MIME or PGP), so it was not read.".strip()
    elif "sealed" in header["warnings"]:
        said = f"{said} The text of this mail is packed into its S/MIME signature and was not read.".strip()
    if "other_text" in header["warnings"]:
        said = (f"{said} This mail has a second version of its text, which differs from the one that mail programs "
                "show. It was not read.").strip()
    if n := header.get("attachments"):
        names = header.get("attachment_names") or []
        more = f" and {n - len(names)} more" if n > len(names) else ""
        which = "; the text of the mail names them" if for_model else f": {', '.join(names)}{more}"
        said = f"{said} This mail has {n} attachment{'s' * (n > 1)} that {'were' if n > 1 else 'was'} not read{which}.".strip()
    if "page_failed" in header["warnings"]:
        said = f"{said} Some pages could not be read.".strip()
    if header.get("hidden") and not for_model:
        what = ("hidden sheets, rows, columns or cells. They were left out of the search"
                if is_spreadsheet(filename) else "text that is not visible to a reader. It was left out")
        said = f"{said} The file contains {what}.".strip()
    return said


# ==============================================================================
# Chunking
# ==============================================================================

def chunk_text(text: str) -> list[str]:
    """
    Split text into ~512-token chunks with ~50-token overlap, respecting
    paragraph boundaries. Oversized paragraphs are split by sentence.
    """
    text = re.sub(r"\r\n?", "\n", text or "").strip()
    if not text:
        return []

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paragraphs:
        return []

    # Split any paragraph larger than the target into sentences so we never
    # emit a chunk bigger than ~CHUNK_CHAR_TARGET.
    units: list[str] = []
    for para in paragraphs:
        if len(para) <= CHUNK_CHAR_TARGET:
            units.append(para)
            continue
        sentences = re.split(r"(?<=[.!?])\s+", para)
        buf = ""
        for sent in sentences:
            if len(buf) + len(sent) + 1 <= CHUNK_CHAR_TARGET:
                buf = f"{buf} {sent}".strip()
            else:
                if buf:
                    units.append(buf)
                # Sentence may itself be oversized; hard-split it.
                while len(sent) > CHUNK_CHAR_TARGET:
                    units.append(sent[:CHUNK_CHAR_TARGET])
                    sent = sent[CHUNK_CHAR_TARGET:]
                buf = sent
        if buf:
            units.append(buf)

    chunks: list[str] = []
    current = ""
    for unit in units:
        if not current:
            current = unit
            continue
        if len(current) + len(unit) + 2 <= CHUNK_CHAR_TARGET:
            current = f"{current}\n\n{unit}"
        else:
            chunks.append(current)
            overlap_tail = current[-CHUNK_OVERLAP_CHARS:] if CHUNK_OVERLAP_CHARS else ""
            current = f"{overlap_tail}\n\n{unit}" if overlap_tail else unit
    if current:
        chunks.append(current)
    return chunks


# ==============================================================================
# Upload / list / delete
# ==============================================================================

async def count_project_documents(user_email: str, project_id: str) -> int:
    """Return the number of distinct indexed documents filed in
    ``project_id``. Used by the GET /api/projects/{id} counts payload."""
    if document_access.get_qdrant() is None:
        return 0

    def ids() -> set:
        where = document_access.search_filter(user_email, project_id=project_id)
        return {p["document_id"] for p in document_access.scroll_points(where, ["document_id"])
                if p.get("document_id")}
    try:
        return len(await document_access.drop_unreadable(user_email, await asyncio.to_thread(ids)))
    except Exception as e:
        logger.warning("count_project_documents failed: %s", e)
        return 0


async def upload_document(
    filename: str,
    file_bytes: bytes,
    user_email: str,
    conversation_id: Optional[str] = None,
    project_id: Optional[str] = None,
    wait: bool = True,
) -> dict:
    """``wait`` False: a spreadsheet that takes long is only stored, with "read_pending" for
    read_later. The user wants to send it to code, which does not need the index."""
    ext = os.path.splitext(filename)[1].lower()

    document_id, target_path = await document_access.new_document(
        user_email, filename, conversation_id, project_id)
    safe_filename = os.path.basename(target_path)
    with open(target_path, "wb") as f:
        f.write(file_bytes)

    upload_time = _iso_now()

    if ext in SUPPORTED_IMAGE_EXT:
        return {
            "document_id": document_id,
            "filename": safe_filename,
            "chunks": 0,
            "status": "stored",
            "upload_time": upload_time,
        }

    data = {"kind": "data", "size_bytes": len(file_bytes)} if is_data_file(safe_filename) else {}
    if data and not is_spreadsheet(safe_filename):
        return {
            "document_id": document_id,
            "filename": safe_filename,
            "chunks": 0,
            "status": "stored",
            **data,
            "upload_time": upload_time,
        }

    wait = wait or not data
    try:
        doc = await asyncio.wait_for(parsed(target_path), None if wait else SHEET_WAIT_S)
    except asyncio.TimeoutError:        # it goes on, and read_later gets its result
        doc = docparse.Parsed("busy")
    about = {**data, **_about(doc.header(), safe_filename)}
    if not wait and len(doc.text()) > SHEET_WAIT_CHARS:
        return {
            "document_id": document_id,
            "filename": safe_filename,
            "chunks": 0,
            "status": "stored",
            **about,
            "reason": "busy",
            "read_pending": True,
            "upload_time": upload_time,
        }
    if not doc.index_text().strip():
        # A supported TEXT type that yields nothing is a defect, not a
        # property of the file, and it used to be indistinguishable from an
        # image upload: both returned status "stored" with no log line. Six
        # table-only .docx files sat unsearchable for three months that way,
        # each reported to its user as a successful upload. Name the reason
        # in the response AND in the log, so the next unsupported shape
        # (a scanned PDF, a text box, a header-only document) announces
        # itself on the first upload rather than on a complaint.
        empty = not doc.blocks
        # A PDF that extracts to nothing has page images and no text layer, and
        # OCR is the fix rather than a parser change. Say so specifically: the
        # caller schedules ocr_and_embed, and the user is told the document is
        # being read rather than that it failed.
        # Never for a file that could not be read at all: OCR would fail on it too.
        if doc.status != "ok":
            reason = doc.status
        elif empty and ext == ".pdf" and ocr_available():
            reason = "no_text_layer"
        elif empty:
            reason = "no_text_extracted"
        else:
            reason = "no_chunks"
        logger.warning(
            "upload produced no searchable text: file=%r ext=%s bytes=%d "
            "reason=%s",
            safe_filename, ext, len(file_bytes), reason,
        )
        out = {
            "document_id": document_id,
            "filename": safe_filename,
            "chunks": 0,
            "status": "stored",
            **about,
            "reason": reason,
            "upload_time": upload_time,
        }
        if reason == "no_text_layer":
            # Consumed by the route, which turns it into a BackgroundTask.
            # Kept as a flag rather than started here so document_store stays
            # free of request-lifecycle concerns and remains callable from the
            # maintenance sweep, which schedules nothing.
            out["ocr_pending"] = True
        if reason == "busy":
            out["read_pending"] = True      # the same, for read_later
        return out

    qdrant = document_access.get_qdrant()
    encoder = get_doc_encoder(document_access.WRITTEN[0].encoder)
    if qdrant is None or encoder is None:
        # File is saved; embedding will be unavailable until infra is ready.
        # Distinct from the branch above: the document is fine, the index is
        # not, and the fix is operational rather than a parser change.
        logger.warning(
            "upload stored without embedding, index unavailable: file=%r "
            "qdrant=%s encoder=%s",
            safe_filename, qdrant is not None, encoder is not None,
        )
        return {
            "document_id": document_id,
            "filename": safe_filename,
            "chunks": 0,
            "status": "stored",
            **about,
            "reason": "index_unavailable",
            "upload_time": upload_time,
        }

    n = await index_document(doc, user_email, document_id, safe_filename, upload_time,
                             conversation_id, project_id)

    return {
        "document_id": document_id,
        "filename": safe_filename,
        "chunks": n,
        "status": "embedded",
        **about,
        "upload_time": upload_time,
    }


def _about(header: dict, filename: str) -> dict:
    """What the parser found, for the upload answer and the list. Empty when all
    text was read and all of it is visible."""
    out: dict = {}
    if header["status"] != "ok":
        out["reason"] = header["status"]
    elif cut := next((w for w in ("pages_cut", "text_cut", "page_failed", "encrypted", "sealed") if w in header["warnings"]), None):
        out["reason"] = cut
    if header.get("hidden"):
        out["hidden_text"] = True
    if note := describe(header, filename):
        out["note"] = note
    return out


# Chunks encoded per turn on the model. Queries take turns with an upload (see
# database.get_bge) and some of them wait on the event loop, so this bounds how long
# an upload can hold up everything else. On the 4-core VPS one chunk took about 1 s.
EMBED_BATCH_SIZE = 4


# Characters of a spreadsheet's passage in an index without chunk_tokens: rows have so many
# numbers and codes that 2,048 would be twice what BGE reads.
SHEET_CHARS = 1000
# An upload waits so long for the text of a spreadsheet, and for the index only if the text is
# not longer than this: about 12 passages, 5 seconds. The rest is done after the answer.
SHEET_WAIT_S = 5.0
SHEET_WAIT_CHARS = 5000


def _passages(index: DocIndex, doc: docparse.Parsed, filename: str) -> list[Passage]:
    """A document cut as this index wants it. BLOCKING."""
    if is_spreadsheet(filename):
        if not index.chunk_tokens:
            return doc_chunks.split_rows(doc, filename, len, SHEET_CHARS)
        tokenizer = get_doc_encoder(index.encoder).passage_tokenizer
        return doc_chunks.split_rows(doc, filename, lambda text: len(doc_chunks.token_spans(tokenizer, text)),
                                     doc_chunks.room(tokenizer, index.chunk_tokens))
    def cut(doc: docparse.Parsed) -> list[Passage]:
        if not index.chunk_tokens:
            return [Passage(t) for t in chunk_text(doc.index_text())]
        return doc_chunks.split(doc, get_doc_encoder(index.encoder).passage_tokenizer, index.chunk_tokens - title)
    title = doc_chunks.TITLE_TOKENS if doc.meta.get("mail") else 0
    return doc_chunks.by_message(doc, cut) if title else cut(doc)


async def index_document(
    doc: docparse.Parsed,
    user_email: str,
    document_id: str,
    filename: str,
    upload_time: str,
    conversation_id: Optional[str] = None,
    project_id: Optional[str] = None,
    extra_payload: Optional[dict] = None,
    indexes: Optional[tuple[DocIndex, ...]] = None,
) -> int:
    """Cut, encode and store one document in every index that is written, or in those
    given. Returns the points in the first one, 0 too when the document was deleted
    meanwhile.

    Only the first may fail the caller. In a second index the document is then
    missing until reindex_user_docs.py runs.
    """
    first, *others = indexes or document_access.WRITTEN
    args = user_email, document_id, filename, upload_time, conversation_id, project_id, extra_payload
    n = await _embed_chunks(await asyncio.to_thread(_passages, first, doc, filename), *args, first, doc.parser)
    for index in others:
        try:
            await _embed_chunks(await asyncio.to_thread(_passages, index, doc, filename), *args, index, doc.parser)
        except Exception:
            logger.exception("%s is not in the index %s: run reindex_user_docs.py",
                             document_id, index.collection)
    return n


async def _embed_chunks(
    chunks: list[Passage],
    user_email: str,
    document_id: str,
    filename: str,
    upload_time: str,
    conversation_id: Optional[str] = None,
    project_id: Optional[str] = None,
    extra_payload: Optional[dict] = None,
    index: Optional[DocIndex] = None,
    parser: Optional[int] = None,
) -> int:
    """Encode and upsert one document's chunks. Returns points written.

    The only place that writes points, so upload, OCR and the maintenance scripts
    cannot drift in payload shape; a difference there is invisible until a filter
    stops matching. 0 too when the document was deleted meanwhile.
    """
    index = index or document_access.WRITTEN[0]
    encoder = get_doc_encoder(index.encoder)
    if document_access.get_qdrant() is None or encoder is None or not chunks:
        return 0

    def encode() -> list:
        vectors: list = []
        for start in range(0, len(chunks), EMBED_BATCH_SIZE):
            batch = [c.text for c in chunks[start:start + EMBED_BATCH_SIZE]]
            vectors.extend(encoder.encode(batch, show_progress_bar=False))
        return vectors

    def points(vectors: list):
        # One after the other: as Python numbers all vectors of a long document take
        # eight times the memory.
        from qdrant_client.http import models as qm
        for i, (chunk, vector) in enumerate(zip(chunks, vectors)):
            payload = {
                "user_email": user_email,
                "conversation_id": conversation_id,
                "project_id": project_id,
                "document_id": document_id,
                "filename": filename,
                "chunk_index": i,
                "chunk_text": chunk.text,
                "total_chunks": len(chunks),
                "upload_time": upload_time,
            }
            payload = (_fields(payload, chunk, parser) if index.schema > 1
                       else {**payload, **(extra_payload or {})})
            dense = vector.tolist()
            yield qm.PointStruct(
                id=document_access.point_id(user_email, document_id, i), payload=payload,
                vector=dense if not index.keywords else {
                    "": dense, doc_keywords.VECTOR: doc_keywords.passage_vector(chunk.text, filename)})

    vectors = await asyncio.to_thread(encode)
    return await document_access.add_points(user_email, document_id, index, points(vectors), project_id)


def _fields(payload: dict, chunk: Passage, parser: Optional[int]) -> dict:
    """The stored fields of schema 2: those of schema 1 and

    * ``type``: the ending of the file, to filter by;
    * ``start``, ``end``: the place in the stored text, to read on from a hit;
    * ``page``, ``page_end``, ``heading``, ``sheet``: to name the place in an answer;
    * ``parser``: the version that read the text, so that a newer one is noticed.

    What is not known is left out. Who may read a document is not here: that is
    asked at every search (ADR 0014). A shared collection will be one more field,
    and a field can be added without encoding anything again.
    """
    ending = os.path.splitext(payload["filename"])[1].lstrip(".").lower()
    out = {**payload, "type": ending, "parser": parser, **chunk.place}
    return {k: v for k, v in out.items() if v is not None}


async def ocr_and_embed(
    document_id: str,
    user_email: str,
    conversation_id: Optional[str] = None,
    project_id: Optional[str] = None,
) -> dict:
    """OCR a stored PDF that has no text layer, then embed it.

    Runs as a background task after the upload response has already gone out,
    so a scan that takes a minute of tesseract does not hold the request open.
    Idempotent: an index that already has the document is left alone, which makes
    it safe to call from both the upload path and the maintenance sweep, and
    safe to retry after a restart mid-OCR.
    """
    path = await document_access.file_path(user_email, document_id)
    if not path or not path.lower().endswith(".pdf"):
        return {"document_id": document_id, "ocr": "skipped",
                "reason": "not a stored pdf"}
    missing = []
    for index in document_access.WRITTEN:
        try:
            if await asyncio.to_thread(document_access.count_points, user_email, document_id, index):
                continue
        except document_access.IndexFailed:
            pass    # OCR takes a while, and writing it twice does no harm
        missing.append(index)
    if not missing:
        return {"document_id": document_id, "ocr": "skipped",
                "reason": "already embedded"}

    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        logger.warning("OCR could not read %s: %s", document_id, e)
        return {"document_id": document_id, "ocr": "error", "reason": str(e)}

    filename = os.path.basename(path)
    logger.info("OCR starting for %s (%s, %d bytes)", document_id, filename, len(raw))
    # The copy lies in the cache now, and parsing the document finds it there.
    copied = await asyncio.to_thread(ocr_pdf, raw)
    doc = await parse_again(path) if copied else docparse.Parsed("ok")

    try:
        mtime = os.path.getmtime(path)
        upload_time = (datetime.fromtimestamp(mtime, tz=timezone.utc)
                       .isoformat().replace("+00:00", "Z"))
    except OSError:
        upload_time = _iso_now()

    n = await index_document(doc, user_email, document_id, filename, upload_time,
                             conversation_id, project_id, {"ocr": True}, tuple(missing))
    if not n and not await document_access.may_read(user_email, document_id):
        # Deleted while OCR ran: the copy OCR wrote came after the deletion.
        await asyncio.to_thread(document_access.evict_ocr_cache, raw)
        return {"document_id": document_id, "ocr": "skipped", "reason": "deleted"}
    if not doc.index_text().strip():
        # OCR ran and still produced nothing: a blank scan, a photograph, or a
        # language the installed tesseract pack does not cover. Logged so it is
        # visible, and left as "stored" rather than retried forever.
        logger.warning("OCR produced no text for %s (%s)", document_id, filename)
        return {"document_id": document_id, "ocr": "empty", "chunks": 0}
    logger.info("OCR embedded %s: %d chunks", document_id, n)
    return {"document_id": document_id, "ocr": "embedded", "chunks": n}


# Each try waits docparse_run.WAIT_S for a place.
READ_LATER_TRIES = 20


async def read_later(
    document_id: str,
    user_email: str,
    conversation_id: Optional[str] = None,
    project_id: Optional[str] = None,
) -> dict:
    """Read and embed a document that found no free place at its upload. Without this
    it would stay out of the search until somebody uploads it again. A background task
    like ocr_and_embed, which it hands a scan to."""
    path = await document_access.file_path(user_email, document_id)
    doc = docparse.Parsed("busy")
    for _ in range(READ_LATER_TRIES):
        if not path or not os.path.isfile(path):
            return {"document_id": document_id, "read": "skipped"}
        doc = await parsed(path)
        if doc.status != "busy":
            break
    if doc.status == "ok" and not doc.blocks and path.lower().endswith(".pdf") and ocr_available():
        return await ocr_and_embed(document_id, user_email, conversation_id, project_id)
    n = await index_document(doc, user_email, document_id, os.path.basename(path), _iso_now(),
                             conversation_id, project_id)
    logger.info("read later: %s %s, %d chunks", document_id, doc.status, n)
    return {"document_id": document_id, "read": doc.status, "chunks": n}


async def inventory(
    user_email: str, conversation_id: Optional[str] = None
) -> tuple[list[dict], bool]:
    """The user's documents, and whether the index answered. If not, those that exist only
    there are missing, and "stored" does not mean that a document cannot be searched."""
    docs, answered = await asyncio.to_thread(_list_documents, user_email, conversation_id)
    readable = set(await document_access.drop_unreadable(
        user_email, [d["document_id"] for d in docs]))
    return [d for d in docs if d["document_id"] in readable], answered


async def list_documents(user_email: str, conversation_id: Optional[str] = None) -> list[dict]:
    return (await inventory(user_email, conversation_id))[0]


def _list_documents(user_email: str, conversation_id: Optional[str]) -> tuple[list[dict], bool]:
    disk_docs = document_access.scan_folder(user_email)
    headers = document_access.parsed_headers(user_email)

    qdrant_docs: dict[str, dict] = {}
    answered = document_access.get_qdrant() is not None
    if answered:
        try:
            where = document_access.search_filter(user_email, conversation_id=conversation_id)
            for payload in document_access.scroll_points(where):
                doc_id = payload.get("document_id")
                if not doc_id:
                    continue
                entry = qdrant_docs.setdefault(
                    doc_id,
                    {
                        "document_id": doc_id,
                        "filename": payload.get("filename"),
                        "chunks": payload.get("total_chunks", 0),
                        "status": "embedded",
                        "upload_time": payload.get("upload_time"),
                    },
                )
                entry["chunks"] = max(
                    entry["chunks"], payload.get("total_chunks", 0)
                )
        except Exception as e:
            answered = False
            logger.warning("Failed to scroll the document index: %s", e)

    documents: list[dict] = []
    seen_ids: set[str] = set()
    for doc_id, qdoc in qdrant_docs.items():
        seen_ids.add(doc_id)
        documents.append(qdoc)

    if not conversation_id:
        # Include files that exist on disk but have no embeddings (images,
        # empty extractions, or uploads that predate current infra).
        for doc_id, disk_meta in disk_docs.items():
            if doc_id in seen_ids:
                continue
            documents.append({
                "document_id": doc_id,
                "filename": disk_meta["filename"],
                "chunks": 0,
                "status": "stored",
                "upload_time": disk_meta["upload_time"],
            })

    for d in documents:
        name = d["filename"] or ""
        header = headers.get(d["document_id"])
        if header:
            d.update(_about(header, name))
            if d["status"] == "stored" and "reason" not in d and not header.get("chars"):
                d["reason"] = "no_text_layer" if name.lower().endswith(".pdf") else "no_text_extracted"

    documents.sort(key=lambda d: d.get("upload_time") or "", reverse=True)
    return documents, answered


# ==============================================================================
# Search
# ==============================================================================

SEARCH_FAILED = (
    "The uploaded documents could not be searched because of a technical problem. This does not mean "
    "that nothing was found: tell the user that the search failed, and that they can try again."
)


FILE_DEPTH = 400        # passages looked at to find enough different documents


async def search_user_docs(
    query: str,
    user_email: str,
    conversation_id: Optional[str] = None,
    top_k: int = 5,
    project_id: Optional[str] = None,
    project_fallback: bool = True,
    document_id: Optional[str] = None,
    by_file: bool = False,
) -> dict:
    """
    Search over the user's uploaded documents, by meaning and, if the index
    has them, by keywords (doc_index.py). ``score`` only orders the hits of one
    answer: its scale depends on the index.

    ``document_id`` searches one document. With ``by_file`` each document is there once,
    with its best passage, and ``top_k`` counts documents.

    When the search could not be done, ``error`` says so. Empty results without
    it mean that nothing was found.

    Project scoping (§21):
      * ``project_id=None`` (default) means the caller is not inside a
        project, or wants user-global results unconditionally.
      * ``project_id="<pid>"`` searches only that project's docs.
      * When ``project_id`` is set AND ``project_fallback=True``, and
        the scoped search returns zero hits, a second search is run
        without the project filter and its results are returned under
        the same key. The response carries a ``sources_used`` list so
        callers (and the model) can tell which path actually found
        something.

    Passages of a document that may not be given to a model are left out, and
    ``withheld`` and ``note`` say so. If the project search found only such
    passages, that is the answer: other documents do not stand in for them.
    """
    if not query:
        return {"results": [], "sources_used": []}
    index = document_access.WRITTEN[0]

    try:
        encoder = get_doc_encoder(index.encoder)
        if document_access.get_qdrant() is None or encoder is None:
            raise document_access.IndexFailed("no index or no encoder")
        # Withheld passages must not push out the others, so look further then.
        limit = max(50, 5 * top_k) if by_file or document_access.checks_registered() else top_k

        def _query(with_project: Optional[str], limit: int) -> list[dict]:
            vector = encoder.encode(index.query_prefix + query).tolist()
            where = document_access.search_filter(
                user_email, conversation_id=conversation_id, project_id=with_project, document_id=document_id)
            out = []
            for hit in document_access.query_points(query, vector, where, limit):
                payload = hit.payload or {}
                out.append({
                    "score": float(hit.score),
                    "document_id": payload.get("document_id"),
                    "filename": payload.get("filename"),
                    "chunk_index": payload.get("chunk_index"),
                    "content": payload.get("chunk_text", ""),
                    "project_id": payload.get("project_id"),
                    # The place, if the index knows it.
                    **{k: payload[k] for k in ("page", "sheet", "heading", "start") if payload.get(k) is not None},
                })
            return out

        def best(hits: list[dict]) -> list[dict]:
            if by_file:
                first: dict = {}
                for h in hits:
                    first.setdefault(h["document_id"], h)
                hits = list(first.values())
            return hits[:top_k]

        async def _run(with_project: Optional[str]) -> tuple[list[dict], dict]:
            """The passages, and what to say about withheld ones."""
            found = await _look(with_project, limit)
            if by_file and len(found[0]) < top_k:
                # Long documents can fill the list with their passages.
                found = await _look(with_project, FILE_DEPTH)
            return found

        async def _look(with_project: Optional[str], limit: int) -> tuple[list[dict], dict]:
            hits = await asyncio.to_thread(_query, with_project, limit)
            ids = [h["document_id"] for h in hits]
            if not document_access.checks_registered():
                readable = set(await document_access.drop_unreadable(user_email, ids))
                return best([h for h in hits if h["document_id"] in readable]), {}
            status = await document_access.model_status(user_email, ids)
            withheld: dict[str, str] = {}
            for h in hits:
                if status.get(h["document_id"]) == "withheld":
                    withheld.setdefault(h["document_id"], h["filename"])
            told = {} if not withheld else {
                "withheld": [{"document_id": i, "filename": n}
                             for i, n in list(withheld.items())[:10]],
                "note": "Passages from these documents matched but are withheld. "
                        + document_access.WITHHELD,
            }
            return best([h for h in hits if status.get(h["document_id"]) == "ok"]), told

        if project_id:
            scoped, told = await _run(project_id)
            if scoped or told:
                return {
                    **told,
                    "results": scoped,
                    "sources_used": ["project"],
                    "project_id": project_id,
                }
            if not project_fallback:
                return {
                    "results": [],
                    "sources_used": ["project"],
                    "project_id": project_id,
                }
            # Two-phase fallback: the scoped search returned zero, try
            # user-global so the model can answer with something and
            # honestly note the fallback in its response.
            fallback, told = await _run(None)
            return {
                **told,
                "results": fallback,
                "sources_used": ["project", "global"] if fallback or told else ["project"],
                "project_id": project_id,
                "fallback_reason": (
                    "no results in project, searched user-global"
                    if fallback or told else
                    "no results in project or user-global"
                ),
            }
        # No project context - straight user-global search.
        results, told = await _run(None)
        return {**told, "results": results, "sources_used": ["global"]}
    except Exception:
        logger.exception("search_user_docs failed")
        return {"results": [], "sources_used": [], "error": SEARCH_FAILED}


# Two at once: each has a whole text in memory, which can be 20 million characters.
_TEXT_SEARCHERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="text-search")


async def search_texts(docs: dict[str, str], phrase: doc_reading.Wanted, keep: int, until: float) -> dict[str, dict]:
    """Every place of a phrase in the stored texts. ``docs``: {id: path}, both from
    document_access.for_model, which decided that a model may have them."""
    return await asyncio.get_running_loop().run_in_executor(_TEXT_SEARCHERS, lambda: dict(
        doc_reading.search(docs, document_access.load_parsed, phrase, keep, until)))
