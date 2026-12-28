# Scorecard: docsearch-c4-bge-kw

- encoder `bge-base-en-v1.5` | git `03c33d53` | GROBID yes
- 146 questions, 140 passages | 2026-12-28T19:54:47.849738+00:00
- searchable files: docx 38/38, pdf 33/33, md 4/4, xlsx 0/9, pptx 0/4, eml 0/2, scan 3/3, txt 7/7

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 146 | 0.795 | 0.596 | 0.630 | 0.493 | 0.541 | 0.582 | 0.425 | 0.486 |
| docsearch group=cross | 19 | 0.895 | 0.158 | 0.158 | 0.077 | 0.053 | 0.158 | 0.049 | 0.000 |
| docsearch group=de | 63 | 0.762 | 0.683 | 0.730 | 0.564 | 0.587 | 0.619 | 0.446 | 0.556 |
| docsearch group=en | 64 | 0.797 | 0.641 | 0.672 | 0.547 | 0.641 | 0.672 | 0.515 | 0.562 |
| docsearch type=exact | 34 | 0.794 | 0.794 | 0.794 | 0.694 | 0.794 | 0.794 | 0.679 | 0.735 |
| docsearch type=filename | 24 | 0.750 | 0.750 | 0.750 | 0.688 | 0.708 | 0.750 | 0.559 | 0.708 |
| docsearch type=paraphrase | 62 | 0.887 | 0.419 | 0.500 | 0.296 | 0.306 | 0.387 | 0.201 | 0.274 |
| docsearch type=table | 26 | 0.615 | 0.615 | 0.615 | 0.522 | 0.615 | 0.615 | 0.503 | 0.462 |
| docsearch format=docx | 48 | 1.000 | 0.729 | 0.792 | 0.600 | 0.688 | 0.750 | 0.537 | 0.583 |
| docsearch format=eml | 5 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 16 | 1.000 | 0.750 | 0.812 | 0.615 | 0.562 | 0.688 | 0.518 | 0.438 |
| docsearch format=pdf | 37 | 1.000 | 0.784 | 0.811 | 0.662 | 0.703 | 0.730 | 0.516 | 0.676 |
| docsearch format=pptx | 11 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 8 | 1.000 | 0.750 | 0.750 | 0.575 | 0.750 | 0.750 | 0.574 | 0.750 |
| docsearch format=txt | 7 | 1.000 | 0.714 | 0.714 | 0.615 | 0.714 | 0.714 | 0.614 | 0.714 |
| docsearch format=xlsx | 14 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
