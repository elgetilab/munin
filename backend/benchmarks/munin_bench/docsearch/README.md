# Document-search track

Do people find what they uploaded? The track uploads 100 made-up files with the real upload
code, asks 146 questions with the real `search_user_docs` tool, and checks the answers. The
index is in memory and uploads go to a temporary folder, so production data is never touched.

```bash
backend/benchmarks/munin_bench/docsearch/run.sh <tag>      # about a minute, CPU only
python -m munin_bench.pipelines.compare <old>.json <new>.json
```

It tests this checkout's code, so run it before and after a change.

## The files and questions

`fixtures/docsearch/source` holds the text, `files` the finished documents, `questions.jsonl`
the questions. 63 are German, 64 English, 19 ask in one language about a file in the other.
Types: exact term, paraphrase, file name, table. 60 of the files are near copies of each
other (weekly minutes, batch records, orders), as in real folders. All content is invented.

The answer key is a **quote** plus its file and page, never a passage number, so scores
survive a new chunker. To change something, edit `source` and run `build.py` (its header
lists the packages). That changes the hashes and breaks comparison with older scorecards:
compare only runs with the same `fixture_sha256`.

## The numbers

| Metric | Question it answers |
|---|---|
| `indexed` | Is the answer in the index at all, inside one passage? Extraction or chunking lost it if not. |
| `file_recall@5`, `@10`, `file_mrr` | Is the right file among the first distinct files? |
| `passage_recall@5`, `@10`, `passage_mrr` | Is a passage with the answer among the first passages? |
| `visible` | Does the model still see the answer after a default call (5 passages) is cut to 8,000 characters? |

The scorer compares letters and digits only, so spaces, line breaks and cell borders do not
matter. For scans it accepts OCR slips (90 percent of the quote, in order).

## Limits

- One question is worth 0.7 points overall and 1.6 points within one language. Slices by
  format have as few as 5 questions: read them as hints.
- Files are short (at most a few pages) and there are only 100. Large collections are harder.
- The files are generated, so layouts are clean. Real PDFs are messier.
- The page is in the key but not scored yet: today's search does not return one.
- Search is exact here. Production uses an approximate index, which can only be equal or worse.
