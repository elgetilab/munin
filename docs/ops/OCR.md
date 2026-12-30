# Scanned documents

Munin reads the scanned pages of uploaded PDFs with Tesseract, called by OCRmyPDF. This covers
whole scans and single scanned pages inside a normal PDF. How it works and what it does badly:
[ADR 0013](../adr/0013-document-parsing.md), "Scans". Papers have their own, English OCR in the
paper pipeline and are not concerned.

## Languages

`OCR_LANGUAGES` names them, by [Tesseract's names](https://tesseract-ocr.github.io/tessdoc/Data-Files-in-different-versions.html)
joined with `+`. The default is `deu+eng`. The image has to contain their data, so the same
variable is used when it is built. To add French:

1. Put `OCR_LANGUAGES=deu+eng+fra` in `cluster.env` (cluster) or `.env` (Lite and Docker).
2. Build and start: `sudo ./deploy.sh retrieval`, or `docker compose up -d --build retrieval`.
3. Look: `docker logs munin-retrieval 2>&1 | grep OCR:` says `OCR: deu+eng+fra`. `/api/status` has it
   too, as `document_ocr`.
4. Read the scans that are already there again, see below. Every scan is read again, also those
   that were good: which languages a page has is not known.

A language is 1 to 5 MB in the image. Each one more makes OCR slower, and similar scripts can be
mixed up, so name only what your documents use.

With a ready-made image, make your own from it, name it in the compose file, and set the variable:

```dockerfile
FROM <the munin-retrieval image you use>
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr-fra && rm -rf /var/lib/apt/lists/*
```

**A language that is not installed** is an ERROR in the log at every start, with the name, what is
installed and what to do. Munin still starts and reads scans with the others. If none is left, the log says
that scanned documents will have no text, and uploads say that the text was not read.

## Read existing scans again

Needed once after the upgrade to 1.1.0, because scans were read in English only and single
scanned pages not at all, and after every change of `OCR_LANGUAGES`. A page keeps its old text until
there is a new one, also when it is over a limit now or OCR finds nothing on it this time.

```bash
sudo docker cp backend/scripts/maintenance/reread_scans.py munin-retrieval:/tmp/
sudo docker exec munin-retrieval python /tmp/reread_scans.py --dry-run
sudo docker exec munin-retrieval python /tmp/reread_scans.py
```

Lite, in a container of its own because the encoder is loaded a second time:

```bash
docker compose run --rm --no-deps -v "$PWD/backend/scripts/maintenance:/m:ro" retrieval python /m/reread_scans.py
```

It writes to every index that is in use (`DOC_ENCODER` and `DOC_ENCODER_SECOND`), and prints counts only.
It can be stopped and started again: what is done is not done twice. *Worked:* a second run says `Every scan is read.`
Exit code 1 means that some failed or were read only partly; run it again, and look in its log for the
reason. It goes on after the last ten pages that were read. A page that OCR fails on every time keeps the pages after it
from being read too.

Run it also when the service was restarted while it read scans, or when the time for a long file was
over. Those documents say that text or pages were "not read".

## Limits

| What | Value |
|---|---|
| At the same time | ten pages of one file, on one core. Then it is the next user's turn. A user's second file waits for the first |
| Scanned pages of one file | 300, the first ones |
| Size of a page | 50 million pixels: A4 at 600 dpi, A3 at 500 dpi |
| Time for one file | `USER_DOCS_OCR_TIMEOUT_SEC`, 4 hours without the waiting. What is read until then is kept, and the document says how many pages are missing |
| Time for one page | 120 seconds of Tesseract, then the page stays empty and the document says so |
| Memory | 1 GB for each program. Measured: 0.13 to 0.72 GB for all together |

An A4 page takes 2 to 9 seconds, and about 30 in colour at 600 dpi with paper grain. 300 dpi in grey is enough
for text and ten times faster.

The copies with the text are in `USER_DOCS_OCR_CACHE_DIR` and are deleted with the document. A copy takes about as
much room as the file, or 2 to 3 times as much for small grey scans.

## Going back

An older version keeps the text that is stored, with single scanned pages, until it reads the
document again. It reads new scans in English only. It has no limit of 300 pages, but 5 minutes for a file. It does not know the new
names of the copies: a document deleted there leaves its copy behind, with its text. After
coming back to the new version run `backfill_user_docs.py --prune-ocr-cache`, which removes copies
without a document.
