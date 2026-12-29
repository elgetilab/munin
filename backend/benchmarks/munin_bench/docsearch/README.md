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

### The second English set

`fixtures/docsearch_en2` has 92 more English files and 317 questions. It was written after C4's
arms had been compared on the first set, by someone who had not seen the results, so that a choice
made on the first set can be confirmed on questions it was not made on.

```bash
backend/benchmarks/munin_bench/docsearch/run.sh <tag> --both-sets   # 192 files in one index
python -m munin_bench.docsearch.compare_arms --both-sets --today T.json ARM.json ...
python -m munin_bench.docsearch.build docsearch_en2                 # after a change of its source
```

Its questions are the group `en2` there. A scorecard of both sets has its own `fixture_sha256`
and cannot be compared with one of the first set. Once an arm has been changed because of this
set, it can no longer confirm anything.

## The numbers

| Metric | Question it answers |
|---|---|
| `indexed` | Is the answer in the index at all, inside one passage? Extraction or chunking lost it if not. |
| `file_recall@5`, `@10`, `file_mrr` | Is the right file among the first distinct files? |
| `passage_recall@5`, `@10`, `passage_mrr` | Is a passage with the answer among the first passages? |
| `visible` | Does the model still see the answer after a default call (5 passages) is cut to 8,000 characters? |

The scorer compares letters and digits only, so spaces, line breaks and cell borders do not
matter. For scans it accepts OCR slips (90 percent of the quote, in order).

## Which file, where exactly, reading on

`run.sh <tag> --tools` also calls the other modes of the document tools for every question
(`tools_check.py`) and adds `document_tools` to the scorecard: is the right file in the answer of
`files` and of `exact`, and does reading on from the best place show the quote? The ranking
numbers above do not change by it.

Whether a model uses these modes well needs a running Munin. `tool_cases.py` writes 15 cases
with invented files for the user-failure runner; its first lines have the commands.

## Your own files

The same track runs on a folder of your own, for example to see how search does on the kind
of documents your group keeps. Nothing changes when you leave the setting out.

```bash
FIXTURES=/path/to/folder OUT=/path/outside/the/checkout \
  backend/benchmarks/munin_bench/docsearch/run.sh <tag> [--allow-no-grobid]
```

`run.sh` mounts the folder read-only and passes `--fixtures` to `run.py`. `OUT` is required
and must lie outside this checkout. The scorecard records `"fixtures": "outside"` and the
folder's `fixture_sha256`, never its path or file names; those are printed to the terminal
only. Question ids, groups, types and formats appear in the scorecard as you wrote them, so
choose them with that in mind.

### Folder layout

```
folder/
  files/            the documents, flat: no subfolders, nothing else in it
  manifest.json     one entry per file in files/
  questions.jsonl   one question per line
```

`manifest.json` is a JSON list. Each entry:

| Key | Required | Meaning |
|---|---|---|
| `file` | yes | File name in `files/`, no path, not starting with a dot. Uploaded under this name. |
| `format` | yes | Your label for the kind of file, e.g. `pdf`, `docx`, `md`. Used for the per-format slices. |
| `sha256` | yes | Hex SHA-256 of the file's bytes (`sha256sum files/<file>`). A changed file is refused. |
| anything else | no | Ignored, e.g. `lang`. |

Every file in `files/` must be listed and every listed file must exist. Files no question
asks about are fine: they make search harder, as in a real folder.

`questions.jsonl` has one JSON object per line; empty lines are skipped. Each object:

| Key | Required | Meaning |
|---|---|---|
| `id` | yes | Unique id; the key in `per_query`. |
| `query` | yes | The question, as a user would type it. |
| `file` | yes | The file that holds the answer, as in `manifest.json`. |
| `format` | yes | Must equal that file's `format` in `manifest.json`. |
| `quote` | yes | Text copied from the file that answers the question. It must sit inside one passage, so keep it to a sentence or less. Compared on letters and digits only. |
| `group` | yes | Any label, e.g. a language. One slice per value. |
| `type` | yes | Any label, e.g. `exact` or `paraphrase`. One slice per value. |
| `page` | no | Not scored yet. |
| anything else | no | Ignored, e.g. `query_lang`. |

The format label `scan` is special: its quotes are matched with OCR slips allowed (see
above). A run refuses a folder with any problem and lists all of them at once: a missing
key, a duplicate id, a file not in the manifest or not on disk, a wrong hash, a format that
does not match, or a quote without letters or digits.

Example, one file and one question:

```
files/visitors.md
manifest.json      [{"file": "visitors.md", "format": "md", "sha256": "<sha256sum of the file>"}]
questions.jsonl    {"id": "v1", "group": "en", "type": "exact", "format": "md", "file": "visitors.md",
                    "query": "Where do visitors sign in?", "quote": "sign in at the front desk"}
```

(In the real file each question is one line.) Scores from two folders are not comparable;
compare only runs with the same `fixture_sha256`. Five questions say little: see the
limits below.

## Scans

The sets have only 7 scans, all clean. `ocr_quality.py` draws invented German, English and mixed letters in twelve
qualities and counts the words that are read right, with several languages, and time and memory.
The command is in its first lines. It takes about twelve minutes. Results: [ADR 0013](../../../../docs/adr/0013-document-parsing.md), "Scans".

## Another index of production

`DOC_ENCODER` picks one of the indexes in `backend/retrieval/doc_index.py`, with the model
from the folder that production uses:

```bash
backend/scripts/stage_doc_model.py /some/folder           # and a copy of bge-base beside it
MODELS=/some/folder DOC_ENCODER=granite-107m backend/benchmarks/munin_bench/docsearch/run.sh <tag> --both-sets
```

In C5 this gave the same result for every question as the arm chosen in C4, on both sets.
Since F6 mails (`.eml`) are read: `2026-12-29_docsearch-f6-{granite-107m,bge-base}.json`, both sets.
The two sets have 4 mails with 13 questions, all short plain text from one program, so they say little about
real mails. What moved and why: [ADR 0013](../../../../docs/adr/0013-document-parsing.md), "Mails".

## Arms

For core slice C4 the track can also run with another encoder, other chunks or a keyword
search. These are switches of the track only. Without them the track replaces nothing and tests
what production does with `DOC_ENCODER` (previous section). Results and the
recommendation are in [docs/DOCSEARCH-ARMS.md](../../../../docs/DOCSEARCH-ARMS.md).

```bash
ARM_MODELS=/folder/with/models backend/benchmarks/munin_bench/docsearch/run.sh <tag> \
  [--encoder NAME] [--chunk-tokens N] [--keywords] [--instruction]
```

| Option | What changes |
|---|---|
| `--encoder` | One of `arms.py`'s list, with the prefixes of its model card and the pooling of its own files. Needs `ARM_MODELS`. |
| `--chunk-tokens N` | Chunks of at most N tokens of that encoder, cut at a paragraph, line, sentence or word. Without it: today's 2,048 characters. |
| `--keywords` | A keyword vector beside the dense one, merged by rank ([ADR 0012](../../../../docs/adr/0012-keyword-search.md)). The service's `doc_keywords.py` holds the rules and the constants, which were fixed before the first run. |
| `--instruction` | BGE's own instruction before each question. |

Every scorecard says which arm it is (`meta.arm`) and how much text the encoder never sees
(`meta.text_lost`, by language and format).

The models are public and are fetched once, without a token. `arms.py` has the exact
revision and the licence of each. None needs code from its repository.

```bash
hf download intfloat/multilingual-e5-small --revision <revision from arms.py> \
  --local-dir "$ARM_MODELS/multilingual-e5-small" --exclude 'onnx/*' --exclude 'openvino/*' --exclude pytorch_model.bin
```

(BGE-M3 has only `pytorch_model.bin`: do not leave it out there.)

Three helpers:

```bash
# Tables, paired intervals, and choosing on one half and measuring on the other
cd backend/benchmarks && python -m munin_bench.docsearch.compare_arms --today T.json [--before B.json] ARM.json ...
# Memory and time on 4 cores. MEMORY=3g is what Lite gives the retrieval service
# --worst-moment adds two parsers at their limit, --stored-32bit saves a 16-bit model in 32 bit first
ARM_MODELS=... MEMORY=12g backend/benchmarks/munin_bench/docsearch/cost.sh --encoder NAME --chunk-tokens N
# How often C5's English test passes with more questions, if of N questions WON are won and LOST lost
cd backend/benchmarks && python -m munin_bench.docsearch.compare_arms --power N WON LOST
# The keyword arm on a throwaway Qdrant server, with two users
ARM_MODELS=... backend/benchmarks/munin_bench/docsearch/server.sh --encoder NAME --chunk-tokens N
```

## Limits

- Spreadsheets: 19 XLSX files with 42 questions in both sets, all from one generator, all small
  lists. There is no XLS or CSV file and no large export. `test_docparse_sheets.py` covers those.
- One question is worth 0.7 points overall and 1.6 points within one language. Slices by
  format have as few as 5 questions: read them as hints.
- Files are short (at most a few pages) and there are only 100. Large collections are harder.
- The files are generated, so layouts are clean. Real PDFs are messier.
- The page is in the key but not scored yet: today's search does not return one.
- Search is exact here. Production uses an approximate index, which can only be equal or worse.
