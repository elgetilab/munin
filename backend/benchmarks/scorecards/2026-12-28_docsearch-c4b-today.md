# Scorecard: docsearch-c4b-today

- encoder `bge-base-en-v1.5` | git `03c33d53` | GROBID yes
- 463 questions, 314 passages | 2026-12-28T19:44:35.264957+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 0/19, pptx 0/10, eml 0/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.793 | 0.624 | 0.663 | 0.553 | 0.516 | 0.546 | 0.410 | 0.410 |
| docsearch group=cross | 19 | 0.895 | 0.053 | 0.105 | 0.032 | 0.000 | 0.000 | 0.004 | 0.000 |
| docsearch group=de | 63 | 0.762 | 0.508 | 0.635 | 0.353 | 0.397 | 0.460 | 0.230 | 0.349 |
| docsearch group=en | 64 | 0.797 | 0.594 | 0.641 | 0.490 | 0.531 | 0.594 | 0.447 | 0.375 |
| docsearch group=en2 | 317 | 0.792 | 0.688 | 0.707 | 0.636 | 0.568 | 0.587 | 0.463 | 0.454 |
| docsearch type=exact | 108 | 0.796 | 0.537 | 0.556 | 0.430 | 0.509 | 0.528 | 0.415 | 0.500 |
| docsearch type=filename | 87 | 0.782 | 0.747 | 0.759 | 0.701 | 0.667 | 0.678 | 0.527 | 0.563 |
| docsearch type=paraphrase | 181 | 0.851 | 0.624 | 0.680 | 0.543 | 0.436 | 0.486 | 0.311 | 0.304 |
| docsearch type=table | 87 | 0.678 | 0.609 | 0.667 | 0.576 | 0.540 | 0.563 | 0.494 | 0.368 |
| docsearch format=docx | 147 | 1.000 | 0.735 | 0.803 | 0.651 | 0.585 | 0.646 | 0.471 | 0.388 |
| docsearch format=eml | 13 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 48 | 1.000 | 0.833 | 0.896 | 0.755 | 0.646 | 0.667 | 0.547 | 0.458 |
| docsearch format=pdf | 116 | 1.000 | 0.836 | 0.871 | 0.738 | 0.716 | 0.750 | 0.539 | 0.638 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.692 | 0.692 | 0.688 | 0.692 | 0.692 | 0.686 | 0.692 |
| docsearch format=txt | 30 | 1.000 | 0.867 | 0.900 | 0.684 | 0.700 | 0.700 | 0.473 | 0.633 |
| docsearch format=xlsx | 42 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
