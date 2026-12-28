# Scorecard: docsearch-c4-bge-t512

- encoder `bge-base-en-v1.5` | git `03c33d53` | GROBID yes
- 146 questions, 164 passages | 2026-12-28T19:54:05.291641+00:00
- searchable files: docx 38/38, pdf 33/33, md 4/4, xlsx 0/9, pptx 0/4, eml 0/2, scan 3/3, txt 7/7

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 146 | 0.795 | 0.486 | 0.548 | 0.402 | 0.397 | 0.466 | 0.323 | 0.322 |
| docsearch group=cross | 19 | 0.895 | 0.053 | 0.105 | 0.036 | 0.000 | 0.000 | 0.008 | 0.000 |
| docsearch group=de | 63 | 0.762 | 0.413 | 0.508 | 0.320 | 0.286 | 0.413 | 0.229 | 0.286 |
| docsearch group=en | 64 | 0.797 | 0.688 | 0.719 | 0.592 | 0.625 | 0.656 | 0.510 | 0.453 |
| docsearch type=exact | 34 | 0.794 | 0.559 | 0.618 | 0.485 | 0.559 | 0.618 | 0.484 | 0.529 |
| docsearch type=filename | 24 | 0.750 | 0.625 | 0.667 | 0.474 | 0.458 | 0.583 | 0.351 | 0.375 |
| docsearch type=paraphrase | 62 | 0.887 | 0.371 | 0.452 | 0.305 | 0.258 | 0.339 | 0.187 | 0.194 |
| docsearch type=table | 26 | 0.615 | 0.538 | 0.577 | 0.461 | 0.462 | 0.462 | 0.414 | 0.308 |
| docsearch format=docx | 48 | 1.000 | 0.521 | 0.646 | 0.366 | 0.396 | 0.521 | 0.260 | 0.271 |
| docsearch format=eml | 5 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 16 | 1.000 | 0.750 | 0.750 | 0.671 | 0.562 | 0.625 | 0.550 | 0.438 |
| docsearch format=pdf | 37 | 1.000 | 0.703 | 0.730 | 0.634 | 0.595 | 0.649 | 0.519 | 0.514 |
| docsearch format=pptx | 11 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 8 | 1.000 | 0.500 | 0.625 | 0.537 | 0.500 | 0.625 | 0.533 | 0.500 |
| docsearch format=txt | 7 | 1.000 | 0.571 | 0.714 | 0.381 | 0.571 | 0.571 | 0.356 | 0.571 |
| docsearch format=xlsx | 14 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
