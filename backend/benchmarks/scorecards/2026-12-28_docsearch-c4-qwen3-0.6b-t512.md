# Scorecard: docsearch-c4-qwen3-0.6b-t512

- encoder `Qwen3-Embedding-0.6B` | git `03c33d53` | GROBID yes
- 146 questions, 155 passages | 2026-12-28T20:01:05.486461+00:00
- searchable files: docx 38/38, pdf 33/33, md 4/4, xlsx 0/9, pptx 0/4, eml 0/2, scan 3/3, txt 7/7

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 146 | 0.795 | 0.664 | 0.712 | 0.580 | 0.596 | 0.644 | 0.498 | 0.479 |
| docsearch group=cross | 19 | 0.895 | 0.684 | 0.737 | 0.647 | 0.579 | 0.579 | 0.505 | 0.474 |
| docsearch group=de | 63 | 0.762 | 0.635 | 0.683 | 0.539 | 0.540 | 0.603 | 0.445 | 0.492 |
| docsearch group=en | 64 | 0.797 | 0.688 | 0.734 | 0.601 | 0.656 | 0.703 | 0.548 | 0.469 |
| docsearch type=exact | 34 | 0.794 | 0.618 | 0.676 | 0.540 | 0.588 | 0.676 | 0.539 | 0.588 |
| docsearch type=filename | 24 | 0.750 | 0.667 | 0.708 | 0.612 | 0.667 | 0.708 | 0.501 | 0.542 |
| docsearch type=paraphrase | 62 | 0.887 | 0.758 | 0.806 | 0.637 | 0.613 | 0.661 | 0.497 | 0.484 |
| docsearch type=table | 26 | 0.615 | 0.500 | 0.538 | 0.469 | 0.500 | 0.500 | 0.445 | 0.269 |
| docsearch format=docx | 48 | 1.000 | 0.750 | 0.812 | 0.639 | 0.625 | 0.646 | 0.513 | 0.458 |
| docsearch format=eml | 5 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 16 | 1.000 | 0.938 | 1.000 | 0.851 | 0.875 | 0.938 | 0.718 | 0.688 |
| docsearch format=pdf | 37 | 1.000 | 0.946 | 0.973 | 0.865 | 0.892 | 0.946 | 0.765 | 0.730 |
| docsearch format=pptx | 11 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 8 | 1.000 | 0.750 | 0.875 | 0.687 | 0.750 | 0.875 | 0.687 | 0.750 |
| docsearch format=txt | 7 | 1.000 | 0.714 | 0.857 | 0.421 | 0.571 | 0.857 | 0.399 | 0.571 |
| docsearch format=xlsx | 14 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
