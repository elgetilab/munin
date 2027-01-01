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
  NCBI's interface, because that is how the page itself is read. The checks on authors and paper links still run; they only read what tools
  returned. Splitting them is E5.
- `search` skips the tiers that are not there and says so in `coverage_note`. `source` answers
  a DOI or title it cannot look up with the reason, and reads a page whose address contains a
  DOI as a page; Deep Research passes the address along for that. `source` offers
  `mode='compare'` only with a pack, because it takes DOIs (E4). Both still import the paper modules (E4), and `search` still returns at most
  three web hits when the web is all there is.
- Sci-Hub: in the retrieval service its code is one file now, `scihub.py`. The crawler's part
  and leaving both out of image and mount are open.

## Alternatives

- **One `science` pack.** Cannot express Lite.
- **One pack per feature.** Too many combinations to test.
- **Make science the first public extension.** It needs routes, UI and startup work, and
  would freeze all of that as contract.

## Consequences

- E4 is a real refactor of `source` and `search`, and carries the most risk here.
- Personas and tool descriptions name disabled tools today. They are built from the active
  packs.
