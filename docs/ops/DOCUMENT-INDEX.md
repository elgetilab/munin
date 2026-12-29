# The search index of uploaded documents

An index is a Qdrant collection together with the encoder, the chunks, the keywords and the
stored fields it was made with. `backend/retrieval/doc_index.py` lists them:

| `DOC_ENCODER` | Collection | What it is |
|---|---|---|
| `bge-base` (default) | `user_docs` | English encoder, chunks of 2,048 characters, no keywords |
| `granite-107m` | `user_docs_granite_107m` | multilingual encoder, chunks of at most 256 tokens, keywords ([ADR 0011](../adr/0011-document-encoder.md), [0012](../adr/0012-keyword-search.md)) |

`DOC_ENCODER` is the index that is searched. `DOC_ENCODER_SECOND` names one that is written
too but not searched; empty means none. Retrieval does not start when a collection was made
with something else than its name says, or when the model of a named index is missing.
`GET /api/status` shows both under `document_index`.

## What can go wrong, and what then

| Event | Result |
|---|---|
| The second index does not take an upload | The upload works. The log names the document. `reindex_user_docs.py` adds it. |
| The searched index does not take an upload | The upload fails with an error. The file stays, and `reindex_user_docs.py` adds it. |
| A document is deleted | Its record is marked first, then every index is cleaned, also one that is not configured. What an index did not take is removed at the next start. |
| It is deleted while something writes it | The writer looks at the record again afterwards and removes its points. |
| The search fails | The model gets an error text, not an empty result. |

## Moving to the other index

The steps are for the reference deployment, with `bge-base` in use, and run in the folder
`backend`. *Lite and Docker* below has the other commands. Each step can wait for days before the next one.

**1. The model.** 0.45 GB, public, at a pinned revision, compared with stored hashes, and
stored in 32 bit (from the published 16-bit file each start would need more memory). The
service never downloads it.

```bash
sudo ./deploy.sh models
```

*Worked:* `granite-107m: complete in /opt/munin/data/models/granite-107m`. *Back:* delete that folder.

**2. The new version, with nothing switched on.**

```bash
sudo docker tag munin-retrieval:latest munin-retrieval:before-c5
sudo ./deploy.sh retrieval
curl -s localhost:8080/api/status | jq .document_index
```

*Worked:* `"searched": "user_docs", "also_written": []`. *Back:* tag the old image as `latest` and
`docker compose --profile rag up -d --no-build retrieval` in `/opt/munin/docker`.

**3. Write the second index too.** Add this line to `cluster.env`, then deploy retrieval again:

```bash
DOC_ENCODER_SECOND=granite-107m
```

*Worked:* `also_written` names `user_docs_granite_107m`. From now on uploads, deletions and project
changes reach both. The user waits for both encodings, about a third longer: a text file of 192,000
characters on 3 cores took 68 seconds with the old index and 86 to 92 with both. Once the old
index is dropped (step 6) it is 20 seconds.
*Back:* remove the line and deploy again. Then uploads go into the old index only.

**4. Fill it.** Beside the running service. It can be stopped and started again at any time.
The first line is needed again after every deploy, because that makes a new container.

```bash
sudo docker cp scripts/maintenance/reindex_user_docs.py munin-retrieval:/tmp/
sudo docker exec munin-retrieval python /tmp/reindex_user_docs.py --dry-run
sudo docker exec munin-retrieval python /tmp/reindex_user_docs.py
sudo docker exec munin-retrieval python /tmp/reindex_user_docs.py --check
```

Measured on 4 cores: 500 text documents with 16,000 old points in 15 minutes, 1 GB of memory
beside the service. Documents that have to be read first (PDF, DOCX) take longer.

*Worked:* the last one ends with `Everything is in place.` and exit code 0. It lists by id what is
missing, incomplete, in the wrong chat or project, or left over. If a document was not read because the
parser was busy, or failed, run it again. If files of nobody known are listed, the last line says so
instead; the exit code is 0, because they were not searchable before either.

*Back:* nothing to undo. The old index is repaired too: a document that is missing or damaged there is
written again from its file, or from the other index once that has the whole text. Points
that are the only copy of a text are never replaced.

| Document | What happens |
|---|---|
| With a file and stored text | The stored text is used, nothing is read again. A scan's OCR text is there too. |
| With a file, not stored yet | It is read once and the text is stored. |
| Without a file, or no longer readable, but with points | Its text is put together from the old passages. Page and position are then unknown. |
| The same, but some of the old passages are missing | The rest goes into the new index. `--check` keeps listing the document in both (`incomplete`, `made from incomplete passages`) and exits with 1: what is missing exists nowhere. If only such lines are left, switching loses nothing more. |
| Without a record, held by two users | Each user's points are moved for that user. |
| Without a record and a file, and not in the searched index | Left alone and listed, see below. |
| Points under another user than the record names | Left from a move of user keys that missed an index. Removed where the owner has the whole document. |
| Of a user who is not known | Listed. `backfill_user_docs.py --email` can add it. |
| Spreadsheet (XLSX, XLSM, XLS, CSV, TSV) from before it was searchable | It is read once and goes into every index that is written. |
| Picture, other data file, scan without OCR text | Counted. `reread_scans.py` reads scans ([OCR.md](OCR.md)). |

Chat and project come from the document's record, otherwise from its old points. So do not remove
the old collection before `--check` is clean.

**Spreadsheets after the switch.** The version that made them searchable reads new uploads by
itself. For the ones already there run the commands of step 4 once after its deploy. `--dry-run`
lists them as `missing`. A version from before it still finds and deletes what was indexed; it only
stores new spreadsheets. Run the script again after coming back.

**No record, no file, and not in the searched index.** Two users held this id, so its deletion could
leave no mark, and one index missed it. The user does not see the document. If it was deleted, remove
the id from the index that still has it, then run the script again, which puts the other user's copy
back:

```bash
sudo docker exec munin-retrieval python -c "
from database import get_qdrant
from qdrant_client.http import models as m
get_qdrant().delete('user_docs_granite_107m', m.Filter(must=[
    m.FieldCondition(key='document_id', match=m.MatchValue(value='doc_...'))]))"
```

**5. Switch.** In `cluster.env`, then deploy retrieval:

```bash
DOC_ENCODER=granite-107m
DOC_ENCODER_SECOND=bge-base
```

*Worked:* `searched` names `user_docs_granite_107m`; ask for a word from a document of your own.
The old index is still written, so nothing is lost by going back.
*Back:* swap the two values and deploy again. No migration is needed; run `--check` to be sure.

**6. Later, drop the old index.** Remove `DOC_ENCODER_SECOND`, deploy, then:

```bash
sudo docker exec munin-retrieval python -c "from database import get_qdrant; print(get_qdrant().delete_collection('user_docs'))"
```

After this there is no quick way back: the old index would have to be filled again by steps 3 to 5
with the names swapped, which works, but documents without a file then come from the joined passages.

## Mails from before

Since 1.1.0 a mail (`.eml`) is a document. One that was uploaded before was stored as a data file. After the
update nothing happens to it by itself: when it is attached again the model gets its text, but
the search does not find it. To put all of them into every index that is written, run step 4 once:
`--dry-run` names them (`missing, from: file`), the run writes them, `--check` ends with `Everything is
in place.` Chat and project come from the record.

*Back:* start the older image. Tried on Qdrant 1.16.3 with both indexes: it starts, still finds the mails
that are in the index, and deletes them from both. It treats an attached mail as a data
file again and stores new ones that way, so run step 4 again after the next update.

## Going back further

**Going back to an older version of Munin** with the new collection present: an older version
does not clean it when a document is deleted. Versions with document records (after 1.0.0) mark
the deletion, and the next start of the new version cleans up. Version 1.0.0 leaves no mark:
delete the new collection before you go back that far.

## Lite and Docker

The same steps, from the repo root, with the settings in `.env`:

| Step | Command |
|---|---|
| 1 | `sudo backend/scripts/stage_doc_model.py .runtime/data/models` |
| 2, 3, 5 | `docker compose up -d --build retrieval` |
| 4 | `docker compose run --rm --no-deps -v "$PWD/backend/scripts/maintenance:/m:ro" retrieval python /m/reindex_user_docs.py` |

`.runtime` is the usual `MUNIN_ROOT`; the model belongs into its `data/models`. Step 4 uses a
container of its own here, because it loads the encoder a second time and Lite's service has
only 3 GB. That needs about 1.5 GB more on the machine while it runs. A host
without internet: fetch the files elsewhere and add `--from FOLDER`.

A new install without documents can set `DOC_ENCODER=granite-107m` from the start, after step 1.

## Moving data between hosts

[lite-merge.md](../install/lite-merge.md) copies chats, files and points. `fetch_lite_state.sh`
fetches every document collection into a file of its own.

- **Same index on both sides:** import it as described there.
- **Different indexes:** `merge_state.py qdrant` refuses to mix them. Import the points into a collection
  of *their own* name (`--collection`, with `--create-collection` if it is missing), then
  run `reindex_user_docs.py` on the target. It fills the target's index from the
  files, and from the imported points where there is no file. Import before the first
  `--check`, as chat and project of older documents exist only there.
