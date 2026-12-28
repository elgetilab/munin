# 0005: Extensions register at startup through one module

- Status: **accepted**
- Date: 2026-12-27
- Slices: B1

## Context

The tool catalog, argument validators, disabled tools and the `tool_search` index are
built when modules are imported. In an offline trial a tool registered later passed the
startup check and then ran without argument checks. The internal package is called `mcp`,
the same name as the official MCP SDK, so an extension that used both would collide.

## Decision

- `MUNIN_EXTENSIONS` lists Python packages. Each has a `register()` that uses only
  `munin_ext`.
- `register_tool(name, description, input_schema, handler, effect, timeout_s, max_output,
  resident, parallel_safe, produces_artifact, backs_claims, returns_model_text)`,
  `register_hook(...)` and `register_router_example(...)`. `effect` and the limits are
  required from the first version, even before they are enforced (ADR 0006, 0008). Until
  then an external tool logs a warning at startup.
- An extension gets the account key and the chat of the current call, not the e-mail
  address, and can save a text artifact.
- Order at startup: core hooks, extensions, personas, verification.
- A broken extension, a duplicate name or an unknown API version stops startup with a
  clear message.
- Built-in packs use the same internal registry, but their needs (routes, search tiers,
  UI) are not public (ADR 0015).
- Extensions are trusted code, installed by the operator, running inside the service.

## Alternatives

- **Load at import.** Invites import cycles and gives poor errors.
- **Let extensions import internal modules.** Every refactor would break an edition.
- **Extensions as separate MCP servers.** Better isolation, but no hooks, no access to the
  caller's documents, and another process to run. Possible later beside this.

## Consequences

- Import-time structures have to be filled in place or built on first use.
- Scripts that import `chat_service` directly must call the loader themselves.
