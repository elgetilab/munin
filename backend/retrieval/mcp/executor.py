"""
MCP Tool Executor.

Maps tool names to their implementations and handles execution.

Argument validation: before dispatch, ``execute_mcp_tool`` validates the
caller's ``arguments`` against the per-tool ``inputSchema`` declared in
``mcp/schemas.py``. Schema mismatches (wrong type, wrong shape, missing
required key, out-of-range integer) short-circuit with an ``{"error":
...}`` result so the model can self-correct on its next turn instead of
running a tool with garbage inputs. The gate is permissive on extra
unknown keys (the dispatcher already ignores them via
``arguments.get(...)``) so an over-eager model can't dead-end the turn
on a harmless extra field.

Validators of the core tools compile once at module import, those of an
extension's tools when it registers them (``_dispatch.add_tool``); a malformed
schema raises at startup with a useful pointer
rather than failing the first user request that exercises it.
"""

import ast
import asyncio
import json
import logging
import time
import warnings

from jsonschema import Draft202012Validator, ValidationError

import packs
import tool_traits
from metrics import observe_tool
from tool_result import cap_stored_result

from . import action_gate
from .context import current_action_scope
from ._dispatch import compile_validator, get_dispatcher, verify_dispatch_registry  # noqa: F401
# Importing the dispatchers module triggers every @register_tool
# decorator at import time so the registry is populated before any
# request lands. main.py calls verify_dispatch_registry() at startup
# to catch schema/executor drift.
from . import dispatchers  # noqa: F401
from .schemas import DISABLED_TOOLS, MCP_TOOLS

logger = logging.getLogger(__name__)


def _build_validators() -> dict[str, Draft202012Validator]:
    """Compile a Draft 2020-12 validator per tool. Runs check_schema first
    so a typo in MCP_TOOLS (e.g. ``"type": "intgeer"``) blows up at import
    with a clear message instead of silently passing every payload."""
    out: dict[str, Draft202012Validator] = {}
    for name, meta in MCP_TOOLS.items():
        schema = meta.get("inputSchema")
        if not isinstance(schema, dict):
            continue
        out[name] = compile_validator(name, schema)
    return out


_VALIDATORS: dict[str, Draft202012Validator] = _build_validators()


# ---------------------------------------------------------------------------
# Argument type coercion (tool-call robustness)
# ---------------------------------------------------------------------------
# Models emit JSON-ish arguments, not JSON: `top_k: "5"` instead of 5,
# `filters: "year:2023"` instead of an object, `top_k: 5.0` instead of 5. The
# first two are rejected by the schema validator and burn a tool call; the
# THIRD is worse, because jsonschema accepts an integral float as "integer" and
# the call then dies deeper in with "slice indices must be integers", which
# reaches the model as an opaque `Tool execution failed`.
#
# MEASURED 2026-08-26: the `search` tool went from a 0.000 error rate on
# Qwen3.6-35B-A3B to 0.122 on Qwen3.8-27B with no code change between the runs.
# Every failure was one of these three shapes. Model-emitted argument types are
# a moving target, so normalise them here rather than per tool.
#
# Deliberately CONSERVATIVE: only widen when the schema names a scalar type and
# the value converts losslessly and unambiguously. A string is parsed as JSON
# for object/array targets only when it actually parses AND yields the declared
# type, so `"year:2023"` is still rejected (it is not JSON) while
# `'{"year":"2023"}'` is accepted. Anything ambiguous is left alone for the
# validator to reject with its clear message.
#
# Defensive hardening (v1.1 review, 2026-10): the review counted 7 + 1 + 1
# rejections of `top_k` / `queries` as coercion misses, but all but one predate
# this coercion's deploy (248a419, 2026-08-27); the one later case was a
# truncated, malformed array that nothing can safely repair. So this is not a
# measured cause. It covers shapes the strict json.loads would still miss: a
# quoted number ('"5"'), a Python list repr with single quotes, a trailing
# comma, or JSON encoded twice. _parse_literal reads those with json first and
# ast.literal_eval second (literals only, never eval), and the declared-type
# check below still applies to whatever comes out. literal_eval also reads
# Python-only spellings such as '0x10' (16) or '1+2j'; that is harmless, since
# a value of the wrong type is still dropped by that check.
_UNPARSED = object()
_LITERAL_MAX_CHARS = 100_000


def _parse_literal_once(text: str):
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        # RecursionError: a deeply nested '[[[[...' string; leave it to the validator.
        pass
    try:
        with warnings.catch_warnings():
            # Invalid escapes like "\_" warn under literal_eval; not our concern.
            warnings.simplefilter("ignore")
            return ast.literal_eval(text)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return _UNPARSED


def _parse_literal(value: str):
    """Parse a JSON or Python literal the model sent as a string, unwrapping
    one level of double encoding. Returns _UNPARSED when it is not one."""
    text = value.strip()
    if not text or len(text) > _LITERAL_MAX_CHARS:
        return _UNPARSED
    parsed = _parse_literal_once(text)
    if isinstance(parsed, str) and parsed.strip() and parsed.strip() != text:
        parsed = _parse_literal_once(parsed.strip())
    return parsed


def _coerce_scalar(value, want: str):
    """Return a coerced value, or None if no safe coercion applies."""
    if want == "integer":
        if isinstance(value, bool):
            return None                      # bool is an int subclass; never widen
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            t = value.strip()
            try:
                return int(t)
            except ValueError:
                try:
                    f = float(t)
                except ValueError:
                    parsed = _parse_literal(t)
                    if isinstance(parsed, int) and not isinstance(parsed, bool):
                        return parsed
                    if isinstance(parsed, float) and parsed.is_integer():
                        return int(parsed)
                    return None
                return int(f) if f.is_integer() else None
        return None
    if want == "number":
        if isinstance(value, bool):
            return None
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                parsed = _parse_literal(value)
                if isinstance(parsed, (int, float)) and not isinstance(parsed, bool):
                    return float(parsed)
                return None
        return None
    if want == "boolean":
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        return None
    if want == "string":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        return None
    if want in ("object", "array"):
        if isinstance(value, str):
            parsed = _parse_literal(value)
            if want == "object" and isinstance(parsed, dict):
                return parsed
            if want == "array" and isinstance(parsed, list):
                return parsed
        return None
    return None


def _declared_types(prop_schema: dict) -> list[str]:
    """Types a property accepts, flattening the `anyOf`/list spellings."""
    if not isinstance(prop_schema, dict):
        return []
    t = prop_schema.get("type")
    if isinstance(t, str):
        return [t]
    if isinstance(t, list):
        return [x for x in t if isinstance(x, str)]
    out = []
    for sub in prop_schema.get("anyOf") or prop_schema.get("oneOf") or []:
        out.extend(_declared_types(sub))
    return out


def coerce_argument_types(tool_name: str, arguments: dict) -> dict:
    """Widen model-emitted argument types toward the tool's declared schema.

    Returns a NEW dict when anything changed, else `arguments` unchanged, so
    the no-coercion path stays allocation-free and behaviour-identical.
    """
    if not isinstance(arguments, dict) or not arguments:
        return arguments
    schema = (MCP_TOOLS.get(tool_name) or {}).get("inputSchema") or {}
    props = schema.get("properties")
    if not isinstance(props, dict):
        return arguments
    out = None
    for key, value in arguments.items():
        want = _declared_types(props.get(key) or {})
        if not want or value is None:
            continue
        # Already one of the declared types: leave it completely alone.
        if any(_matches(value, w) for w in want):
            continue
        for w in want:
            coerced = _coerce_scalar(value, w)
            if coerced is not None:
                if out is None:
                    out = dict(arguments)
                out[key] = coerced
                logger.info("coerced %s.%s from %s to %s", tool_name, key,
                            type(value).__name__, w)
                break
    return out if out is not None else arguments


def _matches(value, want: str) -> bool:
    if want == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if want == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if want == "boolean":
        return isinstance(value, bool)
    if want == "string":
        return isinstance(value, str)
    if want == "object":
        return isinstance(value, dict)
    if want == "array":
        return isinstance(value, list)
    if want == "null":
        return value is None
    return False


def partition_by_concurrency_safety(
    tool_calls: list[dict],
) -> tuple[list[tuple[int, dict]], list[tuple[int, dict]]]:
    """Split ``tool_calls`` into (safe, unsafe), each tagged with its
    original index so callers can reassemble output in declared order.

    A tool is unsafe iff its MCP_TOOLS entry declares
    ``is_concurrency_safe: False``. Default is safe — most tools are
    read-only (paper_search, web_search, etc.) and gather happily.
    Mutators (``create_artifact``, ``update_artifact``, ``run_python``,
    ``compile_latex``, ``edit_python``, ``sandbox_reset``,
    ``save_artifact_to_documents``) flip the flag so the dispatcher
    serialises them.

    The model can emit unsafe tools in any order; we run them in
    declared order so the resulting state matches what the model would
    expect from reading its own tool-call list.
    """
    safe: list[tuple[int, dict]] = []
    unsafe: list[tuple[int, dict]] = []
    for idx, tc in enumerate(tool_calls):
        meta = MCP_TOOLS.get(tc.get("name") or "", {})
        bucket = safe if meta.get("is_concurrency_safe", True) else unsafe
        bucket.append((idx, tc))
    return safe, unsafe


# Narrow, per-tool argument aliases applied BEFORE schema validation.
# The model occasionally calls an artifact tool with `id` (the key our
# create_artifact result returns) instead of the schema's `artifact_id`,
# and a rejected-but-otherwise-correct call can knock it off its plan
# (chat 5e27dfa4, 2026-06-16). Remap that one known slip rather than
# reject. Kept deliberately minimal (one alias, artifact tools only):
# broad synonym normalisation would silently mask real arg-naming bugs we
# would rather see surface in the validation_error metric. Add an entry
# only with a logged slip to justify it.
_ARG_ALIASES: dict[str, dict[str, str]] = {
    "update_artifact": {"id": "artifact_id"},
    "read_artifact": {"id": "artifact_id"},
    "save_artifact_to_documents": {"id": "artifact_id"},
}


def _normalize_aliases(tool_name: str, arguments: dict) -> dict:
    """Copy known alias keys onto their canonical names when the canonical
    key is absent. Non-destructive: an explicit canonical key always wins,
    and the alias key is left in place (the artifact schemas don't set
    ``additionalProperties: false``, so a leftover ``id`` is harmless)."""
    if tool_name == "edit_python":
        return _repair_edit_python_args(arguments)
    if tool_name in _EDITS_CANONICAL:
        arguments = _repair_edits_args(tool_name, arguments)
    aliases = _ARG_ALIASES.get(tool_name)
    if not aliases or not isinstance(arguments, dict):
        return arguments
    patched = dict(arguments)
    for alias, canonical in aliases.items():
        if canonical not in patched and alias in patched:
            patched[canonical] = patched[alias]
    return patched


# edit_python failed 81% of the time in the v1.1 review window: the model
# spells one {old, new} edit the way other editors do (`old_str`/`new_str`,
# `old_string`/`new_string` + `replace_all`, `find`/`replace`), or sends a
# `replacements` list of such pairs. Each pair maps onto exactly one `edits`
# entry, so rebuild that shape. Only complete pairs are mapped; a bare `code`
# or `code`/`new_code` is ambiguous (a whole new script, or a snippet?) and is
# left to fail with the example in _ARG_SHAPE_HINTS. `replace_all` is dropped:
# apply_edits refuses an `old` that matches more than once, so it cannot
# silently patch the wrong place.
_EDIT_PAIR_KEYS = (
    ("old", "new"),
    ("old_str", "new_str"),
    ("old_string", "new_string"),
    ("find", "replace"),
)


def _as_edit(obj, canonical=("old", "new")):
    """The canonical pair for a dict carrying one known pair of keys, else None."""
    if not isinstance(obj, dict):
        return None
    for old_key, new_key in _EDIT_PAIR_KEYS:
        if old_key in obj and new_key in obj:
            return {canonical[0]: obj[old_key], canonical[1]: obj[new_key]}
    return None


def _repair_edit_python_args(arguments: dict, canonical=("old", "new"),
                             tool_name: str = "edit_python") -> dict:
    if not isinstance(arguments, dict):
        return arguments
    old_key, new_key = canonical
    edits = arguments.get("edits")
    if isinstance(edits, dict):
        edits = [edits]
    if isinstance(edits, list):
        fixed = [e if isinstance(e, dict) and old_key in e and new_key in e
                 else (_as_edit(e, canonical) or e) for e in edits]
    elif "edits" in arguments:
        return arguments                      # a string: coercion's job
    elif isinstance(arguments.get("replacements"), list):
        fixed = [_as_edit(e, canonical) for e in arguments["replacements"]]
        if not fixed or None in fixed:
            return arguments
    else:
        one = _as_edit(arguments, canonical)
        if one is None:
            return arguments
        fixed = [one]
    if fixed == arguments.get("edits"):
        return arguments
    patched = dict(arguments)
    patched["edits"] = fixed
    logger.info("repaired %s arguments into edits (keys: %s)",
                tool_name, sorted(arguments))
    return patched


# update_artifact and compile_latex take the same search/replace edits as
# edit_python, spelled {old_str, new_str} (v1.1, replacing unified diffs). The
# same slips get the same repair, mapped onto that spelling, so an {old, new}
# pair learned from edit_python also works here. A top-level pair is only
# folded into `edits` when no full body (`content` / `source`) was sent;
# otherwise the call is left for the tool to reject as ambiguous.
_EDITS_CANONICAL: dict[str, tuple[str, str]] = {
    "update_artifact": ("old_str", "new_str"),
    "compile_latex": ("old_str", "new_str"),
}


def _repair_edits_args(tool_name: str, arguments: dict) -> dict:
    if not isinstance(arguments, dict):
        return arguments
    if "edits" not in arguments and "replacements" not in arguments and (
        arguments.get("content") or arguments.get("source")
    ):
        return arguments
    return _repair_edit_python_args(
        arguments, canonical=_EDITS_CANONICAL[tool_name], tool_name=tool_name
    )


# One-line example of the correct call, appended to a validation error for
# tools whose wrong shapes we deliberately do not guess at.
_ARG_SHAPE_HINTS: dict[str, str] = {
    "edit_python": (
        'expected {"edits": [{"old": "<exact snippet from the code you ran>", '
        '"new": "<replacement>"}]}, e.g. {"edits": [{"old": "x = 1", "new": "x = 2"}]}'
    ),
    "update_artifact": (
        'to change part of an artifact, expected {"artifact_id": "art_...", '
        '"edits": [{"old_str": "<exact snippet from the current version>", '
        '"new_str": "<replacement>"}]}; to replace all of it, '
        '{"artifact_id": "art_...", "content": "<complete new text>"}'
    ),
    "compile_latex": (
        'expected {"source": "<complete LaTeX>"} for a new document, or '
        '{"artifact_id": "art_...", "edits": [{"old_str": "<exact snippet>", '
        '"new_str": "<replacement>"}]} to change and recompile an existing one'
    ),
}


def _format_validation_error(
    tool_name: str, errs: list[ValidationError]
) -> str:
    """Produce a single human + model-readable line listing EVERY schema
    error. Leads with the tool name so the model knows which call needs
    fixing, then lists each problem as ``pointer: message`` so the model
    can fix all of them in one retry. We used to report only the first
    error with a "(N more suppressed)" count, but hiding co-equal failures
    is what let a call missing BOTH `artifact_id` and `content` strand the
    model one fix at a time (chat 5e27dfa4, 2026-06-16)."""
    parts = []
    for e in errs:
        pointer = "/".join(str(p) for p in e.absolute_path) or "(root)"
        parts.append(f"{pointer}: {e.message}")
    msg = f"invalid arguments for {tool_name!r}: " + "; ".join(parts)
    hint = _ARG_SHAPE_HINTS.get(tool_name)
    return f"{msg}. {hint}" if hint else msg


def _timeout_message(tool_name: str, seconds: float) -> str:
    text = f"{tool_name} did not finish within {seconds:g} seconds and was stopped."
    if tool_traits.effect(tool_name) == "read":
        return text + " Try a narrower request or another tool."
    return text + (" Its change may still have been made: check before you "
                   "repeat the call.")


def _needs_approval(tool_name: str) -> bool:
    """Whether the call goes to action_gate instead of its handler. When that
    cannot be told, it does."""
    try:
        return tool_traits.acts_outside(tool_name)
    except Exception:
        logger.exception("the effect of tool %s could not be read", tool_name)
        return True


async def execute_mcp_tool(tool_name: str, arguments: dict) -> dict:
    """
    Execute an MCP tool and return the result.

    Args:
        tool_name: Name of the tool to execute
        arguments: Tool arguments

    Returns:
        Tool result as a dictionary
    """
    # P1 #12: time + outcome counter for every dispatch.
    # Outcomes: validation_error | unknown_tool | timeout | error | success,
    # and held | refused for an external tool.
    t0 = time.monotonic()
    outcome = "error"
    try:
        asks = _needs_approval(tool_name)
        # An external tool only runs its preview here, whatever its own limit.
        seconds, characters = ((action_gate.LIMIT_S, tool_traits.DEFAULT_MAX_OUTPUT) if asks
                               else tool_traits.limits(tool_name))
        try:
            async with asyncio.timeout(seconds) as clock:
                result = await _dispatch_mcp_tool(tool_name, arguments)
        except TimeoutError:
            if not clock.expired():
                raise
            if asks:
                outcome = "refused"
                return action_gate.refusal(tool_name, "Its preview took too long.")
            outcome = "timeout"
            logger.warning("tool %s stopped after %g s", tool_name, seconds)
            return {"error": _timeout_message(tool_name, seconds), "timed_out": True}
        capped = cap_stored_result(result, characters)
        if capped is not result:
            logger.warning("tool %s: result over %d characters, shortened", tool_name, characters)
            result = capped
        # Truthy check, not key-presence: tools like `run_python` return
        # an envelope with an `"error": null` field on success (the null
        # is meaningful — "no exception was raised"). Treating the key's
        # mere presence as failure misclassifies every successful
        # run_python / compile_latex / sandbox call as outcome="error",
        # which we saw in the live metrics on 2026-05-26.
        err = result.get("error") if isinstance(result, dict) else None
        if err:
            if isinstance(err, str) and err.startswith("invalid arguments"):
                outcome = "validation_error"
            elif isinstance(err, str) and err.startswith("Unknown tool"):
                outcome = "unknown_tool"
            elif asks and result.get("action_refused"):
                outcome = "refused"
            else:
                outcome = "error"
        else:
            outcome = "held" if asks else "success"
        return result
    finally:
        observe_tool(tool_name, outcome, time.monotonic() - t0)


async def _dispatch_mcp_tool(tool_name: str, arguments: dict) -> dict:
    """Validation + dispatch. Wrapped by ``execute_mcp_tool`` so the
    instrumentation lives in one place.

    The per-tool dispatch table now lives in ``mcp/dispatchers.py``
    (P2 #19); this function is just the validator + a registry
    lookup. ``verify_dispatch_registry`` runs at startup so a
    schema/executor mismatch can't reach a real request."""
    arguments = _normalize_aliases(tool_name, arguments or {})
    if tool_name == "search":
        # A call that only sent `queries` would otherwise fail on the
        # required `query`; search() reports the queries it did not run.
        from .tools.search_agent import fill_search_query
        arguments = fill_search_query(arguments)
    arguments = coerce_argument_types(tool_name, arguments)
    if tool_name == "edit_python" or tool_name in _EDITS_CANONICAL:
        # A string `edits` is skipped by the first repair pass and only
        # becomes a list in coercion, so its entries ({old, new} sent to
        # update_artifact, say) get their key mapping here. Idempotent.
        arguments = _normalize_aliases(tool_name, arguments)
    validator = _VALIDATORS.get(tool_name)
    if validator is not None:
        errs = sorted(
            validator.iter_errors(arguments or {}),
            key=lambda e: tuple(str(p) for p in e.absolute_path),
        )
        if errs:
            return {"error": _format_validation_error(tool_name, errs)}
    fn = get_dispatcher(tool_name) if tool_name not in DISABLED_TOOLS else None
    if fn is None:
        if str(tool_name).split(".")[0].lower() == "labkit" and packs.has("labkit_hints"):
            # 56 lab runs called labkit (a Python library) as a tool
            # (LABKIT-016-PLAN.md): say where it goes.
            return {"error": (
                f"Unknown tool: {tool_name}. labkit is a Python library, not a "
                f"tool: call it inside run_python, for example "
                f"run_python(code=\"import labkit; print(labkit.guide('fit'))\")."
            )}
        return {"error": f"Unknown tool: {tool_name}"}
    if _needs_approval(tool_name):
        # The gate (ADR 0006). An external tool never gets past this point: its
        # handler is called only by action_runner, for an approved action.
        try:
            return await action_gate.hold(tool_name, arguments or {})
        except Exception:
            logger.exception("the approval step of tool %s failed", tool_name)
            return action_gate.refusal(tool_name, "The approval step failed.")
    # Code a tool calls, an agent for example, cannot propose actions.
    scope = current_action_scope.set(None)
    try:
        return await fn(arguments or {})
    except Exception as e:
        return {"error": f"Tool execution failed: {e}"}
    finally:
        current_action_scope.reset(scope)
