# Scorecard: docsearch-c4b-e5-small-t256-kw

- encoder `multilingual-e5-small` | git `03c33d53` | GROBID yes
- 463 questions, 578 passages | 2026-12-28T19:47:59.212966+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 0/19, pptx 0/10, eml 0/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.793 | 0.672 | 0.706 | 0.638 | 0.581 | 0.620 | 0.484 | 0.581 |
| docsearch group=cross | 19 | 0.895 | 0.211 | 0.263 | 0.142 | 0.158 | 0.158 | 0.080 | 0.158 |
| docsearch group=de | 63 | 0.762 | 0.698 | 0.730 | 0.667 | 0.667 | 0.730 | 0.564 | 0.667 |
| docsearch group=en | 64 | 0.797 | 0.562 | 0.578 | 0.511 | 0.484 | 0.500 | 0.448 | 0.484 |
| docsearch group=en2 | 317 | 0.792 | 0.716 | 0.754 | 0.687 | 0.609 | 0.650 | 0.500 | 0.609 |
| docsearch type=exact | 108 | 0.796 | 0.796 | 0.796 | 0.759 | 0.796 | 0.796 | 0.745 | 0.796 |
| docsearch type=filename | 87 | 0.782 | 0.770 | 0.770 | 0.755 | 0.701 | 0.736 | 0.539 | 0.701 |
| docsearch type=paraphrase | 181 | 0.851 | 0.575 | 0.652 | 0.537 | 0.392 | 0.470 | 0.299 | 0.392 |
| docsearch type=table | 87 | 0.678 | 0.621 | 0.644 | 0.578 | 0.586 | 0.598 | 0.491 | 0.586 |
| docsearch format=docx | 147 | 1.000 | 0.837 | 0.878 | 0.798 | 0.714 | 0.769 | 0.600 | 0.714 |
| docsearch format=eml | 13 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 48 | 1.000 | 0.875 | 0.896 | 0.843 | 0.792 | 0.833 | 0.640 | 0.792 |
| docsearch format=pdf | 116 | 1.000 | 0.845 | 0.897 | 0.798 | 0.681 | 0.741 | 0.565 | 0.681 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.769 | 0.846 | 0.692 | 0.769 | 0.808 | 0.691 | 0.769 |
| docsearch format=txt | 30 | 1.000 | 0.933 | 0.967 | 0.899 | 0.900 | 0.900 | 0.724 | 0.900 |
| docsearch format=xlsx | 42 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
