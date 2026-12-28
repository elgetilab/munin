# 0013: Uploads get their own parser, in a separate process

- Status: **proposed**
- Date: 2026-12-27
- Slices: C3, C6, F1, F2, F6

## Context

The upload parser is also the paper reader. It turns a PDF into one line of text. Nothing
extracted is stored, so each use parses again. Parsing runs inside the main service with no
page or time limit. Once PDFs keep table rows, the guard for numeric tables would hide them
from the prompt.

## Decision

- New `docparse` package with one interface: file in, positioned blocks and metadata out.
  Papers keep GROBID and today's functions, unchanged.
- It runs in a child process with memory, CPU, page and time limits, a reduced environment
  and an unprivileged user. It can be killed.
- Blocks are stored in their own tree, with the parser version, and deleted with the
  document. The document's own folder must keep holding exactly one file.
- **Searchable and pasted into the prompt are separate properties.** A spreadsheet is
  searchable by names, headers and text. Its numbers stay in the sandbox.
- The PDF library is a small CPU one, chosen on the baseline files. No GPL or AGPL
  library is added.

## Alternatives

- **Improve `_extract_pdf`.** Changes paper answers and benchmark results.
- **Parse in the sandbox.** Better isolated, but tied to a conversation, which an upload
  may not have, and without OCR.
- **A separate container.** Stronger; the next step if the child process is not enough.
- **Docling.** Its technical report gives 2.4 to 6.2 GB of memory, too much for Lite.
  Possible as an option later.

## Consequences

- The child process still shares the kernel with the service. It cannot open a socket or a
  file.
- Papers uploaded as documents no longer go through GROBID. On the baseline files every
  PDF answer is in the index now; with GROBID 6 of 37 were not.

## As built (2026-12-28)

**Library.** liteparse says which text belongs to which block, cell and place in the order.
PDFium (pypdfium2) gives the characters and says for each text object whether a person sees
it. Tried on the baseline files:

| | pypdf | pdfplumber | liteparse | liteparse with PDFium |
|---|---|---|---|---|
| Table rows exactly right, of 154 | 0 | 154 | 113, the rest with marks | 154 |
| Borderless table | no rows | not found | right | right |
| Two columns | by line in some files | by line | right | right |
| `a>b` | right | right | `aftb` | right |
| 300 pages with 300 tables | 1.0 s | 12.6 s | 2.8 s | 3.4 s |
| Answer visible to the model, PDF | 0.541 | 0.486 | | 0.541 |
| Passage in the first five, PDF | 0.568 | 0.541 | | 0.649 |

liteparse is young, so both are pinned exactly. If it fails on a page, the text comes from
PDFium alone, without tables. Licences: liteparse Apache-2.0, with PDFium (BSD-3), Tesseract
(Apache-2.0), Leptonica (BSD-2) and permissive Rust crates inside; pypdfium2 BSD-3 or
Apache-2.0. `NOTICE` names them.

**Child process.** It imports the libraries, then gives up its rights, then reads the document
from stdin. As root it changes to an empty root folder and to uid 47013. It gets four
environment variables. No descriptor can be opened, not even in place of a closed one.
Limits: 512 MB of data (not of addresses, of which PDFium and mimalloc reserve more than a
gigabyte), 40 s CPU, 45 s in all, 2,000 pages, 20 million characters, 64 MB of output. After
30 s it returns the pages it has. Two children run at once, one per user. An upload waits
30 s for a place; after that the document is read in the background. What the child returns
is checked, and its form is flat, so it cannot grow in the service's memory.

**Text a person cannot see** is judged per text object in a PDF and per run in a DOCX. If a
part of a PDF object shows, each character is judged. The reasons are `invisible`, `colour`,
`tiny`, `outside`, `clipped` and `transparent`. The code in `pdf.py` and `word.py` has the
rules, `test_docparse.py` the cases that must stay and must go. Unclear text stays.

**Storage.** `user_docs_parsed/<user hash>/<document id>.parsed`: a JSON header, then a line
per block. A failure is stored too; `busy` and a failed start are not. A document without a
stored text is parsed when it is needed. An older result with text is kept until
`reparse_user_docs.py` runs.

**Measured** with 2 CPUs in 3 GB: 300 pages with tables 1.2 s and 47 MB, 2,000 pages 9 s
and 83 MB, two of those at once 10 s and 85 MB each, an 18 MB text file 0.6 s and 144 MB.

**Known limits**
- Text under a later shape and in a layer that is switched off stays in. So does clip-only
  text (render mode 7), and white text over a picture or a shape that is not a rectangle.
- A dash at a line end is ambiguous: "beta-/mercaptoethanol" loses it, "Rechen-Zen-/trum" keeps it.
- liteparse can take the header row of a table with tall equal rows for text, and justified
  text of a scan for a table. Nothing is lost, but its order can suffer.
- A PDF page with tens of thousands of long crossing lines takes liteparse longer than the
  limit. The document then has the status `limit` and no text.
- DOCX headers, footers, footnotes, text boxes and tables inside a cell are not read.
