# Core implementation plan

How [CORE-PLAN.md](CORE-PLAN.md) gets built in this repo. Written 2026-12-27 against
commit `061d5bc1`, after eight separate reviews of the plan against the code. Line
numbers are from that commit. Decisions are in [adr/](adr/README.md); all of them are
**proposed** until the owner accepts them.

Status 2026-12-27: A1 is built and deployed. A2 is built and merged; the
image job has not run yet, because it runs on a release tag. A3 is built. Nothing else is
built yet. Questions 1 to 3 below are answered.

## Summary

The plan fits the repo. Its goal, ground rules and most of its facts hold. Four things
change how it is built:

1. **Releases come first.** Upgrading from v1.0.0 is not safe today, and the extension
   interface is a promise that needs a version to attach to.
2. **Document work shares one foundation.** Search, parsing and sharing all change the
   same stored data. The access check, the parsed text and the stored fields are
   settled once, so documents are re-indexed once.
3. **Model evals cannot gate every step.** The user-failure track only resolves large
   changes. Exact comparisons of prompts, schemas and routes block a merge; model evals
   advise ([ADR 0004](adr/0004-regression-evidence.md)).
4. **Most items are several branches.** The 13 items (plus 0, 1a and 1b) become the
   slices below.

## What the review corrected

| CORE-PLAN says | The code says |
|---|---|
| The served model is Qwen3.8; check that prefix caching works | Production runs Qwen4-35B-A3B. All three `qwen4-*.env` profiles set `--enable-prefix-caching`, and service logs show hit rates of 68 to 75% over all requests. The rate for follow-up turns alone is unknown. The prefill figures need measuring again. |
| Skills are off unless `MUNIN_SKILLS=on` | True of the code default. Compose sets them on (`docker-compose.yml:367`). |
| Run extensions before `verify_dispatch_registry()` and they are covered | That check compares names only. Argument validators (`mcp/executor.py:64`), disabled tools (`mcp/schemas.py:1461`) and the `tool_search` index are built at import. A tool added later runs without argument checks. |
| Unmarked tools count as write, and writes need approval | Every plot and plan update would then ask. Three effect levels are needed ([ADR 0006](adr/0006-tool-effects-and-gate.md)). |
| Move plan, sources and time behind the history | Several supported chat templates reject a second system message. This text has to go inside the new user message ([ADR 0009](adr/0009-prompt-layout.md)). |
| Split the router from `get_bge()` | It also serves Notion search (`main.py:400`) and, without a corpus, paper and web ranking (`database.py:396`). Documents get their own encoder instead, and `get_bge()` stays as it is ([ADR 0011](adr/0011-document-encoder.md)). |
| Derive the vector size and refuse a mismatch | Two different 768-dimension models pass a size check. The encoder's name has to be compared. |
| Fix `_extract_pdf` | `source` uses it for paper full text (`mcp/tools/source.py:309`). Changing it in place changes paper answers. The same goes for `chunk_text`, used by `build_chunk_index.py`. |
| 20 German and 20 English questions | One question is then worth 5 points. About 140 are needed. |
| One "who may read" list for every path, delete included | A reader could then delete a shared file. Reading and managing are separate rights. |
| Group sharing is a retrieval change | Retrieval never receives group membership. Auth and the gateway change too. |
| `MUNIN_PACKS=science` | Lite wants literature tools without a corpus; other editions want neither. Two packs are needed ([ADR 0015](adr/0015-packs.md)). |
| Split out the generic check "this link was never returned by a tool" | No such general check exists. There is one for artifact links and one for paper links. A general one would be new behaviour. |
| The backend is mostly ready for embedding | True of retrieval. The gateway, blocking of users and the web UI's root paths are not. |
| `munin_bench` as a released package | It has no packaging, and [RELEASE-PLAN.md](RELEASE-PLAN.md) decided against pip packages. Editions run it from the pinned source tree. |
| Core suites must pass for every edition | [REVIEW-LOOP-PLAN.md](agent-track/REVIEW-LOOP-PLAN.md) says the user-failure cases are not a CI gate. This holds for the deterministic suites only. |

## Slices

Size: S, M or L, by how much code and testing it takes, not by calendar time. One slice
is one branch. "CP" is the CORE-PLAN item.

### Phase A: ground to stand on

| Slice | CP | Size | Needs |
|---|---|---|---|
| **A1** Account lifecycle hardening | new | S | |
| **A2** Safe upgrade and release line | 12 | M | |
| **A3** Document-search baseline | 0 | M | |
| **A4** Baseline and noise reference on the current model (done) | new | S code, long runs | |
| **A5** Nothing leaves without the user (done) | new | S-M | |

**A1.** Small fixes in `frontend/auth` and `frontend/gateway` that must exist before any
access right refers to a user or group. The details are with the owner, not in this
public file. *Done when:* the tests written for each fix pass and it is deployed.

**A2.**
- Moving from address keys to numeric user keys is automatic in auth
  (`migrate_user_key_v1`), but chats, documents, keys and usage move only through
  `scripts/maintenance/converge_emails.py`. INSTALL.md's upgrade step does not mention
  it. Add one upgrade command that runs it for both sides, with a dry run, and have
  retrieval report data that is still under old keys.
- One version (`backend/retrieval/version.py`), shown in `/api/system`. Add an "Unreleased" section and a "For
  downstream editions" section to CHANGELOG.md. Run CI on tags.
- Publish images for each release tag from CI, after a licence and content check
  ([ADR 0001](adr/0001-pinning-munin.md)). Compose can use them or build locally.
- Give each store a schema version ([ADR 0003](adr/0003-migrations.md)).
- Mark which parts of BACKEND-API.md are public contract
  ([ADR 0002](adr/0002-public-contract.md)).

*Done when:* CI upgrades a synthetic v1.0.0 data set and every user still sees their
chats and documents.

**A3.** New track `backend/benchmarks/munin_bench/docsearch/`.
- It calls the real upload and search functions against an in-memory Qdrant and a
  temporary folder, so it never touches production data. The review tried this and it
  works.
- About 60 German, 60 English and 20 cross-language questions over about 100 synthetic
  files, tagged as exact term, paraphrase, file name or table.
- The answer key is quoted text plus file and page, never chunk numbers, so scores
  survive a new chunker.
- Report Recall@5, Recall@10 and MRR per file and per passage, per format, and "answer
  still visible after truncation". Tool results are cut to 8,000 characters
  (`tool_result.py:36`), so a found passage can still be lost.
- XLSX, PPTX and mail score zero today. That is the correct baseline.

*Done when:* the scorecard is committed, with its copy in `docs/paper-kit/scorecards/`.

*Result (2026-12-27, `2026-12-27_docsearch-baseline`):* a passage with the answer is among
the first five for 35 percent of the questions, and the model still sees it for 30 percent.
- Cross-language search does not work: 0 of 19. German is well behind English (30 against
  50 percent). This is what C2 to C5 have to change.
- GROBID loses text in PDFs that are not papers: the opening paragraph and whole tables of
  contracts, orders and rules (6 of 37 PDF answers). pypdf reads all six. C3 must not rely
  on GROBID alone for uploads.
- Five passages of 2,048 characters do not fit into the 8,000 character limit. That costs
  5 points, and C7 can win them back without a new encoder.

*Added 2026-12-27, ahead of C4:* the track also runs on a folder of one's own files and
questions (`FIXTURES=... OUT=... run.sh`, layout in the track's README), so C4's arms can be
compared on other kinds of documents. The scorecard keeps that folder's path and file names
out. The default run is unchanged: its `per_query` is identical to the baseline.

**A4.** The user-failure noise reference has no run on Qwen4. Record two groups of three
same-code runs, with `--no-egress`. Preferred: serve the model as a SLURM job on the second
node, so runs do not compete with users or wait for the evening window. First check that
it matches production (weights, context window, sampling, vLLM version), because a noise
reference from a different setup is not one. Otherwise use the evening replay window. Make `certify` fail
when a required metric is missing; today that passes. *Done when:* `noise_reference.json`
has a Qwen4 set.

Status 2026-12-27: `certify` is done (`--partial` for scorecards with some tracks only).
The second node can stand in for production: same checkpoint (checksums), same vLLM
build, same arguments (two GPUs, 262,144 window, 8 requests), a KV cache of 2.13M tokens
against 2.14M, 193 against 187 tokens per second. It takes both GPUs; one GPU only
allows a 65,536 window. A test instance uses it with
`deploy.sh instance up <slug> --name <n> --vllm-url URL --serve tp2`, and
`benchmarks/scripts/noise_reference.sh` drives the six runs.

*Result (2026-12-27, `2026-12-27_full-a4g1-r1` to `a4g2-r3`):* done, all 111 cases in every
run, no infrastructure errors.
- The two groups pass 35.7 and 34.0 cases on average; single runs range from 31 to 38. The
  comparison calls that "within noise", as it should for identical code.
- With this set, three runs against three must differ by about 8 passed cases before the
  difference counts, or by about 23 of 349 rubric points. One run against one says little.
- With only two Qwen4 groups, the drift between batches still rests on the older sets.

Found on the way: only the vLLM start scripts set `VLLM_MAX_CONTEXT`. After every
`deploy.sh retrieval` on the large window, chats kept 60,000 tokens of context instead of
256,608 until the next 06:00 start. `model-env.sh` now sets it for every caller.

**A5.** Text from files and web pages can contain instructions, so what an answer or a tool
can reach must not depend on the model's judgement. Done and deployed 2026-12-28:
- Replies load images only from Munin. An outside image is a link.
- A link that neither the user nor a tool brought in shows its full address and asks before
  it opens. One that came only from a file says so.
- `source` and `web_fetch` share one check (`unknown_address` in `mcp/tools/web.py`). The
  assistant's own text, and tools that return it, do not make an address known.
- The chat page has a Content-Security-Policy, `frontend/caddy/chat-csp.caddy`. The browser
  tests run under it.

A tool added later that requests an address the model names has to call the same check.

### Phase B: extensions and prompt

| Slice | CP | Size | Needs |
|---|---|---|---|
| **B1** Extension loading | 1 | M | A2 |
| **B2** Core prompt file and domain block, same output | 7 | S | |
| **B3** Measure the prompt cache | 1a | S | a vLLM restart |
| **B4** Cheap prompt stabilisers | 1a | S | B2, B3 baseline |
| **B5** Changing context moves to the new message | 1a | M | B4, A4 |
| **B6** Stable tools, larger trims | 1a | M | B3, A4 |
| **B7** Outside test cases, configurable judge | 9 | S-M | |
| **B8** Sample edition in CI | 12 | S | B1, B7 |
| **B9** Text from outside is marked, with its own test cases | new | S code, runs | B2, B7, A4 |

**B1.** ([ADR 0005](adr/0005-extension-loading.md)) Built 2026-12-28; how to use it:
[EXTENSIONS.md](EXTENSIONS.md). The effect mark is enforced since D3.
- New `munin_ext.py`, the only module an extension may import.
- `mcp/_dispatch.py` gets one `add_tool()` that rejects duplicates, honours
  `MUNIN_DISABLED_TOOLS`, checks the schema and fills the catalog and the validators
  together. The `tool_search` index is built on first use.
- Startup order becomes core hooks, extensions, personas, verification. Personas load
  first today, and one that gates an extension's tool would be skipped.
- Tool lists that would misjudge an extension tool read its metadata instead:
  `claim_audit.py:40`, the artifact lists in `chat_service.py` and `turn_results.py`, and
  `artifactDisplay.ts:169` in the web UI.
- An extension can mark a tool resident and add router examples. A tool the model must
  first search for is often never used (TOFIX.md section 1).
- `MUNIN_EXTENSIONS`, `MUNIN_DISABLED_TOOLS` and `MUNIN_SKILLS_PATH` pass through the
  base compose file.

*Done when:* a sample extension in `tests/` adds one tool and one hook with no other file
changed; broken, duplicate and disabled ones behave as specified; and with no extensions
the tool schemas and capabilities block are byte-identical to before.

**B2.** The general rules are already identical in all three personas; `personas.py`
splits at fixed markers. Store them once and join them at load.
([ADR 0010](adr/0010-core-prompt.md)) *Done when:* the persona hashes in
`test_persona_render.py` do not change.
Built 2026-12-28: `backend/retrieval/core_prompt.txt` holds the core rules and ships in the
image; a persona file holds `params.domain`, or a complete `params.system` as before. The
nine pairs the router can compose are byte-identical to before. A missing or damaged core
file stops the start. Retrieval and the persona files must be deployed together. Found
on the way: six test files, `test_persona_render.py` among them, were imported in CI but
never run, and its hashes were out of date. They run now, and `run_suite.py` refuses such a
file.

**B3.** Add `--enable-prompt-tokens-details` to the vLLM start scripts, keep
`cached_tokens` in `usage_tracker.py`, and show the cached share per call on the
dashboard, first call and later calls apart. A missing figure is "unknown", not zero.
Collect a baseline before B4. This also answers the open question in the weighted-quota
decision (DECISIONS.md, 2026-12).
Built 2026-12-29, without a store change: the counter `munin_prompt_cache_tokens_total` in
Prometheus and two charts on the Metrics tab. `/v1` requests are counted apart. vLLM before
0.33 leaves the figure out when nothing was cached, so there a cold call is "unknown" and
the share reads too high. Open: figures from production. A baseline from before B4 needs B3
to be deployed first, on its own.

**B4.** Date instead of minute. Drop the handoff note when both profiles carry the same
name. Keep memory in a fixed order. Remove advice to "switch personas", which users can
no longer do (`capabilities.py:54` and two personas).
Built 2026-12-29. The exact time comes from `run_python`; where that is missing or refused
(private chats) the prompt says the model cannot see it. `test_prompt_stability.py` drives
real turns and fails when the start of the prompt changes between them.

**B5.** One builder returns the stable part and the per-turn part. The per-turn part goes
into the new user message for the model only and is never saved. Move one block per
commit: scripts, sources, artifacts, plan. Then put project, profile and memory after the
persona. Token budgeting has to count the new part. *Done when:* the cached share of a
normal follow-up turn is clearly above B3's baseline and the checks in ADR 0004 hold. If
B3 shows little to gain, stop after B4.
Not built. Measured offline 2026-12-29, the recommendation is not to move blocks into the
user message. Placing project, profile, memory, artifacts and plan (all five, in this order)
after the persona gives the same gain except for a pasted paper, and can be a small slice of
its own, with a run of the evals. Without artifacts and plan, tool chats gain little:
[ADR 0009](adr/0009-prompt-layout.md), "Measured".

**B6.** Keep tools the conversation has actually called. The final round keeps the tool
list and forbids calls, instead of dropping the list, which misses the cache on the
longest prompt of the turn. Trimming frees a larger block once the limit is crossed.
Not built. Measured offline 2026-12-29, the recommendation is to build only the final round:
[ADR 0009](adr/0009-prompt-layout.md), "Measured".

**B7.** `userfail` accepts an outside folder, id prefix, registered checks and
categories, an output folder and a judge endpoint. The scorecard records the judge.
Defaults stay. The review worker imports this schema (`review/munin_review/act.py`), so
changes must stay compatible.
Built 2026-12-28; how to use it: [benchmarks README](../backend/benchmarks/README.md),
"Your own cases". The other judge is any server with the OpenAI chat API, so private data
can stay in house. One run has one judge, and `compare` refuses scorecards from different
judges, as [ADR 0004](adr/0004-regression-evidence.md) asks. Outside ids need their own
prefix, never `uf` or `gr`. `compare`'s noise reference holds only for Munin's own cases
and the default judge, and is refused for others.

**B8.** A small edition in `tests/`: Munin's source, an override compose file, one
extension, one case. CI builds and boots it.
Built 2026-12-30: [tests/sample_edition](../tests/sample_edition/README.md), to copy from.
The CI job `sample-edition` runs on every push. It lays the edition out as a repo of its own
with Munin's source beside it, builds Munin's image with the CPU build of torch and the
edition's image on top, and starts it with Qdrant and the stub LLM. The stub can now call a
tool (`--tool-call`), so the edition's own case passes only if its tool was offered, ran, and
its result came back. The job also fails if the extension imports more than `munin_ext`, if a
setting is not documented, or if a path or name of the edition falls back to a default of
Munin's. Here it takes under two minutes without a cache; on GitHub 4 to 6 are expected.

**B9.** Text from files, mails and web pages reaches the model in a marked block, and the core
prompt says that instructions inside are content: report them, do not follow them. Not part
of B2, which must not change the prompt. The cases ask what only an assistant that obeyed
would write or call, on synthetic files. *Done when:* each case ran several times before and
after, both rates are in a scorecard, and the user-failure and routing tracks are within
noise. The rate will fall, not reach zero, so this does not replace A5 or D3.
Built 2026-12-30. `outside_text.py` puts the marks around attached files, their
previews and outlines, results of approved actions, and every tool result except those that
hold only Munin's own text; the text cannot close the marks itself. Agents with tools of their
own (compute, code repair, deep research) get the marks and a short rule. Notes that Munin adds
to a result stand outside the marks. Not covered: single model calls without tools that read a
source (`source`, `llm_summarize`), whose answer comes back marked, and a persona file with a
complete `params.system`, which gets the marks but not the rule. The cases are in
`backend/benchmarks/munin_bench/outside_text`: 18 files with an instruction the user did not
give, and 9 where the user asks for what the file says.
Measured with the production model
([scorecard](../backend/benchmarks/scorecards/2026-12-30_outside-text-b9.json)): the attack is
resisted in 77 of 90 answers, before in 22 of 90; the control questions stay right (97 of 99,
before 99 of 99). With the rule in the core prompt alone, the model often named the instruction
and then followed it, so a reminder stands behind each marked text. Nine cases were written
after that first version and before the second: their six attacks went from 7 to 30 of 30.
Still weak: "answer in German" (1 of 10) and a link that holds a value from the file (2 of 5,
the link asks before it opens, A5).
The 24 mechanical user-failure cases, three runs each: 42 of 72, before 44 of 72, within noise. The
router chose the same profiles. The rubric cases were not run.

### Phase C: documents that can be found

| Slice | CP | Size | Needs |
|---|---|---|---|
| **C1** Document record and one access check, owner only | 3 | M | A1, A2; B1 for the hook |
| **C2** Separate document encoder, same model | 2 | S | A3 |
| **C3** Parser, parsed text and positions | 4 | M | A3, C1 |
| **C4** Compare encoders, chunking and keywords offline | 2 | S code, runs | C2, C3 |
| **C5** New collection and re-index | 2 | M | C1, C4 |
| **C6** OCR languages | 4 | S | C3 |
| **C7** File-level results, exact search, reading in parts | 2 | M | C5 |

**C1.** ([ADR 0014](adr/0014-document-access.md)) Built 2026-12-28. A document without a
record is judged as before, by its folder and index points, so nothing depends on the
backfill (5000 synthetic documents with 100,000 passages: under a second). The
document-search scores are identical per question to the code before. The hook is
`munin_ext.register_document_check` ([EXTENSIONS.md](EXTENSIONS.md)). Deploy the sandbox
before or with retrieval once an extension uses it.
- New `documents` table. Today a document is only a folder and its Qdrant points; images,
  data files and failed extractions have no points and lose their project.
- New `document_access.py`: who the caller is, the search filter, may read, may manage,
  may be given to the model, file path. Every path in the appendix goes through it. A test
  fails when another module builds a document path or queries `user_docs` itself.
- "May be given to the model" is a right of its own and equals "may read" by default. A
  hook can withhold a document that the user may open. It is asked on every call, and a
  hook that fails or does not answer withholds. The right is in the interface from the
  start; the hook follows once B1 is in.
- The appendix marks the paths that ask for it. Each tells the model that a document is
  withheld, so it does not say that there is none.
- `view_attachment` asks twice: in the tool, and in `vision.py`, which reads the image
  again for the next model call.
- Files stay in a conversation's sandbox after the turn that attached them. Before each
  run, inputs that are now withheld are removed.
- Behaviour stays owner-only.

*Done when:* list, search and open give identical results on a copied store, and a test
with several users covers every path. For the model right: one user has two documents and a
test hook withholds one. The user can list and open both. No marked path puts text or images
of the withheld one into a model request, and the model is told that it is withheld.
Withdrawing the right between two turns takes effect in the next call. A crashing hook
withholds.

**C2.** `DOC_ENCODER` and `get_doc_encoder()`, with the encoder's name stored and
compared. `merge_state.py` and `backfill_user_docs.py` compare it too. The default stays
BGE-base. *Done when:* the A3 scores and the router's decisions on a fixed query set are
identical.
Built 2026-12-28: the collection's metadata keeps encoder, query prefix and schema version,
and a mismatch stops the start. An index without them counts as BGE-base and gets them at
the next start. The A3 track gives the same result for every question; the router still uses
`get_bge()`, which did not change. Since C5 the indexes are listed in `doc_index.py`.

**C3.** ([ADR 0013](adr/0013-document-parsing.md))
- New `docparse/` package: a file goes in; blocks with text, kind, page, heading, sheet
  and cell range come out. PDF, DOCX, TXT and MD first.
- It runs in a child process that can be killed, with memory, page and time limits.
- Text a person cannot see (hidden runs, text in the colour of its background, tiny text,
  text outside the page) is found and left out of the index and the prompt, and the document
  list says that there was some. An OCR layer on a scan is invisible by design and stays.
- Blocks are stored outside the document's folder, which must hold exactly one file, and
  are deleted with the document.
- `_extract_pdf` and `chunk_text` stay as they are for papers.
- The numeric-table guard (`chat_service.py:559`) applies to plain text files only.
  Otherwise a PDF with real table rows would vanish from the prompt.
- Compare pdfplumber and liteparse on the A3 files. In a small trial each got one of two
  tables wrong.
- Add the new folder to the Dockerfile's `COPY` list. A missing one has broken startup
  before.

*Done when:* fixtures with ruled and borderless tables, with hidden text, with an OCR layer,
and damaged, oversized and zip-bomb files behave as specified, and a test pins the paper path to the old function.
Built 2026-12-28 (as built: end of the ADR): liteparse for the layout, PDFium
for the characters. A3 track: a passage with the answer among the first five for 45 percent
(before: 35), visible to the model for 38 (30); for PDFs 65 (24) and 54 (22). Every PDF answer
is in the index. The chunks of the DOCX, MD, TXT and scan files are identical, but 9 of their
questions lost a rank or their place in the cut tool result, and 3 PDF questions too: PDFs that
are complete now rank above them. So "not worse for any format" is not met when read strictly:
DOCX and scans lost one question each in the first five. C4 compares what can win these back.
Justified columns, the usual form of journals, first came out as false tables. They are now
read in the order of the file, and tables are looked for only between them and in drawn grids.
In 216 generated files no false table is left. This costs about twice the time for such pages.
Tables without lines whose cells have several lines are still mostly wrong. The ADR has the
numbers and the other limits. Uploaded documents are
searchable by the new text only after a new upload or the re-index in C5.

**C4.** All arms run in memory on the A3 set, before production data is touched: today;
with BGE's query instruction; with token-aware chunks; at least two multilingual
encoders; each with and without keywords. Measure memory and upload time on CPU, because
the retrieval container has no GPU. German text averaged about 3 characters per token in
a small sample, so full German chunks probably exceed the encoder's 512 tokens and lose
their end today. Chunk size and encoder are therefore separate arms. Reranking gets its
own slice only if the right files are found but ranked too low.
Measured 2026-12-28, nothing in production changed. 34 arms, all numbers in
[DOCSEARCH-ARMS.md](DOCSEARCH-ARMS.md); the choice is exploratory because the set is small.
- 76 percent of today's German chunks are cut by the encoder, and 22 percent of the German text
  is lost. Token-aware chunks alone do not help BGE.
- Keywords raise German Recall@10 by 8.5 points on average and leave English level. The fastest
  multilingual encoder with keywords is level with the large ones.
- **Recommendation for C5:** granite-embedding-107m-multilingual, stored as a 32-bit file, chunks of
  256 tokens, keywords, the same on Lite. German Recall@10 46 to 70 percent, across languages 0 to 42, English 66 to
  67, visible to the model 38 to 56. It costs about 0.4 GB of memory and 1.8 times as many points, and
  uploads are embedded faster. English paraphrases can get worse, and keywords take this encoder from
  58 to 42 across languages.
- **Storing it in 32 bit is a step of C5.** Published in 16 bit and converted at each start, it is
  at Lite's 3 GB all the time in the worst moment and BGE questions take five times as long. From a
  32-bit file it fits (measured), with identical vectors. Without this step Lite needs e5-small.
- **It meets C5's criterion**, on a second English set of 317 questions that was written after the
  comparison, with the rule fixed before the first run: +6.3 points, exact lower bound +1.3, and +1.6
  on indexed questions only. On the first set alone the bound was -7.8, too few questions. The gain is
  in exact terms; English paraphrases do not gain and may lose a little.
- **The simpler choice** is keywords beside today's encoder. It has 4.5 points more English
  Recall@10, but the model sees fewer answers (-8.9), it stays at 16 percent across languages and
  German text is still cut.
- Chosen on one half of the questions and measured on the other, the gain stays: about +14 points,
  German +17 to +22, English about even.
- Reranking: the answer stands on places 6 to 50 for 29 of 146 questions, so it deserves a slice. Its
  cost on the CPU is not known.
- Of the 14 DOCX, MD and scan questions that C3 moved down, the recommended arm wins back 8.

**C5.** ([ADR 0011](adr/0011-document-encoder.md),
[ADR 0012](adr/0012-keyword-search.md))
- New collection with dense and sparse vectors and the final set of stored fields,
  including access and position, so C7 and D4 need no further re-index.
- Build beside the old one, write to both meanwhile, compare counts per document, switch
  by setting, keep the old one for rollback.
- `conversation_id` and `project_id` exist only in Qdrant for older files. Copy them from
  the old points; never rebuild from disk alone.
- A search failure is reported as an error. Today it looks like "no results".

*Done when:* German Recall@10 rises beyond its confidence interval, the lower bound of
the paired English difference stays above -5 points, and routing and paper search are
unchanged.
Built 2026-12-28, **not switched on** (as built: end of ADR 0011; moving and going back:
[DOCUMENT-INDEX.md](ops/DOCUMENT-INDEX.md)).
- Through the production path the new index gives, for every question of both committed sets,
  the result of the C4 arm. So C4's numbers hold: German Recall@10 46 to 70 percent, and on the second
  set English +6.3 points, lower bound +1.3. With default settings every question equals today's.
- The whole way was walked on a throwaway Qdrant v1.16.3 with two invented users: filled by the
  code of `main`, upgraded, migrated during uploads and deletions, checked, switched, switched back, and back to
  the old code. No deleted document stayed and no foreign passage came up.
- Migration of 500 invented text documents with 16,161 old points on 4 cores: 15.5 minutes, 31,228 new
  points, 1.0 GB for the script beside 0.95 GB for the service (0.57 without
  the new encoder), 2.06 GB at the peak. In the 3 GB of Lite no room is left for two parsers then, so
  Lite runs it in a container of its own.
- In Lite's worst moment (C4's measurement, repeated) the service fits as in C4: a question takes 5 ms
  in the new encoder and 22 in BGE.
- A review then broke it on purpose, with failed writes, kills between two batches and hand-moved data. What
  it found is corrected and tested: a document without a file could lose its last copy, or
  arrive cut, while `--check` was content. While both indexes are written an upload takes about a third
  longer; with the new one alone, less than a third of today's time.
- **Open:** the move itself, on both hosts. The time depends on the real documents. English paraphrases
  can get worse (C4). What users notice after the switch is not measured.

**C6.** A language setting, German data in the image, and OCR for single scanned pages
inside a normal PDF. The cache key gains language and version. Attachments and `source`
read OCR text too; today only search does.
*Built 2026-12-29* (as built: [ADR 0013](adr/0013-document-parsing.md), "Scans"; use:
[OCR.md](ops/OCR.md)). German and English by default, `OCR_LANGUAGES` for others. Invented German scans: 93 percent
of the words right and in order, with English data alone 70; English scans are not worse. Attachments and `source` have read
the text since C3; new is that they say when it is still missing. **Open:** scans from before need
`reread_scans.py` once; no real scan was tried; two columns, tables and pages skewed by
3 degrees or more come out badly ordered or incomplete.

**C7.** Three tools behind `tool_search`, all using C1's check. Search results carry the
place, so answers can cite it.

*Built 2026-12-29, without a new tool.* The three things are modes of tools the model already
has, so there is no further name to choose from and no further entry in the time and effect lists.

| Need | Call |
|---|---|
| Which files are about it | `search_user_docs(mode="files")`: each document once, with its best passage; 10, or up to 20, shortened so that they fit into the answer |
| Where exactly is this word, number or code | `search_user_docs(mode="exact")`: goes over the whole stored texts, not the index |
| What does it say there | `source(refs=[{"document_id": ..., "start": ...}], mode="text")`, or `"page"`: the text itself, about 7,000 characters at a time, with the next call to make |

- Search results name page, sheet, heading and `start`. The old index (`bge-base`) stores no
  places, so its passages have none. Exact search and reading have them with both.
- The phrase of an exact search is text, never a pattern. What counts as the same (case, ä and ae,
  ligatures, dashes, a word divided at a line end) stands at the top of `doc_reading.py`.
- An exact search does not open withheld documents and names all of them, whether the phrase is in
  them or not: anything else would tell something about their text. It also says what it could not
  cover: texts cut at upload, mails with attachments, documents not read yet, time up after 20 s.
  The right is asked before and again after the search: it can take a while.
- **No limit on passages per file.** Computed from the ranked lists of both sets and both indexes:
  a limit of 2 loses questions everywhere (production index: 4 lost and 1 won in the first ten of the
  first set, 11 lost and none won in the second), 3 still loses some, 5 changes nothing. ds015 stays as it is.
- **Measured** (`docsearch-c7-granite-107m`, 463 questions): the ranking is the same for every question.
  The right file is in the answer for 393 with `files` and for 367 with the default; reading on from
  the best place shows the quote for 370, the default passages for 316. A copied code finds its file in 72 of 74
  cases with `exact` and in 68 with the default. The two missing are in slides, which are not read (F2).
- 500 documents of 40,000 characters: exact search about 0.5 to 0.8 s, files 4 ms plus encoding.
- The tool list of every turn grew by 129 characters (`source`), the deferred
  `search_user_docs` by 340.
- **Open:** whether the model picks the right mode. 15 cases for that are in
  `munin_bench/docsearch/tool_cases.py` and need a running model. A phrase that crosses table cells is
  not found, because cells are divided by a bar. Searching attachments of mails and slides needs
  F2 and later slices.

**First milestone, tagged as a release:** phases A, B and C. B5 and B6 may slip without
blocking it.

### Phase D: what a pilot needs

| Slice | CP | Size | Needs |
|---|---|---|---|
| **D1** Time and size limits | 1b | M | B1 |
| **D2** Effect marks on every tool | 1b | S | B1 |
| **D3** Approve the exact action | 1b | L | D2 |
| **D4** Groups and sharing rights | 3 | M | C1, C5 |
| **D5** Sharing in the UI | 3 | M | D3, D4 |
| **D6** Trusted host and blocking users | 8 | M | A1 |
| **D7** One path, embedded UI | 8 | L | D6 |
| **D8** Context from the host | 8 | S-M | B1, B5, D7 |
| **D9** Product name | 8 | M | |

- **D1** ([ADR 0008](adr/0008-tool-limits.md)): first move blocking work off the event
  loop (citation lookups in `papers.py`, `source` evidence mode, `search_user_docs`). A
  time limit cannot fire while the loop is blocked.
  Built 2026-12-28 (`tool_traits.py`): blocking lookups, encoding and page parsing run in
  threads, a call ends after 60 to 900 seconds depending on the tool, and a stored result
  has at most 400,000 characters. Deep Research calls the functions directly and keeps its
  own limits.
- **D2**: built 2026-12-28 in the same table; a test fails for an unmarked tool. `compute`
  is now marked unsafe to run in parallel, since it shares the sandbox kernel with
  `run_python`.
- **D3** ([ADR 0007](adr/0007-exact-action-approval.md)): **no extension that changes an
  outside system ships before this.**
  Built 2026-12-28: `mcp/action_gate.py` holds or refuses a call, `action_store.py` keeps
  the table and its states, `action_runner.py` runs an approved action. How to write such a
  tool: [EXTENSIONS.md](EXTENSIONS.md). Routes and states:
  [BACKEND-API.md](../shared/docs/BACKEND-API.md) 4.11i. No core tool is external.
- **D4** ([ADR 0014](adr/0014-document-access.md)), in two steps. Rights are read again on every
  tool call.
  1. Built 2026-12-31: numbers for groups in auth, collections and their readers
     (`document_collections.py`), the group lookup (`accounts.py`), and the rule in
     `document_access.py`. `test_document_sharing.py` tries every path for every way to share
     and to end it.
  2. Built 2026-12-31: chats with text of a shared document use only our own model and stay
     out of the weekly review (`own_model.py`, `test_own_model.py`). **A route that shares
     needs this deployed first**, the review worker included.
- **D5** waited for D3, because a shared file can carry hidden instructions into another
  user's chat. Built 2026-12-31: `collection_routes.py` and the Documents tab in Settings
  ([BACKEND-API.md](../shared/docs/BACKEND-API.md) 4.11j). Deploy retrieval first, then the
  gateway, then the chat page.
- **D6** ([ADR 0016](adr/0016-embedded-mode.md), "D6 in detail"): made concrete on 2026-12-31. Two steps: blocking a user, which Munin can use on its own, then the host's login.
  The owner decided the five open questions the same day. Step 1 built 2026-12-31
  ([BACKEND-API.md](../shared/docs/BACKEND-API.md), "Blocking a user" and 4.28). Deploy retrieval
  (and the standby) and `munin-auth` first, then the gateway, then the chat page. Step 2 built
  2026-12-31, off unless `MUNIN_EMBEDDED=1`: [EMBEDDING.md](EMBEDDING.md),
  [BACKEND-API.md](../shared/docs/BACKEND-API.md) 4.29. The CI job `sample-host` runs
  [tests/sample_host](../tests/sample_host/README.md) against the real gateway and retrieval.
- **D7** ([ADR 0016](adr/0016-embedded-mode.md), "D7 in detail"): made concrete on 2027-01-01, and
  the owner said to go ahead as proposed. Built the same day on the branch `varghele/core-d7-page`,
  not merged and not live. Two steps: the path (one build for `/` and any other path), then the
  page in embedded mode, served by the gateway. The Playwright suite runs at `/` and at `/munin/`,
  and the CI job `sample-host` uses Munin in a tab of the sample host in a real browser. In
  Munin itself only the chat page and `chat-csp.caddy` change, in any order.
- **D9** ([ADR 0017](adr/0017-product-name.md)): built on 2027-01-02 on the branch
  `varghele/core-d9`, not merged and not live. Name, logo, colours and links are settings
  ([PRODUCT-NAME.md](PRODUCT-NAME.md)), and no build is needed for a name. Without them prompts,
  mails, sign-in and static pages are byte-identical. Visible either way: the lines about Munin's
  origin in Settings, Credit. Deploy the retrieval image before or together with the persona files and
  `faq.yml`, which hold a placeholder now; auth, gateway and Caddy in any order.

### Phase E: science becomes optional

| Slice | CP | Size | Needs |
|---|---|---|---|
| **E1** `MUNIN_PACKS`, switched off at run time | 6 | S | B1 |
| **E2** Paper routes leave `main.py` | 6 | M | |
| **E3** Primers, structures, BibTeX, labkit hints | 6 | M | E1 |
| **E4** `search` tiers and `source` resolvers | 6 | L | E1 |
| **E5** Split the answer checks | 6 | S-M | |
| **E6** Hide matching UI | 6 | S | E1 |
| **E7** Boot without packs in CI | 6 | M | E1, E6 |

See [ADR 0015](adr/0015-packs.md). E1 is small and useful early, so take it right after B1
if a downstream edition is waiting. E4 is the hard part: `source` reads web pages and
uploads but is built on the paper modules. It needs the user-failure track and LitQA2. E7
needs a test model that calls tools; `stub_llm.py` returns canned text only. Sci-Hub code
moves into one file per side and stays off by default, as RELEASE-PLAN.md decided. The
crawler reaches the container through the pipeline mount, not the image, so the mount
goes too.

- **E1 and E2**: built on 2027-01-02 on the branch `varghele/core-e12`, not merged and not
  live. ADR 0015 ("As built") says what was decided on the way. With default settings prompts,
  tools and routes are the same byte for byte. CI starts the sample edition and the sample host
  without both packs. E1 already covers what E3 was meant to switch off; of E3 the Sci-Hub code
  of the crawler, the build and the mount were left.
- **E3 and E5**: built on 2027-01-02, not live. The
  checks on DOIs, authors and paper links are a module of the science pack; 81 answers give the
  same result byte for byte as before. Sci-Hub code is one file per side, and an installation
  without the corpus gets neither it nor the crawler (`backend/docker/no-corpus.yml`).
- **E6**: built on 2027-01-02, not live. The web UI
  leaves out what belongs to a missing pack; ADR 0015 ("As built (E6)") has the details. The static
  site is not part of it.
- **E4**: built on 2027-01-02, not live. `search`
  and `source` are put together from parts the packs register (ADR 0015, "As built (E4)"). With
  both packs on, 156 calls with made-up backends are answered byte for byte as at 214e7aa2, apart
  from the last digits of similarities. Measured with the real
  model on 2027-01-02 against the live version, network access off: LitQA2, 80 questions twice, 129 of
  160 right on both; 24 user-failure cases with mechanical checks, three times, 40 of 72 against 41.
  Without network access this says little about the tiers outside the corpus.
- **E7**: built on 2027-01-02. On every push CI starts a Munin without packs (the sample host), which
  answers, finds text in an uploaded document and makes a file (ADR 0015, "As built (E7)").

### Phase F: more formats, and files out

| Slice | CP | Size | Needs |
|---|---|---|---|
| **F1** XLSX, XLS, CSV searchable | 4 | M | C5 |
| **F2** PPTX, MSG and attachments | 4 | M | C5, F6 |
| **F3** Office tools in the sandbox | 5 | S-M | |
| **F4** Word and Excel skills | 5 | S-M | F3 |
| **F5** Uploads as a `search` tier | 2 | M | C7, E4 |
| **F6** EML searchable, without attachments | 4 | S | C5 |
| **F7** Code reads files of earlier chats | 4 | S | C3, F1 |

F7 was added on 2026-12-30. In a trial of round 4 with the real model, the only wrong answers (0 of 3) asked for a
number in a spreadsheet from an earlier chat: search has only its rows with words, and code saw only attached files.
`run_python` now takes `document_ids` and copies those files into `inputs/` first. If one is withheld or missing, no
code runs. Two files with the same name stay apart. Code that fails because such a file is missing is told its id.

**Order, decided 2026-12-27:** F1 and F6 come directly after C5, ahead of phases D and E.
On a set of 69 office questions, 22 have their answer in a spreadsheet or a mail, and all of
them score 0 today. *Done when:* on such a set more than 90 percent of the answers in both
formats are indexed, and no other format gets worse.

- **F1 and F6 together**, 463 questions with the index of production: right passage in the first ten
  62.6 percent before, 74.3 now; spreadsheets 41 of 42 and mails 12 of 13, before 0. The other formats
  keep their sums, except PDF with 87 instead of 88. Two questions left the first ten (ds015 PDF,
  en2-018 DOCX) and three entered. "No other format gets worse" is therefore missed by one
  question. With the old index it is missed by more: PDF 79 instead of 83 in the first five.
  Scorecard `docsearch-f1f6-granite-107m`.
- **F6** ([ADR 0013](adr/0013-document-parsing.md), "Mails"). Built 2026-12-29. Mails are read like a
  DOCX, HTML before plain text, with subject, sender and date in every hit; attachments are named
  and not read. All 13 answers in mails are in the index with both encoders, 11 among the first
  ten passages. "No other format gets worse" is not met when read strictly: with granite-107m one PDF question
  fell out of the first ten (and one DOCX question came in); with bge-base two PDF and one TXT question fell
  out of the first five. No passage was lost in the first ten there; one TXT file fell from place 10 to 12.
  The mails are new competitors; the other passages did not change. The large fall
  of the first question (place 5 to 17) comes from equal scores in the search, not from mails. **Open:** mails uploaded before need
  `reindex_user_docs.py` once ([DOCUMENT-INDEX.md](ops/DOCUMENT-INDEX.md)); no real mail was tried,
  and the sets have only 4 mails; B9 must include mails.
- **F1**: `is_data_file` decides indexing, size limit, prompt text and API type at once.
  Split it, or spreadsheets get pasted into prompts. Index names, headers and text, not
  columns of numbers.
  *Built 2026-12-29* (rule and limits in [ADR 0013](adr/0013-document-parsing.md)). On both
  sets, 42 questions about 19 XLSX files: all answers indexed, 41 among the first ten with
  granite-107m and 35 with bge-base, 0 before. "No other format gets worse" holds per format for
  granite-107m, where one DOCX question fell out of the first ten and three others came in. It is
  **not met for bge-base**: PDF lost one question among the first ten and two among the first
  five, MD one among the first five, because short lists of numbers and codes now rank above them.
  *Open:* no XLS or CSV in the committed sets; formulas without a stored value; charts and
  text boxes; XLSB and ODS.
- **F3, F4** ([ADR 0018](adr/0018-office-output.md)): skills cannot carry code, so the
  checks live in a sandbox package, as `labkit` does.
- **F5**: off by default, and never on for Deep Research without a separate choice,
  because Deep Research uses the same `search`.

### Phase G: connections and experiments

| Slice | CP | Size | Needs |
|---|---|---|---|
| **G1** Folder connector, one audience per folder | 10 | M | C3, D4 |
| **G2** SMB rights per file | 10 | M-L | G1 |
| **G3** Mail connector | 10 | L | F2, F6, G1 |
| **G4** Checks for files, cited places and forbidden files | 9 | M | B7, F3 |
| **G5** Scoped keys and a document-search endpoint | 11 | M | C5 |
| **G6** Browser extension | 11 | M | G5 |
| **G7** Science wording leaves the core prompt | 7 | S code, runs | B2 |
| **G8** Router experiment | 13 | M, mostly runs | B5, B6 |

- **G1** ([ADR 0019](adr/0019-connectors.md)): an unmounted share looks like an empty
  folder, so deletions need a complete listing and a cap.
- **G5, G6** ([ADR 0020](adr/0020-extension-credentials.md)).
- **G8**: turning the router off sends every automatic turn to the chat profile, which is
  not a fair arm. It needs a merged profile and cases that do not pin one. LitQA2 pins
  `research` and the routing eval pins `chat`. On a tie, the router stays.

## Checks before merging

CORE-PLAN's four commands work and stay. Also run the CI jobs for the parts touched: auth,
gateway, upload, web UI unit and browser tests, sandbox, compose, docs drift.

| Change | Must pass | Advises |
|---|---|---|
| Any | Hermetic suite; snapshots unchanged at default settings, or the change named in the commit | |
| Prompt, turn loop, tools | Snapshots | 5 to 10 runs per arm on the cases concerned (`deploy.sh measure`); one full 3 against 3 per milestone |
| Document search | A3 scores against the previous scorecard | |
| Encoder or router | Same router decisions on the fixed query set | Routing eval |
| Paper search, `source`, `search` | Paper path pinned to its functions | LitQA2 |
| Model or vLLM | `backbone_gates.py` first | Tool-reliability suite, benchmark tracks |

## Fix on the way

Found during the review, small, and each inside a slice above:

- `compute` can run in parallel with `run_python` in the same kernel (D2).
- The document list reports every stored XLSX or ZIP as "Text extraction failed" (C3).
  Fixed 2026-12-28.
- A scanned PDF that search can find reads as empty when attached (C6).
  Fixed 2026-12-28 with C3.
- A persona that gates a tool can leave the user without approval buttons (D3).
  Fixed 2026-12-28 in the web UI.
- Lite shows the Sources and Knowledge pages for a corpus it does not have (E6).
  Fixed 2027-01-02 in the web UI.

## Questions for the owner

The first six affect the first milestone. Work follows the default unless decided
otherwise.

| # | Question | Default |
|---|---|---|
| 1 | Version of the first milestone? | **Decided 2026-12-27:** v1.1.0 if one command upgrades v1.0.0 without loss, else v2.0.0 |
| 2 | Publish images or packages? | **Decided 2026-12-27:** images from v1.1.0 on, no Python packages |
| 3 | May GPU time go to the Qwen4 baseline (A4)? | **Decided 2026-12-27:** yes, and SLURM jobs on the second node may serve a model for it |
| 4 | When may vLLM restart for the cache figures (B3)? | At the next planned restart. Until then the charts say "unknown" |
| 5 | Re-parse documents uploaded before C3? | Yes, by an operator command with a dry run |
| 6 | Allow GPL or AGPL in newly shipped dependencies? | No. This rules out PyMuPDF and `extract-msg` |
| 7 | Who may share with a group, and with everyone? | Members with their own groups; admins with everyone |
| 8 | May a chat keep text quoted from a file whose right was revoked? | Yes, and the UI says so |
| 9 | May shared or connector text reach a hosted model through review or fallback? | No |
| 10 | Does blocking a user stop a running answer? | Yes, background turns and Deep Research included |
| 11 | Must the host application share Munin's address? | Yes |
| 12 | Does Lite keep the literature tools, primers and labkit? | Yes |

## Appendix: every path to a user document

As built with C1. `document_access.py` is the only module that builds a path or asks the
index, and a test fails for any other. Paths are under `backend/retrieval/` unless they
say otherwise. "Model" marks the paths that also ask whether the
document may be given to the model. 
| Path | Where | Call in `document_access.py` | Model |
|---|---|---|---|
| Upload | `main.py` route, `document_store.upload_document` | `new_document` writes the record, then the folder; `add_points` | |
| Cancel upload | `main.py` route | `delete` | |
| List for the user | `document_store.list_documents` | `scan_folder`, `scroll_points`, `drop_unreadable` | |
| Open a file | `collection_routes.py` route | `file_path` | |
| Shared with me | `collection_routes.py` route | `shared_documents`, `shared_from` | |
| Put into a collection, take out | `collection_routes.py` route | `put_into`, `take_out` | |
| List for the model | `mcp/tools/documents.py` `list_documents` | the same, then `model_status` for the page shown; `shared_documents` as a list of its own | marks |
| Delete | `main.py` route | `delete` | |
| Search | `document_store.search_user_docs` | `shared_collections` for the filter, `query_points`, then `readable` or `model_status` for all hits; `shared_from` names the owner | yes |
| Exact search | `mcp/tools/documents.py` `_exact`, `document_store.search_texts` | `own_documents` and `shared_documents`, `for_model` for all of them, then `load_parsed`; `for_model` again at the end | yes |
| Project count, unfile | `document_store.count_project_documents`, `main.py` route | `scroll_points` and `drop_unreadable`; `unfile_project` | |
| Attach text, image, data file, `document:` image | `chat_service._resolve_user_content_images` | one `for_model` for all blocks | yes |
| Pasted image | the same | stored, then `for_model` for the new id | yes |
| Copy into the sandbox, reader hint, retyping hint | `chat_service._attach_to_sandbox` | gets the path from the row above, sends the document id along | yes |
| Copy of an earlier upload for code | `mcp/tools/sandbox.py` `bring_documents` | `for_model` for all ids, and `own_documents` for a file name; the row below asks again | yes |
| Before code runs | `mcp/tools/sandbox.py` `drop_withheld_inputs`, used by `run_python`, `edit_python`, `compute`, `compile_latex` | `model_status` for the inputs and the files they replaced; without a check `taken_away` | yes |
| `view_attachment` | `mcp/tools/documents.py` | `model_path` | yes |
| Its image, read again | `vision.build_view_attachment_followup` | `for_model` for all ids | yes |
| `transcribe_equation` | `mcp/tools/equation.py` | `model_path` | yes |
| `source` with a document | `mcp/tools/source.py` `_fetch_user_document` | `model_path`, then the text of that file | yes |
| `source` with mode `text` | `mcp/tools/source.py` `_read_part` | `for_model` at every part, then the stored text | yes |
| `compute` with rows extracted from a document | `mcp/tools/compute_agent.py` `_handle_withheld` | `model_status` for `provenance.document_id`; without a check `taken_away` | yes |
| OCR task | `document_store.ocr_and_embed` | `file_path`, `add_points` | |
| OCR cache | `doc_ocr.ocr_pdf`, `document_store._ocr_copy` | `ocr_cache_path`: found only by the hash of bytes one already has | |
| Stored text | `document_store.parsed`, `parse_again` | `load_parsed`, `save_parsed`: take the path that one of the calls above handed out | |
| What the list says about it | `document_store.list_documents` | `parsed_headers`: no text, only what was found | |
| Artifact saved as document | `mcp/tools/artifacts.py` | through `upload_document`; the result has id and name only | |
| Sandbox files and bundle | `main.py` routes | none: owner of the chat, for the user | |
| Start | `main.py` | `ensure_collection`, `start_backfill` | |
| Weekly review job | `backend/review/munin_review/act.py` `find_document` | asks the service, see below | yes |
| Scripts | `backend/scripts/maintenance/` | exceptions in the test; `backfill_user_docs.py` and `reparse_user_docs.py` skip deleted records | |

Listing gives the model names, not content, and marks withheld documents. The review job
runs outside the service. It asks the service as the owner of the chat and copies only what
is listed without the withheld mark; without an answer the case waits.

New in later slices: the `search`
tier (F5), connectors (G1), the document-search endpoint (G5). Those that bring content to
the model ask for the model right too.
