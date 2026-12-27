# 0002: A small, marked public contract

- Status: **proposed**
- Date: 2026-12-27
- Slices: A2, B1

## Context

CORE-PLAN names BACKEND-API.md, the extension interface, persona and skill formats,
settings and the test-case format as contract. BACKEND-API.md is about 3,000 lines and
covers admin, ingest and internal routes too. Promising all of it would make most work a
major version.

## Decision

- Contract is only what is marked **stable**: marked routes in BACKEND-API.md, `munin_ext`,
  the persona and skill formats, settings listed as supported, the user-failure case
  format, and the names in ADR 0001.
- `munin_ext` has its own `API_VERSION`. An extension states the one it needs, and startup
  refuses a version it cannot serve.
- Breaking a stable part needs a major version. Everything else may change with a
  changelog line.
- Every release has a "For downstream editions" section: new settings, changed behaviour,
  required steps.

## Alternatives

- **All of BACKEND-API.md.** Freezes internals that change weekly.
- **Nothing until v2.** Editions could not rely on anything.

## Consequences

- Someone has to mark the routes once, and reviews must check the marks.
