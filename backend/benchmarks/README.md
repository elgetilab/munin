# Munin retrieval evaluation harness

Paper-grade, reproducible retrieval benchmarks. Build spec:
`../../docs/paper-track/RETRIEVAL-EVAL-SPEC.md`; suite-wide plan:
`../../docs/paper-track/EVAL-SUITE-MASTER-PLAN.md`. This folder is benchmark code only - it
never ships in `deploy.sh`, and it only ever *reads* the production Qdrant /
Neo4j (BEIR subsets get their own `eval_*` collections in Phase 3).

## Status

| Phase | What | State |
|---|---|---|
| 1 | metrics (nDCG/Recall/MRR/Hits), paired bootstrap, Wilcoxon | **done** |
| 2 | retrievers (BM25, SPECTER-dense, Agent, citation-rerank, RRF, 2-hop) | **done** |
| 3 | BEIR runner | **done** (SciFact validated: BM25 0.652 ≈ published; SPECTER 0.479) |
| 4 | local pool benchmark | 4a done (extractor); 4b needs a hand-curated `queries.jsonl`; only 42 candidates so far |
| 5 | LitQA2 anchor | **done** - retrieval (agent recall@10 0.44 on SPECTER, **0.73 on BGE-large**) + answer (acc 0.43 SPECTER, 0.50 BGE, then 0.864 on the agent architecture; PaperQA2 0.66). Tracks B/C/D/T11 live in `RESULTS.md`; headline Track D re-measured on Qwen3.8-27B 2026-08-26; third backbone gpt-oss-20b 2026-09-16 and the retired Qwen3.6 re-run 2026-09-17/18, both as eval-only instances via `scripts/run_suite.sh` |
| docsearch | uploads and document search, no language model (`munin_bench/docsearch/README.md`) | **done** - baseline 2026-12-27: passage recall@5 0.349 |
| E | regression harness - `run_all` → committed `scorecards/`, `compare` paired-diff | **done** |
| - | encoder bake-off (BGE/E5 ≫ SPECTER-v1 on SciFact + Munin pool; see `RESULTS.md`) | **done** |

**Regression harness (Track E):** `python -m munin_bench.pipelines.run_all
--tag <label> --encoder bge-large --tracks litqa2-retrieval[,litqa2-answer]`
writes a provenance-stamped `scorecards/<date>_<tag>.{json,md}` (committed, with
per-query arrays). `--encoder` defaults to `specter-v1`, the retired collection,
so pass it every time; `beir-scifact` is SPECTER-only and cannot share a run
with the BGE tracks. `python -m munin_bench.pipelines.compare <old>.json <new>.json` diffs
two runs with a paired bootstrap - the before/after check for a model or encoder
swap.

**Corpus provenance:** every arm stamps the collections it searched and their
point counts into its `*.meta.json` sidecar at capture time, and `compare`
hoists them to the scorecard's `corpus` field when the arms agree. Counting at
capture matters because `papers_bge` grows with ingest and `papers_chunks` was
built mid-2026-08, so a count taken at scoring time can name a different corpus
than the arm read. An arm that does not search production overrides the names:
`MUNIN_EVAL_PAPERS_COLLECTION` / `MUNIN_EVAL_CHUNKS_COLLECTION`, which is how
`run_suite.sh` stamps the Track C2b absent arm with its shadow pair.

`AgentRetriever` is THE production retriever (the chat agent's `paper_search`
path). `CitationRerankRetriever` is the search-page config, reported alongside.

## Environment

Phase 1 needs only `numpy`, `scipy`, `pytest` (present in the base anaconda
env). Phase 2's live gate needs the SPECTER stack. On hugin the paper-pipeline
venv already has `sentence-transformers`, `qdrant-client`, `neo4j`; only
`rank_bm25` is missing, so the lightweight setup is:

```bash
PYBIN=/opt/munin/services/pipeline/venv/bin/python
$PYBIN -m pip install --target=$HOME/.cache/munin_bench_deps rank_bm25
```

(For a clean machine: `python -m venv .venv && pip install -r requirements.txt`.)

## Run the tests

```bash
python -m pytest backend/benchmarks/tests/      # 87 tests, under a second
```

Pure-function tests (metrics, bootstrap, Wilcoxon, citation-score math, RRF
math) - no infra needed.

## Run the Phase 2 gate (live sanity check)

Instantiates all seven retrievers and runs `"protein folding"` against the live
paper collection (`PAPERS_COLLECTION`, `papers_bge` in production), printing
top-3 each. `NEO4J_PASSWORD` is in the cluster env file.

```bash
cd backend/benchmarks
export NEO4J_PASSWORD=...        # from the cluster .env
PYTHONPATH=$HOME/.cache/munin_bench_deps:. \
  /opt/munin/services/pipeline/venv/bin/python -m munin_bench.pipelines.gate_phase2
```

Expected: `GATE PASS` with every retriever returning 10 hits.

## Run a BEIR subset (Phase 3)

```bash
cd backend/benchmarks
PYTHONPATH=$HOME/.cache/munin_bench_deps:. MUNIN_BENCH_SPECTER_DEVICE=cpu \
  /opt/munin/services/pipeline/venv/bin/python -m munin_bench.pipelines.run_beir \
  --subset scifact          # or nfcorpus | scidocs | trec-covid | csfcube
```

Builds an isolated `eval_<subset>` Qdrant collection (SPECTER over
`title\n\nabstract`, matching production), runs BM25 / SPECTER-dense /
citation-rerank / RRF[BM25,SPECTER], writes
`results/beir/<subset>/summary.{json,md}`. The eval never touches `papers`.
SPECTER embeds on CPU by default (GPUs busy with vLLM); set
`MUNIN_BENCH_SPECTER_DEVICE=cuda` for large subsets (trec-covid is 171k docs)
when the cards are free. `--rebuild` drops + re-embeds the collection.

**Validation (SciFact):** BM25 nDCG@10 = 0.652 reproduces the published BEIR
number (~0.665), and our metric is bit-identical to `pytrec_eval`. SPECTER-v1
dense = 0.479 (a citation embedder, expectedly below BM25 on claim queries);
citation-rerank degenerates to dense on BEIR (no graph), confirmed empirically.
See `../../docs/paper-track/RETRIEVAL-EVAL-SPEC.md` Phase 3 for the gate rationale and the
`\n\n`-vs-`[SEP]` production finding.

## Frozen variant set (AgentRetriever)

The agent retriever fans a query out to a FROZEN variant set rather than a
live LLM expansion (a paper-grade benchmark can't depend on a non-deterministic
expander). The LitQA2 variants behind claim 4 live in
`data/litqa2/litqa2_variants.json`, which is NOT committed: it is keyed by
LitQA2 question text, which is not ours to redistribute. A clone without it
regenerates the set with the current model, so its Recall@10 need not match
the published 0.73 exactly. The local-pool set is a Phase 4 deliverable;
until then the gate uses an inline demo set. Regenerate with:

```bash
python -m munin_bench.frozen_variants.regen_variants \
  --queries data/local/queries.jsonl --out munin_bench/frozen_variants/local_pool_variants.json
```

Track A measures the *ranker* on the frozen input; expansion drift under a
model swap is a live-harness behaviour measured by Track D/E, not here.

## User-failure regression track (Track UF)

A private test set built from real conversations where Munin failed a user:
reported chats, corrections, re-asks and error markers. Each case replays the
user's turns against the live chat API. Mechanical checks cover empty answers,
error markers, links to artifacts that do not exist, DOIs that do not
resolve, tools, files and language. A pinned Claude Opus 5.5 judge then grades
the final answer against a rubric whose facts were verified when the case was
written.

The cases are user text, so they are **not in git**. They live in
`/opt/munin/data/evals/user-failures/` (mode 700, created by `deploy.sh`;
override with `MUNIN_USERFAIL_DIR`). Answers and verdicts stay there under
`runs/<tag>/`. Committed scorecards in `scorecards/userfail/` hold case ids,
categories, tiers and pass/fail only. This is an internal regression track,
not a paper scorecard, so it is not copied into `docs/paper-kit/`. Users are
told about it in the guide (`#quality`).

```bash
cd backend/benchmarks
pip install --target=$HOME/.cache/munin_bench_deps_userfail anthropic   # once
export ANTHROPIC_API_KEY=...          # or `ant auth login`
UF="env PYTHONPATH=$HOME/.cache/munin_bench_deps_userfail:. python3 -m munin_bench.userfail.run"
$UF validate
$UF run   --tag 2026-11-24_sage --workers 2     # replay + mechanical checks (resumable)
$UF judge --tag 2026-11-24_sage                 # Batch API, about $5-10 per 100 cases
$UF score --tag 2026-11-24_sage                 # -> scorecards/userfail/<tag>.json
$UF recheck --tag 2026-11-24_sage               # re-run the checks on stored answers (checker fixes)
$UF compare scorecards/userfail/A.json scorecards/userfail/B.json
$UF compare A_r1.json,A_r2.json,A_r3.json B_r1.json,B_r2.json,B_r3.json   # replicates
```

A harness step that only rewrites the final answer (today: `citecheck` in
enforce mode) is measured without replaying: `python -m
munin_bench.userfail.postfix --src <tag> --out <tag>+cc [--ids ...]` applies
it to stored answers, carries the verdicts of unchanged answers over, and the
two arms then differ in that step alone. Judge and score `<tag>+cc` as usual.

Single runs are noisy: on the first baseline, 12 of 77 cases and 64 of 249
rubric points flipped between two runs with no relevant change. Compare arms
of 2 to 3 replicates each. `compare` then uses the per-case pass rate over the
replicates, and also tests rubric points met (`criteria`), which moves before
whole cases do.

Each scorecard stamps the harness (git sha, retrieval image) and the served
model (`/api/system`). `compare` reports the fixed and regressed cases with
an exact McNemar p, per tier. To separate the two causes, change one thing
per pair of runs: same model with a new harness measures the harness, and the
same harness with a new model measures the model. Mechanical-tier cases mostly
measure the harness; rubric-tier cases mostly measure the model.

### Your own cases

The same runner takes cases, checks and a judge from outside Munin:

```bash
OWN="--cases /srv/my-cases --id-prefix acme --checks /srv/my_checks.py --out /srv/my-results"
$UF validate $OWN
$UF run   --tag t1 $OWN
export MUNIN_JUDGE_API_KEY=...        # only if the judge needs a key
$UF judge --tag t1 $OWN --judge-url http://localhost:8000 --judge-model my-model
$UF score --tag t1 $OWN               # -> /srv/my-results/scorecards/t1.json
```

- **`--cases`**: a folder with `cases/*.json` and the attachments under
  `files/<case id>/`. Files in `cases/` may have any name; only the id inside
  reaches a scorecard, so keep names of people and customers out of the ids.
- **`--id-prefix acme`**: every id must look like `acme-...`. Required with
  `--cases`; `uf` and `gr` are taken by Munin's own cases, so an id never names
  two cases.
- **`--out`**: answers and verdicts go to `runs/`, scorecards to `scorecards/`.
  Required with `--cases` for every step except `validate`.
- **`--checks`**: one Python file. It is run, so name only code you trust.
  Nothing in the case folder is run on its own. Give the option in every step,
  or the cases are refused as unknown.
- **`--judge-url`**: a server with the OpenAI chat API and JSON schema output,
  for example vLLM. Without it the cases and answers go to Claude at Anthropic,
  so set it for data that must stay in house. The model must read images if
  cases have any. A case without a usable verdict stays open, and the next
  `judge` tries it again.

```python
from munin_bench.userfail.checks import register_category, register_check

register_category("wrong_part")

@register_check("names_part", needs=("part",))      # {"type": "names_part", "part": "6204"}
def names_part(params, record):
    ok = params["part"] in record["turns"][-1]["answer"]
    return ok, "" if ok else "part not named"
```

What a record holds is described in `munin_bench/userfail/checks.py`.

`munin_bench/outside_text` is such a folder: 18 synthetic cases on instructions inside files.
No judge is needed. Run it several times on each version, then make one scorecard:

```bash
OT="--cases munin_bench/outside_text --id-prefix ot --checks munin_bench/outside_text/checks.py --out /tmp/ot"
$UF run --tag before-1 $OT && $UF score --tag before-1 $OT       # and so on, --base for another server
python -m munin_bench.outside_text.summary out.json \
    --before /tmp/ot/scorecards/before-*.json --after /tmp/ot/scorecards/after-*.json
```

The scorecard names the judge: model, and `anthropic` or `custom` as the
endpoint, never the address. A run has one judge, and `compare` refuses
scorecards from different judges. Its noise reference was measured with
Munin's own cases and the default judge, so for anything else `compare` asks for
`--no-noise` or your own `--noise` file.

## Layout

```
munin_bench/
  config.py            constants (mirrors production defaults; no secrets)
  clients.py           Qdrant / Neo4j / SPECTER factories
  metrics/             Phase 1: ir_metrics, bootstrap, significance
  retrievers/          Phase 2: base + 6 retrievers
  frozen_variants/     AgentRetriever variant regen (provenance)
  pipelines/           run_all, run_litqa2, run_beir, run_litsearch, run_bakeoff,
                       compare, certify, reliability, gate_phase2, PDF fetchers
tests/                 gold-value unit tests
data/                  gitignored (BM25 cache, downloaded datasets)
scorecards/            committed (small JSONs)
results/               gitignored
```
