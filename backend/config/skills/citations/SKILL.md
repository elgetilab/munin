---
name: citations
description: Exporting formatted citations (BibTeX, RIS, CSL-JSON, APA and other styles) for DOIs with export_citations.
# Source: backend/retrieval/mcp/schemas.py (export_citations description), backend/retrieval/mcp/tools/citations.py,
# shared/personas/chat.json (routing reminder), backend/retrieval/bibref.py (why author names come from tools).
pack: science
triggers:
  extensions: [.bib, .ris]
  mime: [application/x-bibtex, application/x-research-info-systems]
  keywords:
    - 'bibtex|\.bib\b|\bris\b|csl.?json'
    - 'zotero|mendeley|endnote'
    - '(export|format)\w* (the |these |my )?(citations?|references?)'
    - '\b(apa|chicago|vancouver|ieee|nature)\b.{0,20}\b(style|format)'
  tools: [export_citations]
---
For BibTeX or other formatted citations of DOIs, use `export_citations`, not
`paper_lookup` and not a search.

`export_citations(dois=[...], format=...)`:
- dois: DOI strings without the https://doi.org/ prefix, at most 50 per call.
- format: bibtex (default), ris, csl-json, apa, chicago, nature, ieee,
  vancouver.
- It asks doi.org for each DOI (content negotiation, any registrar: Crossref,
  DataCite, mEDRA) and returns the formatted strings, ready for Zotero,
  Mendeley, EndNote or a LaTeX bibliography.

Each DOI comes back on its own: a per-DOI error ("DOI not found", "registrar
does not support this format for this DOI", a timeout) does not fail the
others. Report the DOIs that failed and why; do not write an entry for them
from memory.

The strings come from the registrar: hand them over as returned. Authors,
titles and years in a citation must come from a tool result, never from
memory.

For a LaTeX document, pass the BibTeX as compile_latex's `bibliography`
(see the latex skill).
