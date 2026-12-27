# 0012: Keyword search in Qdrant, beside the vectors

- Status: **proposed**
- Date: 2026-12-27
- Slices: C4, C5

## Context

Vector search misses part numbers, names and file names. Chat search already uses SQLite
full-text search, with an English stemmer.

## Decision

- Sparse vectors in the document collection, merged with the dense results by rank.
- Our code produces the terms; Qdrant weighs them by rarity. The tokenizer keeps part
  numbers whole and also splits them, and handles umlauts, ß and compound file names.
- File name, type, date and folder are stored as filterable fields.

## Alternatives

- **SQLite full-text search.** Needs a second copy of the access rules, which is the
  mistake ADR 0014 avoids.
- **A search server.** Another service, too heavy for Lite.

## Consequences

- One access filter covers both kinds of search.
- Term rarity is computed over all users' documents, which reveals a little about how
  common a word is. Accepted and noted.
- The trial used an in-memory Qdrant. C4 repeats it on the pinned server version.
