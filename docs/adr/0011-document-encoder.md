# 0011: Documents get their own encoder and a new collection

- Status: **accepted** (C2 built; C4 and C5 follow)
- Date: 2026-12-27
- Slices: C2, C4, C5

## Context

`get_bge()` serves uploads, the router, Notion search and, without a corpus, paper and
web ranking. The router's and the ranking thresholds are tuned to it. A size check cannot
tell two models of equal size apart.

## Decision

- New `DOC_ENCODER` and `get_doc_encoder()`. `get_bge()` does not change.
- The collection stores the encoder's name, its query prefix and the schema version. A
  mismatch stops startup.
- A new encoder means a new collection, built beside the old one and switched by setting.
- The encoder is chosen by C4 on the baseline test, not in advance.
- Lite may use a smaller encoder. Moving data between hosts with different encoders
  re-indexes instead of copying vectors.

## Alternatives

- **Change `get_bge()` and retune the rest.** Large blast radius, no gain.
- **Re-index in place.** No rollback.

## Consequences

- Two encoders in memory. Lite caps retrieval at 3 GB, so C4 measures this.
- Existing uploads need one re-index.
