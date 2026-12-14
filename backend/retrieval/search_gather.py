"""
search(mode="gather", target_n): collect a list of distinct sources
(small-context harness, Phase 3.6; AGENT-SPECIALISATION-REVIEW.md section 3).

A citation list used to take the main loop a dozen or more search calls, each
result entering the 64k context. Here the search tool does it in its own
bounded loop (``inner_loop.run_inner_loop`` on the ``gather`` role): the
caller's query runs first, then the gather model proposes new queries, one per
call, until ``target_n`` distinct sources are found, ``MAX_STEPS`` model calls
are spent, ``MAX_SEARCHES`` searches have run or ``DEADLINE_S`` has passed.

Distinct means a distinct source-ledger key (``Ledger.source_of``: DOI, else
URL, else paper id), so every item gets its own ``sid`` when the chat loop
annotates the result. A hit the ledger cannot key is not citable and is not
counted. What comes back, in about 1.5k tokens: per source the title, year,
DOI or URL and one span quoted verbatim from what the tiers returned (a chunk
from the evidence stage, a corpus excerpt, an OA abstract, a web snippet;
never S2's model-written tldr and never a summary), the queries that ran, and
an ``ex_`` handle with the list as rows (``compute(data_handle=...)``).

Off unless ``MUNIN_SEARCH_GATHER=on``; with it off the search schema has no
``mode`` or ``target_n`` and search runs as before.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import time
import uuid
from typing import Any, Optional

logger = logging.getLogger(__name__)

TARGET_DEFAULT = 8
TARGET_MAX = 20
MAX_STEPS = 6          # gather-model calls
MAX_SEARCHES = 10      # searches, the caller's own query included
DEADLINE_S = 300.0     # wall clock for the whole gather
TOP_K = 10             # ranked hits per search
RESULT_CHARS = 7000    # the whole result as the model sees it, sids included
SID_CHARS = 16         # '"sid":"S123",' that ledger.annotate adds per item
QUOTE_MIN, QUOTE_MAX = 80, 300
TITLE_MAX, QUERY_MAX = 160, 120

SCHEMA_PROPS = {
    "mode": {
        "type": "string",
        "enum": ["normal", "gather"],
        "description": "normal = one search (default). gather = collect a LIST of "
                       "distinct sources for a citation list or reading list: the tool "
                       "runs your query, then further queries of its own, until it has "
                       "target_n sources. Returns each source's title, year, DOI or URL "
                       "and one verbatim quote, the queries it ran and a handle. Use it instead "
                       "of calling search many times.",
        "default": "normal",
    },
    "target_n": {
        "type": "integer",
        "description": f"mode='gather' only: how many distinct sources to collect "
                       f"(default {TARGET_DEFAULT}, at most {TARGET_MAX}).",
        "default": TARGET_DEFAULT,
    },
}
SCHEMA_NOTE = (" mode='gather' with target_n collects a list of distinct sources in one "
               "call (it runs further queries itself); use it for a citation or "
               "reading list instead of repeated searches.")

SYSTEM = (
    "You collect distinct sources for a topic by searching a literature index. "
    "Call search with ONE new query per call. Each query should reach papers the "
    "earlier ones missed: a synonym or the field's own term, a sub-topic, a method, "
    "a named system, organism or material, an application. Do not reword a query "
    "that already ran. Each search tells you how many sources are found so far and "
    "how many are still needed. When the target is met or no new angle is left, "
    "reply DONE."
)


def enabled() -> bool:
    return (os.environ.get("MUNIN_SEARCH_GATHER") or "off").strip().lower() in ("on", "1", "true")


def clamp_target(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return TARGET_DEFAULT
    return max(1, min(TARGET_MAX, n))


def _key(hit: dict) -> Optional[str]:
    """The source-ledger identity of a hit, or None when it is not citable."""
    from source_ledger import Ledger
    src = Ledger.source_of(hit)
    return src[1] if src else None


def _clean(text: Any) -> str:
    """Tags and runs of whitespace out of a span; the words stay as returned."""
    t = re.sub(r"<[^>]{1,40}>", "", str(text or ""))
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


def _cut(text: str, n: int) -> str:
    if len(text) <= n:
        return text
    cut = text[:n].rsplit(" ", 1)[0] if " " in text[:n] else text[:n]
    return cut.rstrip(" ,;:") + " ..."


def _span(hit: dict, evidence: dict) -> str:
    """A verbatim span for a hit: an evidence chunk of the same DOI, else the
    tier's own text (OA: the abstract only, the tldr is model-written)."""
    from source_ledger import norm_doi
    doi = norm_doi(hit.get("doi") or "")
    if doi and evidence.get(doi):
        return evidence[doi]
    if hit.get("source_type") == "oa_paper":
        return _clean(hit.get("span"))
    return _clean(hit.get("snippet"))


class _Gather:
    def __init__(self, query: str, target_n: int, search_kw: dict, tr: Any):
        self.query = query
        self.target_n = target_n
        self.search_kw = search_kw
        self.tr = tr
        self.items: dict = {}           # ledger key -> item, in order found
        self.queries: list = []
        self.deadline = time.monotonic() + DEADLINE_S

    def done(self) -> bool:
        return (len(self.items) >= self.target_n or len(self.queries) >= MAX_SEARCHES
                or time.monotonic() > self.deadline)

    async def search(self, query: str = "") -> dict:
        """One search; the gather model's only tool."""
        from mcp.tools.search_agent import search
        q = " ".join(str(query or "").split())
        if not q:
            return {"error": "search needs a non-empty query"}
        if q.lower() in {x.lower() for x in self.queries}:
            return {"error": f"{q!r} already ran; try a different angle or reply DONE"}
        if len(self.queries) >= MAX_SEARCHES or time.monotonic() > self.deadline:
            return {"error": "the search budget is used up; reply DONE"}
        self.queries.append(q)
        res = await search(query=q, top_k=TOP_K, spans=True, **self.search_kw)
        if not isinstance(res, dict) or res.get("error"):
            err = (res or {}).get("error") if isinstance(res, dict) else "no result"
            self.tr.decide("gather search failed", query=q, error=str(err)[:200])
            return {"error": f"search failed: {err}"}
        from source_ledger import norm_doi
        evidence: dict = {}
        for e in res.get("evidence") or []:
            d = norm_doi(((e or {}).get("ref") or {}).get("doi") or "")
            if d and d not in evidence and e.get("quote"):
                evidence[d] = _clean(e["quote"])
        new = []
        for h in res.get("ranked") or []:
            k = _key(h) if isinstance(h, dict) else None
            if k is None or k in self.items:
                continue
            self.items[k] = self._item(h, evidence)
            new.append({"title": h.get("title"), "year": h.get("year")})
        self.tr.decide("gather search", query=q, n_ranked=len(res.get("ranked") or []),
                       n_new=len(new), found=len(self.items))
        return {"new": new, "found": len(self.items), "target_n": self.target_n,
                "still_needed": max(0, self.target_n - len(self.items))}

    @staticmethod
    def _item(hit: dict, evidence: dict) -> dict:
        # carry the field the ledger keyed on, so annotate keys the item the same way
        from source_ledger import Ledger
        kind_key = Ledger.source_of(hit)
        key, rec = kind_key[1], kind_key[2]
        item = {"title": _cut(_clean(hit.get("title")), TITLE_MAX), "year": hit.get("year"),
                "source_type": hit.get("source_type")}
        if key.startswith("doi:"):
            item["doi"] = rec["doi"]
        elif key.startswith("url:"):
            item["url"] = hit["url"]
        else:
            item["paper_id"] = hit["paper_id"]
        item["quote"] = _span(hit, evidence) or None
        return item

    def task(self) -> str:
        found = "\n".join(f"- {i['title']} ({i.get('year') or 'n.d.'})"
                          for i in list(self.items.values())[:TARGET_MAX])
        ran = "\n".join(f"- {q}" for q in self.queries)
        return (f"Topic: {self.query}\n"
                f"Target: {self.target_n} distinct sources; found so far: "
                f"{len(self.items)}.\n\nQueries already run:\n{ran}\n\n"
                f"Sources found so far:\n{found or '- none'}\n\n"
                "Search for the sources still missing.")


def _size(env: dict) -> int:
    """Characters of ``env`` as the tool message renders it, sids included."""
    from tool_result import _dumps
    return len(_dumps(env)) + SID_CHARS * len(env.get("items") or [])


def _fit(items: list, render) -> list:
    """Cut the quotes so ``render(items)`` stays within RESULT_CHARS; when even
    the shortest quotes do not fit, drop items from the end, so the result is
    never cut by the tool-result limit (which would leave found and the list
    out of step)."""
    if not items:
        return items

    def cut(per):
        return [{**i, "quote": _cut(i["quote"], per) if i.get("quote") else None}
                for i in items]
    bare = _size(render([{**i, "quote": None} for i in items]))
    per = min(QUOTE_MAX, (RESULT_CHARS - bare) // len(items))
    out = cut(max(QUOTE_MIN, per))
    while per > QUOTE_MIN and _size(render(out)) > RESULT_CHARS:   # escaped non-ASCII
        per = max(QUOTE_MIN, per * 4 // 5)
        out = cut(per)
    while len(out) > 1 and _size(render(out)) > RESULT_CHARS:
        out.pop()
    return out


def _write_handle(rows: list, provenance: dict) -> Optional[str]:
    """The list as rows behind an ``ex_`` handle, the format source(mode='extract')
    writes and compute(data_handle=...) reads."""
    from mcp.tools.source import EXTRACT_DIR
    handle = "ex_" + uuid.uuid4().hex[:16]
    schema = ["title", "year", "doi", "url", "paper_id", "source_type", "quote"]
    try:
        os.makedirs(EXTRACT_DIR, exist_ok=True)
        with open(os.path.join(EXTRACT_DIR, handle + ".json"), "w") as f:
            json.dump({"schema": schema,
                       "rows": [{c: r.get(c) for c in schema} for r in rows],
                       "provenance": provenance}, f)
    except OSError as exc:
        logger.warning("search gather: handle write failed: %s", exc)
        return None
    return handle


async def gather(query: str, target_n: Any = TARGET_DEFAULT, *,
                 filters: Optional[dict] = None, depth: str = "normal",
                 language: Optional[str] = None, seeds: Any = None) -> dict:
    """Collect ``target_n`` distinct sources for ``query`` (module docstring).
    ``seeds``: a `queries` list the model sent; they run before the loop."""
    from agent_trace import AgentTrace
    from inner_loop import InnerTool, run_inner_loop
    q = " ".join(str(query or "").split())
    if not q:
        return {"error": "search requires a non-empty query"}
    n = clamp_target(target_n)
    tr = AgentTrace("search", mode="gather", query=q, target_n=n)
    g = _Gather(q, n, {"filters": filters, "depth": depth, "language": language}, tr)

    first = await g.search(q)
    stopped = "target"
    from mcp.tools.search_agent import _query_list
    ok = not first.get("error")
    for s in _query_list(seeds):
        if g.done():
            break
        res = await g.search(s)       # a repeat of the query is refused, not run
        ok = ok or not res.get("error")
    if not ok:      # every search failed: the tiers are down, no model calls
        tr.finish(outcome="error", reason=str(first["error"])[:200])
        return {"error": first["error"]}
    if not g.done():
        tool = InnerTool(
            "search", "Search the literature index with one query.",
            {"type": "object",
             "properties": {"query": {"type": "string", "description": "One new query."}},
             "required": ["query"]},
            g.search)
        res = await run_inner_loop("gather", SYSTEM, g.task(), [tool], max_steps=MAX_STEPS,
                                   max_tokens=1024, stop=lambda _calls: g.done(),
                                   purpose="search_gather", trace=tr)
        stopped = "model_done" if res.stopped == "answer" else res.stopped
    if len(g.items) >= n:
        stopped = "target"
    elif len(g.queries) >= MAX_SEARCHES:
        stopped = "max_searches"
    elif time.monotonic() > g.deadline:
        stopped = "deadline"

    import source_ledger
    rows = list(g.items.values())[:n]
    shown_queries = [_cut(x, QUERY_MAX) for x in g.queries]
    cites = source_ledger.enabled()

    def render(items, handle="ex_" + "0" * 16):
        found = len(items)
        complete = found >= n
        why = "size" if len(items) < len(rows) else stopped
        note = f"Found {found} of {n} distinct sources with {len(g.queries)} searches."
        if len(items) < len(rows):
            note += f" {len(rows) - found} more were found but did not fit in this result."
        if not complete:
            note += (f" The gather stopped first ({why}), so the list is partial: say so "
                     "rather than padding it from memory.")
        if cites and items:
            note += " Cite each source by its sid."
        if handle:
            note += " Pass `handle` to compute(data_handle=...) to use the list as a table."
        return {"mode": "gather", "found": found, "target_n": n, "complete": complete,
                "stopped": why, "items": items, "queries": shown_queries,
                **({"handle": handle} if handle else {}), "note": note}

    items = _fit(rows, render)
    handle = _write_handle(items, {"tool": "search", "mode": "gather", "query": q,
                                   "queries": g.queries}) if items else None
    env = render(items, handle)
    env["trace"] = tr.finish(outcome="resolved" if env["complete"] else "partial",
                             found=env["found"], n_queries=len(g.queries),
                             stopped=env["stopped"])
    return env
