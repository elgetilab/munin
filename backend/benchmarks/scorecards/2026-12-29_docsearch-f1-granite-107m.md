# Scorecard: docsearch-f1-granite-107m

- encoder `granite-embedding-107m-multilingual` | git `09b43ae4-dirty` | GROBID yes
- 463 questions, 600 passages | 2026-12-29T02:01:24.371735+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 19/19, pptx 0/10, eml 0/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.883 | 0.778 | 0.823 | 0.718 | 0.663 | 0.719 | 0.547 | 0.663 |
| docsearch group=cross | 19 | 1.000 | 0.526 | 0.789 | 0.398 | 0.421 | 0.526 | 0.312 | 0.421 |
| docsearch group=de | 63 | 0.873 | 0.762 | 0.810 | 0.720 | 0.698 | 0.762 | 0.600 | 0.698 |
| docsearch group=en | 64 | 0.875 | 0.672 | 0.719 | 0.624 | 0.578 | 0.641 | 0.519 | 0.578 |
| docsearch group=en2 | 317 | 0.880 | 0.817 | 0.849 | 0.755 | 0.688 | 0.738 | 0.557 | 0.688 |
| docsearch type=exact | 108 | 0.889 | 0.843 | 0.870 | 0.786 | 0.815 | 0.852 | 0.745 | 0.815 |
| docsearch type=filename | 87 | 0.862 | 0.862 | 0.862 | 0.839 | 0.782 | 0.805 | 0.605 | 0.782 |
| docsearch type=paraphrase | 181 | 0.884 | 0.652 | 0.746 | 0.577 | 0.442 | 0.547 | 0.346 | 0.442 |
| docsearch type=table | 87 | 0.897 | 0.874 | 0.885 | 0.806 | 0.816 | 0.828 | 0.663 | 0.816 |
| docsearch format=docx | 147 | 1.000 | 0.857 | 0.918 | 0.785 | 0.701 | 0.789 | 0.560 | 0.701 |
| docsearch format=eml | 13 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 48 | 1.000 | 0.896 | 0.938 | 0.813 | 0.812 | 0.812 | 0.650 | 0.812 |
| docsearch format=pdf | 116 | 1.000 | 0.871 | 0.922 | 0.790 | 0.698 | 0.759 | 0.532 | 0.698 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.885 | 0.923 | 0.821 | 0.885 | 0.923 | 0.821 | 0.885 |
| docsearch format=txt | 30 | 1.000 | 0.933 | 0.967 | 0.870 | 0.733 | 0.833 | 0.654 | 0.733 |
| docsearch format=xlsx | 42 | 1.000 | 0.929 | 0.976 | 0.925 | 0.929 | 0.976 | 0.885 | 0.929 |
