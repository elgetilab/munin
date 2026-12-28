# Scorecard: docsearch-c4-today

- encoder `bge-base-en-v1.5` | git `03c33d53` | GROBID yes
- 146 questions, 140 passages | 2026-12-28T19:53:18.928081+00:00
- searchable files: docx 38/38, pdf 33/33, md 4/4, xlsx 0/9, pptx 0/4, eml 0/2, scan 3/3, txt 7/7

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 146 | 0.795 | 0.527 | 0.603 | 0.416 | 0.452 | 0.486 | 0.325 | 0.377 |
| docsearch group=cross | 19 | 0.895 | 0.053 | 0.158 | 0.039 | 0.000 | 0.000 | 0.008 | 0.000 |
| docsearch group=de | 63 | 0.762 | 0.508 | 0.635 | 0.353 | 0.397 | 0.460 | 0.230 | 0.349 |
| docsearch group=en | 64 | 0.797 | 0.688 | 0.703 | 0.589 | 0.641 | 0.656 | 0.512 | 0.516 |
| docsearch type=exact | 34 | 0.794 | 0.618 | 0.618 | 0.510 | 0.618 | 0.618 | 0.495 | 0.618 |
| docsearch type=filename | 24 | 0.750 | 0.625 | 0.667 | 0.499 | 0.583 | 0.583 | 0.393 | 0.500 |
| docsearch type=paraphrase | 62 | 0.887 | 0.468 | 0.581 | 0.334 | 0.323 | 0.371 | 0.185 | 0.226 |
| docsearch type=table | 26 | 0.615 | 0.462 | 0.577 | 0.410 | 0.423 | 0.500 | 0.371 | 0.308 |
| docsearch format=docx | 48 | 1.000 | 0.583 | 0.708 | 0.435 | 0.521 | 0.562 | 0.326 | 0.396 |
| docsearch format=eml | 5 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 16 | 1.000 | 0.750 | 0.812 | 0.642 | 0.562 | 0.562 | 0.469 | 0.500 |
| docsearch format=pdf | 37 | 1.000 | 0.757 | 0.838 | 0.602 | 0.649 | 0.703 | 0.463 | 0.541 |
| docsearch format=pptx | 11 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 8 | 1.000 | 0.500 | 0.625 | 0.542 | 0.500 | 0.625 | 0.536 | 0.500 |
| docsearch format=txt | 7 | 1.000 | 0.714 | 0.714 | 0.429 | 0.571 | 0.571 | 0.404 | 0.571 |
| docsearch format=xlsx | 14 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
