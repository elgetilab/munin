# Scorecard: docsearch-c7-granite-107m

- encoder `granite-embedding-107m-multilingual` | git `b2340b471e5782e623032cec4dfd03c7b2fd00ea` | GROBID NO (pypdf only)
- 463 questions, 604 passages | 2026-12-29T09:15:31.417756+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 19/19, pptx 0/10, eml 4/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.911 | 0.801 | 0.849 | 0.734 | 0.683 | 0.743 | 0.564 | 0.683 |
| docsearch group=cross | 19 | 1.000 | 0.526 | 0.789 | 0.390 | 0.368 | 0.474 | 0.305 | 0.368 |
| docsearch group=de | 63 | 0.921 | 0.810 | 0.857 | 0.732 | 0.746 | 0.810 | 0.620 | 0.746 |
| docsearch group=en | 64 | 0.906 | 0.703 | 0.750 | 0.643 | 0.594 | 0.672 | 0.536 | 0.594 |
| docsearch group=en2 | 317 | 0.905 | 0.836 | 0.871 | 0.773 | 0.707 | 0.760 | 0.574 | 0.707 |
| docsearch type=exact | 108 | 0.917 | 0.870 | 0.898 | 0.804 | 0.843 | 0.880 | 0.763 | 0.843 |
| docsearch type=filename | 87 | 0.908 | 0.908 | 0.908 | 0.876 | 0.828 | 0.851 | 0.643 | 0.828 |
| docsearch type=paraphrase | 181 | 0.917 | 0.674 | 0.773 | 0.589 | 0.453 | 0.569 | 0.360 | 0.453 |
| docsearch type=table | 87 | 0.897 | 0.874 | 0.885 | 0.806 | 0.816 | 0.828 | 0.663 | 0.816 |
| docsearch format=docx | 147 | 1.000 | 0.857 | 0.918 | 0.786 | 0.701 | 0.789 | 0.560 | 0.701 |
| docsearch format=eml | 13 | 1.000 | 0.846 | 0.923 | 0.658 | 0.769 | 0.923 | 0.652 | 0.769 |
| docsearch format=md | 48 | 1.000 | 0.896 | 0.938 | 0.813 | 0.812 | 0.812 | 0.650 | 0.812 |
| docsearch format=pdf | 116 | 1.000 | 0.871 | 0.922 | 0.780 | 0.690 | 0.750 | 0.527 | 0.690 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.885 | 0.923 | 0.821 | 0.885 | 0.923 | 0.821 | 0.885 |
| docsearch format=txt | 30 | 1.000 | 0.933 | 0.967 | 0.867 | 0.733 | 0.833 | 0.652 | 0.733 |
| docsearch format=xlsx | 42 | 1.000 | 0.929 | 0.976 | 0.925 | 0.929 | 0.976 | 0.885 | 0.929 |
