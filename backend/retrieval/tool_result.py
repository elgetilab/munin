"""
Tool-result serialisation for the model-facing ``tool`` message.

A tool result is handed back to the model as the ``content`` of a
``tool``-role message. It used to be ``json.dumps(result)[:8000]`` — a
raw character slice, which turns any oversized result into *syntactically
broken JSON*. The model then parses garbage and either silently re-quotes
it or gets confused (P1 #15 from the 2026-05 internal harness audit).

``truncate_tool_result`` always returns a string that is **valid JSON**
and within the character budget. Three tiers:

1. Fits  -> the result serialised unchanged.
2. Too large but shaped as a dict with lists (the common case:
   paper_search / web_search / search / deep_research / tool_search /
   get_citations) -> shorten long strings first, then drop items from the
   end of whichever list is largest, with a ``_truncated`` note; a bare
   list is trimmed from the end. Still valid, correctly typed JSON.
3. Anything else (a huge string field, no trimmable list, or a single
   item bigger than the whole budget) -> wrap into
   ``{"_truncated": true, "note": ..., "preview": "<prefix>"}``. The
   preview is a JSON string value, valid even when the prefix cuts mid
   structure.
"""

from __future__ import annotations

import copy
import json
import os
from typing import Any

# Character budget for a tool result in the model-facing message. ~2K
# tokens. Char-based (not token-based) to match the prior behaviour;
# a token-budgeted variant is a possible follow-up.
TOOL_RESULT_CHAR_LIMIT = 8000


def _dumps(obj: Any) -> str:
    # Compact separators: the spaces after "," and ":" cost tokens and carry
    # nothing (about 8% of a search result in Sage tokens, measured
    # 2026-11-30). Anything that pattern-matches a tool message must allow
    # both forms (chat_context._SID_RE).
    return json.dumps(obj, default=str, separators=(",", ":"))


def _largest_list_key(d: dict) -> str | None:
    """Return the dict key whose list value serialises largest, or None
    if the dict has no non-empty list values."""
    best_key = None
    best_len = 0
    for k, v in d.items():
        if isinstance(v, list) and v:
            size = len(_dumps(v))
            if size > best_len:
                best_key, best_len = k, size
    return best_key


def _generic_wrap(serialised: str, limit: int) -> str:
    """Last-resort: wrap a too-large dump into a valid JSON object whose
    ``preview`` field is a (truncated) string. Guaranteed <= limit."""
    # Budget the preview conservatively: JSON-escaping can expand the
    # prefix (quotes, backslashes, control chars), so leave generous
    # headroom for the wrapper keys + escaping, then shrink if needed.
    note = (
        f"tool result was {len(serialised)} chars, too large to include "
        f"in full; showing a prefix"
    )
    preview_budget = max(0, limit - len(note) - 120)
    preview = serialised[:preview_budget]
    while True:
        wrapped = _dumps(
            {"_truncated": True, "note": note, "preview": preview}
        )
        if len(wrapped) <= limit or not preview:
            return wrapped
        # Overshot (escaping expanded it) — drop 10% of the preview and retry.
        preview = preview[: max(0, int(len(preview) * 0.9) - 1)]


def _cap_strings(x: Any, cap: int) -> tuple[Any, int]:
    """Copy of `x` with every string longer than `cap` cut to its first `cap`
    chars plus an ellipsis; also returns how many strings were cut."""
    if isinstance(x, str):
        return (x[:cap].rstrip() + " [...]", 1) if len(x) > cap else (x, 0)
    if isinstance(x, dict):
        out, n = {}, 0
        for k, v in x.items():
            out[k], m = _cap_strings(v, cap)
            n += m
        return out, n
    if isinstance(x, list):
        out, n = [], 0
        for v in x:
            w, m = _cap_strings(v, cap)
            out.append(w)
            n += m
        return out, n
    return x, 0


def _lists(d: dict) -> list[str]:
    return [k for k, v in d.items() if isinstance(v, list) and v]


# Text fields are shortened to these lengths, in turn, before any list item is
# dropped: a passage cut to its first 400 chars still carries the finding, a
# dropped passage carries nothing.
STRING_CAPS = (1500, 1000, 700, 400, 250)


def _truncate_shorten(result: Any, limit: int, caps: tuple = STRING_CAPS,
                      purpose: str = "to fit the context budget") -> str:
    """Serialise ``result`` for a model-facing tool message, guaranteeing
    the output is valid JSON within ``limit`` characters.

    Over the limit, a dict is first shortened (long strings cut, see
    STRING_CAPS), then list items are dropped from the end of whichever list
    is largest at the time, so the top-ranked items of every list survive
    (before 2026-11 all items of the single largest list went first: a search
    envelope lost all 8 evidence passages and kept its lower-ranked hits).
    A note says what was cut. A bare list is trimmed from the end."""
    serialised = _dumps(result)
    if len(serialised) <= limit:
        return serialised

    if isinstance(result, dict) and _lists(result):
        shortened = 0
        target = result
        for cap in caps:
            target, shortened = _cap_strings(result, cap)
            if len(_dumps(target)) <= limit:
                break
        target = copy.deepcopy(target)
        counts = {k: len(target[k]) for k in _lists(target)}

        def with_note() -> dict:
            parts = [f"{k}: {len(target[k])} of {n} shown" for k, n in counts.items()
                     if len(target[k]) < n]
            if shortened:
                parts.append(f"{shortened} long texts shortened")
            return {**target, "_truncated": "; ".join(parts) + f" ({purpose})"}

        while True:
            out = _dumps(with_note())
            if len(out) <= limit:
                return out
            live = [k for k in counts if target[k]]
            if not live:
                break
            biggest = max(live, key=lambda k: len(_dumps(target[k])))
            target[biggest].pop()
        # Even empty lists overflowed (huge non-list fields): fall through.
    elif isinstance(result, list) and result:
        items = copy.deepcopy(result)
        original_count = len(items)
        while items:
            items.pop()  # drop from the end
            note = (
                f"[{original_count - len(items)} of {original_count} "
                f"items omitted to fit the context budget]"
            )
            out = _dumps(items + [note])
            if len(out) <= limit:
                return out

    # Tier 3: generic preview wrap.
    return _generic_wrap(serialised, limit)


def cap_stored_result(result: Any, limit: int) -> Any:
    """The result that is streamed to the browser and stored, at most ``limit``
    characters as JSON (ADR 0008). The same object when it fits. Long texts are
    shortened first; list items go only when that is not enough."""
    if len(_dumps(result)) <= limit:
        return result
    caps = tuple(limit // n for n in (2, 4, 10, 40, 200))
    out = json.loads(_truncate_shorten(result, limit, caps, "the result was too large"))
    if isinstance(result, dict) and isinstance(out, dict) and out.get("_truncated") is True:
        # Nothing but a prefix is left; keep what says whether the call worked.
        for key in ("error", "model_text"):
            if key in result:
                out[key] = str(result[key])[:500] if key == "error" and result[key] else result[key]
    return out


def _truncate_drop(result: Any, limit: int) -> str:
    """The cutter before 2026-11 (MUNIN_TOOL_RESULT_CUT=drop): drops items
    from the end of the single largest list."""
    serialised = _dumps(result)
    if len(serialised) <= limit:
        return serialised

    # Tier 2: trim items off the dominant list.
    trimmable: Any = None
    list_key: str | None = None
    if isinstance(result, dict):
        list_key = _largest_list_key(result)
        if list_key is not None:
            trimmable = result
    elif isinstance(result, list) and result:
        trimmable = result

    if trimmable is not None:
        target = copy.deepcopy(trimmable)
        items = target[list_key] if list_key is not None else target
        original_count = len(items)
        while items:
            items.pop()  # drop from the end
            if list_key is not None:
                note = (
                    f"{original_count - len(items)} of {original_count} "
                    f"items omitted to fit the context budget"
                )
                candidate = dict(target)
                candidate["_truncated"] = note
                out = _dumps(candidate)
            else:
                # Bare list: append the note as a trailing string element
                # so the structure stays a JSON array.
                note = (
                    f"[{original_count - len(items)} of {original_count} "
                    f"items omitted to fit the context budget]"
                )
                out = _dumps(items + [note])
            if len(out) <= limit:
                return out
        # Even an empty list overflowed (huge non-list fields) — fall through.

    # Tier 3: generic preview wrap.
    return _generic_wrap(serialised, limit)


def cut_mode() -> str:
    """MUNIN_TOOL_RESULT_CUT: `shorten` (strings first, then items across
    lists) or `drop` (the old cutter). `shorten` is the default since the
    2026-11-25 user-failure regression (scorecards/userfail/2026-11-25_full-*,
    2026-11-26_mech-*); `drop` turns it off."""
    m = (os.environ.get("MUNIN_TOOL_RESULT_CUT") or "shorten").strip().lower()
    return m if m in ("shorten", "drop") else "shorten"


def truncate_tool_result(result: Any, limit: int = TOOL_RESULT_CHAR_LIMIT) -> str:
    """Serialise ``result`` for a model-facing tool message, guaranteeing
    the output is valid JSON within ``limit`` characters."""
    if cut_mode() == "shorten":
        return _truncate_shorten(result, limit)
    return _truncate_drop(result, limit)



# ---------------------------------------------------------------------------
# Lean search envelopes (small-context harness, Phase 2.1)
# ---------------------------------------------------------------------------
# The model-facing copy of a search result keeps every hit but drops what the
# model never needs: engine bookkeeping, duplicated metadata, trace ids, empty
# fields. Measured 2026-11-30 on stored turns: the model uses hits deep in the
# list (deepest used hit within the top 5 only about half the time), so hits
# are never dropped here; authors stay complete (a cut list invites invented
# names, see bibref.py). It removes keys rather than whitelisting them, so
# ledger `sid`s and fields added later pass through. The stored result (UI,
# ledger) is untouched: callers project after Ledger.annotate.

_WEB_HIT_DROP = ("engine", "matched_by", "metadata_available")
_SEARCH_HIT_DROP = ("score",)
_SEARCH_FALSE_DROP = ("thin_evidence", "escalated")


def _drop_empty(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def _lean_web_hit(hit: Any) -> Any:
    if not isinstance(hit, dict):
        return hit
    out = {k: v for k, v in hit.items() if k not in _WEB_HIT_DROP}
    bib = out.pop("bibliographic", None)
    if isinstance(bib, dict):
        title = out.get("title") or ""
        btitle = bib.get("title") or ""
        if btitle and (not title or title.endswith("...") or len(btitle) > len(title)):
            out["title"] = btitle
        for k in ("authors", "year", "doi", "journal"):
            if bib.get(k) not in (None, "", []) and out.get(k) in (None, "", []):
                out[k] = bib[k]
    return _drop_empty(out)


def _lean_search_hit(hit: Any) -> Any:
    if not isinstance(hit, dict):
        return hit
    out = {k: v for k, v in hit.items() if k not in _SEARCH_HIT_DROP}
    if isinstance(out.get("relevance"), float):
        out["relevance"] = round(out["relevance"], 2)
    return _drop_empty(out)


def lean_result(tool_name: str, result: Any) -> Any:
    """The model-facing copy of a `web_search` or `search` result (see the
    block comment above) or of a code or artifact tool's result (_CODE_TOOLS,
    Phase 2.2a); any other tool's result is returned unchanged.
    MUNIN_LEAN_RESULTS=off turns it off."""
    if (os.environ.get("MUNIN_LEAN_RESULTS") or "on").strip().lower() in ("off", "0", "false"):
        return result
    if not isinstance(result, dict):
        return result
    try:
        if tool_name == "web_search":
            out = {k: v for k, v in result.items()
                   if k not in ("queries_executed",)}
            if isinstance(out.get("results"), list):
                out["results"] = [_lean_web_hit(h) for h in out["results"]]
            return _drop_empty(out)
        if tool_name == "search":
            out = dict(result)
            trace = out.pop("trace", None)
            if isinstance(trace, dict) and trace.get("outcome") not in (None, "resolved"):
                out["outcome"] = trace["outcome"]
            for k in _SEARCH_FALSE_DROP:
                if out.get(k) is False:
                    out.pop(k)
            if isinstance(out.get("ranked"), list):
                out["ranked"] = [_lean_search_hit(h) for h in out["ranked"]]
            return _drop_empty(out)
        if tool_name in _CODE_TOOLS and lean_code_on():
            return _lean_code(result)
    except Exception:  # never cost the model its tool result
        return result
    return result


# Phase 2.2a: code and artifact tools. Ids the model never uses (the
# conversation id, code and file hashes, the sandbox proxy URL next to the
# `external_url` it is told to link, row timestamps) leave the model-facing
# copy; artifact ids, versions, sizes and figure summaries stay, and so does
# edit_python's `resulting_code` (the only full view of the source once the
# run_python arguments are elided). Measured 2026-12-01: 14% of run_python
# result tokens since the Sage cutover.
def lean_code_on() -> bool:
    """MUNIN_LEAN_CODE=on enables the code-tool projection. Off by default:
    the 2026-12-01 userfail A/B (scorecards/userfail/2026-12-01_full-*) was
    not flat: 22.7 vs 20.3 pass (p=0.36), criteria 178 vs 167 (sign p=0.08),
    concentrated in the code_error and tool_failure cases (37 vs 25)."""
    return (os.environ.get("MUNIN_LEAN_CODE") or "off").strip().lower() in ("on", "1", "true")


_CODE_TOOLS = frozenset({
    "run_python", "edit_python", "compute", "compile_latex",
    "create_artifact", "update_artifact", "list_artifacts", "read_artifact",
    "show_protein",
})
_CODE_DROP = frozenset({"conversation_id", "code_sha", "created_at", "updated_at"})
_CODE_ITEM_DROP = frozenset({"sha256", "conversation_id", "created_at", "updated_at"})


def _lean_code_item(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    out = {k: v for k, v in item.items() if k not in _CODE_ITEM_DROP}
    if out.get("external_url") and "display_url" in out:
        out.pop("display_url")
    return out


def _lean_code(result: dict) -> dict:
    out = {k: v for k, v in result.items() if k not in _CODE_DROP}
    for k in ("artifacts", "tex_artifact", "pdf_artifact"):
        v = out.get(k)
        if isinstance(v, list):
            out[k] = [_lean_code_item(i) for i in v]
        elif isinstance(v, dict):
            out[k] = _lean_code_item(v)
    # compile_latex repeats tex_artifact and pdf_artifact in `artifacts`, and
    # its stdout_tail is the same pdflatex output as log_tail; a clean build
    # needs neither log.
    named = [out[k] for k in ("tex_artifact", "pdf_artifact") if isinstance(out.get(k), dict)]
    if named and isinstance(out.get("artifacts"), list) and all(a in named for a in out["artifacts"]):
        out.pop("artifacts")
    if out.get("log_tail") and "stdout_tail" in out:
        out.pop("stdout_tail")
    if out.get("success") is True and not out.get("errors"):
        out.pop("log_tail", None)
        out.pop("stdout_tail", None)
    return _lean_code_item(out)
