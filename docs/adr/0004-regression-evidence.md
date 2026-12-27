# 0004: Exact checks block, model evals advise

- Status: **proposed**
- Date: 2026-12-27
- Slices: all

## Context

CORE-PLAN asks for the user-failure track after each moved block and that no suite gets
worse. By the repo's own noise model, two sets of three full runs resolve a difference of
about 8 passes, at a level of 20 to 24 out of 111. More repeats barely help, because runs
drift between days. Three repeats took about 8.5 hours per arm on the previous model.
REVIEW-LOOP-PLAN.md already says the case set is not a gate.

## Decision

A change blocks on:

1. Byte-equal snapshots at default settings: rendered prompts, tool schemas, request
   bodies, routes. An intended difference is named in its commit.
2. The hermetic suite and the CI jobs for the parts touched.
3. The document-search scorecard, for document search.

Model evals advise: 5 to 10 runs per arm on the cases concerned, mechanical checks first,
and one full 3 against 3 per milestone. A drop beyond run-level noise stops the change
until it is explained.

The judge is configurable, with today's as default. Scorecards from different judges are
never compared.

## Alternatives

- **Hard gate on the full suite.** It would fail good changes at random and still miss
  real losses.
- **No evals.** Snapshots cannot judge an intended change.

## Consequences

- Small quality losses can pass unseen. The review loop on real chats is the second net.
- Refactors that keep output identical come first, because they are cheap to prove.
