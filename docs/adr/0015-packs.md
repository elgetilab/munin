# 0015: Two packs, corpus and science, on the internal registry

- Status: **proposed**
- Date: 2026-12-27
- Slices: E1 to E7

## Context

`MUNIN_CORPUS=0` turns off encoders and one text block. Tools go through a separate,
hand-kept list, and no setting covers routes or UI. Lite wants literature tools without a
corpus. Another edition may want neither. `source`, `search` and Deep Research are general,
but built on the paper modules.

## Decision

- `MUNIN_PACKS=corpus,science`, both on by default.
  - **corpus**: indexed papers, citation graph, tags and map, ingest.
  - **science**: scholarly search, DOI and author checks, BibTeX, primers, structures,
    labkit.
- `MUNIN_CORPUS=0` and `MUNIN_DISABLED_TOOLS` keep working.
- `source`, `search` and Deep Research are core. Search tiers and source resolvers come
  from packs. LaTeX is core and can be disabled by name.
- Artifact-link checks and the source ledger are core. DOI, author and paper-link checks
  belong to science.
- `/api/system` lists active packs, and the UI reads that one field.
- Saved artifacts of a disabled pack still open.
- Off at run time first. Only Sci-Hub code is left out of the build and mounts at first;
  the rest can follow after E4.

## As built (E1, E2)

- `backend/retrieval/packs.py` holds the table: tools, routers, startup steps, hooks and page
  parts of each pack, and the list of core tools. Every tool of Munin's own is in exactly one
  of the three; a test fails for a new tool without an entry. Extension tools are in none.
- `MUNIN_PACKS` set but empty, or `none`, switches both off. An unknown name stops the start.
  `MUNIN_CORPUS=0` takes the corpus away, whatever `MUNIN_PACKS` says.
- **corpus**: `paper_search`, `get_citations`, `get_references`, `get_author_papers`,
  `get_paper_pdf`, `check_papers_availability`, `browse_tag_papers`. **science**:
  `semantic_scholar_search`, `paper_lookup`, `s2_get_citations`, `s2_get_references`,
  `export_citations`, `show_protein`, `design_primers`. `export_citations` is in science and
  not in corpus because it asks doi.org.
- **Texts are not built from parts.** Personas, tool descriptions and the FAQ stay written for
  a full Munin. Without a pack, `pack_texts.py` replaces the passages that would lead to
  something missing. Conditions inside the texts would have touched one-line persona files
  that are deployed apart from the service, and made "byte for byte as before" harder to keep.
  The price: whoever rewords such a passage has to reword its entry. Two tests say so, one for
  a passage that is found no more, one for a text that names a missing tool.
- Skills and FAQ topics carry `pack:` in their own file and are left out without it.
- The router's profiles and examples stay as they are in every mode: all three profiles exist
  and have `search` and `source`. Research without packs is research on the web.
- Routes of a missing pack are refused, not removed: 404 with `code: "pack_off"`. So the API
  description is the same in every mode. The science pack has no routes. The one of a saved 3D
  view belongs to artifacts and stays.
- `/retrieve` and `/sources` stay in `main.py`, because they also serve web and Notion.
  Without a corpus `/retrieve` has no paper hits.
- What runs without the science pack besides its tools: no DOI registry check of an answer, no
  completing of references from Crossref, no labkit hints, no reference following in Deep
  Research, and no asking Semantic Scholar, Crossref and PubMed who wrote a web hit
  (`bibref.py`; with the corpus, only the corpus is asked). Such a hit says
  `metadata_available: false`. `web_fetch` still reads an article at PubMed Central through
  NCBI's interface, because that is how the page itself is read.
- `search` skips the tiers that are not there and says so in `coverage_note`. `source` answers
  a DOI or title it cannot look up with the reason, and reads a page whose address contains a
  DOI as a page; Deep Research passes the address along for that.

## As built (E3, E5)

- **Checks of an answer.** `science_checks.py` holds what only literature needs: the DOI check
  (which is in `citecheck.py`), completing references from the registry, and the warnings about
  authors and paper links that no tool returned. `chat_service.py` imports it only with the
  science pack. So without the pack no registry is asked, and no sentence of these checks reaches
  the user or the model. Links to files, the source ledger and claimed actions are core and do
  not change.
- The ledger no longer borrows from `citecheck.py`; the helpers that read a typed reference moved
  the other way. Without science its records stay as the tools gave them, and the rule the model
  gets no longer says that references are checked. A DOI found to be bad while the pack was on
  stays unlinked after it is switched off.
- `bibref.py` is loaded only with a pack. Recognising an identifier in an address and NCBI's rate
  limit, which reading a page needs, are in `identifiers.py`.
- With the corpus and without science, an invented link to a paper page is not noticed, because
  this check belongs to science.
- 81 answers, 22 of them from real models, go through whole turns in a test and are compared with
  what the code said before the split: saved message, events, ledger rows, prompts, lookups, counters.
- **Sci-Hub** is one file per side: `scihub.py` in the retrieval service and `crawler_scihub.py`
  beside the crawler. Both sides work when it is not there. `WITH_SCIHUB=0` builds the image
  without `scihub.py`, in no layer. The default image has it, switched off, as before.
- **Without the corpus** `backend/docker/no-corpus.yml` goes on top of the compose file. It puts an
  empty folder where the paper pipeline is mounted, builds with `WITH_SCIHUB=0`, sets
  `MUNIN_CORPUS=0` and keeps the services of the corpus off. A compose file cannot read this from `MUNIN_PACKS`, so it is a
  second setting. `lite.yml` does the same on its own. Ready-made images contain `scihub.py`.
- **`deploy.sh`**: when `MUNIN_PACKS` in `cluster.env` lacks the corpus, it installs `no-corpus.yml`
  beside the compose file, stops before it changes anything if `COMPOSE_FILE` there does not name
  it, and `deploy.sh pipeline` installs nothing. The trial copies of `deploy.sh instance` and
  `measure` are made from the base file alone: they still mount the pipeline folder, which is then
  empty, and `measure` builds the full image.

## As built (E6)

- The page reads `packs` from `/api/system` in one place, `frontend/webui/src/lib/installation.ts`,
  and goes by two facts: whether there is a corpus, and whether there is any tool for papers.
  The science pack has no part of the page of its own, so with the corpus alone the page is the
  same as with both.
- Without the corpus there is no Knowledge page, map, Sources panel, `#` scope, link to the
  site's pages for paper search and paper upload, and no word about the collection in the admin
  tabs. `/knowledge` and the presenter page `/demo` lead to the chat with a sentence. Without both packs the texts for the
  Research mode, `source` and the voice call do not promise papers either.
- Saved chats stay as they were. Only a link to our own file of a paper, which would be refused,
  leads to doi.org.
- Until the answer is there, or when the server names no packs, the page shows everything. Requests
  to addresses of the corpus wait for the answer, so the Sources button comes one request later
  than before. They wait at most one second, and once in a page: a slow answer must not hold up an
  installation that has the corpus. Without a corpus the links are therefore there for a moment on
  each load.
- After a failure, or when the gateway only has facts it saved before there were packs, the page
  asks again by itself, five times in 77 seconds. In these cases, and when the answer takes longer
  than the second, a page without a corpus does send requests that answer `pack_off`. It hides the
  parts when the answer comes.
- The gateway passes `packs` on even when the backend names no model. Before, it held such an
  answer back as a whole.
- The browser tests fail when the page asks for, or links to, an address that answers `pack_off`.
- Not done: the static site (landing page, documentation, and the pages for paper search and
  upload themselves) still describes a full Munin.

## As built (E4)

- `search`, `source`, Deep Research and the query expansion import no paper module. They go
  through `mcp/tools/evidence_parts.py`: a **tier** is one place `search` looks in (when it is
  asked, network permission, places kept, least relevance, its rows as hits, what `source` reads
  for a hit), a **resolver** is one kind of reference `source` reads (what it takes, in which order,
  how it gets the text), and there is one place each for the passage search and for the references
  Deep Research follows. Internal, not part of the extension contract.
- Core registers the web tier, web addresses and uploads. `corpus_parts.py` adds the corpus tier,
  passages and papers by title; `science_parts.py` Semantic Scholar, Unpaywall and the references.
  Papers by DOI or arXiv id are in `paper_reading.py`, which comes with either pack: looking up
  metadata and finding the file go through both, so it still asks which pack is on.
- "At start" is the import of `mcp/tools/__init__.py`, which imports the modules of a pack only
  when it is on. `packs.py` lists them. `bibref.py` is not among them: with a pack the web
  tools and the answer checks of science load it themselves, without one nobody does. The routers are not either, because their
  routes answer 404.
- What core still says itself: the names of the three tiers, which every answer counts also where
  one is missing, and the sentences about what a missing pack would have done, because what is
  not there cannot say so (`_unreachable` in `source.py`, `_not_searched` in `search_agent.py`:
  the only places where the two ask which pack is on). The least relevance of Semantic Scholar's
  hits stays in `search_agent.py`, because the same number decides whether the corpus was enough.
- With both packs, and with science alone, 156 calls are compared with the code before: requests,
  order, times, answers, traces (`tests/test_evidence_unchanged.py`). It includes today's oddities.
- Different on purpose: where the web is the only tier it fills as many places as asked for
  (the least relevance still holds). `mode='compare'` is offered everywhere. **Without science**
  it also compares pages and uploads and names what it could not read. **With science** it takes papers
  only and passes over other references without a word, as before, because Lite and the full Munin
  were to stay unchanged.
- For `search`, uploads as a tier (F5) are one more registration. Tests add such a tier with and
  without packs: files of the same name stay apart, a tier that fails has found nothing (only an
  error of the corpus still ends the search, as before), and without a tier of papers the web fills
  what the other leaves. Deep Research needs more than the registration: it keeps only hits
  with a DOI or an address, and builds the reference itself. Whether it may read uploads is for
  F5 to decide.

## As built (E7)

- On every push CI starts a Munin with `MUNIN_PACKS=none` and uses it over HTTP as somebody who is
  signed in. This is the sample host, which ran without packs already, with one more step
  (`check.py work`). It is not a third sample.
- It asks two questions in one chat and opens the chat again; uploads two documents and asks for
  what is in one of them (`search_user_docs`); has a file made by code (`run_python`), follows the
  link in the answer and compares the content; and asks for a tool of the corpus, which is not there.
- Then it looks at what the model was sent: only tools of the core, and no prompt or tool
  description names one of a pack.
- After that, and before the checks that provoke errors, the logs of retrieval, gateway and sandbox
  must have no error. `tests/sample_host/watch.py` is loaded into the Python processes of these three
  and writes down every name or address that is not a service of the project, private ones too, and
  every import of a module that belongs to a pack. The network has no way out, so an attempt would
  otherwise only be a failed call. At the end the watch has to notice attempts made on purpose. It
  sees only what goes through Python's sockets, and not the code people run in the sandbox, which
  has no network.
- **Real**: gateway, retrieval, sandbox (without TeX), Qdrant, the page. **Not real**: the language
  model (`stub_llm.py`, which calls the tool that a message names if it is offered, looks for it with
  `tool_search` if not, and answers with the tool's result) and the encoder. `encoder.py` makes one
  that is loaded like the real one and only compares spelling, so nothing is downloaded. How good
  search is, is not tested here. The real encoders are loaded by the weekly smoke test.
- The safeguard is set to `off` there. Without its service it logs an error for every question.

## Alternatives

- **One `science` pack.** Cannot express Lite.
- **One pack per feature.** Too many combinations to test.
- **Make science the first public extension.** It needs routes, UI and startup work, and
  would freeze all of that as contract.

## Consequences

- E4 is a real refactor of `source` and `search`, and carries the most risk here.
- Personas and tool descriptions name disabled tools today. They are built from the active
  packs.
