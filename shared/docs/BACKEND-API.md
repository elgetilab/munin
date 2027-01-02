# Munin Backend: API Reference

Hand-off document for the frontend / gateway side. Describes what the
`munin-retrieval` FastAPI service actually delivers today. This is the
canonical contract: the frontend implementation (`frontend/webui/`) is
expected to track it, and where the two disagree, this file wins.

## 1. Overview

| | |
|---|---|
| Service | `munin-retrieval` (FastAPI, uvicorn) |
| Where it runs | Docker container on cluster head `hugin`, bound to `127.0.0.1:8080` |
| How the VPS reaches it | Reverse SSH tunnel: VPS `127.0.0.1:18080` ↔ cluster `127.0.0.1:8080` (`config/munin-tunnel.service`) |
| Framing | JSON everywhere except `/api/chat/completions`, which uses SSE (`sse-starlette`) |
| Python side | 3.11; async throughout; lazy-loaded Qdrant/Neo4j/SPECTER/BGE singletons |
| Persistence | SQLite at `/data/chats.db` (chat history), Qdrant `user_docs` collection (user files), Qdrant `papers_bge` (paper vectors, BGE-large 1024d; `PAPERS_COLLECTION`) and `papers_chunks` (full-text chunks, used by `source`) |

The service also exposes the legacy `/retrieve`, `/search/hybrid`,
`/citations/{doi}`, `/mcp/*`, `/deepresearch/*`, etc. routes, those are
**not** part of the frontend contract. Ignore them for the UI.
(`POST /deepresearch/submit` was removed in 2026-11; the read-only,
admin-only `/deepresearch/*` routes still serve past reports. See
DECISIONS.md "the standalone Deep Research path is removed".) The Deep
Research users see today is the in-process agent under `/api/research/*`,
which **is** part of the contract (§4.23).

Two more routes exist but are out-of-band for the UI:

- `GET /health`, ops/uptime check used by the docker healthcheck.
  Returns `{"status": "ok"}`. Not user-facing; safe to ignore.
- `POST /api/admin/ingest`, contributor-ingest endpoint called by the
  VPS hook service via the SSH tunnel. Token-auth, not session-auth;
  see `shared/docs/CONTRIBUTOR-INGEST.md` for the full contract.

## 1a. What downstream editions can rely on

Only the routes in this list are a public contract
([ADR 0002](../../docs/adr/0002-public-contract.md)). Within a major version their paths,
required fields and documented response fields stay; new optional fields may appear, so
ignore unknown ones. Every other route in this file is for Munin's own UI and operations
and can change in any release, with a changelog line. The identity headers in section 2,
the error format in section 3 and the SSE events in section 5 belong to the contract as
well.

<!-- stable-routes: checked by scripts/tests/test_stable_routes.py -->
```
GET    /api/status
GET    /api/system
GET    /api/personas
POST   /api/chat/completions
GET    /api/chat/completions/resume
POST   /api/chat/completions/{stream_id}/cancel
GET    /api/chats
GET    /api/chats/{conversation_id}
PATCH  /api/chats/{conversation_id}
DELETE /api/chats/{conversation_id}
GET    /api/chats/{conversation_id}/artifacts
GET    /api/chats/{conversation_id}/artifacts/{artifact_id}
GET    /api/artifacts/{conversation_id}
GET    /api/artifacts/{conversation_id}/{artifact_id}
POST   /api/documents/upload
GET    /api/documents
DELETE /api/documents/{document_id}
GET    /api/projects
POST   /api/projects
GET    /api/projects/{project_id}
PATCH  /api/projects/{project_id}
DELETE /api/projects/{project_id}
GET    /api/profile
PUT    /api/profile
```

Not part of it yet: the extension interface (`munin_ext`), which arrives with its own
version number.

## 2. Authentication

Forward-auth pattern: the backend never sees a session cookie or API key.
Caddy's forward-auth (munin-auth) validates the browser session, the
api-gateway validates API keys, and they attach identity headers to the
request they proxy to this service. The backend trusts those headers as
given, so it must only be reachable through that path (the reference
deployment binds loopback and arrives over the SSH tunnel).

| Header | Purpose | Required |
|---|---|---|
| `X-Munin-User` | user key (`u` + the account id, or `h-` + the host's id in embedded mode, §4.29): every per-user row, upload and index entry is stored under it | Yes, or `X-Munin-Email` |
| `X-Munin-Email` | the user's primary address, or the user key again for a user who has none (so check for an `@`); the storage key only when `X-Munin-User` is absent (scripts, benchmarks) | Yes, unless `X-Munin-User` is sent |
| `X-Munin-Name` | display name, ASCII-only (see below) | No, not consumed by backend today |
| `X-Munin-Role` / `X-Munin-Group` | role and research group, copied from forward-auth alongside the email | No |
| `X-Munin-Ephemeral` | when `true`, forces ephemeral chat (no persistence); VPS gateway stamps this on every API-key request, `/v1/*` and `/api/*` alike | No |
| `X-Munin-Own-Model-Only` | when `1`, only the installation's own model may answer, never a hosted one; see "Only the own model" below. Clients send it themselves | No |
| `X-Munin-Auth-Source` | `browser` or `api_key`: how the gateway recognised the caller | Only to approve or reject an action (§4.11i) |
| `X-Munin-Gateway-Token` | shared secret proving the identity headers came from the gateway/Caddy; see below | Only when `MUNIN_GATEWAY_TOKEN` is set |

**Only the own model.** An installation can let a hosted model answer while its own is down
([HAIKU-FALLBACK.md](../../docs/ops/HAIKU-FALLBACK.md)). A client refuses that for one request with
`X-Munin-Own-Model-Only: 1` (also `true`, `yes`, `on`; `0`, `false`, `no`, `off` and an empty value
change nothing; anything else is **400** `invalid_header`). An API key can have the same as a switch
(`own_model_only`, off by default, `PATCH /api/keys/{key_id}`). The stricter of the two holds: the
header cannot loosen the switch. It works on `/v1/*` and `/api/*`, for API keys and browser sessions.

- It covers everything the request starts: the answer, tools, title, summary, memory proposals, Deep
  Research with its later runs, and the turn after an approved action. It does not stay with the
  chat: the next message has to ask again. Such chats stay out of the weekly review.
- If the own model cannot answer, or there is none, the request is refused before anything is
  stored: **503**, `x-should-retry: false`, and in the nightly window `Retry-After` and `next_start`:

  ```json
  {"error": {"message": "This request may only be answered by Munin's own model, which is not
  available right now. It was not sent to a hosted model.", "type": "service_unavailable",
  "param": null, "code": "own_model_unavailable"}}
  ```

  A persona stream that has begun ends with an `error` event, `reason: "own_model_unavailable"`.
- With an `LLM_API_KEY` and no `LLM_HOSTED` nobody has said whose model it is, so these requests are
  refused. The log names the setting ([RUNTIME-CONFIG.md](../../backend/docs/RUNTIME-CONFIG.md)).
- Munin Code (`User-Agent: QwenCode/...`) gets **424** in place of 503 on `/v1`, with the same body:
  it repeats every 503 for up to an hour and is silent for the whole of a `Retry-After`.
- The gateway never uses the standby for such a request. It sends it on only to a retrieval whose
  `GET /health` has `"own_model_only": true`; with an older one it refuses.
- It is about language models only. Web and paper searches go to their services as always.

**Optional gateway token.** When the retrieval service runs with
`MUNIN_GATEWAY_TOKEN` set, any request that carries `X-Munin-User`,
`X-Munin-Email`, `X-Munin-Role`, `X-Munin-Group`, `X-Munin-Name` or
`X-Munin-Auth-Source` must also carry
`X-Munin-Gateway-Token` with the same value, or it is refused with
**401** `{"error": {"message": "gateway token required"}}` before
routing (`retrieval/gateway_token_guard.py`). Requests with no identity
header pass through untouched. Unset (the default) keeps the old
behaviour of trusting the headers from any caller that can reach the
port. Once it is set, cluster-side scripts that call the API directly
with an identity header (benchmarks, smoke tests, `deploy.sh` verify)
must send the token too.

Routes that do **not** check identity:

- `GET /api/status`
- `GET /api/models`
- `GET /api/system`
- `GET /api/personas`
- `GET /api/personas/{id}/icon`
- `GET /api/tags`
- `GET /api/tags/{kind}/{slug}/papers`
- `GET /api/embedding_map`
- `POST /api/admin/ingest` (token auth instead, see §1)

Every other `/api/*` route requires `X-Munin-User` or `X-Munin-Email`
(`retrieval/user_key.py`: the user key wins, the address stands in for
callers that predate user keys; a key has no `@`, so the two never
collide). Missing gives **401** with the error envelope (§3) and the
message `"Missing authentication header"` (`"Missing X-Munin-User header"`
on the `/api/research/*` routes). Where this document says a route checks
`X-Munin-Email` or ownership by email, read: by that key. The two admin metrics routes (§4.22)
additionally require the admin role. Every admin check asks for the role by the user key when
the request has one, and by address only without it.

**These header values are stripped to ASCII** by munin-auth
(`_header_safe`) and again by the gateway (`header_safe`). Two encoders
sit in the path and neither accepts arbitrary Unicode: Starlette writes
response headers as latin-1, and httpx writes request headers as ASCII.
A user with a name like "Erika Mösermann" therefore 502'd on every authenticated
`/api/*` call until 2026-08. So `X-Munin-Name` may arrive with accents
missing, or empty for a wholly non-Latin name. Don't use it for display
or identity; the real spelling is served as UTF-8 JSON by `/auth/me`,
and identity belongs to `X-Munin-User`. If the backend ever starts
consuming the name header, change the transport (RFC 8187, or move the
name into the JSON body) rather than removing the strip.

The old `X-Authentik-Email` transitional fallback was removed on
2026-04-21, the gateway sets `X-Munin-Email` exclusively now.

All conversations and documents are scoped by the lowercased email. There
is **no cross-user visibility** at any layer (DB query and Qdrant filter
both clamp to `user_email`).

## 3. Error format

Uniform across every endpoint:

```json
{"error": {"message": "Human-readable description"}}
```

Routes raise `HTTPException(detail={"error": {...}})`, and there is no
custom exception handler, so FastAPI's default handler nests that under
`detail` on the wire: `{"detail": {"error": {"message": "..."}}}`. A few
responses built directly as JSON (the gateway-token 401, raw-mode
"prompt is too long" 400, the vLLM-offline 503, the 403 of a blocked
user, §4.28) carry the bare `{"error": {...}}` shape. Clients should read `body.detail ?? body`
before looking for `error.message` (the backend tests do exactly this).

A route of a pack this install does not have answers 404 with `"code": "pack_off"` and
`"pack": "corpus"` beside the message. These are `/api/tags*`, `/api/embedding_map`,
`/api/admin/ingest`, `/paper/*`, `/citations/*`, `/references/*`, `/author/*`, `/co-authors/*`,
`/graph/stats` and `/search/*`.

HTTP status
codes follow the usual convention (400 / 401 / 404 / 413 / 500). Streaming
errors come through the SSE stream as `event: error` instead of a HTTP
status flip.

## 4. Endpoint catalogue

### 4.1 `GET /api/status`

Polled by the frontend's `useStatus` hook every 60 s.

**Request**: no body, no auth needed.

**Response (200)**:

```json
{
  "maintenance": {
    "active": false
  },
  "vllm": {
    "status": "running",
    "model": "qwen3.8-27b",
    "next_start": "2026-04-14T06:00:00+02:00"
  },
  "services": {
    "retrieval": "ok",
    "embedding": "ok",
    "qdrant": "ok",
    "neo4j": "ok",
    "grobid": "ok",
    "searxng": "ok"
  },
  "paper_space": {
    "encoder": "bge-large",
    "collection": "papers_bge",
    "encoder_dim": 1024,
    "collection_dim": 1024,
    "query_prefix": true
  },
  "document_index": {"searched": "user_docs", "also_written": []},
  "document_ocr": {"languages": ["deu", "eng"], "not_installed": []},
  "timestamp": "2026-04-13T16:30:00Z"
}
```

When maintenance mode is on, the `maintenance` block instead reads
`{"active": true, "message": "...", "since": "<ISO8601>"}` - `message`
is operator-set (may be empty), `since` is when it was switched on.

Notes:

- `maintenance.active` reflects the cluster-side flag set by the
  `munin-maintenance` toggle. When `true` the frontend renders the
  maintenance page **with precedence over** the sleeping page,
  regardless of `vllm.status`.
- `vllm.status` is one of `running` / `offline` / `starting`. When `offline`
  the frontend should render `SleepingPage`.
- `vllm.next_start` is **only present** when `status === "offline"`. It's
  the next scheduled start of the nightly maintenance window, evaluated in
  the CLUSTER's timezone (`VLLM_SCHEDULE_TZ`, default `Europe/Berlin`), not
  the container's. The retrieval container runs UTC, so reading the start
  hour in container-local time reported 06:00 UTC = 08:00 CEST: two hours
  after vLLM was actually back, and a different error in winter. Always an
  ISO 8601 string with an offset; render it in the viewer's zone.
- `services.embedding` reports whether SPECTER + BGE have already been
  loaded. On a fresh boot it will be `"unavailable"` until the first call
  that needs them (first RAG call or first document upload). This is not a
  bug, it means "not loaded yet", not "broken".
- `paper_space` (added 2026-08) describes which paper vector space is
  serving search: the active encoder, the Qdrant collection, and both
  real widths. `collection_dim` is `null` when the collection does not
  exist yet or Qdrant is unreachable. It exists so a deploy or an eval
  can assert the encoder/collection pairing instead of trusting env
  config; the frontend does not render it. Retrieval refuses to start
  when the two widths disagree.
- `document_index` (added 2026-12) names the Qdrant collection that the search in uploaded
  documents uses, and those that are written too (docs/ops/DOCUMENT-INDEX.md). For operators; the
  frontend does not render it.
- `services.grobid` may read `unavailable` in the container-DNS form; it's
  probed at `http://grobid:8070/api/isalive`.
- `llm_fallback` (added 2026-11) is `null` unless retrieval's LLM endpoint is
  the `llm-failover` proxy (docs/ops/HAIKU-FALLBACK.md). Then it is
  `{"active": false, "model": null, "since": null}` while vLLM answers, and
  `{"active": true, "model": "claude-haiku-5-5", "since": "<ISO8601>"}` while
  the hosted Claude model answers instead. `vllm.status` stays `running` in
  that state (chat works), so the frontend must not show `SleepingPage`; it
  shows a banner, because messages then go to the Anthropic API.
- `backend` is **added by the VPS gateway**, not by retrieval, and only while
  the gateway serves from its standby (Lite) backend because the cluster is
  unreachable: `{"mode": "reduced", "since": "<ISO8601>", "history_note":
  "..."}`. In that state chats from before `since` are not visible, paper
  search is off and uploads stay queued. Absent in normal operation.

### 4.1a `GET /api/models`

The backbone this backend instance serves, in OpenAI `/v1/models` list shape
plus Munin fields. Added 2026-09-15 so the VPS gateway can proxy its
`/v1/models` here instead of synthesising the entry from a literal that
drifted from the cluster on every model change. Unauthenticated metadata
probe, like `/api/status`. Reports the **production** instance only; a
secondary (eval) backbone instance answers on its own port and is never
routed through the gateway.

The gateway's public `/v1/models` keeps only the OpenAI fields plus the
window: each entry (and the `munin` alias) carries `max_model_len`,
`context_length` and `context_window`, all the served window, omitted when
unknown (2026-12-20; before that it dropped the window and clients guessed).

```json
{
  "object": "list",
  "data": [{
    "id": "qwen3.8-27b",
    "object": "model",
    "created": 1789461656,
    "owned_by": "munin",
    "served": true,
    "max_model_len": 65536,
    "model_path": "/opt/munin/data/models/qwen3.8-27b-awq-int4",
    "context_window": 65536,
    "thinking_mode": "enable_thinking",
    "reasoning_effort": "medium",
    "thinking_token_budget": null
  }]
}
```

- `id` is the served model name every client must send as `model`; it comes
  from the container's `VLLM_MODEL_NAME`, i.e. the active model profile, so
  it is truthful even while vLLM is down (`served: false`, `max_model_len` and
  `model_path` null).
- `served` is true only when vLLM currently lists that id.
- `context_window` is the window vLLM serves: its `max_model_len` when vLLM
  answers, else the container's `VLLM_MAX_MODEL_LEN`, else the active
  profile's value for the serving mode (`model_facts.context_window`).
- `thinking_mode` / `reasoning_effort` are the profile's sub-task reasoning
  policy and user-turn effort; informational. `thinking_token_budget` is the
  profile's cap on the reasoning trace in tokens (`null` = none; sage-a1.5
  sets 8192), applied to every thinking-on turn and to raw mode below.
- `fallback` is present only behind the `llm-failover` proxy, with the same
  shape as `/api/status`'s `llm_fallback`. `id` does not change during a
  failover, so API clients keep sending the same `model`; responses then
  carry the Claude model's name in their own `model` field.

### 4.1b `GET /api/system`

Public facts about what the deployment runs, read from the active model
profile, `/app/config/model-history.jsonl`, `/app/config/service-hours.env`
and the running vLLM (`model_facts.py`), never from literals. The VPS gateway caches it (60 s, kept on disk) and serves it
unauthenticated at `/api/system`; Caddy renders it into the docs pages as
`/_facts.json`. Holds no hostnames, ports or secrets.

```json
{
  "munin_version": "1.1.0",
  "packs": ["corpus", "science"],
  "backbone": {"slug": "sage-a1.5", "served_name": "sage-a1.5", "display": "Sage-A1.5",
               "developer": "...", "base": "...", "architecture": "...", "quantization": "...",
               "checkpoint": "cyankiwi/Sage-A1.5-AWQ-INT4", "revision": "<40-hex>",
               "license": "Apache-2.0", "url": "...", "context_window": 262144, "vision": false,
               "thinking_budget": 8192, "since": "2026-11-12T17:46:00Z", "vllm_version": "0.33.0",
               "reference": {"author": "...", "title": "...", "year": "2026", "url": "...",
                             "arxiv": "...", "apa": "...", "bibtex": "..."}},
  "serving": {"profile": "tp2", "max_num_seqs": 8, "max_output_tokens": 16384,
              "served_model": "sage-a1.5", "model_mismatch": false, "always_on": false,
              "service_window": {"stop": "02:00", "start": "06:00", "tz": "Europe/Berlin"}},
  "served": true,
  "fallback": {"model": "claude-haiku-5-5", "display": "Claude Haiku 5.5", "active": false,
               "since": null, "hosted_by": "Anthropic API"},
  "embeddings": {"papers": {"model": "BGE-large-en-v1.5", "dims": 1024},
                 "uploads": {"model": "BGE-base-en-v1.5", "dims": 768}},
  "history": [{"slug": "...", "display": "...", "model_id": "...", "revision": "...",
               "vllm": "...", "from": "...", "to": null, "approximate": true, "hosted": null}],
  "catalog": {"<served name>": {"display": "...", "reference": {}}},
  "references": {"munin": {"apa": "...", "bibtex": "..."}, "vllm": {"apa": "...", "bibtex": "..."}},
  "generated_at": "..."
}
```

`munin_version` is the release this backend runs (`retrieval/version.py`);
between releases it ends in `-dev`.

`packs` lists what this install has besides the general assistant (`MUNIN_PACKS`, ADR 0015):
`corpus`, `science`, both or none. A backend from before 1.1.0 does not send it and has both.

`backbone` is `{}` when no profile is active.

`backbone.context_window` is the window vLLM actually serves, not the
profile's single-GPU number: vLLM's `/v1/models` `max_model_len` when it
answers, else the retrieval container's `VLLM_MAX_MODEL_LEN` (pinned by the
start scripts), else the profile's `VLLM_MAX_MODEL_LEN_TP2` when serving
`tp2`, else `VLLM_MAX_MODEL_LEN`. The `/v1/models` probe is cached 60 s (15 s
when it failed) and never blocks the route for long (2 s timeout). The probe
goes through the `llm-failover` proxy, so only an entry that carries
`max_model_len` counts as vLLM; the standby answering under the primary's id
does not (and `served` is then false).

`serving` says how the backbone runs now. Every field may be null when
unknown; docs must then use neutral wording.

| field | source |
|---|---|
| `profile` | `tp2` or `single`, `VLLM_SERVE_PROFILE` exported by `model-env.sh` and the start scripts |
| `max_num_seqs` | concurrent requests vLLM takes, `VLLM_MAX_NUM_SEQS` (same path) |
| `max_output_tokens` | Munin-mode answer cap, `VLLM_MAX_OUTPUT_TOKENS` |
| `served_model` | the id vLLM's `/v1/models` reports; null when vLLM is down or the standby answers |
| `model_mismatch` | `served_model` set and different from `backbone.served_name` (profile re-activated without a vLLM restart, or the reverse) |
| `always_on` | from `service-hours.env`: true = 24/7, false = nightly window active, null = file missing |
| `service_window` | `{"stop", "start", "tz"}` while the nightly window is active, else null |

`service-hours.env` (`ALWAYS_ON=1|0`, `WINDOW_STOP`, `WINDOW_START`, `TZ`) is
written by `schedule-vllm.sh` (`vllm-service`) on start, stop, `enable-24x7`
and `disable-24x7` from the cron lines in `/etc/cron.d/hugin-cluster`, and
once by `deploy.sh vllm`; `vllm-service service-hours` rewrites it on demand.
Re-read on mtime change. `check-vllm-health.sh` logs a `WARNING: drift:` line
when `/api/system`, or the window retrieval trims to, disagrees with vLLM.

The VPS gateway adds `quota` (`{"tokens_per_month": int, "input_weight": float}`)
from its own quota config (§4.26). The gateway also adds
`available` and `stale` (true while it serves its last cached copy) and
writes every `{{` as `{\u007b`, because Caddy's `httpInclude` executes the
included body as a template.

### 4.1c `GET /api/usage/research?since=<epoch>&until=<epoch>`

The caller's Deep Research jobs created in `[since, until)` with token usage
and the answering model: `{"jobs": [{"job_id", "status", "created_at",
"tokens_prompt", "tokens_completion", "tokens_total", "model"}]}`. Deep
Research runs outside chat turns, so the gateway's `usage_log` never sees
these tokens; its publication-usage summary (`/api/usage/me/summary`, gateway
only) merges them in. Requires the identity header (401 without).

### 4.2 `GET /api/personas`

**Response (200)**:

```json
{
  "personas": [
    {
      "id": "munin",
      "name": "Munin",
      "description": "Munin routes each question automatically. Use /research, /code, or /chat to steer a single turn explicitly.",
      "icon_url": null,
      "tags": [],
      "capabilities": {},
      "prompt_suggestions": [
        {"title": "Search the web", "subtitle": "for current information", "content": "Search the web for ..."}
      ]
    }
  ],
  "default_persona": "munin"
}
```

No auth needed. The list always holds exactly **one** user-facing
identity, `munin` (`AUTO_PERSONA_ID`, env `AUTO_PERSONA`). It is not a
loaded persona file: sending it (or omitting a persona, see §4.8) means
"let the router decide this turn". `icon_url` is `null` because the
frontend supplies the Munin logo. `prompt_suggestions` are merged across
the three internal profiles, deduplicated, and capped at 8.

`chat`, `code` and `research` (from `personas/*.json`) still exist, but
as **internal router profiles**, not user-pickable models. The router
selects one per turn (§5 `routing` event). A user steers a single turn
by starting the message with `/chat`, `/code` or `/research`; a client
that sends one of those ids as `persona` pins it for the turn. Their
icons remain available from the next endpoint.

### 4.3 `GET /api/personas/{id}/icon`

Returns `image/svg+xml`. Files come from `personas/logos/`, resolved in
this order: `{name}-{id}-inverted.svg` → `{name}-{id}.svg` → `logo-{id}.svg`.
Missing persona or missing file → **404** (this includes `munin`, which
is not a loaded persona).

### 4.4 `GET /api/chats`

Lists the authenticated user's conversations.

**Query params** (all optional):

| Name | Type | Default | Notes |
|---|---|---|---|
| `limit` | int | `20` | clamped `[1, 200]` |
| `offset` | int | `0` | ≥0 |
| `persona` | string |, | filter to one persona id |
| `search` | string |, | SQLite FTS5 over all `messages.content` |
| `pinned_only` | bool | `false` | when `true`, return only pinned conversations |

**Response (200)**:

```json
{
  "conversations": [
    {
      "id": "550e8400-e29b-41d4-a716-446655440000",
      "user_email": "alice@example.com",
      "title": "Polymer simulation methods",
      "persona": "chat",
      "created_at": "2026-04-13T10:00:00Z",
      "updated_at": "2026-04-13T10:05:00Z",
      "summary": null,
      "summary_through_index": null,
      "pinned": true,
      "pinned_at": "2026-04-14T09:00:00Z",
      "message_count": 4,
      "preview": "Can you explain the differences between...",
      "generating": false
    }
  ],
  "total": 42
}
```

Notes:

- Ordered by `pinned DESC, updated_at DESC` - pinned conversations float
  to the top of the listing regardless of their last activity.
- `generating` (background turns): `true` when the conversation has a
  live in-flight stream in the server's registry. Derived per request
  from in-process state, no DB column. The webui renders a pulsing
  dot on the sidebar row; the value is only as fresh as the listing
  fetch.
- `pinned_at` is `null` for unpinned rows.
- `preview` is the **first user message** of the conversation, truncated to
  117 chars + ellipsis.
- `search` uses FTS5 with the porter/unicode61 tokenizer and can be any
  FTS5 MATCH expression (a plain word is fine).

### 4.5 `GET /api/chats/{id}`

Loads a full conversation with messages in order.

**Response (200)**:

```json
{
  "id": "...",
  "user_email": "alice@example.com",
  "title": "Polymer crystallization",
  "persona": "chat",
  "created_at": "...",
  "updated_at": "...",
  "summary": null,
  "summary_through_index": null,
  "messages": [
    {
      "id": "msg-uuid",
      "role": "user",
      "content": "What are...",
      "thinking": null,
      "tool_calls": null,
      "rag_context": null,
      "created_at": "...",
      "token_count": null,
      "index_in_conversation": 0
    },
    {
      "id": "msg-uuid",
      "role": "assistant",
      "content": "Molecular dynamics...",
      "thinking": "The user is asking...",
      "tool_calls": [
        {"id": "tc-1", "name": "paper_search", "arguments": {...}, "result": {...}, "duration_ms": 1200}
      ],
      "rag_context": {"sources_used": ["papers"], "documents": [{"title": "...", "source": "papers", "score": 0.9, "doi": "...", "content": "..."}]},
      "created_at": "...",
      "token_count": null,
      "index_in_conversation": 1
    }
  ]
}
```

- **404** if the conversation doesn't exist or belongs to another user.
- `tool_calls` and `rag_context` are parsed from the stored JSON columns
  back into Python objects, frontend receives them as structured JSON,
  not strings. `rag_context` is only populated on older messages from the
  retired pre-turn RAG step; new turns store `null` (retrieval now shows
  up in `tool_calls`).
- `thinking` is the accumulated `reasoning_content` from the vLLM stream.
- Ownership is enforced by `WHERE user_email = ?`; we don't leak 403 vs 404.
- The response also carries `active_stream` (background turns): the
  registry's newest stream for this conversation, or `null`:

  ```json
  "active_stream": {"stream_id": "abc123...", "done": false, "last_seq": 41}
  ```

  `done: false` means a turn is still generating - the client should
  re-attach via §4.8a with **no** `Last-Event-ID` so the full log
  replays (the transcript above only contains persisted turns).
  `done: true` means the turn completed within the ~60 s retention
  window and its answer is already in `messages`. A `null` says
  nothing about the past: completed streams are evicted ~60 s after
  finishing. Like `generating`, this is in-process registry state, so
  it does not survive a retrieval-service restart.
- `actions` and `actions_poll` are the `actions` and `poll` of §4.11i: the
  chat's proposed actions, `[]` and `false` for almost every chat. A user
  message with `tool_calls` was not typed by the user: the server wrote it
  to tell the model what became of its actions. Do not show its `content`.

### 4.6 `PATCH /api/chats/{id}`

**Body**: `{"title": "New title"}` (non-empty string, trimmed).

**Response (200)**: the updated conversation row (same shape as the row in
`/api/chats`, minus `message_count`/`preview`).

**400** if body is not JSON or title is missing/empty. **404** if the
conversation doesn't exist or is owned by another user.

### 4.7 `DELETE /api/chats/{id}`

**Response (200)**: `{"deleted": true}`.

Deletes both the conversation row and all of its messages (explicit
cascade, not FK-based, so FTS triggers fire reliably). **404** if missing.

### 4.7a `POST /api/chats/{id}/pin`

Pins a conversation so it floats to the top of the user's listing
across devices. Idempotent.

**Response (200)**:

```json
{"pinned": true, "pinned_at": "2026-04-14T09:00:00Z"}
```

**404** if the conversation does not exist or belongs to another user.

### 4.7b `DELETE /api/chats/{id}/pin`

Unpins a conversation. Idempotent.

**Response (200)**: `{"pinned": false}`.

**404** under the same conditions as `POST .../pin`.

### 4.8 `POST /api/chat/completions`: SSE streaming

**The only SSE endpoint.** Everything else is plain JSON.

**Request body**:

```json
{
  "persona": "munin",
  "conversation_id": null,
  "messages": [{"role": "user", "content": "What is polymer crystallization?"}],
  "ephemeral": false,
  "stream": true
}
```

- `persona` resolution, in order:
  1. An explicit `persona` in the body always wins.
  2. Otherwise, for an existing `conversation_id`, the conversation's
     stored persona (or `munin` if none was stored).
  3. Otherwise (a new conversation, which without a persona is only
     possible with a `project_id`, see raw mode below):
     `project.default_persona` > `profile.default_persona` > `munin`
     (`AUTO_PERSONA_ID`).

  A request with **no** `persona`, **no** `conversation_id` and **no**
  `project_id` is not a Munin chat at all: it takes the raw-mode
  passthrough described below. `munin` (or `"auto"`) means auto-route:
  the router picks `chat`/`code`/`research` per turn, using
  `DEFAULT_PERSONA_ID` (env
  `DEFAULT_PERSONA`, default `chat`) only as the base frame and
  fallback. A profile id (`chat`/`code`/`research`) pins it.
  Auto-routed conversations are stored with persona `munin`, so
  reopening them keeps re-routing per turn.
- `conversation_id: null` → backend creates a new conversation.
- `messages` must be a non-empty list; the **last** element must be
  `role: "user"`. Prior messages are ignored in the **persistent** mode -
  the backend loads persisted history for `conversation_id` and uses that
  as context. Only the trailing new user turn is read from the request.
- `rag` is **accepted and ignored** (kept for backwards compatibility;
  `chat_service` discards it). Retrieval is model-driven: the model
  calls `search`, `source`, `web_search` and the other retrieval tools
  itself (§9). There is no request-level switch to force or disable it.
- `project_id` (optional, §21) - when creating a **new** conversation
  (i.e. `conversation_id` is null), pass a project id to auto-file
  the new conversation into that project at creation time and have
  its persona resolved against `project.default_persona` before
  `profile.default_persona`. Ignored for existing conversations
  (their project membership is already set via the
  `/api/projects/{id}/conversations/{cid}` routes). Refused with 400
  when combined with `ephemeral: true`.
- `voice` (optional, default `false`): `true` marks a spoken turn whose
  answer will be read aloud (voice call mode, §4.24). Only that turn gets
  a voice note at the end of the system prompt (answer for listening, in
  the user's language, short, no tables or code) and reasoning effort
  `medium`. Anything other than literal `true` is ignored. The stored user
  message is not marked (the messages table has no metadata column).
- `ephemeral` (default `false`) - when `true`, **nothing** is written to
  `chats.db`: no conversation row, no message rows, no auto-title, no
  summary persistence. The `conversation` SSE event still fires but with
  a synthetic id of the form `ephemeral-<12 hex chars>` and an extra
  `ephemeral: true` flag in the payload. Because the server stores
  nothing, the **frontend must echo the full prior conversation** in the
  `messages` array on every follow-up turn (same as a stateless
  OpenAI-compatible chat completions call). `conversation_id` is ignored
  when `ephemeral: true`. Tool calls (web search, paper search, etc.)
  still execute normally - "ephemeral" means not stored by Munin, not
  untrackable by the world.
- `replace_from` (optional, a message id) - **Retry and Edit**. Names a
  saved user message of `conversation_id`. Before the turn runs, that
  message and every message after it are deleted, so the trailing user
  message in `messages` takes its place: the same text for Retry, a new
  one for Edit. A conversation summary that covers a deleted message is
  cleared. 400 when it is not a non-empty string, or with
  `ephemeral: true` or no `conversation_id`; 404 when the conversation is
  not the caller's, or the id is not a user message of it. Checked before
  any stream starts, so a refused request changes nothing. Artifacts,
  plans and memory suggestions from the deleted turns stay. The ids to
  pass come from `done.message_ids` or from `GET /api/chats/{id}`.
- **409** `action_running` while an approved action of the chat runs
  (§4.11i), before `replace_from` deletes anything. Actions still waiting
  for approval are withdrawn by a new message. Nothing of the refused
  request is stored, so keep the user's text.
- **Multimodal content on the last user message** (§5): the trailing
  user message's `content` field may be an OpenAI-style content list
  instead of a plain string. Older clients sending a string keep
  working unchanged. The list shape looks like:

  ```json
  {
    "role": "user",
    "content": [
      {"type": "text", "text": "Describe this figure."},
      {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBOR..."}}
    ]
  }
  ```

  Supported `image_url.url` schemes:

  - `data:image/<png|jpeg|webp>;base64,<payload>` - inline bytes.
    On **persistent** chats, inline images are funnelled to the
    documents store so the user can re-reference them later (the
    `document_id` ends up in the message's `attachments` column).
    On **ephemeral** chats, inline images reach the model on this
    turn and then vanish, matching the "nothing stored" contract.
  - `document:<doc_id>` - reference to a previously-uploaded
    document. The backend resolves the file path (ownership-checked
    via `user_docs/<email_hash>/<doc_id>/`), reads the bytes, and
    injects them as a data URL on the model's turn.

  **Caps**: 5 MB per image, 3 images per turn. Exceeding either
  returns HTTP 400 with an error message identifying the offending
  block.

  **One-shot across turns with on-demand re-view**: images are
  included only on the turn they were sent. On subsequent turns the
  stored transcript has the text portion only; the raw image bytes
  are not automatically re-injected. When the user follows up with a
  question about an earlier image, the model can call the
  `view_attachment(document_id)` MCP tool to pull the image bytes
  back into its context for the next turn. The model discovers
  available document_ids from inline `[Attachments on this message:
  <doc_id> (<filename>, <mime>)]` markers that `chat_context` splices
  into past-turn content - the stored `messages.content` column is
  unchanged, so FTS search still sees the clean text.
- `stream` is implicit; the response is always SSE.

**Response**: `Content-Type: text/event-stream`, frames are
`event: <name>\ndata: <json>\n\n`. See §5 for the full event catalogue.

**On success** the stream opens with a `routing` event, then one
`conversation` event, then the generation events and a terminal `done`.
There is no `rag_context` event. On
**brand-new conversations** a second `conversation` event is emitted near
the end once the auto-generated title is ready (re-use the same `id`, just
update the title in the UI).

**Errors**: surfaced as `event: error` frames, not HTTP error codes (the
status is already `200 OK` once the stream is open). The stream is
terminated after any `error` event.

**Raw-mode passthrough (OpenAI-compatible).** When the request carries no
`persona`, no `conversation_id`, and no `project_id` (or `persona` is the
literal `"raw"`/`"none"`), the endpoint skips the persona/RAG/tool/
chat-store machinery and proxies straight to vLLM. This is the shape of
every external `api.<domain>/v1/*` call (Cursor, aider, Positron, the
OpenAI SDK). The response is vLLM's own OpenAI payload: SSE
`chat.completion.chunk`s terminated by `data: [DONE]` when `stream: true`,
or a single `chat.completion` JSON object otherwise.

Error semantics here differ from persona mode: raw mode returns a **real
HTTP status** (e.g. `400`) with vLLM's error body for failures detected
before the stream opens, instead of a `200` carrying an `event: error`
frame. OpenAI clients expect HTTP-level errors, so the old 200-wrapped
form surfaced to them as an opaque "error making request".

**Reasoning defaults.** Raw mode adds the profile's user-turn effort
(`chat_template_kwargs.reasoning_effort`) only when the client sends no
`chat_template_kwargs`, and the profile's `thinking_token_budget` (vLLM's
per-request reasoning cap, never more than half the request's `max_tokens`)
only when the client sends none. A client that sends either keeps full
control of it. When the budget runs out the server ends the reasoning trace
and the model answers from what it has.

**`503` while vLLM is stopped.** The cluster shuts vLLM down nightly to
free the GPUs (02:00-06:00 cluster-local by default). Requests arriving in
that window get a `503 Service Unavailable` with a `Retry-After` header in
seconds and an OpenAI-shaped body:

```json
{"error": {"message": "The language model is offline for its scheduled
nightly maintenance window (02:00-06:00 Europe/Berlin). It returns at
2026-09-11T06:00:00+02:00.", "type": "service_unavailable",
"code": "service_unavailable", "next_start": "2026-09-11T06:00:00+02:00"}}
```

`Retry-After` counts down to the scheduled start. If vLLM is unreachable
*outside* the window it is an unplanned outage that may clear at once, so
`Retry-After` is a short fixed interval and `next_start` is omitted.

This was previously an uncaught `httpx.ConnectError`, i.e. a **`500`**,
which tells a client the service is broken and retrying is pointless. One
API key alone logged ~105 of those per night.

Context-length handling: the served model's window is **65536 tokens**
(`VLLM_MAX_MODEL_LEN`, prompt + `max_tokens` combined). The proxy fits
`max_tokens` **before** calling vLLM: it counts the prompt with the real
Qwen tokenizer and, if an explicit `max_tokens` exceeds the room left
(window minus prompt minus a 512-token margin), clamps it to that room,
so a growing session keeps working rather than hard-failing once it
crosses the line. An unset `max_tokens` is left for vLLM to cap. If the
prompt leaves less than 256 tokens of room, the proxy answers `400`
itself (`"type": "context_length_exceeded"`, "Prompt is too long: ...")
without calling vLLM. As a safety net, if vLLM still rejects for context
length (the local count under-estimated), the proxy halves `max_tokens`
and retries, up to 3 times (`_RAW_MAX_REFIT_RETRIES`); any other vLLM
error passes through with its own status and body.

**`id:` framing and reconnect (P1 #10).** Every SSE event carries an
`id: <stream_id>-<seq>` line where `seq` is a monotonic per-stream
integer starting at 1. The first `conversation` event's payload also
carries `stream_id` so the client can persist it (the webui uses
localStorage - moved from sessionStorage for background turns, so the
pointer survives a closed tab) and resume across a refresh or reopen.
SSE comments (`: keepalive`) fire every ~15 s of silence so reverse
proxies don't drop idle connections.

### 4.8a `GET /api/chat/completions/resume?stream_id=<id>`

Resume an in-flight (or just-completed) stream after a disconnect or
browser refresh. The client carries `Last-Event-ID: <stream_id>-<seq>`
indicating the last event it applied; the server replays everything
with `seq > last_seq` from its in-memory log, then continues live
until `done`. Same authorization as the POST (`X-Munin-Email` must
match the stream's owner).

**Background turns.** A disconnect no longer cancels the turn. After
the last listener has been gone for the **60 s grace window**, the
stream is promoted to *background*: it keeps generating, and the
finished answer persists through the normal completion path, so a
closed tab still gets its answer on the next conversation load.
Listeners are refcounted (two tabs can watch one stream); the grace
timer only engages when the count hits zero. Bounds:

- at most **2 concurrent background streams per user**
  (`MAX_BACKGROUND_PER_USER`) - at the cap, grace expiry cancels the
  newest candidate exactly as it did pre-background-turns;
- a listenerless stream is hard-cancelled **30 min after it started**
  (`BACKGROUND_MAX_S`), a runaway guard on top of the tool-turn
  budget.

Cancellation (Stop button, cap fallback, runaway guard) still runs
the P0 #2 cascade and the save-always finally persists partial state.
Explicit cancellation is §4.8b - closing the connection alone stops
nothing.

**Responses**:

- `200` with an SSE body - same wire format as the POST. Replayed
  events arrive in `seq` order, then live events follow.
- `410 Gone`: the stream is unknown, evicted (kept ~60 s after
  completion), or its replay log overflowed past the client's
  checkpoint (the per-stream log is capped at 100000 events or 8 MiB,
  `MAX_LOG_EVENTS` / `MAX_LOG_BYTES` in `stream_registry.py`). Because the turn's outcome is persisted
  regardless, the webui treats this as "reload the transcript"
  (synthetic `stream_gone` event, §5), not as an error.
- `403 Forbidden` - `X-Munin-Email` does not match the stream's
  owner. Stream ids are UUIDs so this shouldn't happen organically;
  it's a belt-and-braces check.

Note for proxies: pass `Last-Event-ID` on, or the answer comes again from its first event (the
gateway dropped it until 2026-12-31). This GET has no body, so gateways that detect
streaming by a `stream: true` body flag must also honour
`Accept: text/event-stream` (the VPS gateway does since background
turns Phase B) - otherwise the resumed stream gets buffered to
completion.

### 4.8b `POST /api/chat/completions/{stream_id}/cancel`

Explicitly cancel an in-flight chat completion (background turns).
Used by the webui Stop button. Idempotent.

A cancelled turn persists its partial content with an italic marker
naming the cause: `_(stream interrupted: stopped by user)_` for this
endpoint, or a background cap / time-limit phrase when the server
cancelled. The "client disconnected before completion" wording is
reserved for genuine disconnects (aclose without a cancel signal,
e.g. service shutdown).

**Responses**:

- `204 No Content` - cancellation signalled, or the stream had
  already finished (no-op).
- `410 Gone` - unknown or evicted stream id.
- `403 Forbidden` - `X-Munin-Email` does not match the stream's
  owner.

### 4.9 `POST /api/documents/upload`

Multipart form upload.

**Form fields**:

- `file` (required), any file type (since 2026-11). PDF / TXT / MD / DOCX,
  and since 1.1.0 EML, are extracted and embedded as below; PNG / JPG / JPEG / WEBP are stored;
  every other type is a **data file** (instrument export, spreadsheet, a
  zipped NMR experiment, ...): stored as uploaded and answered with
  `"kind": "data"` and `size_bytes`. Of these only spreadsheets (XLSX, XLSM,
  XLS, CSV, TSV) are embedded too, since 1.1.0, so `kind: "data"` can come
  with `status: "embedded"` and `chunks`.
- `conversation_id` (optional), associates the upload with a conversation
  for the `payload.conversation_id` filter
- `upload_id` (optional, added 2026-11-06), a browser-chosen id
  (`[A-Za-z0-9_-]{8,64}`, else **400**) that lets the user cancel this
  upload with §4.9a. If the cancel arrived while the upload was running,
  the stored document is removed again and the upload answers **409**
  `{"error": {"message": "Upload was cancelled"}}`.

**Server-side limit**: 50 MB for documents and images, 100 MB for data
files and mails (their attachments are inside), same as the frontend. **413** if exceeded.

**Attaching to a message**: a `{"type": "document", "document_id": ...}`
content block (§4.8) also copies the file into the conversation's code
sandbox as a read-only input under `inputs/` (a `.zip` is unpacked into
`inputs/<zip name>/`), and the model is told the path. A data file's
contents are never inlined into the prompt; text documents still are.
Not available in temporary chats, which have no sandbox.

**Response (200)**:

```json
{
  "document_id": "doc_abc123",
  "filename": "my_draft.pdf",
  "chunks": 24,
  "status": "embedded",
  "upload_time": "2026-04-13T14:30:00Z"
}
```

- `status` is one of:
  - `"embedded"`, text was extracted, chunked, embedded, and upserted into
    Qdrant. Ready for RAG.
  - `"stored"`, file is on disk but not embedded. This is the state for
    images, zero-chunk documents, or uploads that occurred before the BGE
    model / Qdrant was reachable.
- `reason` (optional, added 2026-09-01) is present only for a TEXT file
  type or a spreadsheet, and says why nothing was embedded or what is missing:
  - `"no_text_layer"`, a PDF made of page images (a scan, or anything
    printed to PDF), or whose pages are drawings without letters. OCR has
    been scheduled as a background task; the
    document flips to `embedded` a minute or so later without any further
    request, and `GET /api/documents` reflects that. Only returned when
    `ocrmypdf` and a language of `OCR_LANGUAGES` are in the service image. A
    PDF in which only some pages are scans has no such reason: it is
    `"embedded"` with the text of the others, and `note` says that the rest
    follows.
  - `"no_text_extracted"`, the extractor read the file and got nothing, and
    no recovery path applies. A document shape the parser does not cover, or
    a text-less PDF on a build without OCR, or an empty one. The file is intact and
    re-extractable once the parser handles it.
  - `"no_chunks"`, text came out but chunked to nothing (very short input).
  - `"index_unavailable"`, the document is fine, Qdrant or the BGE model was
    not reachable. Operational, not a parsing problem.
  - Since 1.1.0, the file could not be read: `"damaged"`, `"password"`,
    `"limit"` (more time or memory than allowed), `"crashed"` or `"failed"`
    (the parser ended without a result, or could not start), `"busy"`
    (the document is read and embedded in the background, as with
    `"no_text_layer"`: other files were being read, or it is a spreadsheet
    that takes more than about 5 seconds, which code can use at once).
  - Since 1.1.0, also with `"embedded"`: `"pages_cut"` (only the first 2,000
    pages, or as many as fit into the time limit) and `"text_cut"` (only the
    beginning of a very long text, or a part of a spreadsheet's rows),
    `"page_failed"` (some pages are damaged), `"encrypted"` and `"sealed"`
    (the text of a mail is encrypted, or packed into its S/MIME signature:
    only its header was read).
  An image upload carries NO `reason`: storing without embedding is the
  correct outcome there, and a reason string would read as a defect. Before
  this field, every one of these cases returned a bare `"stored"`, which is
  also what an image returns, so a `.docx` the parser could not read was
  indistinguishable from a screenshot and stayed silently unsearchable.
- `hidden_text` (optional, since 1.1.0): `true` when the file has text a
  reader cannot see (hidden or tiny text, text in the colour of its
  background, outside the page), or a spreadsheet has hidden sheets, rows,
  columns or cells. It is neither searchable nor given to a model. The
  original of a spreadsheet that is attached to a message does go to the code
  sandbox with them, and the prompt says so. The text layer of a scan is not
  meant by this and stays.
- `note` (optional, since 1.1.0): the two fields above for the user, in full
  sentences, and for a mail which attachments were not read ("This mail has 2
  attachments that were not read: a.pdf, b.xlsx.") and whether its plain
  version says something else than the HTML that was read. For scanned pages of
  a PDF: that OCR is still running, that they or some of them were not read
  (over a limit, or OCR stopped early), or that OCR found no text on some.
- `chunks` reflects the number of Qdrant points written (0 for `stored`).

Extraction strategy:

| Extension | Extractor | Notes |
|---|---|---|
| `.pdf` | `docparse`: liteparse for the layout, PDFium for the characters | table rows stay one line each, cells joined with ` \| `. Scanned pages: OCRmyPDF after the answer, ten pages at a time |
| `.txt`, `.md` | `docparse`: direct read (`utf-8` → `latin-1` fallback) | |
| `.docx` | `docparse`: paragraphs and table rows in order | |
| `.xlsx`, `.xlsm`, `.xls`, `.csv`, `.tsv` | `docparse`: lxml, xlrd, csv; told apart by content, not by name | names, headers and rows with words, at most 200,000 characters; `kind: "data"` |
| `.eml` | `docparse`: subject, people, date, names of the attachments, then the text; forwarded mails too | attachments are named, not read. HTML is read as it is shown, and nothing is fetched |
| `.png`, `.jpg`, `.jpeg`, `.webp` | none | file saved, `status: "stored"` |
| anything else | none | data file: saved, `status: "stored"`, `kind: "data"` |

Files are read in a separate process that gets no secrets, at most two at a
time and one per user, with limits on memory, CPU time, pages and 45 seconds.
An upload waits at most 75 seconds for it.

Chunking: ~512 tokens (2048 chars) per chunk, ~50-token overlap, respects
paragraph boundaries, splits oversized paragraphs on sentence then on
character. Embeddings via BGE-base (768-dim, cosine). A spreadsheet is cut
between rows (1000 chars per chunk, no overlap), and each chunk begins with
the file name, the sheet, the title and the column names. With another
`DOC_ENCODER` the sizes are those of its index (`doc_index.py`).

File storage: `/data/user_docs/{sha256(email)[:16]}/{document_id}/{filename}`
inside the container (`/opt/munin/data/user_docs/...` on the host). The text
read from it is kept in `/data/user_docs_parsed/{sha256(email)[:16]}/{document_id}.parsed`
and deleted with the document. A document without such a file is read when it
is needed; `backend/scripts/maintenance/reparse_user_docs.py` does all of them.

### 4.9a `POST /api/documents/upload/{upload_id}/cancel`

Cancels the upload the browser named with `upload_id` in §4.9 and removes
its document, whenever the request lands. The gateway does not pass a
browser disconnect on to retrieval, so aborting the upload request alone
leaves it running here.

- Cancel before or during the upload: the upload removes its own document
  when it finishes and answers 409.
- Cancel after the upload finished (its reply lost or still on the way):
  the document is deleted here.

The record is kept in memory for an hour per user and `upload_id`; a
retrieval restart forgets it, and a document that finished before the
restart then stays.

**Response (200)**: `{"cancelled": true, "deleted": <bool>}`, `deleted`
true when this request removed a finished document. **400** for an
`upload_id` that does not match `[A-Za-z0-9_-]{8,64}`.

### 4.10 `GET /api/documents`

**Query params**:

- `conversation_id` (optional), filter to docs uploaded in that chat

**Response (200)**:

```json
{
  "documents": [
    {
      "document_id": "doc_abc123",
      "filename": "my_draft.pdf",
      "chunks": 24,
      "status": "embedded",
      "upload_time": "2026-04-13T14:30:00Z"
    }
  ],
  "index_available": true
}
```

Sources of truth:

1. Qdrant scroll, authoritative for embedded documents (one row per
   `document_id`, with `total_chunks` and `upload_time` from the payload).
2. Disk scan, adds any file the user has under their user dir that isn't
   in Qdrant (images, zero-chunk docs). Only included when
   `conversation_id` is not specified.
3. The stored text, adds `reason`, `hidden_text` and `note` as in §4.9, for
   documents that have been read since 1.1.0. For a PDF without text the
   reason is `"no_text_layer"`, whether OCR is available or not, unless its
   pages are empty.
   Data files carry `"kind": "data"`.

### 4.11 `DELETE /api/documents/{id}`

Marks the document's record as deleted, which hides it at once, then removes
the file, its OCR copy, the text read from it and every Qdrant point whose payload matches
`{user_email, document_id}`. What cannot be removed now is removed at the
next start.

**Response (200)**: `{"deleted": true}`, also when the caller deleted it
before. **404** if the caller never had a document with this id.

### 4.11a `GET /api/memories` (P2 #25)

Returns the authenticated user's accepted memories AND any pending
auto-proposed candidates from the post-turn extraction hook.

**Response (200)**:
```json
{
  "accepted": [
    {"key": "user_role", "value": "postdoc in Smith Lab",
     "created_at": "...", "updated_at": "..."}
  ],
  "pending": [
    {"id": "uuid", "key": "research_focus",
     "value": "cryo-EM of membrane proteins",
     "reason": "ongoing project context",
     "conversation_id": "...", "proposed_at": "..."}
  ]
}
```

Accepted entries come from `user_memory` (20-entry LRU cap, written
only through the accept endpoint below; the model reads them via the
`recall` tool, and the `remember`/`forget` tools were retired in
2026-10). Pending entries come from `proposed_memories` (10-entry
FIFO cap per user; populated by the `stop` hook).

### 4.11b `POST /api/memories/proposed/{id}/accept`

Upserts the proposed (key, value) into `user_memory` and deletes
the proposal row. Triggers the 20-entry LRU eviction when the store
is full.

**Response (200)**: `{"accepted": {"remembered": true, "key": "...",
"value": "...", "evicted": [...], "total_memories": N, "max_memories": 20}}`

**404** if the proposal id does not exist or is not owned by this user.
**400** with the standard error envelope if `memory_store.MemoryError`
fires (cap violations on the underlying upsert).

### 4.11c `POST /api/memories/proposed/{id}/reject`

Deletes the proposal and remembers the key in `rejected_memory_keys`
so the classifier doesn't re-propose it next turn (50-entry FIFO
cap per user; idempotent on re-reject).

**Response (200)**: `{"rejected": true, "key": "..."}`. **404** if
the proposal id does not exist or is not owned by this user.

### 4.11d `GET /api/chats/{cid}/plan` (P2 #24 Phase 1)

Returns the current plan dict for this conversation, or **404** if no
plan has been set. The plan is one-per-conversation, mutable; replace
via the `set_plan` MCP tool or `PATCH /api/chats/{cid}/plan`
(Phase 2). The same dict is also embedded under `plan` on
`GET /api/chats/{cid}` so transcript reload doesn't need a second
HTTP call.

**Response (200)**:
```json
{
  "conversation_id": "...",
  "items": [{"id": "p-1", "title": "...", "status": "pending|in_progress|done|cancelled", "notes": "..." | null, "updated_at": "..."}],
  "requires_approval": false,
  "approved_at": null,
  "approval_mode": "each",
  "created_at": "...",
  "updated_at": "..."
}
```

### 4.11e `DELETE /api/chats/{cid}/plan` (P2 #24 Phase 1)

Drops the plan row entirely. Returns `{"deleted": true|false}` -
idempotent: `false` simply means there was nothing to delete.

### 4.11f `POST /api/chats/{cid}/plan/approve` (P2 #24 Phase 2)

Marks the plan approved with the supplied mode. Body:
`{"mode": "each" | "auto"}` (default `"each"`).

- `mode="each"` - one approval = one gated tool call. The
  `postToolUse` hook clears `approved_at` after the next gated
  dispatch so subsequent calls re-trigger the gate.
- `mode="auto"` - the approval persists across all subsequent
  gated calls until the plan is replaced (`set_plan` resets the
  approval state to `(False, NULL, 'each')`) or the user revokes
  (POST `/approve` again with `mode="each"`).

**Response (200)**: `{"approved": true, "plan": {...}}` with the
freshly-approved plan. **400** with the standard error envelope on
`PlanError` (no plan exists, invalid mode).

### 4.11g `POST /api/chats/{cid}/plan/reject` (P2 #24 Phase 2)

Deletes the plan row. The user is expected to type a follow-up
message describing the new direction; the model's next turn will
see no plan block and recover naturally. **No** synthetic system
message is injected - the user-driven follow-up is the recovery
signal.

**Response (200)**: `{"rejected": true, "deleted": true|false}`.

### 4.11h `PATCH /api/chats/{cid}/plan` (P2 #24 Phase 2)

User-edits-the-plan with **implicit approve-on-save**. Body:
`{"items": [...], "mode"?: "each" | "auto"}` (mode defaults to
`"each"`). The new items list replaces the old verbatim (same
shape as `set_plan`'s `items`); the plan is marked approved with
the supplied mode in the same transaction. Preserves
`requires_approval=True` so the gate continues to fire on future
gated tool calls after this approval is consumed.

**Response (200)**: `{"plan": {...}}` with the post-edit plan.
**400** on validation failure (empty items, cap violation, etc.).

### 4.11i Actions waiting for approval: `/api/chats/{conversation_id}/actions`

A tool that changes something outside Munin (`effect="external"`, only from
extensions, see `docs/EXTENSIONS.md`) does not run when the model calls it.
The turn ends, the call is stored as an **action**, and the server runs it
once after the user approved it. Then it starts a turn in which the model
learns the outcome.

- `GET /api/chats/{conversation_id}/actions`: **200** ActionList.
- `POST /api/chats/{conversation_id}/actions/{action_id}/approve`, no body:
  **202** ActionList. The action is `running`; poll the GET while `poll` is true.
- `POST /api/chats/{conversation_id}/actions/{action_id}/reject`, no body:
  **200** ActionList.

ActionList is `{"actions": [Action], "poll": bool}`, oldest first. When `poll`
turns false, and after a reject, reload the chat: a turn may have started
(`active_stream`). The model goes on when no action of the chat is open any
more. If the user rejected all of them, no turn starts.

```json
{"id": "act_1f", "message_id": "m9", "tool_call_id": "tc1", "tool": "update_stock",
 "status": "pending", "target": "Stock list, part A-100",
 "old_text": "3", "new_text": "5", "arguments_text": "{\n  \"part_no\": \"A-100\"\n}",
 "result_text": null, "error": null,
 "created_at": "2026-12-28T10:00:00.000Z", "expires_at": "2026-12-29T10:00:00.000Z",
 "decided_at": null, "finished_at": null}
```

The texts are ready to show, as plain text and never as Markdown: numbers
keep all digits, and invisible characters are written as `\uXXXX`.
`result_text` ends after 4,000 characters.

| `status` | Meaning |
|---|---|
| `pending` | waits for the user, for 24 hours |
| `running` | approved, runs now |
| `done` | the tool ran |
| `failed` | it did not run, or the tool reported an error; see `error` |
| `changed` | not run, because the target is no longer as shown; `result_text` has the new preview |
| `unknown` | timeout, crash or restart during the run: it may have taken effect |
| `rejected`, `expired`, `withdrawn` | not run: the user said no, 24 hours passed, or the user wrote something else |

| Status | `error.code` | When |
|---|---|---|
| 401 | `unauthorized` | no user |
| 403 | `browser_only` | POST without `X-Munin-Auth-Source: browser`. An API key cannot approve |
| 404 | `not_found` | the chat or the action does not exist or is someone else's |
| 409 | `not_pending` | already decided, expired or withdrawn |
| 409 | `turn_running` | approve: a turn of this chat is still running |
| 409 | `action_running` | approve: another action of this chat is still running |
| 409 | `tool_unavailable` | approve: the tool is not installed; the action stays pending |

### 4.11j Sharing documents: `/api/collections`

Since 1.1.0. The rules are in [ADR 0014](../../docs/adr/0014-document-access.md). A document is in
at most one collection of its owner. Readers are accounts (`u12`), groups (`g3`) or `everyone`;
in embedded mode (§4.29) `h-<id>` and `hg-<id>`.
Every change is for the browser only: the gateway's `X-Munin-Auth-Source` has to be `browser`,
else **403**. A refusal is **400** with a message for the user. What the caller may not change or
read is **404**, as if it did not exist. Errors come as `{"detail": {"error": {"message": ...}}}`.

- `GET /api/collections`: `{"collections": [...], "can_share", "can_share_with_everyone",
  "groups": [{"key", "name"}]}`, and for an admin `"others"`: what other people share. A
  collection is `{"id", "name", "documents": <count>, "readers": [{"key", "kind", "name"}]}` with
  `kind` `person`, `group` or `everyone`; one of somebody else has `owner`, a name.
  `can_share` is false while the auth service does not answer; taking readers away works then too.
- `POST /api/collections` with `{"name"}`: the new collection, private.
- `PATCH /api/collections/{collection_id}` with `name`, or lists of reader keys to `add` and
  `remove`: the collection.
- `DELETE /api/collections/{collection_id}`: `{"deleted": true}`. Its documents stay, private.
- `POST /api/collections/people` with `{"email"}`: `{"key", "name"}` of the account that signs in
  with exactly this address. **404** if there is none, **429** after 60 in ten minutes, **503**
  if the auth service does not answer.
- `PUT /api/documents/{document_id}/collection` with `{"collection_id": "col_..." | null}`: files
  a document, `null` takes it out.
- `GET /api/documents/shared`: `{"documents": [{"document_id", "filename", "upload_time",
  "owner", "collection"}]}`, what others share with the caller; the last two are names.
- `GET /api/documents/{document_id}/file`: the file, for its owner and for readers, always as a
  download.

`GET /api/documents` names `collection_id` with each document that is in one.

### 4.12 `GET /api/profile`

Loads the authenticated user's profile. Always returns 200; users who
never set a profile get an all-`null` shape.

**Response (200)**:

```json
{
  "user_email": "alice@example.org",
  "about_me": "I'm a biophysics PhD candidate working on lipid bilayers.",
  "response_format": "Always cite DOIs. British spelling.",
  "default_persona": "research",
  "default_rag_sources": ["papers", "web"],
  "timezone": "Europe/Berlin",
  "created_at": "2026-04-14T09:00:00Z",
  "updated_at": "2026-04-14T09:30:00Z"
}
```

### 4.13 `PUT /api/profile`

Upserts profile fields. Only keys present in the body are written; missing
keys are left untouched. Send `null` (or `""`) to clear a field.

**Body** (all keys optional):

```json
{
  "about_me": "I'm a biophysics PhD...",
  "response_format": "Cite DOIs, British spelling, concise answers.",
  "default_persona": "research",
  "default_rag_sources": ["papers", "web"],
  "timezone": "Europe/Berlin"
}
```

**Caps**: `about_me` and `response_format` are each capped at **1500
characters**. Bodies that exceed the cap return **400** with an error
message identifying the offending field.

**Response (200)**: the full profile after the upsert (same shape as
`GET /api/profile`).

**Effect on chat completions**:

- The non-empty parts of `about_me` + `response_format` are rendered as a
  `=== USER PROFILE === ... === END USER PROFILE ===` block prepended to
  the persona system prompt on every persistent chat turn. **Ephemeral
  chats deliberately skip this injection** so privacy mode does not
  carry user-identifying preferences into the model.
- `default_persona` is consulted only when the request body of
  `POST /api/chat/completions` does not pin a persona itself. Body
  always wins.
- `default_rag_sources` and `timezone` are stored but not yet wired
  into request handling (RAG is currently model-driven, and timezone
  awaits §23 digests).

### 4.14 `DELETE /api/profile`

Resets the profile by removing the row. Returns **200** with
`{"removed": true}` if a row was deleted, `{"removed": false}` if there
was nothing to delete.

### 4.15 Artifact routes (§22 Stage A)

Artifacts are versioned documents scoped to a conversation - papers,
LaTeX sources, code snippets, SVG figures, sandbox-generated files,
anything the user wants to iterate on or revisit rather than
re-scroll through the chat history. After §22 Stage C the table
unifies both **model-written** artifacts (created via
`create_artifact`, edited via `update_artifact`, stored inline in
`artifact_versions.content`) and **sandbox-generated** artifacts
(created by `run_python` **or** `compile_latex`, stored on disk in
the sandbox container, referenced via `external_url`). Rows carry a
`source` field (`'model_written'` or `'sandbox_generated'`) to
distinguish them. §18 `compile_latex` returns two sandbox artifacts
per successful call: the `.tex` source (always) and the compiled
`.pdf` (on success only); on compile failure only the `.tex`
artifact is surfaced so users can still download and edit the
source manually. `compile_latex` takes either `source` (full LaTeX) or
`artifact_id` (recompile that artifact's latest content), optionally
with `edits` (same `{old_str, new_str}` format and errors as
`update_artifact`, applied before compiling; a failed edit compiles
nothing). The older `artifact_id` + `diff` (unified diff) mode is
**deprecated**: it still works for this release and its result carries
a `deprecation` note. `edits` and `diff` together are rejected.

Model-written artifacts are versioned and editable; sandbox-generated
artifacts are always `latest_version: 1` and read-only (`update_artifact`
returns an error on a sandbox row, regenerate via `run_python` or
`compile_latex` instead).
The full content snapshot chain lives in `artifact_versions`; there is
no diff chain, just full snapshots per version.

**Widgets.** `show_protein` creates a model-written artifact of type
`application/vnd.munin.widget+json` that holds a small JSON spec, not the
coordinates. `GET /api/chats/{cid}/artifacts/{id}/structure` returns
`{format, data}` for it, fetched from RCSB or AlphaFold and checked against
the artifact's owner.

**Text in SQLite, binary on disk.** Model-written artifacts hold text
inline under a 500 KB byte cap. Sandbox-generated artifacts store
a short metadata placeholder inline and point `external_url` at
`GET /api/artifacts/{cid}/{sandbox_aid}` (the existing sandbox proxy
endpoint) for the real file bytes.

**`GET /api/chats/{conversation_id}/artifacts`** - list every
artifact in a conversation. Metadata only (no content). Ordered by
`updated_at DESC`. Response:

```json
{
  "artifacts": [
    {
      "id": "art_abc123",
      "title": "Kinase abstract v1",
      "content_type": "text/markdown",
      "language": "markdown",
      "latest_version": 3,
      "word_count": 487,
      "byte_size": 2893,
      "created_at": "...",
      "updated_at": "..."
    }
  ],
  "total": 1
}
```

**`GET /api/chats/{conversation_id}/artifacts/{artifact_id}`** - load
the latest version of a specific artifact, including the full
content. Optional `?version=N` returns a historical version
instead. 404 if the artifact doesn't exist, belongs to a different
conversation, or is owned by another user.

**`PATCH /api/chats/{conversation_id}/artifacts/{artifact_id}`** -
user-driven side-panel edit. Creates a new version with
`created_by="user"`, visible to the model on the next chat turn via
the updated `=== ACTIVE ARTIFACTS ===` summary block. Request:

```json
{
  "content": "<full new content>",
  "change_summary": "fixed a typo in equation 3"
}
```

Full-content replacement only - there is no diff mode on the user
side. 400 if `content` is missing or exceeds the 500 KB cap.

**MCP tools**: `create_artifact`, `read_artifact`, `update_artifact`,
`list_artifacts`. All four refused in ephemeral chats. `create_artifact`
requires `title`, `content`, `content_type`. `update_artifact` takes
`artifact_id` plus exactly one of `content` (full-content replacement)
or `edits` (search/replace pairs, v1.1, the preferred way to change part
of a document). The unified-diff mode (`is_diff=true` with a diff in
`content`, Stage B) is **deprecated**: it still works for this release
and its result carries a `deprecation` note pointing at `edits`. All
modes accept an optional `base_version` that the backend checks against `latest_version`; a
mismatch is rejected as stale so concurrent edits from the user's
side-panel PATCH don't get silently clobbered. The model discovers
existing artifacts from the `=== ACTIVE ARTIFACTS ===` block injected
into the system prompt on every persistent turn.

**Edits format** (v1.1): `"edits": [{"old_str": "...", "new_str": "..."}, ...]`,
applied in order to the content of `base_version` (or the latest
version). Each `old_str` must occur exactly once in the text as it
stands after the previous edits; `new_str` replaces it (empty string
deletes). Any miss or ambiguous match rejects the whole update with an
error naming the edit (`"edit 2: 'old_str' not found ..."` with the
closest source lines, or `"edit 1: 'old_str' matches 3 places ..."`)
and a shape example; nothing is saved. Edits that leave the content
unchanged are rejected. Sending `content` and `edits` together, or
`edits` with `is_diff`, is rejected. Same core as `edit_python`
(`text_edits.py`), which spells the pair `old`/`new`; the executor maps
`old`/`new`, `old_string`/`new_string`, `find`/`replace`, a single
top-level pair, or a `replacements` list onto `old_str`/`new_str`.
The 500 KB cap is enforced against the result.

**Diff format** (Stage B, deprecated): standard unified diff with `@@ -old_start,old_len
+new_start,new_len @@` hunk headers and ` `/`-`/`+`-prefixed body lines.
Optional `--- a/ +++ b/` file headers are accepted and ignored. Strict
matching only: context lines and removal lines must match the source
exactly at the indicated line number. On any mismatch the whole update
is rejected with a clear `"hunk N: context mismatch at line M"` error so
the caller can re-read and retry. Multi-hunk diffs work. Line numbers
are 1-based (standard unified-diff convention). The 500 KB byte cap is
enforced against the *result* of applying the diff, not the diff text
itself.

**`update_artifact` response shape** (same for both modes):

```json
{
  "id": "art_abc123",
  "title": "...",
  "content_type": "text/markdown",
  "language": "markdown",
  "version": 4,
  "change_summary": "...",
  "created_by": "assistant",
  "updated_at": "...",
  "base_version": 3,
  "applied_hunks": null,
  "edits_applied": 2,
  "lines_added": 12,
  "lines_removed": 4
}
```

`applied_hunks` is set only for a (deprecated) diff update and
`edits_applied` only for an edits update; both are `null` otherwise.
A diff update also returns `deprecation` (a one-line note). For
full-content updates, `lines_added`/
`lines_removed` are computed from `difflib.ndiff(prev, new)` so the
frontend can display a uniform `+12 −4` chip regardless of which
update mode was used.

**SSE events** on `/api/chat/completions` when an artifact is
written or updated:

- `artifact_created`: unified event for both model-written
  (`create_artifact` tool) and sandbox-generated (`run_python` and
  `compile_latex` tool outputs) files. The payload always contains
  `{id, source, title, content_type, version, conversation_id,
  tool_call_id}`. A **`source` discriminator** tells the frontend
  which branch to render:
  - `source: "model_written"`, additional fields: `language`
    (only for text/code artifacts). Route to the side panel with
    version picker + editable content.
  - `source: "sandbox_generated"`, additional fields: `filename`,
    `size_bytes`, `external_url` (points at
    `/api/artifacts/{cid}/{sandbox_aid}` for download / inline
    image rendering). Read-only; no version picker.
- `artifact_updated`: `{id, source, title, version, change_summary,
  created_by, conversation_id, tool_call_id, applied_hunks,
  edits_applied, lines_added, lines_removed, base_version}`. Only fires for
  model-written artifacts, sandbox-generated rows are read-only.

**§22 Stage C unified the sandbox output path**: the legacy
standalone `artifact` event is removed. Both `run_python` PNG/CSV
outputs and `compile_latex` `.tex`/`.pdf` outputs now flow through
`artifact_created` with `source: "sandbox_generated"`. See §5 for
the full event catalogue row including the `~~artifact~~` tombstone.

### 4.16 Project routes (§21)

Projects are top-level workspaces that scope conversations and
documents together under a single set of instructions. A conversation
may live inside a project (filed) or outside it (unfiled / in the
default bucket); deleting a project leaves its conversations and
documents in the Unfiled bucket - **no cascading delete**.

**`POST /api/projects`**: create a project.

Body (all strings optional except `name`):

```json
{
  "name": "Kinase Thesis",
  "description": "PhD on small-molecule kinase inhibitors",
  "instructions": "Prefer 2023+ papers. Always cite DOIs.",
  "default_persona": "research"
}
```

Caps: `name` ≤ 200 chars, `description` ≤ 1000, `instructions` ≤ 2000.
**400** for cap violations or missing name.

**`GET /api/projects`**: list the user's projects.

Query params: `archived` (bool, default `false` - archived projects
are hidden unless this is set), `limit`, `offset`.

Response:

```json
{
  "projects": [
    {
      "id": "proj_...",
      "user_email": "...",
      "name": "Kinase Thesis",
      "description": "...",
      "instructions": "...",
      "default_persona": "research",
      "archived": false,
      "created_at": "...",
      "updated_at": "...",
      "conversation_count": 24
    }
  ],
  "total": 3
}
```

Ordered by `updated_at DESC`.

**`GET /api/projects/{id}`**: single project with inline counts.
Same shape as above plus `document_count` (sourced from Qdrant).
**404** if the id is unknown or owned by another user.

**`PATCH /api/projects/{id}`**: update any subset of `name`,
`description`, `instructions`, `default_persona`, `archived`. Returns
the updated project. **400** on cap violation, **404** on unknown id.

**`DELETE /api/projects/{id}`**: hard-delete the project row. Unfiles
its conversations (`project_id` → NULL) and its docs (Qdrant
`project_id` payload cleared). Responds **200** with
`{"deleted": true}`. **Conversations and docs are preserved** in the
Unfiled bucket - the user can re-file them later or delete them
individually.

**`POST /api/projects/{id}/conversations/{conversation_id}`**: file a
conversation into a project. **404** if either id is unknown or owned
by another user.

**`DELETE /api/projects/{id}/conversations/{conversation_id}`**:
unfile a conversation back to the default bucket. The URL includes the
project id for symmetry with the file route, but the backend does not
verify it matches the current filing.

**`GET /api/chats?project_id=<pid>`**: list conversations inside a
specific project. Pass the literal `__unfiled__` sentinel to list
only the conversations that have no project.

**`POST /api/documents/upload`**: accepts an optional `project_id`
form field to file the document into a project at upload time. The
project must be owned by the requesting user (**404** otherwise).

**Ephemeral chats + projects**: mutually exclusive by design. If a
request is `ephemeral: true` AND references a conversation that
belongs to a project, the backend returns **400**.

**Persona precedence**: when the request body has no `persona` field
and creates a new conversation, the backend resolves the persona in
this order: `project.default_persona` > `profile.default_persona` >
`AUTO_PERSONA_ID` (`munin`, i.e. auto-route). An existing conversation
keeps its stored persona. An explicit `persona` in the request body
always wins. Full rule in §4.8.

**Project context injection**: when a conversation has a `project_id`,
`chat_service` prepends a `=== PROJECT CONTEXT === ... === END
PROJECT CONTEXT ===` block to the system prompt on every turn,
containing the project name, description, and instructions.

**`search_user_docs` project scoping**: when a conversation is filed
into a project, the MCP `search_user_docs` tool auto-scopes to the
project's docs. The response includes a `sources_used` field
(`["project"]`, `["project", "global"]`, or `["global"]`) so the
model can honestly tell the user whether a hit came from their
project or from the broader corpus. Two-phase fallback: if the
scoped search returns zero, a user-global search is run and its
results are returned alongside `sources_used: ["project", "global"]`.
With `mode="exact"` everything is searched at once: hits in the project are shown, and
`outside_the_project` says how many more documents have the phrase. A given `document_id` is
searched wherever it is filed.

### 4.17 `GET /api/artifacts/{conversation_id}/{artifact_id}` (sandbox)

Serves an artifact (plot, file, generated document) produced by a
sandbox tool inside the given conversation. Today that means
`run_python` output (PNG, CSV, XLSX, arbitrary file writes) or
`compile_latex` output (the `.tex` source and, on success, the
compiled `.pdf`). The actual file lives in the sandbox sidecar;
this endpoint proxies the bytes so the host never needs to expose
the sandbox container's port.

**Auth + ownership**: requires `X-Munin-Email` and the caller must own
the conversation. A user fetching another user's artifact gets **404**
(we deliberately do not distinguish 403 from 404 here so artifact ids
cannot be probed).

**Path params**:

- `conversation_id` - the chat the artifact was produced in.
- `artifact_id` - the `id` field from the `artifact_created` SSE
  event (also present inside the tool result's `artifacts` array
  for both `run_python` and `compile_latex`). Both kernel-produced
  and compile_latex-produced files use the same URL shape - the
  sandbox service reads from two sibling manifests
  (`_artifacts.json` for kernel outputs, `_latex_artifacts.json`
  for compile_latex outputs) under the conversation's scratch
  directory, transparent to callers.

**Response (200)**: the raw file bytes with `Content-Type` set to the
artifact's media type (`image/png` for plots, etc.) and a
`Content-Disposition: inline` header so browsers can render images
directly. **404** for unknown ids or cross-user access. **502** if the
sandbox sidecar is unreachable.

`display_url` on the `artifact` SSE event always points at this route.
The frontend can drop it straight into an `<img>` `src` for images or
into a download anchor for non-image artifacts.

**Immutable since 2026-11**: every artifact is a content-addressed copy
taken when it was created. Saving a file under the same name again creates
a NEW artifact (new id, `version` n+1, `previous_id` pointing back); the old
id keeps serving the old bytes. Responses carry `X-Munin-Sha256` and an
`ETag` of the sha256, and are cacheable as immutable. The body is streamed,
so large files no longer hit the old 15 s buffering timeout. Files written
in subfolders are artifacts too; their `filename` is the relative path.

### 4.17a `GET /api/artifacts/{conversation_id}` (sandbox listing)

Every sandbox artifact of the conversation, all versions, oldest first:

```json
{"artifacts": [{"id": "9f2c...", "filename": "fit.png", "kind": "file",
  "content_type": "image/png", "size_bytes": 48211, "sha256": "...",
  "version": 2, "previous_id": "1a7e...", "exec_seq": 4, "code_sha": "...",
  "created_at": 1763030000.1, "figure_summary": "85x60 mm, 300 dpi, png, 1 axes\n..."}]}
```

`kind` is `file` (written by code), `inline` (a `plt.show()` image) or
`latex`. `figure_summary` is present for matplotlib figures. Same auth as
§4.17; an unreachable sandbox answers `{"artifacts": []}`.

### 4.17b `GET /api/bundles/{conversation_id}` (download bundle)

Query `ids=a,b` (optional). A zip of the conversation's artifacts (all of them, or the comma-separated
sandbox artifact ids), streamed. Layout: `outputs/` (several versions of a
file are named `name.vN.ext`), `inputs/` (the uploaded inputs,
byte-identical), `analysis.py` (every successful run up to the last
selected artifact, in order; reproduces the outputs when run from the
bundle directory), `code/run_NNN.py` (every run as executed),
`figures/*.json` (figure descriptions), `environment.txt`,
`MANIFEST.json` and `SHA256SUMS` (`sha256sum -c SHA256SUMS` verifies the
bundle). Same auth as §4.17. **400** for malformed ids, **404** for unknown
ids or nothing to bundle, **413** over the 1.5 GB bundle limit.

### 4.18 `POST /api/chats/{id}/report`: report a chat for review

Flag a conversation for developer review. The backend serialises the
full conversation (metadata, all messages with content/thinking/
tool_calls/rag_context, and artifact metadata) to a timestamped JSON
file under `/opt/munin/data/reported/`. These reports serve as input
for the test harness, each reported conversation can be turned into
a regression test that replays the user's turns and asserts on the
assistant's behaviour.

**Auth + ownership**: requires `X-Munin-Email`. The caller must own the
conversation, reporting someone else's chat returns **404**.

**Body** (JSON, all fields optional):

```json
{
  "reason": "Download link didn't work, opened the chat page instead of the PDF"
}
```

`reason` is a free-text description of what went wrong (max 2000
chars). If omitted, the report is filed without a description.

**Response (200)**:

```json
{
  "reported": true,
  "report_id": "rpt_20260418T091500_979c7fda"
}
```

**Idempotent**: reporting the same conversation twice overwrites the
previous report file (same `report_id` derived from conversation id).
No rate limit beyond idempotency.

**Report file structure** (`/opt/munin/data/reported/{report_id}.json`):

```json
{
  "report_id": "rpt_20260418T091500_979c7fda",
  "conversation_id": "979c7fda-...",
  "user_email": "user@example.com",
  "persona": "research",
  "title": "VS protocol design",
  "reason": "Download link didn't work",
  "reported_at": "2026-04-18T09:15:00Z",
  "messages": [
    {
      "index": 0,
      "role": "user",
      "content": "...",
      "thinking": null,
      "tool_calls": null,
      "rag_context": null,
      "created_at": "2026-04-17T08:41:12Z"
    }
  ],
  "artifacts": [
    {
      "id": "art_...",
      "title": "...",
      "content_type": "application/pdf",
      "source": "sandbox_generated",
      "latest_version": 1
    }
  ]
}
```

**Errors**: 404 if conversation not found or not owned by caller. 400
if `reason` exceeds 2000 chars.

---

### 4.19 `GET /api/tags`

Tag-autocomplete catalogue for the chat composer (`#topic`, `#group`,
`#@username` shortcuts) and for tag pills on the knowledge browser.

**Request**: no body, no auth needed (tag names are public; the model
already sees them in search results).

**Response (200)**:

```json
{
  "topics": [
    {"slug": "machine-learning", "label": "Machine Learning", "paper_count": 412}
  ],
  "groups": [
    {"slug": "varghela-lab", "display_name": "Varghela Lab", "paper_count": 87}
  ],
  "contributors": [
    {"username": "alice", "display_name": "Alice Doe", "group_slug": "varghela-lab", "paper_count": 23}
  ],
  "contributor_count": 18
}
```

Topics come from the §15 embedding map (`unclustered` is filtered out).
Groups come from `contributors.yml`. Lists are sorted by `paper_count`
descending. Empty arrays are returned (not 404) when a family has no
entries yet.

`contributors` is the `#@username` mention list, so it contains **only**
contributors that have a `username` set - it is deliberately a subset and
not a contributor headcount. `contributor_count` is the distinct number of
contributors (by `contributors[].email`) with at least one paper in the
KB; this is what the knowledge overview's "Contributors" stat shows.

### 4.20 `GET /api/tags/{kind}/{slug}/papers`

Paginated paper list for a tag. Browse view, no ranking, no vector
query, ordered by metadata. Used by the knowledge browser page to
drill down from a tag pill.

**Path params**:

| Param | Values |
|---|---|
| `kind` | `topic` \| `group` \| `contributor` |
| `slug` | the corresponding `topic_slug`, `group_slug`, or `username` |

**Query params**:

| Param | Default | Notes |
|---|---|---|
| `offset` | `0` | non-negative |
| `limit` | `50` | 1–200 |
| `sort` | `year_desc` | `year_desc` \| `year_asc` \| `upload_desc` |

**Response (200)**:

```json
{
  "kind": "topic",
  "slug": "machine-learning",
  "total": 412,
  "offset": 0,
  "limit": 50,
  "sort": "year_desc",
  "papers": [
    {
      "title": "...",
      "doi": "10.xxxx/...",
      "year": 2025,
      "authors": ["Doe, A.", "Smith, B."],
      "journal": "Nature",
      "contributors": [{"display_name": "Alice", "group_slug": "varghela-lab",
                        "group_display_name": "Varghela Lab", "upload_time": "2026-04-12T..."}],
      "topic": {"label": "Machine Learning", "slug": "machine-learning"},
      "download_url": "https://search.<domain>/paper/.../pdf"
    }
  ]
}
```

`download_url` is only present when the PDF is on disk. Sort is applied
**within the returned page**: for stable cross-page ordering, rely on
the default `year_desc` and don't re-sort client-side.

**Errors**: 400 if `kind` is unknown or `slug` is empty. 503 if Qdrant
is unavailable.

### 4.21 `GET /api/embedding_map`

Serves the flat JSON produced by `scripts/knowledge/build_embedding_map.py`
, a 2D UMAP projection of the paper corpus with cluster labels. Used by
the knowledge-map visualisation on the frontend.

**Request**: no body, no auth needed.

**Response (200)**: JSON file (raw `application/json`). Shape is defined
by the build script; treat as opaque from the API contract's POV.

**Errors**: 404 with `{"error": {"message": "Embedding map not yet built"}}`
when the nightly timer hasn't run yet (first-boot state).

### 4.22 Admin metrics proxy

Two routes proxying Prometheus for the admin dashboard. They are the
only routes gated on an admin ROLE rather than merely on a valid
session: `_require_admin_email` resolves `X-Munin-Email`, looks the
role up through the VPS auth service, and rejects a non-admin. They
are documented here rather than treated as out-of-band because they
are called by the frontend with session auth, unlike
`POST /api/admin/ingest`, which is token-auth from the VPS hook
service.

**`POST /api/admin/metrics/query`** - instant query.

```json
{"query": "<promql>", "time": "<rfc3339>"}
```

`time` is optional. Returns Prometheus's raw response body verbatim,
so the shape is Prometheus's, not ours.

**`POST /api/admin/metrics/query_range`** - range query.

```json
{"query": "<promql>", "start": "<rfc3339>", "end": "<rfc3339>", "step": "15s"}
```

All four fields are required; a missing one gives **400** naming which.

**Errors, both routes**:

- **503** when the proxy is unconfigured (`KB_GATE_TOKEN` unset).
  Checked FIRST, before auth, so an unconfigured deployment reports
  that rather than an auth failure.
- **401** when `X-Munin-Email` is absent.
- **403** when the caller is not an admin.
- An upstream Prometheus error is forwarded with ITS status code and
  body (truncated to 500 chars), so the frontend can tell a PromQL
  syntax error from an auth problem.


### 4.22b Weekly chat review (admin)

The weekly review job (`backend/review`, a Monday 00:15 timer on the
cluster; `docs/agent-track/REVIEW-LOOP-PLAN.md`) and the operator's decisions
on its findings. Admin only, with the same role check as 4.22. The routes
serve the job's `metrics.json` (counts, pseudonyms (`U12`), conversation-id
prefixes, signal kinds, the judges' paraphrases), the decisions, and the
decision worker's steps. Packets with chat text, cases and the pseudonym map
are never served. Implemented in `backend/retrieval/review_routes.py`.

**`GET /api/admin/review/weeks`** - every reviewed week, oldest first:
`{"weeks": [{"week": "2026-W50", "real": {users, conversations, user_turns,
replies, marker_rate, tool_fail_rate, latency_p50_s, latency_p90_s,
claimed_action_notes, cjk_leaks, wrong_language, complaint_candidates,
reports, abandoned_after_failure, tool_calls, tool_failures}, "regressions":
["..."], "packets": 18, "failures": 7, "undecided": 3}], "judges": {"qwen":
{"kept": 4, "wrong": 1}, "claude": {...}}}`. `failures` is the count of judged
failures (stage 2) and `undecided` how many have no decision yet, both `null`
for a week that was not judged. `judges` counts, per judge, its findings the
operator kept (test case, fix) or called wrong, over all weeks. An empty list
before the first run.

**`GET /api/admin/review/weeks/{week}`** - one week's `metrics.json`:
`{week, window: {start, end}, real: {...all metrics, tools: {name: {calls,
failed, rate}}, failure_classes, marker_counts, audits, complaint_kinds},
admin: {...same, test traffic}, harness: {conversations}, regressions,
packets, conversations: [{conv: "<8-char prefix>", user: "U10", stratum:
"real"|"admin", signals: {kind: count}, score}], triage: null | {packets,
skipped, qwen_model, qwen_judged, claude_judged, claude_available,
claude_cost_usd, failures, by_category, by_severity, justified_complaints,
judge_agreement, rows: [{conv, user, turn, category, severity, confidence,
complaint_turn, justified: "yes"|"no"|"partly"|"no_complaint", summary,
expected, status: "NEW"|"KNOWN"|"RECURRING", status_ref: null | "<week>
<finding id>", id: "<conv prefix>:<turn>", judges: ["qwen"|"claude"],
agreed}]}, decisions: {<finding id>: {finding, action, reason, truth?, by, at, group?}},
actions: {<finding id>: {finding, step, case_id, at, decision_at, detail?,
category?, tier?, checks?, rubric?, passes?, graded?, runs?, cost_usd}}, notes:
{...}}`.
`summary` and `expected` are the judges' one-sentence paraphrases, never
quotes. `status` comes from the operator's decisions in earlier weeks, by
category: KNOWN after "known / won't fix", RECURRING after a test case or fix;
`status_ref` names the decision it matched. `actions` holds the decision
worker's latest step per finding: `drafted` (case staged; `checks` and
`rubric` are model-written), `rejected`, `needs_attachment`, `draft_failed`,
`baseline_deferred`, `baseline_failed`, `promoted` (`passes` of `graded`
replays passed), `retired`. `notes: {<finding id>: {finding, step, at,
decision_at, note?, commit?, turns?, cost_usd, detail?}}` holds the fix notes:
for a "fix" decision `noted` (`note`: Claude's
diagnosis against the deployed source, `{kind: "harness_fix"|"model_limit"|
"not_a_bug"|"unclear", summary, cause, locations: [{path, line, why}], change,
tests, cases, risk, measurable_by_replay, hands_off, confidence}`, read
against `commit`), `note_failed`, `note_waiting` (weekly budget). `400` for a malformed week, `404` for a week not
reviewed.

**`POST /api/admin/review/weeks/{week}/decisions`** - body `{finding: "<conv
prefix>:<turn>"` or `findings: ["<conv prefix>:<turn>", ...]` (max 500),
`action: "case"|"fix"|"known"|"wrong", reason?: string (max 500, required for
"known"), truth?: string (max 8000)}`. `truth` holds facts the operator
verified outside the conversation; the decision worker gives them to the
drafter as established (a wrong_fact case it would otherwise reject), and
blank text is dropped. Appends `{finding, action, reason, truth?, by:
<X-Munin-User key>, at}` per
finding to the week's `decisions.jsonl` in one write and returns `{decision:
{...first...}, decisions: [...]}`; the last decision per finding wins. A
`findings` list of two or more is a group decision (the Review tab groups one
conversation's failures of one kind): every record carries `group: <first
finding>`, and the worker drafts one test case per group, from that first
finding. `404` when the week or any finding does not exist (nothing is
written), `422` for a bad action, a missing reason or no finding. "case" makes
the cluster's decision worker draft a userfail test case; changing the decision
to "known" or "wrong" later retires that case (never deletes it); deciding
"case" or "fix" again restores it. "fix" is a test case plus a fix note: the
worker drafts or keeps the case and asks Claude for a note (nothing is changed).

The webui shows these on the admin dashboard's Review tab. The job's e-mail
links to `/?admin=review&week=<week>`, which opens that tab for an admin and
is removed from the address bar on load.

### 4.23 Deep Research (in-process agent): `/api/research/*`

The Deep Research users see. A long-running agent that runs **inside the
retrieval service** as a detached asyncio task (not a chat turn and not
a SLURM job), so it survives the client disconnecting. Delivery is
poll-based: `start` returns a `job_id` at once, the job writes an
ordered, durable event log, and the finished report lands in the
conversation as a markdown artifact plus a short assistant message.
Defined in `retrieval/research_routes.py` (lifecycle in
`deep_research_manager.py`, storage in `research_store.py`). Not to be
confused with the disabled legacy `/deepresearch/*` routes (§1).

**Auth**: every route requires `X-Munin-Email` (missing gives **401**,
message `"Missing X-Munin-Email header"`) and only ever returns the
caller's own jobs. Errors use the §3 envelope.

**Concurrency**: at most `DEEP_RESEARCH_MAX_CONCURRENT` jobs (default 1)
run at once; further jobs stay `queued` until a slot frees.

**Job status values**: `queued` → `running` → `done` | `error` |
`cancelled`. Job ids have the form `dr_<16 hex>`.

#### `POST /api/research/start`

**Body**:

```json
{
  "question": "How does membrane curvature affect protein sorting?",
  "conversation_id": "550e8400-...",
  "depth": "deep",
  "resume_job_id": null,
  "max_subq": 6,
  "screen_keep": 20,
  "read_cap": 8
}
```

- `question` (required, non-empty after trimming), else **400**.
- `conversation_id` (optional). Must be the caller's conversation, else
  **404**. When omitted, the backend creates a new conversation (persona
  `munin`, title = the first 80 chars of the question), so Deep Research
  can be the first action in a fresh chat.
- The question is recorded as a user message in the conversation.
- `depth` (optional, default `"deep"`, which includes the web tier).
- `resume_job_id` (optional): re-run one of the caller's own earlier
  jobs that is not currently running, reusing its checkpointed plan.
  A malformed, foreign, or still-running id gives **400**.
- `max_subq`, `screen_keep`, `read_cap` (optional integers): agent
  budget overrides (sub-questions, candidates kept per sub-question,
  full reads per sub-question; defaults 6 / 20 / 8 in
  `deep_research_agent.py`). Non-integers are ignored.
- **503** while maintenance mode is on (§4.1).

**Response (200)**:

```json
{"job_id": "dr_0123456789abcdef", "conversation_id": "550e8400-...",
 "created_conversation": false, "status": "queued"}
```

When `created_conversation` is `true`, the client switches to the
returned `conversation_id`.

#### `GET /api/research/status/{job_id}`

Full job record plus the ordered event log. Every read is a full
replay, so a client that reconnects just reads again.

```json
{
  "job_id": "dr_0123456789abcdef",
  "conversation_id": "550e8400-...",
  "user_email": "alice@example.org",
  "question": "...",
  "status": "running",
  "artifact_id": null,
  "error": null,
  "created_at": 1789461656.2,
  "updated_at": 1789461702.9,
  "events": [
    {"t": 0.4, "type": "plan", "items": [...]},
    {"t": 3.1, "type": "tool_call", "id": "...", "name": "search", "...": "..."},
    {"t": 9.8, "type": "tool_result", "id": "...", "...": "..."}
  ]
}
```

- `created_at` / `updated_at` are Unix epoch seconds (floats).
- Each event carries `t` (seconds since the job started) and `type`:
  `plan`, `plan_update`, `tool_call`, `tool_result`, `note`,
  `synthesising`, then `artifact` (with `artifact_id`, `title`,
  `n_resolved`, `n_sub_questions`, `n_citations`) and `done` on
  success, or `error` (with `message`) on failure. The tool events
  mirror chat `tool_call` / `tool_result` so the UI can render them the
  same way.
- **404** for an unknown job or one owned by another user.

#### `GET /api/research/for-conversation/{conversation_id}`

The conversation's most recent job (same shape as `status`), used to
re-render the inline research view when a chat is reopened:
`{"job": {...}}`, or `{"job": null}` when there is none (also for a
conversation the caller does not own).

#### `GET /api/research/jobs`

The caller's jobs, newest first, at most 50:
`{"jobs": [{"job_id", "conversation_id", "question", "status",
"created_at", "updated_at"}, ...]}` (no event log).

#### `POST /api/research/cancel/{job_id}`

Cancels a `queued` or `running` job: `{"cancelled": true}`. A job that
has already finished gives `{"cancelled": false}`; an unknown or foreign
job gives **404**.

**What the web UI calls**: `start`, `status` (polled) and
`for-conversation` (`frontend/webui/src/lib/api.ts`). `jobs` and
`cancel` are served but not used by the web UI today.

### 4.24 Voice mode: `/api/voice/*`

Speech to text and text to speech, proxied to the internal munin-voice
service (`VOICE_URL`, default `http://voice:8095`; Parakeet for STT,
Piper for TTS, CPU only). Defined in `retrieval/voice_routes.py`; reply
text is made speakable by `retrieval/speech_text.py`. Transcripts and
text are never logged.

**Auth**: every route needs a signed-in user (`X-Munin-User` or
`X-Munin-Email`, else **401**). Who may use voice is `VOICE_ENABLED`:
`admin` (default; the same auth role lookup as §4.22, and any failure of
that lookup means no), `all`, or `off` (an unknown value is `off`).
`transcribe` and `speak` give **403** to a caller who is not allowed.

**Service errors**: the voice service unreachable or timed out gives
**503**, a 5xx from it gives **502**, and its 4xx (undecodable audio,
audio too long) pass through with its message. All use the §3 envelope.

#### `GET /api/voice/status`

```json
{"enabled": true, "call_mode": true,
 "voices": {"de": "de_DE-kerstin-medium", "en": "en_GB-cori-high"}}
```

`enabled` is true when the caller is allowed and the service's `/health`
answered (cached about 30 s). `call_mode` equals `enabled` for now. A
caller who is not allowed gets `enabled: false` and empty `voices`, not
an error. The web UI shows voice controls only when `enabled`.

#### `POST /api/voice/transcribe`

Raw WAV request body (PCM16 or float32, any rate, mono or stereo), at
most 8 MB (**413** above that, checked before anything is proxied; an
empty body is **400**). Returns the service's JSON:
`{"text": "...", "duration_ms": 900, "processing_ms": 120, "partial": false}`.

`?partial=1` marks a live-words snapshot of speech still in progress (the
web UI sends one about every 0.7 s while someone speaks). It is never
queued: when the service's two transcription slots are busy it answers
**429** at once and the UI skips that update. Partials have a 5 s budget
and are not logged per request; `GET /health` on the voice service counts
`partials.served` and `partials.dropped`.

#### `POST /api/voice/speak`

**Body**: `{"text": "...", "lang": "auto"}`, `lang` one of `auto`
(default), `de`, `en`. The text is cleaned for speech (citations, DOIs,
URLs, markdown and emoji removed; code blocks, tables and hard formulas
replaced by a short pointer to the chat; units and symbols spelled out)
and `auto` is resolved by stop-word detection. Returns `audio/wav`
(PCM16 mono) with header `X-Munin-Voice-Lang: de|en`, or **204** with no
body when nothing speakable is left. **400** for a missing or non-string
`text`, an unknown `lang`, more than 8000 characters, or more than 1000
characters after cleaning (send one sentence or paragraph at a time).

### 4.25 Munin Code: `/api/munin-code/*` and `/munin-code/*`

Munin Code is upstream Qwen Code (Apache-2.0), unmodified, branded only
through its own `settings.json` and connected to the public `/v1` API.
Plan and decisions: `docs/agent-track/MUNIN-CODE-PLAN.md`. One route is
on the cluster; the rest are on the VPS gateway (`frontend/gateway/munin_code.py`).
Gateway errors use the §3 envelope with a `code` field:
`{"error": {"code": "...", "message": "..."}}`.

#### C1 `GET /api/munin-code/approved` (cluster, retrieval)

The Qwen Code release the version gate (`backend/munin_code/gate.py`,
daily timer) last approved. Read from `/data/munin-code/approved.json`
(host `/opt/munin/data/munin-code/approved.json`, written only by the
gate). Public like §4.1b: a version, asset names and checksums, nothing
else. Defined in `retrieval/munin_code_routes.py`.

```json
{"version": "0.30.6", "tag": "v0.30.6", "tested_at": "2026-12-18T09:30:00Z",
 "assets": {"linux-x64":   {"name": "qwen-code-linux-x64.tar.gz",   "sha256": "<hex>"},
            "linux-arm64": {"name": "qwen-code-linux-arm64.tar.gz", "sha256": "<hex>"},
            "win-x64":     {"name": "qwen-code-win-x64.zip",        "sha256": "<hex>"}},
 "suite": {"passed": 3, "total": 3}}
```

**404** `{"detail": "none approved"}` when the file is missing,
unreadable or malformed. The gate approves a release only when the whole
suite passed and every answer came from the vLLM model (`/api/system`
is checked before and after the suite, and the model id qwen reports
must equal `serving.served_model`); otherwise the run is logged as
skipped and nothing is written.

#### G1 `POST /api/munin-code/connect` (gateway, browser session)

Same auth as `POST /api/keys` (browser session; **401** otherwise). No
body. Returns a one-time connect code and the two install commands:

```json
{"code": "ABCD-EFGH", "expires_at": "2026-12-18T09:45:00+00:00",
 "linux": "curl -fsSL https://muninai.org/munin-code/install.sh | sh -s -- ABCD-EFGH",
 "windows": "powershell -NoProfile -ExecutionPolicy Bypass -Command \"& ([scriptblock]::Create((irm https://muninai.org/munin-code/install.ps1))) -Code ABCD-EFGH\""}
```

Code: 8 characters from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`, single use,
valid 15 min, stored hashed (`munin_code_codes`). At most 5 open codes
per user: a new one retires the oldest.

- **403** `api_disabled`: an admin paused this user's API access (§4.26).

#### G2 `POST /munin-code/redeem` (gateway, api host, public)

On `https://api.<domain>`. Body
`{"code": "ABCD-EFGH", "hostname": "lab-pc", "platform": "linux-x64|linux-arm64|win-x64"}`.
Rate limited to 10 attempts per 10 min per client IP. Creates an API
key for the code's user in `api_keys`, exactly as `POST /api/keys` does,
and marks the code used.

```json
{"api_key": "sk-munin-...", "key_name": "Munin Code (lab-pc)",
 "settings": {"...": "the G4 object"}, "latest": {"...": "the G3 object, or null"}}
```

The hostname is sanitized and cut to 40 characters. `Cache-Control: no-store`.

- **400** `invalid_code`: unknown, used or expired code.
- **400** `invalid_request`: body not JSON, or unknown `platform`.
- **403** `api_disabled`: the code's user is paused (§4.26). The code
  stays unused, so it works if access is turned back on before it expires.
- **429** `rate_limited`.

#### G3 `GET /munin-code/latest.json` (gateway, public)

The newest fully mirrored build:

```json
{"version": "0.30.6", "tag": "v0.30.6", "promoted_at": "<iso>",
 "assets": {"linux-x64": {"url": "https://muninai.org/munin-code/files/0.30.6/qwen-code-linux-x64.tar.gz",
                          "sha256": "<hex>", "size": 94371840},
            "linux-arm64": {"...": "..."}, "win-x64": {"...": "..."}}}
```

**404** `not_found` until a version is mirrored. Mirror: a gateway task
(at startup, then hourly) reads C1; for a new version it downloads the
three builds from the upstream GitHub release, checks each sha256
against C1, stores them under `/mnt/uploads/munin-code/<version>/` and
only then writes `latest.json`. The newest 2 versions are kept. A
partial version is never served.

#### G4 `GET /munin-code/settings.json` (gateway, public)

The canonical Qwen Code `settings.json`, with no key. The provider
(`modelProviders.openai[0]`) is `id: "munin"`, `name: "Munin (<backbone.display>)"`,
`envKey: "MUNIN_API_KEY"`, `baseUrl: "https://api.<domain>/v1"`,
`generationConfig.contextWindowSize` from `backbone.context_window`
(131072 when unknown) and `generationConfig.modalities.image` from
`backbone.vision` (true when unknown). Also `security.auth.selectedType: "openai"`,
`model.name: "munin"`, usage statistics off, auto update off, the
models.dev catalog refresh off, and the Munin Code banner (`ui.*`). The
approval mode is not set: upstream's default stays. Facts come from the
gateway's cached §4.1b.

#### G5 `GET /munin-code/files/<version>/<asset name>` (gateway, public)

Download of a mirrored build. **404** `not_found` for an unknown version
or name. Cached as immutable.

Routing (Caddy): `<domain>/munin-code/latest.json`, `settings.json` and
`files/*` go to the gateway; `install.sh` and `install.ps1` are static
files from `frontend/static/landing/munin-code/`; G2 is on the api host.

### 4.26 API quota and per-user API access (gateway)

VPS gateway only (`frontend/gateway/api_access.py`); the cluster has no
part in it. Only API-key traffic counts toward the monthly token quota;
browser chat is free.

**Weighted tokens.** The quota counts output tokens fully and input tokens
at `input_weight` (quotas.yml `default.input_weight`, 0.1 when absent,
0..1, global only: a per-user override of it is ignored). Agentic clients
resend the whole context on every step and vLLM's prefix cache makes that
resent input cheap, so output is the real GPU cost; 0.1 matches common
cached-input pricing. Limits, custom limits and grants are all in weighted
tokens. A `usage_log` row with no input/output split (both 0 or NULL) but
a `tokens_total` counts that total as input.

**Effective quota.** `frontend/config/quotas.yml` is the global default
(`default.tokens_per_month`, `default.input_weight`, `overrides` per address, in
embedded mode (§4.29) per user key, with
`tokens_per_month` or `unlimited`). An admin's per-user setting in the
gateway DB wins over it and applies on the next request, no restart:

- limit = (unlimited ? none : custom limit ?? quotas.yml) + free tokens
  granted this calendar month (UTC)
- used = round(`SUM(tokens_output)` + input_weight x `SUM(tokens_input)`)
  over `usage_log` rows with `source = 'api_key'` since the month start,
  or since an admin reset if that was later this month

Admins (role `admin` or `ADMIN_EMAILS`) are never limited. Over the
limit: **429** `rate_limited` with `Retry-After`. The quota applies to
API keys on `/v1/*` and on every `/api/*` route that does work, including
`/api/chat/completions` (api.<domain> routes every path to the gateway,
so an API key can reach it there). Read-only GETs (`chats`, `status`,
`personas`, ...) are exempt.

**Paused.** A paused user's API keys are kept but refused with **403**
`{"error": {"code": "api_disabled", "message": "API access paused by an admin."}}`
on `/v1/*` (including `/v1/models`) and on any API-key request to `/api/*`.
`POST /api/keys`, `POST /api/munin-code/connect` and
`POST /munin-code/redeem` refuse the same way. Browser use of the app is
unaffected. Turning access back on makes the existing keys work again.
The API keys of a **blocked** user (below, "Blocking a user") get 403
`user_blocked` instead, whether they are paused or not.

Tables (gateway SQLite, keyed by the user key, `u<id>` or `h-<id>`):
`api_access` (`user_key` PK, `disabled`, `limit_override`, `unlimited`,
`reset_at`, `note`, `updated_by`, `updated_at`) and the append-only ledger
`api_grants` (`id`, `user_key`, `kind` grant/reset/disable/enable/limit,
`tokens`, `month` `YYYY-MM`, `reason`, `by`, `at`). A reset only sets
`reset_at`; `usage_log` rows are never changed or deleted (Credit Munin
and the publication summaries read them).

#### `GET /api/usage/me` (browser session)

The caller's usage this month. Quota fields in `current_month`:

```json
{"current_month": {"tokens_used": 120000, "tokens_limit": 2500000, "tokens_remaining": 2380000,
  "tokens_input": 900000, "tokens_output": 30000, "input_weight": 0.1, "tokens_granted": 500000, "unlimited": false, "reset_at": null, "api_tokens_month": 340000,
  "requests": 51, "api_requests": 40, "chat_tokens": 90000, "tools_used": {"paper_search": 3}},
 "api_keys": [{"key_prefix": "sk-munin-ab12", "name": "laptop", "tokens_this_month": 340000, "last_used": "..."}],
 "is_admin": false, "disabled": false}
```

`tokens_used` is the quota view in weighted tokens (reset-aware);
`tokens_input` / `tokens_output` are the raw API-key counts in the same
window. `api_tokens_month` is all raw API-key tokens this calendar month. `tokens_limit` and
`tokens_remaining` are `null` when the user has no limit.

#### `GET /api/admin/api-access` (admin)

API use this month for every user with API-key usage this month or a
setting: `{"month": "2026-12", "input_weight": 0.1, "users": {"u7": {"disabled": false,
"limit_mode": "default", "unlimited": false, "limit": 2000000, "used": 250000,
"granted": 0, "tokens_input": 2000000, "tokens_output": 50000}}}`. `used`
and `limit` are weighted. Users not listed have used nothing.

#### `GET /api/admin/api-access/{user_key}` (admin)

```json
{"user_key": "u7", "month": "2026-12", "disabled": false, "limit_mode": "custom",
 "unlimited": false, "base_limit": 5000000, "default_limit": 2000000, "granted": 500000,
 "limit": 5500000, "used": 1200000, "tokens_input": 10000000, "tokens_output": 200000,
 "input_weight": 0.1, "remaining": 4300000,
 "since": "2026-12-01T00:00:00+00:00", "reset_at": null, "note": "", "updated_by": "admin@example.org",
 "updated_at": "...", "active_keys": 2,
 "ledger": [{"kind": "grant", "tokens": 500000, "month": "2026-12", "reason": "deadline",
             "by": "admin@example.org", "at": "..."}]}
```

`limit_mode` is `default` (quotas.yml), `custom` or `unlimited`. `ledger`
is the last 10 changes, newest first. The quotas.yml lookup needs the
user's address: the gateway asks munin-auth for it (falling back to the
last address seen, then an optional `?email=` hint).

#### `PUT /api/admin/api-access/{user_key}` (admin)

Partial update, any of: `{"disabled": true, "limit_mode": "default|custom|unlimited",
"limit": 5000000, "note": "...", "reason": "..."}`. `limit` is required
(whole number above 0) with `custom`. A change of `disabled` writes a
`disable`/`enable` ledger entry, a change of limit a `limit` entry, with
`reason`. Returns the GET object.

#### `PATCH /api/admin/api-access/{user_key}/keys/{key_id}` (admin)
Body `{"own_model_only": true}`: the switch "only the own model" (§2) of one active key. Returns the
user's details as above, whose `keys` list the active keys with `own_model_only`. A change is a
ledger entry `own_model`. Owners use `PATCH /api/keys/{key_id}` with the same body (browser session
only), which returns `{"id", "own_model_only"}`; `GET` and `POST /api/keys` carry the field too. Both
answer **404** for a key that is unknown, revoked or another user's, and work from the next request on.

#### `POST /api/admin/api-access/{user_key}/grant` (admin)

`{"tokens": 500000, "reason": "..."}`: free tokens on top of the limit
for the current month only. Returns the GET object.

#### `POST /api/admin/api-access/{user_key}/reset` (admin)

`{"reason": "..."}` (optional): sets `reset_at` to now, so `used` starts
again from 0. Returns the GET object.

Errors on all of them: **403** `forbidden` for a non-admin (the role comes
from forward-auth headers, which Caddy strips on the api host, so an API
key never passes), **400** `invalid_request` for a bad body.

#### Blocking a user: `/api/admin/user-blocks` (admin)

Closes all of Munin for one account: browser, API keys and Munin Code
(ADR 0016, `frontend/gateway/user_blocks.py`). The gateway's table
`user_blocks` is the truth; munin-auth and retrieval (§4.28) hold copies.

- `GET /api/admin/user-blocks` -> the blocked users only:
  `{"users": {"u12": {"blocked": true, "reason": "left the group", "by": "admin@example.org", "at": "..."}}}`.
- `PUT /api/admin/user-blocks/{user_key}` with `{"blocked": true, "reason": "..."}`
  or `{"blocked": false}`. `reason` is optional, at most 500 characters.
  `user_key` is in lower case (`a-z 0-9 . _ -`, at most 128), never an
  address. It need not belong to an account.

```json
{"user_key": "u12", "blocked": true, "reason": "left the group", "by": "admin@example.org",
 "at": "...", "confirmed": false, "waiting": ["standby backend"]}
```

The gateway refuses the user from the moment it answers, whatever
`confirmed` says. `confirmed` is false when a part of Munin did not take
the change within 5 seconds; `waiting` names it: `backend` (running work
may go on), `standby backend`, or `munin-auth` (sessions and login). The
gateway repeats it until it succeeds, also after a restart, so there is no
need to send it again. Repeating a block without a reason keeps the first
reason, admin and time.

Errors: **403** `forbidden` (not an admin in a browser session), **400**
`invalid_request`, **409** `cannot_block_yourself`, **503**
`block_state_unknown` when the change could not be saved. A blocked user
gets **403** `user_blocked` on every gateway route except `/health`,
`/api/system` and the public `/munin-code/*` files, and anybody with an
identity gets **503** `block_state_unknown` while the gateway cannot read
its table.

**munin-auth's side.** `GET /internal/user-blocks` and
`PUT /internal/user-blocks/{key}` as in §4.28, with
`Authorization: Bearer <KB_GATE_TOKEN>`. Without `KB_GATE_TOKEN` they are
closed (401) and every change stays `confirmed: false`. An admin's cookie does
not open them. A block ends all sessions of the account; login says so only
after a correct code. `GET /auth/me` answers 403 `user_blocked` to a
session the block has ended, so that an open page can say why; all other
routes answer 401.

### 4.27 Munin jobs: `/api/jobs/*`

Batch jobs on the cluster's `munin-jobs` partition: a script or notebook
plus input files, a curated image and a size; it runs under a throwaway
pool account with no network, and its results are kept 3 days. Design:
`docs/MUNIN-JOBS-PLAN.md`; the binding contract for this API is
`docs/MUNIN-JOBS-INTERFACES.md` §4 (shapes) and §5-6 (forwarding).

**Where it lives.** Retrieval (`retrieval/jobs_routes.py`, helper
`retrieval/jobs_client.py`) forwards every route to the job broker
(`backend/jobs`, a host service) over a unix socket
(`MUNIN_JOBS_SOCKET`, `/run/munin-jobs/broker.sock` in the container),
mapping `/api/jobs/...` to the broker's `/jobs/...`. Method, query string,
status and body pass through unchanged. Retrieval never copies client
headers to the broker: it sends `X-Munin-User` (the caller's key),
`X-Munin-Email`, and `Content-Type` / `Content-Length` on uploads.
File contents, log text and args are never logged.

**Who may use it.** A signed-in user (`X-Munin-User`, else **401**
`unauthorized`), allowed by `JOBS_ENABLED`: `admin` (default; the §4.22
role lookup, any failure of it means no), `all`, or `off` (an unknown
value is `off`). Excluded callers get **403** `jobs_disabled`; the web UI
calls `GET /api/jobs/options` on load and hides the Jobs entry on that
403. Browser sessions only: the gateway answers an API key with **403**
`jobs_browser_only` (API keys and Munin Code come later). Every route is
keyed by the caller's user key; another user's job answers **404**
`job_not_found`, never 403, so ids do not leak.

**Gateway.** `/api/jobs*` and `/api/admin/jobs*` always go to the
cluster (never the reduced-mode standby; jobs exist only there), are not
counted against the token quota and not written to `usage_log`.
Uploads and downloads are streamed, never held in memory.

**Upload path (decided in J2).** Input files go through the gateway as
plain `PUT`s in chunks with an offset (below), not through tusd. tusd
stores a whole upload on the VPS disk first and the hook service then
POSTs it to the cluster, a second full transfer; for up to 2 GiB per job
that costs VPS disk and time for nothing. A chunked PUT is resumable per
chunk (a dropped connection costs one 32 MiB chunk; the client resumes
from the file's size), and each chunk streams VPS -> tunnel -> retrieval
-> broker. Caddy has no body-size limit on `/api/*`; the gateway refuses a
single request whose `Content-Length` is above 2 GiB (**413**
`input_too_large`) before forwarding, and the broker counts bytes for the
whole job.

**Path parameters.** Retrieval checks them before they go into a broker
URL: a job id is `j` + 12 lowercase hex characters (anything else:
**404** `job_not_found`); a file path follows the rules below (anything
else: **400** `invalid_path`). The gateway refuses `.` / `..` path
segments with **400** `invalid_path`.

**Errors.** Broker errors arrive bare, `{"error": {"code", "message",
...}}`; errors retrieval raises itself (401, 403 `jobs_disabled`, 503
`jobs_unavailable`, 400 `invalid_path`) come through `HTTPException` as
`{"detail": {"error": {...}}}` (§3). Clients read
`body.error ?? body.detail.error`. `message` is always a plain sentence a
user can read.

| Status | `code` | Extra fields | When |
|---|---|---|---|
| 400 | `invalid_request` | `field` | a body or query field is malformed |
| 400 | `invalid_path` | | a file path breaks the rules below |
| 400 | `unknown_image` | | image id not offered |
| 400 | `invalid_entry` | | entry extension not `.py`/`.sh`/`.ipynb` |
| 400 | `entry_missing` | | submit with no entry, or entry not uploaded |
| 400 | `resources_exceed_limit` | `field`, `limit` | CPUs, memory, time or GPUs over the user's limit |
| 400 | `image_no_gpu` | | `gpus: 1` on an image without GPU support |
| 401 | `unauthorized` | | no user key |
| 403 | `jobs_disabled` | | `JOBS_ENABLED` excludes this user (retrieval) |
| 403 | `jobs_browser_only` | | API key or Munin Code (gateway) |
| 403 | `jobs_paused` | | an admin paused this user's jobs |
| 404 | `job_not_found` | | unknown id or another user's job |
| 404 | `file_not_found` | | |
| 409 | `wrong_state` | `state` | action not allowed in the job's state |
| 409 | `limit_active` | `limit` | third queued/running job |
| 409 | `limit_gpu` | `limit` | second GPU job |
| 409 | `limit_drafts` | `limit` | fourth draft |
| 409 | `limit_storage` | `limit`, `used` | submit while the user's jobs keep more than 30 GiB of files |
| 409 | `offset_mismatch` | `size` | chunk offset is not the file's current size |
| 409 | `upload_busy` | | another upload to the same job is still running (one at a time per job) |
| 409 | `files_expired` | | rerun or download of an expired job |
| 413 | `input_too_large` | `limit`, `used` | inputs would pass 2 GiB (`used` only from the broker) |
| 413 | `too_many_files` | `limit` | more than 1000 input files |
| 503 | `jobs_closed` | | admin closed Munin jobs (`accepting: false`) |
| 503 | `jobs_unavailable` | | the broker (retrieval) or the cluster (gateway) is not reachable |
| 500 | `internal_error` | | anything else; logged with the job id |

**Limits.** Per user: 2 jobs queued or running, 1 GPU job, 3 drafts. Per
job: 1-8 CPUs, 1-32 GiB memory, 0 or 1 GPU, 1-240 min, inputs 2 GiB and at
most 1000 files, results 10 GiB. All Munin jobs together: 8 CPUs, 48 GiB,
1 GPU (a job over the free capacity waits, it is not refused). Results
kept 3 days after the end, drafts 1 day. GiB everywhere (`mem_gb: 32` is
SLURM `--mem=32G`); byte counts are integers; times are ISO 8601 UTC with
`Z` and whole seconds; durations are integer seconds unless the name says
`_min`.

**States.** `draft` (inputs uploading, editable) -> `queued` ->
`running` -> `done` | `failed` | `cancelled` | `timeout` | `oom` ->
`expired` (files deleted, row kept). `reason` adds detail: `failed`:
`exit_nonzero`, `submit_error`, `node_fail`, `output_too_large`, `lost`,
`cancelled_externally`; `cancelled`: `user`, `admin`; `timeout`:
`time_limit`; `oom`: `memory_limit`; `expired`: `retention`, `deleted`.
While `queued`, `wait_reason` says why: `capacity` (Munin jobs at their
ceiling), `pool` (no free pool account), `slurm` (waiting for the node;
people's jobs go first), `maintenance` (would cross the Monday 04:00
drain), `paused` (an admin closed Munin jobs).

#### Objects

**Resources**: `{"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60}`

**Job**

```json
{
  "id": "j3f9a0c1b2d4e",
  "name": "fit spectra",
  "image": "sci-python",
  "entry": "fit.py",
  "args": ["--n", "100"],
  "resources": {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60},
  "notify": true,
  "origin": "page",
  "conversation_id": null,
  "rerun_of": null,
  "state": "queued",
  "reason": null,
  "wait_reason": "slurm",
  "queue_position": 1,
  "cancel_requested": false,
  "exit_code": null,
  "input_bytes": 1048576,
  "output_bytes": null,
  "usage": null,
  "created_at": "2026-12-21T10:00:00Z",
  "submitted_at": "2026-12-21T10:05:00Z",
  "started_at": null,
  "ended_at": null,
  "expires_at": null
}
```

- `usage`: `null` until the job ended and accounting answered, then
  `{"elapsed_s": 754, "cpu_seconds": 1300, "max_rss_mb": 2048}`
  (`max_rss_mb` may be null).
- `expires_at`: for a draft, when it is removed (created + 24 h); for an
  ended job, when its files are deleted; `null` otherwise.
- `queue_position`: 1-based rank among all queued Munin jobs (all users)
  by `submitted_at`; position only, no time estimate.
- There is no `runtime` field: compute it from `started_at` and
  `ended_at` (or now).

**ImageInfo**

```json
{"id": "sci-python", "label": "Scientific Python",
 "description": "Python 3.12 with the usual scientific stack.",
 "packages": ["python 3.12", "numpy", "scipy", "pandas", "scikit-learn", "matplotlib", "h5py", "numba", "papermill"],
 "gpu": false}
```

**JobLimits** (effective for this user)

```json
{"max_active": 2, "max_gpu_jobs": 1, "max_cpus": 8, "max_mem_gb": 32, "max_time_min": 240,
 "max_input_bytes": 2147483648, "max_output_bytes": 10737418240, "max_files": 1000,
 "max_drafts": 3, "retention_days": 3, "max_retained_bytes": 32212254720}
```

**Capacity** (all Munin jobs together; `*_used` counts jobs that hold a
SLURM id)

```json
{"cpus_total": 8, "cpus_used": 4, "mem_gb_total": 48, "mem_gb_used": 16,
 "gpus_total": 1, "gpus_used": 0, "queued": 3, "running": 2}
```

#### `GET /api/jobs/options`

```json
{
  "images": [ImageInfo, ...],
  "limits": JobLimits,
  "defaults": {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60},
  "entry_extensions": [".py", ".sh", ".ipynb"],
  "usage": {"active": 1, "gpu_active": 0, "drafts": 0},
  "capacity": Capacity,
  "paused": false,
  "accepting": true,
  "notice": null,
  "next_drain": "2026-12-28T03:00:00Z"
}
```

`paused`: an admin paused this user's jobs. `accepting: false`: all Munin
jobs are closed; `notice` is the admin's message (may be set while
accepting, too). `next_drain`: start of the next weekly drain, so the form
can warn when the time limit would cross it.

#### `GET /api/jobs/cluster`

How busy the cluster is, for the Compute page's "Cluster load" card. Any
jobs user may call it; every caller gets the same aggregates (never job
names, user names or pool accounts). The broker caches it for 15 s.

```json
{
  "nodes": [
    {"name": "sleipnir", "compute": true, "state": "IDLE", "cpus_alloc": 0, "cpus_total": 16,
     "cpu_load": 0.07, "mem_alloc_mb": 0, "mem_total_mb": 125000, "gpus_alloc": 0, "gpus_total": 2,
     "gpus": [{"index": 0, "name": "NVIDIA GeForce RTX 5090", "mem_used_mb": 1200,
               "mem_total_mb": 32607, "util_pct": 3}]},
    {"name": "hugin", "compute": false, "state": "MIXED", "cpus_alloc": 12, "cpus_total": 20,
     "cpu_load": 0.35, "mem_alloc_mb": 65536, "mem_total_mb": 122000, "gpus_alloc": 2, "gpus_total": 2,
     "gpus": null}
  ],
  "jobs_running": 3,
  "jobs_pending": 1,
  "updated_at": "2026-12-22T01:00:00Z"
}
```

`compute: true` marks the node Compute jobs run on; it comes first, the
others by name. CPUs and memory are SLURM's allocation (memory in MB as
SLURM reports it), not measured use. `gpus_alloc`/`gpus_total` are whole
GPUs from SLURM (GPUs taken by `gres/shard` jobs count as in use, rounded
up per GPU); `gpus` is per-GPU memory and utilisation from nvidia-smi,
`null` when not known for that node; `cpu_load` and `util_pct` may be
`null`. `jobs_running`/`jobs_pending` count every job in SLURM, all
partitions. 503 `cluster_unavailable` when SLURM cannot be asked, 503
`jobs_unavailable` when the broker is down.

#### `POST /api/jobs`

Creates a draft. Body:

```json
{"name": "fit spectra", "image": "sci-python", "entry": null, "args": [],
 "resources": {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60}, "notify": true}
```

All fields but `name` are optional (defaults from options; `image`
defaults to the first image). `name`: 1-80 characters after trimming, no
control characters. `args`: at most 32 strings of at most 256 characters,
no NUL. `entry`: a path under `in/` (no `in/` prefix), may be set before
the file is uploaded. -> **201** Job (`state: "draft"`). Checks: paused
(**403** `jobs_paused`), closed (**503** `jobs_closed`), resources over
the user's limit (**400** `resources_exceed_limit`), `image_no_gpu`,
fourth draft (**409** `limit_drafts`).

#### `PATCH /api/jobs/{id}`

Edits a draft: any subset of the create fields (`resources` may be
partial). -> 200 Job. Not a draft -> **409** `wrong_state`.

#### `DELETE /api/jobs/{id}`

A draft is removed with its files (**204**, no body); an ended job's files
are deleted now (200 Job, `state: "expired"`, `reason: "deleted"`);
queued/running -> **409** `wrong_state` (cancel first); expired -> 200 Job
unchanged.

#### `PUT /api/jobs/{id}/files/in/{path}`

Uploads an input file, raw bytes as the body
(`Content-Type: application/octet-stream`). Only `in/` is writable, only
while the job is a draft.

- `?offset=0` or no offset: create or replace the file with this body.
- `?offset=N` (N > 0): append this body; N must equal the file's current
  size, else **409** `offset_mismatch` with `size` (the client resumes
  there).
- Bytes are counted while streaming; passing `max_input_bytes` for the
  whole job aborts with **413** `input_too_large` and the partial chunk is
  discarded (the file keeps the size it had before this request).
- -> 200 `{"path": "in/data/a.csv", "size": 33554432, "input_bytes": 104857600}`.

The web UI uploads in 32 MiB chunks (offset = bytes sent so far), so a
dropped connection costs one chunk and a page reload can resume from
`GET /api/jobs/{id}/files`. One PUT may carry a whole small file.

#### `DELETE /api/jobs/{id}/files/in/{path}`

Draft only. -> 200 `{"path": "in/data/a.csv", "input_bytes": 71303168}`.

#### Files and results

Paths on the wire are relative to the job directory and start with an
area: `in/...` (inputs), `work/...` (what the job wrote under `/work`, its
working directory: the results), `out/log.txt` (the log) and
`out/exit_code`. Segments match `^[A-Za-z0-9_][A-Za-z0-9._ -]{0,127}$`
(so no `..`, no leading dot or dash), at most 8 segments after the area,
at most 512 characters; symlinks are never followed. That rule is for
uploads and the entry. Downloads (`GET .../files/{path}`, the zip) take
any name a job wrote: any segment that is not `.` or `..` and has no `/`
or NUL, at most 255 bytes of UTF-8, at most 64 segments and 4096
characters. Names that are not valid UTF-8 are left out of the listing and
the zip. In URLs each segment is percent-encoded, the slashes kept.

#### `GET /api/jobs/{id}/files`

```json
{"files": [{"path": "in/fit.py", "size": 2048, "mtime": "2026-12-21T10:01:00Z"},
           {"path": "work/result.csv", "size": 9000, "mtime": "2026-12-21T10:20:00Z"},
           {"path": "out/log.txt", "size": 5120, "mtime": "2026-12-21T10:20:00Z"}],
 "input_bytes": 2048, "output_bytes": 14120, "truncated": false, "complete": true}
```

At most 5000 entries (`truncated: true` past that), sorted by path.
`complete: false` while the job is queued with a SLURM id or running: then
only the inputs from the manifest are listed (`mtime: null`). Expired ->
`{"files": [], ...}`.

#### `GET /api/jobs/{id}/files/{path}`

The file, streamed. Draft or ended (not expired) only, else **409**
`wrong_state` / `files_expired`. `Content-Disposition: attachment` unless
`?inline=1`, which is honoured for `text/plain`, `text/csv`, `image/png`,
`image/jpeg` and `image/svg+xml` only. Every file response carries
`X-Content-Type-Options: nosniff` and `Content-Security-Policy: sandbox`
(retrieval and the gateway pass both through).

#### `GET /api/jobs/{id}/zip`

`?area=results|inputs|all` (default `results` = `work/` + `out/`): a
streamed ZIP (stored, ZIP64, no `Content-Length`),
`Content-Disposition: attachment; filename="<name-slug>-<id>.zip"`. Ended
jobs only (and drafts for `inputs`).

#### `POST /api/jobs/{id}/submit`

Body `{}` or empty. Runs all checks (paused, closed, resources, GPU image,
entry present in `in/` (**400** `entry_missing`), **409** `limit_active`,
**409** `limit_gpu`). -> 200 Job (`state: "queued"`). Not a draft ->
**409** `wrong_state`.

#### `GET /api/jobs`

`?state=all|active|ended|draft&limit=50&before=<job id>` ->
`{"jobs": [Job, ...], "next_before": "<job id>" | null}`, newest
`created_at` first, `limit` 1..200. `before` is the last id of the
previous page. `expired` jobs count as `ended` for the filter.

#### `GET /api/jobs/{id}`

-> Job.

#### `GET /api/jobs/{id}/log`

`?from=<byte offset>&max=<bytes>`

```json
{"from": 0, "next": 5120, "size": 5120, "text": "...", "eof": false}
```

- `max` 1..1048576, default 65536.
- No `from`: the last `max` bytes (the tail); `from` is then where that
  tail starts. The live view calls once without `from`, then with
  `from = next` every 3 s.
- `from` past `size` -> `from = size`, empty text.
- `text` is UTF-8 decoded with replacement; a cut multi-byte character at
  the end is held back (`next` stops before it).
- `eof`: the job has ended and `next == size`; the live view stops
  polling.
- Draft -> `{"from": 0, "next": 0, "size": 0, "text": "", "eof": false}`.
  Expired -> **409** `files_expired`.

#### `POST /api/jobs/{id}/cancel`

-> 200 Job. A queued job without a SLURM id is `cancelled` at once;
otherwise the cancel is sent to SLURM and the job is returned still
`queued`/`running` with `cancel_requested: true`, ending at the next poll.
Draft -> **409** `wrong_state` (use DELETE), ended -> **409**
`wrong_state`.

#### `POST /api/jobs/{id}/rerun`

-> **201** Job: a new draft with the same name, image, entry, args,
resources and notify, `rerun_of` set, and a copy of the source's `in/`
files ("Run again with changes"). Source expired -> **409**
`files_expired`; the drafts limit applies.

### 4.27a Munin jobs admin: `/api/admin/jobs*`

All users' jobs, global open/close, per-user limits and pause, pool
status. Retrieval (`retrieval/jobs_admin_routes.py`) mounts these behind
the same admin check as §4.22 (`_require_admin_email`); `JOBS_ENABLED`
does not apply. Forwarded to the broker's `/admin/jobs...` with
`X-Munin-Admin-Email` (the admin who called, recorded as `updated_by` /
`cancelled_by_admin`). Browser only at the gateway, as §4.27. A user key
in the path is `u<id>` or `h-<id>` (or a legacy address); a pool user is
`munin-job-NNN`; anything else is **400** `invalid_request`.

**AdminJob** = Job plus:

```json
{"user_key": "u12", "user_email": "person@example.org", "pool_user": "munin-job-007",
 "slurm_job_id": "f1001", "cancelled_by_admin": null}
```

#### `GET /api/admin/jobs`

`?state=all|active|ended|draft|<state>&user=<user key>&limit=100&before=<job id>`
-> `{"jobs": [AdminJob, ...], "next_before": ...}`.

#### `GET /api/admin/jobs/status`

```json
{
  "backend": "fake",
  "accepting": true,
  "notice": null,
  "capacity": Capacity,
  "pool": {"size": 32, "free": 30, "leased": 2,
           "quarantined": [{"user": "munin-job-009", "uid": 61009, "job_id": "j...", "since": "...", "note": "process left"}]},
  "node": {"name": "sleipnir", "state": "MIXED", "cpu_load": 3.2, "cpus_alloc": 4, "cpus_total": 16},
  "next_drain": "2026-12-28T03:00:00Z"
}
```

`node` is `null` when the backend cannot answer.

#### `POST /api/admin/jobs/{id}/cancel`

-> AdminJob (reason `admin`, mail sent to the owner).

#### `GET /api/admin/jobs/settings`

-> `{"accepting": true, "notice": null}`.

#### `PUT /api/admin/jobs/settings`

Body `{"accepting"?: bool, "notice"?: string | null}` (notice at most 500
characters) -> the same shape. Closing does not touch running jobs; queued
jobs without a SLURM id wait (`wait_reason: paused`).

#### `GET /api/admin/jobs/users`

-> `{"defaults": JobLimits, "users": [UserJobSettings, ...]}`: every user
with a settings row or any job in the last 30 days.

#### `GET /api/admin/jobs/users/{user_key}`

-> UserJobSettings:

```json
{"user_key": "u12", "user_email": "person@example.org", "paused": false,
 "overrides": {"max_active": null, "max_gpu_jobs": null, "max_cpus": null, "max_mem_gb": 16, "max_time_min": null},
 "effective": JobLimits, "active": 1, "jobs_30d": 7, "note": null,
 "updated_by": "admin@example.org", "updated_at": "2026-12-21T09:00:00Z"}
```

#### `PUT /api/admin/jobs/users/{user_key}`

Body, any subset:

```json
{"paused": true, "overrides": {"max_mem_gb": 16, "max_cpus": null}, "note": "asked for less"}
```

`null` in `overrides` clears that override; a key left out is unchanged.
Above the ceiling (CPUs 8, memory 48 GiB, time 240 min, `max_gpu_jobs` 0
or 1, `max_active` 0..8) -> **400** `resources_exceed_limit`. Pausing
refuses new drafts and submits for that user; it does not cancel anything.
-> 200 UserJobSettings.

#### `POST /api/admin/jobs/pool/{pool_user}/release`

Re-runs the cleanup checks on a quarantined pool account -> 200
`{"user": "munin-job-009", "state": "free"}` (`free`, or still
`quarantined` with the new note).

### 4.28 Blocked users (retrieval, ADR 0016)

An admin blocks a user in the gateway, which holds the truth. Retrieval keeps
a copy (`user_blocks` in `chats.db`, `retrieval/user_blocks.py`).

**What a blocked user gets.** Every request with the identity of a blocked
user, on any route, is answered with **403**, in this form and without `detail`:

```json
{"error": {"code": "user_blocked", "message": "Your access has been blocked by an admin."}}
```

The same answer comes when the block arrives while the request is under way
and it would start a turn, a Deep Research job or an approved action. When
the copy cannot be read, requests with an identity get **503** with the code
`block_state_unknown`. Requests without a user are not affected.

**What a block stops.**

| Work | What happens |
|---|---|
| Running answers, watched or in the background | end at once. The question and the text so far are saved, and end with `_(stream interrupted: access blocked)_` |
| Deep Research, running or queued | status `cancelled` |
| Raw `/v1` answers | end |
| OCR of an upload | stops after the pages it is reading. `reread_scans.py` goes on from there |
| An approved action whose handler has started | finishes and is recorded. No turn follows; the model hears of it with the user's next message after an unblock |
| An approved action that has not started | does not run, status `failed` |
| Cluster jobs | go on. New ones are refused, an admin can cancel them (§4.27a) |

Nothing is deleted, and an unblock restarts nothing.

**Internal routes for the gateway.** Not under `/api`, so no user reaches
them through the gateway. They need `X-Munin-Gateway-Token` when
`MUNIN_GATEWAY_TOKEN` is set (else 401), and answer 404 to a request that
carries an identity header (§2).

- `GET /internal/user-blocks` -> `{"blocked": ["u12"]}`, or 503
  `block_state_unknown`. A block that is in force but could not be stored is
  left out, so that the gateway sends it again.
- `PUT /internal/user-blocks/{key}` with `{"blocked": true}` or
  `{"blocked": false}` -> 200 `{"user_key": "u12", "blocked": true,
  "stopped": {"turns": 1, "tasks": 1}}`. For an API key that is still stored under
  an address, the gateway also sends the address. `stopped` counts the stop signals given
  and is there for a block only. The answer does not wait for the work to
  end. Can be repeated. Keys are stored in lower case. 400 `invalid_request`
  for anything else.

### 4.29 Embedded mode: a host signs its users in (gateway, ADR 0016)

`frontend/gateway/host_login.py`, only with `MUNIN_EMBEDDED=1`; otherwise none of this exists
and `/host/*` is 404. How to build a host, with examples:
[EMBEDDING.md](../../docs/EMBEDDING.md).

**A user's request** carries `X-Munin-Host-Token` and `X-Munin-Host-User` (the host's id). The
gateway drops every other `X-Munin-*` header and `Authorization`, looks the id up in its
directory and sets the headers of §2 itself. The user key is `h-<id>`, a group is `hg-<id>`.
The first check that fails decides:

| Check | Answer |
|---|---|
| a control character in the path | 400 `invalid_path` |
| an API key, or `/api/keys`, `/api/munin-code/*`, `/munin-code/*`, `/api/admin/api-access*` | 403 `not_in_embedded_mode` |
| the secret is missing or wrong | 401 `host_required` |
| not GET, HEAD or OPTIONS, and `Origin` is not in `MUNIN_HOST_ORIGIN` | 403 `wrong_origin` |
| the id is missing, sent twice or malformed | 400 `invalid_request` |
| the id is not registered | 403 `unknown_user` |
| the user is blocked | 403 `user_blocked` |

503 `directory_unavailable` when the directory cannot be read. Without the secret only
`/health` and `/api/system` answer (GET, HEAD, OPTIONS).

**The directory**, for the host's server: 401 without `X-Munin-Host-Token`, and 404 as soon as any
other `X-Munin-*` header is there. Ids match `[a-z0-9][a-z0-9._-]{0,63}`.

- `PUT /host/users/{id}` with `{"name", "email"?, "admin"?, "groups"?: [{"id", "name"}]}`
  replaces the whole entry and answers it: `{"id", "user_key", "name", "email", "admin",
  "groups", "blocked", "created_at", "updated_at"}`. 400 `invalid_request` says what is wrong,
  also for an unknown field.
- `GET /host/users/{id}`: the same, or 404 `unknown_user`.
- `PUT /host/users/{id}/block` with `{"reason"?}` or without a body, and `DELETE` of the same:
  the answer of "Blocking a user" (§4.26), with `"by": "host"`. The id need not be registered.
  The host and Munin's admins change one state; the last change wins.

**Who somebody is**, for retrieval (`AUTH_CHECK_ROLE_URL`): `GET /host/check-role?email=<user
key or address>` with `Authorization: Bearer <KB_GATE_TOKEN>` answers as munin-auth's
`/admin/check-role`, 404 for nobody and for an address that two users have. 401 without that
token, also with the host's secret; 404 with any `X-Munin-*` header.

**Papers**: `GET /paper/{doi}/pdf`, `/paper/{doi}/pdf/exists` and `/paper/{doi}/enriched` pass
through the gateway in this mode, with the path as it was sent. Otherwise Caddy does that.

**Who am I**: `GET /auth/me`, for the signed-in user, as munin-auth answers it:

```json
{"email": "ada@example.org", "login_email": "ada@example.org", "user": "h-p-1001",
 "name": "Ada Example", "full_name": "Ada Example", "nickname": "", "avatar": ""}
```

`email` and `login_email` are `""` for somebody without an address. Nothing of it can be changed
here: other methods, and every other `/auth/...` address, answer 404.

**The users, for Munin's admins**: `GET /api/admin/host-users` lists everybody the host has
registered, by name. 403 `forbidden` for others.

- `q` searches name, address, key and groups. `limit` (from 1; all without it) and `offset`
  take a part. 400 `invalid_request` when one is not a number.
- `{"users": [{"key": "h-p-1001", "name", "email": "..." | null, "groups": ["Office"], "admin",
  "blocked", "created_at", "updated_at"}], "total": 3}`. `groups` holds names, `total` counts what
  `q` found.
- To block one: `PUT /api/admin/user-blocks/{key}` (§4.26). Nothing else can be changed here.

**The page** (`frontend/gateway/host_page.py`). `GET` and `HEAD` only:

- `/`, `/demo`, `/c...`, `/knowledge...`, `/compute...` and `/jobs...` answer `index.html`, with the
  path of `MUNIN_PUBLIC_URL` written into it. They need a registered, unblocked user. A refusal is
  a sentence in HTML when the request accepts `text/html`. 503 `page_not_ready` until
  `webui-build` has built the page.
- `/assets/`, `/shared/`, `/vad/`, `/icons/` and `/demo/` are files and need only the secret. A
  missing one is 404.
- The page and its files carry the policy of `frontend/caddy/chat-csp.caddy`, with
  `frame-ancestors 'self' <MUNIN_HOST_ORIGIN>`. Everything else carries
  `Content-Security-Policy: sandbox; default-src 'none'`. `X-Content-Type-Options: nosniff` is on
  every answer.

---

## 5. SSE event catalogue for `/api/chat/completions`

All events follow the SSE framing:

```
event: <name>
data: <minified json>

```

| Event | Payload | Emitted when |
|---|---|---|
| `conversation` | `{"id": "...", "title": "..." \| null, "is_new": true \| false, "ephemeral": true \| false, "stream_id": "..."}` | At stream start (right after `routing`); again after auto-title for new conversations. `ephemeral: true` means the id has the `ephemeral-` prefix and was never persisted; the auto-title follow-up event is skipped. `stream_id` (P1 #10) is the server-assigned id for this SSE stream; the frontend persists it (localStorage since background turns, so the pointer survives a closed tab) along with the latest `Last-Event-ID`, and latches it in-memory so Stop can hit §4.8b. Resume via the `/resume` endpoint |
| `routing` | `{"profile": "chat"\|"research"\|"code", "pin": "chat"\|..., "method": "rule"\|"knn"\|"fallback"\|"pin", "confidence": 0.0}` | **A3** (persona→router migration). Fires once as the first event of the stream (before `conversation` and before the first model call). `profile` is the per-turn routed profile (drives the layered system prompt, sampling, and tools); `pin` is the pinned profile id, or `null` when the turn is auto-routed (`munin`). `method` is how the profile was decided (`rule`=slash command, `knn`=example-set match, `fallback`=pin/chat default, `pin`=router disabled). When `ROUTER_ENABLED` is false, `profile == pin` and `method == "pin"`. Replaces the retired `persona_changed`/`delegated` events (the delegation machinery is removed at A4). |
| `thinking` | `{"content": "partial reasoning text"}` | Multiple. Accumulate client-side. Sourced from vLLM `delta.reasoning_content` (qwen3 reasoning parser) |
| `tool_call` | `{"id": "tc-1", "name": "paper_search", "arguments": {...}}` | Once per finalized tool call the main model asks for. Emitted after the vLLM delta for that turn finishes, not mid-arguments |
| `tool_result` | `{"id": "tc-1", "name": "paper_search", "result": {...}, "duration_ms": 800}` | After the tool actually finishes. Matches `tool_call.id` |
| `artifact_created` | `{"id": "art_...", "source": "model_written" \| "sandbox_generated", "title": "...", "content_type": "...", "version": 1, "conversation_id": "...", "tool_call_id": "...", "language": "...", "filename": "...", "size_bytes": N, "external_url": "/api/artifacts/{cid}/{sandbox_aid}"}` | §22. Fired after both `create_artifact` (model-written) and `run_python` (sandbox-generated) produce a new artifact. Frontend routes by the `source` discriminator: model-written → side-panel entry with version picker and editable content; sandbox-generated → download chip or inline image using `external_url`. The `language` field is only present for model-written rows; `filename`, `size_bytes`, and `external_url` are only present for sandbox-generated rows |
| `artifact_updated` | `{"id": "art_...", "source": "...", "title": "...", "version": N, "change_summary": "...", "created_by": "assistant" \| "user", "conversation_id": "...", "tool_call_id": "...", "applied_hunks": N \| null, "edits_applied": N \| null, "lines_added": N, "lines_removed": N, "base_version": N}` | §22. After a successful `update_artifact` tool call (or a user PATCH reflected back on the next streaming turn). Bumps the side panel's version picker and refreshes content. Only fires for model-written artifacts - sandbox-generated rows are read-only |
| ~~`artifact`~~ | ~~*deprecated, removed in §22 Stage C*~~ | ~~The old standalone sandbox-artifact event has been removed. Consume `artifact_created` with `source: "sandbox_generated"` instead.~~ |
| `clarification` | `{"tool_call_id": "tc-1", "conversation_id": "...", "what_i_understood": "...", "questions": [{"id": "q1", "text": "...", "options": ["a","b","c"], "allow_custom": true}, ...]}` | §14. Fires exactly once per turn when the model calls `ask_clarification` on an ambiguous request. The turn is short-circuited: no `tool_result`, no wrap-up synthesis, no other tool calls from the same turn run, and `done` follows immediately with `finish_reason: "clarification"`. Frontend renders an inline card with 1-5 multiple-choice questions (2-6 options each, plus optional free-text field when `allow_custom: true`). The user's answers should be posted as a normal follow-up user message on the next `/api/chat/completions` request - no special-case API |
| `action_pending` | `{"actions": [Action]}` | §4.11i. The turn ended because the user has to approve these actions. Sent once, after the reply is saved and before `done` |
| `token` | `{"content": "partial response text"}` | Many. Accumulate into the visible answer. Sourced from vLLM `delta.content` |
| `done` | `{"usage": {"prompt_tokens": N, "completion_tokens": N, "total_tokens": N}, "usage_by_purpose": {"main_turn": {...}, "wrap_up": {...}, ...}, "model": "sage-a1.5", "models": {"sage-a1.5": 3}, "finish_reason": "stop", "terminal_reason": "done", "message_ids": {"user": "...", "assistant": "..."}}` | Always the last event on success. `message_ids` are the saved ids of this turn's user message and reply (empty on ephemeral chats), so the client can name them in a later `replace_from` without reloading the conversation; the clarification `done` carries them too. `usage` is the **aggregate across every vLLM call this turn**, not just the last one - the gateway records `total_tokens` from here for quota. `usage_by_purpose` is the same numbers broken down by call site for debugging: `main_turn`, `wrap_up`, `forced_clarification`, `forced_required`, `summary`, `title`. Purposes with zero calls are omitted. An entry has `cached_tokens` (prompt tokens from the server's prefix cache) and `cached_of` (the prompt tokens of the calls that reported it) only when the server reported it; without them the figure is unknown. `model` is the model that answered most of the turn's LLM calls, from the responses' own `model` field (the Claude model when the hosted fallback served it); `models` counts calls per model. The gateway stores `model` in `usage_log` for the publication-usage summary. `terminal_reason` ∈ `done` / `max_turns` / `awaiting_approval` (with `finish_reason: "action_approval"`, §4.11i) / `stream_error` / `cancelled` - distinct from `finish_reason` (which is `stop` even after the turn-budget wrap-up). The frontend uses `terminal_reason == "max_turns"` to render a **Continue** affordance so the user can resume a task that hit its (auto-extended) tool-use budget without retyping "keep going" |
| `retrying` | `{"attempt": N, "max_attempts": M, "delay_s": 1.0, "reason": "vllm 503"}` | A vLLM call hit a transient error (5xx / 429 / connection drop / pre-first-byte stream drop) and is about to retry. Fires before the backoff sleep. `attempt` is 1-indexed. `reason` is a short tag (e.g. `vllm 503`, `vllm ConnectError`). Multiple may fire per turn. Frontend should render a transient "reconnecting" indicator and reset it once any other event resumes |
| `reconnecting` | `{"attempt": N, "max_attempts": M, "delay_s": 1.0}` | **Synthetic, client-side only** (P1 #10). Not emitted by the server - the frontend's SSE consumer dispatches it when an SSE connection drops and a `GET /api/chat/completions/resume` is being attempted with `Last-Event-ID`. Renders the same "reconnecting" indicator as `retrying`; cleared on the first real event from the resumed connection |
| `stream_gone` | `{"reason": "..."}` (fields optional) | **Synthetic, client-side only** (background turns). Dispatched by `resumeChat` when a resume GET returns `410 Gone`. Because the turn's outcome - completed answer or save-always partial - is already persisted, the store reacts by **reloading the conversation transcript**, not by showing an error banner. The mid-stream reconnect loop in `streamChat` deliberately does NOT use this: there the user is watching a live bubble die, and an error banner is the honest signal |
| `memory_proposed` | `{"id": "uuid", "key": "user_role", "value": "postdoc in Smith Lab", "reason": "stable identity fact"}` | **P2 #25**. Auto-extracted memory candidate from a post-turn classifier hook. Fires zero or more times per turn, typically AFTER `done` (the `stop` hook runs in the finally block). Only fires when `terminal_reason ∈ {done, max_turns}` - never on cancelled/error paths. Capped at 3 per turn and 10 pending per user (FIFO). Frontend renders an inline accept/reject pill below the assistant bubble; user action posts to `/api/memories/proposed/{id}/{accept,reject}`. Skips the persistent store ContextVar lookup is unavailable (ephemeral chats are silently skipped) |
| `plan_updated` | `{"conversation_id": "...", "items": [...], "requires_approval": bool, "approved_at": str\|null, "approval_mode": "each"\|"auto", "created_at": "...", "updated_at": "..."}` | **P2 #24 Phase 1**. Fires after every successful `set_plan` or `update_plan_item` MCP tool dispatch. Frontend renders an inline `PlanCard` checkbox list above the assistant bubble whose turn last touched the plan. State persists across reloads via `Message.plan_snapshot` (also returned in `GET /api/chats/{id}` under the `plan` key). |
| `plan_approval_required` | `{"tool": "...", "arguments": {...}, "plan": {...}}` | **P2 #24 Phase 2**. Fires from the `preToolUse` gate hook when a gated tool dispatch short-circuits because the in-flight plan is unapproved. The dispatch returns a synthetic `{"status": "awaiting_user_approval", ...}` result; the model sees this, generates a "waiting for approval" message, and the turn ends with `done`. Frontend renders Approve / Approve-all / Edit / Reject buttons on the inline `PlanCard`; the user's choice posts to `/api/chats/{cid}/plan/{approve\|reject}` or `PATCH /api/chats/{cid}/plan`, then the frontend sends a synthetic `"I've approved the plan, please continue."` user message so the model resumes. |
| `compact_boundary` | `{"summary_through_index": N, "dropped_messages": K, "summary": "...", "is_fresh": true \| false}` | **P2 #22**. Fires at most once per turn, immediately after the initial assembly step in `assemble_context` (before any `thinking`/`token` event), when the model's view of the conversation has been compressed to fit the context budget. `is_fresh: true` means the summary was generated this turn (blocking vLLM call ~1-3s); `is_fresh: false` means a prior turn's opportunistic prefetch had already populated it (no cost this turn). Frontend renders a thin "earlier N messages summarised" divider above the assistant bubble with the full summary text revealed on click. The backend schedules a fire-and-forget background task at end-of-turn that pre-summarises whenever history exceeds 70% of the budget, so subsequent turns generally land in the `is_fresh: false` path |
| `error` | `{"message": "Human-readable error", "reason"?: "llm_unavailable" \| "llm_busy" \| "llm_error" \| "context_full" \| "own_model_only" \| "own_model_unavailable"}` | On failure. Stream terminates after this. A failed model call carries a plain message and a `reason`; the upstream body is only logged |

Ordering for a normal chat with one tool call:

```
routing → conversation → thinking* → tool_call → tool_result
             → thinking* → token* → done
```

The agent tools (`search`, `source`, `compute`) run their inner loops
server-side and report through the same single `tool_call` /
`tool_result` pair. The `agent_*` events (`agent_start`,
`agent_thinking`, `agent_tool_call`, `agent_tool_result`, `agent_done`)
that the retired `invoke_agent` tool emitted are no longer sent.

## 6. Persona context injection

Every chat completion assembles its system prompt in layers
(`chat_service`, `build_system_prompt` and `compose_system_prompt` in
`personas.py`). The persona text is layered by the router: each profile
prompt splits at its `=== END OUTPUT STYLE ===` and `=== TASK PLANNING ===`
markers, and the turn uses `prefix(pin) + fragment(routed) + suffix(pin)`,
i.e. the pinned (or base, when auto-routed) profile's voice and rules
around the routed profile's task guidance. When pin and routed profile
are the same this is just that profile's full prompt: `core_prompt.txt`
with the profile's `params.domain` in it, or its `params.system` when the
file carries a complete one. Around it,
top to bottom:

```
{project context}        (conversation filed in a project, §21)
{active artifacts}       (persistent chats with a conversation)
{plan}                   (persistent chats with a conversation)
{user memory}            (persistent chats)
{user profile}           (persistent chats, §4.13)
{layered persona prompt}
{current date}
{capabilities}           (persistent chats)
{active #tag scope}      (when the request carries tags)
```

Ephemeral chats skip the profile, memory, artifact, plan, project and
capabilities blocks. Frontend does not need to touch this.

## 7. Context budgeting & summarization

- Budget: `MAX_CONTEXT = 60000` (env `VLLM_MAX_CONTEXT`) and
  `GENERATION_RESERVE`, which defaults to the real per-turn output cap
  `VLLM_MAX_OUTPUT_TOKENS` = 16384 (env `VLLM_GENERATION_RESERVE`
  overrides it). Tokens are counted with the real Qwen3 tokenizer (its
  `tokenizer.json` is mounted into the retrieval container); if that
  file is unreachable the count falls back to a ~4-chars/token
  heuristic, which undercounts code / LaTeX / JSON.
- If `system_prompt + summary + history + new_message` fits, sent as-is.
- If not: keep the newest messages that fit in half the history budget,
  summarize everything older via a non-streaming vLLM call, persist the
  summary + `summary_through_index` to the `conversations` row, rebuild.
- Fallback: if vLLM is unreachable mid-summarization, hard-truncate the
  history and proceed. No 500 to the user.

Frontend implication: **the `summary` field on a conversation row will
start populated after long chats.** Don't render it as part of the message
list, treat it as background metadata.

## 8. Auto-title generation

On a brand-new conversation, after the first assistant response completes:

- If the first user message is ≤ 60 chars → use it verbatim as the title.
- Otherwise → non-streaming vLLM call with a title-generation prompt. Falls
  back to a 60-char truncation if vLLM fails.

Result is persisted via `PATCH`, and a **second `conversation` SSE event**
with the new title is pushed into the same stream. The frontend should
update the title in place without creating a new tab or reloading.

## 9. MCP tool registry

`retrieval/mcp/schemas.py` is the **authoritative registry**: `MCP_TOOLS`
holds every tool the main model can call (name, description,
`inputSchema`, concurrency flag) and `CORE_TOOLS` the always-visible
subset. This section describes the shape of the set rather than copying
it; read `MCP_TOOLS` for the current list and arguments.

**Primary surface: the agent tools.** Most work goes through three
agent-style tools, each running its own multi-step loop and returning
a grounded result:

- `source`: read one or more documents and answer from their full text
  (`mode` is `summary`, `qa`, `findings`, `extract` or `compare`), or show the text of an
  uploaded one in parts (`text`, with `start` or `page` in the ref). It supersedes the retired
  `read_paper` and `compare_papers` tools.
- `search`: find and rank evidence across three tiers in one call (the
  local corpus, open-access papers via Semantic Scholar, the web), each
  hit tagged with its `source_type`.
- `compute`: turn a natural-language spec into code, run it in the
  network-off sandbox and return a reproducible bundle.

**The rest, by category** (deferred unless listed in `CORE_TOOLS`):

| Category | Examples |
|---|---|
| Papers and citation graph | `paper_search` (local corpus, active paper encoder, BGE-large by default), `semantic_scholar_search`, `paper_lookup`, `get_citations` / `get_references` (Neo4j), `s2_get_citations` / `s2_get_references`, `get_author_papers`, `get_paper_pdf`, `check_papers_availability`, `browse_tag_papers`, `export_citations` |
| Web | `web_search` (Brave Search API first when `BRAVE_API_KEY` is set, SearXNG multi-query fan-out as supplement), `web_fetch` |
| User documents and attachments | `search_user_docs` (auto-filters by `X-Munin-Email` via contextvar, never pass a user id; `mode` is `passages`, `files` for which documents, or `exact` for every place of a phrase; hits carry `document_id`, `start` and, where known, `page`, `sheet`, `heading`), `list_documents`, `view_attachment`, `transcribe_equation` |
| Artifacts | `create_artifact`, `read_artifact`, `update_artifact`, `list_artifacts`, `save_artifact_to_documents` |
| Memory, projects, history | `recall`, `list_projects`, `get_current_project`, `search_past_conversations` |
| Code and sandbox | `run_python`, `edit_python`, `sandbox_reset`, `compile_latex`, `calculate` |
| Control flow and planning | `ask_clarification`, `tool_search`, `set_plan`, `update_plan_item` |
| Helpers | `llm_summarize`, `faq` (admin-curated answers about the Munin UI) |

**Retired tools (2026-10).** `invoke_agent` (with its `config/agents.yml`
registry), the one-shot `deep_research` composite tool, and the
`remember` / `forget` memory tools are gone from `MCP_TOOLS`. The
long-running Deep Research agent behind `/api/research/*` (§4.23) is
unaffected; it is started from the composer toggle, not by a tool call.
Facts enter user memory only through an accepted proposal (§4.11b).
Persisted conversations can still carry these names in `tool_calls`.

**Deferred tool schema (P1 #7).** The `tools` array sent to vLLM does
**not** carry every registered tool. It carries the core set, exactly
`CORE_TOOLS` in `mcp/schemas.py`:

```
source, search, compute, web_search, run_python, create_artifact,
calculate, ask_clarification, tool_search, set_plan, update_plan_item
```

plus the routed profile's `params.resident_tools` (a soft per-profile
bias, e.g. citation tools on `research`, `edit_python` and
`compile_latex` on `code`) and whatever `tool_search` has unlocked in
this request. (`paper_search` was removed from the core set on
2026-08-27 and is reached through `tool_search` or `search`.) Every
other tool is hidden until the model calls `tool_search` with a
natural-language query; the executor returns the matching tools'
schemas (top 10 by relevance, across all registered tools) and unlocks
them into the schema for the rest of that request. This keeps prefill
lighter and well clear of the hang cliff. Deferral only governs schema
*visibility*: every profile can call every tool, and nothing is
rejected at dispatch for being outside a profile. Unlocked tools reset
per request. Frontend implication: none, `tool_search` appears as an
ordinary `tool_call` / `tool_result` pair.

The executor validates every tool call's `arguments` against the tool's
`inputSchema` before dispatch (`mcp/executor.py`). Schema mismatches
(wrong type, missing required field, value out of enum) short-circuit
with a `tool_result` whose `result` is `{"error": "invalid arguments for
<tool> at <pointer>: <message>"}`. The frontend doesn't need to render
these differently - they appear as normal tool_result events and the
model self-corrects on its next turn. Permissive on extra unknown keys.

Concurrency policy: tools that declare `is_concurrency_safe: False` in
`mcp/schemas.py` (the artifact / sandbox mutators -
`create_artifact`, `update_artifact`, `save_artifact_to_documents`,
`edit_python`, `run_python`, `sandbox_reset`, `compile_latex`)
run **serially in declared order** when the model emits multiple of
them in one turn. Every other tool fans out via `asyncio.gather`. The
two groups run concurrently with each other since safe tools by
definition don't share mutable state with anything. Frontend
implication: `tool_result` events for unsafe tools arrive in the same
order they appeared in the matching `tool_call` events; the existing
match-by-id rendering keeps working unchanged.

## 10. Known gotchas for frontend devs

1. **`services.embedding: "unavailable"` is normal on a cold start.** It
   flips to `"ok"` after the first retrieval or upload that loads the model.
   Don't show a red dot, show "warming up" or hide the field.
2. **Two `conversation` events per new chat.** The first carries
   `is_new: true` and a null title; the second lands after auto-title.
   Accumulator model: match on `id`, replace the title field, don't clear.
3. **Tool calls use the OpenAI tool_call ID format** (`"tc-1"`).
   Match `tool_result.id` against `tool_call.id` to pair them.
4. **Agent tools are single entries.** `search`, `source` and `compute`
   run their inner loops server-side, so no nested events arrive between
   their `tool_call` and `tool_result`. The `agent_*` events of the
   retired `invoke_agent` tool are no longer sent.
5. **Thinking text can be huge.** Qwen3 reasoning traces can exceed the
   visible answer. Collapse by default, show a "Reasoning" toggle.
6. **Document upload returns synchronously.** There's no `"processing"`
   status from the backend today, either `"embedded"` or `"stored"`.
   If you see `"processing"` in the frontend code, that's a leftover from
   an early frontend draft; the backend never emits it.
7. **`persona` filter on `/api/chats` is exact-match** on the id. Passing
   `persona=Chat` won't find conversations created with `persona: "chat"`.
8. **FTS search is not fuzzy.** `polymer` matches; `polym` doesn't. Use
   FTS5 prefix syntax (`polym*`) if you want prefix matching.
9. **Rate limits / quotas are on the VPS gateway** (§4.26), not this service.
   `/api/chat/completions` will happily stream until vLLM runs out of
   capacity or the tunnel drops.
10. **The model emits bare URLs sometimes, your renderer must auto-link
    them.** Tool results from `paper_search` and `semantic_scholar_search`
    contain a `download_url` field for papers in the local corpus, and
    persona prompts instruct the model to render them as `[Download PDF](url)`.
    Qwen3 frequently ignores that instruction and emits `**Download URL:**
    https://...` instead. Bare URLs are valid markdown content; making
    them clickable is the renderer's job. Enable a markdown auto-linkify
    plugin (e.g. `remark-gfm` for `react-markdown`) so both `[text](url)`
    AND bare URLs become clickable. See
    `backend/docs/archive/FRONTEND-TASKS.md` for the original handoff. Don't try to fix this on the backend, three rounds
    of prompt strengthening did not move the needle.

## 11. Quick curl recipes

```bash
# Health + status
curl -s http://127.0.0.1:8080/api/status | python3 -m json.tool

# List personas
curl -s http://127.0.0.1:8080/api/personas | python3 -m json.tool

# Send a chat message (streaming)
curl -N -H "X-Munin-Email: you@example.org" \
    -H "Content-Type: application/json" \
    -d '{"persona":"munin","messages":[{"role":"user","content":"hi"}]}' \
    http://127.0.0.1:8080/api/chat/completions

# Upload a document
curl -H "X-Munin-Email: you@example.org" \
    -F "file=@/path/to/paper.pdf" \
    http://127.0.0.1:8080/api/documents/upload

# List + delete
curl -s -H "X-Munin-Email: you@example.org" http://127.0.0.1:8080/api/documents
curl -X DELETE -H "X-Munin-Email: you@example.org" \
    http://127.0.0.1:8080/api/documents/doc_abc123
```

For an end-to-end sanity run, see `backend/scripts/smoke-test.sh`: about
16 checks over `/health`, `/api/status`, `/api/personas`, a streamed chat,
the `/api/chats` CRUD routes and document upload/list/delete. When
`MUNIN_GATEWAY_TOKEN` is set, add `-H "X-Munin-Gateway-Token: ..."` to
these curls (§2).

## 12. Prometheus `/metrics`

The retrieval service exposes a Prometheus scrape endpoint at
`/metrics` on the same port as the rest of the API (8080). Caddy only
proxies `/api/*` and `/paper/*` externally, so this endpoint is
naturally cluster-internal. Add a scrape job pointing directly at the
hugin-side service if you want to ingest it.

Metric names follow the `munin_<subsystem>_<noun>` convention; counters
end in `_total`, histograms end in `_seconds`. The default
`prometheus_client` process / GC / FD metrics are also exported.

| Metric | Type | Labels | What it counts |
|---|---|---|---|
| `munin_vllm_request_total` | Counter | `purpose`, `outcome` | Every vLLM HTTP call. `outcome` is one of `success` / `transient_retry` (per retry attempt) / `transport_error` (exhausted) / `permanent` (non-retryable status). `purpose` is the call site: `chat_turn`, `chat_wrap_up`, `forced_clarification`, `forced_required`, `summary`, `title`. |
| `munin_vllm_request_duration_seconds` | Histogram | `purpose` | Wall time of a successful call only (retries excluded). Streaming purposes record time-to-first-byte. |
| `munin_vllm_tokens_total` | Counter | `purpose`, `kind` | Token counts mirrored from `record_usage`. `kind` is `prompt` or `completion`. |
| `munin_prompt_cache_tokens_total` | Counter | `call`, `model`, `state` | Prompt tokens by what the server's prefix cache did with them. `call`: `first`, `later` or `wrap_up` of a chat turn, `other` (helpers, agents), `api` (`/v1`). `state`: `cached`, `uncached`, or `unknown` when the server did not say (vLLM needs `--enable-prompt-tokens-details`). |
| `munin_mcp_tool_total` | Counter | `name`, `outcome` | Every `execute_mcp_tool` dispatch. `outcome` is `success` / `error` / `validation_error` / `unknown_tool` / `timeout`, and for external tools `held` (waits for approval) / `refused`. |
| `munin_actions_total` | Counter | `tool`, `event` | Actions of external tools (§4.11i). `event` is `proposed` / `refused` / `approved` or the final status. |
| `munin_mcp_tool_duration_seconds` | Histogram | `name` | Wall time of a single tool dispatch (success and failure both observed). |
| `munin_chat_turns_total` | Counter | `persona`, `terminal_reason` | One increment per call to `stream_chat_completion`, regardless of success. `terminal_reason` is one of `done` / `max_turns` / `awaiting_approval` / `stream_error` / `cancelled` / `error`. |
| `munin_phantom_url_total` | Counter | `kind` | Phantom-URL audit hits in assistant content. `kind` is `artifact` or `paper`. |
| `munin_claimed_action_total` | Counter | `cls`, `outcome` | Replies claiming an action no tool call in the turn performed (`claim_audit.py`). `cls` is `artifact` (side-panel document said to be updated) or `read` (full read or check against data); `outcome` is `retry` (forced tool-required retry, artifact only) or `annotated` (a `[backend note]` was appended to the saved reply). |
| `munin_citation_claims_total` | Counter | `outcome` | Author attributions in assistant answers, from the post-turn citation audit. `outcome` is `grounded` (a tool result from the same turn supports it) or `ungrounded`. |

The helpers in `retrieval/metrics.py` are the single import surface for
call sites; if you add a new vLLM call site, pass a fresh `purpose` tag
through `vllm_post_json` / `vllm_post_stream` so the metric labels stay
useful.
