# Scorecard: docsearch-c4-e5-small-t256-kw

- encoder `multilingual-e5-small` | git `03c33d53` | GROBID yes
- 146 questions, 256 passages | 2026-12-28T19:55:11.073341+00:00
- searchable files: docx 38/38, pdf 33/33, md 4/4, xlsx 0/9, pptx 0/4, eml 0/2, scan 3/3, txt 7/7

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 146 | 0.795 | 0.623 | 0.664 | 0.578 | 0.562 | 0.616 | 0.474 | 0.562 |
| docsearch group=cross | 19 | 0.895 | 0.211 | 0.263 | 0.149 | 0.158 | 0.211 | 0.088 | 0.158 |
| docsearch group=de | 63 | 0.762 | 0.698 | 0.730 | 0.667 | 0.667 | 0.730 | 0.564 | 0.667 |
| docsearch group=en | 64 | 0.797 | 0.672 | 0.719 | 0.618 | 0.578 | 0.625 | 0.500 | 0.578 |
| docsearch type=exact | 34 | 0.794 | 0.794 | 0.794 | 0.779 | 0.794 | 0.794 | 0.779 | 0.794 |
| docsearch type=filename | 24 | 0.750 | 0.708 | 0.750 | 0.686 | 0.708 | 0.750 | 0.540 | 0.708 |
| docsearch type=paraphrase | 62 | 0.887 | 0.500 | 0.581 | 0.419 | 0.371 | 0.484 | 0.266 | 0.371 |
| docsearch type=table | 26 | 0.615 | 0.615 | 0.615 | 0.596 | 0.577 | 0.577 | 0.511 | 0.577 |
| docsearch format=docx | 48 | 1.000 | 0.833 | 0.854 | 0.739 | 0.729 | 0.771 | 0.574 | 0.729 |
| docsearch format=eml | 5 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 16 | 1.000 | 0.812 | 0.938 | 0.770 | 0.688 | 0.875 | 0.585 | 0.688 |
| docsearch format=pdf | 37 | 1.000 | 0.730 | 0.784 | 0.716 | 0.676 | 0.730 | 0.601 | 0.676 |
| docsearch format=pptx | 11 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 8 | 1.000 | 0.625 | 0.750 | 0.571 | 0.625 | 0.750 | 0.569 | 0.625 |
| docsearch format=txt | 7 | 1.000 | 0.857 | 0.857 | 0.793 | 0.857 | 0.857 | 0.790 | 0.857 |
| docsearch format=xlsx | 14 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
