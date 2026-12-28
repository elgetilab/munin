# Scorecard: docsearch-c4b-arctic-l-t512

- encoder `snowflake-arctic-embed-l-v2.0` | git `03c33d53` | GROBID yes
- 463 questions, 287 passages | 2026-12-28T19:52:37.084844+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 0/19, pptx 0/10, eml 0/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.793 | 0.698 | 0.728 | 0.637 | 0.587 | 0.659 | 0.508 | 0.415 |
| docsearch group=cross | 19 | 0.895 | 0.737 | 0.737 | 0.604 | 0.526 | 0.526 | 0.434 | 0.316 |
| docsearch group=de | 63 | 0.762 | 0.587 | 0.619 | 0.542 | 0.540 | 0.603 | 0.477 | 0.397 |
| docsearch group=en | 64 | 0.797 | 0.625 | 0.703 | 0.526 | 0.562 | 0.641 | 0.470 | 0.422 |
| docsearch group=en2 | 317 | 0.792 | 0.732 | 0.754 | 0.680 | 0.606 | 0.681 | 0.526 | 0.423 |
| docsearch type=exact | 108 | 0.796 | 0.667 | 0.704 | 0.614 | 0.657 | 0.694 | 0.604 | 0.583 |
| docsearch type=filename | 87 | 0.782 | 0.770 | 0.770 | 0.740 | 0.632 | 0.690 | 0.550 | 0.483 |
| docsearch type=paraphrase | 181 | 0.851 | 0.707 | 0.757 | 0.628 | 0.530 | 0.635 | 0.426 | 0.309 |
| docsearch type=table | 87 | 0.678 | 0.644 | 0.655 | 0.581 | 0.575 | 0.632 | 0.515 | 0.356 |
| docsearch format=docx | 147 | 1.000 | 0.878 | 0.905 | 0.789 | 0.701 | 0.796 | 0.629 | 0.395 |
| docsearch format=eml | 13 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 48 | 1.000 | 0.833 | 0.896 | 0.816 | 0.688 | 0.771 | 0.633 | 0.396 |
| docsearch format=pdf | 116 | 1.000 | 0.897 | 0.948 | 0.807 | 0.759 | 0.871 | 0.615 | 0.629 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.846 | 0.885 | 0.835 | 0.846 | 0.885 | 0.835 | 0.846 |
| docsearch format=txt | 30 | 1.000 | 0.933 | 0.933 | 0.812 | 0.867 | 0.900 | 0.640 | 0.667 |
| docsearch format=xlsx | 42 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
