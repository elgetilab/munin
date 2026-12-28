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

## Measured in C4 (2026-12-28)

[DOCSEARCH-ARMS.md](../DOCSEARCH-ARMS.md) has all numbers. The owner has not chosen yet.

- BGE reads 512 tokens. 76 percent of the German chunks are longer, and 22 percent of the German
  text is never seen. No English chunk is cut. Shorter chunks alone do not help BGE.
- Seven multilingual encoders were compared, all with MIT or Apache-2.0 licences. With keywords
  (ADR 0012) the fastest and smallest on disk, granite-embedding-107m-multilingual, is level in
  Recall@10 with models five times its size: German 46 to 70 percent, across languages 0
  to 42, English 66 to 67.
- **Recommended for C5:** that encoder, stored as a 32-bit file, chunks of at most 256 of its tokens, with
  keywords, on Lite too.
- **It does not meet C5's criterion as written.** The lower bound for English is -7.8 points, the
  limit is -5. Only two arms with large encoders pass, both at -4.7, and without the questions about
  files that are not indexed they miss too (-5.9). The set has too few English questions to decide this.
- Two encoders in memory: about 0.4 GB more for the recommended one. Measured at Lite's worst
  moment (3 GB, two parsers at their limit): it fits from a 32-bit file, as e5-small does. Converted from the
  published 16-bit file at each start it does not: the kernel keeps dropping and re-reading
  model pages, and BGE questions take 106 ms instead of 21. The larger encoders do not fit there.
- The 16-bit form of an encoder is fast only on CPUs with support for it. An index is
  built and searched in 32 bit.
