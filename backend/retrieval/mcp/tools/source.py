"""
MCP tool: source (the read agent).

`source(refs[], mode)` reads 1..N documents and returns a grounded result. It
consolidates and supersedes `read_paper` (summary) and `compare_papers`
(compare), and adds the two modes the diagnosis showed were missing:

  mode=qa       answer a specific question from the FULL text (the bottleneck
                fix - read_paper summarised-and-discarded, dropping the buried
                numeric the answer needed; the full-text oracle flipped 9/11
                over-abstentions to correct at 0.82).
  mode=extract  pull structured rows against a schema; returns a HANDLE + a
                5-row preview, never the rows (the model can't transcribe values
                it never held). Feeds the Compute agent.
  mode=text     the words of an uploaded document themselves, in parts, from a
                character or a page on. No LLM call (core slice C7).

Design contract (AGENT-IMPLEMENTATION-PLAN.md, D14-D18):
  - Named `source` (not paper/document): neutral across corpus papers,
    preprints, and web.
  - Tagged refs, fuzzy allowed: {doi}|{arxiv}|{id}|{url}|{title,...}. A fuzzy
    match resolves or returns `ambiguous(candidates[])` - never silently takes
    the top hit. A {doi} never seen in a prior tool result is flagged in the
    trace as generated (confabulated-DOI audit).
  - Four-way(+out_of_scope) outcome: the envelope always says WHICH way a call
    failed (not a single `found=false` bool).
  - Interior pinned: resolve -> extract -> one LLM call. Full text in one call;
    chunking only as an overflow fallback.
  - Honours the egress / corpus_scope provenance controls; emits a trace.

Which references can be read is registered (evidence_parts.py): uploads and web
pages here, papers by their packs (paper_reading.py, corpus_parts.py). This module
knows no paper module.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from typing import Any, Optional

import httpx

import packs
import provenance as P
from agent_trace import AgentTrace
from url_guard import BlockedURL, guarded_client, read_text_capped
from llm_roles import llm_for, post_chat

from . import evidence_parts as parts

logger = logging.getLogger(__name__)


_PDF_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

# Browser-like headers for web-page fetches. A bare UA is enough for some
# hosts; the Accept* pair gets past a few naive blocks (not hard bot walls).
_WEB_HEADERS = {
    "User-Agent": _PDF_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
# Web fetch retries. The DR loop fires several source reads at once; NCBI/PMC
# in particular rate-limits the burst (a page that 200s when fetched alone can
# 429/403 mid-run). Retrying with backoff recovers those. Hard datacenter-IP
# bot walls (e.g. MDPI Cloudflare) 403 on every attempt and are given up on -
# nothing at the fetch layer bypasses them; OA/corpus tiers cover those papers.
_WEB_FETCH_ATTEMPTS = 3
_WEB_RETRY_STATUSES = frozenset({401, 403, 429, 500, 502, 503, 504})
_WEB_MIN_TEXT_CHARS = 200


def _web_should_retry(status_code: int) -> bool:
    """Whether an HTTP status warrants another attempt (transient block/error)."""
    return status_code in _WEB_RETRY_STATUSES


def _web_backoff(attempt: int, retry_after: Optional[str]) -> float:
    """Seconds to wait before the next attempt. Honours a numeric Retry-After
    header (capped), else exponential 0.5/1/2s (capped at 4s)."""
    if retry_after:
        try:
            return min(float(retry_after), 5.0)
        except (TypeError, ValueError):
            pass
    return min(0.5 * (2 ** attempt), 4.0)


# qa/extract send the FULL paper text (not llm_summarize's 30k cap). 140k chars
# ~= 35k tokens, comfortably inside the 65k context with room for the question
# and answer. Above this we fall back to chunk-ranking (overflow only, D15).
MAX_FULLTEXT_CHARS = 140_000

# Where extract-mode rows land as a handle (handle-not-payload). A thin on-disk
# JSON store until the general store lands with Deep Research.
EXTRACT_DIR = os.getenv("AGENT_EXTRACT_DIR", "/data/agent_extracts")

_DOI_RE = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Ref resolution (tagged, fuzzy allowed)
# ---------------------------------------------------------------------------

def _coerce_ref(ref: Any) -> dict:
    """Accept a tagged dict or a bare string; return a {kind: value} dict.

    A bare string that looks like a DOI is tagged {doi}; anything else is
    treated as a {title} query (fuzzy)."""
    if isinstance(ref, dict):
        return ref
    if isinstance(ref, str):
        s = ref.strip()
        m = _DOI_RE.search(s)
        if m:
            return {"doi": m.group(0)}
        if s.lower().startswith(("http://", "https://")):
            return {"url": s}
        return {"title": s}
    return {}


def _unreachable(ref: dict) -> Optional[str]:
    """Why this installation cannot look up a paper named like this, None when it can."""
    if not packs.active():
        return ("This installation cannot look up papers by DOI, arXiv id or title. Read a web "
                "page by its url, or an uploaded document by its document_id.")
    if ref.get("title") and not packs.on("corpus"):
        return ("This installation has no paper corpus to match a title in. Find the paper with "
                "search first, then pass its DOI or url.")
    return None


# ---------------------------------------------------------------------------
# LLM calls
# ---------------------------------------------------------------------------

async def _vllm_answer(system: str, user: str, *, max_tokens: int = 4096,
                       temperature: float = 0.7,
                       enable_thinking: bool = True) -> dict:
    """Direct vLLM call over the FULL text (no llm_summarize 30k truncation).
    Mirrors the ceiling-oracle call that reached 0.82."""
    prof = llm_for("worker")
    body = {
        "model": prof.model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "max_tokens": max_tokens, "temperature": temperature, "stream": False,
    }
    if not enable_thinking:
        body.update(prof.thinking_off())
    else:
        # At most half of max_tokens, so a long full-text trace is cut off
        # with room left for the answer instead of returning nothing.
        body.update(prof.budget(max_tokens))
    try:
        r = await post_chat("worker", body, timeout=300.0)
        if r.status_code != 200:
            return {"error": f"vLLM {r.status_code}: {r.text[:200]}"}
        choices = r.json().get("choices") or []
        if not choices:
            return {"error": "vLLM returned no choices"}
        return {"content": (choices[0].get("message") or {}).get("content") or ""}
    except httpx.TimeoutException:
        return {"error": "vLLM request timed out"}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"vLLM call failed: {exc}"}


_QA_SYSTEM = (
    "You are a research assistant. Use the FULL paper text provided to answer "
    "the question; you may also draw on your own knowledge. The exact answer (a "
    "number, a value, a specific result) may be buried in the body, a table, or "
    "a figure caption. Give brief reasoning, then two final lines EXACTLY:\n"
    "Answer: <your answer, or the string INSUFFICIENT if the text and your "
    "knowledge genuinely cannot determine it>\n"
    "Quote: \"<the exact supporting sentence copied verbatim from the text, or "
    "NONE>\""
)

_INSUFFICIENT_RE = re.compile(r"answer:\s*insufficient", re.IGNORECASE)
_QUOTE_RE = re.compile(r"quote:\s*\"?(.+?)\"?\s*$", re.IGNORECASE | re.MULTILINE)


def _parse_qa(content: str) -> dict:
    """Split the model's answer into {answer, quote, abstained}. The full
    `content` is kept as `answer` so downstream MCQ letter-parsing still works.

    An EMPTY answer counts as abstained. `_vllm_answer` runs with thinking on
    and max_tokens=4096, so on a long full-text prompt the <think> trace can
    consume the whole budget and vLLM returns empty content. Without this the
    envelope reported `outcome: resolved, abstained: False` with `answer: ""`,
    i.e. a confident non-answer, and every caller (the read path, the LitQA2
    answering path) took it at face value. Observed 2026-08-27 on the iLOV
    reproducer. This makes the signal honest; it does NOT recover the answer,
    for which the budget itself has to move."""
    if not (content or "").strip():
        return {"answer": "", "quote": None, "abstained": True,
                "empty_completion": True}
    abstained = bool(_INSUFFICIENT_RE.search(content))
    qm = _QUOTE_RE.search(content)
    quote = None
    if qm:
        q = qm.group(1).strip()
        if q and q.upper() != "NONE":
            quote = q
    return {"answer": content.strip(), "quote": quote, "abstained": abstained}


# ---------------------------------------------------------------------------
# Summarisation (two separate LLM calls)
# ---------------------------------------------------------------------------

_NARRATIVE_FOCUS_SUFFIX = (
    " The user is particularly interested in: {focus}. Emphasise any "
    "material the paper has on this topic; if the paper does not cover "
    "it, say so explicitly in the first sentence."
)


async def _summarise_narrative(
    text: str, focus: Optional[str], title: str
) -> str:
    """One LLM call that produces a 3-5 sentence narrative summary."""
    from .llm import llm_summarize

    instruction = (
        f"Summarise this paper in 3-5 sentences. Cover what the paper is "
        f"about, the main method or approach, and the headline result. "
        f"Write for a technically literate reader. Do not add caveats "
        f"about being an AI. Do not repeat the title {title!r}."
    )
    if focus:
        instruction += _NARRATIVE_FOCUS_SUFFIX.format(focus=focus)
    result = await llm_summarize(text, instruction, max_tokens=600)
    if isinstance(result, dict) and result.get("summary"):
        return str(result["summary"]).strip()
    return ""


async def _summarise_key_findings(
    text: str, focus: Optional[str]
) -> list[str]:
    """Second LLM call that produces a bulleted list of key findings."""
    from .llm import llm_summarize

    instruction = (
        "Extract the 3-6 most important findings or claims from this "
        "paper. Format as a plain bullet list, one finding per line, "
        "each starting with '- '. Be specific - prefer quantitative "
        "results ('a 37% improvement in X') over vague statements "
        "('the method works well'). Do not include any other text, "
        "preamble, or closing line."
    )
    if focus:
        instruction += (
            f" Prioritise findings relevant to: {focus}. Omit findings "
            "that are unrelated."
        )
    result = await llm_summarize(text, instruction, max_tokens=700)
    if not isinstance(result, dict) or not result.get("summary"):
        return []
    raw = str(result["summary"])
    findings: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith(("- ", "* ", "• ")):
            findings.append(stripped[2:].strip())
        elif stripped and stripped[0].isdigit() and "." in stripped[:3]:
            # "1. finding text" style
            findings.append(stripped.split(".", 1)[1].strip())
    return [f for f in findings if f]


# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------

async def _mode_summary(ext: dict, focus: Optional[str], tr: AgentTrace) -> dict:
    text = ext["full_text"]
    title = ext["ref_resolved"].get("title") or ""
    import asyncio
    summary, key_findings = await asyncio.gather(
        _summarise_narrative(text, focus, title),
        _summarise_key_findings(text, focus),
    )
    tr.llm(2)
    return {"summary": summary or ext.get("abstract") or "",
            "key_findings": key_findings}


async def _mode_qa(ext: dict, question: str, tr: AgentTrace) -> dict:
    text = ext["full_text"]
    if len(text) > MAX_FULLTEXT_CHARS:
        tr.decide("full-text over budget; truncating (chunk-rank overflow TODO)",
                  chars=len(text))
        text = text[:MAX_FULLTEXT_CHARS]
    user = f"Full text of the paper:\n{text}\n\n---\n\nQuestion: {question}"
    res = await _vllm_answer(_QA_SYSTEM, user)
    tr.llm(1)
    if res.get("error"):
        return {"_llm_error": res["error"]}
    parsed = _parse_qa(res["content"])
    return parsed


_EXTRACT_SYSTEM = (
    "You extract structured data from a research paper. Return ONLY a JSON object "
    "with keys `schema` (a list of column names you inferred) and `rows` (a list "
    "of objects using those columns). Prefer quantitative fields and include a "
    "`quote` column with the verbatim sentence each row came from. No prose."
)


async def _mode_extract(ext: dict, question: Optional[str], schema: Optional[list],
                        tr: AgentTrace) -> dict:
    text = ext["full_text"][:MAX_FULLTEXT_CHARS]
    ask = f"Extract: {question}" if question else "Extract the paper's key quantitative results."
    if schema:
        ask += f"\nUse exactly these columns: {schema}."
    res = await _vllm_answer(_EXTRACT_SYSTEM, f"{ask}\n\nText:\n{text}",
                             max_tokens=3000, enable_thinking=False)
    tr.llm(1)
    if res.get("error"):
        return {"_llm_error": res["error"]}
    try:
        obj = json.loads(re.search(r"\{.*\}", res["content"], re.DOTALL).group(0))
    except Exception:
        return {"_llm_error": "extract did not return parseable JSON"}
    rows = obj.get("rows") or []
    out_schema = schema or obj.get("schema") or (list(rows[0].keys()) if rows else [])
    # handle-not-payload: rows land on disk; the model gets a handle + preview.
    handle = "ex_" + uuid.uuid4().hex[:16]
    try:
        os.makedirs(EXTRACT_DIR, exist_ok=True)
        with open(os.path.join(EXTRACT_DIR, handle + ".json"), "w") as f:
            json.dump({"schema": out_schema, "rows": rows,
                       "provenance": ext["ref_resolved"]}, f)
    except OSError as exc:
        return {"_llm_error": f"extract handle write failed: {exc}"}
    return {"handle": handle, "schema": out_schema, "n_rows": len(rows),
            "preview": rows[:5], "provenance": ext["ref_resolved"]}


_FINDINGS_SYSTEM = (
    "You extract the DISTINCT findings in a document that bear on a specific "
    "question. Return ONLY a JSON array of up to 4 objects, each "
    "{\"claim\": \"...\", \"quote\": \"...\"}: `claim` is one specific factual "
    "finding relevant to the question; `quote` is the verbatim sentence copied "
    "from the text that supports it. Include ONLY findings the text actually "
    "states - if the text does not address the question, return []. Do not repeat "
    "the same finding, and do not invent quotes."
)


_TRIAGE_SYSTEM = (
    "You decide whether a document is worth reading in full to answer a research "
    "question. Answer YES if the document contains ANY specific finding that bears "
    "on the question. Answer NO only if the document clearly does not address the "
    "question at all. When uncertain, answer YES. "
    "Reply with exactly one word: YES or NO."
)
# Full-text triage before the expensive extraction. Measured 2026-07-24 against
# 16 papers whose real read outcome was already known: it passed 2/2 papers that
# went on to yield grounded notes and skipped 14/14 that returned nothing, at
# ~0.8s versus ~15-20s for the extraction it replaces. Metadata-level relevance
# could not do this (bi-encoder AUC 0.655, cross-encoder 0.616): the signal that
# predicts a useful read lives in the full text, not the title or abstract.
#
# Recall is what matters here, not precision. A wrongly skipped paper is a silent
# unrecoverable drop (D8), so the prompt is biased to YES, the call FAILS OPEN
# (any error proceeds to extraction), and every skip is traced.
TRIAGE_ENABLED = (os.getenv("SOURCE_TRIAGE_ENABLED", "1").strip().lower()
                  not in ("0", "false", "no"))


async def _triage_worth_reading(text: str, question: str, tr: AgentTrace) -> bool:
    """Cheap yes/no gate over the FULL text. Returns True when the document
    should go on to the expensive findings extraction. Fails open."""
    if not TRIAGE_ENABLED:
        return True
    try:
        res = await _vllm_answer(_TRIAGE_SYSTEM,
                                 f"Question: {question}\n\nDocument:\n{text}",
                                 max_tokens=8, temperature=0.0,
                                 enable_thinking=False)
        tr.llm(1)
        if res.get("error"):
            return True                      # fail open
        return "YES" in (res.get("content") or "").upper()
    except Exception as exc:  # noqa: BLE001
        logger.warning("triage failed, proceeding to extraction: %s", exc)
        return True                          # fail open


async def _mode_findings(ext: dict, question: str, tr: AgentTrace) -> dict:
    """Multi-note: up to 4 grounded findings (claim + verbatim quote) from the
    full text. Each becomes a separate citation in Deep Research, so one paper can
    contribute several findings - without loosening grounding (every claim keeps
    its quote)."""
    text = ext["full_text"][:MAX_FULLTEXT_CHARS]

    # Gate the expensive extraction on a cheap full-text relevance check. ~74% of
    # DR reads return nothing; each of those was paying for an 8000-token
    # thinking pass to discover that. Skipping them is what buys the budget to
    # read more candidates.
    if not await _triage_worth_reading(text, question, tr):
        tr.decide("triaged out before extraction", question=question,
                  title=(ext.get("ref_resolved") or {}).get("title"))
        return {"findings": [], "triaged_out": True}

    user = f"Full text:\n{text}\n\n---\n\nQuestion: {question}"
    # Thinking MUST stay on: qwen3.6 needs to reason "does this text address the
    # question -> extract the finding -> copy the quote". With thinking disabled
    # it abstains and returns [] even on plainly relevant text (empty reports;
    # observed after the 2026-07 cluster restart). `qa` mode already relies on
    # thinking. Budget 8000 so the reasoning pass has headroom before the array
    # (a 3000-token cap truncated the whole completion to empty in testing).
    res = await _vllm_answer(_FINDINGS_SYSTEM, user, max_tokens=8000)
    tr.llm(1)
    if res.get("error"):
        return {"_llm_error": res["error"]}
    # Strip any exposed reasoning block, then greedily grab the outermost JSON
    # array (`\[.*\]`, DOTALL) so a `]` inside a quote can't truncate it early.
    content = re.sub(r"<think>.*?</think>", "", res.get("content") or "", flags=re.DOTALL)
    m = re.search(r"\[.*\]", content, re.DOTALL)
    if not m:
        return {"findings": []}
    try:
        arr = json.loads(m.group(0))
    except Exception:
        return {"findings": []}
    findings = [{"claim": str(f["claim"]).strip(), "quote": str(f.get("quote") or "").strip()}
                for f in arr if isinstance(f, dict) and f.get("claim")]
    return {"findings": findings[:4]}


async def _fetch_web_text(url: str) -> tuple[Optional[str], Optional[str], str]:
    """Fetch a web page and extract its main text (trafilatura), with bounded
    retry on transient blocks/errors and a precision->recall extraction
    fallback.

    Returns `(text, title, status)` where status is:
        "ok"      - text extracted
        "blocked" - last response was an auth/rate block (401/403/429) that
                    survived the retries (typically a datacenter-IP bot wall)
        "empty"   - fetched 200 but no article text could be extracted
        "error"   - the page could not be fetched (network / non-retryable)
    """
    import trafilatura

    html = None
    status = "error"
    for attempt in range(_WEB_FETCH_ATTEMPTS):
        try:
            async with guarded_client(timeout=30.0, follow_redirects=True,
                                      headers=_WEB_HEADERS) as client:
                async with client.stream("GET", url) as r:
                    body = await read_text_capped(r) if r.status_code == 200 else ""
        except BlockedURL as exc:  # internal/non-http target: never retry
            logger.info("web fetch %s refused: %s", url, exc)
            status = "error"
            break
        except Exception as exc:  # noqa: BLE001
            logger.info("web fetch %s attempt %d error: %s", url, attempt, exc)
            status = "error"
            if attempt < _WEB_FETCH_ATTEMPTS - 1:
                await asyncio.sleep(_web_backoff(attempt, None))
            continue
        if r.status_code == 200 and body:
            html = body
            status = "ok"
            break
        status = "blocked" if r.status_code in (401, 403, 429) else "error"
        if _web_should_retry(r.status_code) and attempt < _WEB_FETCH_ATTEMPTS - 1:
            await asyncio.sleep(_web_backoff(attempt, r.headers.get("Retry-After")))
            continue
        break  # non-retryable (e.g. 404) or out of attempts

    if html is None:
        return None, None, status

    def _extract() -> tuple[str, Optional[str]]:
        # Precision extract first; fall back to recall for pages trafilatura's
        # precision heuristics strip too aggressively.
        text = (trafilatura.extract(html, include_comments=False, include_tables=True)
                or trafilatura.extract(html, include_comments=False,
                                       include_tables=True, favor_recall=True)
                or "")
        try:
            md = trafilatura.extract_metadata(html)
            return text, (getattr(md, "title", None) if md else None)
        except Exception:  # noqa: BLE001
            return text, None

    text, title = await asyncio.to_thread(_extract)   # seconds on a large page
    if len(text) < _WEB_MIN_TEXT_CHARS:
        return None, (title or url), "empty"
    return text, (title or url), "ok"


async def _fetch_and_extract_web(url: str, tr: AgentTrace) -> dict:
    """Web-page analogue of _fetch_and_extract, so modes read a page like a paper
    (Lever 1: the DR loop can now cite web sources, not just DOI papers)."""
    if not P.may_fetch(P.NET_WEB):
        return {"outcome": "out_of_scope", "reason": "web egress off",
                "ref_resolved": {"url": url}}
    from mcp.tools.web import unknown_address
    refused = unknown_address(url)
    if refused:
        return {"outcome": "unresolved", "reason": refused, "ref_resolved": {"url": url}}
    text, title, status = await _fetch_web_text(url)
    if not text or len(text) < _WEB_MIN_TEXT_CHARS:
        reason = {
            "blocked": "publisher blocked the request (bot protection / datacenter IP)",
            "empty": "fetched but no extractable article text",
            "error": "could not fetch the page (network or non-retryable error)",
        }.get(status, "empty or unreadable web page")
        return {"outcome": "extraction_failed", "reason": reason,
                "ref_resolved": {"url": url, "title": title}}
    ref_resolved = {"url": url, "title": title}
    tr.source(ref_resolved)
    return {"outcome": "resolved", "read_depth": "full_text", "ref_resolved": ref_resolved,
            "abstract": "", "full_text": text,
            "source": {"origin": P.ORIGIN_WEB, "url": url, "extraction_method": "web_text"}}


SHEET = ("a spreadsheet is not read as a text here: read the file with run_python (pass its document_id in "
         "document_ids, then it is in inputs/), or find rows with words with search_user_docs")


async def _fetch_user_document(doc_id: str, tr: AgentTrace) -> dict:
    """An upload of the current user, read like a paper (Phase 2.3: a long
    attachment is outlined in the prompt and read here, in this agent's own
    context, instead of sitting in the main conversation)."""
    import document_access
    import document_store
    user_email = document_access.caller()
    ref_resolved = {"document_id": doc_id}
    if not user_email:
        return {"outcome": "unresolved", "reason": "no user context for an uploaded document",
                "ref_resolved": ref_resolved}
    try:
        path = await document_access.model_path(user_email, doc_id)
    except document_access.Withheld as w:
        return {"outcome": "withheld", "reason": document_access.WITHHELD,
                "ref_resolved": {**ref_resolved, "title": w.filename}}
    if path and document_store.is_spreadsheet(path):
        # Only some of its rows are kept as text, and an answer from those would look complete.
        return {"outcome": "extraction_failed", "reason": SHEET,
                "ref_resolved": {**ref_resolved, "title": os.path.basename(path)}}
    read = await document_store.read_document(path) if path else None
    if read is None:
        return {"outcome": "unresolved", "reason": "no uploaded document with this id",
                "ref_resolved": ref_resolved}
    text, about = read
    if not text.strip():
        return {"outcome": "extraction_failed", "reason": about, "ref_resolved": ref_resolved}
    ref_resolved["title"] = os.path.basename(path)
    tr.source(ref_resolved)
    return {"outcome": "resolved", "read_depth": "full_text", "ref_resolved": ref_resolved,
            "abstract": "", "full_text": text, **({"note": about} if about else {}),
            "source": {"origin": "user_upload", "url": None,
                       "extraction_method": "document_text"}}


async def _read_part(ref: dict, tr: AgentTrace) -> dict:
    """mode="text": the words of an upload themselves, from ``start`` or ``page`` on, as
    much as fits into one tool result. No model reads it before."""
    import doc_reading
    import document_access
    import document_store
    from tool_result import TOOL_RESULT_CHAR_LIMIT, _dumps

    doc_id = str(ref["document_id"]).strip()
    place = {}
    for key in ("start", "page"):
        try:
            place[key] = max(0, int(ref.get(key) or 0))
        except (TypeError, ValueError):
            return {"error": f"`{key}` in refs must be a number"}
    known = (await document_access.for_model(document_access.caller(), [doc_id]))[doc_id]
    env = {"outcome": "unresolved", "mode": "text", "document_id": doc_id}
    if known.status == "withheld":
        env.update(outcome="withheld", filename=known.filename, reason=document_access.WITHHELD)
    elif known.status == "missing":
        env["reason"] = "no uploaded document with this id"
    elif not known.path:
        env.update(filename=known.filename, reason="its file is not stored any more: only search_user_docs finds passages of it")
    else:
        doc = await document_store.parsed(known.path)
        env.update(outcome="resolved", filename=known.filename)
        # What the reader has to know about the whole text: cut, attachments not read.
        if about := document_store.describe(doc.header(), known.path, for_model=True):
            env["note"] = about
        if document_store.is_spreadsheet(known.path):
            env["note_spreadsheets"] = document_store.SHEET_NOTE
        total, pages = len(doc.text()), doc.meta.get("pages_read")
        start = place["start"]
        if place["page"] and not start:
            start = await asyncio.to_thread(doc_reading.page_start, doc, place["page"])
        if not total:
            env.update(outcome="extraction_failed", reason=about or "no text could be read from this file")
        elif start is None:
            env.update(outcome="not_found", reason=f"it has {pages} pages" if pages else
                       "the pages of this file are not known: use `start`, a character position")
        elif start >= total:
            env.update(outcome="not_found", reason=f"the text ends at character {total}")
        else:
            env |= {"text": "", "read": "", "not_read": "", "next": None}
            text, end = await asyncio.to_thread(
                doc_reading.part, doc, start, TOOL_RESULT_CHAR_LIMIT - len(_dumps(env)) - 500)
            where = doc_reading.Places(doc)
            first, last = where.name(start).get("page"), where.name(end - 1).get("page")
            on = f", page {first} to {last} of {pages}" if first and last else ""
            env["text"] = text
            env["read"] = f"characters {start} to {end} of {total}{on}"
            env["not_read"] = " and ".join(
                [f"{start} characters before this"] * bool(start) + [f"{total - end} characters after this"] * (end < total)) or "nothing"
            if end < total:
                env["next"] = {"document_id": doc_id, "start": end}
            else:
                env["next"] = "This is the end of the document."
    tr.source({"document_id": doc_id, **place})
    tr.finish(outcome=env["outcome"], reason=env.get("reason"))
    return env


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def source(refs: list, mode: str = "summary", question: Optional[str] = None,
                 focus: Optional[str] = None, schema: Optional[list] = None) -> dict:
    """Read 1..N documents and return a grounded result. See module docstring."""
    if mode not in ("summary", "qa", "findings", "extract", "compare", "evidence", "text"):
        return {"error": f"unknown mode {mode!r}; expected "
                         "summary|qa|findings|extract|compare|evidence|text"}
    if mode in ("qa", "findings", "evidence") and not question:
        return {"error": f"mode={mode} requires a question"}
    # evidence searches the chunk index, so refs are OPTIONAL there (they scope
    # the search to named papers). Every other mode reads a specific document.
    if mode != "evidence" and (not isinstance(refs, list) or not refs):
        return {"error": "refs must be a non-empty list"}

    if mode == "evidence":
        search_passages = parts.passages()
        if search_passages is None:
            return {"error": "mode='evidence' searches the paper corpus, which this installation does "
                             "not have. Find sources with search, then read them with mode='qa'."}
        tr = AgentTrace("source", mode="evidence", question=question)
        body = await search_passages(question, refs if isinstance(refs, list) else [],
                                     None, tr)
        n = len(body.get("evidence") or [])
        env = {"outcome": "resolved" if n else "not_found", **body}
        env["trace"] = tr.finish(outcome=env["outcome"], n_evidence=n)
        return env

    # compare fans out over source-summary + one synthesis call (folds in
    # compare_papers, now inheriting source's resolution + provenance).
    if mode == "compare":
        return await _compare(refs, focus)

    # Single-ref modes (summary/qa/extract operate on the first ref for v1;
    # multi-ref summary/extract loop is a thin extension).
    ref = _coerce_ref(refs[0])
    tr = AgentTrace("source", mode=mode, question=question, focus=focus)

    if mode == "text":
        if not ref.get("document_id"):
            return {"error": "mode='text' reads documents the user uploaded: refs=[{\"document_id\": \"...\"}]. "
                             "For papers and web pages use mode='qa' or 'summary'."}
        return await _read_part(ref, tr)

    # The first part that takes the reference reads it. All yield the same ext shape.
    for resolver in parts.resolvers():
        if (key := resolver.takes(ref)) is not None:
            break
    else:
        why = _unreachable(ref)
        env = {"outcome": "unresolved", "reason": why or "ref carries no resolvable id",
               "ref_resolved": ref}
        env["trace"] = tr.finish(outcome="unresolved", reason="pack off" if why else "no id")
        return env
    settled = await resolver.settle(key, tr) if resolver.settle else parts.Settled(key)
    if isinstance(settled, dict):
        return {**settled, "trace": tr.finish(outcome=settled["outcome"])}
    ext = await resolver.read(settled.key, ref, tr)
    return await _run_mode(ext, mode, question, focus, schema, tr, settled.generated,
                           settled.candidates)


async def _run_mode(ext: dict, mode: str, question: Optional[str], focus: Optional[str],
                    schema: Optional[list], tr: AgentTrace, ref_generated: bool,
                    candidates) -> dict:
    """Run a single-ref mode on a resolved document and build the envelope."""
    if ext["outcome"] != "resolved":
        env = {k: v for k, v in ext.items() if k not in ("full_text",)}
        env["ref_generated"] = ref_generated
        env["trace"] = tr.finish(outcome=ext["outcome"], reason=ext.get("reason"))
        return env

    # Resolved: run the mode.
    if mode == "summary":
        body = await _mode_summary(ext, focus, tr)
    elif mode == "qa":
        body = await _mode_qa(ext, question, tr)
    elif mode == "findings":
        body = await _mode_findings(ext, question, tr)
    else:  # extract
        body = await _mode_extract(ext, question, schema, tr)

    if body.get("_llm_error"):
        env = {"outcome": "extraction_failed", "reason": body["_llm_error"],
               "ref_resolved": ext["ref_resolved"], "source": ext["source"]}
        env["trace"] = tr.finish(outcome="extraction_failed", reason=body["_llm_error"])
        return env

    # A qa/findings read with nothing found is not_found, not a resolved answer.
    outcome = "not_found" if ((mode == "qa" and body.get("abstained"))
                              or (mode == "findings" and not body.get("findings"))) else "resolved"
    env = {"outcome": outcome, "ref_resolved": ext["ref_resolved"],
           "source": ext["source"], "read_depth": ext.get("read_depth"),
           "ref_generated": ref_generated, **({"note": ext["note"]} if ext.get("note") else {}), **body}
    env["trace"] = tr.finish(outcome=outcome, candidates=candidates)
    return env


async def _compare(refs: list, focus: Optional[str]) -> dict:
    """Fan out source-summary over refs + one synthesis call (folds in
    compare_papers)."""
    from mcp.tools.compare_papers import _build_comparison_prompt, HARD_MAX_PAPERS
    from mcp.tools.llm import llm_summarize

    tr = AgentTrace("source", mode="compare", focus=focus)
    # Where a pack asks for it only papers are compared and every other reference is passed
    # over. Else pages and uploads are compared too, and what cannot be read is named.
    papers_only = parts.papers_only()
    jobs, failed = [], []
    for ref in map(_coerce_ref, refs[:HARD_MAX_PAPERS]):
        for resolver in parts.resolvers():
            if (key := resolver.takes(ref)) and resolver.compares and (resolver.paper or not papers_only):
                jobs.append((resolver, key, ref))
                break
        else:
            if not papers_only:
                failed.append({"ref": ref, "error": _unreachable(ref) or "cannot be compared: give a DOI, url or document_id"})
    if not jobs:
        env = {"outcome": "unresolved", "reason": "no resolvable refs", "papers": [], "failed": failed}
        env["trace"] = tr.finish(outcome="unresolved")
        return env

    exts = await asyncio.gather(*(resolver.read(key, ref, tr) for resolver, key, ref in jobs),
                                return_exceptions=True)
    successful = []
    for (resolver, d, _ref), e in zip(jobs, exts):
        if isinstance(e, Exception) or not isinstance(e, dict) or e.get("outcome") != "resolved":
            failed.append({resolver.kind: d, "error": getattr(e, "args", [e])[0]
                           if isinstance(e, Exception) else e.get("reason", e.get("outcome"))})
            continue
        s = await _mode_summary(e, focus, tr)
        successful.append({resolver.kind: d, "title": e["ref_resolved"].get("title"),
                           "authors": e["ref_resolved"].get("authors", []),
                           **s})
    if not successful:
        env = {"outcome": "not_found", "papers": [], "failed": failed,
               "comparison": None}
        env["trace"] = tr.finish(outcome="not_found")
        return env
    if len(successful) == 1:
        env = {"outcome": "resolved", "papers": successful, "failed": failed,
               "comparison": "Only one paper resolved; nothing to compare." if papers_only else
                             "Only one document could be read; nothing to compare."}
        env["trace"] = tr.finish(outcome="resolved", n_compared=1)
        return env
    system, user = _build_comparison_prompt(successful, focus)
    res = await llm_summarize(text=user, instruction=system, max_tokens=3000)
    tr.llm(1)
    comparison = res.get("summary") if isinstance(res, dict) else None
    env = {"outcome": "resolved", "papers": successful, "failed": failed,
           "comparison": comparison}
    env["trace"] = tr.finish(outcome="resolved", n_compared=len(successful))
    return env


async def _read_upload(doc_id: str, ref: dict, tr: AgentTrace) -> dict:
    return await _fetch_user_document(doc_id, tr)


async def _read_page(url: str, ref: dict, tr: AgentTrace) -> dict:
    return await _fetch_and_extract_web(url, tr)


# An upload of the user's (Phase 2.3) is read directly, with no DOI audit. An address
# comes after the papers (10): one that carries a DOI is read as the paper.
parts.add_resolver(parts.Resolver(
    kind="document_id", order=0, read=_read_upload,
    takes=lambda ref: str(ref["document_id"]).strip() if ref.get("document_id") else None))
parts.add_resolver(parts.Resolver(
    kind="url", order=20, takes=lambda ref: ref.get("url") or None, read=_read_page))
