# Scorecard: docsearch-c4b-bge-kw

- encoder `bge-base-en-v1.5` | git `03c33d53` | GROBID yes
- 463 questions, 314 passages | 2026-12-28T19:46:58.863233+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 0/19, pptx 0/10, eml 0/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.793 | 0.683 | 0.724 | 0.620 | 0.590 | 0.650 | 0.487 | 0.490 |
| docsearch group=cross | 19 | 0.895 | 0.158 | 0.158 | 0.075 | 0.053 | 0.158 | 0.050 | 0.000 |
| docsearch group=de | 63 | 0.762 | 0.683 | 0.730 | 0.564 | 0.603 | 0.619 | 0.457 | 0.556 |
| docsearch group=en | 64 | 0.797 | 0.562 | 0.625 | 0.531 | 0.531 | 0.578 | 0.491 | 0.422 |
| docsearch group=en2 | 317 | 0.792 | 0.738 | 0.776 | 0.682 | 0.631 | 0.700 | 0.518 | 0.521 |
| docsearch type=exact | 108 | 0.796 | 0.750 | 0.796 | 0.634 | 0.722 | 0.787 | 0.607 | 0.685 |
| docsearch type=filename | 87 | 0.782 | 0.782 | 0.782 | 0.773 | 0.736 | 0.759 | 0.610 | 0.667 |
| docsearch type=paraphrase | 181 | 0.851 | 0.613 | 0.674 | 0.545 | 0.425 | 0.508 | 0.329 | 0.315 |
| docsearch type=table | 87 | 0.678 | 0.644 | 0.678 | 0.606 | 0.621 | 0.667 | 0.545 | 0.437 |
| docsearch format=docx | 147 | 1.000 | 0.830 | 0.884 | 0.755 | 0.721 | 0.816 | 0.600 | 0.524 |
| docsearch format=eml | 13 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 48 | 1.000 | 0.938 | 0.958 | 0.805 | 0.771 | 0.792 | 0.617 | 0.562 |
| docsearch format=pdf | 116 | 1.000 | 0.862 | 0.931 | 0.797 | 0.716 | 0.810 | 0.581 | 0.672 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.846 | 0.846 | 0.761 | 0.846 | 0.846 | 0.761 | 0.846 |
| docsearch format=txt | 30 | 1.000 | 0.900 | 0.967 | 0.845 | 0.833 | 0.900 | 0.679 | 0.767 |
| docsearch format=xlsx | 42 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
