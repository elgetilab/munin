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

**Justified columns** (`flow.py`, `grid.py`). liteparse finds a table where gaps line up. In
justified text the gaps between words do that by chance, so half a page could become
`cell | cell` in a wrong order. A paragraph with two straight edges is the witness against it. If
such paragraphs stand side by side, or liteparse did not leave one whole in the text or in one
cell, the page is read again:
- The text comes in the order in which the file writes its characters. Programs that set text
  write column after column.
- A few lines count as running text if they go from edge to edge of a known column, on this page
  or the one before, and look like text: gaps as between words, or gaps that do not stand below
  each other. The rows of a table can fill a column too, but with wide gaps in line.
- Text inside a grid of drawn lines or shaded cells is never a column of the page. If the lines
  divide all rows and columns, they alone tell the cells. If not, liteparse reads the table.
- Other tables are looked for only between the running text. Where every row is one line without
  an empty cell, the gaps tell the cells. All else goes on a scratch copy of the page for
  liteparse, between filler lines from margin to margin.
- An item that liteparse put into several cells stands only in the one whose column it is in.
  This holds for every page.

All other pages are read as before. Measured on generated files, two sets with different fonts,
sizes and words. "Before" is the first version of this parser, without any of this:

| | before | now |
|---|---|---|
| 136 LibreOffice files, 2 to 4 justified columns, numbered sentences: false tables, breaks in the order | 1,120 and 9,394 | 0 and 0 |
| 80 with ragged columns | 0 and 0 | 0 and 0 |
| 288 with a table between two justified columns: rows exactly right, of 4,800 | 2,160 | 3,888 |
| of these, tables of numbers, of 1,728 | 862 | 1,718 |
| of these, ruled tables, of 1,200 | 815 | 1,143 |
| of these, tables without lines whose cells have several lines, of 1,008 | 237 | 345 |
| 192 with a ruled table of long cells, justified or ragged, page with 1 or 2 columns, of 2,304 | 1,668 | 1,940 |
| 72 with a table between ragged columns, of 1,296 | 838 | 838 |
| 240 with a table as wide as its justified column (`tabular*`), of 2,160 | 597 | 2,160 |
| 240 with such a table on a page with one column, of 2,160 | 1,889 | 1,889 |

Of the 1,032 files with a table, 16 lost rows that were right before, 59 in all. In 14 the table
has no lines, or only shaded rows, and cells with several lines. One is ruled, and in one
LibreOffice had printed text over the table. In twelve public papers no visible letter is lost
and none appears twice; before, 6,523 were repeated.

**Child process.** It imports the libraries, then gives up its rights, then reads the document
from stdin. As root it changes to an empty root folder and to uid 47013. It gets four
environment variables. No descriptor can be opened, not even in place of a closed one.
Limits: 768 MB of data (not of addresses, of which PDFium and mimalloc reserve more than a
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
Justified columns cost about twice as much as before: 300 dense pages 11 s (before 4.7 s),
and of 2,000 such pages 811 are read in the 30 s (before 1,836), with the warning `pages_cut`.
A page of 230 x 230 coloured cells with labels takes 4 s; before, it cost the whole document.

**Tried on real papers.** 1,000 papers that the parser was not built on, compared with PDFium's
own text word by word, found what generated files had not: old journals draw a rule as a line
that is wider than it is long, some scanners write the text in white below the picture of the
page, and PDFium keeps every image and font it has seen (1.3 GB for a book of 406 pages, now
0.2 GB because the file is opened anew every 25 pages). All three are fixed and tested.
A figure of 160,000 shapes needs 512 MB, so the limit is 768 MB: two children that fill it, beside
550 MB for the encoder, peak at 2.1 GB of the 3 GB that Lite has. After that only the
11 damaged files end with an error.

**Search track against the baseline.** Passage in the first five: overall 0.349 before, 0.452
now; PDF 0.243 and 0.649. The criterion "not worse for any format" is **not met** when read
strictly. DOCX fell from 0.542 to 0.521 (visible to the model 0.417 to 0.396) and scans from
0.625 to 0.500 (visible the same), one question each. In the first ten MD fell from 0.625 to
0.562. Their chunks did not change: PDFs that are complete now rank above them.

**Known limits**
- Text under a later shape and in a layer that is switched off stays in. So does clip-only
  text (render mode 7), and white text over a picture or a shape that is not a rectangle.
- A dash at a line end is ambiguous: "beta-/mercaptoethanol" loses it, "Rechen-Zen-/trum" keeps it.
- liteparse can take the header row of a table with tall equal rows for text. Nothing is lost,
  but its order can suffer.
- A file that writes justified columns line by line across the page still gives false tables
  and a wrong order. One that writes the right column first is read in that order.
- A figure with rows of labels can still come out as a table, and so can a list of contents or
  numbered formulas. Labels may stand in the order in which they were drawn.
- Ragged columns with a table between them can still have breaks: 405 in the 72 files above
  (before: 418).
- Tables without lines whose cells have several lines are mostly read wrong: 345 of 1,008 rows
  are right. If such cells are justified, they look like columns of the page.
- On a page with one column a table as wide as the text can be cut into pieces: with two columns
  about 6 of 10 rows are wrong, with more than two about 1 in 60. Nothing changed there.
- A ruled table with groups of rows between its lines is left to liteparse, and so is one on a
  page that is not read again.
- Columns narrower than 4 line heights, and columns between 4 and 8 of which fewer than three
  stand side by side, are no witness. Such a page is read as before, false tables included.
- Two justified lines whose words stand below each other can count as a table, and a table of
  two rows as wide as its column can count as text.
- A PDF page with tens of thousands of long crossing lines or shapes on top of each other takes
  liteparse longer than the limit, and it cannot be stopped. The document then has the status
  `limit` and no text.
- DOCX headers, footers, footnotes, text boxes and tables inside a cell are not read.

## Spreadsheets, as built (2026-12-29)

**Rule.** A row is taken as it stands, with its numbers, when a cell has words or a name in it (in a
table of more than 1,000 rows only when fewer than 20 rows before it had the same words). Rows of
numbers and dates are not taken: the header above is, plus a line "[N more rows are only in the
file]"; a row of more than 20 cells gives only its words, each with its column's name.

At most 100,000 characters per sheet and 200,000 per file are taken. If a table does not
fit, rows that differ from others only in their numbering (P4720, P4721) give way first, so that a
remark at the end of a long export stays. The list then says that only a
part of the rows is searchable. A chunk begins with the file name, the sheet, the title and the
header, each at most a quarter of it, and never cuts a row that fits. Search results with a
spreadsheet tell the model that the numbers are in the file.

**Still a data file.** `is_data_file` keeps deciding the size limit, the prompt text, the sandbox and
`kind`. Whether a file is read is decided by `docparse.EXTENSIONS`. The prompt text of an attached
spreadsheet has one new sentence when the file has hidden content, because code reads the original,
or when that is not known. The tool `source` refuses a spreadsheet and names `run_python`: it
would see only the kept rows and call that the full text.

**Upload.** The answer waits up to 5 seconds for the text, and for the index only if the text has at
most 5,000 characters. The rest is done after the answer (`reason: "busy"`), so a long list can be
sent to code at once. If the service restarts meanwhile, `reindex_user_docs.py` adds the file.

**Libraries.** XLSX is read from its XML with lxml, which was there already: number formats, hidden
rows and comments are needed, and python-calamine (1.2 MB) does not give them. XLS is read with
xlrd (97 KB, no dependencies, BSD, with an acknowledgment clause in its oldest part, see `NOTICE`).
CSV uses Python's `csv`. The content decides, so an XLSX called `.csv` is read.

**Left out and said so:** hidden sheets, rows (also by a filter) and columns, cells whose format hides
them, white text without a background and text of 1 point, also when it is only a part of a cell.

**Passages per file** (granite-107m / bge-base): list of chemicals 37 / 18, budget 1 / 1, plate reader
export 3 / 1, 500,000 sensor rows as CSV 14 / 7, 200 columns 17 / 11, 20,000 genes 212 / 109
(cut), 100,000 rows of numbers 1 / 1. A million empty rows take 1.6 s and give one passage.
A file that never ends stops at 30 s, with what was read so far or with no text.

**Known limits**
- A formula that was never calculated (files written by scripts) has no value and stays blank.
- Two tables side by side are read as one.
- Charts, text boxes, headers and footers and defined names are not read, nor XLSB and ODS.
- Dates in the short system format come out as 2026-02-28, and numbers without thousands marks.
- What lies beyond the limits cannot be found, not even by its exact code.
- A long list is searchable only some time after its upload: 100,000 characters of text take about
  a minute on 3 cores while two indexes are written.

## Mails (F6, built 2026-12-29)

`mail.py` and `html.py`, with Python's `email` package and lxml, both there before. A mail is a
document like a DOCX: it is searched, and its text is pasted into the prompt under the usual
limits. Code gets the file as it was uploaded, so a script can still take an attachment out.

- **One text:** subject, from, to, cc, date, the names of the attachments, then what the mail says.
  Mails that were forwarded as a file (`message/rfc822`) follow in the same way.
- **HTML goes before plain text** where a mail has both. The task asked for the opposite. Mail programs show the
  HTML, so the plain part can carry words that no reader ever sees, and it has lost the rows of the
  tables. The plain part is taken when the HTML has no text. When most words of the plain part are not in
  the HTML ("Please view this mail as plain text"), it is still left out, but Munin says so (`other_text`).
- **Nothing is fetched.** Pictures, styles and links are never opened, and the child has no network.
- **Text a person cannot see** counts under the same reasons as in PDF and DOCX, also when a
  `<style>` rule hides it. What is not understood hides nothing; the ways to hide text that are not
  recognised are listed below.
- **Tables** keep their rows. A table that only places things on the page is read as text.
- **Attachments** are named, not read. The names are in the text, so they can be searched, and in the stored
  header (`attachments`, `attachment_names`), so the upload line and the list say "This mail has 2
  attachments that were not read: a.pdf, b.xlsx." Munin's own line above the text in the prompt
  gives only their number: the sender chose the names, and there they would read like words of
  Munin. The model has them from the text. Pictures shown in the text are named there, not
  counted: most are logos.
- **Who, when and about what** is the `heading` of every block. `doc_chunks.by_message` cuts each
  message of a thread on its own and puts that line before every passage that does not say it
  itself. So a hit shows it with both indexes, without a new field. An older mail below the answer
  is recognised by the header lines that Outlook and others write, or by a line with a date and a
  colon above a quote. Where answers stand between quoted lines nothing is divided. After 500 messages
  in one mail the rest is cut like one text, without that line: each message makes a passage, and
  a small file could make tens of thousands.
- **Quoted text stays.** Twenty answers bring the first mail twenty times. No rule was found that is simple
  and never removes the only copy.
- **Encrypted mails** say so, and only their header is read. So does a mail whose text is packed into its
  S/MIME signature. This is also a line of the text, because a search hit and the `source` tool show nothing else.
- **Character sets** often have the wrong name. A name is taken for the larger set that programs
  mean by it (`gb2312` for GB18030, `shift_jis` for cp932), and single broken letters do not change the set.
- **Size limit** 100 MB as for data files, because the attachments are inside. Their content is cut
  out before the mail is taken apart: 97 MB take 0.6 s and about 300 MB of memory.

**Search track.** Of the 13 questions about mails, 13 answers are in the index (before: 0) and 11 are among the
first ten passages, with both encoders. These are only 4 mails, written by one program, all short plain
text. HTML, threads, attachments and damaged mails are tested on invented mails in
`test_docparse_mail.py`, built the way common programs write them. No real mail was tried.
"No other format gets worse" is **not met** when read strictly, on both sets together:

| Encoder | Lost | Why |
|---|---|---|
| granite-107m | ds015 (PDF), first five and first ten | "Are domestic flights reimbursed for business trips?": the mail about a rejected travel claim is a new hit on the same subject and takes place 2. That alone costs the right passage one step of its score. It had the same score as 11 passages of two files whose names share a word with the question, and stood first among them, so now all 11 are above it: place 5 to 17, its file 2 to 3 |
| bge-base | en2-109 and en2-111 (PDF), first five | two mails, about travel money and a guest, stand above: place 4 to 6 |
| bge-base | en2-282 (TXT), first five | one mail stands above: place 5 to 6. A file name is asked for, which this index finds badly |

In return a DOCX question came into the first ten with granite-107m, and with bge-base the model sees the
answer to three more DOCX questions. All other formats have the same passages as before.

Two files also left the first ten files with bge-base, because mails stand above them now (place 10 to 12). Their right passage was
not among the first ten before either: en2-274 (TXT, both sets) and ds064 (DOCX, first set alone).

**Open, for the search and not for mails:** many passages of one file can have equal scores, and
any new file above such a group can push a good hit out of the first ten, as in ds015.

**Known limits of mails**
- Addresses behind links are not in the text, as in DOCX.
- Text that is only in the plain part of a mail with HTML is not read. Munin says so only when most of the
  words are missing, so a single added sentence goes unnoticed.
- Hidden text is not recognised when it is hidden by its place, by layers, `clip`, `transform`, `mso-hide`
  (only Outlook hides it), a colour in `hsl()` or in percent, the colour of a picture, or
  a rule inside `@media`. If such a rule sets a background, white text of that mail counts as visible.
- An attachment is not cut out first when it is stored without base64, or when it is plain text or HTML
  and only its name shows that it is an attachment. 80 MB of it were read, 95 MB ended with `limit`.
- Outlook's own format inside a mail (`winmail.dat`) is an attachment. So is an invitation (`text/calendar`).
- Header lines above older mails are known in English, German, French, Spanish, Italian and Dutch.
- What a mail asks for reaches the model like the text of any document. Nothing in the prompt
  says yet that such text is no instruction: that is B9, which has to include mails.

**What later slices can use.** F2: `mail._read` is the one place where a part is found to be an
attachment. Its bytes are in the part, but `_without_content` removes them first, so F2 has to keep those it
wants to read, within the memory of the child. MSG can fill the same fields and use `_Reader.body`
and `html.read`. G3: a connector can store each message as an `.eml` and gets all of this. Threads across
several files are not joined, and `Message-ID` and `References` are not kept.

## Scans (C6, built 2026-12-29)

`doc_ocr.py` has the languages and the one OCRmyPDF command. How to add a language, read old scans again,
and the limits: [OCR.md](../ops/OCR.md). `docparse/pdf.py` says which pages are scans, `document_store.py` puts their text in.

- **What is a scan:** pictures over at least 80 percent of the page, fewer than 100 letters that show, and fewer
  than 20 unseen ones, because more would be the layer of an earlier OCR. This is asked while the page is parsed anyway. A figure page
  has margins, an empty page has no picture. In a file without any text every page with something on
  it counts, because some programs print letters as drawings. A picture that fills a page is read too; four
  invented ones gave no text or a few axis numbers.
- **Only these pages** are read. The text of all others stays as it was. On a scanned page the file's
  own words, a stamp or a page number, stay too, unless OCR read them as well.
- **The page is drawn anew** (`--force-ocr`), so that it can be straightened and turned. Without that, a page that
  leaned 2 degrees to the right lost half its lines, and one on its side everything. The copy is only for the
  parser: the user's file does not change. A short note that is upside down stays unreadable, because Tesseract
  needs many lines to be sure.
- **Ten pages at a time, one core.** Then the next user has a turn. Each portion goes into the copy, so what
  is read stays when the time for the file is over, OCR fails on a later page or the service stops, and the
  next try goes on from there. Two jobs were nearly twice as fast and took twice the memory, up to 2.5 GB
  for an A3 page at 600 dpi. Lite has 3 GB for the whole service.
- **A page keeps its old text** until there is a new one: when OCR fails, when it is beyond the 300 pages
  or too large, which the version before did not limit, and when OCR finds nothing on it this time.
- **The copy** is kept under the hash of the file, the languages, a version and the last page read. The stored text says with
  what it was made (`ocr_by`), which is how `reread_scans.py` finds what is out of date. The parser's version
  was not raised: other documents do not change, and raising it would read all of them again.
- **The model is told**, in an attachment, in `source` and in the results of `search_user_docs`, when OCR is still
  running, failed, found nothing on some pages or left some out.

**How well.** Invented letters, two pages for each kind, `ocr_quality.py`. Share of the words that
are right and in the right order:

| | eng | deu | deu+eng |
|---|---|---|---|
| German, all 12 kinds | 0.696 | 0.929 | **0.930** |
| English, all 12 kinds | 0.944 | 0.939 | **0.943** |
| Mixed, all 12 kinds | 0.819 | 0.934 | **0.935** |
| German / English, 75 to 300 dpi | 0.75 / 1.00 | 1.00 / 1.00 | 1.00 / 1.00 |
| German / English, 2 degrees, or on its side | 0.75 / 1.00 | 1.00 / 1.00 | 1.00 / 1.00 |
| German / English, 5 degrees | 0.36 / 0.77 | 0.44 / 0.76 | 0.44 / 0.76 |
| German / English, two columns | 0.58 / 0.84 | 0.79 / 0.84 | 0.79 / 0.84 |
| German / English, two columns, 1.5 degrees | 0.70 / 0.73 | 0.94 / 0.72 | 0.94 / 0.72 |
| German / English, bad copy | 0.74 / 0.99 | 1.00 / 0.98 | 1.00 / 1.00 |

German beside English does not make English scans worse beyond single words. German adds 3 MB to an image of 10 GB.

**Time and memory** for an A4 page with deu+eng, one core of a fast desktop processor. Paper grain, which every
real scan has, costs more than anything else:

| | clean | with paper grain |
|---|---|---|
| 300 dpi grey | 2.0 s, 133 MB | 3.1 s, 140 MB |
| 300 dpi colour | 3.2 s, 192 MB | 8.9 s, 251 MB |
| 600 dpi grey | 4.2 s, 265 MB | 8.8 s, 278 MB |
| 600 dpi colour | 7.6 s, 720 MB | 31.9 s, 462 MB |

So 300 pages take from 10 minutes to 2.7 hours, and all of them fit into the 4 hours for a file. On a slower
processor the worst kind may not.

**Search track.** 463 questions, both encoders: every question has the same result among the first five
and first ten as before, the 26 about scans too. With bge-base three scans fell further down, all beyond place
ten already. The scans of the sets are clean, and most questions about them do not depend on umlauts.

**Known limits of scans**
- No real scan was tried.
- A page that OCRmyPDF fails on every time keeps its portion and the pages after it from being read. The document says how many.
- Pages that lean by 3 degrees or more are not always straightened, and then half of the text is missing.
- Two columns: the words are right, but a paragraph can stand in the wrong place.
- Tables come out as lines or in pieces, seldom as one table. **A decimal comma can be lost**: `12,4` became `1254`
  in one of four invented tables, other numbers `15.1` or `13;7`. Nothing marks such numbers.
- A page with a picture over less than 80 percent, or with a scan and over 100 letters of its own, is not read.
- A bad text layer of an earlier OCR stays.
- OCRmyPDF, Ghostscript and Tesseract run with little environment and with limits on time and memory, but as the
  user of the service and not in the locked child. That was so before.
