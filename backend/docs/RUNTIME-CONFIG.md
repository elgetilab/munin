# Retrieval runtime configuration

Every environment variable the retrieval service reads, and every
directory it writes to at runtime. Written 2026-08-03 while auditing
`deploy.sh`; the point is to make visible which knobs are actually
reachable from `/opt/hugin/config/cluster.env` and which are only
reachable by editing the repo.

Three sources of truth interact:

1. `backend/retrieval/*.py` reads the variable and supplies a default.
2. `backend/docker/docker-compose.yml` decides whether the variable is
   passed into the container at all, and with what fallback.
3. `/opt/hugin/config/cluster.env` (root-only, NOT in git) supplies the
   real values, via the `.env` symlink in `/opt/munin/docker/`.

A variable that step 2 does not pass **cannot be configured on the
cluster**, whatever cluster.env says. Changing it means editing the
compose file and redeploying.

## Wired through compose (tunable from cluster.env)

| Variable | Compose default | Consumer |
|---|---|---|
| `QDRANT_HOST` / `QDRANT_PORT` | `qdrant` / `6333` | `database.py` |
| `NEO4J_URI` / `NEO4J_USER` / `NEO4J_PASSWORD` | service name / `neo4j` / from env | `database.py` |
| `SEARXNG_URL` | `http://searxng:8080` | `database.py` |
| `MUNIN_PACKS` | `corpus,science`; set but empty switches both off. Without `corpus` also set `COMPOSE_FILE=docker-compose.yml:no-corpus.yml` in cluster.env | `packs.py` |
| `SPECTER_MODEL_PATH` / `BGE_MODEL_PATH` / `BGE_LARGE_MODEL_PATH` | `/models/*` | `database.py` |
| `PAPER_ENCODER` | `bge-large` | `database.py` (paired, see below) |
| `PAPERS_COLLECTION` | `papers_bge` | `database.py` (paired, see below) |
| `DOC_ENCODER` | `bge-base` | `doc_index.py`: the index of uploaded documents that is searched, `bge-base` or `granite-107m` ([DOCUMENT-INDEX.md](../../docs/ops/DOCUMENT-INDEX.md)) |
| `OCR_LANGUAGES` | `deu+eng` | `doc_ocr.py`: languages of scanned uploads, and build argument of the image, which installs them ([OCR.md](../../docs/ops/OCR.md)) |
| `DOC_ENCODER_SECOND` | empty | `doc_index.py`: an index that is written too, to move from one to the other |
| `QWEN_TOKENIZER_PATH` | `/models/qwen/tokenizer.json` | `chat_context.py` |
| `PAPERS_PDF_DIR` | `/papers` | `database.py` |
| `CHATS_DB_PATH` / `USER_DOCS_DIR` | `/data/chats.db` / `/data/user_docs` | `chat_store.py`, `document_store.py` |
| `VLLM_URL` / `VLLM_MODEL_NAME` | `LLM_BASE_URL`, else `http://host.docker.internal:8000` / `LLM_MODEL_NAME`, else `qwen3.8-27b` (the active model profile exports the real name) | `database.py` (`resolve_llm_endpoint`), used by `vllm_client.py` |
| `LLM_API_KEY` | empty | `database.py`: sent as a Bearer token to a hosted OpenAI-compatible endpoint; empty sends no auth header |
| `LLM_HOSTED` | empty | `own_model.py`: `1` when somebody else runs the model at `LLM_BASE_URL`, `0` when it is your own. With `1` there is no own model: text of shared documents is kept from it, and requests for the own model only are refused. Empty with an `LLM_API_KEY`: those requests are refused, shared text still goes there, and the start logs a warning. Any other value stops the start. `llm-claude` is recognised without it. A role's profile file can have it for its own model. Without it a role with `MUNIN_ROLE_<ROLE>_API_KEY` counts as hosted, and a role that gets `LLM_API_KEY` at another address counts as hosted for requests for the own model only. A hosted proxy without a key is only known by this setting |
| `GUARD_URL` | `http://guard:8096` | `safeguard.py`: stage 1 of the content safeguard gets every checked message, so this has to be a service of your own. A request for the own model only skips it at an address known to be hosted, and goes on as when the guard is down |
| `VLLM_MAX_MODEL_LEN` / `VLLM_MAX_CONTEXT` | `65536` / `60000` | `chat_context.py`; the vLLM start scripts export these to match the running mode |
| `ROUTER_ENABLED` | `true` | `chat_service.py` (the per-turn router in `router.py`) |
| `SEMANTIC_SCHOLAR_API_KEY` | empty | `mcp/tools/papers.py` |
| `BRAVE_API_KEY` / `BRAVE_SEARCH_QPS` / `BRAVE_MAX_QUERIES` | empty / `1` / `3` | `mcp/tools/web.py` |
| `SANDBOX_URL` | `http://sandbox:8090` | `mcp/tools/sandbox.py`, `sandbox_peer_guard.py` |
| `ADMIN_INGEST_TOKEN` | empty | `main.py` ingest route |
| `CONTRIBUTORS_CONFIG` / `_SYNC_URL` / `_SYNC_TOKEN` / `_SYNC_INTERVAL_SECS` | `/data/contributors.yml`, auth URL, empty, `300` | `contributors_sync.py` |
| `AUTH_CHECK_ROLE_URL` / `KB_GATE_TOKEN` / `PROMETHEUS_URL` | auth URL / empty / `http://prometheus:9090` | `metrics_proxy.py` |
| `PAPER_PIPELINE_SCRIPT` / `GROBID_URL` / `PAPERS_PROCESSED_DIR` | `/app/pipeline/...` / `http://grobid:8070` / `/papers-processed` | ingest route |
| `MUNIN_REPORTED_DIR` | `/data/reported` | report route |
| `INGEST_CONCURRENCY` | `4` | ingest route |
| `DEEPRESEARCH_QUEUE_DIR` / `_JOBS_DIR` / `SLURM_QUEUE_FILE` | `/deepresearch/*` | read endpoints for past reports of the retired queue |
| `DEEP_RESEARCH_DIR` / `DEEP_RESEARCH_MAX_CONCURRENT` | `/data/deep_research` / `1` | in-process DR (added 2026-08) |
| `MUNIN_DOMAIN` | none: **required**, compose refuses to start without it | `site_config.py`; every public URL below derives from it unless set explicitly |
| `MUNIN_PUBLIC_URL` | `https://search.${MUNIN_DOMAIN}` | `site_config.py`: report + paper links (added 2026-08) |
| `MUNIN_CONTACT_EMAIL` | empty | `site_config.py`: the mailto Crossref, NCBI and Unpaywall ask for; left out of requests when empty, never invented |
| `MUNIN_CLUSTER_NAME` | empty, which the code turns into "your group's research cluster" | `site_config.py` / `personas.py`: how the system prompt names the cluster |
| `MUNIN_PRODUCT_NAME` | empty: Munin | `product.py`: the assistant's name in prompts, tool descriptions and sentences ([PRODUCT-NAME.md](../../docs/PRODUCT-NAME.md)) |
| `MUNIN_BOT_NAME` | empty: MuninBot | `site_config.py`: the name in the User-Agent |
| `SCIHUB_ENABLED` | `0` | `scihub.py` (not in an image built with `WITH_SCIHUB=0`; then no effect): when set, paper tools also offer a Sci-Hub link for a PDF not in the corpus. Off by default; whether to enable it is the operator's call |
| `MUNIN_GATEWAY_TOKEN` | empty | `gateway_token_guard.py`: when set, a request carrying a forwarded identity header must also carry this token; empty trusts identity headers as before |

One key is read by `deploy.sh`, not by the service: **`MUNIN_VPS_HOST`**,
the host the reverse SSH tunnel connects to. `deploy.sh tunnel` renders it
into `munin-tunnel.service` and refuses to install the unit if it is unset.
It is not committed, because it is deployment-specific (it used to be a
hardcoded public IP in the unit file).

### The one paired setting

`PAPER_ENCODER` and `PAPERS_COLLECTION` are not independent. bge-large
emits 1024d and belongs with `papers_bge`; specter emits 768d and
belongs with `papers`. `database.verify_paper_space()` compares the
loaded encoder's real width against the collection's actual vector size
at startup and raises on mismatch, so a half-flip fails the boot rather
than returning nothing. `deploy.sh verify` re-checks the same thing over
`/api/status` and fails the deploy if the live pairing is not
bge-large/papers_bge (override with `EXPECTED_PAPER_ENCODER` +
`EXPECTED_PAPERS_COLLECTION` for a deliberate rollback).

## Also wired through compose (added 2026-08-04)

These previously had code defaults only, so changing one meant editing the
repo and redeploying. They are now passed through with their existing values
as the defaults, which means the wiring itself changed no behaviour. Set any
of them in `/opt/hugin/config/cluster.env` and recreate the container to
override.

| Variable | Default | Consumer | Note |
|---|---|---|---|
| `SOURCE_TRIAGE_ENABLED` | `1` | `mcp/tools/source.py` | kill switch for source-agent triage |
| `UNPAYWALL_EMAIL` | `MUNIN_CONTACT_EMAIL` (empty when that is unset) | `mcp/tools/science_parts.py` | polite-pool identity |
| `CHAT_MAX_TOOL_CALLS` | `30` | `chat_service.py` | per-message tool-call ceiling |
| `SANDBOX_HTTP_TIMEOUT_S` | `180` | sandbox client | |
| `DEFAULT_PERSONA` / `AUTO_PERSONA` | `chat` / `munin` | `personas.py` | |
| `PERSONAS_DIR` / `FAQ_PATH` | `/app/personas`, `/app/config/faq.yml` | `personas.py`, faq tool | **mount-locked**: change only alongside the matching volume |
| `PAPERS_CACHE_DIR` | `/data/papers_cached` | `mcp/tools/read_paper.py` | see growth note below |
| `PAPERS_CACHE_WARN_GB` | `5` | `mcp/tools/read_paper.py` | warn threshold only, no eviction |
| `AGENT_TRACE_DIR` | `/data/agent_traces` | `agent_trace.py` | |
| `AGENT_EXTRACT_DIR` | `/data/agent_extracts` | `mcp/tools/source.py` | |
| `PIPELINE_TIMEOUT_SECS` | `600` | ingest route | |
| `INGEST_ACQUIRE_TIMEOUT_SECS` | `5` | ingest route | |
| `CONTRIBUTORS_SYNC_BACKOFF_SECS` | `60` | `contributors_sync.py` | |
| `VLLM_MAX_OUTPUT_TOKENS` | `16384` | `chat_context.py` | interacts with the context window |
| `VLLM_GENERATION_RESERVE` | `16384` | `chat_context.py` | raising it shrinks room for history |
| `VLLM_CTX_MARGIN` | `512` | `chat_context.py` | |
| `VLLM_MIN_OUTPUT_TOKENS` | `256` | `chat_context.py` | |
| `VLLM_MAX_REFIT_RETRIES` | `3` | `chat_context.py` | |
| `LOG_LEVEL` | `INFO` | `logging_config.py` | |

## Read by code but not passed by compose

These have code defaults only, so on the cluster they can be changed only
by editing the repo (or by adding them to the compose `environment:`
block). Found with the drift check below on 2026-10-06.

| Variable | Code default | Consumer |
|---|---|---|
| `CHUNKS_COLLECTION` | `papers_chunks` | `mcp/tools/corpus_parts.py` (within-paper evidence retrieval) |
| `EVIDENCE_TOP_K` / `EVIDENCE_FETCH` / `EVIDENCE_PER_PAPER` | `8` / `40` / `2` | `mcp/tools/corpus_parts.py` |
| `CORPUS_SUFFICIENT_MIN` / `CORPUS_SUFFICIENT_MIN_TAGGED` | `3` / `1` | `mcp/tools/search_agent.py` |
| `SEARCH_READ_MAX` | `3` | `mcp/tools/search_agent.py` |
| `USER_DOCS_OCR_TIMEOUT_SEC` | `14400` | `doc_ocr.py`, for one file. What is read until then is kept |
| `VLLM_SCHEDULE_TZ` / `VLLM_START_HOUR` / `VLLM_STOP_HOUR` | `Europe/Berlin` / `6` / `2` | `main.py` |

`site_config.py` reads its variables through a helper, so the regex below
does not see them; they are all passed by compose.

## Compose-level settings (not container environment)

| Variable | Default | Effect |
|---|---|---|
| `RETRIEVAL_BIND_ADDR` / `RETRIEVAL_HOST_PORT` | `127.0.0.1` / `8080` | host address and port retrieval is published on. Keep it on loopback, or a VPN address for a split install: retrieval trusts the gateway's identity headers |
| `HF_CACHE_DIR` | `${MUNIN_ROOT:-/opt/munin}/data/hf-cache` | mounted at `/root/.cache/huggingface`, so encoders with no weights staged under `data/models` download once instead of on every recreate |

A drift check worth re-running after adding any `os.getenv` call:

```bash
# from backend/retrieval: lists anything read by code but not in compose
python3 - <<'EOF'
import re, yaml, pathlib
code = set()
for p in pathlib.Path('.').rglob('*.py'):
    if 'tests' in str(p) or 'evals' in str(p): continue
    for m in re.finditer(r'(?:os\.environ\.get|os\.getenv|environ\[)\(?["\']([A-Z][A-Z0-9_]{2,})', p.read_text()):
        code.add(m.group(1))
d = yaml.safe_load(open('../docker/docker-compose.yml'))
passed = {e.split('=')[0] for e in d['services']['retrieval']['environment']}
print(sorted(code - passed - {'VAR'}) or 'none missing')
EOF
```

## Runtime directories

All under `/opt/munin/data` on the host, mounted at `/data` in the
container. `deploy.sh dirs` creates them; the code also creates them on
first use, so an existing cluster is unaffected either way.

| Path (host) | Written by | Growth | Cleanup |
|---|---|---|---|
| `data/chats.db` | `chat_store.py` | steady, small | none (SQLite, WAL) |
| `data/user_docs/` | `document_store.py` | per user upload | manual |
| `data/reported/rpt_*.json` | report route | rare | manual triage |
| `data/papers_cached/` | `read_paper` | **2.0 GB as of 2026-08-03**, unbounded | none; only a warning above `PAPERS_CACHE_WARN_GB` |
| `data/agent_traces/` | `agent_trace.py` | ~4 MB, one file per traced turn | none |
| `data/sandbox/scratch/{cid}/` | user code in the sandbox (mounted at `/scratch`) | per conversation, files only | deleted with the chat |
| `data/sandbox/meta/{cid}/` | sandbox service (mounted at `/scratch-meta`): immutable artifact blobs, uploaded inputs, code of every run | per conversation, capped by `SANDBOX_STORE_MAX_BYTES` (2 GB) plus 1 GB of inputs | deleted with the chat |
| `data/agent_extracts/ex_*.json` | source agent | ~120 KB | none |
| `data/deep_research/dr_*.json` | in-process DR | ~480 KB, one per job | none |
| `data/papers/pdf/` | pipeline + ingest | large, corpus-sized | quarantine layout, see INGEST.md |
| `data/author_repair_state.json` | `repair_authors.py --apply` | tiny | resume marker for the author backfill; delete to force a full re-scan (`REPAIR_STATE_FILE` overrides the path) |
| `deepresearch/queue`, `deepresearch/jobs` | retired research queue | frozen, nothing writes here | keep for old reports |

The unbounded one that matters is `papers_cached`: it is a full-text
cache keyed by DOI, it only warns past 5 GB, and nothing evicts. Worth a
retention policy before it becomes a disk incident.

## Deep Research: two different things

- **Legacy (`/deepresearch/*`)**: read-only, admin-only access to past
  reports. The daemon, job and submit route were removed in 2026-11 (see
  `shared/docs/DECISIONS.md`).
- **Current (`/api/research/*`)**: runs in-process inside retrieval
  (`research_routes.py`, `deep_research_manager.py`,
  `deep_research_agent.py`), this is what users get in chat. It needs no
  daemon, no SLURM job, and no deploy step beyond the dirs above.
