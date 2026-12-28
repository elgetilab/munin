# Scorecard: docsearch-c4b-granite-107m-t256-kw

- encoder `granite-embedding-107m-multilingual` | git `03c33d53` | GROBID yes
- 463 questions, 563 passages | 2026-12-28T19:45:20.912429+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 0/19, pptx 0/10, eml 0/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.793 | 0.693 | 0.732 | 0.635 | 0.579 | 0.626 | 0.468 | 0.579 |
| docsearch group=cross | 19 | 0.895 | 0.474 | 0.684 | 0.337 | 0.368 | 0.421 | 0.251 | 0.368 |
| docsearch group=de | 63 | 0.762 | 0.651 | 0.683 | 0.609 | 0.587 | 0.635 | 0.493 | 0.587 |
| docsearch group=en | 64 | 0.797 | 0.594 | 0.641 | 0.545 | 0.500 | 0.562 | 0.439 | 0.500 |
| docsearch group=en2 | 317 | 0.792 | 0.735 | 0.763 | 0.676 | 0.606 | 0.650 | 0.481 | 0.606 |
| docsearch type=exact | 108 | 0.796 | 0.759 | 0.778 | 0.711 | 0.731 | 0.750 | 0.670 | 0.731 |
| docsearch type=filename | 87 | 0.782 | 0.782 | 0.782 | 0.759 | 0.701 | 0.724 | 0.529 | 0.701 |
| docsearch type=paraphrase | 181 | 0.851 | 0.630 | 0.713 | 0.550 | 0.420 | 0.514 | 0.320 | 0.420 |
| docsearch type=table | 87 | 0.678 | 0.655 | 0.667 | 0.595 | 0.598 | 0.609 | 0.462 | 0.598 |
| docsearch format=docx | 147 | 1.000 | 0.857 | 0.918 | 0.788 | 0.701 | 0.782 | 0.559 | 0.701 |
| docsearch format=eml | 13 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 48 | 1.000 | 0.896 | 0.938 | 0.799 | 0.812 | 0.812 | 0.636 | 0.812 |
| docsearch format=pdf | 116 | 1.000 | 0.871 | 0.922 | 0.797 | 0.698 | 0.759 | 0.543 | 0.698 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.885 | 0.923 | 0.821 | 0.885 | 0.923 | 0.821 | 0.885 |
| docsearch format=txt | 30 | 1.000 | 0.933 | 0.933 | 0.867 | 0.733 | 0.800 | 0.652 | 0.733 |
| docsearch format=xlsx | 42 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
