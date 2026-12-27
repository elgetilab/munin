# Scorecard: docsearch-baseline

- encoder `bge-base-en-v1.5` | git `f8a9dcc8` | GROBID yes
- 146 questions, 160 passages | 2026-12-27T11:40:49.975379+00:00
- searchable files: docx 38/38, pdf 33/33, md 4/4, xlsx 0/9, pptx 0/4, eml 0/2, scan 3/3, txt 7/7

| slice | n | indexed | file_recall@5 | file_recall@10 | file_mrr | passage_recall@5 | passage_recall@10 | passage_mrr | visible |
|---|---|---|---|---|---|---|---|---|---|
| docsearch | 146 | 0.753 | 0.452 | 0.534 | 0.344 | 0.349 | 0.425 | 0.270 | 0.295 |
| docsearch group=cross | 19 | 0.895 | 0.053 | 0.158 | 0.039 | 0.000 | 0.053 | 0.010 | 0.000 |
| docsearch group=de | 63 | 0.698 | 0.397 | 0.508 | 0.283 | 0.302 | 0.413 | 0.192 | 0.286 |
| docsearch group=en | 64 | 0.766 | 0.625 | 0.672 | 0.495 | 0.500 | 0.547 | 0.425 | 0.391 |
| docsearch type=exact | 34 | 0.706 | 0.471 | 0.559 | 0.446 | 0.441 | 0.529 | 0.434 | 0.382 |
| docsearch type=filename | 24 | 0.708 | 0.583 | 0.583 | 0.422 | 0.542 | 0.542 | 0.338 | 0.500 |
| docsearch type=paraphrase | 62 | 0.887 | 0.435 | 0.565 | 0.283 | 0.242 | 0.355 | 0.167 | 0.210 |
| docsearch type=table | 26 | 0.538 | 0.346 | 0.385 | 0.284 | 0.308 | 0.346 | 0.240 | 0.192 |
| docsearch format=docx | 48 | 1.000 | 0.604 | 0.667 | 0.454 | 0.542 | 0.604 | 0.358 | 0.417 |
| docsearch format=eml | 5 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=md | 16 | 1.000 | 0.750 | 0.938 | 0.640 | 0.500 | 0.625 | 0.473 | 0.438 |
| docsearch format=pdf | 37 | 0.838 | 0.432 | 0.514 | 0.292 | 0.243 | 0.351 | 0.205 | 0.216 |
| docsearch format=pptx | 11 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| docsearch format=scan | 8 | 1.000 | 0.625 | 0.750 | 0.555 | 0.625 | 0.750 | 0.551 | 0.625 |
| docsearch format=txt | 7 | 1.000 | 0.571 | 0.857 | 0.433 | 0.429 | 0.571 | 0.396 | 0.429 |
| docsearch format=xlsx | 14 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
