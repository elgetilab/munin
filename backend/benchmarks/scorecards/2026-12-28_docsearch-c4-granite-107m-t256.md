# Scorecard: docsearch-c4-granite-107m-t256

- encoder `granite-embedding-107m-multilingual` | git `03c33d53` | GROBID yes
- 146 questions, 251 passages | 2026-12-28T19:55:28.313323+00:00
- searchable files: docx 38/38, pdf 33/33, md 4/4, xlsx 0/9, pptx 0/4, eml 0/2, scan 3/3, txt 7/7

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 146 | 0.795 | 0.630 | 0.692 | 0.533 | 0.493 | 0.562 | 0.403 | 0.493 |
| docsearch group=cross | 19 | 0.895 | 0.737 | 0.737 | 0.592 | 0.526 | 0.579 | 0.363 | 0.526 |
| docsearch group=de | 63 | 0.762 | 0.571 | 0.635 | 0.506 | 0.460 | 0.540 | 0.378 | 0.460 |
| docsearch group=en | 64 | 0.797 | 0.656 | 0.734 | 0.542 | 0.516 | 0.578 | 0.438 | 0.516 |
| docsearch type=exact | 34 | 0.794 | 0.706 | 0.735 | 0.653 | 0.676 | 0.735 | 0.627 | 0.676 |
| docsearch type=filename | 24 | 0.750 | 0.667 | 0.708 | 0.602 | 0.500 | 0.542 | 0.397 | 0.500 |
| docsearch type=paraphrase | 62 | 0.887 | 0.629 | 0.726 | 0.501 | 0.419 | 0.516 | 0.303 | 0.419 |
| docsearch type=table | 26 | 0.615 | 0.500 | 0.538 | 0.387 | 0.423 | 0.462 | 0.351 | 0.423 |
| docsearch format=docx | 48 | 1.000 | 0.812 | 0.833 | 0.651 | 0.604 | 0.646 | 0.461 | 0.604 |
| docsearch format=eml | 5 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 16 | 1.000 | 0.938 | 0.938 | 0.836 | 0.688 | 0.750 | 0.603 | 0.688 |
| docsearch format=pdf | 37 | 1.000 | 0.784 | 0.946 | 0.663 | 0.649 | 0.784 | 0.523 | 0.649 |
| docsearch format=pptx | 11 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 8 | 1.000 | 0.500 | 0.750 | 0.448 | 0.500 | 0.750 | 0.447 | 0.500 |
| docsearch format=txt | 7 | 1.000 | 0.714 | 0.714 | 0.720 | 0.571 | 0.571 | 0.583 | 0.571 |
| docsearch format=xlsx | 14 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
