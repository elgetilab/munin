# Core plan: making Munin a base other products can build on

> **Reviewed 2026-12-27 against `061d5bc1`.** The goal and ground rules stand. The
> review corrected some facts, split most items and changed the order. Where the two
> differ, follow [CORE-IMPLEMENTATION-PLAN.md](CORE-IMPLEMENTATION-PLAN.md) and the
> decision records in [adr/](adr/README.md). The text below is the original plan.

Save as `docs/CORE-PLAN.md`. Written 2026-12-26, updated 2026-12-27 after the
harness research, against commit `279e3bd`. Line
counts and file references are from that commit; check them before relying on them.

## Goal

Munin stays the scientific assistant it is today, and also becomes the core for
downstream editions that add their own prompts, tools and tests **without
changing Munin's code**.

Done means: a downstream repo can pin a Munin release, switch off the scientific
parts, add its own tools, prompts, name and tests, and take the next release
without merge conflicts.

## Ground rules

1. **Munin does not get worse.** With default settings, behaviour stays the same
   unless an item says otherwise. Compare before and after with the existing
   suites.
2. **No big rewrite.** One item per branch, each useful on its own. Move code only
   when an item needs it.
3. **Generic only.** The test: would Munin use this unchanged? If not, it belongs
   downstream.
4. **This repo is public.** No customer names, customer documents or business
   details, in code, tests, commits or issues. Use synthetic examples.
5. **Keep internal names.** `MUNIN_*` variables and `X-Munin-*` headers stay.
   Renaming them costs a lot and gains nothing. Only user-visible names become
   configurable.

## Where things stand

| Area | Today |
|---|---|
| Prompts | `PERSONAS_DIR` can point anywhere. Good. |
| Skills | `MUNIN_SKILLS_PATH` can point anywhere; off unless `MUNIN_SKILLS=on`. |
| Tools | `MUNIN_DISABLED_TOOLS` removes tools. Adding one means editing `mcp/schemas.py` and `mcp/dispatchers.py`. |
| Hooks | `hooks/_dispatcher.py: load_all()` only reads its own folder. |
| Product name | Written into the persona prompts, about 60 backend lines, about 100 web UI lines, and the login pages. |
| Uploaded documents | Vector search only: English BGE-base, no keyword search, no reranking. Visible to one user. |
| Paper search | Much stronger than document search, but separate from it. |
| PDF text | Every uploaded PDF goes to GROBID, a parser for papers. Its output is stripped to one line of text: no pages, no paragraphs, no table structure. |
| No-corpus mode | Exists: `MUNIN_CORPUS=0` with `backend/docker/lite.yml`, covered by `test_no_corpus_mode.py`. |
| Formats | PDF, TXT, MD, DOCX, XLSX, XLS and CSV are searchable. Everything else is stored and handed to the sandbox. |
| Prompt order | Built newest-first: project, plan, artifacts, memory and profile come before the long persona text; the clock time (to the minute) after it. Works against the prefix cache. |
| Tool calls | Good: checked against the schema, common slips repaired, clear error back to the model. |
| Context trimming | Good: old tool results are cut by rule before any LLM summary. |
| Tool time limits | Set by individual tools. The common executor has none. |
| Approval | Approves a plan, not one exact action. A crashing hook is logged and skipped. |
| Science coupling | Mixed into `retrieval/main.py` (4,833 lines) and `chat_service.py` (4,664 lines). |

## Work items, in order

### 0. Baseline first
Before touching retrieval, build a small document-search test: about 20 synthetic
German and 20 English questions over about 100 mixed files, with known answers.
Measure today's `search_user_docs`. Every retrieval item below is judged by it.

*Done when:* Recall@5, Recall@10 and MRR, per file and per passage, are committed
as a scorecard.

### 1. Load extensions from outside
A setting (suggested: `MUNIN_EXTENSIONS`, a list of Python packages) that lets an
outside package register tool schemas, dispatchers and hooks at startup.

- Reuse `register_tool` and the hook decorators. Add a way to register the schema.
- Run it before `verify_dispatch_registry()`, so that check covers extensions too.
- Fail at startup with a clear message on a broken extension or a duplicate name.
  Hook loading today logs the error and carries on; for extensions, stop.
- Write down which functions an extension may import. Everything else is private.

*Done when:* a sample extension in `tests/` adds one tool and one hook with no
other file changed, and `MUNIN_DISABLED_TOOLS` works on extension tools.

### 1a. Keep the prompt stable, so the cache works
Small change, helps every user at once. Each model call re-reads the prompt from the
first changed token on. Measured prefill was 1,250 to 2,955 tokens per second
(`MODEL-SWAP-QWEN38-PLAN.md`), so 20,000 re-read tokens cost about 7 to 16 seconds.

1. **Measure first.** Record cached and total prompt tokens per call. vLLM can report
   them (`--enable-prompt-tokens-details`); Munin does not read them today. Check
   that prefix caching works at all for the served model: Qwen3.8 is a hybrid
   architecture, and vLLM's support for those depends on the version.
2. **Reorder the prompt** from fixed to changing: core rules, persona, capabilities,
   then project, profile and memory. Plan, artifact list, sources and time change
   often, so move them behind the history, next to the new message.
3. **Date in the prompt, not the minute.** Give the exact time only when needed.
4. **Tools:** many chat templates put them before the system prompt, so the router's
   choice and every `tool_search` unlock change the start. Keep unlocked tools for
   the rest of the conversation instead of resetting them on each request.
5. **Trim in larger steps.** At the limit, trimming frees just enough for one call,
   so the next call changes old messages again. Free a larger block, less often.

Moving blocks can change behaviour (the sources block is last on purpose). Do it
one block at a time and run the user-failure track after each.

*Done when:* the cached share per call is on the dashboard, a normal follow-up turn
reuses most of the previous prompt, and no suite gets worse.

### 1b. Limits and a safe approval gate
- **A time limit for every tool** in the common executor, longer where declared, plus
  limits on output size. A hung tool ends with a clear error, not a hung chat.
- **Mark every tool as read or write.** Unmarked counts as write.
- **Approve the exact action.** For write tools the user sees target, old value and
  new value, and approves that. Changed arguments need a new approval.
- **Fail closed.** If the gate crashes or cannot decide, the write does not run.
  Other hooks may keep failing open.
- **Never retry a write automatically** unless the target recognises repeats.

*Done when:* tests with a hung tool, a huge output, a crashing gate, changed
arguments and a hidden instruction in a document all end safely.

### 2. Document search that finds the file
This helps Munin's users as much as anyone's: lab protocols, theses, reports.

- **Encoder as a setting** for user documents. `bge-base-en-v1.5` is an English
  model. Compare at least two multilingual encoders on the item 0 test, and pick
  by result.
- **Split the router from it.** `chat_service.py` feeds the per-turn router from
  the same `get_bge()`. Changing that encoder would silently change routing. Give
  the router its own, and run the routing eval.
- **Derive the vector size** from the model. `document_store.py` fixes
  `BGE_DIM = 768`. Store the encoder name with the collection and refuse a
  mismatch. Provide a re-index command.
- **Add keyword search** and merge both result lists. Part numbers, names and file
  names are what vector search misses.
- **Add reranking** as an option, if the test shows a gain worth the time.
- **Search metadata too:** file name, type, date, folder, author or sender.
- **Return the place:** page, heading, sheet and cell range, so answers can cite it.
- **Add exact search and reading in parts:** a `grep`-like tool over extracted text and
  `read(file, from, to)`. Agents do well with these on small collections but poorly
  on very large ones, so use them to look inside the files that the index found,
  not instead of the index.
- **Offer a file-level result** ("which file?") besides passages ("what does it say?").
- **Let the `search` agent use it.** It covers papers, open-access papers and the
  web today; `search_agent.py` has no tier for uploaded documents.

*Done when:* the item 0 scores improve clearly in German without falling in
English, and routing and paper-search scores are unchanged.

### 3. Shared documents with access rights
Every document query filters on one `user_email`. Groups cannot share a collection.

- Replace the single owner with a list of who may read: users, groups, everyone.
- One function builds the access filter; every read path uses it: search, list,
  open, download, delete, project views, artifacts made from a document.
- Filter inside the query. Unknown rights mean no access.
- Existing documents migrate to "owner only", so nothing becomes visible.

*Done when:* tests with several users cover every read path, a revoked right takes
effect on the next query, and the migration has been run on a copy of real data.

### 4. Better parsing, more formats
- **Fix PDFs first.** `_extract_pdf` in `document_store.py` tries GROBID, then
  removes all tags and collapses all whitespace. Page numbers, paragraphs and
  table columns are lost, so invoices and forms suffer most, and chunks cannot
  follow paragraphs. Use a layout-aware parser for general documents and keep
  GROBID for papers. This also decides whether item 2 can cite pages, so do it
  before or together with item 2.
- **OCR languages as a setting.** The image installs English Tesseract data only,
  and `ocrmypdf` is called without a language. Add German, and test umlauts, ß
  and decimal commas on scans.
- Make XLSX, XLS, CSV, PPTX, EML and MSG searchable, email attachments included.
- Spreadsheets: keep sheet names, headers and cell positions. Index a description
  and the text; keep exact numbers for the sandbox. Keep the present protection
  against pasting large numeric tables into the prompt.
- One parser interface (file in; text blocks with positions and metadata out), so
  a new format is one new file.
- Set limits for size, page count, nested archives and time. Files are untrusted.

*Done when:* each format has fixtures with known content, including a damaged and
an oversized file, and an instrument export still behaves as it does today.

### 5. Word and Excel files out
The sandbox has `openpyxl`, but neither `python-docx` nor LibreOffice.

- Add both, or an equivalent way to open and check the result. Mind the image size.
- Tools or a skill for: new document, fill a template, edit an existing file while
  keeping its formatting.
- Excel: real formulas, number formats, column widths. Recalculate and scan for
  errors before delivery.
- Word: real heading styles, tables and page numbers.
- Render to PDF and check it before saying it is done.

*Done when:* automated checks open each file, compare values and formulas, and
confirm the template's styles survived.

### 6. Make the scientific parts optional
Group them behind one setting (suggested: `MUNIN_PACKS=science`, on by default):
paper tools, corpus, citation graph and author routes, tags and embedding map,
labkit, primer design, structure viewer, BibTeX.

- **Build on what exists:** `MUNIN_CORPUS=0` and `backend/docker/lite.yml` already
  run Munin without the corpus on a 4-core, 8 GB machine. Turn that into the
  supported way, and list what is still loaded, shown or required in that mode.
- Lite already switches off Neo4j and GROBID, and uploaded PDFs then fall back to
  plain `pypdf` text. Item 4's parser should replace both paths.
- Move the paper routes out of `main.py` into their own router module.
- Split the citation checks: "this link or source was never returned by a tool" is
  generic, "this DOI is wrong" is science.
- Hide the matching UI parts when the pack is off.
- The Sci-Hub code goes in here, so a build without the pack does not contain it.

*Done when:* CI also boots a stack without the pack and completes a chat, a
document search and a file creation.

### 7. Separate general rules from scientific ones in the prompt
The research system prompt is about 20,700 characters, mixing rules that hold
everywhere (never invent tool results, quote the error, no invented links) with
rules for papers.

- Build it from two blocks: core rules owned by Munin, domain rules from the persona.
- An edition replaces the domain block and inherits fixes to the core block.

*Done when:* Munin's assembled prompt is unchanged in content, a test covers the
assembly, and a second minimal domain block works.

### 8. Product name and embedded mode
**Embedded mode.** Let another web application show Munin's UI as one of its tabs
and supply the login.

- The backend is mostly ready: it takes identity from headers and `MUNIN_GATEWAY_TOKEN`
  protects them. Document how a host application replaces `munin-auth`, and list the
  `/auth/*` calls the UI still makes, with what to do about each.
- Run everything under one path of the host's address. Today the parts are spread
  over subdomains.
- Hide login, logout, account, API keys and user administration.
- Accept a context from the host: type and id of what the user has open. An
  extension resolves it on the server.
- Restrict which addresses may embed the UI (`frame-ancestors`).
- Blocking a user in the host application must end access at once.

**Product name.** Name, logo, colours, contact and legal links, assistant name in
prompts, login pages, emails, and the user agent in `site_config.py`.

*Done when:* a small sample host app shows the UI in a tab without a second login,
a forged identity header is refused, and a build with another name shows "Munin"
nowhere in the UI, emails or answers, except in an "about / licences" page.

### 9. Test tools others can reuse
- Let `munin_bench` run cases from any folder. `MUNIN_USERFAIL_DIR` already does
  this for one track, but ids must start with `uf-` or `gr-`, and categories and
  checks are fixed lists. Make these extendable.
- Add checks for: field values with tolerance, content of .xlsx and .docx, cited
  place, no access to a forbidden file, instruction in a document not followed.
- Make the judge configurable. It is pinned to one hosted Claude model, which is
  wrong for private data.
- Mark which suites are core and which are science. Core suites must pass for
  every edition.

*Done when:* an outside folder of cases runs with the released package and
produces the same kind of scorecard.

### 10. Connector interface
For sources such as file shares and mailboxes: list, fetch, detect changes, read
access rights, handle deletions. Read-only.

- First implementation: a mounted folder or SMB share. Then email (IMAP or
  Microsoft Graph).
- Incremental sync that can resume. A deleted source file leaves the index.
- Credentials are stored encrypted and never reach the model or the logs.

*Done when:* a test share with added, changed, moved, deleted and
access-restricted files is mirrored correctly after each sync.

### 11. Browser extension
A thin client for the existing API: ask about this page, save this page or PDF,
search my documents.

- Acts only on the user's click, on the current tab. Ask for the fewest browser
  permissions that work.
- Per-user login or key, revocable. Never build a shared key into the extension.
- Page content is untrusted. Test pages with hidden instructions.
- Server address, name and logo are build settings.

*Done when:* it works in Chrome and Edge against a local install, and the
hidden-instruction tests pass.

### 12. Releases others can pin
Needed from item 1 onwards, so set up the basics early.

- Semantic versions, git tags, and a changelog section "For downstream editions":
  new settings, changed behaviour, required migrations.
- Treat as the public contract: `shared/docs/BACKEND-API.md`, the extension
  interface, the persona and skill formats, documented settings, the test-case
  format. Breaking any of them means a new major version.
- Database and index migrations run forwards automatically and are tested from the
  previous release.

*Done when:* a downstream build can move from one release to the next by changing
one version number.

### 13. Experiment: is the router still needed?
Anthropic now advises one loop that loads skills and tools as needed, and keeping a
router or sub-agent only if removing it scores worse. That is vendor advice, not
proof, and not tested on models of this size.

Compare the router with a single profile on routing, user-failure and LitQA2 cases.
Run each arm twice to see the noise. Keep the router unless the simpler version is
at least as good. `search` and `source` read far more than the main loop needs
afterwards, so they have a good reason to stay.

## What we decided not to copy from coding harnesses

- **Agent teams and parallel sub-agents:** several times the cost, no measured gain.
- **Summarising earlier** to save tokens: rule-based trimming first is better, and
  Munin already does that.
- **A bash-only tool set:** suits strong coding models, not a 27B model with
  business or lab users.
- **Machinery to bring back trimmed tool results:** models rarely use it.
- **Rewriting the store as an event log:** large effort, no current need.

Studies on coding tasks find that the harness changes cost much more than success.
So judge new features on cost, reliability and safety too, and claim better answers
only when our own suites show it. The big exception is tool-call format: a mismatch
between model and parser can ruin a small model. After every model or vLLM change,
run the tool-reliability suite before anything else.

## Suggested first milestone

Items 0, 1, 1a, 2, the PDF part of 4, and the basics of 12. That gives a
downstream edition something to build on and gives Munin's own users better document
search. Items 3, 8 and 1b come next: shared documents, embedded mode and safe limits are
what a downstream pilot needs. Items 11 and 13 can wait.

## Checks before merging

```bash
python3 backend/retrieval/tests/run_suite.py --check
docker build -t munin-retrieval-tests:ci \
  -f backend/scripts/ci/retrieval-tests.Dockerfile backend/retrieval
backend/scripts/ci/run_retrieval_tests.sh
pytest backend/benchmarks/tests -q
```

Plus, by type of change:
- Router or encoder: the routing eval and the document-search test
- Turn loop, prompts or tools: the user-failure track, before and after
- Paper search or model: the full benchmark tracks and `certify`
- API: update `shared/docs/BACKEND-API.md` in the same commit

New test files need a line in `backend/retrieval/tests/suite.txt`.

## Working with downstream workspaces

- Requests arrive as files in the downstream repo (`core-requests/NNN-*.md`), with
  a short Orca message pointing to them. The file is the record.
- Before starting, check that the request is generic and has an acceptance test.
  If it is not generic, say so and suggest the extension point to use instead.
- Reply with the release tag, the settings to use, and what was measured.
- Copy nothing from a downstream repo into this one. Rebuild the example with
  synthetic data.
- For Orca commands, load the installed version's guide (`orca skills get orca-cli`
  or `orca skills get orchestration`) instead of guessing.

## Add to Munin's local CLAUDE.md

```
Munin is also the core for downstream editions. Before changing the turn loop,
retrieval, tools, prompts, settings or the API, read docs/CORE-PLAN.md.
Generic work goes here; domain-specific work goes downstream.
This repo is public: no customer or downstream details, ever.
```

`CLAUDE.md` is gitignored here, so a fresh git worktree does not contain it. Make
sure new Orca worktrees receive a copy, or their agents start without it.
