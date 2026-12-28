"""
MCP dispatch registry (P2 #19).

Replaces the 39-branch if/elif chain in ``executor.py`` with a
decorator-driven map of tool names to dispatcher functions. A
dispatcher is a tiny shim that pulls arguments off the dict and
calls the underlying tool implementation in ``mcp/tools/*.py``
with explicit kwargs — exactly the per-tool argument shape the
old chain had, just localised.

The startup-time consistency check (``verify_dispatch_registry``)
catches the three failure modes the old shape allowed:

  - schema declares a tool with no executor branch (silent
    "Unknown tool: foo" at first call)
  - executor branch with no schema entry (validator does nothing;
    invalid arguments reach the tool)
  - duplicate registration (last-wins, hard to spot)

The check raises at boot — internal developer invariant, not
operator config. Wired from ``main.py`` startup.
"""

from __future__ import annotations

from typing import Awaitable, Callable, Optional

Dispatcher = Callable[[dict], Awaitable[dict]]


# Tools that appear in MCP_TOOLS for schema/discovery purposes but are NOT
# dispatched through the executor. Currently empty: delegate_to_persona (the
# former sole member, intercepted by chat_service) was removed at A4. Anything
# added here must have a written rationale.
_SCHEMA_ONLY: frozenset[str] = frozenset()


_REGISTRY: dict[str, Dispatcher] = {}


def register_tool(name: str):
    """Decorator: bind ``name`` to the decorated async dispatcher.

    Raises at registration time if ``name`` is already bound — a
    duplicate is almost always a copy-paste bug, and surfacing it at
    import is much friendlier than silently overwriting."""

    def decorator(fn: Dispatcher) -> Dispatcher:
        if name in _REGISTRY:
            raise RuntimeError(
                f"duplicate MCP tool dispatcher: {name!r} "
                f"(already bound to {_REGISTRY[name].__qualname__})"
            )
        _REGISTRY[name] = fn
        return fn

    return decorator


def compile_validator(name: str, schema: dict):
    """A Draft 2020-12 validator for a tool's arguments. Checks the schema
    itself first, so a typo (``"type": "intgeer"``) stops the start with a clear
    message instead of silently passing every payload."""
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError

    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as e:
        raise RuntimeError(
            f"MCP_TOOLS[{name!r}].inputSchema is not a valid "
            f"Draft 2020-12 schema: {e.message}"
        ) from e
    return Draft202012Validator(schema)


def add_tool(name: str, spec: dict, handler: Dispatcher) -> bool:
    """Add a tool while the service starts: catalog entry, argument validator
    and dispatcher together, so none of the three can be missing. ``spec`` is
    an ``MCP_TOOLS`` entry. Raises RuntimeError for a name that is taken or a
    schema that is not valid. Returns False, adding nothing, for a tool listed
    in MUNIN_DISABLED_TOOLS."""
    from .executor import _VALIDATORS
    from .schemas import DISABLED_TOOLS, MCP_TOOLS

    if name in _REGISTRY or name in MCP_TOOLS:
        raise RuntimeError(f"a tool named {name!r} already exists")
    validator = compile_validator(name, spec["inputSchema"])
    if name in DISABLED_TOOLS:
        return False
    MCP_TOOLS[name] = spec
    _VALIDATORS[name] = validator
    _REGISTRY[name] = handler
    return True


def get_dispatcher(name: str) -> Optional[Dispatcher]:
    """Lookup. Returns None if no dispatcher is registered for ``name``."""
    return _REGISTRY.get(name)


def registered_names() -> frozenset[str]:
    """Snapshot of every registered tool name."""
    return frozenset(_REGISTRY.keys())


def verify_dispatch_registry() -> None:
    """Cross-check the registry against ``MCP_TOOLS``. Raises
    ``RuntimeError`` on mismatch (drift in either direction)."""
    # Lazy import: ``schemas`` and ``_dispatch`` are siblings; importing
    # at module top would create an import cycle once schemas imports
    # back to register things (it doesn't today, but the lazy form is
    # cheap insurance).
    from .schemas import DISABLED_TOOLS, MCP_TOOLS

    declared = frozenset(MCP_TOOLS.keys())
    registered = registered_names()
    expected_registered = declared - _SCHEMA_ONLY

    missing = expected_registered - registered
    # Switched-off tools keep their dispatchers but leave MCP_TOOLS.
    extra = registered - declared - DISABLED_TOOLS

    problems: list[str] = []
    if missing:
        problems.append(
            f"schemas declare {sorted(missing)} but no dispatcher is registered"
        )
    if extra:
        problems.append(
            f"dispatchers registered for {sorted(extra)} that are not in MCP_TOOLS"
        )
    if problems:
        raise RuntimeError(
            "MCP dispatch registry is out of sync with MCP_TOOLS:\n  - "
            + "\n  - ".join(problems)
        )


# ---------------------------------------------------------------------------
# Test helpers (NOT part of the public surface).
# ---------------------------------------------------------------------------


def _clear_registry_for_tests() -> None:
    _REGISTRY.clear()


def _snapshot_for_tests() -> dict[str, str]:
    return {name: fn.__qualname__ for name, fn in _REGISTRY.items()}
