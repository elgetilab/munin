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

- The child process still shares the service's network access.
- Papers uploaded as documents no longer go through GROBID, unless the baseline shows a
  loss.
