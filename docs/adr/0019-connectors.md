# 0019: Connectors are workers that hand files to retrieval

- Status: **proposed**
- Date: 2026-12-27
- Slices: G1 to G3

## Context

File shares and mailboxes should stay in step with Munin. An upload always creates a new
document today, with no source id, version or replacement.

## Decision

- A connector runs as its own worker and sends files to an internal endpoint. Retrieval
  stays the only writer of documents.
- Documents gain a source, an outside id and a version. A new version is written before the
  old one is removed.
- A connector's documents belong to its own principal and one collection (ADR 0014).
- G1 reads a folder that the host mounts, with one audience and no stored credentials.
- Deletions run only after a complete listing, with a marker file in the root and a cap on
  the share removed per run.
- G2 maps file rights to Munin users and groups. An unmapped right means no access.
- G3 stores mail credentials encrypted, with the key outside the database, readable only by
  the worker.

## Alternatives

- **Sync inside retrieval.** Long jobs and outside credentials in the main service.
- **Reuse the paper upload hook.** That feeds the shared paper corpus, not user documents.

## Consequences

- One mount through one service account does not show per-user rights. G1 says so plainly.
