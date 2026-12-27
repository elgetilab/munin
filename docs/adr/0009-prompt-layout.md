# 0009: Changing context goes into the new user message

- Status: **proposed**
- Date: 2026-12-27
- Slices: B3 to B6

## Context

The clock, to the minute, and the sources, scripts and handoff blocks come before all
history, so most follow-up turns read the history again. CORE-PLAN moves changing blocks
behind the history. Several templates in use reject a system message there, and the hosted
fallback moves it back to the top. The current model can resume its cache only from saved
points, so the gain may be smaller than expected.

## Decision

- Measure cached tokens before moving anything (B3).
- Fixed text first: core rules, persona, capabilities, then project, profile and memory.
- Text that changes per turn goes inside the final user message, for the model only. It is
  not saved and not shown. The sources block stays last, which it needs.
- Date in the fixed part; exact time in the per-turn part.
- Tools the conversation has called stay in its tool list.

## Alternatives

- **Second system message.** Not valid on every supported model.
- **Leave it.** Keep this option if B3 shows little to gain after B4.
- **Tune the engine's cache points.** Can help as well, but the layout should not depend on
  one engine.

## Consequences

- `_build_full_system_prompt` and `assemble_context` both change, on the normal and the
  compacted path, and token budgets must count the new part.
- Text beside the user's words may be weighted differently. Hence one block per commit.
