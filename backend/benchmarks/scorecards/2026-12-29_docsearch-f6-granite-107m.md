# Scorecard: docsearch-f6-granite-107m

- encoder `granite-embedding-107m-multilingual` | git `09b43ae4-dirty` | GROBID yes
- 463 questions, 567 passages | 2026-12-29T01:42:28.510634+00:00
- searchable files: docx 64/64, pdf 61/61, md 10/10, xlsx 0/19, pptx 0/10, eml 4/4, scan 7/7, txt 17/17

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 463 | 0.821 | 0.717 | 0.756 | 0.652 | 0.598 | 0.650 | 0.485 | 0.598 |
| docsearch group=cross | 19 | 0.895 | 0.474 | 0.684 | 0.329 | 0.316 | 0.368 | 0.244 | 0.316 |
| docsearch group=de | 63 | 0.810 | 0.698 | 0.730 | 0.628 | 0.635 | 0.683 | 0.520 | 0.635 |
| docsearch group=en | 64 | 0.828 | 0.625 | 0.672 | 0.565 | 0.516 | 0.594 | 0.457 | 0.516 |
| docsearch group=en2 | 317 | 0.817 | 0.754 | 0.782 | 0.694 | 0.625 | 0.672 | 0.499 | 0.625 |
| docsearch type=exact | 108 | 0.824 | 0.787 | 0.806 | 0.734 | 0.759 | 0.787 | 0.693 | 0.759 |
| docsearch type=filename | 87 | 0.828 | 0.828 | 0.828 | 0.796 | 0.747 | 0.770 | 0.566 | 0.747 |
| docsearch type=paraphrase | 181 | 0.884 | 0.652 | 0.735 | 0.562 | 0.431 | 0.530 | 0.334 | 0.431 |
| docsearch type=table | 87 | 0.678 | 0.655 | 0.667 | 0.595 | 0.598 | 0.609 | 0.462 | 0.598 |
| docsearch format=docx | 147 | 1.000 | 0.857 | 0.918 | 0.788 | 0.701 | 0.789 | 0.559 | 0.701 |
| docsearch format=eml | 13 | 1.000 | 0.846 | 0.846 | 0.656 | 0.769 | 0.846 | 0.651 | 0.769 |
| docsearch format=md | 48 | 1.000 | 0.896 | 0.938 | 0.799 | 0.812 | 0.812 | 0.636 | 0.812 |
| docsearch format=pdf | 116 | 1.000 | 0.871 | 0.922 | 0.792 | 0.690 | 0.750 | 0.542 | 0.690 |
| docsearch format=pptx | 41 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 26 | 1.000 | 0.885 | 0.923 | 0.822 | 0.885 | 0.923 | 0.822 | 0.885 |
| docsearch format=txt | 30 | 1.000 | 0.933 | 0.933 | 0.865 | 0.733 | 0.800 | 0.649 | 0.733 |
| docsearch format=xlsx | 42 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
