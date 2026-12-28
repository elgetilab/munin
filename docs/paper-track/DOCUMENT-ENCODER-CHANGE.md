# The encoder for uploaded documents changes (2026-12): what the paper needs

For the revision of the paper. Decision: [ADR 0011](../adr/0011-document-encoder.md) and
[0012](../adr/0012-keyword-search.md). All numbers: [DOCSEARCH-ARMS.md](../DOCSEARCH-ARMS.md).
Operation: [DOCUMENT-INDEX.md](../ops/DOCUMENT-INDEX.md).

## What changes

| | Before | After |
|---|---|---|
| Encoder | BGE-base-en-v1.5, 768d, English | granite-embedding-107m-multilingual, 384d, revision `d6cffd33` |
| Chunks | 2,048 characters, may exceed the 512 tokens the encoder reads | at most 256 tokens of the encoder |
| Search | dense only | dense and keywords, two lists merged by rank |
| Collection | `user_docs` | `user_docs_granite_107m` |

| Date | Step |
|---|---|
| 2026-12-29 | Code live (`3ab74985`), both indexes written, the old one still searched |
| open | Search switched to the new index. **Enter the date here and in paper-kit 01-SYSTEM and R8** |

## What does not change

- **The paper corpus.** Papers stay on BGE-large, 1024d, `papers_bge`, with the query prefix.
- **The router and the ranking of web results.** They keep BGE-base (`get_bge()`), whose thresholds are tuned to it.
- **Claims 1 to 5 of [PAPER.md](../../PAPER.md).** Track A searches the paper corpus or public sets. In
  the other tracks the model can call `search_user_docs`, and in some agentic runs it did (10
  mentions in the Qwen3.8 `egress=off` run, 23 in the Qwen3.6 one). They run under an account of
  their own by default (`litqa2-eval@localhost`), which holds no uploads (checked
  2026-12-29), so there was nothing to find with either encoder. No number needs a new
  run because of this change. This is reasoned from the code and the run files, not measured again.

## What to rewrite

1. **System section:** the row for user documents in the model table, and the vector database's
   collections. Both are updated in the kit (`01-SYSTEM.md`).
2. **Every sentence that says "the encoder" or "BGE" for all of Munin.** There are now three:
   papers, uploads, and router with ranking.
3. **Methods and results, if uploads are to be a result:** `05-RESULTS.md` R8. It is a new claim
   and not needed for the existing ones.
4. **Limitations:** the ones under R8 travel with its numbers.

## Not from this change, but found on the way

The kit and PAPER.md say production serves Qwen3.8-27B. Since 2026-12-07 it serves
Qwen4-35B-A3B (`qwen4-35b-a3b-nvfp4-abl`). The measured numbers stay valid for the backbone they name, but
"what production serves" and "the production backbone" are no longer true.

**Decided 2026-12-29:** the eval suite will be changed and then everything is run again. So the
old numbers and sentences are not patched one by one. For that run:

- Name the backbone, the paper encoder and the document encoder in every scorecard's header.
- Run it after the search switch above, so that one state of the system is measured.
- Keep the benchmark account free of uploads, or say so where a track needs them.
