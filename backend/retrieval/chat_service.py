"""
Streaming chat completions for /api/chat/completions.

This module wraps vLLM's OpenAI-compatible streaming API and produces the
Server-Sent Events that the Munin frontend expects. It handles:

* Persona system prompt injection and sampling parameter propagation.
* Optional RAG retrieval across configured sources (executed in parallel).
* vLLM SSE parsing for `delta.content`, `delta.reasoning_content`, and
  `delta.tool_calls` (the qwen3 reasoning parser / qwen3_coder tool parser).
* Mid-stream tool execution via the existing MCP executor. Tool calls from
  a single assistant turn are executed in parallel via `asyncio.gather`.
* Persistence of the final assistant message (content, thinking, tool calls,
  rag_context) via `chat_store`.
* Auto-generation of a conversation title after the first assistant response.

SSE payloads are yielded as `{"event": name, "data": json}` dicts compatible
with `sse_starlette.EventSourceResponse`.
"""

from __future__ import annotations

import asyncio
import sys
import contextlib
import contextvars
import json
import logging
import mimetypes
import os
import re
import time
import uuid
from dataclasses import replace
from datetime import datetime
from typing import Any, AsyncIterator, Optional

import action_store
import chat_store
import chat_context
import personas as persona_module
import router as router_module
import user_profile_store
import project_store
import memory_store
import artifact_store
import plan_store
import tool_traits
import stream_registry
import capabilities as capabilities_module
import vision
import doc_outline
import outside_text
import own_model
import user_blocks
import site_config
from database import VLLM_MODEL_NAME, reasoning_effort_fields, thinking_budget_fields
import database
from vllm_client import vllm_post_json, vllm_post_stream, VLLMRequestError, _merge, user_error_message
import llm_roles
from llm_roles import current_turn_model
from usage_tracker import (
    current_model_tally,
    current_model_usage,
    current_usage_aggregator,
    primary_model,
    record_usage,
    aggregate_totals,
)
from metrics import observe_citation_claims, observe_citecheck, observe_claimed_action, observe_phantom_urls, observe_turn
from tool_result import lean_result, truncate_tool_result
from answer_tags import AnswerTagStreamFilter, clean_reply, cut_loop, has_repeats, strip_answer_tags, tail_is_looping
import turn_results
import citecheck
import claim_audit
import source_ledger
import packs
import skills
import handoff_hints
from mcp import action_gate
from mcp.schemas import MCP_TOOLS, CORE_TOOLS, MODEL_NOTES
from mcp.executor import execute_mcp_tool, partition_by_concurrency_safety
import hooks as hooks_module
from mcp.tools import clarification as clarification_tool
from mcp.context import (
    ActionScope,
    current_action_scope,
    current_user_email,
    current_conversation_id,
    current_project_id,
    current_query_tags,
    current_search_urls,
    current_sse_emitter,
    current_persona,
    current_unlocked_tools,
)

logger = logging.getLogger(__name__)



# A3 (persona -> router migration): up-front per-turn router. When true, each
# turn's PROFILE (chat|research|code) is chosen from the query (router.py),
# biased by the pinned persona; the system prompt is composed as
# base[pin] + fragment[routed], with sampling + tools from the routed profile.
# When false, routed == pin, so compose(pin,pin) == the persona's own prompt.
# On by default since 2026-10: it is what production runs (soaked since
# 2026-07) and what every published number measured.
ROUTER_ENABLED = os.getenv("ROUTER_ENABLED", "true").strip().lower() in (
    "1", "true", "yes",
)

_router_index_cache = None


def _bge_embed(queries: list):
    """Embed query strings with the BGE general-text encoder (L2-normalised),
    the same model the router's labelled set is embedded with."""
    from database import get_bge
    import numpy as np
    return np.asarray(get_bge().encode(queries, normalize_embeddings=True))


def _get_router_index():
    """Lazy singleton: embed the committed labelled example set once."""
    global _router_index_cache
    if _router_index_cache is None:
        import router as router_module
        _router_index_cache = router_module.RouterIndex.from_file(_bge_embed)
    return _router_index_cache


# --- SSE helpers --------------------------------------------------------------

def _sse(event: str, payload: dict) -> dict:
    return {"event": event, "data": json.dumps(payload)}


# --- Multimodal content resolution (§5) --------------------------------------

def content_text(content: Any) -> str:
    """Flatten a user message's ``content`` to plain text.

    A string passes through untouched. An OpenAI-style block list contributes
    only its ``text`` blocks, joined on newlines and stripped; image blocks and
    unresolved document blocks contribute nothing. Anything else yields "".

    Two callers pass deliberately different inputs and the difference matters:

      * the RAW content, before ``_resolve_user_content_images``, is the text
        the user actually TYPED. That is what the router routes on and what
        names the conversation.
      * the RESOLVED content is the typed text PLUS any attached document's
        inlined body. That is what lands in ``messages.content``, which is
        FTS5-indexed and must stay a flat string.

    Handing the resolved form to the router or the auto-titler would mean
    routing on, and building a title prompt out of, tens of thousands of
    characters of somebody's PDF (chat b0909633: 32,029). ``generate_title``
    interpolates its first argument with no truncation, so that reaches for
    the context window.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block.get("text", "") for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ).strip()
    return ""


def replace_typed_text(content: Any, new_text: str) -> Any:
    """Return ``content`` with the user's typed text replaced by ``new_text``.

    The inverse of what ``content_text`` reads. On a plain string that is just
    the new string. On a block list only the FIRST text block is rewritten,
    every other block is preserved in order, and any further text blocks are
    dropped because ``content_text`` already folded them into the value the
    caller computed ``new_text`` from.

    This exists for the slash-command strip. Replacing the whole content with
    the stripped string (what the code did while the list case was
    unreachable) would throw away the attachments: ``/research compare these``
    with a pasted figure would silently lose the figure.
    """
    if not isinstance(content, list):
        return new_text
    out: list = []
    replaced = False
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            if replaced:
                continue          # already folded into the first text block
            replaced = True
            if new_text:
                out.append({**block, "text": new_text})
            continue
        out.append(block)
    if not replaced and new_text:
        out.insert(0, vision.text_block(new_text))
    return out


# Cap on the extracted text of an attached document inlined into a single
# user turn. ~12K tokens - large enough for a CV, a paper, or a long email
# thread, bounded so a 200-page PDF can't blow the context window on its own.
# Oversized docs are truncated with a note; the model can call search_user_docs
# for the rest.
MAX_DOC_INLINE_CHARS = 50_000

# Tools that run code in the sandbox. Which tools list files in their result is
# in tool_traits.py, since an extension's tool can do that too.
SANDBOX_ARTIFACT_TOOLS = ("run_python", "edit_python", "compute", "compile_latex")

# Over-tooling backstop: hard ceiling on the CUMULATIVE tool calls in one user
# message's agentic loop. Prompt-level bounds (persona depth / follow-up
# guidance) proved insufficient - the harness eval (2026-07-09) showed 28-32-call
# tails persisted regardless of depth-default or a prose follow-up cap. This cap
# routes into the existing wrap-up synthesis (answer with what you have); a user
# can Continue for a fresh budget.
# Calibration (deep-default research, 40-answer Track B arm 2026-07-09): total
# tool_calls/answer median 13.5, p90 40, max 43 - a heavy tail. Default 30
# targets the clearly-excessive 30-52 tail (trips ~18% of answers) while leaving
# typical research (<=29 calls) intact; 24 would have clipped 30%. This is a
# SAFETY ceiling, not a tuned efficiency knob - the optimal needs a
# quality-vs-calls sweep. Env-overridable via CHAT_MAX_TOOL_CALLS.
MAX_TOOL_CALLS_PER_MESSAGE = int(os.getenv("CHAT_MAX_TOOL_CALLS", "30"))

# The save round (LABKIT-016-PLAN.md): when a turn that used the sandbox ends
# on the turn budget, the repeat guard or the call cap, it gets one more round
# with only these tools before the tools-off wrap-up, so it can still write
# the file it was asked for. 27 lab runs had their numbers and no results.json
# because the wrap-up cannot run code.
SAVE_ROUND_TOOLS = frozenset({"run_python", "edit_python"})
SAVE_ROUND_MESSAGE = (
    "This is your last tool call. Do not run more checks. If the task asks "
    "for a file (for example results.json), write it now with run_python "
    "from the values you already have; then give your answer."
)
# Added to the tools-off wrap-up of a turn that ran code: a turn that runs
# out must still state its numbers (LABKIT-017-PLAN.md; one LABKIT-016 run
# ended "Let me write the results file." with none).
WRAP_UP_VALUES_LINE = (
    " Give the final values you found, each number with its unit; if the "
    "task asked for a file you did not write, put those values in a JSON "
    "block."
)
# The named-file nudge (LABKIT-018-PLAN.md, change 3): a sandbox turn that
# ends normally although the latest user message asked to save a named file
# that no tool of this turn wrote gets one save round with this message. The
# answer already written is kept (see stream_chat_completion).
NAMED_FILE_MESSAGE = (
    "You were asked to save '{name}'; it was not written. Write it now from "
    "the values you have, then answer."
)
_FILE_EXT = (r"json|csv|tsv|txt|dat|xlsx|xls|png|svg|pdf|jpe?g|tiff?|md|html|tex|npy|npz"
             r"|h5|hdf5|xml|ya?ml|parquet|pkl|zip|py")
_FILE_NAME = rf"['\"`]?((?:[\w\-]+/)*[\w\-]+(?:\.[\w\-]+)*\.(?:{_FILE_EXT}))\b"
# A verb asking for a file (not "saved", "written": those describe a file),
# then the name right after it, or after "as", "to", "into", "in", "named" or
# "called" in the same sentence ("save your final numbers with Python as
# 'results.json'"). A name after "of" or "from" is a source, not a target.
_NAMED_FILE_REQUEST = re.compile(
    r"(?i)(?<!\w)(?P<neg>(?:don'?t|do\s+not|never|no\s+need\s+to|without)\s+)?"
    r"(?:save|saving|write|writing|export|exporting|store|storing|dump|output)\s+"
    rf"(?:(?:the\s+|a\s+)?{_FILE_NAME}"
    rf"|[^.\n?!;]{{0,80}}?\b(?:as|to|into|in|named|called)\s+(?:a\s+|the\s+)?(?:file\s+)?{_FILE_NAME})")


def requested_file_names(text: str, exclude: Optional[set] = None) -> list[str]:
    """Base names of the files `text` asks to have saved, written or exported,
    in order; names in `exclude` (the attached inputs) are left out."""
    if not isinstance(text, str):
        return []
    skip = {n.lower() for n in exclude or ()}
    out: list[str] = []
    for m in _NAMED_FILE_REQUEST.finditer(text):
        if m.group("neg"):
            continue
        name = (m.group(2) or m.group(3) or "").rsplit("/", 1)[-1]
        if name and name.lower() not in skip and name not in out:
            out.append(name)
    return out


def _turn_file_names(tool_calls: list[dict]) -> set[str]:
    """Lower-case base names of the files this turn's tools wrote."""
    names = set()
    for tc in tool_calls:
        res = tc.get("result")
        if not isinstance(res, dict):
            continue
        for a in res.get("artifacts") or []:
            if isinstance(a, dict) and isinstance(a.get("filename"), str):
                names.add(a["filename"].rsplit("/", 1)[-1].lower())
        if tc.get("name") in ("create_artifact",) and isinstance(res.get("title"), str):
            names.add(res["title"].rsplit("/", 1)[-1].lower())
    return names


def unsaved_named_file(user_text: str, tool_calls: list[dict],
                       inputs: Optional[set] = None) -> Optional[str]:
    """The first file the latest user message asked for that this turn did
    not write, when the turn used the sandbox; else None."""
    if not any(tc.get("name") in SAVE_ROUND_TOOLS for tc in tool_calls):
        return None
    written = _turn_file_names(tool_calls)
    for name in requested_file_names(user_text, inputs):
        if name.lower() not in written:
            return name
    return None


def _attached_names(content: Any) -> set[str]:
    """File names attached to a user message (documents and data files)."""
    out = set()
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and isinstance(b.get("filename"), str):
                out.add(b["filename"].rsplit("/", 1)[-1])
    return out


ROUNDS_LEFT_NOTE = (
    "\n\n[2 tool rounds left in this turn: finish up. If the task asks for "
    "a file (for example results.json), write it now.]"
)


def _human_size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} bytes"


# Text exports whose first lines are shown in the data-file note, so the first
# code cell need not be "print the head" (94.5% of lab runs started with one).
_PREVIEW_EXT = {".csv", ".tsv", ".txt", ".dat", ".asc", ".list", ".xy", ".prn", ""}
PREVIEW_MAX_CHARS = 1500
PREVIEW_LINES = 8


# A data row starts with a number (header, comment and blank lines do not).
_DATA_ROW = re.compile(rb"(?m)^[ \t]*[-+]?\.?\d")


def _text_preview(path: str, filename: str) -> str:
    """The first lines of a delimited text file, or all of it when it fits in
    PREVIEW_MAX_CHARS, with its line and data-row counts, for the data-file
    note; '' for binary or other files. The note says how many data rows it
    shows out of how many: models copied the 8 rows shown and invented the
    rest (LABKIT-018-PLAN.md, change 2)."""
    ext = os.path.splitext(filename or path)[1].lower()
    if ext not in _PREVIEW_EXT:
        return ""
    try:
        with open(path, "rb") as f:
            head = f.read(65536)
            n_lines = head.count(b"\n")
            last_nl = head.rfind(b"\n")
            n_rows = len(_DATA_ROW.findall(head, 0, last_nl + 1)) if last_nl >= 0 else 0
            carry = head[last_nl + 1:]
            whole = len(head) < 65536
            while chunk := f.read(1 << 20):
                whole = False
                n_lines += chunk.count(b"\n")
                buf = carry + chunk
                cut = buf.rfind(b"\n")
                n_rows += len(_DATA_ROW.findall(buf, 0, cut + 1)) if cut >= 0 else 0
                carry = buf[cut + 1:] if cut >= 0 else buf
            if carry.strip():
                n_lines += 1   # a last line without a newline
                n_rows += 1 if _DATA_ROW.match(carry) else 0
    except OSError:
        return ""
    if not head or b"\0" in head:
        return ""
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError:
        text = head.decode("latin-1")
    all_lines = text.splitlines()
    if whole and len(text) <= PREVIEW_MAX_CHARS and all(len(ln) <= 300 for ln in all_lines):
        rows = f", {n_rows} data rows" if n_rows else ""
        return f" It has {n_lines} lines{rows}, shown whole:\n```\n{text.rstrip()}\n```\n"
    shown = "\n".join(ln[:300] for ln in all_lines[:PREVIEW_LINES])[:PREVIEW_MAX_CHARS]
    k = len(shown.splitlines())
    if n_rows:
        r = len(_DATA_ROW.findall(shown.encode("utf-8", "replace")))
        what = f"the first {k} lines (the first {r} of {n_rows} data rows)"
    else:
        what = f"the first {k}"
    return f" It has {n_lines} lines; {what}:\n" + outside_text.mark(f"```\n{shown}\n```") + "\n"


def _data_file_block(filename: str, size: int, sandbox_note: str, preview: str) -> dict:
    return vision.text_block(
        f"[Attached data file: {filename} ({_human_size(size)}). Its "
        f"contents are not shown here; read it with run_python. "
        f"{sandbox_note}{preview}]"
    )


def _inline_cap_tokens() -> int:
    """Token cap for a document pasted into the prompt: half the turn-start
    budget (about 15K tokens), so the turn's tool results still fit. Before
    2026-11-21 the cap was 50,000 characters, which a numeric text export
    (about a token per character) overshot (LABKIT-016-PLAN.md)."""
    return max(2000, chat_context.turn_start_budget() // 2)


async def _attach_to_sandbox(path: Optional[str], conversation_id: str, ephemeral: bool,
                             doc_id: str, filename: str) -> str:
    """Copy an attached file into the conversation's sandbox inputs and say
    where code finds it. ``path`` is from document_access.for_model: what code
    prints reaches the model. Never fails the turn: a problem becomes a note."""
    if ephemeral or not conversation_id or not path:
        return ""
    from mcp.tools import sandbox as sandbox_tool

    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return "It could not be copied to the code sandbox."
    res = await sandbox_tool.put_input(conversation_id, os.path.basename(path), data,
                                       document_id=doc_id)
    if res.get("error"):
        logger.warning("attaching %s to sandbox failed: %s", doc_id, res["error"])
        return f"It could not be copied to the code sandbox ({res['error']})."
    paths = res.get("paths") or []
    sandbox_tool.remember_input(conversation_id, filename or os.path.basename(path), data, paths)
    import labkit_hints
    reader = labkit_hints.upload_hint(filename or os.path.basename(path), data, paths)
    reader = f" {reader}" if reader else ""
    if len(paths) == 1:
        return f"Code can read it at {paths[0]!r} (read-only).{reader}"
    shown = ", ".join(repr(p) for p in paths[:20])
    more = f" and {len(paths) - 20} more" if len(paths) > 20 else ""
    return f"It was unpacked for code under inputs/ (read-only): {shown}{more}.{reader}"


def _withheld_block(filename: str) -> dict:
    """In place of an attachment that may not be given to a model."""
    import document_access
    return vision.text_block(f"[Attached file: {filename}. {document_access.WITHHELD}]")


async def _document_image_block(user_email: str, path: str, doc_id: str, filename: str,
                                sandbox_note: str, *, over_cap: bool) -> dict:
    """The content block for an image attached as a document: the image
    itself, or a note that says plainly why it is not shown and how to get
    at it, so the model never answers as if it had seen it."""
    code = f" {sandbox_note}" if sandbox_note else ""
    if over_cap:
        return vision.text_block(
            f"[Attached image: {filename} (document_id {doc_id}). Not shown yet: at most "
            f"{vision.MAX_IMAGES_PER_TURN} images are shown per turn. Call "
            f"view_attachment(document_id=\"{doc_id}\") to see it before saying anything "
            f"about its content.{code}]")
    if not vision.model_sees_images():
        return vision.text_block(
            f"[Attached image: {filename}. {vision.NO_VISION_NOTE}{code}]")
    try:
        image_bytes, subtype = vision.read_user_document_image(path)
    except vision.VisionError as exc:
        return vision.text_block(
            f"[Attached image: {filename} - it could not be shown ({exc}). Do not describe "
            f"its content; ask the user for a smaller copy or the text.{code}]")
    return vision.image_url_block(vision._build_data_url(image_bytes, subtype))


async def _resolve_user_content_images(
    content: Any,
    user_email: str,
    conversation_id: str,
    ephemeral: bool,
) -> tuple[Any, list[dict]]:
    """
    Walk an OpenAI-style multimodal user content list, turn every
    ``image_url`` block into a concrete ``data:image/...;base64,...``
    URL, and (for persistent chats) funnel inline images to the
    documents store so they can be re-viewed later.

    Returns ``(resolved_content, attachments_metadata)``. If the input is
    a plain string, both return values are passed through untouched so
    text-only turns cost nothing extra.

    Accepts three image_url shapes:
      * ``data:image/...;base64,<payload>`` - inline bytes
      * ``document:<doc_id>`` - reference to an already-uploaded doc
      * ``http://sandbox:8090/artifacts/<cid>/<aid>`` - passthrough for
        tests that want to reference a sandbox artifact directly (rare)

    On any validation failure, raises ``vision.VisionError`` so the
    caller can surface it as an ``error`` SSE event.
    """
    if not isinstance(content, list):
        return content, []

    import document_access  # lazy to avoid any startup ordering snags
    import document_store

    # All attached documents in one question. One that is withheld has no path
    # here, so nothing below can read it.
    def _url(block: dict) -> str:
        return (block.get("image_url") or {}).get("url") or ""

    documents = await document_access.for_model(user_email, [
        (b.get("document_id") or "") if b.get("type") == "document"
        else _url(b).removeprefix("document:")
        for b in content if isinstance(b, dict)
        and (b.get("type") == "document"
             or b.get("type") == "image_url" and _url(b).startswith("document:"))])
    missing = document_access.ForModel("missing")

    resolved_blocks: list[dict] = []
    attachments: list[dict] = []
    image_count = 0
    # What the user typed decides whether a long attachment is outlined or
    # inlined (Phase 2.3, doc_outline.py).
    typed = content_text(content)

    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            resolved_blocks.append(vision.text_block(block.get("text") or ""))
            continue
        if btype == "document":
            # A reference to an already-uploaded document. A data file, a
            # spreadsheet too, is only described (below). Of a text
            # (.pdf/.txt/.md/.docx/.eml) inline its extracted text so the model
            # can act on the file the user attached (translate/summarise/...).
            # Unlike images this is NOT count-capped; a huge doc is truncated
            # to MAX_DOC_INLINE_CHARS instead. The injected text block flows
            # into resolved_content -> the vLLM message and into persisted_text
            # so a reload keeps the doc in context.
            doc_id = block.get("document_id") or ""
            filename = block.get("filename") or doc_id
            # Every attached file is also handed to the code sandbox as a
            # read-only input, so code can parse it (instrument exports,
            # spreadsheets, zipped NMR experiments, or a .txt export).
            doc = documents.get(doc_id, missing)
            if doc.status == "withheld":
                resolved_blocks.append(_withheld_block(filename))
                attachments.append({
                    "document_id": doc_id,
                    "filename": filename,
                    "content_type": block.get("content_type") or "application/octet-stream",
                    "source": "document",
                })
                continue
            stored_path = doc.path
            sandbox_note = await _attach_to_sandbox(
                stored_path, conversation_id, ephemeral, doc_id, filename
            )
            if (stored_path and os.path.splitext(stored_path)[1].lower()
                    in document_store.SUPPORTED_IMAGE_EXT):
                # A photo or screenshot picked with the attach menu arrives as
                # a document, not an image_url (review W50, uf-r2026W50_8): it
                # went down the text path, the model got "no extractable text"
                # and no pixels, and the stored text/plain type hid it from
                # the view_attachment hint, so it described pages it never saw.
                # Show it as an image, like a pasted one.
                image_count += 1
                subtype = vision._normalise_subtype(
                    os.path.splitext(stored_path)[1].lstrip(".").lower())
                attachments.append({
                    "document_id": doc_id,
                    "filename": filename,
                    "content_type": f"image/{subtype}",
                    "source": "document",
                })
                resolved_blocks.append(await _document_image_block(
                    user_email, stored_path, doc_id, filename, sandbox_note,
                    over_cap=image_count > vision.MAX_IMAGES_PER_TURN))
                continue
            if stored_path and document_store.is_data_file(stored_path):
                # Data files are never inlined: they can be large or binary,
                # and the model must read them with code, not by eye.
                size = os.path.getsize(stored_path)
                resolved_blocks.append(_data_file_block(
                    filename, size, sandbox_note + await document_store.hidden_note(stored_path),
                    _text_preview(stored_path, filename)))
                attachments.append({
                    "document_id": doc_id,
                    "filename": filename,
                    "content_type": block.get("content_type") or "application/octet-stream",
                    "source": "document",
                    "kind": "data",
                })
                continue
            read = await document_store.read_document(stored_path) if stored_path else None
            if read is None:
                raise vision.VisionError(f"document not found: {doc_id!r}")
            text, about = read
            # Plain text only: a PDF or DOCX with a long table is a document to
            # read, and code could not parse it any better.
            if (sandbox_note and stored_path.lower().endswith((".txt", ".md"))
                    and document_store.looks_like_numeric_table(text)):
                # A table of numbers saved as .txt: an instrument export, not
                # prose. Same path as a data file (LABKIT-016-PLAN.md).
                size = os.path.getsize(stored_path)
                resolved_blocks.append(_data_file_block(
                    filename, size, sandbox_note, _text_preview(stored_path, filename)))
                attachments.append({
                    "document_id": doc_id,
                    "filename": filename,
                    "content_type": block.get("content_type") or "text/plain",
                    "source": "document",
                    "kind": "data",
                })
                continue
            if sandbox_note:
                filename_note = f"{filename}. {sandbox_note}"
            else:
                filename_note = filename
            if about and text.strip():
                filename_note += f". {about}"
            n_tok = chat_context.approx_tokens(text) if text.strip() else 0
            limit = doc_outline.outline_threshold()
            if (text.strip() and limit and n_tok > limit and not ephemeral
                    and not doc_outline.whole_document_request(typed)):
                # Long and not needed whole: beginning + outline; the model
                # reads the rest with source / search_user_docs.
                resolved_blocks.append(vision.text_block(doc_outline.outline_block(
                    filename_note, doc_id, text, n_tok, bool(sandbox_note))))
                logger.info("doc_outline doc=%s tokens=%d", doc_id, n_tok)
            elif text.strip():
                cap, cut = _inline_cap_tokens(), ""
                if len(text) > MAX_DOC_INLINE_CHARS or n_tok > cap:
                    keep = min(MAX_DOC_INLINE_CHARS,
                               int(len(text) * min(1.0, cap / max(1, n_tok))))
                    where = "; the whole file is in the code sandbox (see above)" if sandbox_note else ""
                    where += (f'; source(refs=[{{"document_id": "{doc_id}", "start": {keep}}}], mode="text") '
                              "reads on; search_user_docs finds passages")
                    text = text[:keep]
                    cut = f"\n\n[document truncated to fit the context window{where}]"
                resolved_blocks.append(
                    vision.text_block(f"[Attached document: {filename_note}]\n\n{outside_text.mark(text)}{cut}")
                )
            else:
                # File exists but has no text to show (a scan, a damaged or
                # locked file). Say why, so the model doesn't proceed as if it
                # had read the file.
                resolved_blocks.append(
                    vision.text_block(
                        f"[Attached document: {filename_note} - {about}]"
                    )
                )
            attachments.append(
                {
                    "document_id": doc_id,
                    "filename": filename,
                    "content_type": block.get("content_type") or "text/plain",
                    "source": "document",
                }
            )
            continue
        if btype != "image_url":
            continue

        image_count += 1
        if image_count > vision.MAX_IMAGES_PER_TURN:
            raise vision.VisionError(
                f"at most {vision.MAX_IMAGES_PER_TURN} image attachments per turn"
            )

        url = _url(block)
        data_url: Optional[str] = None
        attachment_meta: Optional[dict] = None

        if url.startswith("data:image/"):
            image_bytes, subtype = vision.parse_inline_data_url(url)
            if not ephemeral:
                # Funnel to the documents store so the user can reference
                # this attachment later. We upload synchronously (image
                # uploads skip embedding and finish in <100 ms). Naming:
                # use the message index + subtype as the filename so
                # multiple pastes in one turn don't collide.
                filename = f"pasted-{uuid.uuid4().hex[:8]}.{subtype}"
                try:
                    doc = await document_store.upload_document(
                        filename=filename,
                        file_bytes=image_bytes,
                        user_email=user_email,
                        conversation_id=conversation_id,
                    )
                    attachment_meta = {
                        "document_id": doc.get("document_id"),
                        "filename": doc.get("filename"),
                        "content_type": f"image/{subtype}",
                        "source": "inline",
                    }
                except Exception as exc:
                    # Funnel failure should not block the turn. The
                    # image still reaches the model via data URL; it
                    # just won't be persistently referenceable.
                    logger.warning("inline image funnel failed: %s", exc)
            data_url = url  # already a valid data URL
            new_id = (attachment_meta or {}).get("document_id")
            if new_id and (document_access.checks_registered() or not vision.model_sees_images()):
                # Stored, so it is a document now and the checks are asked.
                documents.update(await document_access.for_model(user_email, [new_id]))
                if document_access.checks_registered() and documents[new_id].status != "ok":
                    resolved_blocks.append(_withheld_block(attachment_meta["filename"]))
                    attachments.append(attachment_meta)
                    continue

        elif url.startswith("document:"):
            doc_id = url[len("document:"):]
            doc = documents.get(doc_id, missing)
            if doc.status == "withheld":
                subtype = vision._normalise_subtype(
                    os.path.splitext(doc.filename)[1].lstrip(".").lower())
                resolved_blocks.append(_withheld_block(doc.filename))
                attachments.append({
                    "document_id": doc_id,
                    "filename": doc.filename,
                    "content_type": f"image/{subtype}",
                    "source": "document",
                })
                continue
            path = doc.path
            if not path:
                raise vision.VisionError(
                    f"document not found: {doc_id!r}"
                )
            image_bytes, subtype = vision.read_user_document_image(path)
            data_url = vision._build_data_url(image_bytes, subtype)
            attachment_meta = {
                "document_id": doc_id,
                "filename": os.path.basename(path),
                "content_type": f"image/{subtype}",
                "source": "document",
            }

        else:
            raise vision.VisionError(
                f"unsupported image_url scheme: {url[:32]!r}"
            )

        if data_url and not vision.model_sees_images():
            # A text-only backbone answers an image with a 400 that fails the
            # whole turn. Say so instead, and give the image to code.
            name = (attachment_meta or {}).get("filename") or "image"
            note = ""
            if attachment_meta and attachment_meta.get("document_id"):
                note = await _attach_to_sandbox(
                    documents.get(attachment_meta["document_id"], missing).path, conversation_id, ephemeral,
                    attachment_meta["document_id"], name,
                )
            resolved_blocks.append(vision.text_block(
                f"[Attached image: {name}. {vision.NO_VISION_NOTE} {note}]".replace(" ]", "]")
            ))
        elif data_url:
            resolved_blocks.append(vision.image_url_block(data_url))
        if attachment_meta:
            attachments.append(attachment_meta)

    return resolved_blocks, attachments


def _error_sse(message: str) -> dict:
    return _sse("error", {"message": message})


# --- Per-model request fields (Phase 3.4) ------------------------------------

# Voice mode (docs/agent-track/VOICE-MODE-PLAN.md): a turn sent with
# `"voice": true` was spoken and its answer is read aloud. It gets this note in
# the system prompt; nothing else about the turn changes. Its reasoning effort
# is the configured one unless LLM_VOICE_REASONING_EFFORT names another (it
# must be a value the backbone's template takes: Qwen4 has xhigh/high/low and
# no "medium", and vLLM rejects anything else with a 400). Set per turn in
# stream_chat_completion.
VOICE_REASONING_EFFORT = os.getenv("LLM_VOICE_REASONING_EFFORT", "").strip()
VOICE_NOTE = (
    "## Voice conversation\n"
    "The user is speaking to you and will hear your answer read aloud, not see it. "
    "Answer in the language the user spoke. Be conversational and brief: a few short "
    "paragraphs at most, plain sentences, no tables, no code, no long lists, no "
    "formulas, and no URLs or DOIs read out. If the full answer needs any of those, "
    "give the gist aloud and offer to put the details in the chat."
)
_voice_turn: contextvars.ContextVar[bool] = contextvars.ContextVar("voice_turn", default=False)


def _turn_effort_fields() -> dict:
    """reasoning_effort_fields() for this turn: the voice override, if set, on a voice turn."""
    if _voice_turn.get() and VOICE_REASONING_EFFORT:
        return reasoning_effort_fields(effort=VOICE_REASONING_EFFORT)
    return reasoning_effort_fields()


def _orch_shape(*, thinking: bool, extra: Optional[dict] = None):
    """How a main-loop request is shaped for the model that serves it, or
    None when the turn runs on the default backbone (the bodies are then
    built exactly as before 3.4).

    A turn mapped to another orchestrator model gets that model's sampling,
    effort and budget field, and, if the call falls back, the default's: the
    shape is applied per profile inside vllm_client. ``thinking=False`` is for
    the forced helpers, which only repair format: on a mapped model they run
    with thinking off; on the default they send sampling only, as before.
    """
    tm = current_turn_model.get()
    if tm is None or not tm.mapped:
        return None
    persona = tm.persona or {}

    def shape(prof, body: dict) -> dict:
        out = {k: v for k, v in persona_module.sampling_params(
            persona, profile=prof.sampling).items() if k != "max_tokens"}
        if thinking:
            effort = prof.effort()
            if effort and _voice_turn.get() and VOICE_REASONING_EFFORT:
                effort = reasoning_effort_fields(effort=VOICE_REASONING_EFFORT)
            out = _merge(out, effort)
            out.update(prof.budget(body.get("max_tokens")))
        elif not prof.is_default:
            out = _merge(out, prof.thinking_off())
        if extra:
            out.update(extra)
        return out
    return shape


def _observe_first_token(seconds: float) -> None:
    """munin_llm_first_token_seconds for a main-loop call (every model)."""
    tm = current_turn_model.get()
    slug = tm.profile.slug if tm is not None else "default"
    with contextlib.suppress(Exception):
        from metrics import observe_first_token
        observe_first_token("orchestrator", slug, seconds)


def _count_midstream(acc) -> None:
    """A mapped orchestrator call that failed after it started answering:
    no fallback is possible (it would emit twice), so the turn errors and the
    failure is counted as ``midstream``."""
    tm = current_turn_model.get()
    if tm is None or not tm.mapped or tm.downgraded:
        return
    if not (acc.content_parts or acc.thinking_parts or acc.tool_calls):
        return
    tm.reason = "midstream"
    with contextlib.suppress(Exception):
        llm_roles.observe_fallback("orchestrator", tm.profile.slug, "midstream")


def _persona_max_tokens(sampling: dict) -> dict:
    """The one key of ``sampling`` that is the persona's, not the model's."""
    return {"max_tokens": sampling["max_tokens"]} if "max_tokens" in sampling else {}


# --- vLLM tool-call converters ------------------------------------------------

# Unlocked for the whole request when the conversation has a model-written
# artifact (see _build_full_system_prompt).
ARTIFACT_EDIT_TOOLS = frozenset({"read_artifact", "update_artifact", "list_artifacts"})


def _openai_tools_schema(persona: Optional[dict] = None) -> list[dict]:
    """
    Translate MCP_TOOLS into the OpenAI ``tools`` array vLLM expects.

    Deferred-tool model (P1 #7). Only ``CORE_TOOLS`` — plus the routed
    profile's SOFT ``resident_tools`` bias and whatever ``tool_search``
    has unlocked this request via ``current_unlocked_tools`` — are
    emitted. Every other tool stays reachable via ``tool_search``;
    nothing is walled off (the per-persona ``tool_allowlist`` hard
    boundary was retired in A4b).

    Keeping the schema at ~9 tools instead of 39 keeps prefill well
    clear of the ~40K-token hang cliff (see scripts/repro_vllm_hang.py,
    2026-04-28) and trims ~15K tokens off every turn's prompt.
    """
    resident = set(persona_module.resident_tools(persona)) if persona else set()
    unlocked = current_unlocked_tools.get() or set()
    visible = CORE_TOOLS | tool_traits.resident() | resident | unlocked
    # Phase 3.4e: with decides=model the main-loop model chooses delegation
    # itself and gets each agent tool's MODEL_NOTES. Fixed for the whole turn
    # (a fallback does not change it), so every call of the turn, and the
    # history budget sized at turn start, see the same schema.
    tm = current_turn_model.get()
    notes = MODEL_NOTES if tm is not None and tm.decides == "model" else {}

    tools: list[dict] = []
    for name, spec in MCP_TOOLS.items():  # registry order for stable output
        if name not in visible:
            continue
        params = spec.get("inputSchema", {"type": "object"})
        description = spec.get("description", "")
        if name in notes:
            description = f"{description}\n\n{notes[name]}"
        tools.append({
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": params,
            },
        })
    return tools



def _parse_arguments(raw: Any) -> dict:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return {"_raw": str(raw)}


# --- §14 prose-clarification fallback ----------------------------------------

# Phrases that strongly indicate the model wrote a clarification response as
# prose instead of calling the ``ask_clarification`` tool. qwen3-coder has a
# baked-in bias against using tools for conversational clarifications, so even
# with the strongest persona-level instructions it sometimes emits text that
# reads like a clarification card ("Could you clarify...", "What I understood:
# ...", bulleted question list). When that happens we detect it post-hoc and
# re-run the first turn with ``tool_choice`` forced to ``ask_clarification``.
_PROSE_CLARIFICATION_MARKERS = (
    "could you clarify",
    "could you tell me",
    "could you specify",
    "could you provide",
    "could you confirm",
    "let me clarify",
    "let me understand",
    "let me make sure",
    "what i understand",
    "what i understood",
    "i need to clarify",
    "i need more details",
    "i need to know",
    "i need to understand",
    "i need one more",
    "i just need one more",
    "which type of",
    "which kind of",
    "which variant",
    "please clarify",
    "please specify",
    "please tell me",
    "before i proceed",
    "before proceeding",
    "before diving in",
    "before writing",
    "before i write",
    "before i can",
    "one more detail",
    "one more question",
    "one last question",
    "one more thing",
    "to give you the most useful",
    "to provide the most useful",
    "to tailor",
)


# Sequential clarification marker: "Q4: ..." style numbered questions
# are what the model writes when it's mid-Q/A loop and has already
# written an ask_clarification card previously. Any response
# containing this pattern is almost certainly a prose clarification
# attempt the fallback should catch. We accept both "Q4:" and "**Q4:"
# bolded versions.
import re as _re

_NUMBERED_Q_RE = _re.compile(r"(?m)(?:^|\*\*)\s*Q\d+\s*[:.]")


def _count_bulleted_options(stripped: str) -> int:
    """
    Count lines starting with a markdown bullet marker. A response with
    2+ bulleted lines paired with a clarification marker is a strong
    signal the model wrote a multiple-choice card in prose.
    """
    count = 0
    for line in stripped.split("\n"):
        s = line.lstrip()
        if s.startswith(("- ", "* ", "• ")) or (s[:2].isdigit() and s[2:3] in (".", ")")):
            count += 1
    return count


def _looks_like_prose_clarification(content: str) -> bool:
    """
    Return True if ``content`` looks like the model wrote a clarification
    response as prose instead of calling ``ask_clarification``. Length-
    bounded so we don't false-positive on normal long answers that happen
    to include a follow-up question.

    Fires when any of the following holds:

    - ``markers >= 2`` — at least two distinct clarification phrases
      overlap in the same response (e.g. "could you clarify" +
      "to tailor").
    - ``markers >= 1 AND question_marks >= 2`` — one phrase + two or
      more questions lined up.
    - ``markers >= 1 AND bulleted_options >= 2`` — one phrase followed
      by a bullet list of two or more options. Catches sequential
      multi-turn clarifications like "I need one more detail: Q4: ... -
      option A - option B" where the model writes the next round of
      the Q/A loop as prose.
    - ``numbered_Q_markers >= 1 AND bulleted_options >= 2`` — "Q1:"
      / "Q2:" / ... patterns are almost always prose clarification on
      follow-up turns, even when no other marker phrase is present.
    """
    if not content:
        return False
    stripped = content.strip()
    if len(stripped) > 4000 or len(stripped) < 40:
        return False
    low = stripped.lower()
    marker_hits = sum(1 for m in _PROSE_CLARIFICATION_MARKERS if m in low)
    q_count = stripped.count("?")
    bullet_count = _count_bulleted_options(stripped)
    numbered_q_count = len(_NUMBERED_Q_RE.findall(stripped))

    if marker_hits >= 2:
        return True
    if marker_hits >= 1 and q_count >= 2:
        return True
    if marker_hits >= 1 and bullet_count >= 2:
        return True
    if numbered_q_count >= 1 and bullet_count >= 2:
        return True
    return False


# --- prose-only action promise detection -------------------------------------
#
# Regression for chat cbb006ff (2026-04-27) and the broader pattern surfaced
# by scripts/flakiness-suite.py latex_compile multi-turn variants: on follow-
# up turns ("change the colour theme", "make it 16:9"), qwen3 sometimes
# writes a short future-tense announcement of intent ("I'll update the
# Beamer presentation to use 16:9 format and compile it for you.") and then
# stops without emitting any tool call. The model's thinking trace in the
# original chat explicitly says "I need to call compile_latex" — so this is
# a tool-emission failure, not a reasoning failure. The recovery hook in
# the streaming loop calls `_force_required_tool_retry` whenever this
# heuristic fires and the streaming pass produced no tool calls.
#
# Pattern: a short response opening with future-tense self-reference
# ("I'll", "Let me", "I will", "I'm going to") followed by an action verb
# the model has tools for (compile, recompile, update, run, fix, create,
# write, generate, regenerate). Bounded length so we don't false-positive
# on legitimate long answers that happen to include "I'll explain..."
# alongside the actual answer.
_PROSE_ACTION_OPENERS = (
    "i'll ",
    "i will ",
    "let me ",
    "i'm going to ",
    "i am going to ",
    "i'll go ahead and ",
    "i'll now ",
    "now i'll ",
    "now let me ",
    "let me now ",
)

# Word-boundary match so an opener after a newline, a tag or punctuation
# counts, not only at the very start or after a space.
_PROSE_ACTION_OPENER_RE = _re.compile(
    r"(?<![\w'])(?:" + "|".join(_re.escape(o.strip()) for o in _PROSE_ACTION_OPENERS) + r")\b"
)
_LEADING_MARKUP_RE = _re.compile(r"^(?:[\s>#*_`~-]+|\d+[.)]\s+)+")

# Action verbs that imply a tool call should follow. Deliberately narrow:
# verbs like "explain", "describe", "show you", "walk through" are pure
# prose and must NOT trigger recovery.
_PROSE_ACTION_VERBS = (
    "compile",
    "recompile",
    "update",
    "regenerate",
    "rewrite",
    "rerun",
    "re-run",
    "run ",
    "execute",
    "fix ",
    "create ",
    "generate ",
    "write ",
    "build ",
    "rebuild",
    "modify ",
    "change ",
    "edit ",
    "save ",
    "search ",
    "look up",
    "fetch ",
    "download",
    "read the ",
    "load the ",
    "compute",
    "calculate",
    "plot ",
    "render",
)


def _looks_like_prose_action_promise(content: str) -> bool:
    """
    Return True if ``content`` looks like the model announced an action
    in future tense without actually calling a tool. Length-bounded so a
    long answer that happens to begin "I'll explain..." doesn't trip.

    Examples that fire (from observed failures):
        "I'll update the Beamer presentation to use 16:9 widescreen
         format by adding aspectratio=16 to the document class options,
         then recompile it."
        "I'll update the Beamer presentation to use 16:9 format and
         compile it for you."
        "Let me read the current LaTeX source file and update it."

    Examples that do NOT fire:
        "I'll explain how the Schrödinger equation governs..." (no
         action verb the model has tools for)
        "I've compiled the deck. [Download](...)" (completion tense, not
         future tense)
        Long multi-paragraph responses (length cap)
    """
    if not content:
        return False
    # Drop stray <answer> tags and collapse looped copies first (s3_bars
    # turn 7: "<answer>\nI'll remove KO2 ..." three times), then leading
    # markup (headings, quotes, bullets, emphasis) so the opener is seen.
    stripped = _LEADING_MARKUP_RE.sub("", strip_answer_tags(content).strip())
    # Length window. Lower bound rejects empty/near-empty content; upper
    # bound rejects long answers that legitimately discuss future work
    # alongside their main response.
    if len(stripped) > 600 or len(stripped) < 20:
        return False
    low = stripped.lower().replace("\u2019", "'")
    has_opener = bool(_PROSE_ACTION_OPENER_RE.search(low[:200]))
    if not has_opener:
        return False
    has_verb = any(v in low for v in _PROSE_ACTION_VERBS)
    if not has_verb:
        return False
    # Reject completion-tense ("I've compiled", "I have updated") even
    # when an action verb is present — those describe finished work,
    # not pending work.
    completion_markers = ("i've ", "i have ", "i've just ", "just compiled", "just updated")
    if any(m in low for m in completion_markers):
        return False
    return True


async def _force_clarification_retry(
    messages: list[dict],
    sampling: dict,
    persona: Optional[dict] = None,
    max_attempts: int = 3,
    history_end: Optional[int] = None,
) -> Optional[dict]:
    """
    Non-streaming vLLM call with ``tool_choice`` forced to
    ``ask_clarification``. Returns a finalised tool-call dict shaped like
    ``_StreamAccumulator.finalized_tool_calls()`` entries, or None if the
    retry failed to produce a parseable AND schema-valid call after
    ``max_attempts`` tries.

    This is the qwen3-coder escape hatch: when the model wrote a prose
    clarification in the first pass (detected by
    ``_looks_like_prose_clarification``), the direct verification shows the
    model will emit a perfectly structured tool call when forced. But the
    forced call sometimes comes back malformed (e.g. ``questions`` as an
    object instead of a list) due to sampling variance, so we retry with
    fresh samplings up to ``max_attempts`` times and run the same
    validation the chat_service intercept uses so we never bubble a bad
    payload up to the SSE event.
    """
    tools_payload = _openai_tools_schema(persona)
    fitted = _fit_prompt_for_call(
        messages, chat_context.tools_schema_tokens(tools_payload),
        history_end=history_end, purpose="forced_clarification",
    )
    if fitted is None:
        return None
    messages = fitted
    for attempt in range(max_attempts):
        body: dict[str, Any] = {
            "model": VLLM_MODEL_NAME,
            "messages": messages,
            "stream": False,
            "tools": tools_payload,
            "tool_choice": {
                "type": "function",
                "function": {"name": "ask_clarification"},
            },
            # Clarification cards are short (≤6 questions, each ≤200
            # chars) so a tight cap is safe and protects against the
            # same runaway-decode failure mode the streaming path now
            # bounds.
            "max_tokens": 2048,
        }
        shape = _orch_shape(thinking=False)
        body.update(sampling if shape is None else _persona_max_tokens(sampling))
        try:
            d = await vllm_post_json(
                body, timeout=60.0, purpose="forced_clarification",
                role="orchestrator", shape=shape,
            )
        except VLLMRequestError as e:
            logger.warning(
                "forced clarification retry failed (attempt %d/%d): %s",
                attempt + 1, max_attempts, e,
            )
            continue
        record_usage("forced_clarification", d.get("usage"), d.get("model"))
        msg = (d.get("choices") or [{}])[0].get("message") or {}
        tcs = msg.get("tool_calls") or []
        if not tcs:
            logger.warning(
                "forced clarification retry produced no tool call "
                "(attempt %d/%d)",
                attempt + 1, max_attempts,
            )
            continue
        fn = tcs[0].get("function") or {}
        if fn.get("name") != "ask_clarification":
            logger.warning(
                "forced clarification retry picked wrong tool %r "
                "(attempt %d/%d)",
                fn.get("name"), attempt + 1, max_attempts,
            )
            continue
        args = _parse_arguments(fn.get("arguments"))
        # Validate the payload against the §14 schema before trusting it.
        # qwen3 sometimes emits ``questions`` as a dict, a string, or None
        # under forced tool_choice. When validation fails we burn another
        # attempt with fresh sampling variance.
        _, err = clarification_tool.validate_clarification_payload(
            args.get("what_i_understood"),
            args.get("questions"),
        )
        if err is not None:
            logger.warning(
                "forced clarification retry payload invalid "
                "(attempt %d/%d): %s",
                attempt + 1, max_attempts, err,
            )
            continue
        return {
            "id": tcs[0].get("id") or "tc-forced-clarification",
            "name": "ask_clarification",
            "arguments": args,
        }
    return None


def _clean_final_content(text: str) -> str:
    """``answer_tags.clean_reply`` with a log line when it changed anything."""
    cleaned, n_tags, n_rep = clean_reply(text)
    if n_tags or n_rep:
        logger.info(
            "answer tags: stripped %d tag(s), collapsed %d repeated "
            "paragraph block(s) in the saved reply", n_tags, n_rep,
        )
    return cleaned


async def _wrap_up_repeat_retry(
    wrap_up_messages: list[dict], sampling: dict
) -> Optional[str]:
    """One non-streaming wrap-up retry with a frequency penalty.

    Returns the new reply text, or None when the call fails, comes back
    empty, or repeats itself again (the caller then keeps the collapsed
    first try).
    """
    fitted = _fit_prompt_for_call(wrap_up_messages, 0, purpose="chat_wrap_up_retry")
    if fitted is None:
        return None
    wrap_up_messages = fitted
    body: dict[str, Any] = {
        "model": VLLM_MODEL_NAME,
        "messages": wrap_up_messages,
        "stream": False,
        "max_tokens": chat_context.DEFAULT_MAX_OUTPUT_TOKENS,
    }
    shape = _orch_shape(thinking=True, extra={"frequency_penalty": 0.5})
    if shape is None:
        body.update(sampling)
        body["frequency_penalty"] = 0.5
        for _key, _value in _turn_effort_fields().items():
            _existing = body.get(_key)
            if isinstance(_existing, dict) and isinstance(_value, dict):
                _existing.update(_value)
            else:
                body[_key] = _value
    else:
        body.update(_persona_max_tokens(sampling))
    body["max_tokens"] = chat_context.fit_max_tokens(
        wrap_up_messages, body.get("max_tokens")
    )
    if shape is None:
        body.update(thinking_budget_fields(max_tokens=body.get("max_tokens")))
    try:
        d = await vllm_post_json(body, timeout=120.0, purpose="chat_wrap_up_retry",
                                 role="orchestrator", shape=shape)
    except VLLMRequestError as e:
        logger.warning("wrap-up repeat retry failed: %s", e)
        return None
    except Exception as e:  # never let the retry break the turn
        logger.warning("wrap-up repeat retry failed: %s", e)
        return None
    record_usage("wrap_up_retry", d.get("usage"), d.get("model"))
    msg = (d.get("choices") or [{}])[0].get("message") or {}
    content = msg.get("content") or ""
    if not content.strip() or has_repeats(content):
        logger.info("wrap-up repeat retry did not help; keeping the collapsed reply")
        return None
    logger.info("wrap-up repeated itself; replaced with a frequency-penalty retry")
    return content


async def _force_required_tool_retry(
    messages: list[dict],
    sampling: dict,
    nudge_text: str,
    persona: Optional[dict] = None,
    max_attempts: int = 2,
    history_end: Optional[int] = None,
) -> Optional[list[dict]]:
    """
    Non-streaming vLLM call with ``tool_choice="required"`` so the model
    MUST emit at least one tool call instead of plain prose. Used as the
    recovery path when the streaming pass produced a prose-only action
    promise (`_looks_like_prose_action_promise`) or hallucinated artifact
    URLs without any matching tool call.

    Appends ``nudge_text`` as a synthetic user-role turn before the
    retry. The original user message is already in ``messages``; the
    nudge reinforces "use your tool, don't promise". Returns a list of
    finalised tool-call dicts (same shape as
    ``_StreamAccumulator.finalized_tool_calls()`` entries) or None if
    every attempt failed to produce parseable tool calls.

    Distinct from ``_force_clarification_retry`` in two ways:
    - No specific tool name is forced — vLLM picks any. This matters
      because the recovery path doesn't know which tool the model
      should have called (compile_latex, update_artifact, run_python,
      paper_search, ...).
    - Returns all tool calls, not just the first. The recovered turn
      may legitimately want multiple calls (e.g. read_artifact +
      compile_latex).
    """
    nudged_messages = list(messages) + [{"role": "user", "content": nudge_text}]
    tools_payload = _openai_tools_schema(persona)
    schema_tokens = chat_context.tools_schema_tokens(tools_payload)
    fitted = _fit_prompt_for_call(
        nudged_messages, schema_tokens,
        history_end=history_end, purpose="forced_required",
    )
    if fitted is None:
        return None
    nudged_messages = fitted
    for attempt in range(max_attempts):
        body: dict[str, Any] = {
            "model": VLLM_MODEL_NAME,
            "messages": nudged_messages,
            "stream": False,
            "tools": tools_payload,
            "tool_choice": "required",
            # Cap generation. A forced tool call should resolve in well
            # under this; without a cap, an off-the-rails generation on
            # a long multi-turn context can run vLLM until the model
            # length limit, blocking the engine for minutes. 8k tokens
            # comfortably fits compile_latex/run_python source payloads
            # which are the largest realistic argument size.
            "max_tokens": 8000,
        }
        shape = _orch_shape(thinking=False)
        body.update(sampling if shape is None else _persona_max_tokens(sampling))
        body["max_tokens"] = chat_context.fit_max_tokens(
            nudged_messages, 8000, extra_tokens=schema_tokens
        )
        try:
            d = await vllm_post_json(
                body, timeout=60.0, purpose="forced_required",
                role="orchestrator", shape=shape,
            )
        except VLLMRequestError as e:
            logger.warning(
                "forced-required retry failed (attempt %d/%d): %s",
                attempt + 1, max_attempts, e,
            )
            continue
        record_usage("forced_required", d.get("usage"), d.get("model"))
        msg = (d.get("choices") or [{}])[0].get("message") or {}
        tcs = msg.get("tool_calls") or []
        if not tcs:
            logger.warning(
                "forced-required retry produced no tool calls "
                "(attempt %d/%d)",
                attempt + 1, max_attempts,
            )
            continue
        out: list[dict] = []
        for i, tc in enumerate(tcs):
            fn = tc.get("function") or {}
            name = fn.get("name")
            if not name:
                continue
            args = _parse_arguments(fn.get("arguments"))
            out.append({
                "id": tc.get("id") or f"tc-forced-required-{i}",
                "name": name,
                "arguments": args,
            })
        if out:
            return out
    return None


# --- vLLM streaming -----------------------------------------------------------

class _StreamAccumulator:
    """Accumulates deltas from a single vLLM streaming completion."""

    def __init__(self) -> None:
        self.content_parts: list[str] = []
        self.thinking_parts: list[str] = []
        # tool calls indexed by their streaming `index` field
        self.tool_calls: dict[int, dict] = {}
        self.finish_reason: Optional[str] = None
        self.usage: Optional[dict] = None
        # The answering model, from the chunks' own `model` field.
        self.model: Optional[str] = None

    @property
    def content(self) -> str:
        return "".join(self.content_parts)

    @property
    def thinking(self) -> str:
        return "".join(self.thinking_parts)

    def finalized_tool_calls(self) -> list[dict]:
        out: list[dict] = []
        for idx in sorted(self.tool_calls.keys()):
            tc = self.tool_calls[idx]
            out.append({
                "id": tc.get("id") or f"tc-{idx}",
                "name": repair_tool_name(tc.get("name") or ""),
                "arguments": _parse_arguments(tc.get("arguments_raw")),
            })
        return out


# Harmony-format (gpt-oss) tool calls arrive from vLLM's `openai` tool parser
# with the channel header occasionally glued to the recipient: the model
# writes `to=functions.source<|channel|>commentary <|constrain|>json` and the
# parser hands us name="source<|channel|>commentary" (49 of 1,606 calls, 3%,
# on the 2026-09-15 gpt-oss-20b Track D run; the executor then reported an
# unknown tool and the model retried). Cut the name at the first special token.
# A no-op for every model whose parser emits clean names (Qwen3 never has),
# and counted so T11 can report how often the repair fired. This is the same
# class of accommodation as the Qwen-shaped clarification repairs below; the
# paper reports it rather than pretending the parser was clean.
_TOOL_NAME_TOKEN = _re.compile(r"<\|")
TOOL_NAME_REPAIRS = 0


def repair_tool_name(name: str) -> str:
    """Strip a harmony special token (and everything after it) from a tool name."""
    global TOOL_NAME_REPAIRS
    m = _TOOL_NAME_TOKEN.search(name or "")
    if not m:
        return name
    fixed = name[:m.start()].strip()
    TOOL_NAME_REPAIRS += 1
    logger.warning("tool name repaired: %r -> %r (harmony channel token in recipient)", name, fixed)
    return fixed


def _fit_prompt_for_call(
    messages: list[dict],
    schema_tokens: int,
    *,
    history_end: Optional[int] = None,
    purpose: str = "chat_turn",
) -> Optional[list[dict]]:
    """The copy of ``messages`` to send to vLLM, shrunk to fit the window, or
    None when it cannot fit (the caller must not send it).

    Shared by the streaming call and every non-streaming retry (forced tool
    call, clarification, wrap-up retry): those used to send the turn's full,
    unbudgeted list and were rejected with a raw 400 exactly when the turn
    was already near the window (LAB-BUGFIX-PLAN.md F10).
    """
    # Tier 2: under heavy fan-out, elide OLD tool results (from prior loop
    # iterations the model has already reasoned past) out of the prompt copy
    # sent to vLLM so the output budget fit below isn't starved. No-op until
    # results accumulate; never touches the pending batch or the persisted
    # conversation. (docs/paper-track/done/CONTEXT-BUDGET-FIX-SCOPE.md, Tier 2.)
    messages, _elided = chat_context.budget_loop_messages(
        messages, extra_tokens=schema_tokens
    )
    if _elided["results"]:
        logger.info(
            "budgeted %d earlier tool result(s) out of the prompt to fit the "
            "context window", _elided["results"],
        )
    if _elided["pending"]:
        # The newest results had to be cut: the prompt before them is already
        # near the window (a large pasted document, say). Say what fills it.
        logger.warning(
            "cut %d of %d newest tool result(s) to fit the context window "
            "(%d to the stub, purpose=%s); composition %s",
            _elided["pending"], _elided["pending_total"],
            _elided["pending_stub"], purpose,
            chat_context.prompt_composition(
                messages, extra_tokens=schema_tokens, history_end=history_end),
        )
    if (_elided["pending_total"] and "wrap_up" not in purpose
            and _elided["pending_stub"] >= _elided["pending_total"]):
        # Every result of the step the model just took would be the stub: it
        # would call tools it cannot see (the print('hello') runs,
        # LABKIT-016-PLAN.md). End the loop the context_full way instead.
        logger.warning(
            "context full: none of the %d newest tool result(s) fits; not "
            "calling vLLM (purpose=%s)", _elided["pending_total"], purpose,
        )
        return None
    if _elided["args"]:
        logger.info(
            "budgeted the arguments of %d earlier tool call(s) out of the "
            "prompt to fit the context window", _elided["args"],
        )

    # Step 3 of CONTEXT-OVERFLOW-PLAN.md: never send a request we already
    # know vLLM will reject. When the turn's own messages cannot shrink
    # further, leave the oldest earlier-turn messages out of this copy; if
    # even that cannot make room, return None so the caller reports
    # context_full (and wraps up from a minimal prompt) instead of storing a
    # raw 400.
    _room = (chat_context.MAX_MODEL_LEN - chat_context.prompt_tokens(messages)
             - schema_tokens - chat_context.CTX_MARGIN)
    if _room < chat_context.MIN_USEFUL_OUTPUT_TOKENS:
        logger.warning(
            "prompt near the context window (room=%d, purpose=%s); composition %s",
            _room, purpose,
            chat_context.prompt_composition(
                messages, extra_tokens=schema_tokens, history_end=history_end),
        )
        if history_end is not None:
            messages, _n_dropped = chat_context.drop_history_to_fit(
                messages, history_end,
                chat_context.MAX_MODEL_LEN - chat_context.CTX_MARGIN
                - chat_context.MIN_USEFUL_OUTPUT_TOKENS,
                extra_tokens=schema_tokens,
            )
            if _n_dropped:
                logger.warning(
                    "left %d earlier-turn message(s) out of the prompt to fit "
                    "the context window", _n_dropped,
                )
            _room = (chat_context.MAX_MODEL_LEN
                     - chat_context.prompt_tokens(messages)
                     - schema_tokens - chat_context.CTX_MARGIN)
        if _room < chat_context.MIN_OUTPUT_TOKENS:
            logger.warning(
                "context full (room=%d); not calling vLLM (purpose=%s)",
                _room, purpose,
            )
            return None
    return messages


# Thinking cap for the wrap-up after a call that spent its whole output on
# the <think> trace (finish_reason "length", no visible text). With the same
# settings the wrap-up thinks just as long and the answer is empty
# (uf-f0127 on Qwen4 at effort high, 4 of 7 runs, 2026-12-09).
WRAP_UP_THINKING_BUDGET = 2048


def _call_thinking_budget(override: Optional[int]) -> Optional[int]:
    """The budget for one call: the deployment's (LLM_THINKING_BUDGET), or
    the override when that is tighter. None keeps the deployment's."""
    if not override:
        return None
    configured = database.LLM_THINKING_BUDGET
    return min(override, configured) if configured else override


def _wrap_up_thinking_budget(last_finish: Optional[str], last_content: str) -> Optional[int]:
    """WRAP_UP_THINKING_BUDGET when the last call ran out of tokens without
    visible text, else None (the wrap-up runs as before)."""
    if last_finish == "length" and not (last_content or "").strip():
        return WRAP_UP_THINKING_BUDGET
    return None


async def _stream_vllm_once(
    messages: list[dict],
    sampling: dict,
    enable_tools: bool,
    persona: Optional[dict] = None,
    *,
    purpose: str = "chat_turn",
    history_end: Optional[int] = None,
    only_tools: Optional[frozenset] = None,
    thinking_budget: Optional[int] = None,
) -> AsyncIterator[tuple[str, dict, _StreamAccumulator]]:
    """
    Make one streaming call to vLLM and yield (event_name, payload, acc)
    tuples. ``only_tools`` limits the tools offered (the save round). The accumulator is the same object across all yields so the
    caller can read the finalized state once the iterator finishes.
    """
    acc = _StreamAccumulator()

    # Build the tools schema BEFORE budgeting. vLLM renders it into the prompt,
    # but it rides in body["tools"] rather than in `messages`, so both guards
    # below are blind to it unless its cost is passed in explicitly. It used to
    # be attached to the body AFTER the fit ran, which left 6-7K tokens per call
    # unbudgeted and was half of why heavy turns overflowed the window with
    # every guard reporting room to spare.
    tools_payload = _openai_tools_schema(persona) if enable_tools else None
    if tools_payload and only_tools:
        tools_payload = [t for t in tools_payload
                         if (t.get("function") or {}).get("name") in only_tools] or None
    schema_tokens = chat_context.tools_schema_tokens(tools_payload)

    messages = _fit_prompt_for_call(
        messages, schema_tokens, history_end=history_end, purpose=purpose
    )
    if messages is None:
        yield ("error", {"message": chat_context.CONTEXT_FULL_MESSAGE,
                         "reason": chat_context.CONTEXT_FULL_REASON}, acc)
        return

    body: dict[str, Any] = {
        "model": VLLM_MODEL_NAME,
        "messages": messages,
        "stream": True,
        # Without include_usage the final chunk of the SSE stream
        # carries no ``usage`` field and all token counts reach the
        # gateway as 0 — breaking per-user quota enforcement and the
        # admin usage dashboard. vLLM (like the OpenAI API) requires
        # an explicit opt-in.
        "stream_options": {"include_usage": True},
        # Cap generation. Without this vLLM defaults to
        # ``max_model_len - prompt_tokens`` (≈30-60K tokens on a
        # 65K-context model after a few multi-turn iterations). A
        # degenerate decode can then park one of the
        # ``--max-num-seqs 2`` slots for 10+ minutes while it walks the
        # full budget — the symptom we hit on 2026-04-27 when the
        # flakiness suite stalled mid-run. 16K leaves plenty of room
        # for thinking traces + tool-call payloads (compile_latex
        # source ≈ 9KB ≈ 3K tokens, so even argument-heavy turns fit
        # comfortably) while bounding worst-case occupancy. Personas
        # can override via params.max_tokens.
        "max_tokens": chat_context.DEFAULT_MAX_OUTPUT_TOKENS,
    }
    # A turn on a mapped orchestrator model gets its sampling, effort and
    # budget per model inside vllm_client (Phase 3.4); otherwise as before.
    shape = _orch_shape(thinking=True)
    body.update(sampling if shape is None else _persona_max_tokens(sampling))
    # Pin how hard the model thinks on this user-facing turn
    # (database.LLM_REASONING_EFFORT, default "medium"; the model's own default
    # is xhigh, which burns most of the output budget on the <think> trace and
    # can run out mid-thought, returning an empty answer). Merged INTO any
    # existing chat_template_kwargs rather than assigned over them, so a persona
    # that sets its own passthrough keeps it.
    for _key, _value in (_turn_effort_fields() if shape is None else {}).items():
        _existing = body.get(_key)
        if isinstance(_existing, dict) and isinstance(_value, dict):
            _existing.update(_value)
        else:
            body[_key] = _value
    # Fit the output budget to the room the (current) prompt leaves. history is
    # trimmed once at turn start, BEFORE tool results accumulate in the loop, so
    # a heavy fan-out turn (deep_research + many searches) can push the prompt
    # past the window; re-fit per call. (docs/paper-track/done/CONTEXT-BUDGET-FIX-SCOPE.md.)
    body["max_tokens"] = chat_context.fit_max_tokens(
        messages, body.get("max_tokens"), extra_tokens=schema_tokens
    )
    if tools_payload is not None:
        body["tools"] = tools_payload
        body["tool_choice"] = "auto"

    refit_attempts = 0
    t_call = time.monotonic()
    first_token_seen = False
    while True:
        # Cap the <think> trace (database.LLM_THINKING_BUDGET, vLLM's
        # thinking_token_budget). Re-applied on every attempt because a refit
        # below can shrink max_tokens, and the budget never takes more than
        # half of it, so a forced stop still leaves room for the answer.
        if shape is None:
            body.update(thinking_budget_fields(
                budget=_call_thinking_budget(thinking_budget),
                max_tokens=body.get("max_tokens")))
        try:
            async with vllm_post_stream(body, purpose=purpose, role="orchestrator",
                                        shape=shape) as line_iter:
                emitted_tool_ids: set[int] = set()
                tag_filter = AnswerTagStreamFilter()
                content_chars = 0
                next_loop_check = 2000

                async for line in line_iter:
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue

                    if chunk.get("usage"):
                        acc.usage = chunk["usage"]
                    if chunk.get("model"):
                        acc.model = chunk["model"]

                    choices = chunk.get("choices") or []
                    if not choices:
                        # An error inside the committed stream (Basalt reports
                        # a failure after its headers this way) ends the call
                        # with that error instead of an empty answer.
                        if chunk.get("error"):
                            err = chunk["error"]
                            msg = err.get("message") if isinstance(err, dict) else None
                            raise VLLMRequestError(f"vLLM stream error: {msg or err}")
                        continue
                    choice = choices[0]
                    delta = choice.get("delta") or {}

                    # vLLM's qwen3 reasoning parser emits reasoning on
                    # `delta.reasoning` (NOT `delta.reasoning_content`).
                    # Accept both names so we survive a future vLLM rename.
                    reasoning = delta.get("reasoning") or delta.get("reasoning_content")
                    if not first_token_seen and (reasoning or delta.get("content")
                                                 or delta.get("tool_calls")):
                        first_token_seen = True
                        _observe_first_token(time.monotonic() - t_call)
                    if reasoning:
                        acc.thinking_parts.append(reasoning)
                        yield ("thinking", {"content": reasoning}, acc)

                    content = delta.get("content")
                    if content:
                        acc.content_parts.append(content)
                        # The raw text stays in acc (cleaned at persistence);
                        # the client gets it without <answer> tags.
                        shown = tag_filter.feed(content)
                        if shown:
                            yield ("token", {"content": shown}, acc)
                        content_chars += len(content)
                        if content_chars >= next_loop_check:
                            next_loop_check = content_chars + 1000
                            if tail_is_looping(acc.content):
                                # Stop the generation (leaving the stream
                                # closes the request in vLLM) and keep one
                                # copy, so the loop neither runs to max_tokens
                                # nor goes back into the turn (F9).
                                cut = cut_loop(acc.content)
                                logger.warning(
                                    "stream looping; stopped it after %d "
                                    "characters, kept %d (purpose=%s)",
                                    content_chars, len(cut), purpose,
                                )
                                acc.content_parts[:] = [cut]
                                acc.finish_reason = "repetition"
                                break

                    for delta_tc in (delta.get("tool_calls") or []):
                        idx = delta_tc.get("index", 0)
                        slot = acc.tool_calls.setdefault(idx, {})
                        if delta_tc.get("id"):
                            slot["id"] = delta_tc["id"]
                        fn = delta_tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if "arguments" in fn:
                            slot["arguments_raw"] = (
                                slot.get("arguments_raw", "") + (fn.get("arguments") or "")
                            )

                    finish = choice.get("finish_reason")
                    if finish:
                        acc.finish_reason = finish

                # A trailing "<ans" that never became a tag is plain text.
                _tail = tag_filter.flush()
                if _tail:
                    yield ("token", {"content": _tail}, acc)
                if tag_filter.stripped:
                    logger.info(
                        "answer tags: dropped %d from the live stream (purpose=%s)",
                        tag_filter.stripped, purpose,
                    )

                # Emit a tool_call SSE for each finalized tool call — we
                # delay this until the stream ends so arguments are complete.
                for tc in acc.finalized_tool_calls():
                    tc_id = id(tc)
                    if tc_id in emitted_tool_ids:
                        continue
                    emitted_tool_ids.add(tc_id)
                    yield (
                        "tool_call",
                        {"id": tc["id"], "name": tc["name"], "arguments": tc["arguments"]},
                        acc,
                    )

        except VLLMRequestError as e:
            # Safety net: a context-length rejection that slipped past the
            # preemptive fit (local token count under-estimated, e.g. tokenizer
            # not mounted). vLLM checks context length BEFORE streaming, so
            # nothing was emitted yet (acc still empty) - halving max_tokens and
            # retrying is safe. (CONTEXT-BUDGET-FIX-SCOPE.md, Tier 1 backstop.)
            if (
                chat_context.is_ctx_overflow(str(e))
                and not acc.content_parts
                and not acc.thinking_parts
                and not acc.tool_calls
                and refit_attempts < chat_context.MAX_REFIT_RETRIES
            ):
                outcome = chat_context.refit_max_tokens(body, str(e))
                if outcome is not None:
                    refit_attempts += 1
                    logger.warning(
                        "vLLM context overflow past the preemptive fit; refit "
                        "max_tokens to %d via %s (retry %d/%d)",
                        body["max_tokens"], outcome, refit_attempts,
                        chat_context.MAX_REFIT_RETRIES,
                    )
                    continue

                # No output budget can rescue this: the prompt ALONE meets or
                # exceeds the window. Only prompt reduction helps. When vLLM
                # gave us a measured size, use it to correct our undercount and
                # re-elide against ground truth rather than against a number we
                # already know is wrong.
                measured = chat_context.parse_exact_prompt_tokens(str(e))
                if measured is not None:
                    undercount = max(
                        0, measured - chat_context.prompt_tokens(messages)
                    )
                    corrected = schema_tokens + undercount
                    messages, n_forced = chat_context.budget_tool_results(
                        messages, extra_tokens=corrected
                    )
                    if n_forced:
                        refit_attempts += 1
                        body["messages"] = messages
                        body["max_tokens"] = chat_context.fit_max_tokens(
                            messages,
                            chat_context.DEFAULT_MAX_OUTPUT_TOKENS,
                            extra_tokens=corrected,
                        )
                        logger.warning(
                            "vLLM measured the prompt at %d tokens (we counted "
                            "%d short); elided %d tool result(s) and refit "
                            "max_tokens to %d (retry %d/%d)",
                            measured, undercount, n_forced, body["max_tokens"],
                            refit_attempts, chat_context.MAX_REFIT_RETRIES,
                        )
                        continue
            if chat_context.is_ctx_overflow(str(e)):
                # The raw vLLM body goes to the log, not to the user.
                logger.warning("vLLM context overflow, giving up the call: %s", e)
                yield ("error", {"message": chat_context.CONTEXT_FULL_MESSAGE,
                                 "reason": chat_context.CONTEXT_FULL_REASON}, acc)
            else:
                _count_midstream(acc)
                # The raw upstream body goes to the log, not to the user
                # (it was Anthropic's auth JSON during the 2026-12 401s).
                logger.warning("model call failed: %s", e)
                message, reason = user_error_message(e)
                yield ("error", {"message": message, "reason": reason}, acc)
        except Exception as e:
            _count_midstream(acc)
            logger.warning("model stream failed: %s: %s", type(e).__name__, e)
            message, reason = user_error_message(e)
            yield ("error", {"message": message, "reason": reason}, acc)
        break


# --- Tool execution -----------------------------------------------------------

def _duplicate_create_artifact_ids(tool_calls: list[dict]) -> set[str]:
    """IDs of redundant ``create_artifact`` calls within ONE response.

    The model sometimes emits several ``create_artifact`` calls with the
    same title in a single response (chat d28ef78e: 3x "Pong Game"),
    minting duplicate artifacts. Keep only the LAST call per normalised
    title (the most refined draft); return the earlier ones so the
    executor can skip the actual creation and synthesise a "duplicate"
    result. Untitled calls are never deduped (no reliable key); distinct
    titles are untouched, so a response that legitimately creates several
    different artifacts is unaffected.
    """
    ids_by_title: dict[str, list[str]] = {}
    for tc in tool_calls:
        if tc.get("name") != "create_artifact":
            continue
        title = ((tc.get("arguments") or {}).get("title") or "").strip().lower()
        tid = tc.get("id")
        if title and tid:
            ids_by_title.setdefault(title, []).append(tid)
    skip: set[str] = set()
    for ids in ids_by_title.values():
        if len(ids) > 1:
            skip.update(ids[:-1])  # keep the last occurrence
    return skip


# Sandbox calls the model may not rerun verbatim. The lab Bruker case
# (2026-11-15) ran one script six times in a row, got the same wrong output
# each time, and spent the turn's whole budget without an answer.
REPEAT_GUARDED_TOOLS = SANDBOX_ARTIFACT_TOOLS
# The second blocked repeat in one message ends the tool loop (wrap-up).
MAX_BLOCKED_REPEATS = 2


def _code_identity(code: str) -> str:
    """Code without blank lines, full-line comments and trailing spaces."""
    keep = []
    for ln in code.splitlines():
        t = ln.rstrip()
        if t.strip() and not t.lstrip().startswith("#"):
            keep.append(t)
    return "\n".join(keep)


def _call_key(tc: dict) -> Optional[str]:
    """Identity of a guarded call: tool name plus canonical arguments."""
    if tc.get("name") not in REPEAT_GUARDED_TOOLS:
        return None
    a = tc.get("arguments") or {}
    if isinstance(a, dict) and isinstance(a.get("code"), str):
        # Code that differs only in comments or blank lines runs the same
        # (29 S8 cells got past the guard that way, LABKIT-016-PLAN.md).
        a = {**a, "code": _code_identity(a["code"])}
    try:
        args = json.dumps(a, sort_keys=True, default=str)
    except Exception:
        return None
    return f"{tc.get('name')}:{args}"


def _rerun_is_legit(result) -> bool:
    """A timeout or an infrastructure failure may well pass on a rerun.

    ``None`` is a call earlier in the same response whose result is not in
    yet: a verbatim copy of it in one response is never worth running.
    """
    if result is None:
        return False
    if not isinstance(result, dict):
        return True
    if result.get("timed_out"):
        return True
    err = str(result.get("error") or "")
    return err.startswith("tool execution failed") or "restart" in err.lower()


def _error_line(result) -> str:
    """The exception line of a failed sandbox call ("AttributeError: ..."),
    or ''. In Phase 4 run 3 a Bruker run reran a call that had raised on a
    wrong attribute; the block message said "same result" without the error
    and the turn ended in a forced wrap-up (LABKIT-013-PLAN.md)."""
    if not isinstance(result, dict):
        return ""
    err = str(result.get("error") or "").strip()
    if not err:
        return ""
    first = err.splitlines()[0].strip()
    return first if len(first) <= 400 else first[:400] + "..."


def _repeated_call_skips(
    tool_calls: list[dict],
    last_call: Optional[tuple],
    call_number: int,
) -> tuple[dict[str, dict], Optional[tuple]]:
    """Find calls that repeat the call made just before them, unchanged.

    ``last_call`` is ``(key, result, number)`` for the most recent executed
    call of this message (``None`` at the start). A guarded call whose key
    equals the previous call's key, with nothing else run in between, gets
    a synthetic result instead of running again; rerunning after another
    call is allowed because files may have changed. Returns the skips by
    tool-call id and the new ``last_call`` (its result is filled in by the
    caller once the step has run; a skipped call keeps the earlier one).
    """
    skips: dict[str, dict] = {}
    prev = last_call
    for i, tc in enumerate(tool_calls):
        key = _call_key(tc)
        number = call_number + i + 1
        if (key is not None and prev is not None and prev[0] == key
                and not _rerun_is_legit(prev[1])):
            err = _error_line(prev[1])
            if err:
                reason = (
                    f"Not run: this is exactly the {tc.get('name')} call you "
                    f"made in call {prev[2]}, which failed with: {err} . "
                    f"Running it unchanged fails the same way. Fix the line "
                    f"that raised (the error names the cause), then run it."
                )
            else:
                reason = (
                    f"Not run: this is exactly the {tc.get('name')} call you "
                    f"made in call {prev[2]} (comments and blank lines aside), "
                    f"with nothing run since, so it would give the same result "
                    f"as then. If that result was cut or not shown, print only "
                    f"the part you need instead; otherwise change the code, or "
                    f"answer with what you have."
                )
            skips[tc["id"]] = {"skipped": True, "repeated_call": True, "reason": reason}
            continue
        prev = (key, None, number)
    return skips, prev


def _log_calls_not_run(results: list[dict]) -> None:
    """One line per sandbox call whose code did not run, with the reason:
    6.4% of lab run_python calls left no run and nothing said why
    (LABKIT-016-PLAN.md)."""
    for res in results or []:
        if res.get("name") not in SAVE_ROUND_TOOLS:
            continue
        r = res.get("result")
        if not isinstance(r, dict):
            continue
        err = str(r.get("error") or "")
        if r.get("skipped"):
            reason = "repeat_guard" if r.get("repeated_call") else "skipped"
        elif err.startswith("invalid arguments"):
            reason = "invalid_arguments"
        elif err.startswith("Unknown tool"):
            reason = "unknown_tool"
        elif err.startswith("tool execution failed"):
            reason = "tool_failed"
        else:
            continue
        logger.info("%s call %s not run (reason=%s)", res.get("name"),
                    str(res.get("id"))[:12], reason)


async def _run_tool_calls(
    tool_calls: list[dict],
    persona_id: Optional[str] = None,
    skip_results: Optional[dict[str, dict]] = None,
    scope: Optional[ActionScope] = None,
) -> list[dict]:
    """Execute all tool calls for a turn, preserving declared order.

    ``skip_results`` maps tool-call ids to a synthetic result returned
    instead of running the call (verbatim reruns, see _repeated_call_skips).

    ``scope`` lets calls of external tools wait for the user's approval
    (mcp/action_gate.py); they are then in ``scope.held``. Without it they are
    refused.

    Concurrency-safe tools (paper_search, web_search, calculate, ...)
    fan out via asyncio.gather. Unsafe tools (``is_concurrency_safe:
    False`` in MCP_TOOLS — the artifact/memory/sandbox mutators) run
    serially in declared order so two ``update_artifact`` calls on
    the same id, or ``run_python`` + ``compile_latex`` writing the
    same sandbox /scratch, can't race. The two groups run
    concurrently with each other — they don't share state by
    definition of "safe".

    Every routed profile can reach every tool (the per-persona
    ``tool_allowlist`` hard boundary was retired in A4b — profiles now
    bias tool use SOFTLY via prompt guidance + ``resident_tools``
    surfacing, and nothing is rejected). If a specific tool ever needs
    a hard wall, add an explicit per-tool guard — do NOT resurrect the
    allowlist.
    """
    # Within this response, collapse same-title create_artifact calls to
    # one real creation (chat d28ef78e). The skipped ones get a synthetic
    # result below so every tool_call_id still has a result.
    dup_skip_ids = _duplicate_create_artifact_ids(tool_calls)

    async def one(tc: dict) -> dict:
        name = tc.get("name") or ""
        if skip_results and tc.get("id") in skip_results:
            return {"id": tc["id"], "name": name,
                    "result": skip_results[tc["id"]], "duration_ms": 0}
        # Duplicate create_artifact (same title, same response): skip the
        # actual creation but still return a result so the model gets
        # feedback and the tool_call_id is satisfied.
        if tc.get("id") in dup_skip_ids:
            title = ((tc.get("arguments") or {}).get("title") or "").strip()
            logger.info(
                "deduped duplicate create_artifact in one response (title=%r)",
                title,
            )
            return {
                "id": tc["id"],
                "name": name,
                "result": {
                    "skipped": True,
                    "reason": (
                        f"Duplicate create_artifact: an artifact titled "
                        f"{title!r} was created more than once in this "
                        f"response; only one was kept. Use update_artifact "
                        f"to revise it instead of creating duplicates."
                    ),
                },
                "duration_ms": 0,
            }
        # P2 #23 preToolUse: a hook can short-circuit dispatch by
        # returning a synthetic result (e.g. per-user gating, test
        # fakes, redaction-on-input). Runs after the persona-allowlist
        # check above because persona enforcement is non-negotiable.
        started = time.monotonic()
        try:
            pre_result = await hooks_module.dispatch_pre_tool_use(
                name, tc["arguments"],
            )
        except Exception as e:
            # Dispatcher catches per-hook exceptions; this guards
            # against a bug in the dispatcher itself.
            logger.exception("preToolUse dispatch failed for %r: %s", name, e)
            pre_result = None
        if pre_result is not None:
            duration_ms = int((time.monotonic() - started) * 1000)
            return {
                "id": tc["id"],
                "name": name,
                "result": pre_result,
                "duration_ms": duration_ms,
            }
        asked = current_action_scope.set(replace(scope, call_id=tc["id"]) if scope else None)
        try:
            result = await execute_mcp_tool(name, tc["arguments"])
        except Exception as e:
            result = {"error": f"tool execution failed: {e}"}
        finally:
            current_action_scope.reset(asked)
        duration_ms = int((time.monotonic() - started) * 1000)
        if scope and any(h.call_id == tc["id"] for h in scope.held):
            # Nothing ran: postToolUse hooks see the call after it has.
            return {"id": tc["id"], "name": name, "result": result, "duration_ms": duration_ms}
        # P2 #23 postToolUse: hooks chain; each non-None return
        # replaces the result for the next hook in the chain. Useful
        # for audit logs (return None, observe only) and output
        # redaction (return a sanitised dict).
        try:
            result = await hooks_module.dispatch_post_tool_use(
                name, tc["arguments"], result, duration_ms,
            )
        except Exception as e:
            logger.exception("postToolUse dispatch failed for %r: %s", name, e)
        _record_tool_result_urls(
            result, tc["arguments"], current_search_urls.get(), name,
        )
        return {
            "id": tc["id"],
            "name": name,
            "result": result,
            "duration_ms": duration_ms,
        }

    if not tool_calls:
        return []

    safe, unsafe = partition_by_concurrency_safety(tool_calls)
    results: list[Optional[dict]] = [None] * len(tool_calls)

    async def run_one(idx: int, tc: dict) -> None:
        results[idx] = await one(tc)

    async def run_unsafe_serial() -> None:
        for idx, tc in unsafe:
            await run_one(idx, tc)

    await asyncio.gather(
        *(run_one(idx, tc) for idx, tc in safe),
        run_unsafe_serial(),
    )
    # results slots are filled by the time gather returns; the cast
    # placates the type checker without runtime overhead.
    return [r for r in results if r is not None]


_ALLOWED_TAG_KINDS = {"topic", "group", "contributor"}


def _asked_line(tool: str) -> str:
    return f"Asked for your approval to run {tool}."


def _drop_held(content: str, tool_calls: list[dict], held: list,
               why: str = "the turn was stopped before you were asked.") -> str:
    """The user is not asked after all: the calls' results say so, and the
    returned answer no longer says that they were asked."""
    ids = {h.call_id for h in held}
    for tc in tool_calls:
        if tc.get("id") in ids and (tc.get("result") or {}).get("status") == action_gate.AWAITING:
            tc["result"] = {"error": f"Not run: {why}"}
    for h in held:
        content = content.replace(_asked_line(h.tool), "", 1)
    if not held:
        return content
    # A step without text would leave an empty message in the chat.
    return content.rstrip() or f"_(Not run: {why})_"


def _normalize_query_tags(raw) -> Optional[list[dict]]:
    """Drop anything that isn't a well-formed {kind, value} tag so a bad
    request body doesn't reach paper_search. Returns None on empty input
    (lets the ContextVar default propagate) or a cleaned list."""
    if not raw or not isinstance(raw, list):
        return None
    out: list[dict] = []
    for tag in raw:
        if not isinstance(tag, dict):
            continue
        kind = (tag.get("kind") or "").strip().lower()
        value = tag.get("value")
        if kind not in _ALLOWED_TAG_KINDS:
            continue
        if not isinstance(value, str) or not value.strip():
            continue
        out.append({"kind": kind, "value": value.strip().lower()})
    return out or None


def _resolve_effective_tags(
    body_tags: Optional[list[dict]],
    conversation_default_tags: Optional[list[dict]],
) -> Optional[list[dict]]:
    """§28 follow-up: decide which tag list a given turn uses.

    Precedence:
      1. Body tags (this turn's `tags` field) win when present. Lets
         the user change scope mid-conversation.
      2. Conversation's persisted `default_tags` (set on turn 1) is
         the fallback when body tags are absent or empty.
      3. None → unscoped search.

    Pure function so it can be unit-tested without a running service.
    """
    if body_tags:
        return body_tags
    if conversation_default_tags:
        return conversation_default_tags
    return None


# --- Phantom-artifact-URL audit (regression guard for chat 25e3f2b) ---
#
# The model occasionally narrates "I've updated the file" and includes
# a fabricated /api/artifacts/<uuid>/<file> URL without actually
# calling the tool that would have produced it. The chat persona's
# CORE RULES forbid this, but the failure shape is severe enough
# (broken downloads, hallucinated success) that we run a post-turn
# audit as a backstop. Phantom URLs get a warning marker prepended
# to the saved content + a loud log line for triage.

_ARTIFACT_URL_RE = _re.compile(r"/api/artifacts/[\w-]+/[\w.\-+%]+")


def _collect_artifact_urls(obj) -> set:
    """Walk a tool result (string / dict / list) and collect every
    `/api/artifacts/...` URL it contains, anywhere in the structure."""
    found: set = set()
    if isinstance(obj, str):
        for m in _ARTIFACT_URL_RE.findall(obj):
            found.add(m)
    elif isinstance(obj, dict):
        for v in obj.values():
            found.update(_collect_artifact_urls(v))
    elif isinstance(obj, list):
        for v in obj:
            found.update(_collect_artifact_urls(v))
    return found


# Bug 4b (2026-06-01): web_fetch URL allowlist. The web_fetch_content
# tool rejects URLs not in `current_search_urls`; this regex extracts
# URLs from arbitrary strings (user messages, tool result payloads,
# assistant prose) so a URL the user pasted or that surfaced in a
# prior search result can be fetched. Greedy-ish but stops at quote /
# bracket / whitespace, which is enough for the chat transcripts we
# see in practice.
_HTTP_URL_RE = _re.compile(r"https?://[^\s)<>\"'\]]+")


def _extract_urls(obj) -> set[str]:
    """Walk a string / dict / list and collect every `http(s)://...`
    URL. Used to seed the per-request URL allowlist from the
    conversation's persisted tool_calls AND from the current user
    message text. Trailing punctuation that the regex picked up is
    stripped via a small denylist (periods, commas, semicolons) so the
    set keys match exactly what tools will pass back."""
    found: set[str] = set()
    if isinstance(obj, str):
        for m in _HTTP_URL_RE.findall(obj):
            url = m.rstrip(".,;:!?")
            if url:
                found.add(url)
    elif isinstance(obj, dict):
        for v in obj.values():
            found.update(_extract_urls(v))
    elif isinstance(obj, list):
        for v in obj:
            found.update(_extract_urls(v))
    return found


def _seed_search_urls(
    prior_messages: list,
    user_text: str,
    bucket: Optional[set],
    found_urls: Optional[set] = None,
) -> None:
    """Populate the per-request URL allowlist from the conversation's
    prior tool results + the current user message text. Silently
    no-op when the bucket is not bound (standalone tool unit tests,
    legacy callers). Mutates `bucket` in place.

    Persisted tool calls go through the same rule as in-turn ones
    (`_record_tool_result_urls`): error results and URLs a call only
    echoed from its own arguments are skipped, except the URL of a
    web_fetch that succeeded. Seeding those used to let
    an invented URL through on the retry one request after the gate
    rejected it (chat 924de2c6). The assistant's own prose does not
    count either, for the same reason. A URL `search` recorded in-turn
    can be missing from its persisted result; `found_urls` brings those
    back from the server's own records (source ledger, research jobs)."""
    if bucket is None:
        return
    bucket.update(found_urls or ())
    if isinstance(user_text, str) and user_text:
        bucket.update(_extract_urls(user_text))
    for msg in prior_messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if msg.get("role") == "user" and isinstance(content, str) and content:
            bucket.update(_extract_urls(content))
        for tc in (msg.get("tool_calls") or []):
            if not isinstance(tc, dict):
                continue
            result, args = tc.get("result"), tc.get("arguments")
            _record_tool_result_urls(result, args, bucket, tc.get("name"))
            # A web_fetch that succeeded passed the gate, so its URL was
            # legitimate then and stays fetchable.
            if (tc.get("name") == "web_fetch" and isinstance(args, dict)
                    and not (isinstance(result, dict) and result.get("error"))):
                bucket.update(_extract_urls(args.get("url")))


def _record_tool_result_urls(
    result,
    arguments,
    bucket: Optional[set],
    tool: Optional[str] = None,
) -> None:
    """Add every URL in a tool's result to the per-request web_fetch
    allowlist as the tool returns, so a URL surfaced by any tool
    (semantic_scholar_search, s2_*, paper_lookup, search, ...) is
    fetchable in the same turn, not only on the next request. Error
    results and URLs the tool merely echoed from its own arguments are
    skipped so an invented URL cannot whitelist itself, and so are tools
    that return the model's own text. No-op when the bucket is unbound."""
    if bucket is None or tool_traits.returns_model_text(tool, result):
        return
    if isinstance(result, dict) and result.get("error"):
        return
    bucket.update(_extract_urls(result) - _extract_urls(arguments))


async def _write_whole(write) -> tuple[Any, Optional[asyncio.CancelledError]]:
    """Await one database write to its end even when the turn is cancelled
    meanwhile: (its result, the cancellation for the caller to raise). Cut off
    during the commit it could be saved, and saved a second time on the way out."""
    task, stopped = asyncio.ensure_future(write), None
    while True:         # a block can be repeated, so more than one cancellation
        try:
            return await asyncio.shield(task), stopped
        except asyncio.CancelledError as again:
            if task.cancelled():
                raise
            stopped = again


async def keep_question(conversation_id: Optional[str], user_email: str, turn: dict) -> Optional[str]:
    """Store the question of a turn (the arguments of stream_chat_completion) that
    was stopped before it did so itself: what was typed, and which files were
    attached, without reading them. Returns the chat, a new one if the turn had none yet."""
    import document_access  # lazy, as in _resolve_user_content_images
    import document_store
    content, persona = turn["user_message"].get("content", ""), turn.get("persona_id")
    if conversation_id is None:
        created = await chat_store.create_conversation(
            user_email, persona or persona_module.AUTO_PERSONA_ID, title=None,
            default_tags=_normalize_query_tags(turn.get("query_tags")))
        conversation_id = created["id"]
        if turn.get("file_into_project_id"):
            await project_store.file_conversation(
                project_id=turn["file_into_project_id"], conversation_id=conversation_id, user_email=user_email)
    elif await chat_store.get_conversation(conversation_id, user_email) is None:
        return None
    attachments = []
    for block in content if isinstance(content, list) else ():
        if not isinstance(block, dict):
            continue
        url = (block.get("image_url") or {}).get("url") or ""
        doc_id, name, source = block.get("document_id"), block.get("filename"), "document"
        try:
            if url.startswith("data:image/"):
                data, subtype = vision.parse_inline_data_url(url)
                doc = await document_store.upload_document(
                    filename=f"pasted-{uuid.uuid4().hex[:8]}.{subtype}", file_bytes=data,
                    user_email=user_email, conversation_id=conversation_id)
                doc_id, name, source = doc["document_id"], doc["filename"], "inline"
            elif url.startswith("document:"):
                doc_id = url.removeprefix("document:")
                name = (await document_access.for_model(user_email, [doc_id]))[doc_id].filename
        except Exception as exc:        # the text is worth keeping without it
            logger.warning("an attachment of a stopped turn was not kept: %s", exc)
            continue
        if doc_id:
            name = name or doc_id
            attachments.append({
                "document_id": doc_id, "filename": name, "source": source,
                "content_type": block.get("content_type") or mimetypes.guess_type(name)[0]
                or "application/octet-stream",
                **({"kind": "data"} if document_store.is_data_file(name) else {})})
    await chat_store.add_message(
        conversation_id=conversation_id, role="user", content=content_text(content),
        attachments=attachments or None,
        persona=None if persona in ("", "auto", persona_module.AUTO_PERSONA_ID) else persona)
    return conversation_id


def apply_stream_error_marker(final_content: str, error_message: str) -> str:
    """
    Append a stream-interrupted marker to the assistant content that will be
    persisted, so the saved transcript explains why the turn cuts off where
    it does. Extracted as a pure helper so test_stream_error_persistence can
    verify marker shape without spinning up the full streaming machinery.

    Empty error_message degrades to a generic "vLLM stream error" so the
    marker is still informative if the upstream payload has no message field.
    """
    msg = (error_message or "").strip() or "vLLM stream error"
    if msg == chat_context.CONTEXT_FULL_MESSAGE or chat_context.is_ctx_overflow(msg):
        # A context overflow is not an outage; tell the user what to do and
        # keep the raw vLLM body out of the transcript.
        marker = f"_({chat_context.CONTEXT_FULL_MESSAGE})_"
    else:
        marker = f"_(stream interrupted: {msg})_"
    if final_content and final_content.strip():
        return f"{final_content.rstrip()}\n\n{marker}"
    return marker


def audit_artifact_urls_in_content(
    content: str, tool_calls: Optional[list], known_urls: Optional[set] = None
) -> tuple:
    """Return (content, phantom_urls).

    `phantom_urls` lists every `/api/artifacts/...` URL that appears
    in `content` but does NOT appear in any of `tool_calls`' result
    payloads from this turn, nor in ``known_urls`` (artifact URLs from
    tool results of earlier turns, see ``_conversation_artifact_urls``). When non-empty, the returned content
    is prepended with a [backend warning] marker so the saved
    message carries the audit trail through to chat_store and
    future replays.

    Pure function — no I/O, safe to unit-test.
    """
    if not isinstance(content, str) or not content:
        return content, []
    found = set(_ARTIFACT_URL_RE.findall(content))
    if not found:
        return content, []
    legit: set = set(known_urls or ())
    for tc in tool_calls or []:
        if isinstance(tc, dict):
            legit.update(_collect_artifact_urls(tc.get("result")))
    phantoms = sorted(found - legit)
    if not phantoms:
        return content, []
    notice_lines = [
        "**[backend warning]** This response references "
        f"{len(phantoms)} artifact URL(s) that were NOT created by a "
        "tool call in this turn. The link(s) below may be invalid, "
        "stale, or hallucinated:"
    ]
    for u in phantoms:
        notice_lines.append(f"- `{u}`")
    notice_lines.extend(["", "---", ""])
    return "\n".join(notice_lines) + "\n" + content, phantoms


def _conversation_artifact_urls(messages: Optional[list]) -> set:
    """Artifact URLs that tool results of earlier turns produced. Linking a
    figure made in an earlier turn is legitimate, not a phantom."""
    found: set = set()
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        for tc in m.get("tool_calls") or []:
            if isinstance(tc, dict):
                found.update(_collect_artifact_urls(tc.get("result")))
    return found


# --- Phantom-paper-URL audit (regression guard for chat a42384f0) ---
#
# Reported chat a42384f0 (2026-05-05): on a vLLM/SLURM infra question,
# the model fabricated `[HPCS 2005](https://search.<domain>/paper/
# 10.1109%2Fhpcs.2005.55/pdf)` to support a load-bearing technical
# claim. No paper_search / paper_lookup / semantic_scholar_search /
# deep_research call ran on that turn, so the URL was invented from
# whole cloth and the citation was fabricated. The `<MUNIN_PUBLIC_URL>/
# paper/<encoded_doi>/...` pattern is exclusively constructed by the
# paper tools (see mcp/tools/papers.py PUBLIC_URL); the model has no
# legitimate reason to type one without a tool result. Same backstop
# shape as the artifact audit above.

# Built from MUNIN_PUBLIC_URL. Until 2026-10 this was the literal
# search.muninai.org, so on any other domain the audit matched nothing.
_PAPER_URL_RE = site_config.paper_url_pattern()


def _collect_paper_urls(obj) -> set:
    """Walk a tool result (string / dict / list) and collect every
    `<MUNIN_PUBLIC_URL>/paper/...` URL it contains, anywhere in the
    structure. Mirrors `_collect_artifact_urls`."""
    found: set = set()
    if isinstance(obj, str):
        for m in _PAPER_URL_RE.findall(obj):
            found.add(m)
    elif isinstance(obj, dict):
        for v in obj.values():
            found.update(_collect_paper_urls(v))
    elif isinstance(obj, list):
        for v in obj:
            found.update(_collect_paper_urls(v))
    return found


def audit_paper_urls_in_content(
    content: str, tool_calls: Optional[list]
) -> tuple:
    """Return (content, phantom_urls).

    `phantom_urls` lists every `<MUNIN_PUBLIC_URL>/paper/...`
    URL that appears in `content` but does NOT appear in any of
    `tool_calls`' result payloads from this turn. When non-empty, the
    returned content is prepended with a [backend warning] marker so
    the saved message carries the audit trail through to chat_store
    and future replays.

    The paper-URL pattern is only ever produced legitimately by the
    paper tools (paper_search, paper_lookup, semantic_scholar_search,
    deep_research) which embed `download_url` fields in their results.
    A paper URL in assistant prose without a backing tool call this
    turn is a fabricated citation.

    Pure function — no I/O, safe to unit-test.
    """
    if not isinstance(content, str) or not content:
        return content, []
    found = set(_PAPER_URL_RE.findall(content))
    if not found:
        return content, []
    legit: set = set()
    for tc in tool_calls or []:
        if isinstance(tc, dict):
            legit.update(_collect_paper_urls(tc.get("result")))
    phantoms = sorted(found - legit)
    if not phantoms:
        return content, []
    notice_lines = [
        "**[backend warning]** This response cites "
        f"{len(phantoms)} paper URL(s) that were NOT returned by any "
        "tool call in this turn. The citation(s) below may be "
        "fabricated:"
    ]
    for u in phantoms:
        notice_lines.append(f"- `{u}`")
    notice_lines.extend(["", "---", ""])
    return "\n".join(notice_lines) + "\n" + content, phantoms


# --- Ungrounded-author-attribution audit (chat 61443530, 2026-07-29) -------
#
# The model attributed PMC2098716 to "Bazzi et al." and PMID 23274277 to
# "Gonzalez-Rodriguez et al.". Neither name occurred in any tool result on
# those turns; both papers had come in as web hits, which carry a title and
# a URL and no author list. A third attribution ("Mun et al." for
# 10.1021/jp061300r) was wrong the same way. The persona already forbids
# fabricating authors, so this is the backstop for when that rule slips:
# same shape as the two phantom-URL audits above, annotate-only.
#
# Matching is deliberately conservative. It fires on "Surname et al.", the
# form used for an attribution, and it treats a surname as grounded if it
# appears ANYWHERE in the turn's tool payloads. False negatives are fine;
# false positives put a scary warning on a correct answer, which is worse.
_AUTHOR_ATTRIB_RE = _re.compile(
    r"(?<![\w'\-])"                       # not mid-word
    r"([A-ZÀ-ÖØ-Þ][\w'\-]*(?:\s+[A-ZÀ-ÖØ-Þ][\w'\-]*)?)"   # Surname / Von Surname
    r"\s+et\s+al\.",
    _re.UNICODE,
)

# Surnames that are part of the product's own vocabulary or too generic to
# carry information. "Munin" matters specifically: a naive substring check
# treats the author "Mun" as grounded because "Munin" appears in every
# payload, which is exactly how the third fabrication in chat 61443530
# escaped an earlier hand audit.
_ATTRIB_STOPWORDS = frozenset({
    "Munin", "Hugin", "The", "This", "These", "Those", "Their", "It",
    "Figure", "Table", "Section", "Author", "Authors", "Study", "Paper",
})


# Vancouver style puts the initials AFTER the surname ("Knight MJ et al."),
# so the last token is not always the name to check. Initials are all-caps
# runs of at most three letters; real two-token surnames ("Le Guyader",
# "do Canto") always carry lower-case letters, so this cannot eat them.
_INITIALS_RE = _re.compile(r"^[A-ZÀ-ÖØ-Þ]{1,3}$")


def _surname_of(attribution: str) -> str:
    """The surname inside a matched attribution.

    "Loura", "L. Loura" and "Knight MJ" all reduce to the name a tool result
    would list. Getting this wrong is not cosmetic: auditing "Knight MJ et al."
    against the token "MJ" reported a fabrication for a correctly cited paper.
    """
    tokens = [t for t in (attribution or "").split() if t]
    if not tokens:
        return ""
    if len(tokens) > 1 and _INITIALS_RE.match(tokens[-1].rstrip(".")):
        return tokens[-2]
    return tokens[-1]


def _tool_payload_text(tool_calls) -> str:
    """Flatten every tool result on the turn into one searchable string."""
    if not tool_calls:
        return ""
    try:
        return json.dumps(tool_calls, ensure_ascii=False, default=str)
    except Exception:
        return str(tool_calls)


def conversation_grounding_text(conversation: Optional[dict]) -> str:
    """Searchable text of everything EARLIER in this conversation that can
    legitimately ground an author name: prior tool results, and what the user
    themselves wrote.

    Needed because the model does not see prior tool results (history is
    replayed as role/content only, see chat_context.assemble_context), so on
    turn 3 it cites a paper it read on turn 1 from its own earlier answer.
    Measured over 387 attributions in July 2026: 87 of the 105 that this turn's
    payloads could not explain were grounded in an earlier turn, and 1 was a
    name the user supplied. Auditing against the turn alone would put a
    fabrication warning on all 88.

    Prior ASSISTANT prose is deliberately excluded. Grounding a name on the
    model's own earlier text would let one fabrication launder itself through
    the rest of the conversation, which is the opposite of what this audit is
    for.
    """
    if not conversation:
        return ""
    parts: list[str] = []
    for m in (conversation.get("messages") or []):
        if not isinstance(m, dict):
            continue
        if m.get("tool_calls"):
            parts.append(_tool_payload_text(m["tool_calls"]))
        if m.get("role") == "user":
            content = m.get("content")
            if isinstance(content, str):
                parts.append(content)
    return "\n".join(parts)


def _surname_grounded(surname: str, payload: str) -> bool:
    """True when `surname` occurs in the payload as a WORD.

    Word-boundary matching, not substring: "Mun" must not be satisfied by
    "Munin", and "Le Guyader" must match across the space. Diacritics are
    compared as written, so "Repáková" matches the tool result's spelling
    and "Repakova" does not, which is the conservative direction (an
    ungrounded flag on a transliteration is a false positive we accept
    rather than silently passing a name we cannot find).
    """
    if not surname:
        return True
    pattern = r"(?<![\w'\-])" + _re.escape(surname) + r"(?![\w'\-])"
    return _re.search(pattern, payload, _re.UNICODE) is not None


def audit_citation_claims_in_content(
    content: str, tool_calls: Optional[list], prior_grounding: str = ""
) -> tuple:
    """Return (content, ungrounded_surnames, grounded_count).

    `ungrounded_surnames` lists every "X et al." attribution whose surname
    appears neither in a tool result from this turn nor in `prior_grounding`
    (earlier tool results and user text for the conversation, built by
    `conversation_grounding_text`). When non-empty the content is prefixed
    with a [backend warning] block, matching the two phantom-URL audits, so
    the saved transcript carries the audit trail.

    Pure function -- no I/O, safe to unit-test.
    """
    if not isinstance(content, str) or not content:
        return content, [], 0

    candidates = []
    for raw in _AUTHOR_ATTRIB_RE.findall(content):
        surname = _surname_of(raw)
        if not surname or surname in _ATTRIB_STOPWORDS:
            continue
        if surname not in candidates:
            candidates.append(surname)

    if not candidates:
        return content, [], 0

    payload = _tool_payload_text(tool_calls)
    if prior_grounding:
        payload = f"{payload}\n{prior_grounding}"
    ungrounded = [s for s in candidates if not _surname_grounded(s, payload)]
    grounded = len(candidates) - len(ungrounded)
    if not ungrounded:
        return content, [], grounded

    notice_lines = [
        "**[backend warning]** This response attributes "
        f"{len(ungrounded)} citation(s) to author name(s) that appear in NO "
        "tool result from this turn. Verify before using: "
        + ", ".join(f"`{s} et al.`" for s in ungrounded),
        "",
        "---",
        "",
    ]
    return "\n".join(notice_lines) + "\n" + content, ungrounded, grounded


async def _build_full_system_prompt(
    persona: dict,
    user_email: str,
    conversation_id: Optional[str],
    ephemeral: bool,
    project: Optional[dict],
    routed_persona: Optional[dict] = None,
    ledger: Optional["source_ledger.Ledger"] = None,
) -> str:
    """
    Assemble the full system prompt for a persona by stacking the
    persona's own ``params.system`` text under the standard set of
    ambient blocks: user profile, user memory, active artifacts,
    project context, current-date, agent summaries, capabilities.

    Factored out of ``stream_chat_completion``. The A3 router composes the
    persona text as base[pin] + fragment[routed] via ``routed_persona`` (see
    ``compose_system_prompt``); the ambient blocks stack underneath unchanged.

    Block stacking order (top to bottom):

        project_block                  -- §21
        artifact_block                 -- §22
        plan_block                     -- P2 #24 Phase 1
        memory_block                   -- §9
        profile_block                  -- §25
        <persona system prompt>
        ambient (current date)
        capabilities_block             -- §4 passive

    Each block is gated by ``ephemeral``/conversation_id/project
    presence the same way the original inline code was — so an
    ephemeral chat gets the same minimal stack as before.
    """
    # A3 layered prompt: when the router picked a different profile than the
    # pin, compose base[pin] + fragment[routed]. compose(pin, pin) reconstructs
    # the original prompt, so the pin==routed case is unchanged.
    if routed_persona is not None and routed_persona is not persona:
        system_prompt = persona_module.compose_system_prompt(persona, routed_persona)
    else:
        system_prompt = persona_module.build_system_prompt(persona)

    # P2 #21: schedule the three SQLite fetches in parallel. Saves
    # ~2× SQLite-roundtrips per turn vs sequential awaits (~3-9ms in
    # practice). Block-render helpers are sync and run after the
    # gather; exception isolation matches the prior per-block
    # try/except pattern via ``return_exceptions=True``.
    want_profile = not ephemeral
    want_memory = not ephemeral
    want_artifact = not ephemeral and bool(conversation_id)
    want_plan = not ephemeral and bool(conversation_id)

    fetches: list[tuple[str, Any]] = []
    if want_profile:
        fetches.append(("profile", user_profile_store.get_profile(user_email)))
    if want_memory:
        fetches.append(("memory", memory_store.recall_all(user_email)))
    if want_artifact:
        fetches.append(("artifact", artifact_store.list_artifacts(
            user_email=user_email,
            conversation_id=conversation_id,
        )))
    if want_plan:
        fetches.append(("plan", plan_store.get_plan(conversation_id)))

    if fetches:
        results = await asyncio.gather(
            *(coro for _, coro in fetches), return_exceptions=True,
        )
        by_name: dict[str, Any] = {
            name: result for (name, _), result in zip(fetches, results)
        }
    else:
        by_name = {}

    def _render_block(name: str, builder) -> Optional[str]:
        """Apply the sync block builder to the fetched value, mirroring
        the original try/except shape. A fetch-time exception (from
        gather) and a render-time exception are both logged + skipped."""
        if name not in by_name:
            return None
        value = by_name[name]
        if isinstance(value, Exception):
            logger.warning("%s load failed: %s", name, value)
            return None
        try:
            return builder(value)
        except Exception as e:
            logger.warning("%s block render failed: %s", name, e)
            return None

    profile_block = _render_block("profile", user_profile_store.build_profile_block)
    if profile_block:
        system_prompt = (
            f"{profile_block}\n\n{system_prompt}"
            if system_prompt
            else profile_block
        )

    memory_block = _render_block("memory", memory_store.build_memory_block)
    if memory_block:
        system_prompt = (
            f"{memory_block}\n\n{system_prompt}"
            if system_prompt
            else memory_block
        )

    # Artifact edit tools are deferred (not CORE), and the unlock set is
    # fresh per request, so on a follow-up turn the model could not edit the
    # side-panel document without a tool_search first. It often skipped that
    # and claimed the edit anyway (chat review 2026-12: 23 "now version N"
    # replies with no tool call). A conversation that has a model-written
    # artifact gets them for the whole request.
    _arts = by_name.get("artifact")
    if isinstance(_arts, list) and any(
        (a.get("source") or artifact_store.SOURCE_MODEL_WRITTEN)
        == artifact_store.SOURCE_MODEL_WRITTEN for a in _arts
    ):
        unlocked = current_unlocked_tools.get()
        if unlocked is not None:
            unlocked.update(ARTIFACT_EDIT_TOOLS)

    if ledger is not None:
        def _artifact_builder(arts):
            cite = {a.get("id"): ledger.artifact_id(a) for a in arts or [] if a.get("id")}
            return artifact_store.build_artifact_summary_block(arts, cite=cite)
    else:
        _artifact_builder = artifact_store.build_artifact_summary_block
    artifact_block = _render_block("artifact", _artifact_builder)
    if artifact_block:
        system_prompt = (
            f"{artifact_block}\n\n{system_prompt}"
            if system_prompt
            else artifact_block
        )

    # P2 #24 Phase 1: plan block sits between artifact (workspace
    # state) and the persona prompt because it describes "what we're
    # actively doing now" — sequence-of-action context rather than
    # long-lived workspace state. plan_store.get_plan returned the
    # raw dict; build_plan_block is sync, so _render_block applies.
    plan_block = _render_block("plan", plan_store.build_plan_block)
    if plan_block:
        system_prompt = (
            f"{plan_block}\n\n{system_prompt}"
            if system_prompt
            else plan_block
        )

    if not ephemeral and project:
        try:
            project_block = project_store.build_project_prompt_block(project)
        except Exception as e:
            logger.warning("project block render failed: %s", e)
            project_block = None
        if project_block:
            system_prompt = (
                f"{project_block}\n\n{system_prompt}"
                if system_prompt
                else project_block
            )

    # The date, not the time: everything after a changing minute, the whole
    # history included, was read again on every turn (ADR 0009).
    now_local = datetime.now().astimezone()
    exact_time = (
        "Only if the exact time matters, get it with run_python "
        "(datetime.now(timezone.utc)). "
        if not ephemeral and "run_python" in MCP_TOOLS else
        "You cannot see the exact time; say so if it matters. "
    )
    ambient = (
        f"Current date: {now_local.strftime('%A, %B %d, %Y')} "
        f"({now_local.strftime('%Y-%m-%d, time zone %Z')}). "
        "Use this directly — do not search the web for the date. "
        f"{exact_time}"
        "The full history of THIS conversation is provided above; you can "
        "read every earlier turn in it. Do not tell the user you have no "
        "memory of the current conversation (you may lack access to other, "
        "separate chats, but not this one)."
    )
    system_prompt = (
        f"{system_prompt}\n\n{ambient}" if system_prompt else ambient
    )

    if not ephemeral:
        try:
            capabilities_block = capabilities_module.build_capabilities_block()
        except Exception as e:
            logger.warning("capabilities block build failed: %s", e)
            capabilities_block = None
        if capabilities_block:
            system_prompt = f"{system_prompt}\n\n{capabilities_block}"

    # Source ledger: last, so its citing rule wins over a persona's "always
    # include DOIs" (placed before the persona, the model followed the persona
    # in a later turn and typed the reference itself, 2026-11-24 smoke run).
    if ledger is not None:
        try:
            sources_block = ledger.block()
        except Exception as e:
            logger.warning("sources block render failed: %s", e)
            sources_block = None
        if sources_block:
            system_prompt = f"{system_prompt}\n\n{sources_block}" if system_prompt else sources_block

    return system_prompt


def build_active_tags_block(tags: Optional[list[dict]]) -> Optional[str]:
    """Format a short system-prompt block describing currently-active
    `#tag` scope filters so the model knows what knowledge is attached.

    Without this, the ContextVar flows silently into paper_search's
    Qdrant filter — the user sees scoped results, but when they ask
    "what knowledge do I have attached?" the model has no awareness
    and incorrectly reports "nothing". The block makes the scope
    visible at every turn.

    It also has to say what the tags do NOT cover. The earlier wording
    ("every paper_search / deep_research call") was true but read as a
    general statement of reach, and a model generalised it to the
    user's personal uploads: in a 2026-08-20 chat it told him his
    `#deibel` scope "should scope this automatically" while running
    `search_user_docs`, which is filtered by account and project and
    has never looked at tags. Two empty results then reinforced each
    other into a wrong conclusion about his upload store.
    """
    if not tags:
        return None
    lines = ["=== ACTIVE SCOPE TAGS ==="]
    lines.append(
        "The user has attached the following knowledge scope filters to "
        "this chat:"
    )
    lines.append("")
    for tag in tags:
        kind = tag.get("kind")
        value = tag.get("value")
        if kind == "group":
            lines.append(f"- #{value} (research-group scope)")
        elif kind == "contributor":
            lines.append(f"- #@{value} (individual-contributor scope)")
        elif kind == "topic":
            lines.append(f"- #{value} (topic-cluster scope)")
    lines.append("")
    lines.append(
        "These filters apply to CORPUS SEARCH ONLY. search, paper_search "
        "and source scope their Qdrant queries to papers "
        "matching ALL of the tags above, and browse_tag_papers lists that "
        "collection when called with no arguments."
    )
    lines.append("")
    lines.append(
        "They do NOT apply to search_user_docs: the user's uploaded "
        "documents are scoped by account and project, never by tag. An "
        "empty result from one says nothing about the other, so do not "
        "explain a miss in the tagged corpus by pointing at the scope "
        "when the search you ran was over their uploads, or vice versa."
    )
    lines.append("")
    lines.append(
        "When the user asks 'what knowledge do I have attached', 'what can "
        "you see', 'what am I scoped to', or similar — tell them about "
        "these active scope tags explicitly. To LIST what is in the "
        "collection, call browse_tag_papers rather than searching: a "
        "similarity search returns a sample, and offering a sample as an "
        "inventory is wrong. When citing papers surfaced by a scoped "
        "search, mention the scope ('I searched the Zeitler Lab corpus "
        "for...'). Do NOT silently claim corpus-wide coverage when the "
        "scope was narrower."
    )
    lines.append("=== END ACTIVE SCOPE TAGS ===")
    return "\n".join(lines)


# --- Main entry point ---------------------------------------------------------

async def stream_chat_completion(
    user_email: str,
    persona_id: str,
    conversation_id: Optional[str],
    user_message: dict,
    rag_config: Optional[dict],
    ephemeral: bool = False,
    prior_messages: Optional[list[dict]] = None,
    project: Optional[dict] = None,
    file_into_project_id: Optional[str] = None,
    query_tags: Optional[list[dict]] = None,
    cancel_event: Optional[asyncio.Event] = None,
    stream_id: Optional[str] = None,
    voice: bool = False,
    saved_message: Optional[dict] = None,
) -> AsyncIterator[dict]:
    """
    Orchestrate a single /api/chat/completions request. Yields SSE events.

    When ``ephemeral`` is True, no rows are written to ``chats.db``: the
    conversation is synthesised in-memory with an ``ephemeral-`` id, history
    comes from ``prior_messages`` (frontend echoes the full thread on each
    turn), and persistence/title/summary side effects are all skipped. The
    model still has full access to tools — "ephemeral" means not stored by
    Munin, not untrackable by the world.

    ``cancel_event`` is set by the explicit cancel endpoint (the Stop
    button), or by stream_registry's grace timer when a listenerless
    stream can't be promoted to background (per-user cap) or outlives
    the BACKGROUND_MAX_S runaway guard. A plain disconnect no longer
    cancels — the turn runs to completion in the background and
    persists. We poll the event at safe seams (turn boundaries, before
    wrap-up, before auto-title) to skip work no one's waiting for, and
    use it to proactively cancel the in-flight tool runner task so a
    long ``run_python`` doesn't keep a vLLM slot held after cancel.

    ``saved_message`` starts the turn from a stored result message
    (action_store.py) instead of something the user typed: it is not stored
    again, not routed, and nothing in it counts as the user's words.
    """

    def _cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    # Voice mode: read by _turn_effort_fields / _orch_shape for every model
    # call of this turn. Set (not only when true) so each turn starts clean.
    _voice_turn.set(bool(voice))

    # Auto-route: the single user-facing identity AUTO_PERSONA_ID ("munin"), or an
    # unset persona, is NOT a routing profile - it means "let the router decide".
    # Map it to no-pin (the router does pure KNN + chat fallback). A real profile
    # id (chat/code/research, e.g. a slash command or a legacy client) still pins.
    # All three profiles share one Munin frame, so the base voice is identical
    # whichever profile supplies it. (docs/paper-track/done/PERSONA-CONSOLIDATION-PLAN.md)
    _auto_route = persona_id in (None, "", persona_module.AUTO_PERSONA_ID, "auto")
    if _auto_route:
        persona_id = persona_module.DEFAULT_PERSONA_ID   # base profile for the frame

    persona = persona_module.get_persona(persona_id)
    if persona is None:
        yield _error_sse(f"Unknown persona: {persona_id}")
        return

    # --- A3: up-front per-turn router ---
    # `persona`/`persona_id` resolved above is the PIN (the user's selector), or
    # the base profile when auto-routing. Route THIS turn from the query, biased
    # by the pin. The routed profile drives sampling + tools + tool scoping (Q5);
    # the pin supplies only the base voice via compose_system_prompt below. When
    # ROUTER_ENABLED is false, routed == pin so nothing changes.
    pin_persona = persona
    pin_id = None if _auto_route else persona_id
    # The user-facing identity to PERSIST on the conversation, so reopening it
    # re-routes per turn instead of pinning the first turn's routed profile.
    stored_persona_id = persona_module.AUTO_PERSONA_ID if _auto_route else persona_id
    routing_method = "pin"
    routing_confidence = 1.0
    # The text the user TYPED. On any turn carrying an image or a document the
    # composer sends an OpenAI-style block list, and passing that straight to
    # route() raised TypeError inside parse_slash. The except below swallowed
    # it, so from the router going live (2026-07-08) to 2026-09-07 EVERY
    # attachment turn was silently demoted to the pin: 51 such turns, none
    # routed. Resolving the content first is not the answer: that needs the
    # conversation id we haven't got yet, and it would inline an attached
    # document's whole body, which is not what the user asked.
    typed_text = content_text(user_message.get("content", ""))
    if saved_message:
        # The turn goes on where the proposing one stopped, as the same profile.
        _proposer = persona_module.get_persona(saved_message.get("persona") or "")
        if _proposer is not None:
            persona, persona_id = _proposer, saved_message["persona"]
    # Nothing typed (an attachment sent with an empty composer) means nothing
    # to route on, so skip the embed call entirely and stay on the pin.
    if ROUTER_ENABLED and typed_text:
        try:
            # Attached file names let a data upload route to code even when
            # the wording reads like a literature question (bruker_1h.zip went
            # to research, LAB-BUGFIX-PLAN.md F11).
            _raw = user_message.get("content", "")
            _attached = [
                b.get("filename") for b in _raw
                if isinstance(b, dict) and b.get("type") == "document"
                and isinstance(b.get("filename"), str)
            ] if isinstance(_raw, list) else []
            _d = router_module.route(
                typed_text, pin_id, _get_router_index(), _bge_embed,
                attachments=_attached,
            )
            _routed = persona_module.get_persona(_d.profile)
            if _routed is not None:
                persona, persona_id = _routed, _d.profile
                routing_method, routing_confidence = _d.method, _d.confidence
                # Slash commands strip the leading `/<profile>` token so the
                # model never sees the command. New dict, don't mutate caller's.
                # replace_typed_text keeps any image/document blocks alongside.
                if _d.stripped_query is not None:
                    user_message = {
                        **user_message,
                        "content": replace_typed_text(
                            user_message.get("content", ""), _d.stripped_query
                        ),
                    }
                    typed_text = _d.stripped_query
            else:
                logger.warning("router picked unknown profile %r; staying on pin %r",
                               _d.profile, pin_id)
        except Exception as e:
            # Surface failure in the routing event ("error" != "pin") so a
            # broken router under ROUTER_ENABLED=true is diagnosable, not
            # silently mistaken for the router being off.
            logger.warning("router failed, staying on pin %r: %s", pin_id, e)
            # persona_id, NOT pin_id. pin_id is None by design under auto-route
            # (it means "the user pinned nothing"), but persona_id is persisted
            # on the message row and bound to current_persona, so falling back
            # to it wrote NULL and left no trace of which profile answered.
            # That is why the bug above went two months without being noticed.
            # Take the id from the persona we are actually about to run.
            persona = pin_persona
            persona_id = pin_persona.get("id") or persona_id
            routing_method = "error"

    # Bind per-request context for MCP tool dispatch (e.g. search_user_docs).
    current_user_email.set(user_email)
    current_conversation_id.set(conversation_id)
    # Logging + tool scoping pick up the ROUTED profile via this ContextVar
    # (Q5: the routed profile's allowlist applies, not the pin's).
    current_persona.set(persona_id)
    # The model serving this turn's main loop (Phase 3.4): the mapped
    # orchestrator for this routed profile, or the default backbone.
    turn_model = llm_roles.orchestrator_for(persona_id, persona)
    current_turn_model.set(turn_model)
    # Routing decision SSE — emitted before the first model call so the
    # frontend + routing eval can read the active profile. Replaces the
    # retired persona_changed/delegated events (A4).
    yield _sse("routing", {
        "profile": persona_id,
        "pin": pin_id,
        "method": routing_method,
        "confidence": round(routing_confidence, 3),
        "orchestrator": turn_model.profile.slug,
        "decides": turn_model.decides,
    })
    # Deferred-tool unlock set (P1 #7). Fresh per request: tool_search
    # adds discovered tools here and _openai_tools_schema unions them
    # into the schema for the rest of the request.
    current_unlocked_tools.set(set())
    # Bug 4b (2026-06-01): URL allowlist for web_fetch. Seeded later
    # from the conversation's prior tool_calls + the current user
    # message's text. web_search adds new URLs in place as it runs;
    # web_fetch consults the set before any HTTP call.
    current_search_urls.set(set())
    # Project context (§21): bind the project_id so search_user_docs
    # auto-scopes via contextvar. Ephemeral chats never have a project,
    # so the contextvar stays None in that branch.
    current_project_id.set(
        (project or {}).get("id") if not ephemeral else None
    )
    # §28: tag-scoped search. Frontend maps `#zeitler` / `#nmr` chips to
    # the request body's `tags` field; paper_search and deep_research
    # read current_query_tags ContextVar to scope Qdrant queries.
    #
    # We defer the ContextVar set until AFTER conversation resolution
    # below — for existing conversations with no body tags, we fall
    # back to the conversation's persisted `default_tags` (§28
    # follow-up). `effective_tags` picks the right one.
    normalized_tags = _normalize_query_tags(query_tags)
    effective_tags: Optional[list[dict]] = normalized_tags

    # Persona system prompt + all ambient blocks (profile, memory,
    # artifacts, project, current date, agents, capabilities).
    # A3: base voice from the PIN, task fragment from the ROUTED profile.
    # When routed == pin, compose() reconstructs the pin's original prompt.
    # Source ledger (SOURCE-LEDGER-PLAN.md): the ids the model cites by.
    ledger: Optional[source_ledger.Ledger] = None
    if source_ledger.enabled():
        try:
            ledger = await source_ledger.Ledger.load(None if ephemeral else conversation_id)
        except Exception:
            logger.exception("source ledger load failed; starting empty")
            ledger = source_ledger.Ledger()
        _uc = user_message.get("content")
        ledger.add_user_dois(_uc if isinstance(_uc, str) else " ".join(
            p.get("text") or "" for p in _uc or [] if isinstance(p, dict)))

    system_prompt = await _build_full_system_prompt(
        persona=pin_persona,
        routed_persona=persona,
        user_email=user_email,
        conversation_id=conversation_id,
        ephemeral=ephemeral,
        project=project,
        ledger=ledger,
    )

    # §28: active-tags block is injected further down, AFTER conversation
    # resolution, because `effective_tags` depends on the conversation's
    # persisted default_tags. See the block marker further below.

    sampling = persona_module.sampling_params(persona)

    # --- 1. Resolve the conversation ---
    is_new = False
    conversation: Optional[dict]
    _reg_stream = stream_registry.registry.get(stream_id) if stream_id else None
    if ephemeral:
        # Synthesise an in-memory conversation. History comes from the
        # request body (frontend echoes prior turns) since nothing is stored.
        synthetic_history: list[dict] = []
        for i, m in enumerate(prior_messages or []):
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            content = m.get("content")
            if role not in ("user", "assistant") or not isinstance(content, str):
                continue
            synthetic_history.append({
                "role": role,
                "content": content,
                "index_in_conversation": i,
            })
        conversation = {
            "id": f"ephemeral-{uuid.uuid4().hex[:12]}",
            "user_email": user_email,
            "persona_id": persona_id,
            "title": None,
            "summary": None,
            "summary_through_index": None,
            "messages": synthetic_history,
        }
        is_new = True
    elif conversation_id:
        conversation = await chat_store.get_conversation(conversation_id, user_email)
        if conversation is None:
            yield _error_sse("Conversation not found")
            return
    else:
        # §28 follow-up: persist the first request's tags as the
        # conversation's default_tags so future turns that omit `tags`
        # still get scoped. `normalized_tags` may be None here — in
        # that case nothing is persisted and default_tags stays NULL.
        created, _stopped = await _write_whole(chat_store.create_conversation(
            user_email,
            stored_persona_id,   # user-facing identity (munin/profile), NOT the
                                 # routed profile, so reopening re-routes per turn
            title=None,
            default_tags=normalized_tags,
        ))
        # Background turns: backfill the registry stream's conversation_id.
        # For a NEW conversation the Stream was constructed before this id
        # existed (the POST body has none), so without this the
        # `active_stream` / `generating` lookups never match first-message
        # turns: exactly the close-tab-on-first-question case. At once, so
        # that a turn stopped from here on knows its chat.
        if _reg_stream is not None and _reg_stream.conversation_id is None:
            _reg_stream.conversation_id = created["id"]
        if _stopped:
            raise _stopped
        conversation = await chat_store.get_conversation(created["id"], user_email)
        is_new = True
        # §21: if the caller asked to file this brand-new conversation
        # into a project, do it now so the project context block (and
        # the per-turn project_id contextvar set further down) both
        # see the correct workspace. We've already validated the
        # project belongs to the user in api_chat_completions, so a
        # failure here is a race condition and we just log and
        # proceed (the conversation remains unfiled).
        if file_into_project_id and conversation is not None:
            try:
                filed = await project_store.file_conversation(
                    project_id=file_into_project_id,
                    conversation_id=conversation["id"],
                    user_email=user_email,
                )
                if filed is not None:
                    conversation["project_id"] = file_into_project_id
            except Exception as e:
                logger.warning("auto-file new conversation failed: %s", e)

    assert conversation is not None
    # Now that we know the concrete id, re-bind the MCP context var.
    current_conversation_id.set(conversation["id"])
    await own_model.begin(conversation["id"], user_email,
                          has_history=any(m.get("role") != "user" for m in conversation.get("messages") or []))

    # §28 follow-up: fold conversation default_tags into effective_tags.
    # Body tags (when present) win; otherwise inherit the persisted
    # default. Ephemeral conversations never have default_tags (no
    # persistence layer), so ephemeral → body tags only.
    if not ephemeral:
        effective_tags = _resolve_effective_tags(
            normalized_tags, conversation.get("default_tags")
        )
    if not packs.has("scope_tags"):
        effective_tags = None       # kept in the chat, without a corpus to scope
    current_query_tags.set(effective_tags)

    # §28: active-tags block. Injected on every turn that has tags so
    # the model can (a) honestly answer "what knowledge is attached"
    # and (b) cite the scope in its final prose. No PII in the block,
    # so it's fine for ephemeral mode too.
    active_tags_block = build_active_tags_block(effective_tags)
    if active_tags_block:
        system_prompt = f"{system_prompt}\n\n{active_tags_block}"
    if voice:
        system_prompt = f"{system_prompt}\n\n{VOICE_NOTE}"

    yield _sse(
        "conversation",
        {
            "id": conversation["id"],
            "title": conversation.get("title"),
            "is_new": is_new,
            "ephemeral": ephemeral,
            # P1 #10: lets the frontend persist + resume via Last-Event-ID
            # on disconnect or browser refresh. None on legacy callers.
            "stream_id": stream_id,
        },
    )

    # --- 2. RAG is model-driven ---
    # The main model has paper_search / semantic_scholar_search / web_search /
    # search_user_docs as MCP tools and picks them itself. We no longer run
    # a deterministic paper_search before the first turn — that forced every
    # message to hit the paper corpus even for "what day is it today" style
    # prompts and surprised the user with irrelevant RAG context. The
    # `rag_config` argument is accepted for backwards-compat but ignored.
    _ = rag_config  # kept in signature for API stability
    rag_context: Optional[dict] = None

    # --- 3. Multimodal resolution (§5) ---
    # If the user's trailing message contains image_url content blocks,
    # resolve them to concrete data URLs, funnel inline pastes to the
    # documents store on persistent chats, and collect attachment
    # metadata for the chat_store row. Text-only content passes through
    # as-is. Errors are surfaced as an SSE error frame and the stream
    # terminates so the frontend can show the 400-style reason.
    raw_content = user_message.get("content", "") if saved_message is None else ""
    try:
        resolved_content, user_attachments = await _resolve_user_content_images(
            content=raw_content,
            user_email=user_email,
            conversation_id=conversation["id"],
            ephemeral=ephemeral,
        )
    except vision.VisionError as exc:
        yield _error_sse(str(exc))
        return

    # Derive the text-only form once so it can be persisted in the
    # messages.content column (which is FTS5-indexed and therefore
    # must stay a flat string). The full resolved_content goes to vLLM.
    # RESOLVED, not raw: this deliberately includes an attached document's
    # inlined body so the document stays searchable and survives a reload.
    # `typed_text` above is the other half of the pair, see content_text().
    persisted_text = (content_text(resolved_content) if saved_message is None
                      else saved_message["content"])

    # --- 4. Persist the user message ---
    # The ids the saved rows got, returned in `done` so the client can name
    # them later (Retry and Edit send `replace_from`).
    saved_ids: dict[str, str] = {}
    # Calls the user approved and the server ran since the last answer. They
    # count as earlier calls of this chat, and as reason to say it is done.
    told_calls: list[dict] = []
    if saved_message is not None:
        saved_ids["user"] = saved_message["id"]
        told_calls = saved_message.get("tool_calls") or []
        conversation["messages"] = [
            m for m in conversation["messages"]
            if m["index_in_conversation"] < saved_message["index_in_conversation"]]
        new_msg = {"role": "user", "content": chat_context._augment_with_attachments(saved_message)}
    elif not ephemeral:
        _saved_user, _stopped = await _write_whole(chat_store.add_message(
            conversation_id=conversation["id"],
            role="user",
            content=persisted_text,
            attachments=user_attachments or None,
            persona=persona_id,
        ))
        if _reg_stream is not None:
            _reg_stream.question_saved = True
        if _stopped:
            raise _stopped
        if _saved_user:  # a test stub may return nothing
            saved_ids["user"] = _saved_user["id"]
            await action_store.withdraw_pending(conversation["id"], user_email)
        # Reload so the new message is part of the context assembly.
        conversation = await chat_store.get_conversation(conversation["id"], user_email)
        assert conversation is not None
        # The user message is already persisted and included in
        # conversation.messages. Pop it back off so assemble_context doesn't
        # double-count it. We replace the persisted string content with
        # the multimodal content on the way to vLLM so the model sees
        # the images on this turn (one-shot).
        if conversation["messages"]:
            conversation["messages"].pop()
        new_msg = {
            "role": "user",
            "content": resolved_content if resolved_content else persisted_text,
        }
    else:
        # Ephemeral: history is already in conversation["messages"] from the
        # synthetic build above; nothing to persist or reload.
        new_msg = {
            "role": "user",
            "content": resolved_content if resolved_content else persisted_text,
        }

    # Bug 4b (2026-06-01): seed the web_fetch URL allowlist from the
    # conversation's prior tool results AND from the current user
    # message's text. The set lives in `current_search_urls` and is
    # also updated in place by web_search and by _run_tool_calls (every
    # tool result's URLs, as it returns). Scope is whole-conversation
    # so URLs surfaced in earlier turns remain fetchable; error results
    # and argument echoes never count.
    found_urls = ledger.web_urls() if ledger is not None else set()
    if not ephemeral and any(m.get("role") == "assistant" for m in conversation.get("messages") or []):
        try:
            import research_store
            found_urls |= await research_store.read_urls(conversation["id"])
        except Exception:
            logger.exception("research addresses not loaded; the model has to search for them again")
    # A result message's calls are earlier calls, though it is this turn's input.
    earlier_messages = (conversation.get("messages") or []) + ([saved_message] if saved_message else [])
    _seed_search_urls(
        earlier_messages,
        persisted_text,
        current_search_urls.get(),
        found_urls,
    )
    # Artifact URLs earlier turns' tools produced, for the phantom-URL audits.
    prior_artifact_urls = _conversation_artifact_urls(earlier_messages)
    # The retyping hint fires at most once per file and column per turn.
    if not ephemeral and conversation.get("id"):
        try:
            from mcp.tools import sandbox as _sandbox_tool
            _sandbox_tool.new_turn(conversation["id"])
        except Exception as e:  # never fail a turn over a hint
            logger.info("retype new_turn skipped: %s", e)
    # Skills (MUNIN_SKILLS, off by default): the harness picks them from the
    # attachments and the message; tool calls later in the turn add more.
    # Before the schema is sized, since a note unlocks `guide`.
    skills_turn = skills.TurnSkills()
    # Hand-off hints (MUNIN_HANDOFF_HINTS, off by default): web_search URLs
    # seen this turn and the ones already hinted.
    handoff_turn = handoff_hints.TurnHandoffs()
    # Set for a saved chat only: there an external tool can ask the user.
    action_scope = None if ephemeral else ActionScope(
        user_key=user_email, conversation_id=conversation["id"], held=[])
    if skills.enabled():
        new_msg = skills.apply_turn_start(
            new_msg, conversation.get("id"), user_attachments, typed_text,
            skills_turn, current_unlocked_tools.get())

    # --- Save-always wrapper (chat 3951063c, 2026-05-08) ---
    # Persist the assistant turn no matter how this function exits:
    # normal completion, unhandled exception, or GeneratorExit thrown
    # by the consumer (FastAPI break-on-disconnect at main.py:1297).
    # GeneratorExit derives from BaseException so it would bypass any
    # `except Exception:` guard; the only mechanism that catches it
    # is `try:`/`finally:` -- hence this wrapper. Without it, a user
    # closing the tab after seeing the "stream interrupted" banner
    # caused the assistant turn to vanish from the saved transcript.
    assistant_persisted = False
    final_content = ""
    final_thinking = ""
    final_tool_calls: list[dict] = []
    finish_reason: Optional[str] = None
    had_stream_error: Optional[str] = None
    # P1 #12 chat-turn outcome label. Default to "error" so that an
    # unhandled exception path (we crash before classifying) is visible
    # in the metric instead of silently counted as a success.
    terminal_reason: str = "error"
    # The current turn's stream accumulator + a flag for whether its
    # content has been folded into final_content/final_thinking.
    # Hoisted here (not loop-local) so the save-always finally can read
    # them directly without locals() introspection, even when the
    # function raises before the streaming loop runs.
    acc: Optional[_StreamAccumulator] = None
    acc_transferred = True
    # Per-request token usage aggregator. Every vLLM call site folds its
    # usage into this dict via record_usage(purpose, ...). The done event
    # emits the aggregated totals (gateway-shaped) plus the per-purpose
    # map. Bound here so it covers everything including the helpers
    # invoked from assemble_context (history summarisation).
    usage_agg: dict[str, dict] = {}
    usage_token = current_usage_aggregator.set(usage_agg)
    model_tally: dict[str, int] = {}
    model_tally_token = current_model_tally.set(model_tally)
    model_usage: dict[str, dict] = {}
    model_usage_token = current_model_usage.set(model_usage)
    try:
        turn_schema_tokens = chat_context.tools_schema_tokens(_openai_tools_schema(persona))
        messages, compact_info = await chat_context.assemble_context(
            conversation=conversation,
            new_message=new_msg,
            system_prompt=system_prompt,
            rag_context=rag_context,
            ephemeral=ephemeral,
            active_persona_id=persona_id,
            schema_tokens=turn_schema_tokens,
        )
        # Index of the user's new message: everything before it (after the
        # system prompt) is earlier turns, everything after is this turn's
        # tool loop. _stream_vllm_once may leave earlier turns out of a call
        # when the context fills (CONTEXT-OVERFLOW-PLAN.md, Step 3).
        history_end = len(messages) - 1
        # P2 #22: emit a compact_boundary SSE so the UI can render a
        # visible "earlier N messages summarised" divider in the chat
        # log. Fires whether the summary was generated this turn
        # (is_fresh=True) or reused from a prior background prefetch
        # (is_fresh=False) — either way the user should see the
        # boundary in their transcript.
        if compact_info is not None:
            yield _sse("compact_boundary", compact_info)

        # --- 5. Streaming loop with tool execution ---
        final_content = ""
        final_thinking = ""
        final_tool_calls: list[dict] = []
        finish_reason: Optional[str] = None

        # Per-persona tool-use turn budget (P1 #16): research personas
        # doing deep multi-call exploration want more than a chat
        # persona. personas.max_turns clamps to [1, 30].
        MAX_TURNS = persona_module.max_turns(persona)
        # Exhaustion strategy (reported 2026-07-02 as "the stream keeps
        # breaking off and I have to restart it"). A long agentic task that
        # runs out of turns used to force a wrap-up and stop, and because the
        # `done` event looked identical to a clean finish, the user assumed
        # the stream broke and nudged it with "keep going". We now grant ONE
        # automatic budget extension so the model can finish work that
        # legitimately needs more tool rounds, and if it STILL exhausts the
        # doubled budget we fall back to the client-side Continue affordance
        # (terminal_reason == "max_turns" in the `done` event).
        AUTO_CONTINUE_EXTENSIONS = 1
        turn_budget = MAX_TURNS * (AUTO_CONTINUE_EXTENSIONS + 1)
        # Cumulative tool calls across this message's agentic loop; the
        # MAX_TOOL_CALLS_PER_MESSAGE backstop trips the wrap-up when exceeded.
        total_tool_calls = 0
        # Verbatim-rerun guard (_repeated_call_skips): the last executed call
        # as (key, result, number) and the count of blocked reruns.
        last_call: Optional[tuple] = None
        blocked_repeats = 0
        # Set when the guard or the call cap ends the loop early: the next
        # round is the save round (SAVE_ROUND_TOOLS), then the wrap-up.
        save_round_next = False
        # The named-file nudge (NAMED_FILE_MESSAGE): set when the turn ended
        # normally without a file the user named. The next round is a save
        # round with that message; the answer already written is kept, the
        # save round's text is narration of its tool call (or dropped), and
        # no wrap-up follows. Once per turn.
        nudge_name: Optional[str] = None
        nudge_answer: Optional[str] = None
        nudge_content_before = ""
        nudge_done = False
        # The lines that say what the user is asked to approve; set when the turn
        # ends with calls held for approval.
        asked_lines: list[str] = []
        # The answer: text of the final step (no tool calls) plus the wrap-up.
        # Text of steps that called tools is narration, kept on the step's
        # first tool call as step_text (TURN-RESULTS-PLAN.md).
        answer_raw = ""
        narration_in_log = False
        hit_turn_cap = True  # assume exhaustion unless we break cleanly below
        # Set by the loop body when a vLLM stream error or empty response forces
        # us to abandon the current turn. Triggers the partial-state persistence
        # path below (§6) instead of returning silently. Losing partial state on
        # error was the cause of the "vanishing agent" symptom in chat 676a3238
        # on 2026-05-05, where the user saw a sub-agent tool fire and run,
        # but a vLLM "Error in input stream" on the follow-up summarisation turn
        # made the entire assistant message disappear from the saved transcript.
        had_stream_error: Optional[str] = None
        # Set when the context filled mid-turn: the wrap-up then runs from a
        # minimal prompt (CONTEXT-OVERFLOW-PLAN.md, Step 3b).
        context_full = False
        # `acc` / `acc_transferred` are hoisted above the try: block.
        # If GeneratorExit fires inside the inner async-for (client
        # disconnect during streaming), the per-turn transfer is skipped,
        # leaving partial content in `acc` only; the save-always finally
        # folds the remainder so we never lose tokens the user already saw.
        for turn in range(turn_budget):
            if _cancelled():
                logger.info(
                    "client disconnected during turn %d; stopping early",
                    turn,
                )
                hit_turn_cap = False
                break
            if turn == MAX_TURNS:
                # Crossed the persona's base budget while still calling tools;
                # the auto-continue extension is now in effect. Log once so
                # deep-task turn counts stay observable.
                logger.info(
                    "turn budget %d exhausted mid-task; auto-continuing up to "
                    "%d turns before offering the client Continue affordance",
                    MAX_TURNS, turn_budget,
                )
            acc = None
            stream_error: Optional[str] = None
            recovery_used_this_turn = False
            acc_transferred = False  # reset per-turn
            used_sandbox = any(tc.get("name") in SAVE_ROUND_TOOLS
                               for tc in final_tool_calls)
            is_save_round = used_sandbox and (save_round_next or turn == turn_budget - 1)
            nudge_round = is_save_round and nudge_answer is not None
            if is_save_round:
                logger.info("save round (turn %d of %d)%s", turn + 1, turn_budget,
                            f" for named file {nudge_name!r}" if nudge_round else "")
                messages.append({"role": "user", "content": (
                    NAMED_FILE_MESSAGE.format(name=nudge_name) if nudge_round
                    else SAVE_ROUND_MESSAGE)})

            # Consume one streaming pass. An *empty* completion (the
            # iterator yields nothing, so `acc` stays None, yet no error
            # fired) is usually transient: the model emitted an immediate
            # stop with no content/thinking/tool-call, a shape we saw right
            # after a tool-validation error knocked the model off its plan
            # (chat 5e27dfa4, 2026-06-16). That report (rpt_20260616) showed a
            # single retry wasn't always enough, and per the "vLLM produced no
            # output" post-mortem the engine is usually fine (200s in the
            # service log), so an empty pass is worth retrying more than once.
            # Retry the turn up to twice before giving up; bounded by range(3)
            # so it can never loop. A *hard* stream error is NOT retried here;
            # vllm_client already ran its own transient-error backoff before
            # surfacing it.
            for empty_attempt in range(3):
                acc = None
                stream_error = None
                if empty_attempt > 0:
                    logger.info(
                        "empty completion on turn %d; retry %d/2",
                        turn, empty_attempt,
                    )
                    yield _sse(
                        "retrying",
                        {
                            "attempt": empty_attempt,
                            "max_attempts": 2,
                            "delay_s": 0,
                            "reason": "empty_response",
                        },
                    )
                async for event_name, payload, accumulator in _stream_vllm_once(
                    messages=messages,
                    sampling=sampling,
                    enable_tools=True,
                    persona=persona,
                    history_end=history_end,
                    only_tools=SAVE_ROUND_TOOLS if is_save_round else None,
                ):
                    acc = accumulator
                    if (event_name == "error" and payload.get("reason")
                            == chat_context.CONTEXT_FULL_REASON):
                        # Not an error to show: the turn wraps up below.
                        context_full = True
                        continue
                    if event_name == "error":
                        stream_error = payload.get("message")
                        yield _sse("error", payload)
                        continue
                    if nudge_round and event_name == "token":
                        continue  # the answer is already written; see nudge_answer
                    yield _sse(event_name, payload)
                # Got output, or a hard error that owns its own handling
                # below; either way stop retrying. Only a clean-but-empty
                # pass falls through to attempt 1.
                if context_full or stream_error or acc is not None:
                    break

            if nudge_round and (context_full or stream_error or acc is None):
                # The named-file round failed: the answer stands as it was.
                logger.warning("named-file save round failed (%s); keeping the answer",
                               "context full" if context_full else stream_error or "no output")
                context_full = False
                acc = None
                acc_transferred = True
                hit_turn_cap = False
                answer_raw = nudge_answer or ""
                final_content = nudge_content_before
                nudge_done = True
                break

            if context_full:
                # Wrap up from what was done; the client gets the Continue
                # affordance (terminal_reason max_turns), not a raw 400.
                logger.warning(
                    "context full on turn %d; wrapping up from a minimal prompt",
                    turn,
                )
                if acc is not None:
                    final_thinking += acc.thinking
                    final_content += acc.content
                acc_transferred = True
                hit_turn_cap = True
                break

            if stream_error:
                had_stream_error = stream_error
                if acc is not None:
                    final_thinking += acc.thinking
                    final_content += acc.content
                acc_transferred = True
                hit_turn_cap = False
                break
            if acc is None:
                yield _error_sse("vLLM produced no output")
                had_stream_error = "vLLM produced no output"
                acc_transferred = True
                hit_turn_cap = False
                break

            final_thinking += acc.thinking
            final_content += acc.content
            acc_transferred = True
            record_usage("main_turn", acc.usage, acc.model)
            finish_reason = acc.finish_reason

            tool_calls = acc.finalized_tool_calls()

            # §14 prose-clarification fallback: qwen3-coder sometimes writes
            # clarification questions as prose text instead of calling the
            # ``ask_clarification`` tool, even with the strongest persona-level
            # instructions - it's a baked-in training bias ("tools are for
            # actions, prose is for talking to the user"). When that happens on
            # the FIRST turn of a user message, detect the prose pattern and
            # retry with tool_choice forced to ask_clarification. The forced
            # retry always produces a proper structured call because the model
            # absolutely knows how to use the tool - it just won't pick it on
            # its own. Restricted to turn==0 so we don't interfere with
            # follow-up turns where the model is mid-task.
            if (
                not tool_calls
                and turn == 0
                and _looks_like_prose_clarification(acc.content)
            ):
                forced = await _force_clarification_retry(
                    messages, sampling, persona=persona, history_end=history_end
                )
                if forced is not None:
                    tool_calls = [forced]
                    # Wipe the prose content we accumulated during the
                    # streamed first pass so the persisted assistant message
                    # shows the clarification fallback markdown instead of
                    # the rejected prose draft. The tokens have already been
                    # streamed to the client, so the frontend needs to drop
                    # its in-progress buffer when the ``clarification`` SSE
                    # event arrives (see FRONTEND-TASKS entry #10).
                    acc.content_parts.clear()
                    final_content = ""

            # Prose-action recovery: when the streaming pass produced no
            # tool calls but the model wrote a future-tense action promise
            # ("I'll compile and recompile it") or fabricated artifact URLs
            # without a backing tool call, force a non-streaming retry with
            # tool_choice="required". Catches the cbb006ff (2026-04-27)
            # failure shape: the model knows it needs to call compile_latex
            # (the thinking trace says so) but emits prose instead. Unlike
            # the clarification fallback above, this fires on ANY turn —
            # the failure can appear on follow-up modify-and-recompile
            # turns, not just turn 0. Single recovery attempt per turn.
            if not tool_calls and not recovery_used_this_turn:
                # Links to files made earlier in this turn (final_tool_calls)
                # or in earlier turns are real. Checking against [] made every
                # final answer that linked its own figure a "phantom", forced
                # another tool call and looped until the turn cap (lab
                # bug-fix live check, 2026-11-15: 84 forced retries in about
                # 10 turns of s3_bars).
                _, _phantoms_inline = audit_artifact_urls_in_content(
                    acc.content, final_tool_calls, prior_artifact_urls
                )
                phantom_trigger = bool(_phantoms_inline)
                prose_trigger = _looks_like_prose_action_promise(acc.content)
                # A reply that loops (the same paragraph or block twice or
                # more in a row) with no tool call is a failed step, not an
                # answer (s3_bars turn 7). One forced retry, then keep the
                # collapsed text (LAB-BUGFIX-PLAN.md Q4).
                repeat_trigger = (has_repeats(acc.content)
                                  or acc.finish_reason == "repetition")
                # A completed-tense claim that the side-panel document was
                # updated, with no document tool anywhere in the turn
                # (claim_audit.py; chat review 2026-12). No length cap: the
                # claim often opens a long answer.
                claim_trigger = "artifact" in claim_audit.claimed_actions(
                    acc.content, told_calls + final_tool_calls)
                if phantom_trigger or prose_trigger or repeat_trigger or claim_trigger:
                    trigger_label = (
                        "phantom_url" if phantom_trigger
                        else "prose_action_promise" if prose_trigger
                        else "claimed_action" if claim_trigger
                        else "repeated_reply"
                    )
                    logger.info(
                        "prose-action recovery firing "
                        "(trigger=%s, turn=%d, content_len=%d)",
                        trigger_label, turn, len(acc.content),
                    )
                    nudge = (
                        "Your previous response described what you were going "
                        "to do but did not actually call any tool. Call the "
                        "appropriate tool now to fulfil the user's request. "
                        "Do not write prose explaining your plan — emit the "
                        "tool call directly."
                    )
                    if claim_trigger and not (phantom_trigger or prose_trigger):
                        nudge = claim_audit.RETRY_NUDGE
                        observe_claimed_action("artifact", "retry")
                    elif repeat_trigger and not prose_trigger:
                        nudge = (
                            "Your previous response repeated the same text "
                            "and called no tool. Call the appropriate tool "
                            "now to fulfil the user's request."
                        )
                    if phantom_trigger:
                        nudge += (
                            " Note: any /api/artifacts/... URLs in your "
                            "previous response were not produced by a tool "
                            "call this turn and must not be referenced again "
                            "until a tool actually creates them."
                        )
                    recovered = await _force_required_tool_retry(
                        messages, sampling, nudge, persona=persona,
                        history_end=history_end,
                    )
                    recovery_used_this_turn = True
                    if recovered:
                        tool_calls = recovered
                        # NOTE: We deliberately do NOT clear acc.content /
                        # final_content here. Unlike the clarification
                        # fallback above (which replaces the prose entirely
                        # with a substitute card), the prose-action draft
                        # is a future-tense announcement that reads
                        # naturally followed by the recovered tool calls
                        # + their results. Keeping it preserves the live-
                        # streamed UX (user sees "I'll update..." then the
                        # tool card spins up) and keeps the persisted
                        # transcript coherent on reload.
                        for tc in tool_calls:
                            yield _sse(
                                "tool_call",
                                {
                                    "id": tc["id"],
                                    "name": tc["name"],
                                    "arguments": tc["arguments"],
                                },
                            )

            if not tool_calls and nudge_round:
                # The named-file round answered in text again: keep the first
                # answer (its tokens were not streamed).
                hit_turn_cap = False
                answer_raw = nudge_answer or ""
                final_content = nudge_content_before
                nudge_done = True
                break
            if not tool_calls:
                missing = None
                if not is_save_round and nudge_answer is None and turn < turn_budget - 1:
                    missing = unsaved_named_file(
                        typed_text, final_tool_calls,
                        _attached_names(user_message.get("content")))
                if missing:
                    logger.info("named-file nudge: %r was asked for and not written", missing)
                    nudge_name = missing
                    nudge_answer = acc.content
                    nudge_content_before = final_content
                    messages.append({"role": "assistant", "content": acc.content})
                    save_round_next = True
                    continue
                hit_turn_cap = False
                answer_raw = acc.content
                break

            # --- §14 ask_clarification intercept ---
            # If the model called ask_clarification, short-circuit the whole
            # turn: emit a single `clarification` SSE event with the full
            # card payload, persist an assistant message with a markdown
            # fallback, emit `done`, and return. We do NOT run any other
            # tool calls from the same turn (the decision was to honor
            # clarification and silently drop the rest), and we do NOT
            # invoke the wrap-up synthesis pass.
            clar_tc = next(
                (tc for tc in tool_calls if tc.get("name") == "ask_clarification"),
                None,
            )
            if clar_tc is not None:
                args = clar_tc.get("arguments") or {}
                normalised, err = clarification_tool.validate_clarification_payload(
                    args.get("what_i_understood"),
                    args.get("questions"),
                )
                if err is not None:
                    # qwen3 sometimes emits ``ask_clarification`` with malformed
                    # arguments under normal tool_choice="auto" sampling (e.g.
                    # ``questions`` as an object instead of a list, or an option
                    # list of size 1 or 7). Rather than bail the whole turn with
                    # an error SSE, fall through to the forced-retry path: it
                    # runs up to 3 attempts with fresh samplings and validates
                    # each, so a schema-valid call almost always drops out.
                    logger.warning(
                        "organic ask_clarification payload invalid "
                        "(%s); trying forced-retry fallback",
                        err,
                    )
                    forced = await _force_clarification_retry(
                        messages, sampling, persona=persona,
                        history_end=history_end,
                    )
                    if forced is None:
                        # Forced retry also failed. Don't break the turn — just
                        # drop the malformed clarification call so the existing
                        # prose content (if any) reaches the user as a normal
                        # response.
                        logger.warning(
                            "forced clarification retry also failed; "
                            "dropping malformed clarification and continuing"
                        )
                        tool_calls = [
                            tc for tc in tool_calls
                            if tc.get("name") != "ask_clarification"
                        ]
                        if not tool_calls:
                            hit_turn_cap = False
                            break
                        continue  # re-enter loop to run the remaining tool calls
                    clar_tc = forced
                    args = forced.get("arguments") or {}
                    normalised, err = clarification_tool.validate_clarification_payload(
                        args.get("what_i_understood"),
                        args.get("questions"),
                    )
                    if err is not None:
                        # Should be unreachable - force retry validates already.
                        logger.warning(
                            "forced-retry payload still invalid after "
                            "validation: %s",
                            err,
                        )
                        hit_turn_cap = False
                        break
                    # Wipe streamed prose so the persisted message is the
                    # card's markdown fallback, not the rejected draft.
                    acc.content_parts.clear()
                    final_content = ""

                fallback_md = clarification_tool.render_markdown_fallback(normalised)

                yield _sse(
                    "clarification",
                    {
                        "tool_call_id": clar_tc["id"],
                        "conversation_id": conversation["id"],
                        "what_i_understood": normalised["what_i_understood"],
                        "questions": normalised["questions"],
                    },
                )

                final_content += fallback_md
                final_tool_calls.append({
                    "id": clar_tc["id"],
                    "name": "ask_clarification",
                    "arguments": normalised,
                    "result": {"status": "awaiting_user_response"},
                    "duration_ms": 0,
                })

                if not ephemeral:
                    final_content = _clean_final_content(final_content)
                    _saved_clar = await chat_store.add_message(
                        conversation_id=conversation["id"],
                        role="assistant",
                        content=final_content,
                        thinking=final_thinking or None,
                        tool_calls=final_tool_calls or None,
                        rag_context=rag_context,
                        persona=persona_id,
                    )
                    if _saved_clar:  # a test stub may return nothing
                        saved_ids["assistant"] = _saved_clar["id"]
                    # Without this, the finally block's save-always re-persists
                    # the same turn (chat 9dd753e5, 2026-05-29: two assistant
                    # rows 12ms apart, second one carrying a spurious
                    # "stream interrupted" marker).
                    assistant_persisted = True

                    if not conversation.get("title"):
                        # Feed what_i_understood as the stand-in assistant
                        # response so clarification-first conversations get
                        # a title that reflects the user's intent rather
                        # than the clarification questions themselves.
                        try:
                            # typed_text, not the raw content: on an
                            # attachment turn that is a list and generate_title
                            # calls .strip() on it. See content_text().
                            title = await chat_context.generate_title(
                                typed_text,
                                normalised["what_i_understood"],
                            )
                            if title:
                                await chat_store.update_conversation(
                                    conversation_id=conversation["id"],
                                    user_email=user_email,
                                    title=title,
                                )
                                yield _sse(
                                    "conversation",
                                    {
                                        "id": conversation["id"],
                                        "title": title,
                                        "is_new": False,
                                        "stream_id": stream_id,
                                    },
                                )
                        except Exception as e:
                            logger.warning("Auto-title (clarification) failed: %s", e)

                yield _sse(
                    "done",
                    {
                        "usage": aggregate_totals(usage_agg),
                        "usage_by_purpose": usage_agg,
                        "finish_reason": "clarification",
                        "message_ids": saved_ids,
                    },
                )
                return

            # Execute all tool calls for this turn in parallel, with a side
            # channel queue so nested agent events can stream to the client
            # while the tools are still running.
            event_queue: asyncio.Queue = asyncio.Queue()
            SENTINEL = object()

            def _push(event_name: str, data: dict) -> None:
                event_queue.put_nowait(_sse(event_name, data))

            current_sse_emitter.set(_push)

            repeat_skips, next_last_call = _repeated_call_skips(
                tool_calls, last_call, total_tool_calls)
            if repeat_skips:
                blocked_repeats += len(repeat_skips)
                logger.info(
                    "blocked %d verbatim rerun(s) of the previous sandbox call "
                    "(%d this message)", len(repeat_skips), blocked_repeats,
                )

            async def _runner() -> list[dict]:
                try:
                    return await _run_tool_calls(
                        tool_calls,
                        persona_id=persona_id,
                        skip_results=repeat_skips,
                        scope=action_scope,
                    )
                finally:
                    # put_nowait is sync — safe to call after CancelledError
                    # in the inner await. The queue is unbounded so it never
                    # raises QueueFull.
                    event_queue.put_nowait(SENTINEL)

            run_task = asyncio.create_task(_runner())

            # When the client disconnects mid-tool, the watchdog in main.py
            # sets cancel_event. We translate that into an explicit
            # run_task.cancel() so a single long-running tool (run_python,
            # deep_research) doesn't hold a vLLM slot for its remaining
            # budget after the user is gone.
            cancel_listener: Optional[asyncio.Task] = None
            if cancel_event is not None:
                async def _cancel_on_event() -> None:
                    await cancel_event.wait()
                    if not run_task.done():
                        run_task.cancel()
                cancel_listener = asyncio.create_task(_cancel_on_event())

            try:
                while True:
                    item = await event_queue.get()
                    if item is SENTINEL:
                        break
                    yield item
                results = await run_task
                _log_calls_not_run(results)
            finally:
                # Always tear down both helpers. Reached on:
                #   - normal completion (run_task done → no-op)
                #   - GeneratorExit at the yield above (consumer closed us)
                #   - cancel_event firing mid-tool (CancelledError from
                #     await run_task)
                if cancel_listener is not None and not cancel_listener.done():
                    cancel_listener.cancel()
                    with contextlib.suppress(BaseException):
                        await cancel_listener
                if not run_task.done():
                    run_task.cancel()
                    with contextlib.suppress(BaseException):
                        await run_task
                current_sse_emitter.set(None)

            step_start = len(final_tool_calls)
            for res in results:
                final_tool_calls.append({
                    "id": res["id"],
                    "name": res["name"],
                    "arguments": next(
                        (tc["arguments"] for tc in tool_calls if tc["id"] == res["id"]), {}
                    ),
                    "result": res["result"],
                    "duration_ms": res["duration_ms"],
                })
                yield _sse("tool_result", res)

                # §22 Stage C: sandbox-generated files (run_python outputs,
                # compile_latex outputs) are registered in the unified
                # artifacts table by the tool itself, so the result dict
                # already carries a ``registered_artifact_id`` alongside
                # the legacy sandbox id. We just fan out an
                # `artifact_created` SSE event per artifact for the side
                # panel to pick up. The old standalone `artifact` SSE
                # event is deprecated and no longer fires (§22 Stage C
                # migration). §18 added compile_latex which reuses the
                # same payload shape - it returns a `.tex` artifact
                # always and a `.pdf` artifact on success, both via the
                # same `artifacts` list.
                # edit_python and compute run through run_python and return
                # the same artifact list (before 2026-11 only run_python and
                # compile_latex emitted this, so edited plots never reached
                # the side panel live).
                if tool_traits.lists_files(res.get("name")):
                    tool_result = res.get("result") or {}
                    for art in (tool_result.get("artifacts") or []):
                        registered_id = art.get("registered_artifact_id")
                        if not registered_id:
                            continue  # registration failed; nothing to emit
                        yield _sse(
                            "artifact_created",
                            {
                                "id": registered_id,
                                "source": art.get("source") or "sandbox_generated",
                                "title": art.get("filename") or "unnamed",
                                "content_type": art.get("content_type"),
                                "filename": art.get("filename"),
                                "size_bytes": art.get("size_bytes"),
                                "external_url": art.get("external_url"),
                                "version": art.get("version") or 1,
                                "sha256": art.get("sha256"),
                                "conversation_id": tool_result.get("conversation_id"),
                                "tool_call_id": res["id"],
                            },
                        )

                # §22: versioned-document artifacts. Shared event type with
                # the sandbox registrations above - both model-written and
                # sandbox-generated artifacts use `artifact_created` (Stage
                # C unification). Only emitted on successful tool results.
                # Tools that spread an artifact record into their result and
                # so need the artifact_created event pushed to the frontend.
                # Without a tool's name here its artifact is stored but never
                # rendered, which looks like the widget is broken.
                if res.get("name") in tool_traits.RECORD_TOOLS:
                    tr = res.get("result") or {}
                    if isinstance(tr, dict) and not tr.get("error"):
                        yield _sse(
                            "artifact_created",
                            {
                                "id": tr.get("id"),
                                "source": tr.get("source") or "model_written",
                                "title": tr.get("title"),
                                "content_type": tr.get("content_type"),
                                "language": tr.get("language"),
                                "version": tr.get("version"),
                                "conversation_id": tr.get("conversation_id"),
                                "tool_call_id": res["id"],
                            },
                        )
                elif res.get("name") == "update_artifact":
                    tr = res.get("result") or {}
                    if isinstance(tr, dict) and not tr.get("error"):
                        yield _sse(
                            "artifact_updated",
                            {
                                "id": tr.get("id"),
                                "source": tr.get("source") or "model_written",
                                "title": tr.get("title"),
                                "version": tr.get("version"),
                                "change_summary": tr.get("change_summary"),
                                "created_by": tr.get("created_by"),
                                "conversation_id": tr.get("conversation_id"),
                                "tool_call_id": res["id"],
                                "applied_hunks": tr.get("applied_hunks"),
                                "edits_applied": tr.get("edits_applied"),
                                "lines_added": tr.get("lines_added"),
                                "lines_removed": tr.get("lines_removed"),
                                "base_version": tr.get("base_version"),
                            },
                        )

            if action_scope and action_scope.held:
                # The turn ends here, as for ask_clarification: the model goes on
                # when it knows what became of the calls. The step's text is the
                # answer, sent again because the client moved it into the log.
                hit_turn_cap = False
                asked_lines = [_asked_line(h.tool) for h in action_scope.held]
                answer_raw = (nudge_answer if nudge_round else acc.content) or ""
                answer_raw = (answer_raw.rstrip() + "\n\n" + "\n".join(asked_lines)).lstrip()
                if nudge_round:
                    final_content = nudge_content_before
                yield _sse("token", {"content": answer_raw})
                break

            # This step's text was written before its tool calls: narration,
            # not the answer. Results replaced by these calls collapse.
            if len(final_tool_calls) > step_start and (acc.content or "").strip():
                final_tool_calls[step_start]["step_text"] = acc.content
            for _sup in turn_results.supersede(final_tool_calls, step_start):
                logger.info("result %s superseded by %s", _sup["artifact_id"], _sup["superseded_by"])
                yield _sse("artifact_superseded", _sup)

            # Append the assistant turn (with tool_calls) and each tool result to
            # the message list so vLLM can continue generating.
            messages.append({
                "role": "assistant",
                "content": acc.content or "",
                "tool_calls": [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(tc["arguments"]),
                        },
                    }
                    for tc in tool_calls
                ],
            })
            _handoffs: dict = {}
            if handoff_hints.enabled():
                _handoffs = handoff_hints.after_tools(
                    tool_calls, results, handoff_turn, turn_model.decides,
                    lambda: any((t.get("function") or {}).get("name") == "source"
                                for t in _openai_tools_schema(persona)))
            for res in results:
                _n_before = len(ledger.entries) if ledger is not None else 0
                # Annotate the full result (the ledger keeps all metadata),
                # then hand the model the lean copy (Phase 2.1).
                _content = truncate_tool_result(lean_result(
                    res.get("name") or "",
                    ledger.annotate(res["result"], int(time.time())) if ledger is not None
                    else res["result"]))
                _content = outside_text.tool_content(res.get("name") or "", _content)
                # The first ids of a turn that started without a sources
                # block bring the citing rule with them (Ledger.block).
                _note = ledger.rule_note(_n_before) if ledger is not None else None
                if res["id"] in _handoffs:
                    _note = f"{_note}\n\n{_handoffs[res['id']]}" if _note else _handoffs[res["id"]]
                messages.append({
                    "role": "tool",
                    "tool_call_id": res["id"],
                    "content": f"{_content}\n\n{_note}" if _note else _content,
                })
            if skills.enabled():
                skills.apply_after_tools(
                    messages, conversation.get("id"), user_attachments, typed_text,
                    final_tool_calls, skills_turn, current_unlocked_tools.get())

            # §3 plot-critique feedback loop: if any of the results were
            # run_python calls that produced image artifacts, inject a
            # synthetic user turn carrying the image so the model can look
            # at its own output and decide whether to iterate. vision.py
            # fetches the bytes from the sandbox sidecar and returns a
            # multimodal content block; we append it to the message list so
            # the next vLLM iteration sees it. No-op if the results had no
            # image artifacts.
            try:
                followup = await vision.build_tool_result_followup(
                    tool_results=results,
                    conversation_id=conversation["id"],
                )
            except Exception as e:
                logger.warning("vision feedback loop failed: %s", e)
                followup = None
            if followup is not None:
                messages.append(followup)

            # §5 view_attachment follow-up: if the model called
            # view_attachment, inject the referenced image(s) as a separate
            # synthetic user message (parallel to the sandbox feedback loop
            # above). We run this AFTER the sandbox followup so a turn that
            # happens to do both ends up with run_python artifacts first
            # and re-viewed attachments second in the context.
            try:
                view_followup = await vision.build_view_attachment_followup(
                    tool_results=results,
                    user_email=user_email,
                )
            except Exception as e:
                logger.warning("view_attachment followup failed: %s", e)
                view_followup = None
            if view_followup is not None:
                messages.append(view_followup)

            # Over-tooling backstop: cap the CUMULATIVE tool calls this message.
            # Prompt bounds proved insufficient (harness eval 2026-07-09), so this
            # is a hard ceiling. hit_turn_cap is still True here (this turn made
            # tool calls, so the no-tool-calls path that clears it did not run),
            # so breaking routes into the wrap-up synthesis below: the model is
            # told to answer with what it has. The user can Continue for more.
            if next_last_call is not None:
                # Attach the result of the call that last_call now names, so a
                # rerun after a timeout or infrastructure error is allowed.
                if next_last_call[1] is None:
                    idx = next_last_call[2] - total_tool_calls - 1
                    res_by_id = {r["id"]: r["result"] for r in results}
                    if 0 <= idx < len(tool_calls):
                        next_last_call = (
                            next_last_call[0],
                            res_by_id.get(tool_calls[idx]["id"]),
                            next_last_call[2],
                        )
                last_call = next_last_call
            total_tool_calls += len(tool_calls)
            if nudge_round:
                # The named-file round ran its tools: the first answer is the
                # answer, sent again so the live bubble shows it (the client
                # moved it into this step's narration on the tool_call).
                hit_turn_cap = False
                answer_raw = nudge_answer or ""
                final_content = nudge_content_before
                nudge_done = True
                if answer_raw:
                    yield _sse("token", {"content": answer_raw})
                break
            if is_save_round:
                break  # the save round ran; the wrap-up answers
            if turn == turn_budget - 3:
                for m in reversed(messages):
                    if m.get("role") == "tool" and isinstance(m.get("content"), str):
                        m["content"] += ROUNDS_LEFT_NOTE
                        break
            stop_reason = None
            if blocked_repeats >= MAX_BLOCKED_REPEATS:
                logger.info(
                    "%d verbatim reruns blocked - forcing wrap-up", blocked_repeats,
                )
                stop_reason = "guard"
            elif total_tool_calls >= MAX_TOOL_CALLS_PER_MESSAGE:
                logger.info(
                    "tool-call budget reached (%d >= %d, persona=%s) - forcing wrap-up",
                    total_tool_calls, MAX_TOOL_CALLS_PER_MESSAGE, persona_id,
                )
                stop_reason = "call_cap"
            if stop_reason:
                if (any(tc.get("name") in SAVE_ROUND_TOOLS for tc in final_tool_calls)
                        and turn < turn_budget - 1):
                    save_round_next = True
                    continue
                break

        # --- 5b. Wrap-up: force a final synthesis if the loop exhausted its
        # turn budget, OR the last turn produced no real content. The empty-last-
        # turn case is important: the model sometimes emits only a "let me look
        # up X..." preamble on turn N, then stalls with a zero-content turn
        # N+1 (no tool_calls, no text), which naturally breaks the loop. We
        # must detect that and force a synthesis — checking `final_content`
        # (cumulative) would miss it because the preamble already populated
        # final_content on turn N.
        last_turn_content = (acc.content if acc is not None else "").strip()
        # Skip the wrap-up synthesis on a stream error: vLLM is broken right
        # now, so calling it again to rewrite the final answer would almost
        # certainly fail too, and the second failure would either overwrite or
        # truncate the partial state we already captured. Persist what we have.
        if _cancelled():
            # Turn was cancelled (Stop, background cap, or runaway
            # guard) — don't burn another vLLM slot on a synthesis no
            # one is waiting for. Save-always finally still runs.
            logger.info(
                "turn cancelled before wrap-up; skipping synthesis",
            )
        elif context_full and not had_stream_error:
            wrap_up_messages = chat_context.minimal_wrap_up_messages(
                messages, history_end, final_content)
            wrap_acc = None
            async for event_name, payload, accumulator in _stream_vllm_once(
                messages=wrap_up_messages,
                sampling=sampling,
                enable_tools=False,
                purpose="chat_wrap_up",
            ):
                wrap_acc = accumulator
                yield _sse(event_name, payload)
            if wrap_acc is not None:
                final_thinking += wrap_acc.thinking
                final_content += wrap_acc.content
                answer_raw += wrap_acc.content
                record_usage("wrap_up", wrap_acc.usage, wrap_acc.model)
                finish_reason = wrap_acc.finish_reason or finish_reason
            if not final_content.strip():
                final_content = f"_({chat_context.CONTEXT_FULL_MESSAGE})_"
        elif ((hit_turn_cap or not last_turn_content) and not had_stream_error
              and not nudge_done and not asked_lines):
            wrap_up_messages = list(messages) + [
                {
                    "role": "user",
                    "content": (
                        "You have reached your tool-use budget. Based on the "
                        "tool results you have gathered so far, write your "
                        "final answer to the user now. Do not call any more "
                        "tools. Be specific and cite sources (DOIs, URLs) from "
                        "the tool results where possible. Reply in plain "
                        "Markdown, no XML tags."
                        + (WRAP_UP_VALUES_LINE
                           if any(tc.get("name") in SAVE_ROUND_TOOLS
                                  for tc in final_tool_calls) else "")
                    ),
                }
            ]

            wrap_budget = _wrap_up_thinking_budget(
                acc.finish_reason if acc is not None else None, last_turn_content)
            if wrap_budget:
                logger.info("last call ran out of tokens with no text; "
                            "wrap-up thinking capped at %d", wrap_budget)
            wrap_acc: Optional[_StreamAccumulator] = None
            async for event_name, payload, accumulator in _stream_vllm_once(
                messages=wrap_up_messages,
                sampling=sampling,
                enable_tools=False,
                purpose="chat_wrap_up",
                thinking_budget=wrap_budget,
            ):
                wrap_acc = accumulator
                if event_name == "error":
                    yield _sse("error", payload)
                    continue
                # `tool_call` frames can't happen here because enable_tools=False,
                # but we pass everything else (thinking/token) straight through.
                yield _sse(event_name, payload)

            if wrap_acc is not None:
                wrap_content = wrap_acc.content
                if has_repeats(wrap_content) or wrap_acc.finish_reason == "repetition":
                    # The wrap-up looped (s3_bars turn 5: five copies of one
                    # block). Retry once with a frequency penalty; keep the
                    # collapsed text if the retry fails or loops too. The
                    # client already streamed the first try, so the fix shows
                    # on reload (the persisted copy is authoritative).
                    retried = await _wrap_up_repeat_retry(wrap_up_messages, sampling)
                    if retried:
                        wrap_content = retried
                final_thinking += wrap_acc.thinking
                final_content += wrap_content
                answer_raw += wrap_content
                record_usage("wrap_up", wrap_acc.usage, wrap_acc.model)
                finish_reason = wrap_acc.finish_reason or finish_reason

        # Drop stray <answer> tags and collapse looped paragraphs before the
        # audits and the save (LAB-BUGFIX-PLAN.md F5).
        final_content = _clean_final_content(final_content)

        # Narration to the work log, the answer stays the message
        # (TURN-RESULTS-PLAN.md). Not on a stream error: that save shows
        # everything up to the break, as before.
        narration_in_log, _ = turn_results.answer_and_narration(
            [(e.get("id"), e.get("step_text") or "") for e in final_tool_calls], answer_raw)
        if asked_lines:
            narration_in_log = True   # the client has moved the steps' text there
        if had_stream_error or _cancelled():
            narration_in_log = False
        if narration_in_log:
            final_content = _clean_final_content(answer_raw)
            for _e in final_tool_calls:
                if _e.get("step_text"):
                    _t = _clean_final_content(_e["step_text"])
                    _t, _ = audit_artifact_urls_in_content(_t, final_tool_calls, prior_artifact_urls)
                    _t, _ = audit_paper_urls_in_content(_t, final_tool_calls)
                    _e["step_text"] = _t
        else:
            for _e in final_tool_calls:
                _e.pop("step_text", None)

        # What the client has on screen. If the citation check or an audit
        # below changes the answer, the client gets the saved version live
        # (answer_revised) instead of only after a reload.
        _streamed_content = final_content
        _cite_notes = None
        _ledger_notes = None
        # The ledger's records are grounding too: the References the server
        # renders from them carry full author lists no tool result showed.
        # Built after enrich, which adds the Crossref author lists.
        if ledger is not None and not had_stream_error and not _cancelled():
            try:
                final_content, _typed = ledger.reconcile(final_content)
                await ledger.enrich([s for s in ledger.cited_ids(final_content) if s[0] == "S"])
                final_content, _ledger_notes = ledger.render(final_content)
                _ledger_notes.update(_typed)
            except Exception:
                logger.exception("source ledger render failed; answer left as written")
        _ledger_grounding = ("\n" + json.dumps([e.record for e in ledger.entries.values()],
                                                ensure_ascii=False, default=str)
                             if ledger is not None else "")
        if not had_stream_error and not _cancelled() and citecheck.mode() != "off":
            _, _ungrounded_pre, _ = audit_citation_claims_in_content(
                final_content, final_tool_calls,
                conversation_grounding_text({"messages": earlier_messages}) + _ledger_grounding,
            )
            final_content, _cite_notes = await citecheck.run(final_content, _ungrounded_pre)
            observe_citecheck(_cite_notes)
        if _ledger_notes is not None:
            _cite_notes = {**(_cite_notes or {}), "sources": _ledger_notes}

        # --- 6. Persist assistant message ---
        # Stream-error marker. When the loop bailed because vLLM yielded an
        # `error` event mid-stream, append a small italic note so the saved
        # transcript explains why the assistant turn cuts off where it does.
        # The tool calls that fired before the error are already in
        # `final_tool_calls` and will be persisted alongside this content.
        if had_stream_error:
            final_content = apply_stream_error_marker(final_content, had_stream_error)
        # Phantom-artifact-URL audit. If the model wrote a
        # `/api/artifacts/<uuid>/...` URL that wasn't produced by any tool
        # this turn, prepend a warning marker and log loudly. Persona
        # CORE RULES forbid this; the audit is a backstop so the saved
        # transcript carries an audit trail when the rule slips.
        final_content, _phantom_urls = audit_artifact_urls_in_content(
            final_content, final_tool_calls, prior_artifact_urls
        )
        if _phantom_urls:
            logger.warning(
                "phantom artifact URLs in conversation: %s",
                _phantom_urls,
            )
            observe_phantom_urls("artifact", len(_phantom_urls))
        # Phantom-paper-URL audit. Same backstop shape but for fabricated
        # `search.muninai.org/paper/<doi>/...` citations (chat a42384f0,
        # 2026-05-05: model invented a `[HPCS 2005](https://search.muninai
        # .org/paper/10.1109%2Fhpcs.2005.55/pdf)` link to support a wrong
        # technical claim, with no paper-tool call on the turn).
        final_content, _phantom_paper_urls = audit_paper_urls_in_content(
            final_content, final_tool_calls
        )
        if _phantom_paper_urls:
            logger.warning(
                "phantom paper URLs in conversation: %s",
                _phantom_paper_urls,
            )
            observe_phantom_urls("paper", len(_phantom_paper_urls))
        # Ungrounded-author audit. Same backstop shape, for "X et al."
        # attributions with no supporting tool result on the turn (chat
        # 61443530, 2026-07-29: two wrong authors reported by a user, a
        # third found while investigating).
        final_content, _ungrounded_cites, _grounded_cites = (
            audit_citation_claims_in_content(
                final_content, final_tool_calls,
                conversation_grounding_text({"messages": earlier_messages}) + _ledger_grounding,
            )
        )
        if _ungrounded_cites:
            logger.warning(
                "ungrounded author attributions in conversation: %s",
                _ungrounded_cites,
            )
        observe_citation_claims(_grounded_cites, len(_ungrounded_cites))
        # Claimed-action audit: a reply that still says it updated the
        # document, or read or checked something, with no tool in the turn
        # that did it, gets a note (claim_audit.py). The artifact class had
        # one forced retry in the loop above; this is what is left after it.
        if not had_stream_error and not _cancelled():
            _claims = claim_audit.claimed_actions(final_content, told_calls + final_tool_calls)
            if _claims:
                logger.warning("unbacked action claims in reply: %s", _claims)
                final_content = claim_audit.annotate(final_content, _claims)
                for _cls in _claims:
                    observe_claimed_action(_cls, "annotated")
        if final_content != _streamed_content:
            yield _sse("answer_revised", {"content": final_content, "notes": _cite_notes})
        if ledger is not None and not ephemeral:
            try:
                ledger.conversation_id = conversation["id"]
                await ledger.save()
            except Exception:
                logger.exception("source ledger save failed")

        asked_user = False
        if not ephemeral:
            if asked_lines and _cancelled():
                # Stopped before the user was asked, so nobody is asked.
                final_content = _drop_held(final_content, final_tool_calls, action_scope.held)
            elif asked_lines:
                asked_user = True
            _reply = dict(
                conversation_id=conversation["id"],
                role="assistant",
                content=final_content,
                thinking=final_thinking or None,
                tool_calls=final_tool_calls or None,
                rag_context=rag_context,
                persona=persona_id,
            )
            _actions: list[dict] = []
            _asked = _stopped = None
            if asked_user:
                _asked, _stopped = await _write_whole(action_store.save_answer(
                    action_scope.held, user_key=user_email, asked_by=saved_ids.get("user"), message=_reply))
            if _asked:
                _saved_reply, _actions = _asked
            else:
                if asked_user:
                    # A newer message of the user arrived while this turn ran.
                    asked_user = False
                    final_content = _reply["content"] = _drop_held(
                        final_content, final_tool_calls, action_scope.held,
                        "you wrote something else before you were asked.")
                    yield _sse("answer_revised", {"content": final_content})
                if _stopped is None:
                    _saved_reply, _stopped = await _write_whole(chat_store.add_message(**_reply))
                else:
                    raise _stopped
            if _saved_reply:  # a test stub may return nothing
                saved_ids["assistant"] = _saved_reply["id"]
            assistant_persisted = True
            if _stopped:
                raise _stopped
            if _actions:
                yield _sse("action_pending", {"actions": [action_store.view(r) for r in _actions]})

        # --- 7. Auto-title on untitled conversations ---
        # Relaxed from ``is_new and not title`` to just ``not title`` so
        # auto-title also fires on the retry turn after a first-request
        # failure. Scenario: user sends a message → backend creates the
        # conversation row and persists the user message → vLLM errors
        # before producing an assistant response → user re-sends → the
        # retry arrives with the existing conversation_id (is_new=False)
        # and no assistant response was ever generated, so the title is
        # still empty. Without this fix, auto-title was permanently
        # skipped for that conversation.
        if (not ephemeral and saved_message is None and not conversation.get("title")
                and not _cancelled()):
            try:
                # typed_text, not the raw content (a list on an attachment
                # turn, which generate_title .strip()s) and not persisted_text
                # (which carries the whole inlined document). See content_text().
                title = await chat_context.generate_title(
                    typed_text, final_content
                )
                if title:
                    await chat_store.update_conversation(
                        conversation_id=conversation["id"],
                        user_email=user_email,
                        title=title,
                    )
                    yield _sse(
                        "conversation",
                        {
                            "id": conversation["id"],
                            "title": title,
                            "is_new": False,
                            "stream_id": stream_id,
                        },
                    )
            except Exception as e:
                logger.warning("Auto-title failed: %s", e)

        # --- 8. Done ---
        # P1 #12: classify terminal reason. Precedence matters because
        # multiple flags can be true at once — cancellation trumps
        # stream errors trumps turn-cap trumps the clean done path.
        if asked_user:
            terminal_reason = "awaiting_approval"
            finish_reason = "action_approval"
        elif _cancelled():
            terminal_reason = "cancelled"
        elif had_stream_error:
            terminal_reason = "stream_error"
        elif hit_turn_cap:
            terminal_reason = "max_turns"
        else:
            terminal_reason = "done"
        # A skill body counts as had only once its turn has run through.
        if skills.enabled() and terminal_reason in ("done", "max_turns", "awaiting_approval"):
            skills.commit(skills_turn, conversation.get("id"))

        # P2 #23/#25: fire stop hooks BEFORE yielding `done`. The
        # per-iteration tool emitter (lines ~2200) has already been
        # torn down, so we install a turn-final emitter that buffers
        # into a local list. We then yield each buffered event on
        # the still-open stream, immediately before `done`. Without
        # this, hooks that emit_sse (today: memory_extract) would
        # write into a None emitter because dispatch_stop used to
        # run in the outer finally — past the last yield.
        _stop_events: list[tuple[str, dict]] = []

        def _stop_push(event_name: str, data: dict) -> None:
            _stop_events.append((event_name, data))

        _stop_emitter_token = current_sse_emitter.set(_stop_push)
        try:
            await hooks_module.dispatch_stop(terminal_reason)
        except Exception as e:
            logger.exception("stop hook dispatch failed: %s", e)
        finally:
            with contextlib.suppress(ValueError, LookupError):
                current_sse_emitter.reset(_stop_emitter_token)
        for _ev_name, _ev_data in _stop_events:
            yield _sse(_ev_name, _ev_data)

        yield _sse(
            "done",
            {
                "usage": aggregate_totals(usage_agg),
                "usage_by_purpose": usage_agg,
                # Which model answered (the hosted fallback's name when it
                # served the turn) and how many calls each model answered.
                # The gateway records `model` in usage_log.
                "model": primary_model(model_tally),
                "models": model_tally,
                "finish_reason": finish_reason or "stop",
                # Distinct from finish_reason (which is "stop" even after the
                # turn-budget wrap-up). Lets the client tell a budget-capped
                # turn apart from a clean finish and offer a Continue button.
                "terminal_reason": terminal_reason,
                # Saved ids of this turn's two messages; empty when ephemeral.
                "message_ids": saved_ids,
                # True: the text written before tool calls is in the work log
                # (tool_calls[].step_text) and the message holds the answer.
                # False: the message holds all of the turn's text, as before.
                "narration_in_log": narration_in_log,
                # Which model ran the main loop and whether it fell back,
                # and the tokens each model used (Phase 3.4).
                "orchestrator": turn_model.summary(),
                "usage_by_model": model_usage,
            },
        )

        # P2 #22: schedule opportunistic compaction for the NEXT turn.
        # Fires only on a clean exit (terminal_reason == "done") and
        # for persistent conversations; ephemeral chats have no row
        # to persist a summary against. The task runs detached — we
        # don't await it. Failures are logged inside the helper and
        # never affect this turn's response. The user's perceived
        # turn duration is unaffected because by this point all SSE
        # events the client cares about have already been yielded.
        if (
            terminal_reason == "done"
            and not ephemeral
            and conversation_id
            and user_email
        ):
            with contextlib.suppress(user_blocks.AccessBlocked):
                user_blocks.start(
                    user_email,
                    chat_context._maybe_precompact(conversation_id, user_email,
                                                   schema_tokens=turn_schema_tokens),
                    name=f"precompact-{conversation_id[:8]}",
                )
    finally:
        # Save-always (chat 3951063c, 2026-05-08): the assistant turn
        # MUST be persisted even if the consumer disconnected (yielding
        # GeneratorExit at the current yield) or any helper raised
        # unhandled. We persist whatever partial state we have, with a
        # marker that explains the gap. Skipped for ephemeral chats
        # (no persistence to begin with) and when the explicit persist
        # call above already succeeded (assistant_persisted == True).
        if not ephemeral and not assistant_persisted:
            try:
                # Fold any in-progress turn's accumulator into the
                # final_* totals if the inner streaming loop got
                # interrupted before its own transfer. `acc` and
                # `acc_transferred` are hoisted to the top of the
                # function, so they are always defined here even if we
                # never reached the streaming loop (acc stays None).
                if acc is not None and not acc_transferred:
                    final_thinking += acc.thinking
                    final_content += acc.content
                # Pick a marker text that actually explains what
                # happened on transcript reload (chat 56b39f33,
                # 2026-06-03 — users were seeing the literal
                # "_(stream interrupted: stream interrupted)_" and
                # had no idea whether it meant a server crash or
                # they themselves closed the tab).
                #
                # We treat the turn as a disconnect when EITHER
                # cancel_event was set (Stop button, background-cap
                # fallback, or the BACKGROUND_MAX_S runaway guard) OR
                # the in-flight exception is GeneratorExit /
                # CancelledError (the consumer aclose()'d this
                # generator without the event participating; happens
                # in tests + during shutdown).
                _exc_type = sys.exc_info()[0]
                _disconnect_seen = _cancelled() or _exc_type in (
                    GeneratorExit, asyncio.CancelledError
                )
                # Explicit cancellations carry their reason on the
                # registry stream ("stopped by user", background caps).
                # A plain aclose/shutdown has none and keeps the
                # disconnect wording.
                _cancel_reason = None
                if _cancelled() and stream_id:
                    _reg_s = stream_registry.registry.get(stream_id)
                    if _reg_s is not None:
                        _cancel_reason = _reg_s.cancel_reason
                if had_stream_error:
                    _marker_reason = had_stream_error
                elif _cancel_reason:
                    _marker_reason = _cancel_reason
                elif _disconnect_seen:
                    _marker_reason = "client disconnected before completion"
                else:
                    _marker_reason = "server error during stream"
                if action_scope is not None:
                    final_content = _drop_held(final_content, final_tool_calls, action_scope.held)
                marker_content = apply_stream_error_marker(
                    _clean_final_content(final_content),
                    _marker_reason,
                )
                # `conversation` is guaranteed defined here: the early
                # returns at lines 1338/1413/1504 are above the user-
                # message persist (which is in turn above the try block
                # this finally pairs with). If we are inside this try,
                # user-persist already ran and conversation is set.
                # asyncio.shield: a second cancellation arriving during
                # save-always (e.g. process shutdown right after a client
                # disconnect) would otherwise truncate the write mid-row.
                # The shield lets add_message run to completion in the
                # background even if our await is cancelled.
                # The interrupted save keeps all of the text in the message.
                for _e in final_tool_calls:
                    _e.pop("step_text", None)
                await asyncio.shield(
                    chat_store.add_message(
                        conversation_id=conversation["id"],
                        role="assistant",
                        content=marker_content,
                        thinking=final_thinking or None,
                        tool_calls=final_tool_calls or None,
                        rag_context=rag_context,
                        persona=persona_id,
                    )
                )
            except Exception as _save_always_exc:
                # Last-ditch: log and swallow. We cannot crash the
                # finally block -- doing so would mask the original
                # exception (or GeneratorExit) that triggered us.
                logger.error(
                    "save-always finally persistence failed for conv %s: %s: %s",
                    conversation.get("id") if isinstance(conversation, dict) else "?",
                    type(_save_always_exc).__name__,
                    _save_always_exc,
                )
        # Unbind the usage aggregator regardless of how we exited. Suppress
        # ValueError in the (impossible-in-practice) case where the token
        # was already reset by an outer scope.
        with contextlib.suppress(ValueError, LookupError):
            current_usage_aggregator.reset(usage_token)
        with contextlib.suppress(ValueError, LookupError):
            current_model_tally.reset(model_tally_token)
        with contextlib.suppress(ValueError, LookupError):
            current_model_usage.reset(model_usage_token)
        # P1 #12 turn-counter. Always emit, including the "error" default
        # when an unhandled exception punched out of the try without
        # classification. Persona name is best-effort.
        try:
            _persona_label = (persona or {}).get("id") if isinstance(persona, dict) else None
        except Exception:
            _persona_label = None
        observe_turn(_persona_label, terminal_reason)
        # P2 #23 stop hooks now fire BEFORE the `done` yield (see the
        # try-block block above) so their emit_sse calls actually
        # reach the client. Nothing to do here.
