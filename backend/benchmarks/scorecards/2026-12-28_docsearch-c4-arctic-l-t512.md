# Scorecard: docsearch-c4-arctic-l-t512

- encoder `snowflake-arctic-embed-l-v2.0` | git `03c33d53` | GROBID yes
- 146 questions, 124 passages | 2026-12-28T19:57:39.659408+00:00
- searchable files: docx 38/38, pdf 33/33, md 4/4, xlsx 0/9, pptx 0/4, eml 0/2, scan 3/3, txt 7/7

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 146 | 0.795 | 0.699 | 0.740 | 0.597 | 0.616 | 0.664 | 0.513 | 0.445 |
| docsearch group=cross | 19 | 0.895 | 0.789 | 0.789 | 0.614 | 0.579 | 0.632 | 0.443 | 0.316 |
| docsearch group=de | 63 | 0.762 | 0.667 | 0.698 | 0.592 | 0.603 | 0.651 | 0.522 | 0.444 |
| docsearch group=en | 64 | 0.797 | 0.703 | 0.766 | 0.597 | 0.641 | 0.688 | 0.525 | 0.484 |
| docsearch type=exact | 34 | 0.794 | 0.706 | 0.735 | 0.677 | 0.676 | 0.706 | 0.672 | 0.588 |
| docsearch type=filename | 24 | 0.750 | 0.708 | 0.708 | 0.627 | 0.667 | 0.708 | 0.505 | 0.500 |
| docsearch type=paraphrase | 62 | 0.887 | 0.758 | 0.839 | 0.593 | 0.597 | 0.677 | 0.455 | 0.355 |
| docsearch type=table | 26 | 0.615 | 0.538 | 0.538 | 0.473 | 0.538 | 0.538 | 0.452 | 0.423 |
| docsearch format=docx | 48 | 1.000 | 0.875 | 0.917 | 0.708 | 0.729 | 0.792 | 0.602 | 0.417 |
| docsearch format=eml | 5 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 16 | 1.000 | 0.812 | 0.938 | 0.790 | 0.562 | 0.625 | 0.544 | 0.312 |
| docsearch format=pdf | 37 | 1.000 | 0.946 | 0.973 | 0.798 | 0.919 | 0.973 | 0.712 | 0.811 |
| docsearch format=pptx | 11 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 8 | 1.000 | 0.750 | 0.875 | 0.775 | 0.750 | 0.875 | 0.775 | 0.750 |
| docsearch format=txt | 7 | 1.000 | 0.857 | 0.857 | 0.686 | 0.857 | 0.857 | 0.685 | 0.571 |
| docsearch format=xlsx | 14 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
