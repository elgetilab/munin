"""Harness hand-off hints (small-context harness, Phase 3.6;
AGENT-SPECIALISATION-REVIEW.md section 4 point 1: the harness decides).

When a turn calls web_search and then web_fetch on a URL that search returned,
the web_fetch result gets a one-line note naming ``source`` on that URL: source
reads the full text and quotes verbatim spans into the ledger, where web_fetch
hands back a summary that drops details. A hint only; the call itself is never
blocked, rewritten or redirected. Once per URL per turn.

Only for a harness-decided turn (``TurnModel.decides == "harness"``) that can
reach ``source``. Off unless MUNIN_HANDOFF_HINTS is on (on/1/true); with it off
nothing here runs and no message changes.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional


def enabled() -> bool:
    return (os.environ.get("MUNIN_HANDOFF_HINTS") or "off").strip().lower() in ("on", "1", "true")


@dataclass
class TurnHandoffs:
    """Per-turn state: URLs web_search returned, and URLs already hinted."""
    search_urls: set = field(default_factory=set)
    hinted: set = field(default_factory=set)


def _norm(url) -> str:
    """Match key: no fragment, no trailing slash, case-folded scheme and host."""
    if not isinstance(url, str):
        return ""
    url = url.strip().split("#", 1)[0].rstrip("/")
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url
    host, slash, path = rest.partition("/")
    return f"{scheme.lower()}://{host.lower()}{slash}{path}"


def _search_urls(result) -> list[str]:
    if not isinstance(result, dict) or result.get("error"):
        return []
    return [r["url"] for r in (result.get("results") or [])
            if isinstance(r, dict) and isinstance(r.get("url"), str) and r["url"]]


def hint_text(url: str) -> str:
    ref = json.dumps([{"url": url}])
    return (f"[Harness: this page came from web_search. To quote it, "
            f"source(refs={ref}, mode=\"qa\", question=\"...\") reads its full text "
            f"and returns the verbatim supporting sentence; this web_fetch result is "
            f"a summary that drops details.]")


def after_tools(tool_calls: Iterable[dict], results: Iterable[dict], turn: TurnHandoffs,
                decides: Optional[str], source_available: Callable[[], bool]) -> dict[str, str]:
    """{tool_call_id: hint} for this step's web_fetch results, then the step's
    web_search URLs are recorded for later steps. A fetch in the same step as
    the search cannot have come from its results, so it is checked against
    earlier steps only."""
    if decides not in (None, "harness"):
        return {}
    results = list(results)
    args = {tc.get("id"): tc.get("arguments") or {} for tc in tool_calls}
    hints: dict[str, str] = {}
    checked_source = None
    for res in results:
        if res.get("name") != "web_fetch":
            continue
        out = res.get("result")
        if isinstance(out, dict) and out.get("error"):
            continue
        url = args.get(res.get("id"), {}).get("url")
        key = _norm(url)
        if not key or key in turn.hinted or key not in turn.search_urls:
            continue
        if checked_source is None:
            checked_source = bool(source_available())
        if not checked_source:
            break
        turn.hinted.add(key)
        hints[res["id"]] = hint_text(url.strip())
    for res in results:
        if res.get("name") == "web_search":
            turn.search_urls.update(k for k in map(_norm, _search_urls(res.get("result"))) if k)
    return hints
