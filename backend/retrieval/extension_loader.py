"""Loads extensions while the service starts (ADR 0005). Internal: extensions
use munin_ext.py, which passes its calls on to here.

Whatever is wrong with an extension raises ExtensionError, and the service does
not start. Running without a tool or hook the operator asked for would be worse
than not running.
"""
from __future__ import annotations

import importlib
import inspect
import logging
import os
import re
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

import tool_traits

logger = logging.getLogger(__name__)

# MAJOR.MINOR. MINOR grows when something is added, MAJOR when an existing
# extension could break, and then only together with a major Munin version.
API_VERSION = "1.0"

_NAME = re.compile(r"[a-z][a-z0-9_]{1,63}")
_VERSION = re.compile(r"(\d+)\.(\d+)")

_current: Optional[str] = None      # the extension being loaded
_registering = False                # true while its register() runs
_loaded: list[str] = []


class ExtensionError(RuntimeError):
    """An extension that cannot be used. The message names it and says why."""


@dataclass(frozen=True)
class Document:
    """An uploaded document, as a document check sees it. ``owner_id`` is an
    account key. ``conversation_id`` and ``project_id`` are None when the
    document was uploaded outside a chat or project, or when it is not known."""
    id: str
    filename: str
    owner_id: str
    conversation_id: Optional[str] = None
    project_id: Optional[str] = None


# Asked by document_access before a document goes to a model. All must agree.
document_checks: list[Callable[[str, list[Document]], Awaitable[dict]]] = []


def _fail(why: str) -> ExtensionError:
    return ExtensionError(f"extension {_current!r}: {why}")


def _need_register(what: str) -> None:
    if not _registering:
        who = f"extension {_current!r}: " if _current else ""
        raise ExtensionError(f"{who}{what} was called outside register(). Extensions add "
                             "tools and hooks only while Munin starts.")


def _positive(value: object, kinds) -> bool:
    return isinstance(value, kinds) and not isinstance(value, bool) and value > 0


def add_tool(name, *, description, input_schema, handler, effect, timeout_s, max_output,
             resident, parallel_safe, produces_artifact, backs_claims, returns_model_text,
             preview, recognises_repeats) -> None:
    _need_register("register_tool")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise _fail(f"tool name {name!r} must be 2 to 64 lower-case letters, digits or "
                    "underscores and start with a letter")
    where = f"tool {name!r}: "
    if name in tool_traits.reserved_names():
        raise _fail(where + "the name belongs to Munin")
    if not isinstance(description, str) or not description.strip():
        raise _fail(where + "description is empty")
    if not isinstance(input_schema, dict) or input_schema.get("type") != "object":
        raise _fail(where + 'input_schema must be a JSON Schema with "type": "object"')
    if not inspect.iscoroutinefunction(handler):
        raise _fail(where + "handler must be an async function")
    if effect not in tool_traits.EFFECTS:
        raise _fail(where + f"effect must be one of {', '.join(tool_traits.EFFECTS)}, not {effect!r}")
    external = effect == "external"
    if external and not inspect.iscoroutinefunction(preview):
        raise _fail(where + "an external tool needs preview, an async function that returns "
                            "target, old and new; the user is asked with it")
    if not external and (preview is not None or recognises_repeats):
        raise _fail(where + "preview and recognises_repeats are only for external tools")
    if not _positive(timeout_s, (int, float)) or not _positive(max_output, int):
        raise _fail(where + "timeout_s and max_output must be positive numbers")
    claims = frozenset([backs_claims] if isinstance(backs_claims, str) else backs_claims)
    if claims - tool_traits.CLAIM_KINDS:
        raise _fail(where + f"backs_claims may contain {sorted(tool_traits.CLAIM_KINDS)}, "
                            f"not {sorted(claims - tool_traits.CLAIM_KINDS)}")

    async def run(arguments: dict) -> dict:
        result = await handler(arguments)
        if not isinstance(result, dict):
            logger.error("tool %s returned %s instead of a dict", name, type(result).__name__)
            if external:
                # An error result would say that nothing was changed.
                raise TypeError(f"{name} returned no usable result")
            return {"error": f"{name} returned no usable result"}
        return {**result, tool_traits.MODEL_TEXT_KEY: True} if returns_model_text else result

    from mcp._dispatch import add_tool as add_to_catalog
    spec = {"name": name, "description": description.strip(), "inputSchema": input_schema,
            "is_concurrency_safe": bool(parallel_safe) and not external}
    try:
        added = add_to_catalog(name, spec, run)
    except RuntimeError as e:
        raise _fail(where + str(e)) from e
    if not added:
        logger.info("extension %s: tool %s is switched off (MUNIN_DISABLED_TOOLS)", _current, name)
        return
    tool_traits.add(name, tool_traits.Traits(
        extension=_current, effect=effect, timeout_s=timeout_s, max_output=max_output,
        resident=bool(resident), produces_artifact=bool(produces_artifact), backs_claims=claims,
        preview=preview, recognises_repeats=bool(recognises_repeats)))


def add_hook(kind, func, *, match_tools) -> None:
    _need_register("register_hook")
    import hooks
    if isinstance(match_tools, str):
        match_tools = [match_tools]
    try:
        hooks.register(kind, match_tools=match_tools)(func)
    except (TypeError, ValueError, AttributeError) as e:
        raise _fail(f"hook: {e}") from e


def add_document_check(func) -> None:
    _need_register("register_document_check")
    if not inspect.iscoroutinefunction(func):
        raise _fail("a document check must be an async function")
    document_checks.append(func)


def add_router_example(query, profile) -> None:
    _need_register("register_router_example")
    if not all(isinstance(v, str) and v.strip() for v in (query, profile)):
        raise _fail("a router example needs a query and a profile")
    import router
    router.EXTENSION_EXAMPLES.append({"query": query, "profile": profile, "source": _current})


def current_caller() -> dict:
    from mcp.context import current_action_id, current_conversation_id, current_user_email
    return {"user_id": current_user_email.get(), "conversation_id": current_conversation_id.get(),
            "action_id": current_action_id.get()}


async def save_artifact(title: str, content: str, content_type: str) -> dict:
    from mcp.tools.artifacts import create_artifact
    row = await create_artifact(title=title, content=content, content_type=content_type)
    if row.get("error"):
        raise ExtensionError(row["error"])
    return {"registered_artifact_id": row["id"], "filename": row["title"],
            "content_type": row["content_type"], "source": row["source"], "version": row["version"]}


def _check_api(module) -> None:
    wanted = getattr(module, "MUNIN_EXT_API", None)
    m = _VERSION.fullmatch(wanted) if isinstance(wanted, str) else None
    if m is None:
        raise _fail(f'must say which interface it was written for: MUNIN_EXT_API = "{API_VERSION}"')
    major, minor = map(int, API_VERSION.split("."))
    if int(m[1]) != major or int(m[2]) > minor:
        raise _fail(f"needs munin_ext {wanted}, this Munin has {API_VERSION}")


def load_all(names: Optional[str] = None) -> list[str]:
    """Import and register the packages in MUNIN_EXTENSIONS, in that order.
    Called once at startup, after the core hooks and before the personas."""
    global _current, _registering
    raw = os.getenv("MUNIN_EXTENSIONS", "") if names is None else names
    for name in (n.strip() for n in raw.split(",")):
        if not name:
            continue
        if name in _loaded:
            raise ExtensionError(f"extension {name!r} is listed twice in MUNIN_EXTENSIONS")
        _current = name
        try:
            module = importlib.import_module(name)
            _check_api(module)
            register = getattr(module, "register", None)
            if not callable(register) or inspect.iscoroutinefunction(register):
                raise _fail("has no plain function register()")
            _registering = True
            register()
        except ExtensionError:
            raise
        except Exception as e:
            raise _fail(f"{type(e).__name__}: {e}") from e
        finally:
            _current, _registering = None, False
        _loaded.append(name)
        logger.info("Loaded extension %s", name)
    return list(_loaded)


def verify(profiles) -> None:
    """After the personas are loaded: router examples must name existing ones."""
    import router
    for ex in router.EXTENSION_EXAMPLES:
        if ex["profile"] not in profiles:
            raise ExtensionError(f"extension {ex['source']!r}: router example "
                                 f"{ex['query']!r} names the unknown profile {ex['profile']!r}")
