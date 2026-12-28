# Searching uploaded documents: which encoder, chunks and keywords

Result of core slice C4 ([plan](CORE-IMPLEMENTATION-PLAN.md)), measured 2026-12-28. Nothing
in production changed. The tool is the document-search track
([README](../backend/benchmarks/munin_bench/docsearch/README.md)): 100 invented files, 146
questions, 63 German, 64 English, 19 across the two languages.

**Read this as exploratory.** The set is small, one question is 1.6 points within a language,
and 34 arms were compared on it. The best of many arms looks better than it is. The check in
"Choose on one half" is the honest number.

## In short

1. **Today's chunks lose German text.** 54 of 71 German chunks (76 percent) are longer than the
   512 tokens BGE reads, and 22 percent of the German text is never seen by it. No English
   chunk is cut.
2. **Cutting chunks to fit does not help BGE by itself.** German gets no better (-4.8 points,
   interval -15.9 to +4.8). Probably the English encoder makes little of the German text it now sees.
3. **Multilingual encoders and keywords raise German Recall@10**, by 6 to 27 points; for three
   of the encoder arms without keywords the interval includes zero. The large encoders are not
   clearly better than the smallest one with keywords.
4. **On the first set no arm robustly meets C5's criterion.** Two pass on paper, both with a large encoder, 512
   tokens and no keywords (`arctic-l-t512`, `qwen3-0.6b-t512`): the lower English bound is -4.7,
   the limit is -5. They pass only because 13 of the 64 English questions are about files that are not
   indexed, which no arm can win or lose. On the other 51 the bound is -5.9 for both. This
   set cannot settle the question. A second English set did: **the recommended arm meets the
   criterion there** (see "The confirmation").
5. **Reranking deserves its own slice.** In the recommended arm the answer stands on places 6
   to 50 for 29 of 146 questions.

## Recommendation for C5

| | |
|---|---|
| Encoder | `granite-embedding-107m-multilingual` (IBM, Apache-2.0), **stored** as a 32-bit file and loaded from it |
| Chunks | At most 256 tokens of that encoder |
| Keywords | Yes, as in [ADR 0012](adr/0012-keyword-search.md), merged by our code |
| Lite | The same |

Against today: German Recall@10 from 46 to 70 percent (+23.8, interval +11.1 to +36.5), across
languages from 0 to 42, English from 66 to 67 (+1.6, interval -7.8 to +12.5). The model sees the
answer for 56 percent of the questions instead of 38. An upload is embedded about eight times
faster than today on the CPU used here.

Stored as a 32-bit file is part of the recommendation, not a detail. The model is published in 16
bit; converted at each start it does not fit into Lite's worst moment (see "Cost on the CPU"). The
vectors are identical either way. Without that step, e5-small is the encoder for Lite.

**It meets C5's criterion on the second English set**, which was written afterwards for this
purpose: +6.3 points on 317 new questions, exact lower bound +1.3, limit -5. See "The
confirmation". On the first set alone it did not (lower bound -7.8), because 64 English questions
were too few to tell.

**The other serious choice is `bge-kw`**, keywords beside today's encoder and nothing else. It finds
the English passage in the first ten more often than the recommended arm (4.5 points, 1.0 to 7.9). The
recommended arm is still preferred, because the model sees the answer more often (+8.9 points, 5.2
to 12.5), it works across languages (42 against 16 percent), it loses no German text, and uploads
are embedded about eight times faster.

If no new model is wanted, keywords beside today's BGE are the cheapest step: German +15.9
(+4.8 to +28.6), and the old vectors can be copied into the new collection, but cross-language stays at 16 percent, and German text is
still cut.

**What gets worse with the recommendation**
- English paraphrases without a shared word. Five English questions leave the first ten and six
  enter. English Recall@5 is 4.7 points lower (interval -15.6 to +6.2), so this may be a real
  loss. Probably common words like "keep" or "hold" bring wrong keyword hits; this was not
  examined one by one.
- Keywords cost this encoder answers across languages: 58 percent without them, 42 with them (19
  questions, so uncertain). A question in the other language shares few words with the text, and the
  wrong hits probably push the right passage down. It is sensitive to the constants: with a fusion constant of 10
  or 20 candidates per list it was 63 percent, and English 66 and 62 instead of 67. That is for a test
  on new questions. The constants were not changed, because tuning on this set would prove nothing.
- Without keywords this encoder is weak: English -7.8 (-20.3 to +3.1). It depends on them.
- About 1.8 times as many points in the index (251 against 140), and a second vector in each.
- A second encoder in memory, about 0.4 GB from the 32-bit file (0.8 GB if converted at start),
  because the router keeps BGE.
- Other users' documents change the rarity of words: with a second user who has half of the
  files, 20 of 146 questions got another order in the first ten. No text leaks.

## How the arms were built

- Everything but the switch is production code: upload, parser, access filter, tool, cut to
  8,000 characters. Without options the result for each question equals that of the code
  before this slice, and no code in `backend/retrieval` changed. Only the list in
  `test_document_access.py` of files that may use the index directly names two files of the track.
- `t512` and `t256`: at most that many tokens, cut at a paragraph, else a line or sentence, else
  a word, with a tenth of overlap. `kw`: with keywords. `bge-instr`: BGE's query instruction.
- Keywords: part numbers whole and in pieces, ä as ae, ß as ss, file names in pieces and as a field
  of their own, common German and English words left out, no stemming and no splitting of
  German compounds. BM25 with k1 1.2, b 0.75, average length 256, fusion constant 60, 50
  candidates per list. All are usual defaults, fixed before the first run.
- Two things in the keyword code changed after first runs, both because of a defect and not of a
  score. A unit test showed that `KW10` and `LP-2201.pdf` were not kept whole. The server check showed
  that equal scores were ordered by random ids; they now share a position. The second change moved
  Recall@10 by 0 to -1.4 points and not at all for the recommended arm.
- All encoders run in 32 bit. Three are published in 16 bit; in that form Recall@10
  differs by at most one question where it was tried, and speed depends on the CPU.

| Encoder | Model | Licence | On disk | Dimensions | Reads |
|---|---|---|---|---|---|
| bge (today) | BAAI/bge-base-en-v1.5 | MIT | 0.4 GB | 768 | 512 tokens |
| e5-small | intfloat/multilingual-e5-small | MIT | 0.5 GB | 384 | 512 |
| granite-107m | ibm-granite/granite-embedding-107m-multilingual | Apache-2.0 | 0.2 GB | 384 | 512 |
| e5-base | intfloat/multilingual-e5-base | MIT | 1.1 GB | 768 | 512 |
| granite-278m | ibm-granite/granite-embedding-278m-multilingual | Apache-2.0 | 0.6 GB | 768 | 512 |
| bge-m3 | BAAI/bge-m3, dense part | MIT | 2.3 GB | 1024 | 8,192 |
| arctic-l | Snowflake/snowflake-arctic-embed-l-v2.0 | Apache-2.0 | 2.3 GB | 1024 | 8,192 |
| qwen3-0.6b | Qwen/Qwen3-Embedding-0.6B | Apache-2.0 | 1.2 GB | 1024 | 8,192 used |

The example in the model card gives the printed numbers for bge-m3, and for qwen3-0.6b to within
0.003. For arctic-l it is off by up to 0.02, also with the card's own code, so something in the
card or the libraries has moved. The cards of e5 and granite print no numbers to compare.

**Left out:** snowflake-arctic-embed-m-v2.0 and gte-multilingual-base (need code from their
repository), EmbeddingGemma (needs an account and has its own terms), jina-embeddings-v3 (no
commercial use), today's character chunks with the new encoders, the instruction together
with keywords, keywords alone, other chunk sizes, the file name in front of each chunk, weights
for the two lists, the sparse part of bge-m3, 8-bit models and reranking.

## Text that the encoder never sees today

| | chunks | longer than 512 tokens | text lost | characters per token |
|---|---|---|---|---|
| German | 71 | 54 (76%) | 22.4% | 2.9 |
| English | 69 | 0 | 0% | 5.1 |
| PDF | 53 | 20 (38%) | 11.8% | 3.6 |
| DOCX | 60 | 28 (47%) | 12.5% | 3.6 |
| MD | 10 | 4 (40%) | 10.7% | 3.5 |
| TXT | 14 | 2 (14%) | 5.1% | 4.5 |
| Scan | 3 | 0 | 0% | 3.5 |

The files are short, so many chunks are not full. In long German documents nearly every chunk is
full, and the share would be higher. No arm with token-aware chunks loses any text.

## All arms

Percent. R@5 and R@10: a passage with the answer among the first 5 or 10. `indexed` is the most
any arm can reach: XLSX, PPTX and mail are not read yet. `visible`: the answer survives the cut to
8,000 characters after a default call.

| arm | passages | indexed | R@5 | R@10 | R@10 cross | R@10 de | R@10 en | file R@10 | visible |
|---|---|---|---|---|---|---|---|---|---|
| today | 140 | 79.5 | 45.2 | 48.6 | 0.0 | 46.0 | 65.6 | 60.3 | 37.7 |
| arctic-l-t256 | 251 | 79.5 | 60.3 | 65.8 | 57.9 | 66.7 | 67.2 | 73.3 | 60.3 |
| arctic-l-t256-kw | 251 | 79.5 | 56.8 | 63.7 | 52.6 | 71.4 | 59.4 | 69.2 | 56.8 |
| arctic-l-t512 | 124 | 79.5 | 61.6 | 66.4 | 63.2 | 65.1 | 68.8 | 74.0 | 44.5 |
| arctic-l-t512-kw | 124 | 79.5 | 61.6 | 65.1 | 42.1 | 69.8 | 67.2 | 67.8 | 45.2 |
| bge-instr | 140 | 79.5 | 47.3 | 52.7 | 0.0 | 52.4 | 68.8 | 61.0 | 39.0 |
| bge-kw | 140 | 79.5 | 54.1 | 58.2 | 15.8 | 61.9 | 67.2 | 63.0 | 48.6 |
| bge-m3-t256 | 251 | 79.5 | 59.6 | 63.0 | 78.9 | 57.1 | 64.1 | 71.2 | 59.6 |
| bge-m3-t256-kw | 251 | 79.5 | 61.0 | 65.8 | 57.9 | 68.3 | 65.6 | 70.5 | 61.0 |
| bge-m3-t512 | 124 | 79.5 | 59.6 | 66.4 | 73.7 | 63.5 | 67.2 | 71.9 | 43.2 |
| bge-m3-t512-kw | 124 | 79.5 | 61.6 | 63.7 | 47.4 | 65.1 | 67.2 | 67.8 | 44.5 |
| bge-t256 | 321 | 79.5 | 37.0 | 43.8 | 5.3 | 44.4 | 54.7 | 59.6 | 37.0 |
| bge-t256-kw | 321 | 79.5 | 48.6 | 54.1 | 15.8 | 58.7 | 60.9 | 64.4 | 48.6 |
| bge-t512 | 164 | 79.5 | 39.7 | 46.6 | 0.0 | 41.3 | 65.6 | 54.8 | 32.2 |
| bge-t512-kw | 164 | 79.5 | 52.7 | 57.5 | 10.5 | 63.5 | 65.6 | 61.6 | 45.9 |
| e5-base-t256 | 256 | 79.5 | 58.2 | 61.0 | 10.5 | 69.8 | 67.2 | 67.1 | 58.2 |
| e5-base-t256-kw | 256 | 79.5 | 56.2 | 62.3 | 26.3 | 71.4 | 64.1 | 67.8 | 56.2 |
| e5-base-t512 | 125 | 79.5 | 52.7 | 58.9 | 10.5 | 65.1 | 67.2 | 63.7 | 39.7 |
| e5-base-t512-kw | 125 | 79.5 | 56.2 | 59.6 | 21.1 | 68.3 | 62.5 | 62.3 | 41.8 |
| e5-small-t256 | 256 | 79.5 | 53.4 | 58.2 | 0.0 | 68.3 | 65.6 | 65.1 | 53.4 |
| e5-small-t256-kw | 256 | 79.5 | 56.2 | 61.6 | 21.1 | 73.0 | 62.5 | 66.4 | 56.2 |
| e5-small-t512 | 125 | 79.5 | 54.8 | 58.9 | 5.3 | 65.1 | 68.8 | 64.4 | 40.4 |
| e5-small-t512-kw | 125 | 79.5 | 56.2 | 59.6 | 21.1 | 66.7 | 64.1 | 65.1 | 41.8 |
| granite-107m-t256 | 251 | 79.5 | 49.3 | 56.2 | 57.9 | 54.0 | 57.8 | 69.2 | 49.3 |
| granite-107m-t256-kw | 251 | 79.5 | 56.2 | 65.1 | 42.1 | 69.8 | 67.2 | 72.6 | 56.2 |
| granite-107m-t512 | 124 | 79.5 | 50.7 | 56.2 | 47.4 | 52.4 | 62.5 | 67.8 | 39.0 |
| granite-107m-t512-kw | 124 | 79.5 | 58.9 | 62.3 | 42.1 | 65.1 | 65.6 | 68.5 | 44.5 |
| granite-278m-t256 | 251 | 79.5 | 47.9 | 59.6 | 63.2 | 61.9 | 56.2 | 68.5 | 47.9 |
| granite-278m-t256-kw | 251 | 79.5 | 55.5 | 65.1 | 52.6 | 69.8 | 64.1 | 71.2 | 55.5 |
| granite-278m-t512 | 124 | 79.5 | 52.7 | 59.6 | 63.2 | 65.1 | 53.1 | 67.1 | 39.0 |
| granite-278m-t512-kw | 124 | 79.5 | 55.5 | 61.6 | 42.1 | 69.8 | 59.4 | 67.8 | 41.1 |
| qwen3-0.6b-t256 | 283 | 79.5 | 58.9 | 66.4 | 73.7 | 61.9 | 68.8 | 73.3 | 58.9 |
| qwen3-0.6b-t256-kw | 283 | 79.5 | 61.6 | 65.8 | 57.9 | 69.8 | 64.1 | 69.9 | 61.6 |
| qwen3-0.6b-t512 | 155 | 79.5 | 59.6 | 64.4 | 57.9 | 60.3 | 70.3 | 71.2 | 47.9 |
| qwen3-0.6b-t512-kw | 155 | 79.5 | 61.6 | 66.4 | 52.6 | 69.8 | 67.2 | 70.5 | 52.1 |

Difference to today in points, with a 95 percent interval from a paired bootstrap over the
questions. "C5" is the criterion in the plan: German above zero, English above -5. It is judged by
the exact bounds below, the intervals here are drawn.

| arm | R@10 all | R@10 cross | R@10 de | R@10 en | en: won, lost | R@5 all | visible all | C5 |
|---|---|---|---|---|---|---|---|---|
| arctic-l-t256 | +17.1 [+9.6, +25.3] | +57.9 [+36.8, +78.9] | +20.6 [+7.9, +33.3] | +1.6 [-6.2, +9.4] | 4, 3 | +15.1 [+6.2, +24.0] | +22.6 [+14.4, +30.8] | no |
| arctic-l-t256-kw | +15.1 [+6.8, +24.0] | +52.6 [+31.6, +73.7] | +25.4 [+12.7, +38.1] | -6.2 [-17.2, +4.7] | 5, 9 | +11.6 [+2.7, +20.5] | +19.2 [+10.3, +28.1] | no |
| arctic-l-t512 | +17.8 [+9.6, +26.0] | +63.2 [+42.1, +84.2] | +19.0 [+4.8, +33.3] | +3.1 [-4.7, +12.5] | 5, 3 | +16.4 [+7.5, +25.3] | +6.8 [-2.1, +15.8] | yes |
| arctic-l-t512-kw | +16.4 [+8.9, +24.7] | +42.1 [+21.1, +63.2] | +23.8 [+12.7, +36.5] | +1.6 [-9.4, +12.5] | 7, 6 | +16.4 [+7.5, +24.7] | +7.5 [-0.7, +15.8] | no |
| bge-instr | +4.1 [+0.0, +8.2] | +0.0 [+0.0, +0.0] | +6.3 [+0.0, +14.3] | +3.1 [-3.1, +9.4] | 3, 1 | +2.1 [-2.1, +6.2] | +1.4 [-2.7, +5.5] | no |
| bge-kw | +9.6 [+2.7, +17.1] | +15.8 [+0.0, +31.6] | +15.9 [+4.8, +28.6] | +1.6 [-9.4, +10.9] | 6, 5 | +8.9 [+2.1, +15.8] | +11.0 [+4.1, +18.5] | no |
| bge-m3-t256 | +14.4 [+6.8, +22.6] | +78.9 [+57.9, +94.7] | +11.1 [-1.6, +23.8] | -1.6 [-9.4, +6.2] | 3, 4 | +14.4 [+6.2, +23.3] | +21.9 [+13.7, +30.1] | no |
| bge-m3-t256-kw | +17.1 [+8.9, +25.3] | +57.9 [+36.8, +78.9] | +22.2 [+9.5, +34.9] | +0.0 [-10.9, +10.9] | 6, 6 | +15.8 [+6.8, +24.7] | +23.3 [+14.4, +32.2] | no |
| bge-m3-t512 | +17.8 [+9.6, +26.7] | +73.7 [+52.6, +89.5] | +17.5 [+3.2, +31.7] | +1.6 [-7.8, +10.9] | 5, 4 | +14.4 [+5.5, +23.3] | +5.5 [-2.7, +13.7] | no |
| bge-m3-t512-kw | +15.1 [+6.8, +24.0] | +47.4 [+26.3, +68.4] | +19.0 [+6.3, +31.7] | +1.6 [-9.4, +12.5] | 8, 7 | +16.4 [+8.2, +25.3] | +6.8 [-2.1, +15.8] | no |
| bge-t256 | -4.8 [-11.6, +2.1] | +5.3 [+0.0, +15.8] | -1.6 [-12.7, +9.6] | -10.9 [-20.3, -1.6] | 2, 9 | -8.2 [-15.1, -1.4] | -0.7 [-6.8, +5.5] | no |
| bge-t256-kw | +5.5 [-2.1, +13.0] | +15.8 [+0.0, +31.6] | +12.7 [+3.2, +23.8] | -4.7 [-15.6, +7.8] | 6, 9 | +3.4 [-4.8, +11.6] | +11.0 [+2.7, +19.2] | no |
| bge-t512 | -2.1 [-7.5, +3.4] | +0.0 [+0.0, +0.0] | -4.8 [-15.9, +4.8] | +0.0 [-6.2, +6.2] | 2, 2 | -5.5 [-11.0, +0.0] | -5.5 [-12.3, +1.4] | no |
| bge-t512-kw | +8.9 [+1.4, +16.4] | +10.5 [+0.0, +26.3] | +17.5 [+6.3, +28.6] | +0.0 [-10.9, +10.9] | 7, 7 | +7.5 [+0.0, +15.1] | +8.2 [+0.0, +16.4] | no |
| e5-base-t256 | +12.3 [+5.5, +19.9] | +10.5 [+0.0, +26.3] | +23.8 [+12.7, +34.9] | +1.6 [-7.8, +10.9] | 6, 5 | +13.0 [+6.2, +19.9] | +20.5 [+13.7, +27.4] | no |
| e5-base-t256-kw | +13.7 [+5.5, +21.9] | +26.3 [+10.5, +47.4] | +25.4 [+14.3, +38.1] | -1.6 [-14.1, +10.9] | 7, 8 | +11.0 [+2.7, +19.2] | +18.5 [+10.3, +26.7] | no |
| e5-base-t512 | +10.3 [+3.4, +17.1] | +10.5 [+0.0, +26.3] | +19.0 [+6.3, +31.7] | +1.6 [-7.8, +10.9] | 5, 4 | +7.5 [-0.7, +15.8] | +2.1 [-6.2, +10.3] | no |
| e5-base-t512-kw | +11.0 [+2.7, +19.2] | +21.1 [+5.3, +42.1] | +22.2 [+11.1, +33.3] | -3.1 [-15.6, +9.4] | 7, 9 | +11.0 [+2.7, +19.2] | +4.1 [-4.1, +12.3] | no |
| e5-small-t256 | +9.6 [+2.7, +16.4] | +0.0 [+0.0, +0.0] | +22.2 [+11.1, +33.3] | +0.0 [-10.9, +10.9] | 6, 6 | +8.2 [+0.7, +15.8] | +15.8 [+8.2, +23.3] | no |
| e5-small-t256-kw | +13.0 [+5.5, +21.2] | +21.1 [+5.3, +42.1] | +27.0 [+15.9, +38.1] | -3.1 [-15.6, +9.4] | 7, 9 | +11.0 [+2.7, +19.2] | +18.5 [+10.3, +26.7] | no |
| e5-small-t512 | +10.3 [+3.4, +17.1] | +5.3 [+0.0, +15.8] | +19.0 [+9.5, +30.2] | +3.1 [-7.8, +14.1] | 7, 5 | +9.6 [+2.1, +17.1] | +2.7 [-5.5, +11.0] | no |
| e5-small-t512-kw | +11.0 [+3.4, +19.2] | +21.1 [+5.3, +42.1] | +20.6 [+9.5, +31.7] | -1.6 [-14.1, +10.9] | 7, 8 | +11.0 [+2.7, +19.2] | +4.1 [-4.1, +12.3] | no |
| granite-107m-t256 | +7.5 [-0.7, +15.8] | +57.9 [+36.8, +78.9] | +7.9 [-3.2, +19.0] | -7.8 [-20.3, +3.1] | 5, 10 | +4.1 [-4.8, +13.0] | +11.6 [+2.7, +20.5] | no |
| granite-107m-t256-kw | +16.4 [+8.9, +24.7] | +42.1 [+21.1, +63.2] | +23.8 [+11.1, +36.5] | +1.6 [-7.8, +12.5] | 6, 5 | +11.0 [+2.7, +19.9] | +18.5 [+10.3, +26.7] | no |
| granite-107m-t512 | +7.5 [-0.7, +16.4] | +47.4 [+26.3, +68.4] | +6.3 [-6.3, +19.0] | -3.1 [-14.1, +7.8] | 6, 8 | +5.5 [-3.4, +14.4] | +1.4 [-6.8, +9.6] | no |
| granite-107m-t512-kw | +13.7 [+5.5, +21.9] | +42.1 [+21.1, +63.2] | +19.0 [+7.9, +30.2] | +0.0 [-10.9, +10.9] | 7, 7 | +13.7 [+5.5, +21.9] | +6.8 [-1.4, +15.1] | no |
| granite-278m-t256 | +11.0 [+2.1, +19.9] | +63.2 [+42.1, +84.2] | +15.9 [+3.2, +28.6] | -9.4 [-20.3, +1.6] | 4, 10 | +2.7 [-6.8, +11.7] | +10.3 [+1.4, +19.2] | no |
| granite-278m-t256-kw | +16.4 [+8.2, +24.7] | +52.6 [+31.6, +73.7] | +23.8 [+12.7, +34.9] | -1.6 [-12.5, +9.4] | 6, 7 | +10.3 [+1.4, +18.5] | +17.8 [+9.6, +26.0] | no |
| granite-278m-t512 | +11.0 [+2.1, +19.9] | +63.2 [+42.1, +84.2] | +19.0 [+6.3, +31.7] | -12.5 [-23.4, -1.6] | 3, 11 | +7.5 [-1.4, +16.4] | +1.4 [-6.8, +9.6] | no |
| granite-278m-t512-kw | +13.0 [+4.8, +21.2] | +42.1 [+21.1, +63.2] | +23.8 [+12.7, +35.0] | -6.2 [-17.2, +4.7] | 5, 9 | +10.3 [+1.4, +19.2] | +3.4 [-4.8, +11.6] | no |
| qwen3-0.6b-t256 | +17.8 [+9.6, +26.0] | +73.7 [+52.6, +89.5] | +15.9 [+3.2, +28.6] | +3.1 [-6.2, +12.5] | 6, 4 | +13.7 [+4.8, +22.6] | +21.2 [+12.3, +30.1] | no |
| qwen3-0.6b-t256-kw | +17.1 [+8.9, +25.3] | +57.9 [+36.8, +78.9] | +23.8 [+12.7, +36.5] | -1.6 [-12.5, +9.4] | 7, 8 | +16.4 [+7.5, +25.3] | +24.0 [+15.1, +32.9] | no |
| qwen3-0.6b-t512 | +15.8 [+7.5, +24.0] | +57.9 [+36.8, +78.9] | +14.3 [+1.6, +27.0] | +4.7 [-4.7, +14.1] | 6, 3 | +14.4 [+5.5, +23.3] | +10.3 [+0.7, +19.9] | yes |
| qwen3-0.6b-t512-kw | +17.8 [+9.6, +26.0] | +52.6 [+31.6, +73.7] | +23.8 [+12.7, +36.5] | +1.6 [-9.4, +12.5] | 7, 6 | +16.4 [+8.2, +24.7] | +14.4 [+5.5, +23.3] | no |

What one switch does, averaged over all arms that have both forms. Nothing was chosen for this
table, so it is steadier than a single arm.

| switch | pairs | R@10 all | R@10 cross | R@10 de | R@10 en | visible all |
|---|---|---|---|---|---|---|
| keywords, against none | 17 | +3.4 [-0.8, +7.5] | -2.8 [-18.0, +13.9] | +8.5 [+3.1, +14.0] | +0.2 [-6.2, +6.0] | +4.1 [+0.1, +7.9] |
| 256 tokens, against 512 | 16 | +0.3 [-2.1, +2.5] | +4.6 [+0.3, +9.2] | +1.3 [-1.5, +4.2] | -2.1 [-6.2, +2.0] | +12.1 [+7.7, +16.8] |

So keywords help German and do not hurt English on average. They do not help across languages. Smaller
chunks change the ranking little but let the model see more: five passages of 512 tokens do
not fit into 8,000 characters.

## How firm the C5 verdict is

The drawn interval depends a little on the random numbers. Recall@10 is 0 or 1, so its bound can also be
calculated exactly, and it moves in steps of a whole question. For `arctic-l-t512` the draw is on an edge:
51 of 300 seeds gave -6.2, a miss, and the others -4.7. For `qwen3-0.6b-t512` all gave -4.7. `bge-kw` and the
recommended arm win and lose equally many English questions and have the same exact bound, although the
drawn ones differ (-9.4 and -7.8).

13 of 64 English and 15 of 63 German questions are about XLSX, PPTX or mail, which are not indexed.
They are 0 in every arm, so they cannot be lost and pull each bound towards zero. Exact lower
bounds in points:

| arm | de, all 63 | de, 48 indexed | en, all 64 | en, 51 indexed |
|---|---|---|---|---|
| arctic-l-t512 | +4.8 | +6.2 | -4.7 | **-5.9** |
| bge-kw | +4.8 | +6.2 | -7.8 | -9.8 |
| bge-t512 | -15.9 | -18.8 | -6.2 | -7.8 |
| e5-small-t256-kw | +15.9 | +22.9 | -15.6 | -19.6 |
| granite-107m-t256 | -3.2 | -4.2 | -20.3 | -23.5 |
| granite-107m-t256-kw | +11.1 | +16.7 | -7.8 | -9.8 |
| qwen3-0.6b-t512 | +1.6 | +2.1 | -4.7 | **-5.9** |

Of the other arms only `bge-instr` stays above -5 in English (-3.1 and -3.9), and its German
bound is 0.0. So on the indexed questions of the first set no arm passes.

## How many English questions

How often an arm would pass C5's English test, calculated from the share of indexed questions it wins and
loses. Here the recommended arm won 6 and lost 5 of 51.

| indexed English questions | no true change (wins and loses 5.5 of 51) | the small gain seen here is real (6 and 5 of 51) |
|---|---|---|
| 51, as now | 13% | 20% |
| 200 | 31% | 53% |
| 260 | 39% | 66% |
| 350 | 52% | 80% |
| 400 | 56% | 84% |
| 540 | 69% | 93% |
| 700 | 80% | 98% |

With questions about unindexed files mixed in as today, 260 pass in 47 percent and 560 in 80, but only
because those questions dilute the changes.

`compare_arms --power N WON LOST` calculates this for other numbers.

## The confirmation, fixed before its first run

Written and committed before any search ran on the second English set (317 questions, 92 files,
`fixtures/docsearch_en2`). Its author did not know the arms or their results.

- **Setup:** both sets in one index, 192 files. Each arm against today, on the same questions.
- **The candidate** is `granite-107m-t256-kw`, with the constants as they are. `arctic-l-t512`,
  `e5-small-t256-kw` and `bge-kw` run beside it for comparison. They are not a second chance: if one
  of them looks better here, that is a new guess and not a confirmed result.
- **Criterion, unchanged:** the exact lower bound of the paired difference in English Recall@10 is
  above -5 points. It is judged on the new questions alone, since the old ones chose the arm.
- **Counted twice:** on all 317, as the criterion is written, and on those in indexed files, which is
  stricter. Passing both is a pass. Failing both is a miss. If they disagree, the owner decides.
- **A miss means "not shown", not "worse".** Worse is only said if the whole interval is below zero.
- **Also reported, without a vote:** Recall@5, what the model sees, the bound with whole files drawn,
  and German and cross-language results with the larger number of files.

### Result

**Passed on both counts.** The candidate wins 46 and loses 26 of the new questions.

| arm | questions | n | won, lost | difference in R@10 | exact lower bound | whole files drawn |
|---|---|---|---|---|---|---|
| **granite-107m-t256-kw** | all | 317 | 46, 26 | +6.3 [+0.9, +11.7] | **+1.3** | +1.6 |
| | indexed only | 251 | 46, 26 | +8.0 [+1.2, +14.7] | **+1.6** | +2.1 |
| bge-kw | indexed only | 251 | 47, 11 | +14.3 [+8.8, +19.9] | +8.8 | +8.9 |
| arctic-l-t512 | indexed only | 251 | 42, 12 | +12.0 [+6.8, +17.5] | +6.4 | +6.1 |
| e5-small-t256-kw | indexed only | 251 | 43, 23 | +8.0 [+2.0, +14.3] | +1.6 | +2.2 |

Percent, all 192 files in one index:

| arm | R@10 new en | R@10 old en | R@10 de | R@10 cross | visible new en | visible de | visible all |
|---|---|---|---|---|---|---|---|
| today | 58.7 | 59.4 | 46.0 | 0.0 | 45.4 | 34.9 | 41.0 |
| **granite-107m-t256-kw** | 65.0 | 56.2 | 63.5 | 42.1 | 60.6 | 58.7 | 57.9 |
| bge-kw | 70.0 | 57.8 | 61.9 | 15.8 | 52.1 | 55.6 | 49.0 |
| arctic-l-t512 | 68.1 | 64.1 | 60.3 | 52.6 | 42.3 | 39.7 | 41.5 |
| e5-small-t256-kw | 65.0 | 50.0 | 73.0 | 15.8 | 60.9 | 66.7 | 58.1 |

What this does and does not say:

- The gain is in exact terms (+23 points on all 90 English ones). English paraphrases show no gain and may lose
  (-3.5, -12.7 to +5.6, 142 questions). The large encoder is the one that gains there (+9.9).
- The 64 old English questions go from 59.4 to 56.2 with the larger number of files (6 won, 8 lost, -14.1 to
  +7.8). They had no vote, and are too few to say anything, but they do not repeat the gain.
  Over all 381 English questions it is +4.7 (0.0 to +9.7).
- German still gains 17.5 points (+4.8 to +30.2) when 92 English files are added, less than the 23.8 before.
  There is no second German set, so the German numbers still come from the questions that chose the arm.
- **bge-kw finds more English passages in the first ten**, by 4.5 points (1.0 to 7.9). Part of that is
  the size: ten of its passages are about twice as much text. What reaches the model after the cut
  is the other way round: +8.4 points for the recommended arm in English (4.5 to 12.3), +8.9 over all.
- All files are invented, and search is exact here. Production is approximate.

## Choose on one half, measure on the other

The arm with the best Recall@10 is chosen on a random half of the questions and compared with today on
the other half, 2,000 times. The range is over splits of this one set. It is not an
interval for new questions.

Chosen: bge-m3-t512 18%, qwen3-0.6b-t512-kw 18%, arctic-l-t512 14%, qwen3-0.6b-t256 12%, bge-m3-t256-kw 10%, arctic-l-t256 10%, qwen3-0.6b-t256-kw 6%, qwen3-0.6b-t512 4%, granite-107m-t256-kw 3%, granite-278m-t256-kw 2%, arctic-l-t512-kw 2%, bge-m3-t512-kw 1%, bge-m3-t256 0%, arctic-l-t256-kw 0%, granite-107m-t512-kw 0%, e5-small-t256-kw 0%, granite-278m-t512 0%, e5-base-t256 0%

| on the other half | mean gain | 5 to 95 percent of splits | splits above 0 |
|---|---|---|---|
| group=cross passage_recall@10 | +55.9 | +30.0 to +80.0 | 100% |
| group=cross visible | +37.4 | +10.0 to +70.0 | 99% |
| group=de passage_recall@10 | +17.4 | +6.2 to +28.1 | 98% |
| group=de visible | +16.9 | -3.1 to +34.4 | 88% |
| group=en passage_recall@10 | -1.6 | -9.4 to +6.2 | 28% |
| group=en visible | +0.7 | -12.5 to +12.5 | 46% |
| all passage_recall@10 | +14.4 | +8.1 to +20.3 | 100% |
| all visible | +12.7 | +0.0 to +24.3 | 93% |

The same with only the arms that fit into Lite (bge, e5-small, granite-107m):

Chosen: granite-107m-t256-kw 74%, granite-107m-t512-kw 14%, e5-small-t256-kw 6%, e5-small-t512 4%, e5-small-t512-kw 1%, granite-107m-t512 0%, e5-small-t256 0%, granite-107m-t256 0%, bge-kw 0%

| on the other half | mean gain | 5 to 95 percent of splits | splits above 0 |
|---|---|---|---|
| group=cross passage_recall@10 | +36.7 | +10.0 to +60.0 | 96% |
| group=cross visible | +28.9 | +0.0 to +50.0 | 92% |
| group=de passage_recall@10 | +22.0 | +12.5 to +31.2 | 100% |
| group=de visible | +21.6 | +9.4 to +34.4 | 99% |
| group=en passage_recall@10 | -0.2 | -9.4 to +9.4 | 39% |
| group=en visible | +4.5 | -12.5 to +15.6 | 68% |
| all passage_recall@10 | +14.4 | +6.8 to +21.6 | 100% |
| all visible | +15.2 | +1.4 to +24.3 | 96% |

The gain survives: about +14 points overall and +17 to +22 for German. English stays about even.
Among all arms no encoder wins clearly. Among the small ones granite-107m with keywords
is chosen in 88 percent of the splits.

## The candidates in detail

By language, difference to today:

| arm | R@5 de | R@5 en | MRR de | MRR en | visible de | visible en |
|---|---|---|---|---|---|---|
| arctic-l-t512 | +20.6 [+4.8, +36.5] | +0.0 [-7.8, +7.8] | +29.2 [+18.2, +40.4] | +1.3 [-4.8, +7.7] | +9.5 [-6.3, +23.8] | -3.1 [-14.1, +7.8] |
| bge-kw | +19.0 [+6.3, +31.7] | +0.0 [-9.4, +9.4] | +21.6 [+14.5, +29.3] | +0.3 [-6.2, +6.5] | +20.6 [+9.5, +33.3] | +4.7 [-6.2, +15.6] |
| bge-m3-t256-kw | +27.0 [+14.3, +39.7] | -4.7 [-15.6, +6.2] | +33.2 [+23.5, +43.1] | -1.3 [-10.4, +7.8] | +31.7 [+19.0, +44.4] | +7.8 [-4.7, +20.3] |
| e5-small-t256-kw | +27.0 [+14.3, +41.3] | -6.2 [-17.2, +4.7] | +33.4 [+24.1, +43.3] | -1.1 [-11.3, +9.0] | +31.7 [+19.0, +44.4] | +6.2 [-6.2, +18.8] |
| granite-107m-t256-kw | +19.0 [+4.8, +33.3] | -4.7 [-15.6, +6.2] | +27.4 [+18.0, +37.2] | -0.6 [-10.2, +9.3] | +23.8 [+11.1, +36.5] | +7.8 [-4.7, +20.3] |
| qwen3-0.6b-t512 | +14.3 [+0.0, +28.6] | +1.6 [-7.8, +12.5] | +21.5 [+11.6, +31.9] | +3.6 [-4.8, +12.2] | +14.3 [-1.6, +30.2] | -4.7 [-17.2, +7.8] |

By question type, Recall@10:

| arm | exact (n=34) | filename (n=24) | paraphrase (n=62) | table (n=26) |
|---|---|---|---|---|
| arctic-l-t512 | +8.8 [-5.9, +23.5] | +12.5 [+0.0, +25.0] | +30.6 [+16.1, +46.8] | +3.8 [-7.7, +15.4] |
| bge-kw | +17.6 [+5.9, +32.4] | +16.7 [+4.2, +33.3] | +1.6 [-11.3, +14.5] | +11.5 [+0.0, +23.1] |
| bge-m3-t256-kw | +14.7 [+0.0, +29.4] | +16.7 [+4.2, +33.3] | +22.6 [+8.1, +38.7] | +7.7 [-7.7, +23.1] |
| e5-small-t256-kw | +17.6 [+5.9, +32.4] | +16.7 [+4.2, +33.3] | +11.3 [-3.2, +25.8] | +7.7 [-7.7, +23.1] |
| granite-107m-t256-kw | +14.7 [+0.0, +29.4] | +16.7 [+4.2, +33.3] | +19.4 [+4.8, +33.9] | +11.5 [+0.0, +23.1] |
| qwen3-0.6b-t512 | +5.9 [-8.8, +20.6] | +12.5 [+0.0, +25.0] | +29.0 [+14.5, +43.5] | +0.0 [-11.5, +11.5] |

By format, Recall@10 (XLSX, PPTX and mail are always 0):

| arm | docx (n=48) | md (n=16) | pdf (n=37) | scan (n=8) | txt (n=7) |
|---|---|---|---|---|---|
| arctic-l-t512 | +22.9 [+4.2, +41.7] | +6.2 [-12.5, +25.0] | +27.0 [+13.5, +43.2] | +25.0 [+0.0, +62.5] | +28.6 [-28.6, +71.4] |
| bge-kw | +18.8 [+6.2, +31.2] | +12.5 [-18.8, +43.8] | +2.7 [-10.8, +16.2] | +12.5 [-37.5, +62.5] | +14.3 [+0.0, +42.9] |
| bge-m3-t256-kw | +31.2 [+16.7, +47.9] | +25.0 [+0.0, +50.0] | +10.8 [-2.7, +27.0] | +12.5 [-37.5, +62.5] | +14.3 [-28.6, +57.1] |
| e5-small-t256-kw | +20.8 [+6.2, +35.4] | +31.2 [+12.5, +56.2] | +2.7 [-13.5, +18.9] | +12.5 [-37.5, +62.5] | +28.6 [+0.0, +57.1] |
| granite-107m-t256-kw | +25.0 [+10.4, +39.6] | +31.2 [+12.5, +56.2] | +13.5 [-2.7, +29.7] | +25.0 [-25.0, +75.0] | +0.0 [-42.9, +42.9] |
| qwen3-0.6b-t512 | +8.3 [-10.4, +27.1] | +37.5 [+12.5, +62.5] | +24.3 [+10.8, +40.5] | +25.0 [+0.0, +62.5] | +28.6 [+0.0, +57.1] |

**What C3 cost DOCX, MD and scans.** 17 questions had the answer among the first ten before the
new parser and have it in a worse place or outside the cut result now. How many each arm brings
back to at least the old place. The last column counts all questions that are worse than before
C3, so it includes new losses:

| arm | docx | md | pdf | scan | all that are worse than before |
|---|---|---|---|---|---|
| arctic-l-t512 | 3 of 10 | 1 of 2 | 1 of 3 | 1 of 2 | 25 |
| bge-kw | 6 of 10 | 1 of 2 | 1 of 3 | 1 of 2 | 14 |
| bge-m3-t256-kw | 5 of 10 | 2 of 2 | 1 of 3 | 1 of 2 | 20 |
| e5-small-t256-kw | 5 of 10 | 1 of 2 | 1 of 3 | 0 of 2 | 21 |
| granite-107m-t256-kw | 5 of 10 | 2 of 2 | 1 of 3 | 1 of 2 | 22 |
| qwen3-0.6b-t512 | 5 of 10 | 1 of 2 | 3 of 3 | 1 of 2 | 22 |

Of the 14 DOCX, MD and scan questions, keywords with today's encoder and the recommended arm each
win back 8. The recommended arm also loses others, but in sum it is better for all three: +25,
+31 and +25 points in Recall@10. For scans the interval includes zero (8 questions).

**Right file, wrong place.**

| arm | 1-5 | 6-10 | 11-50 | lower | not indexed | file in 10, passage not |
|---|---|---|---|---|---|---|
| today | 66 | 5 | 27 | 18 | 30 | 17 |
| arctic-l-t512 | 90 | 7 | 17 | 2 | 30 | 11 |
| bge-kw | 79 | 6 | 18 | 13 | 30 | 7 |
| bge-m3-t256-kw | 89 | 7 | 16 | 4 | 30 | 7 |
| e5-small-t256-kw | 82 | 8 | 13 | 13 | 30 | 7 |
| granite-107m-t256-kw | 82 | 13 | 16 | 5 | 30 | 11 |
| qwen3-0.6b-t512 | 87 | 7 | 16 | 6 | 30 | 10 |

`6-10` and `11-50` are what a reranker could win: 29 questions (20 percent of all) for the
recommended arm. For 11 questions the right file is among the first ten and the passage is not. So
the plan's condition for a reranking slice is met. On 4 cores without a GPU its cost is the open
question, and it was not measured.

## Cost on the CPU

4 cores of a current desktop CPU, 256 tokens per chunk (bge: today's chunks). Memory is the
resident size of one process that has loaded the service's code, BGE and the encoder; it includes
library files. "Typical" is 30,000 characters (about 10 pages), "large" 300,000 (about 100).

| Encoder | memory, idle | memory, peak | typical | large | longest batch | one question |
|---|---|---|---|---|---|---|
| bge (today) | 1.17 GB | 1.34 GB | 6.4 s | 59 s | 1.6 s | 20 ms |
| + e5-small | 1.61 GB | 1.96 GB | 1.6 s | 18 s | 1.4 s | 7 ms |
| + granite-107m | 1.94 GB | 1.99 GB | 0.9 s | 7 s | 0.3 s | 3 ms |
| + e5-base | 1.86 GB | 2.52 GB | 5.1 s | 51 s | 0.7 s | 19 ms |
| + granite-278m | 2.60 GB | 2.76 GB | 5.2 s | 51 s | 0.7 s | 19 ms |
| + bge-m3 | 2.70 GB | 3.55 GB | 18 s | 174 s | 2.2 s | 63 ms |
| + arctic-l | 2.69 GB | 3.54 GB | 19 s | 175 s | 2.0 s | 67 ms |
| + qwen3-0.6b | 3.56 GB | 4.58 GB | 31 s | 292 s | 3.2 s | 131 ms |

For granite-107m stored as a 32-bit file: 1.60 GB idle and 1.71 GB peak (bge the same way: 1.20 and 1.38), times as above, 0.43 GB on disk.

A question waits for the batch of a running upload, so the longest batch matters too. A small
rented server is slower: `document_store.py` notes about 1 s per BGE chunk there, against 0.26 s
here, so expect about four times these times.

**Lite** gives retrieval 3 GB and has 4 cores. The worst moment is two parsers at their limit of 768 MB
each ([ADR 0013](adr/0013-document-parsing.md)) while passages are embedded and people ask.
Measured with `cost.sh --worst-moment`: 3 GB without swap, 4 cores, the model files as the
container's own copies, two processes filled up to the parser's own limit, 30 rounds. "Fixed" is memory
the kernel cannot drop. "Read again" are file pages it dropped, mostly model weights, and had to
read once more.

| Encoder | fixed | read again | BGE question, median (slowest) | |
|---|---|---|---|---|
| bge (today) | 2.06 GB | 0 | 21 ms (28) | fits |
| + e5-small | 2.38 GB | 0.1 GB | 29 ms (44) | **fits** |
| + granite-107m, 32-bit file | 2.38 GB | 0.4 GB | 22 ms (251) | **fits** |
| + granite-107m, converted at start | 2.78 GB | 7.5 GB | 106 ms (328) | runs, but at the limit all the time |
| + e5-base | 2.37 GB | 7.8 GB | 95 ms (114) | the same |
| + granite-278m, 32-bit file | 2.40 GB | 10.8 GB | 109 ms (135) | the same |
| + granite-278m, converted at start | | | | no: a parser was killed |

- **A 16-bit model must be stored in 32 bit first.** Otherwise the weights are converted into private
  memory, which the kernel cannot drop, and BGE's mapped weights have to give way.
  From a 32-bit file both are mapped. Quiet, that is 0.88 GB fixed instead of 1.29.
- Even the two that fit reach the limit while the parsers fill up; the slowest single question varied between
  0.02 and 0.35 s over several runs.
- This disk is fast. Reading again hurts more on a small server.
- **bge-m3, arctic-l and qwen3-0.6b do not fit**, even without parsers. With 3 GB qwen3-0.6b was
  killed. The other two ran, but their resident size is above the limit.
- The stand-ins only fill memory. The web server under load and real parsing were not measured.

The keyword vectors cost no model and no noticeable time.

## The same on a Qdrant server

`server.sh`, recommended arm, throwaway Qdrant v1.16.3 (production's version), one collection with
an unnamed dense and a sparse vector with the IDF modifier, and the real access filter.

- **Our merge gives the same first ten as in memory for 146 of 146 questions**, for one user and
  for two. Dense lists are equal too. Keyword lists differ for 58 questions, only among passages
  with equal scores.
- **The server's own fusion** (`rrf` with k 60) gives another first ten for 74 questions (19 of them
  only swap level places), because it lets the order of equal scores decide. Recall@5 and @10 are the
  same. Our merge is preferred because its order does not depend on random point ids. It costs
  two queries instead of one.
- **Access filter:** a second user got copies of half of the files. About 84,000 returned passages
  were checked and none belonged to somebody else, for both lists and for the server's fusion.
  An unknown user gets nothing. The real `search_user_docs` gives the same lists.
- The index is small, so the server searched it completely. An approximate index can miss
  passages, and this was not tested.

## Run it again

The scorecards of these eight arms on the first set are committed (`docsearch-c4-*`), and of five on both
sets (`docsearch-c4b-*`, the same options and `--both-sets`). All runs repeat exactly, question by
question.

```bash
export ARM_MODELS=/folder/with/the/models     # README of the track says how to fetch them
R=backend/benchmarks/munin_bench/docsearch/run.sh
$R docsearch-c4-today
$R docsearch-c4-bge-t512 --chunk-tokens 512
$R docsearch-c4-bge-kw --keywords
$R docsearch-c4-e5-small-t256-kw --encoder e5-small --chunk-tokens 256 --keywords
$R docsearch-c4-granite-107m-t256 --encoder granite-107m --chunk-tokens 256
$R docsearch-c4-granite-107m-t256-kw --encoder granite-107m --chunk-tokens 256 --keywords
$R docsearch-c4-arctic-l-t512 --encoder arctic-l --chunk-tokens 512
$R docsearch-c4-qwen3-0.6b-t512 --encoder qwen3-0.6b --chunk-tokens 512
backend/benchmarks/munin_bench/docsearch/server.sh --encoder granite-107m --chunk-tokens 256
MEMORY=12g backend/benchmarks/munin_bench/docsearch/cost.sh --encoder granite-107m --chunk-tokens 256
MEMORY=3g backend/benchmarks/munin_bench/docsearch/cost.sh --encoder granite-107m --chunk-tokens 256 --stored-32bit --worst-moment
```

The other arms use the same options with other names, `--instruction` for `bge-instr`.
