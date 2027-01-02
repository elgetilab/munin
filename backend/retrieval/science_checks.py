"""The checks of an answer that only make sense for literature: DOIs, authors and links to
papers (ADR 0015, slice E5). Part of the science pack.

chat_service imports this module only with the pack. Without it none of these checks runs,
no registry is asked, and none of their sentences reaches the user or the model. What every
installation checks stays outside: links to files and claimed actions in chat_service.py
and claim_audit.py, and the source ledger.

The order after a turn, where chat_service calls in here: the ledger's typed references,
``enrich``, the ledger's links, ``verify``, the warning about files, ``warn``, and last the
note about claimed actions. Warnings go in front, so the last one is read first.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Iterable, Optional

import httpx

import citecheck
import site_config
from metrics import observe_citation_claims, observe_citecheck, observe_phantom_urls
from source_ledger import Entry, Ledger, _similar

logger = logging.getLogger(__name__)


async def enrich(ledger: Ledger, sids: Iterable[str]) -> None:
    """Fill cited papers' records from Crossref (citecheck's cached lookup).
    A DOI whose registry title does not match the tool's record is a
    mis-keyed corpus entry: keep the tool's details, drop the DOI."""
    todo = [ledger.entries[s] for s in sids
            if s in ledger.entries and ledger.entries[s].record.get("doi")
            and not ledger.entries[s].record.get("_checked")]
    if not todo:
        return
    try:
        async with httpx.AsyncClient(headers={"User-Agent": citecheck._user_agent()},
                                     follow_redirects=True) as client:
            sem = asyncio.Semaphore(3)

            async def one(e: Entry):
                async with sem:
                    status, cr = await citecheck.lookup(e.record["doi"], client)
                e.record["_checked"] = status
                e.dirty = True
                if status == "missing":
                    e.record["_doi_bad"] = "not registered"
                elif status == "ok" and cr:
                    mine = e.record.get("title") or ""
                    if mine and cr.get("title") and _similar(mine, cr["title"]) < 0.34:
                        e.record["_doi_bad"] = "registered to a different paper"
                    else:
                        for k in ("title", "year", "journal", "volume", "page"):
                            if cr.get(k):
                                e.record[k] = cr[k]
                        if cr.get("authors"):
                            e.record["authors"] = cr["authors"]
            await asyncio.wait_for(asyncio.gather(*(one(e) for e in todo)),
                                   citecheck.OVERALL_TIMEOUT_S)
    except Exception as exc:   # unchecked records still render from the tool data
        logger.info("source ledger: enrich incomplete: %s", exc)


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

    Pure function, no I/O, safe to unit-test.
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
# same shape as the two phantom-URL audits, annotate-only.
#
# Matching is deliberately conservative. It fires on "Surname et al.", the
# form used for an attribution, and it treats a surname as grounded if it
# appears ANYWHERE in the turn's tool payloads. False negatives are fine;
# false positives put a scary warning on a correct answer, which is worse.
_AUTHOR_ATTRIB_RE = re.compile(
    r"(?<![\w'\-])"                       # not mid-word
    r"([A-ZÀ-ÖØ-Þ][\w'\-]*(?:\s+[A-ZÀ-ÖØ-Þ][\w'\-]*)?)"   # Surname / Von Surname
    r"\s+et\s+al\.",
    re.UNICODE,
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
_INITIALS_RE = re.compile(r"^[A-ZÀ-ÖØ-Þ]{1,3}$")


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
    pattern = r"(?<![\w'\-])" + re.escape(surname) + r"(?![\w'\-])"
    return re.search(pattern, payload, re.UNICODE) is not None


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

    Pure function, no I/O, safe to unit-test.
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


async def verify(content: str, tool_calls: Optional[list], grounding: str) -> tuple[str, Optional[dict]]:
    """Look up the cited DOIs (citecheck.py). Returns (content, notes), notes None when
    MUNIN_CITECHECK is off."""
    if citecheck.mode() == "off":
        return content, None
    _, ungrounded, _ = audit_citation_claims_in_content(content, tool_calls, grounding)
    content, notes = await citecheck.run(content, ungrounded)
    observe_citecheck(notes)
    return content, notes


def warn(content: str, tool_calls: Optional[list], grounding: str) -> str:
    """Put a warning in front for paper links and authors that no tool returned."""
    content, links = audit_paper_urls_in_content(content, tool_calls)
    if links:
        logger.warning("phantom paper URLs in conversation: %s", links)
        observe_phantom_urls("paper", len(links))
    content, ungrounded, grounded = audit_citation_claims_in_content(content, tool_calls, grounding)
    if ungrounded:
        logger.warning("ungrounded author attributions in conversation: %s", ungrounded)
    observe_citation_claims(grounded, len(ungrounded))
    return content
