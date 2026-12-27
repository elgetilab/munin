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

## Alternatives

- **One `science` pack.** Cannot express Lite.
- **One pack per feature.** Too many combinations to test.
- **Make science the first public extension.** It needs routes, UI and startup work, and
  would freeze all of that as contract.

## Consequences

- E4 is a real refactor of `source` and `search`, and carries the most risk here.
- Personas and tool descriptions name disabled tools today. They are built from the active
  packs.
