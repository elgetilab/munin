# 0006: Three effect levels, checked in the executor

- Status: **accepted**
- Date: 2026-12-27
- Slices: D2, D3

## Context

CORE-PLAN marks tools read or write and approves writes. Munin's writing tools (plots,
artifacts, plans, the sandbox) only change the user's own workspace. Approving each would
change Munin for everyone. The present gate is a hook: direct calls through `/mcp/*` skip
hooks, temporary chats are exempt, and a crashing hook is ignored.

## Decision

- Levels: **read**; **workspace**, the user's own chat, artifacts, documents and sandbox;
  **external**, anything else.
- Only *external* needs approval. A tool without a mark counts as external. Every core
  tool is marked, and a test enforces it.
- The gate is a fixed step in `execute_mcp_tool`, apart from hooks. If it fails or cannot
  decide, the call does not run.
- External tools are refused in temporary chats, through `/mcp/*`, and inside agents.
- Plan approval stays as a planning aid. It is not a safety gate.

## Alternatives

- **Two levels.** Either every plot asks, or real writes hide among harmless ones.
- **Keep it a hook.** Can be bypassed, and fails open.

## Consequences

- No existing tool is external, so nothing changes by default.
- The content safeguard keeps failing open. That is a separate decision with a different
  cost of failure.
