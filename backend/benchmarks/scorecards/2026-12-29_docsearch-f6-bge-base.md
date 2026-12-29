# Scorecard: docsearch-f6-bge-base

- encoder `bge-base-en-v1.5` | git `09b43ae4-dirty` | GROBID yes
- 463 questions, 318 passages | 2026-12-29T01:53:34.982838+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 0/19, pptx 0/10, eml 4/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.821 | 0.648 | 0.685 | 0.569 | 0.533 | 0.570 | 0.425 | 0.434 |
| docsearch group=cross | 19 | 0.895 | 0.053 | 0.105 | 0.032 | 0.000 | 0.000 | 0.004 | 0.000 |
| docsearch group=de | 63 | 0.810 | 0.556 | 0.683 | 0.400 | 0.444 | 0.508 | 0.276 | 0.397 |
| docsearch group=en | 64 | 0.828 | 0.625 | 0.672 | 0.514 | 0.562 | 0.625 | 0.468 | 0.406 |
| docsearch group=en2 | 317 | 0.817 | 0.707 | 0.722 | 0.646 | 0.577 | 0.606 | 0.471 | 0.473 |
| docsearch type=exact | 108 | 0.824 | 0.556 | 0.574 | 0.426 | 0.519 | 0.546 | 0.412 | 0.509 |
| docsearch type=filename | 87 | 0.828 | 0.793 | 0.805 | 0.747 | 0.701 | 0.724 | 0.571 | 0.598 |
| docsearch type=paraphrase | 181 | 0.884 | 0.652 | 0.702 | 0.565 | 0.459 | 0.514 | 0.329 | 0.337 |
| docsearch type=table | 87 | 0.678 | 0.609 | 0.667 | 0.576 | 0.540 | 0.563 | 0.494 | 0.379 |
| docsearch format=docx | 147 | 1.000 | 0.735 | 0.803 | 0.646 | 0.585 | 0.646 | 0.463 | 0.408 |
| docsearch format=eml | 13 | 1.000 | 0.846 | 0.846 | 0.746 | 0.846 | 0.846 | 0.733 | 0.846 |
| docsearch format=md | 48 | 1.000 | 0.833 | 0.896 | 0.754 | 0.646 | 0.667 | 0.545 | 0.458 |
| docsearch format=pdf | 116 | 1.000 | 0.836 | 0.871 | 0.733 | 0.698 | 0.750 | 0.532 | 0.621 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.692 | 0.692 | 0.682 | 0.692 | 0.692 | 0.680 | 0.692 |
| docsearch format=txt | 30 | 1.000 | 0.867 | 0.867 | 0.660 | 0.667 | 0.700 | 0.450 | 0.600 |
| docsearch format=xlsx | 42 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
