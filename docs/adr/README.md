# Architecture decision records

One file per decision that downstream editions depend on or that is costly to reverse.
They belong to [CORE-IMPLEMENTATION-PLAN.md](../CORE-IMPLEMENTATION-PLAN.md), which
defines the slices. Other design notes stay in
[DECISIONS.md](../../shared/docs/DECISIONS.md).

**Status:** proposed, accepted, rejected, or superseded by another record. An accepted
record is not rewritten. A later one replaces it.

| No. | Decision | Slices | Status |
|---|---|---|---|
| [0001](0001-pinning-munin.md) | Editions pin a release tag; images are published and can be built locally | A2, B8 | accepted |
| [0002](0002-public-contract.md) | A small, marked public contract | A2, B1 | proposed |
| [0003](0003-migrations.md) | Versioned, forward-only migrations per store | A2, C5 | proposed |
| [0004](0004-regression-evidence.md) | Exact checks block, model evals advise | all | proposed |
| [0005](0005-extension-loading.md) | Extensions register at startup through one module | B1 | accepted |
| [0006](0006-tool-effects-and-gate.md) | Three effect levels, checked in the executor | D2, D3 | accepted |
| [0007](0007-exact-action-approval.md) | Approval ends the turn; the server runs what was approved | D3 | accepted |
| [0008](0008-tool-limits.md) | Every tool has a time and an output limit | D1 | accepted |
| [0009](0009-prompt-layout.md) | Changing context goes into the new user message | B3 to B6 | proposed |
| [0010](0010-core-prompt.md) | One core prompt file plus a domain block | B2, G7 | accepted |
| [0011](0011-document-encoder.md) | Documents get their own encoder and a new collection | C2, C4, C5 | proposed |
| [0012](0012-keyword-search.md) | Keyword search in Qdrant, beside the vectors | C4, C5 | proposed |
| [0013](0013-document-parsing.md) | Uploads get their own parser, in a separate process | C3, C6, F1, F2, F6 | proposed |
| [0014](0014-document-access.md) | Rights live in SQL, with a copy in the search index | C1, C5, D4, D5 | accepted |
| [0015](0015-packs.md) | Two packs, corpus and science, on the internal registry | E1 to E7 | proposed |
| [0016](0016-embedded-mode.md) | The host proxies one path to the gateway | D6 to D8 | proposed |
| [0017](0017-product-name.md) | Name set at run time, except in the chat bundle | D9 | proposed |
| [0018](0018-office-output.md) | Check Office files with LibreOffice, deliver the original | F3, F4 | proposed |
| [0019](0019-connectors.md) | Connectors are workers that hand files to retrieval | G1 to G3 | proposed |
| [0020](0020-extension-credentials.md) | The browser extension uses scoped, expiring keys | G5, G6 | proposed |
