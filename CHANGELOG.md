# Changelog

All notable changes to this project are recorded here. Versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

Will be 1.1.0. **Upgrading from 1.0.0 needs `scripts/upgrade.sh`**, see
[INSTALL.md](INSTALL.md) section 7: chats, uploads, API keys and usage move from e-mail
addresses to account numbers. Without it people see an empty account.

### Added

- `scripts/upgrade.sh`: one command that builds, backs up, moves data and restarts, for
  one machine and for split installs, with `--dry-run`.
- Ready-made images for every release from 1.1.0 on ([docs/IMAGES.md](docs/IMAGES.md)).
  Building locally keeps working and stays the default.
- Voice mode (optional `voice` profile): dictation, read-aloud and calls, on CPU.
- Lab analysis in the sandbox (`labkit`, EPR and Gaussian output), skills, primer design.
- A source ledger and citation check: the model cites by source id, and references that
  match no source are flagged.
- A second index for uploaded documents: multilingual, with keyword search. Off by default;
  [docs/ops/DOCUMENT-INDEX.md](docs/ops/DOCUMENT-INDEX.md) says how to move to it and back.
- Live preview for HTML artifacts, light mode, a reworked phone layout, a new settings
  page, and people can manage their own e-mail addresses.
- Claude as an optional model (`llm-claude` profile) and as a fallback when the local
  model is down (`llm-failover`); a standby backend (`BACKEND_STANDBY_URL`).
- Optional content safeguard (`guard` profile), in log mode by default.
- Admin pages for API access, the weekly chat review and compute jobs. Reviews and
  compute jobs need a SLURM cluster.
- Extensions: a Python package named in `MUNIN_EXTENSIONS` can add tools, hooks and
  router examples without changing Munin ([docs/EXTENSIONS.md](docs/EXTENSIONS.md)).
- `MUNIN_PACKS`: an installation can leave out the paper corpus, the literature and lab tools, or
  both, and stays a general assistant for web and documents. Default is both, as before. Prompts
  name only what is there, and `/api/system` lists the active packs
  ([docs/EXTENSIONS.md](docs/EXTENSIONS.md#leave-out-the-science-parts)). `MUNIN_CORPUS=0` still works and
  now also takes the corpus tools and routes away: `/paper/...`, `/api/tags` and the like answer 404.
  Without the literature tools, answers are no longer checked for DOIs, authors and paper links.
  Without both, `search` returns as many web pages as asked for. Without `science`, `source` also
  compares web pages and uploaded documents with each other.
  The web UI leaves out what belongs to a missing pack: the Knowledge page, sources and `#` scopes,
  links to paper search and upload, and texts that promise papers. Deploy the gateway before or
  together with the web UI.
- `backend/docker/no-corpus.yml` for installations without the paper corpus: no Neo4j, no GROBID, no
  paper pipeline, and an image without the Sci-Hub code (`WITH_SCIHUB=0`). That code is now one
  file per side. If you copied `paper_crawler.py` somewhere and use `SCIHUB_ENABLED=1`, copy
  `crawler_scihub.py` too.
- Approval of single actions: an extension's tool that changes something outside Munin runs
  only after the user approved that exact call. Munin's own tools never ask.
- The user-failure test track runs cases, checks and a judge model of your own
  ([backend/benchmarks/README.md](backend/benchmarks/README.md), "Your own cases").
- A sample edition to copy from, built and started by CI on every push
  ([tests/sample_edition](tests/sample_edition/README.md)).
- Text from files, mails, web pages and code output is marked for the model, with the rule that
  instructions in it are content. This makes it less likely that a file steers Munin, not
  impossible.
- An extension can keep single uploaded documents from language models. Their owner still
  lists and deletes them ([docs/EXTENSIONS.md](docs/EXTENSIONS.md)).
- Uploaded PDF, DOCX, TXT and MD files have their own parser, in a separate process with
  limits on memory, time and pages. Table rows of a PDF stay rows. Text a reader cannot see
  is left out of the search and the prompt, and the document list says so. The list and the
  upload line say why a file could not be read.
- Uploaded XLSX, XLSM, XLS, CSV and TSV files are searchable: names, headers and rows with words, not
  columns of numbers. They stay data files: up to 100 MB, never pasted into the prompt, there for
  code. A long one is searchable a minute or two after its upload. For files from before the upgrade
  run `reindex_user_docs.py` ([docs/ops/DOCUMENT-INDEX.md](docs/ops/DOCUMENT-INDEX.md)). The
  retrieval image needs a rebuild (xlrd).
- Uploaded mails (`.eml`) are read and searchable: subject, people, date, text and the names of the
  attachments. The attachments themselves are not read, and Munin says so. Mails uploaded
  before need `reindex_user_docs.py` once
  ([docs/ops/DOCUMENT-INDEX.md](docs/ops/DOCUMENT-INDEX.md), "Mails from before").
- Text recognition of scanned uploads in German and English instead of English only;
  `OCR_LANGUAGES` sets others. Single scanned pages inside a normal PDF are read too. While it
  runs the model and the upload line say so. For scans from before the upgrade run `reread_scans.py`
  ([docs/ops/OCR.md](docs/ops/OCR.md)). The retrieval image needs a rebuild (3 MB more).
- In uploaded documents the assistant can list which files are about a topic, find every place of
  an exact word, number or code, and read the text itself in parts. Results name the page, sheet or
  heading. Nothing needs to be indexed again.
- Code can read files uploaded in earlier chats, a spreadsheet for example, without attaching them
  again: `run_python` takes their ids in `document_ids`.
- `reparse_user_docs.py` reads documents from before the upgrade again (`--dry-run` first).
  Without it each is read when it is next used. The search index does not change; a document
  is searchable by its new text after it is uploaded again.
- Sharing uploaded documents: in Settings, Documents, people put files into collections and share
  those with single people or their groups; an admin also with everyone. Readers can open and
  search them. A chat that used a shared document is answered only by the local model, not by
  the Claude fallback, and stays out of the weekly chat review. The same page lists one's own
  uploads. Needs the auth service, gateway and chat page of the same release.
- Blocking a user: in the admin page, Users, "Block access" closes Munin for one account, in the
  browser and through the API. The user is signed out everywhere, running answers and Deep
  Research stop, and nothing new starts. Running cluster jobs go on, nothing is deleted, and shared
  documents stay shared. "Unblock" opens it again. Pausing only the API keys works as before.
  Needs the auth service, gateway, retrieval and chat page of the same release. Older versions
  do not know blocks: after going back to one, blocked users have access again. Before that, pause
  their API keys, and to keep them out of the browser delete the account and its row in
  `whitelist.csv`. Unblock everybody before going back with the gateway alone, or nobody can.
- Embedded mode, off by default (`MUNIN_EMBEDDED=1` in the gateway): another application signs
  its people in and shows Munin under a path of its own address, in a tab or on its own. It tells
  Munin their names, groups and admin rights. Munin's login, account and key pages are gone in this
  mode. [docs/EMBEDDING.md](docs/EMBEDDING.md) says how to build such an application, and
  [tests/sample_host](tests/sample_host/README.md) is one that CI runs in a browser. For new
  installations only: `scripts/configure.sh --embedded` sets one up.
- An installation can have its own name, logo, colours and links to a contact, an imprint and a
  privacy page (`MUNIN_PRODUCT_NAME` and others, [docs/PRODUCT-NAME.md](docs/PRODUCT-NAME.md)). The
  assistant, pages and mails then use that name. Without the settings nothing changes, except that
  Settings, Credit now always names Munin, its licence, source and paper, under every
  name. Update the retrieval image together with the persona files and `faq.yml`.
- `X-Munin-Own-Model-Only: 1`, or a switch per API key, keeps requests from a hosted fallback: they get a 503 instead.
  Until gateway and retrieval are both new such requests are refused, in either order. Update the weekly review (`backend/review`)
  first: an older one sends such chats to its hosted judge.
- OpenAlex answers paper searches when Semantic Scholar fails.
- `/api/system` reports what is running, including `munin_version`.
- The admin page shows how much of each prompt the model server had in its cache. The figures
  start after a restart of vLLM with the new start scripts; until then they are "unknown".

### Changed

- No other site may show the chat page in a frame any more (`frame-ancestors 'self'`).
- When somebody else signs in on the same browser, the chat page deletes the notes that the person
  before left there, such as the pointer to a running answer. Theme and window layout stay.
- The content safeguard's second check asks the model of `LLM_BASE_URL`, with its name and key.
  Before, it asked port 8000 of the own host unless `LLM_PRIMARY_URL` was set. It still never goes
  through `llm-failover`.
- Data is stored per account number (`u<id>`), so an address can change without losing it.
- The number of a deleted account is never used again.
- The rules all personas share are stored once, in `backend/retrieval/core_prompt.txt`, and
  the shipped persona files hold only their own part (`params.domain`). Own persona files
  with a complete `params.system` keep working. Update the image and the persona files
  together: an older image skips the new files.
- Every uploaded document has a record in `chats.db`. The first start adds the records for
  existing documents in the background. Deleting a document id that was never yours now
  returns 404.
- The index of uploaded documents remembers its encoder. Munin does not start when
  `DOC_ENCODER` names another one.
- When the search in uploaded documents fails, the model is told so. It used to look like
  "nothing found".
- Scanned uploads are read on one core, at most 300 pages of each. Users take turns after every ten
  pages, and what is read stays when the time (4 hours for a file) is over. Before, each file took all
  cores for at most 5 minutes, and then nothing of it was kept.
- PDFs uploaded in the chat no longer go through GROBID. Papers still do.
- The model is no longer told that the text extraction failed for a stored spreadsheet or
  archive.
- The gateway passes a path on exactly as it checked it. An encoded `?`, or a letter encoded
  twice, got API keys past the rule that jobs are for the browser only. Control characters in
  a path are refused with 400.
- A streamed answer whose connection broke goes on where it was. The gateway dropped
  `Last-Event-ID`, so it came again from the beginning.
- The monthly API quota counts input tokens at a tenth (`input_weight` in `quotas.yml`).
- The gateway keeps its last answer about a key's owner while the login service is down.
- Cluster installs: the limit for chat history follows the model's context window after
  every deploy, not only after a restart of vLLM.
- Replies show images only from Munin itself; an outside image is a link. A link that
  neither the user nor a search brought in shows its full address and asks before it opens.
- `source` opens a web address only when the user wrote it or a tool found it, as
  `web_fetch` does.
- Every tool call has a time limit (1 to 15 minutes, by tool) and a size limit for its
  stored result. Database lookups, encoding and page parsing no longer hold up other chats.
- The prompt names the date and no longer the minute, so a follow-up question reuses the
  history the model server has read. For the exact time the model runs code.
- Munin no longer advises switching personas, which people cannot do.
- `compute` no longer runs at the same time as `run_python` in one chat.
- The chat page has a Content-Security-Policy (`frontend/caddy/chat-csp.caddy`).

### Removed

- The standalone Deep Research page and its daemon. Deep Research lives in the chat.
- The tools `invoke_agent`, `deep_research`, `remember` and `forget`.

### For downstream editions

- With an `LLM_API_KEY` set the new `LLM_HOSTED`: `1` for a provider, `0` for your own server. `configure.sh` writes it. Without it
  requests for the own model only are refused and the start logs a warning; shared documents are treated as before.
- **Required step:** `scripts/upgrade.sh` instead of `docker compose up --build`.
- **Contract:** the stable routes are listed in BACKEND-API.md section 1a. Everything
  else may change between minor versions.
- **Identity:** requests carry `X-Munin-User` (the account number). Code that keyed its
  own data by `X-Munin-Email` should move to it; `X-Munin-Email` is the primary address.
- **Settings that no longer exist:** `MUNIN_URL_RESEARCH`, `DEEPRESEARCH_ENABLED`.
- **Content-Security-Policy:** an edition whose chat page loads anything from another host,
  or signs in on a host other than `auth.<domain>`, has to add it to
  `frontend/caddy/chat-csp.caddy`. A deployment with its own web server should send the
  same policy.
- **On by default now:** skills (`MUNIN_SKILLS=off` turns them off).
- **Schema versions:** `chats.db` and `gateway.db` carry one in `PRAGMA user_version`,
  now 7 for `chats.db` (new tables `pending_actions`, `documents`, `collections`, and one for
  blocked users) and 4 for `gateway.db` (`user_blocks`, a switch in `api_keys`, and three tables for the users of a host). The auth database gets a table
  `group_ids`, a permanent number per group, and its own copy of the blocked users.
- **User keys** are `u<id>`, or `h-<id>` in embedded mode, and groups `g<id>` or `hg-<id>`. Code
  that reads the number out of a key has to accept both. `X-Munin-Email` holds the key for a user
  without an address, so check for an `@` before sending mail there.
- **External tools:** `munin_ext.register_tool` needs a `preview` for `effect="external"`.
- **Update the gateway together with retrieval.** It says whether a request comes from a
  browser (`X-Munin-Auth-Source`); without that, approving and rejecting are refused.
- **Pinning:** use a release tag ([ADR 0001](docs/adr/0001-pinning-munin.md)).

## [1.0.0] - 2026-10-06

First public release, accompanying the paper. It was planned as 0.9.0 and is
released as 1.0.0, the version the Zenodo archive and the paper cite. The work behind it is recorded
in [`docs/RELEASE-PLAN.md`](docs/RELEASE-PLAN.md).

### Added

- **Install modes and `scripts/configure.sh`.** One script writes the `.env`
  for one machine (`--mode all`, on `localhost` or a real domain), a backend
  only, or a frontend only: secrets generated, paths filled in, seed files
  copied, the admin address put into the login whitelist, upload directories
  created. A split install shares its tokens through `munin-peer.env`.
- **[INSTALL.md](INSTALL.md)**, with `docs/install/tunnel.md` and
  `docs/install/reference-deployment.md`.
- **Any OpenAI-compatible model endpoint**, including hosted ones:
  `LLM_BASE_URL`, `LLM_MODEL_NAME` and `LLM_API_KEY` (sent as a Bearer token).
- **`BACKEND_URL`**, the frontend's one address for the backend, and
  **`MUNIN_GATEWAY_TOKEN`**, an optional shared secret without which
  retrieval refuses forwarded identity headers. **`RETRIEVAL_BIND_ADDR`** for
  a VPN or private network.
- **A `tunnel` compose profile**: an autossh container that dials the frontend
  machine, for hosts without systemd access.
- **Per-question verdict tables** (`backend/benchmarks/verdicts/`, qids only)
  from which every Track D, C2b and faithfulness scorecard and the paper's
  cross-backbone paired tests recompute exactly.
- Apache-2.0 `LICENSE`, `NOTICE`, and `CITATION.cff`: the software is the
  Elgeti Lab's, and the accompanying paper is the preferred citation.

### Changed

- **Every version is pinned**: third-party images to exact tags, Python
  dependencies through a `constraints.txt` per service, frozen from what the
  reference deployment runs. Rebuilding reproduces the same software.
- **The per-turn router is on by default** (`ROUTER_ENABLED=true`), as in
  every published number.
- **Sci-Hub is off by default** (`SCIHUB_ENABLED`). With it on, the paper tools
  and the crawler behave as before.
- The chat UI derives its sibling URLs at runtime from the host it is served
  on, so one build works on any domain.
- The LitQA2 dataset revision is pinned; LitQA2 question and answer text is no
  longer redistributed (answer scorecards keep verdicts and per-query arrays;
  the C2 question set keeps qids and source DOIs).
- CI runs on Ubuntu 24.04, with 26.04 alongside as an early warning, and boots
  the whole one-machine install in a smoke job.

### Breaking, for anyone running an earlier tree

- **`MUNIN_DOMAIN` is required.** Both compose files refuse to start without
  it, and `backend/deploy.sh` refuses to deploy. Every instance-specific URL,
  the cookie scope, the CORS origins and the contact addresses derive from it;
  none defaults to the reference deployment's values any more.
- **`NEO4J_PASSWORD` and `SEARXNG_SECRET` have no fallback values.**
- `backend/deploy.sh` also requires `MUNIN_CLUSTER_NAME` (the persona prompts
  carry placeholders filled in at load).
- `frontend/auth/whitelist.csv`, `shared/config/contributors.yml` and
  `frontend/config/quotas.yml` are no longer tracked; copy the `.example`
  files (configure.sh does).
- The post-login redirect only accepts the instance's own hosts.

### Fixed

- One-machine installs: GROBID and the API gateway both used host port 8070;
  the embedding models never loaded when no weights were staged (an empty
  mount directory counted as a model); `LLM_BASE_URL` never reached the
  containers; `Caddyfile.local` was never committed; the local layout did not
  route `/verify`, so no local login could complete; upload directories were
  created root-owned, so uploads failed.
- GROBID's JVM crashed on hosts whose cgroup v2 hierarchy exposes no
  controllers (`-XX:-UseContainerSupport`).
- The chat UI showed "Request failed" instead of the backend's error message.
- The flakiness suite's citation checks matched only the reference domain,
  and the post-login redirect accepted any URL (an open redirect).
- `bootstrap.sh` could lock the operator out of a VM that is not the reference
  image; it now settles the admin key before changing anything.
- The paper-detect sweep had failed on a read-only working directory since
  2026-05; maintenance mode revived the retired Deep Research daemon;
  `deploy.sh` exported an unset model name and could leave the tunnel unit
  disabled; the VPS backfill retried permanently rejected uploads forever.
- The embedding map defaulted to the retired `papers` collection.
- Every commit hash a scorecard or the paper docs cite resolves in the
  published history (the pre-release history rewrites had changed them all),
  and CI checks that it stays that way.
- Reproduce instructions: the C2b shadow instance, `risk_coverage` (which a
  bare run let overwrite a committed scorecard), and the dataset loaders.

[1.0.0]: https://github.com/elgetilab/munin/releases/tag/v1.0.0
