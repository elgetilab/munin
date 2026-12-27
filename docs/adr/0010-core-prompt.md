# 0010: One core prompt file plus a domain block

- Status: **proposed**
- Date: 2026-12-27
- Slices: B2, G7

## Context

The general rules (about 8,900 characters) are identical in all three personas and held
equal by a test. They still contain science: "researchers", DOI rules, citation tools.

## Decision

- B2 stores the core rules once. A persona holds only its domain block. The assembled text
  stays byte-identical.
- A persona file with a complete `params.system` still works, so existing `PERSONAS_DIR`
  users are not affected.
- G7 later moves science wording into the domain blocks. That changes Munin's prompt, so
  it waits until an edition needs it and is measured.

## Alternatives

- **Keep three full files.** Editions would copy the rules and miss fixes.
- **Do both steps at once.** The refactor could no longer be proven identical.

## Consequences

- An edition inherits fixes to the core rules automatically.
- Until G7, an edition's prompt still mentions research. Tool descriptions, the wrap-up
  text and the capabilities block do too, and are part of G7.
