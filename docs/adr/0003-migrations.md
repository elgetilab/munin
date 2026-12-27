# 0003: Versioned, forward-only migrations per store

- Status: **proposed**
- Date: 2026-12-27
- Slices: A2, C5

## Context

Auth has a `schema_migrations` table. `chat_store.py` adds missing columns without a
version. `user_docs` records neither schema nor encoder. Nothing tests an upgrade from the
previous release, and one existing step needs a script that the upgrade guide does not
mention.

## Decision

- Every store carries a schema version. Cheap migrations run forwards at startup.
- Expensive ones (re-parsing, re-indexing) are explicit operator commands with a dry run,
  progress and resume. Startup refuses or clearly reports a store that needs one.
- No downgrade scripts. Rollback is a backup, or the old collection kept beside the new.
- CI upgrades a synthetic data set from the previous release.

## Alternatives

- **One migration tool for all stores.** SQLite, Qdrant and Neo4j have little in common.
- **Re-index automatically at startup.** Could keep a service down for a long time.

## Consequences

- Each release needs a small fixture of the previous one.
- Operators may have to run one named command. The changelog says so.
