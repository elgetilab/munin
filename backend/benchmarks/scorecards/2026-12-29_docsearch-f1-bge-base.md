# Scorecard: docsearch-f1-bge-base

- encoder `bge-base-en-v1.5` | git `09b43ae4-dirty` | GROBID yes
- 463 questions, 351 passages | 2026-12-29T02:06:57.333742+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 19/19, pptx 0/10, eml 0/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.883 | 0.698 | 0.739 | 0.624 | 0.583 | 0.620 | 0.476 | 0.484 |
| docsearch group=cross | 19 | 1.000 | 0.105 | 0.158 | 0.084 | 0.053 | 0.053 | 0.056 | 0.053 |
| docsearch group=de | 63 | 0.873 | 0.587 | 0.714 | 0.433 | 0.460 | 0.524 | 0.286 | 0.413 |
| docsearch group=en | 64 | 0.875 | 0.656 | 0.703 | 0.553 | 0.594 | 0.656 | 0.509 | 0.453 |
| docsearch group=en2 | 317 | 0.880 | 0.763 | 0.785 | 0.708 | 0.637 | 0.666 | 0.532 | 0.530 |
| docsearch type=exact | 108 | 0.889 | 0.574 | 0.602 | 0.475 | 0.546 | 0.574 | 0.460 | 0.546 |
| docsearch type=filename | 87 | 0.862 | 0.828 | 0.839 | 0.775 | 0.736 | 0.759 | 0.593 | 0.632 |
| docsearch type=paraphrase | 181 | 0.884 | 0.652 | 0.707 | 0.563 | 0.459 | 0.514 | 0.328 | 0.337 |
| docsearch type=table | 87 | 0.897 | 0.816 | 0.874 | 0.783 | 0.736 | 0.759 | 0.684 | 0.563 |
| docsearch format=docx | 147 | 1.000 | 0.735 | 0.803 | 0.646 | 0.585 | 0.646 | 0.465 | 0.401 |
| docsearch format=eml | 13 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 48 | 1.000 | 0.812 | 0.896 | 0.752 | 0.625 | 0.667 | 0.544 | 0.458 |
| docsearch format=pdf | 116 | 1.000 | 0.828 | 0.862 | 0.734 | 0.698 | 0.741 | 0.535 | 0.621 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.692 | 0.692 | 0.682 | 0.692 | 0.692 | 0.680 | 0.692 |
| docsearch format=txt | 30 | 1.000 | 0.867 | 0.900 | 0.667 | 0.700 | 0.700 | 0.456 | 0.633 |
| docsearch format=xlsx | 42 | 1.000 | 0.857 | 0.857 | 0.830 | 0.810 | 0.833 | 0.769 | 0.810 |
