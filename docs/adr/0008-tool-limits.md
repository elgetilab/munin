# 0008: Every tool has a time and an output limit

- Status: **proposed**
- Date: 2026-12-27
- Slices: D1

## Context

The common executor has no time limit. Some tools block the event loop, where no limit
can fire and every chat stalls. One default would break agents: a single model call inside
`source` may take 300 seconds. The model's copy of a result is capped at 8,000 characters,
but the full result is still streamed and saved.

## Decision

- First move blocking work into threads.
- Each tool declares a limit; the default applies to undeclared ones. Values come from the
  recorded `mcp_tool_duration_seconds`, not from guesses. Agents get their own.
- The stored and streamed result has a cap too.
- A timeout ends in a clear tool error and its own metric.

## Alternatives

- **One limit for all.** Too short for agents or too long for lookups.
- **Run each tool in a process that can be killed.** Too heavy for the gain.

## Consequences

- A thread or a sandbox run may continue after its limit. The sandbox has its own limit of
  at most 120 seconds.
