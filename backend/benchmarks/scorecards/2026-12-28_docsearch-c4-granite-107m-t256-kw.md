# Scorecard: docsearch-c4-granite-107m-t256-kw

- encoder `granite-embedding-107m-multilingual` | git `03c33d53` | GROBID yes
- 146 questions, 251 passages | 2026-12-28T19:55:47.233450+00:00
- searchable files: docx 38/38, pdf 33/33, md 4/4, xlsx 0/9, pptx 0/4, eml 0/2, scan 3/3, txt 7/7

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 146 | 0.795 | 0.644 | 0.726 | 0.591 | 0.562 | 0.651 | 0.473 | 0.562 |
| docsearch group=cross | 19 | 0.895 | 0.421 | 0.684 | 0.361 | 0.368 | 0.421 | 0.262 | 0.368 |
| docsearch group=de | 63 | 0.762 | 0.683 | 0.714 | 0.614 | 0.587 | 0.698 | 0.504 | 0.587 |
| docsearch group=en | 64 | 0.797 | 0.672 | 0.750 | 0.636 | 0.594 | 0.672 | 0.506 | 0.594 |
| docsearch type=exact | 34 | 0.794 | 0.765 | 0.765 | 0.752 | 0.765 | 0.765 | 0.737 | 0.765 |
| docsearch type=filename | 24 | 0.750 | 0.750 | 0.750 | 0.722 | 0.708 | 0.750 | 0.575 | 0.708 |
| docsearch type=paraphrase | 62 | 0.887 | 0.565 | 0.742 | 0.472 | 0.403 | 0.565 | 0.293 | 0.403 |
| docsearch type=table | 26 | 0.615 | 0.577 | 0.615 | 0.543 | 0.538 | 0.615 | 0.465 | 0.538 |
| docsearch format=docx | 48 | 1.000 | 0.833 | 0.938 | 0.748 | 0.729 | 0.812 | 0.581 | 0.729 |
| docsearch format=eml | 5 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 16 | 1.000 | 0.938 | 0.938 | 0.835 | 0.750 | 0.875 | 0.616 | 0.750 |
| docsearch format=pdf | 37 | 1.000 | 0.784 | 0.946 | 0.738 | 0.676 | 0.838 | 0.586 | 0.676 |
| docsearch format=pptx | 11 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 8 | 1.000 | 0.750 | 0.875 | 0.689 | 0.750 | 0.875 | 0.688 | 0.750 |
| docsearch format=txt | 7 | 1.000 | 0.571 | 0.571 | 0.599 | 0.571 | 0.571 | 0.591 | 0.571 |
| docsearch format=xlsx | 14 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
