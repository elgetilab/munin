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

## Measured in C4 (2026-12-28)

[DOCSEARCH-ARMS.md](../DOCSEARCH-ARMS.md) has all numbers, `doc_keywords.py` the rules.

- **Effect,** averaged over 17 pairs of arms: German Recall@10 +8.5 points (+3.1 to +14.0), English
  +0.2 (-6.2 to +6.0), across languages -2.8 (-18.0 to +13.9). With today's encoder alone German
  gains 15.9 points. Exact terms and file names gain most. English paraphrases can lose.
  The recommended encoder loses across languages: 58 to 42 percent of 19 questions. That number
  depends much on the fusion constant and the list length, which were not tuned here.
- **Tried on Qdrant v1.16.3,** the pinned version: one collection with the dense vector unnamed, as
  today, and a sparse vector with the IDF modifier. The first ten equal those in memory for
  all 146 questions.
- **Merge in our code, not on the server.** Near copies often have equal keyword scores. The
  server then orders them by point id, which is random and new at every upload. Ours lets them
  share a position. Recall is the same, the order is repeatable. It costs a second query.
- **One access filter** covers both lists. With two users who hold copies of the same files no
  passage of the other one came back.
- **Rarity over all users** is visible in the order: with a second user's files, 20 of 146 questions
  got another first ten. The newer client library has a setting that counts rarity within
  a filter. It was not tried, and v1.16.3 may not know it.
- German compounds are not split and words are not stemmed. The dense list has to cover that.
- Type, date and folder as filterable fields were not part of the measurement. The file name was
  used as a keyword field, not as a filter.

## Built in C5 (2026-12-28)

- The rules are in `backend/retrieval/doc_keywords.py` now, and the benchmark imports them.
  Their version is part of the index description: a changed rule needs a new index.
- The merge is the measured one, in our code. `score` in a search result is then the merged
  value: it orders the hits of one answer and is no similarity.
- File type, upload time and project are filterable. No folder is stored, because uploads have none.
- When documents are withheld (ADR 0014), both lists go as deep as the search has to look, and
  the check runs on the merged list.
