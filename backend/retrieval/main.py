#!/usr/bin/env python3
"""
==============================================================================
MUNIN RETRIEVAL SERVICE
==============================================================================
FastAPI service for RAG (Retrieval-Augmented Generation).
Queries multiple knowledge bases and returns ranked results.

Knowledge Bases:
    - papers: Scientific papers (Qdrant + SPECTER)
    - notion: Notion workspace (Qdrant + BGE-base)
    - web: Live web search (SearXNG)
    - graph: Citation graph (Neo4j)

Endpoints:
    # Core Retrieval
    GET  /health                    - Health check
    POST /retrieve                  - Retrieve from selected sources
    GET  /sources                   - List available sources

    # Citation Graph
    GET  /citations/{doi}           - Get papers that cite a paper
    GET  /references/{doi}          - Get papers cited by a paper
    GET  /author/{name}/papers      - Get papers by an author
    GET  /co-authors/{author_id}    - Get co-author network
    GET  /graph/stats               - Get citation graph statistics

    # Paper PDF Downloads
    GET  /paper/{doi}/pdf           - Download paper PDF
    GET  /paper/{doi}/pdf/exists    - Check if PDF exists

    # Hybrid Search (Vector + Graph)
    POST /search/hybrid             - Hybrid search with citation re-ranking
    POST /search/similar-by-authors - Find papers by same authors
    GET  /paper/{doi}/enriched      - Get paper with citation metadata

Usage:
    uvicorn main:app --host 0.0.0.0 --port 8080

Environment Variables:
    QDRANT_HOST, QDRANT_PORT      - Qdrant connection
    NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD - Neo4j connection
    SEARXNG_URL                   - SearXNG URL
    SPECTER_MODEL_PATH            - Path to SPECTER model
    BGE_MODEL_PATH                - Path to BGE model
==============================================================================
"""

import asyncio
import contextlib
import hashlib
import json
import os
import re
import time
import uuid
from datetime import datetime
from typing import Any, Optional

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from sse_starlette.sse import EventSourceResponse

# Import from local modules
from database import (
    QDRANT_HOST, QDRANT_PORT, NEO4J_URI, SEARXNG_URL,
    PAPERS_PDF_DIR,
    DEEPRESEARCH_QUEUE_DIR, DEEPRESEARCH_JOBS_DIR, SLURM_QUEUE_FILE,
    VLLM_URL, VLLM_MODEL_NAME, LLM_HEADERS,
    reasoning_effort_fields,
    thinking_budget_fields,
    get_qdrant, get_neo4j, get_specter, get_bge,
    is_specter_loaded, is_bge_loaded,
)
import model_facts
import database  # for the runtime-configurable PAPERS_COLLECTION / paper encoder
from corpus_routes import router as corpus_router
from paper_routes import router as paper_router, search_papers
from models import (
    RetrieveRequest, RetrievedDocument, RetrieveResponse,
    DeepResearchStatus,
    SlurmQueueEntry, GpuProcess, GpuInfo, SlurmQueueResponse,
)
from fastapi import UploadFile, File, Form, BackgroundTasks

from mcp.endpoints import router as mcp_router
import chat_store
import personas as persona_module
import chat_service
import packs
import skills
import doc_ocr
import document_access
import document_store
from upload_tracker import UploadTracker
import user_profile_store
import project_store
import artifact_store
from maintenance import read_maintenance
import stream_registry as stream_registry_module
import metrics as metrics_module
import metrics_proxy
from usage_tracker import record_api_usage
from logging_config import configure_logging
import logging

# Wire JSON-formatted logging with request-context ContextVar enrichment.
# Must run at import time so anything below this line (and any module that
# imported `logging` before us) writes through the configured handler.
configure_logging()
logger = logging.getLogger(__name__)

# ==============================================================================
# FastAPI App
# ==============================================================================
app = FastAPI(
    title="Munin Retrieval Service",
    description="RAG retrieval API for multiple knowledge bases",
    version="1.0.0"
)

# A blocked user is refused (user_blocks.py). Added first, so it runs last: after
# the identity was found to come from the gateway.
import user_blocks  # noqa: E402
app.add_middleware(user_blocks.BlockGuard)


@app.exception_handler(user_blocks.AccessBlocked)
async def _access_blocked(_request: Request, _exc: user_blocks.AccessBlocked) -> JSONResponse:
    """Blocked since the request came in."""
    return JSONResponse(user_blocks.error_body(), status_code=403)


# "Only Munin's own model" for one request (own_model.py).
import own_model  # noqa: E402
app.add_middleware(own_model.WishReader)


@app.exception_handler(own_model.Unavailable)
async def _own_model_unavailable(_request: Request, exc: own_model.Unavailable) -> JSONResponse:
    """503 in OpenAI's form, with the time of the return if it is known. OpenAI's clients repeat a
    503 on their own; x-should-retry tells them that it would not help now."""
    error = {"message": str(exc), "type": "service_unavailable", "param": None, "code": own_model.WISH_REASON}
    headers = {"x-should-retry": "false"}
    if own_model.address() and _in_maintenance_window(None):
        back = _next_vllm_start(None)
        error["next_start"] = back.isoformat()
        error["message"] += f" It is switched off for the night and returns at {back.isoformat()}."
        headers["Retry-After"] = str(max(1, int((back - _schedule_now(None)).total_seconds())))
    return JSONResponse(status_code=503, content={"error": error}, headers=headers)


# run_python kernels live in the sandbox container, which shares sandbox-net
# with us; refuse its address so a kernel cannot call this API as any user.
from sandbox_peer_guard import SandboxPeerGuard  # noqa: E402
app.add_middleware(SandboxPeerGuard)

# Forwarded identity must come with the gateway's token when one is configured
# (MUNIN_GATEWAY_TOKEN); see gateway_token_guard.py.
from gateway_token_guard import GatewayTokenGuard  # noqa: E402
from user_key import request_user_key, role_subject  # noqa: E402
import safeguard  # noqa: E402
app.add_middleware(GatewayTokenGuard)

# Include MCP router
app.include_router(mcp_router)

# Deep Research agent: detached-job HTTP surface (start -> poll -> document).
from research_routes import router as research_router  # noqa: E402
app.include_router(research_router)

# Voice mode: speech to text and text to speech via the munin-voice service.
from voice_routes import router as voice_router  # noqa: E402
app.include_router(voice_router)

# Munin Code: the Qwen Code version the cluster gate approved (public).
from munin_code_routes import router as munin_code_router  # noqa: E402
app.include_router(munin_code_router)

# Munin jobs (docs/MUNIN-JOBS-INTERFACES.md): forwarded to the job broker's socket.
from jobs_routes import router as jobs_router  # noqa: E402
app.include_router(jobs_router)

# Sharing documents: collections and their readers (ADR 0014).
from collection_routes import router as collection_router  # noqa: E402
app.include_router(collection_router)

# Proposed actions of external tools: see, approve, reject (ADR 0007).
import action_routes  # noqa: E402
import action_runner  # noqa: E402
import action_store  # noqa: E402
import turn_runner  # noqa: E402
from action_routes import router as action_router  # noqa: E402
app.include_router(action_router)

# The gateway's list of blocked users (ADR 0016). Not under /api, see there.
from user_block_routes import router as user_block_router  # noqa: E402
app.include_router(user_block_router)

# Expose Prometheus /metrics on the same FastAPI app (P1 #12). Caddy
# only proxies /api/* and /paper/* externally, so /metrics is naturally
# cluster-internal — no auth, scraped by a Prometheus running inside
# the cluster network.
metrics_module.mount_metrics(app)


# ==============================================================================
# Search UI (served at root)
# ==============================================================================
@app.get("/")
async def serve_root():
    """Minimal service identifier — handy for `curl` smoke tests.

    The actual user-facing UIs (search, research, chat, etc.) are
    served by Caddy on the VPS from `frontend/static/...`; this
    route exists only so the cluster service has something at `/`
    other than a 404."""
    return {"service": "munin-retrieval", "docs": "/docs", "health": "/health"}


# NOTE: Pydantic models are imported from models.py
# NOTE: Database connections are imported from database.py
# NOTE: MCP endpoints are imported from mcp/endpoints.py


# ==============================================================================
# Retrieval Functions
# ==============================================================================
async def search_notion(query: str, top_k: int = 5) -> list[RetrievedDocument]:
    """Search Notion collection using BGE embeddings."""
    qdrant = get_qdrant()
    embedder = get_bge()

    if not qdrant or not embedder:
        return []

    try:
        # Check if collection exists
        collections = qdrant.get_collections().collections
        if not any(c.name == "notion" for c in collections):
            return []

        # Generate query embedding
        vector = embedder.encode(query).tolist()

        # Search (qdrant-client 1.7+ uses query_points instead of search)
        results = qdrant.query_points(
            collection_name="notion",
            query=vector,
            limit=top_k
        )

        documents = []
        for hit in results.points:
            content = f"**{hit.payload.get('title', 'Untitled Page')}**\n"
            if hit.payload.get('content'):
                content += f"\n{hit.payload['content'][:500]}..."

            documents.append(RetrievedDocument(
                source="notion",
                content=content,
                score=float(hit.score),
                metadata={
                    "title": hit.payload.get("title"),
                    "page_id": hit.payload.get("page_id"),
                    "url": hit.payload.get("url"),
                    "last_edited": hit.payload.get("last_edited")
                }
            ))

        return documents

    except Exception as e:
        logger.exception("Notion search failed")
        return []


async def search_web(query: str, top_k: int = 5) -> list[RetrievedDocument]:
    """Search the web using SearXNG."""
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                f"{SEARXNG_URL}/search",
                params={
                    "q": query,
                    "format": "json",
                    "categories": "general,science",
                    "language": "en"
                }
            )
            response.raise_for_status()
            data = response.json()

        documents = []
        for result in data.get("results", [])[:top_k]:
            content = f"**{result.get('title', 'Untitled')}**\n"
            content += f"URL: {result.get('url', '')}\n"
            if result.get('content'):
                content += f"\n{result['content'][:500]}..."

            # SearXNG doesn't provide relevance scores, so we use position
            score = 1.0 - (len(documents) * 0.1)  # Decreasing score by position

            documents.append(RetrievedDocument(
                source="web",
                content=content,
                score=max(0.5, score),
                metadata={
                    "title": result.get("title"),
                    "url": result.get("url"),
                    "engine": result.get("engine")
                }
            ))

        return documents

    except Exception as e:
        logger.exception("Web search failed")
        return []


# ==============================================================================
# API Endpoints
# ==============================================================================
@app.get("/health")
async def health_check():
    """Health check endpoint."""
    qdrant_ok = get_qdrant() is not None
    neo4j_ok = get_neo4j() is not None

    # Overall status is healthy if at least one database is available
    status = "healthy" if (qdrant_ok or neo4j_ok) else "degraded"

    return {
        "status": status,
        "services": {
            "qdrant": "connected" if qdrant_ok else "disconnected",
            "neo4j": "connected" if neo4j_ok else "disconnected",
            "searxng": SEARXNG_URL,
            "vllm": VLLM_URL,
            "mcp": "available"
        },
        # Says that this version knows the header X-Munin-Own-Model-Only. The
        # gateway sends no request with that wish to a version that does not.
        "own_model_only": True,
    }


# ==============================================================================
# Frontend Status Endpoint (/api/status)
# ==============================================================================
# --- nightly vLLM maintenance window -----------------------------------------
#
# The cluster stops vLLM overnight to free both GPUs (Hugin cron:
# `schedule-vllm.sh stop` at 02:00, `start` at 06:00). Those cron times are
# CLUSTER-LOCAL, but this container runs in UTC, so the schedule has to be
# evaluated in an explicit zone. Reading `hour=6` in container-local time
# meant 06:00 UTC = 08:00 CEST, two hours after vLLM was actually back, and
# wrong by a different amount in winter. `next_start` is shown to users by the
# frontend, so that error was user-visible.
#
# Ground truth from the live gateway log: API requests fail through 03:xx UTC
# and succeed from 04:00 UTC, i.e. 02:00-06:00 Europe/Berlin in summer.
VLLM_SCHEDULE_TZ = os.getenv("VLLM_SCHEDULE_TZ", "Europe/Berlin")
VLLM_START_HOUR = int(os.getenv("VLLM_START_HOUR", "6"))
VLLM_STOP_HOUR = int(os.getenv("VLLM_STOP_HOUR", "2"))
# vLLM down OUTSIDE the window is a crash or a SLURM requeue, which may clear
# in moments. Handing such a client the hours until the next scheduled start
# would park it until tomorrow for a fault that fixes itself.
_VLLM_UNPLANNED_RETRY_S = 60


def _schedule_zone():
    """The zone the cron schedule is written in, or None to fall back to
    container-local time (which is only correct if they happen to match)."""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(VLLM_SCHEDULE_TZ)
    except Exception as exc:
        logger.warning(
            "vLLM schedule timezone %r unavailable (%s); falling back to "
            "container-local time, which may shift the maintenance window",
            VLLM_SCHEDULE_TZ, exc,
        )
        return None


def _schedule_now(now: Optional[datetime] = None) -> datetime:
    """`now` in the schedule's zone. Accepts an aware datetime for tests."""
    zone = _schedule_zone()
    if now is None:
        return datetime.now(zone) if zone else datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    return now.astimezone(zone) if zone else now.astimezone()


def _next_vllm_start(now: Optional[datetime] = None) -> datetime:
    """Next scheduled vLLM start, as a timezone-aware datetime."""
    from datetime import timedelta

    local = _schedule_now(now)
    target = local.replace(
        hour=VLLM_START_HOUR, minute=0, second=0, microsecond=0
    )
    if local >= target:
        target = target + timedelta(days=1)
    return target


def _in_maintenance_window(now: Optional[datetime] = None) -> bool:
    """True while vLLM is deliberately stopped. The window normally wraps
    midnight (stop 02:00, start 06:00 does not, but stop 22:00 / start 06:00
    would), so both orderings are handled."""
    if VLLM_STOP_HOUR == VLLM_START_HOUR:
        return False
    hour = _schedule_now(now).hour
    if VLLM_STOP_HOUR < VLLM_START_HOUR:
        return VLLM_STOP_HOUR <= hour < VLLM_START_HOUR
    return hour >= VLLM_STOP_HOUR or hour < VLLM_START_HOUR


def _vllm_unavailable_response(
    exc: BaseException, now: Optional[datetime] = None
) -> JSONResponse:
    """503 + Retry-After for a vLLM we could not reach.

    This used to be an uncaught `httpx.ConnectError`, which FastAPI turned
    into a 500. Measured on the live gateway: ~105 per night from one API key,
    every night, in a band ending exactly when vLLM comes back. A 500 tells a
    client the service is broken and retrying is pointless; a scheduled
    shutdown is a 503, and `Retry-After` says when to come back.
    """
    if _in_maintenance_window(now):
        nxt = _next_vllm_start(now)
        seconds = int((nxt - _schedule_now(now)).total_seconds())
        retry_after = max(1, seconds)
        message = (
            "The language model is offline for its scheduled nightly "
            f"maintenance window ({VLLM_STOP_HOUR:02d}:00-{VLLM_START_HOUR:02d}:00 "
            f"{VLLM_SCHEDULE_TZ}). It returns at {nxt.isoformat()}."
        )
        next_start: Optional[str] = nxt.isoformat()
    else:
        retry_after = _VLLM_UNPLANNED_RETRY_S
        message = (
            "The language model is temporarily unreachable. This is outside "
            "the nightly maintenance window, so it is an unplanned outage; "
            "retry shortly."
        )
        next_start = None

    logger.warning(
        "vLLM unreachable (%s: %s); returning 503 Retry-After=%s",
        type(exc).__name__, exc, retry_after,
    )
    error: dict = {
        "message": message,
        "type": "service_unavailable",
        "code": "service_unavailable",
    }
    if next_start:
        error["next_start"] = next_start
    return JSONResponse(
        status_code=503,
        content={"error": error},
        headers={"Retry-After": str(retry_after)},
    )


def _next_vllm_start_iso() -> str:
    """
    Next scheduled vLLM start as an ISO 8601 string with timezone offset.
    Consumed by the frontend to tell users when the model returns.
    """
    return _next_vllm_start().isoformat()


async def _probe_http(client: httpx.AsyncClient, url: str) -> str:
    """Return 'ok' if URL returns 2xx, 'error' on non-2xx, 'unavailable' on error."""
    try:
        r = await client.get(url, timeout=3.0)
        return "ok" if 200 <= r.status_code < 300 else "error"
    except Exception:
        return "unavailable"


def llm_fallback_block(models_payload: dict) -> Optional[dict]:
    """The llm-failover proxy's `munin_llm` object, reduced to what the UI and
    API clients need, or None when the endpoint is not that proxy."""
    info = models_payload.get("munin_llm") if isinstance(models_payload, dict) else None
    if not isinstance(info, dict):
        return None
    active = bool(info.get("fallback_active"))
    return {
        "active": active,
        "model": info.get("model") if active else None,
        "since": info.get("since") if active else None,
        # The hosted model that answers while vLLM is down, active or not.
        "standby_model": info.get("secondary_model"),
    }


@app.get("/api/models")
async def api_models():
    """The backbone THIS instance serves, in OpenAI `/v1/models` list shape.

    The VPS gateway proxies its `/v1/models` here so OpenAI-SDK clients
    (Positron, Cursor) see the real served model. Before 2026-09-15 the
    gateway synthesised the entry from a `VLLM_MODEL_NAME` literal of its own
    that no VPS deploy ever set, so a cluster-side backbone change left the
    VPS reporting the old name. Reports the production instance only: a
    secondary (eval) instance answers on its own port and is never routed.

    Fields beyond the OpenAI shape are Munin's, read from the served vLLM
    when it answers and from the container's environment otherwise, so the
    route is truthful even while vLLM is down (`served: false`).
    """
    entry: dict = {
        "id": VLLM_MODEL_NAME, "object": "model", "created": 0, "owned_by": "munin",
        "served": False, "max_model_len": None, "model_path": None,
        "context_window": model_facts.context_window(),
        "thinking_mode": database.LLM_THINKING_MODE,
        "reasoning_effort": database.LLM_REASONING_EFFORT or None,
        "thinking_token_budget": database.LLM_THINKING_BUDGET or None,
    }
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{VLLM_URL}/v1/models", timeout=3.0,
                                 headers=LLM_HEADERS)
        if r.status_code == 200:
            payload = r.json()
            for m in (payload.get("data") or []):
                if m.get("id") == VLLM_MODEL_NAME:
                    entry.update({"served": True, "created": m.get("created", 0),
                                  "max_model_len": m.get("max_model_len"),
                                  "model_path": m.get("root")})
                    break
            live = model_facts.parse_vllm_models(payload, VLLM_MODEL_NAME)
            if live["max_model_len"]:
                entry["context_window"] = live["max_model_len"]
            fallback = llm_fallback_block(payload)
            if fallback is not None:
                # API clients see who is answering while the id stays stable.
                entry["fallback"] = fallback
    except Exception:
        pass
    return {"object": "list", "data": [entry]}


# One /v1/models probe shared by /api/system calls: kept 60 s when it answers,
# 15 s when it does not, so a down vLLM costs at most one short timeout.
_VLLM_PROBE: dict = {"at": 0.0, "ttl": 0.0, "val": None}
_VLLM_PROBE_OK_TTL = 60.0
_VLLM_PROBE_FAIL_TTL = 15.0


async def _vllm_probe() -> dict:
    """{served, fallback, live} from the LLM endpoint's /v1/models; never raises."""
    now = time.monotonic()
    if _VLLM_PROBE["val"] is not None and now - _VLLM_PROBE["at"] < _VLLM_PROBE["ttl"]:
        return _VLLM_PROBE["val"]
    val = {"served": False, "fallback": None, "live": None}
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{VLLM_URL}/v1/models", timeout=2.0,
                                 headers=LLM_HEADERS)
        if r.status_code in (200, 503):
            payload = r.json()
            val["fallback"] = llm_fallback_block(payload)
            live = model_facts.parse_vllm_models(payload, VLLM_MODEL_NAME)
            val["live"] = live
            # Served means vLLM itself serves the model, not the standby
            # answering under its name.
            val["served"] = r.status_code == 200 and live["served_model"] == VLLM_MODEL_NAME
    except Exception:
        pass
    ttl = _VLLM_PROBE_OK_TTL if (val["live"] or {}).get("served_model") else _VLLM_PROBE_FAIL_TTL
    _VLLM_PROBE.update(at=now, ttl=ttl, val=val)
    return val


@app.get("/api/system")
async def api_system():
    """Public facts about what this deployment runs, for the docs and the
    citation helper: the active backbone with its citation fields, the
    embeddings, the hosted fallback, and which backbone served when.

    Read from the active profile and the model history under /app/config
    (model_facts), not from literals, so a `deploy.sh model activate` changes
    what the docs say. The VPS gateway caches this and Caddy renders it into
    the docs pages; it carries no hostnames, ports or secrets.

    backbone.context_window and `serving` describe the running vLLM: its
    /v1/models (cached), then the env the start scripts pin on this
    container, then service-hours.env from schedule-vllm.sh.
    """
    probe = await _vllm_probe()
    served, fallback = probe["served"], probe["fallback"]
    # No fallback block: LLM_BASE_URL is not the llm-failover proxy, or the
    # proxy did not answer, so no hosted model is named.
    standby = (fallback or {}).get("standby_model")
    facts = model_facts.system_facts(served=served, fallback=fallback,
                                     paper_encoder=database.PAPER_ENCODER,
                                     fallback_model=standby, live=probe["live"])
    # Roles mapped to models (slug and model only), stamped by the eval runners.
    import llm_roles
    facts["roles"] = llm_roles.public_roles()
    # What the page shows or leaves out goes by this list.
    facts["packs"] = packs.active()
    return facts


@app.get("/api/status")
async def api_status():
    """
    Aggregated system status for the frontend.

    Shape matches FRONTEND-REFERENCE.md / DESIGN.md:
      {
        "vllm": {"status", "model", "next_start"?},
        "services": {"retrieval", "embedding", "qdrant", "neo4j", "grobid", "searxng"},
        "timestamp": "..."
      }
    """
    vllm_status = "offline"
    vllm_model: Optional[str] = None
    next_start: Optional[str] = None
    llm_fallback: Optional[dict] = None

    qdrant_url = f"http://{QDRANT_HOST}:{QDRANT_PORT}/collections"
    neo4j_http_url = NEO4J_URI.replace("bolt://", "http://").replace(":7687", ":7474")
    grobid_url = "http://grobid:8070/api/isalive"
    searxng_url = SEARXNG_URL.rstrip("/") + "/healthz"

    async with httpx.AsyncClient() as client:
        # vLLM
        try:
            r = await client.get(f"{VLLM_URL}/v1/models", timeout=3.0,
                                 headers=LLM_HEADERS)
            if r.status_code == 200:
                data = r.json()
                vllm_status = "running"
                models = data.get("data") or []
                if models:
                    vllm_model = models[0].get("id")
                llm_fallback = llm_fallback_block(data)
        except Exception:
            vllm_status = "offline"

        if vllm_status == "offline":
            next_start = _next_vllm_start_iso()

        # External services
        qdrant_state, neo4j_state, grobid_state, searxng_state = await asyncio.gather(
            _probe_http(client, qdrant_url),
            _probe_http(client, neo4j_http_url),
            _probe_http(client, grobid_url),
            _probe_http(client, searxng_url),
        )

    # Fallback for searxng if /healthz isn't implemented (older versions)
    if searxng_state == "error":
        async with httpx.AsyncClient() as client:
            searxng_state = await _probe_http(client, SEARXNG_URL)

    embedding_ok = is_bge_loaded() and (
        is_specter_loaded() or not packs.has("paper_encoders")
    )

    services = {
        "retrieval": "ok",
        "embedding": "ok" if embedding_ok else "unavailable",
        "qdrant": qdrant_state,
        "neo4j": neo4j_state,
        "grobid": grobid_state,
        "searxng": searxng_state,
    }

    vllm_block: dict = {"status": vllm_status, "model": vllm_model}
    if next_start is not None:
        vllm_block["next_start"] = next_start

    return {
        "maintenance": read_maintenance(),
        "vllm": vllm_block,
        # Set only when LLM_BASE_URL is the llm-failover proxy. `active` means
        # the local model is down and a hosted Claude model is answering; the
        # UI shows a banner, since messages then leave the cluster.
        "llm_fallback": llm_fallback,
        "services": services,
        # Which paper vector space is actually serving search. Surfaced so a
        # deploy (and any eval run) can assert the encoder/collection pair
        # instead of trusting cluster.env to be right.
        "paper_space": database.paper_space(),
        "document_index": document_access.in_use(),
        "document_ocr": doc_ocr.in_use(),
        "timestamp": datetime.utcnow().isoformat() + "Z",
    }


# ==============================================================================
# Auth Header Helpers (frontend API)
# ==============================================================================
def _require_user_email(request: Request) -> str:
    """
    The authenticated user's storage key (user_key.request_user_key), from the
    headers the VPS gateway sets for browser sessions and API-key `/v1/*`
    requests. Raises 401 if absent. The name predates user keys; the value
    is a key, not necessarily an address.
    """
    key = request_user_key(request.headers)
    if not key:
        raise HTTPException(
            status_code=401,
            detail={"error": {"message": "Missing authentication header"}},
        )
    return key


@app.get("/api/usage/research")
async def api_usage_research(request: Request, since: float, until: float):
    """The caller's Deep Research jobs created in [since, until) (epoch
    seconds) with token totals and the answering model. Deep Research runs
    outside chat turns, so the gateway's usage_log never sees these tokens;
    its publication-usage summary merges this in."""
    user = _require_user_email(request)
    import research_store
    return {"jobs": await research_store.usage_for_user(user, since, until)}


def _error_404(message: str) -> HTTPException:
    return HTTPException(
        status_code=404, detail={"error": {"message": message}}
    )


# ==============================================================================
# Frontend Chat Routes (/api/chats)
# ==============================================================================
@app.get("/api/chats")
async def api_list_chats(
    request: Request,
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
    persona: Optional[str] = None,
    search: Optional[str] = None,
    pinned_only: bool = Query(False),
    project_id: Optional[str] = Query(None),
):
    """
    List the authenticated user's conversations. Pass ``project_id`` as
    a concrete project id to filter to that project's conversations, or
    as ``__unfiled__`` to list only conversations that have no project.
    """
    user_email = _require_user_email(request)
    result = await chat_store.get_conversations(
        user_email=user_email,
        limit=limit,
        offset=offset,
        persona=persona,
        search=search,
        pinned_only=pinned_only,
        project_id=project_id,
    )
    # Background turns: flag conversations with a live in-flight stream
    # so the sidebar can show a "generating" indicator. Derived from the
    # in-process stream registry — no DB state involved.
    generating_ids = (
        stream_registry_module.registry.in_flight_conversation_ids(user_email)
    )
    for conv in result.get("conversations", []):
        conv["generating"] = conv["id"] in generating_ids
    return result


@app.get("/api/chats/{conversation_id}")
async def api_get_chat(conversation_id: str, request: Request):
    """Load a full conversation with all messages. P2 #24 Phase 1:
    embeds the current plan (if any) under a `plan` key so the
    frontend can re-render the inline PlanCard on transcript reload
    without a second HTTP call."""
    user_email = _require_user_email(request)
    # Read before the messages: a turn that starts while they are read must
    # leave actions_poll true, or the client would not look again.
    busy = action_runner.is_busy(user_email, conversation_id)
    conversation = await chat_store.get_conversation(
        conversation_id, user_email
    )
    if conversation is None:
        raise _error_404("Conversation not found")
    import plan_store

    plan = await plan_store.get_plan(conversation_id)
    conversation["plan"] = plan  # None if no plan; same shape as /plan
    # Background turns: surface the registry's newest stream for this
    # conversation (in-flight, or completed within DONE_RETENTION_S).
    # ``done: false`` tells the client to re-attach via the resume
    # endpoint; a 410 on that re-attach means "reload the transcript,
    # the persisted answer is already in it".
    active = stream_registry_module.registry.find_for_conversation(
        conversation_id, user_email
    )
    conversation["active_stream"] = (
        {
            "stream_id": active.stream_id,
            "done": active.done,
            "last_seq": active.last_seq,
        }
        if active is not None
        else None
    )
    actions = action_store.view_list(
        await action_store.sweep(conversation_id, user_email, busy=busy), busy=busy)
    conversation["actions"], conversation["actions_poll"] = actions["actions"], actions["poll"]
    return conversation


@app.patch("/api/chats/{conversation_id}")
async def api_rename_chat(conversation_id: str, request: Request):
    """Rename a conversation."""
    user_email = _require_user_email(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Invalid JSON body"}},
        )
    title = body.get("title") if isinstance(body, dict) else None
    if not isinstance(title, str) or not title.strip():
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "title is required"}},
        )
    updated = await chat_store.update_conversation(
        conversation_id=conversation_id,
        user_email=user_email,
        title=title.strip(),
    )
    if updated is None:
        raise _error_404("Conversation not found")
    return updated


# How long deleting a chat waits for its running turn to stop and save.
DELETE_STOP_WAIT_S = 5.0


async def _stop_live_turn(conversation_id: str, user_email: str) -> None:
    """Cancel a turn still running for a chat that is about to be deleted.

    Without this the turn (often a background one, its client gone) ran on
    and its final save hit a foreign-key error on the deleted conversation
    (2026-11-16, docs/agent-track/CHATDB-LOCK-PLAN.md). Waits briefly so the
    turn's own save lands before the delete removes it; if it is slower,
    its save fails cleanly (write_txn rolls it back).
    """
    stream = stream_registry_module.registry.find_for_conversation(
        conversation_id, user_email)
    if stream is None or stream.done:
        return
    stream.cancel_reason = "conversation deleted"
    stream.cancel_event.set()
    deadline = time.monotonic() + DELETE_STOP_WAIT_S
    while not stream.done and time.monotonic() < deadline:
        await asyncio.sleep(0.1)


@app.delete("/api/chats/{conversation_id}")
async def api_delete_chat(conversation_id: str, request: Request):
    """Delete a conversation and all of its messages."""
    user_email = _require_user_email(request)
    await _stop_live_turn(conversation_id, user_email)
    deleted = await chat_store.delete_conversation(conversation_id, user_email)
    if not deleted:
        raise _error_404("Conversation not found")
    # Best-effort: release the sandbox kernel for this conversation and
    # delete its files and artifacts. A failure only leaves files behind (most
    # chats never call run_python), and the idle reaper stops the kernel.
    try:
        from mcp.tools.sandbox import sandbox_shutdown
        await sandbox_shutdown(conversation_id, purge=True)
    except Exception as e:
        logger.warning("sandbox_shutdown for %s failed: %s", conversation_id, e)
    return {"deleted": True}


@app.post("/api/chats/{conversation_id}/pin")
async def api_pin_chat(conversation_id: str, request: Request):
    """Pin a conversation so it floats to the top of the listing."""
    user_email = _require_user_email(request)
    meta = await chat_store.set_conversation_pinned(
        conversation_id=conversation_id,
        user_email=user_email,
        pinned=True,
    )
    if meta is None:
        raise _error_404("Conversation not found")
    return {"pinned": True, "pinned_at": meta.get("pinned_at")}


@app.delete("/api/chats/{conversation_id}/pin")
async def api_unpin_chat(conversation_id: str, request: Request):
    """Unpin a conversation."""
    user_email = _require_user_email(request)
    meta = await chat_store.set_conversation_pinned(
        conversation_id=conversation_id,
        user_email=user_email,
        pinned=False,
    )
    if meta is None:
        raise _error_404("Conversation not found")
    return {"pinned": False}


# ==============================================================================
# Report chat for review — /api/chats/{cid}/report
# ==============================================================================

REPORTED_DIR = os.environ.get(
    "MUNIN_REPORTED_DIR", "/opt/munin/data/reported"
)


@app.post("/api/chats/{conversation_id}/report")
async def api_report_chat(conversation_id: str, request: Request):
    """
    Flag a conversation for developer review. Serialises the full
    conversation (metadata + all messages with content/thinking/
    tool_calls/rag_context + artifact metadata) to a timestamped JSON
    file under REPORTED_DIR. Reported conversations serve as inputs
    for the test harness — each one can be turned into a regression
    test that replays the user's turns.

    Idempotent: re-reporting the same conversation overwrites the
    previous report file.
    """
    user_email = _require_user_email(request)

    try:
        body = await request.json()
    except Exception:
        body = {}
    reason = (body.get("reason") or "").strip() if isinstance(body, dict) else ""
    if len(reason) > 2000:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "reason must be at most 2000 characters"}},
        )

    conversation = await chat_store.get_conversation(conversation_id, user_email)
    if conversation is None:
        raise _error_404("Conversation not found")

    artifacts = []
    try:
        artifacts = await artifact_store.list_artifacts(
            user_email=user_email,
            conversation_id=conversation_id,
        )
    except Exception as e:
        logger.warning("report: artifact listing failed: %s", e)

    now = datetime.utcnow()
    short_id = conversation_id.split("-")[0] if "-" in conversation_id else conversation_id[:8]
    report_id = f"rpt_{now.strftime('%Y%m%dT%H%M%S')}_{short_id}"

    report = {
        "report_id": report_id,
        "conversation_id": conversation_id,
        "user_email": user_email,
        "persona": conversation.get("persona"),
        "title": conversation.get("title"),
        "reason": reason or None,
        "reported_at": now.isoformat() + "Z",
        "messages": [
            {
                "index": msg.get("index_in_conversation", i),
                "role": msg.get("role"),
                "content": msg.get("content"),
                "thinking": msg.get("thinking"),
                "tool_calls": msg.get("tool_calls"),
                "rag_context": msg.get("rag_context"),
                "attachments": msg.get("attachments"),
                "created_at": msg.get("created_at"),
            }
            for i, msg in enumerate(conversation.get("messages") or [])
        ],
        "artifacts": [
            {
                "id": a.get("id"),
                "title": a.get("title"),
                "content_type": a.get("content_type"),
                "source": a.get("source"),
                "latest_version": a.get("latest_version"),
                "filename": a.get("filename"),
                "external_url": a.get("external_url"),
            }
            for a in artifacts
        ],
    }

    os.makedirs(REPORTED_DIR, exist_ok=True)
    report_path = os.path.join(REPORTED_DIR, f"{report_id}.json")
    try:
        import json as _json
        tmp = report_path + ".tmp"
        with open(tmp, "w") as f:
            _json.dump(report, f, indent=2, default=str)
        os.replace(tmp, report_path)
        # Reports are operator-readable by design (admin reviews them
        # to triage model failures). Ensure host-side users can read
        # without sudo regardless of the container's umask.
        try:
            os.chmod(report_path, 0o644)
        except OSError:
            pass
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail={"error": {"message": f"Failed to write report: {e}"}},
        )

    return {"reported": True, "report_id": report_id}


# ==============================================================================
# Artifacts (§22) - /api/chats/{cid}/artifacts
# ==============================================================================
@app.get("/api/chats/{conversation_id}/artifacts")
async def api_list_artifacts(conversation_id: str, request: Request):
    """List all artifacts in a conversation (metadata only, no content)."""
    user_email = _require_user_email(request)
    conv = await chat_store.get_conversation(conversation_id, user_email)
    if conv is None:
        raise _error_404("Conversation not found")
    artifacts = await artifact_store.list_artifacts(
        user_email=user_email,
        conversation_id=conversation_id,
    )
    return {"artifacts": artifacts, "total": len(artifacts)}


@app.get("/api/chats/{conversation_id}/artifacts/{artifact_id}")
async def api_get_artifact(
    conversation_id: str,
    artifact_id: str,
    request: Request,
    version: Optional[int] = Query(None, ge=1),
):
    """
    Load the latest (or a specific) version of an artifact. Returns
    title, content_type, language, version metadata, and the full
    content as a string.
    """
    user_email = _require_user_email(request)
    row = await artifact_store.get_artifact_version(
        user_email=user_email,
        conversation_id=conversation_id,
        artifact_id=artifact_id,
        version=version,
    )
    if row is None:
        raise _error_404("Artifact not found")
    return row


@app.get("/api/chats/{conversation_id}/artifacts/{artifact_id}/structure")
async def api_get_artifact_structure(
    conversation_id: str,
    artifact_id: str,
    request: Request,
    version: Optional[int] = Query(None, ge=1),
):
    """Coordinates for a protein viewer. Only an artifact the user owns names the
    entry, so this is not a general proxy to the structure databases."""
    from mcp.tools import structures

    user_email = _require_user_email(request)
    row = await artifact_store.get_artifact_version(
        user_email=user_email,
        conversation_id=conversation_id,
        artifact_id=artifact_id,
        version=version,
    )
    if row is None or row.get("content_type") != structures.WIDGET_CONTENT_TYPE:
        raise _error_404("Artifact not found")
    try:
        spec = structures.parse_protein_spec(row.get("content") or "")
        entry = await structures.fetch_structure(spec["source"], spec["id"])
    except structures.StructureError as exc:
        raise HTTPException(status_code=502, detail={"error": {"message": str(exc)}})
    return JSONResponse(
        {"format": entry["format"], "data": entry["data"]},
        headers={"Cache-Control": "private, max-age=3600"},
    )


@app.patch("/api/chats/{conversation_id}/artifacts/{artifact_id}")
async def api_patch_artifact(
    conversation_id: str,
    artifact_id: str,
    request: Request,
):
    """
    User-driven edit from the side panel. Creates a new version with
    ``created_by="user"``, visible to the model on the next chat turn
    via the updated artifact summary block.
    """
    user_email = _require_user_email(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Invalid JSON body"}},
        )
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Request body must be an object"}},
        )
    content = body.get("content")
    if not isinstance(content, str):
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "content (string) is required"}},
        )
    change_summary = body.get("change_summary")
    try:
        row = await artifact_store.update_artifact(
            user_email=user_email,
            conversation_id=conversation_id,
            artifact_id=artifact_id,
            content=content,
            change_summary=change_summary,
            created_by="user",
        )
    except artifact_store.ArtifactError as exc:
        raise HTTPException(
            status_code=400, detail={"error": {"message": str(exc)}}
        )
    if row is None:
        raise _error_404("Artifact not found")
    return row


# ==============================================================================
# Frontend Persona Routes (/api/personas)
# ==============================================================================
@app.get("/api/personas")
async def api_personas():
    """Return all available personas with their prompt suggestions."""
    return persona_module.public_personas()


@app.get("/api/personas/{persona_id}/icon")
async def api_persona_icon(persona_id: str):
    """Serve the persona's SVG icon from personas/logos/."""
    path = persona_module.get_icon_path(persona_id)
    if path is None:
        raise _error_404("Persona icon not found")
    return FileResponse(path, media_type="image/svg+xml")


# ==============================================================================
# Frontend Chat Completions (/api/chat/completions) — SSE streaming
# ==============================================================================


# ------------------------------------------------------------------------------
# Raw-mode helpers for OpenAI-compatible /v1/ passthrough.
# ------------------------------------------------------------------------------
_RAW_PERSONA_ALIASES = {"raw", "none"}

# Munin-specific body fields that must NOT be forwarded to vLLM — they
# would either confuse its validator or cause it to emit a 4xx. Every
# other field is passed through unchanged so future OpenAI params keep
# working without code changes here.
_MUNIN_ONLY_FIELDS = frozenset({
    "persona",
    "conversation_id",
    "project_id",
    "ephemeral",
    "rag",
    "tags",
})


_TRUTHY_HEADER_VALUES = frozenset({"true", "1", "yes"})


def _header_ephemeral_flag(value: str) -> bool:
    """Parse an X-Munin-Ephemeral header value. The VPS gateway stamps
    `true` on every /v1/* API-key request so external callers don't
    create persistent chat records. Case-insensitive; tolerates
    whitespace; accepts ``true`` / ``1`` / ``yes``. Anything else
    (including ``false`` / ``0`` / ``no`` / empty / absent) → False."""
    if not isinstance(value, str):
        return False
    return value.strip().lower() in _TRUTHY_HEADER_VALUES


def _is_raw_mode_request(body: dict) -> bool:
    persona = body.get("persona")
    if isinstance(persona, str) and persona.strip().lower() in _RAW_PERSONA_ALIASES:
        return True
    if persona is None or persona == "":
        return (
            not body.get("conversation_id")
            and not body.get("project_id")
        )
    return False


# The served model's context window (prompt + max_tokens combined). Mirror
# backend start-vllm-service.sh (--max-model-len). We fit max_tokens to the
# prompt BEFORE calling vLLM rather than reacting to its rejection: vLLM's
# error reports the prompt size as a max_tokens-derived LOWER BOUND ("at least
# N input tokens", where N == window+1-max_tokens), so refitting from that
# number never converges. We count the prompt ourselves instead.
_RAW_MAX_MODEL_LEN = int(os.getenv("VLLM_MAX_MODEL_LEN", "65536"))
# A request whose prompt leaves less than this for output isn't worth running;
# the prompt itself effectively fills the window.
_RAW_MIN_OUTPUT_TOKENS = 256
# Cushion between our prompt-token count and vLLM's. We tokenize with the same
# Qwen tokenizer vLLM uses, but its chat-template framing adds a few dozen
# tokens we don't model exactly. 512 absorbs that comfortably.
_RAW_CTX_MARGIN = 512
# Safety net only: if vLLM rejects for context length despite the preemptive
# clamp (local count under-estimated, e.g. tokenizer not mounted), halve
# max_tokens and retry up to this many times. Halving converges fast.
_RAW_MAX_REFIT_RETRIES = 3


def _raw_prompt_tokens(messages: list) -> int:
    """Prompt token count for a raw-mode messages list, via the real Qwen
    tokenizer when mounted (chat_context), plus a small allowance for the
    assistant generation prompt / trailing special tokens."""
    from chat_context import _message_tokens
    total = 0
    for m in messages:
        if not isinstance(m, dict):
            continue
        try:
            total += _message_tokens(m)
        except Exception:
            total += max(1, len(str(m.get("content", ""))) // 4)
    return total + 8


def _is_ctx_overflow(text: str) -> bool:
    """True if `text` is vLLM's context-length rejection."""
    return "maximum context length" in (text or "").lower()


def _halve_for_retry(forward: dict) -> bool:
    """Halve forward['max_tokens'] for a retry after vLLM rejected the request
    despite the preemptive clamp. Returns False when there's no output budget
    left to give. Deliberately ignores vLLM's reported token counts — they're
    a max_tokens-derived lower bound, so feeding them back would not converge."""
    current = forward.get("max_tokens")
    if not isinstance(current, int) or current <= _RAW_MIN_OUTPUT_TOKENS:
        return False
    forward["max_tokens"] = max(_RAW_MIN_OUTPUT_TOKENS, current // 2)
    return True


MODEL_ALIAS = "munin"


def _raw_forward_model(requested) -> str:
    """The model name a raw /v1 request is sent to vLLM with: always the
    served backbone. vLLM serves one name, so anything else (empty, the
    "munin" alias, or a backbone a client was configured with before a
    `model activate`) would get vLLM's 404 and fail over to the hosted
    standby. A valid key keeps working across model changes; the response's
    `model` field names the backbone that actually answered."""
    return VLLM_MODEL_NAME


async def _raw_chat_proxy(
    request: Request, body: dict, user_email: str
) -> Response:
    """Forward the request straight to vLLM with no persona / tool /
    RAG / chat_store machinery. vLLM's response is already an
    OpenAI-compatible stream (or JSON for stream=False), so we just
    relay bytes. Preserves the client's streaming preference and any
    OpenAI parameters we don't recognise."""
    # Build the forwarded body. Default model to whatever vLLM is
    # serving if the client didn't specify one.
    forward: dict = {k: v for k, v in body.items() if k not in _MUNIN_ONLY_FIELDS}
    # "munin" is the stable alias the docs and client configs use, so they
    # never name a backbone and survive a `model activate` unchanged. A model
    # we do not serve (an older backbone a client still names) gets the
    # served one too instead of a 404 (_raw_forward_model).
    requested = forward.get("model")
    forward["model"] = _raw_forward_model(requested)
    if requested and requested not in (MODEL_ALIAS, forward["model"]):
        logger.info("raw /v1: model %r is not served, answering with %r",
                    str(requested)[:80], forward["model"])
    # Apply Munin's reasoning-effort default (database.LLM_REASONING_EFFORT,
    # "medium") ONLY when the client has not sent its own chat_template_kwargs.
    #
    # Raw mode is deliberately "the underlying model with no Munin opinions", so
    # this is the one opinion worth having: Qwen3.8 defaults to `xhigh`, which
    # measured 11,374 completion tokens for a 672-character answer and returned
    # an EMPTY response (finish_reason "length", still inside <think>) at an
    # 8K cap. An OpenAI-compatible client that sets a modest max_tokens gets
    # nothing back and no useful error. Clients that care keep full control by
    # sending chat_template_kwargs themselves, which wins outright rather than
    # being merged, so `{"enable_thinking": false}` really does disable thinking
    # instead of silently keeping an effort key beside it.
    if "chat_template_kwargs" not in forward:
        forward.update(reasoning_effort_fields())
    # Same reasoning: a backbone with no effort dial (Sage-A1.5) is bounded by
    # a thinking-token budget instead. A client's own budget wins.
    if "thinking_token_budget" not in forward:
        forward.update(thinking_budget_fields(max_tokens=forward.get("max_tokens")))
    if not isinstance(forward.get("messages"), list) or not forward["messages"]:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "messages must be a non-empty list"}},
        )

    # Fit max_tokens to the context window before calling vLLM. The window is
    # shared between prompt and output, so a client max_tokens (Positron
    # defaults to 16384) that plus the prompt would overflow makes a growing
    # session fail partway through. Count the prompt with the real tokenizer
    # and clamp an explicit, too-large max_tokens to the room left. This also
    # covers clients that set max_tokens above the window outright. An unset
    # max_tokens is left alone: vLLM caps it to the remaining window itself and
    # never overflows.
    prompt_tokens = _raw_prompt_tokens(forward["messages"])
    room = _RAW_MAX_MODEL_LEN - prompt_tokens - _RAW_CTX_MARGIN
    requested_max = forward.get("max_tokens")
    if isinstance(requested_max, int) and requested_max > room:
        if room < _RAW_MIN_OUTPUT_TOKENS:
            # Prompt alone (near-)fills the window — no usable output budget.
            # Fail fast with a clear message instead of a partial generation.
            return JSONResponse(
                status_code=400,
                content={"error": {
                    "message": (
                        f"Prompt is too long: ~{prompt_tokens} tokens, but the "
                        f"model's context window is {_RAW_MAX_MODEL_LEN} tokens "
                        f"(shared between prompt and response). Shorten the "
                        f"conversation or start a new chat."
                    ),
                    "type": "context_length_exceeded",
                    "param": "messages",
                    "code": "context_length_exceeded",
                }},
            )
        forward["max_tokens"] = room

    vllm_url = VLLM_URL.rstrip("/")
    headers = LLM_HEADERS
    gone: tuple = (httpx.ConnectError, httpx.ConnectTimeout)
    own_only = own_model.wished()
    if own_only:
        # Past llm-failover, straight to our own model, or not at all.
        vllm_url = own_model.own_address()
        headers = {**LLM_HEADERS, **own_model.MARK}
        gone += (httpx.ReadError, httpx.RemoteProtocolError)
    endpoint = f"{vllm_url}/v1/chat/completions"

    def unavailable(exc: BaseException) -> Response:
        if own_only:
            raise own_model.Unavailable(own_model.WISH_UNAVAILABLE) from exc
        return _vllm_unavailable_response(exc)

    def not_ours(status: int) -> bool:
        # 404: another model is being served, as while one is exchanged.
        return own_only and status in (404, 502, 503, 504)

    wants_stream = bool(forward.get("stream", False))

    # Make vLLM emit a final `usage` chunk so the VPS gateway's per-user
    # token accounting records real numbers for API-key requests.
    # External clients (Cursor, aider, OpenAI SDK) don't set this
    # themselves — they don't care about usage — but the gateway does.
    # The extra chunk is standard OpenAI SSE; clients that aren't
    # usage-aware ignore it. Respect a client-set value if they sent
    # their own preference.
    if wants_stream:
        existing_opts = forward.get("stream_options")
        if not isinstance(existing_opts, dict):
            forward["stream_options"] = {"include_usage": True}
        elif "include_usage" not in existing_opts:
            forward["stream_options"] = {**existing_opts, "include_usage": True}

    client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=30.0))

    if not wants_stream:
        # Simple JSON round-trip; external client didn't ask to stream.
        try:
            # As a task of the user: nothing else ends it when the client is gone.
            r = await user_blocks.run(user_email, client.post(endpoint, json=forward, headers=headers))
            # Safety net: if vLLM still rejects for context length despite the
            # preemptive clamp, halve max_tokens and retry. Any other error
            # passes straight through with vLLM's message and status intact.
            retries = 0
            while (r.status_code == 400 and _is_ctx_overflow(r.text)
                   and retries < _RAW_MAX_REFIT_RETRIES
                   and _halve_for_retry(forward)):
                retries += 1
                r = await user_blocks.run(
                    user_email, client.post(endpoint, json=forward, headers=headers))
        except gone as exc:
            # vLLM is not listening: the nightly window, or an unplanned
            # outage. Deliberately narrow -- a ReadTimeout means vLLM IS up
            # and merely slow, which is not a 503 and must keep its own error.
            return unavailable(exc)
        finally:
            await client.aclose()
        if not_ours(r.status_code):
            raise own_model.Unavailable(own_model.WISH_UNAVAILABLE)
        record_api_usage(r.content)
        return Response(
            content=r.content,
            status_code=r.status_code,
            media_type=r.headers.get("content-type", "application/json"),
        )

    # Streaming passthrough. vLLM emits OpenAI SSE format
    # (`data: {...}\n\n`, terminated by `data: [DONE]`) — we relay bytes
    # without interpretation so any future OpenAI streaming field (tool
    # calls, logprobs, etc.) keeps working.
    #
    # We open the upstream stream and check its status BEFORE committing to a
    # 200 SSE response. A pre-stream error is returned as a real HTTP error
    # carrying vLLM's message, never a 200 stream wrapping an error event —
    # the latter is unparseable to OpenAI clients (Positron, Cursor), which
    # report it as an opaque "error making request". Context-length
    # rejections that slip past the preemptive clamp are retried by halving
    # max_tokens (safety net); any other error surfaces immediately.
    async def _open_upstream():
        return await client.send(
            client.build_request("POST", endpoint, json=forward, headers=headers),
            stream=True
        )

    try:
        upstream = await user_blocks.run(user_email, _open_upstream())
    except user_blocks.AccessBlocked:
        await client.aclose()
        raise
    except gone as exc:
        # Same guard as the non-streaming branch above. This one also leaked
        # the httpx client on the way out, since nothing closed it when the
        # connect raised.
        await client.aclose()
        return unavailable(exc)

    retries = 0
    while upstream.status_code != 200:
        err_text = (await upstream.aread()).decode("utf-8", errors="replace")
        status = upstream.status_code
        await upstream.aclose()
        if (status == 400 and _is_ctx_overflow(err_text)
                and retries < _RAW_MAX_REFIT_RETRIES
                and _halve_for_retry(forward)):
            retries += 1
            try:
                upstream = await user_blocks.run(user_email, _open_upstream())
            except user_blocks.AccessBlocked:
                await client.aclose()
                raise
            continue
        await client.aclose()
        if not_ours(status):
            raise own_model.Unavailable(own_model.WISH_UNAVAILABLE)
        return Response(
            content=err_text.encode("utf-8"),
            status_code=status,
            media_type="application/json",
        )

    async def _relay():
        tail = b""   # the usage chunk is the last one before [DONE]
        try:
            async for chunk in upstream.aiter_raw():
                if user_blocks.is_blocked(user_email):
                    return
                if chunk:
                    tail = (tail + chunk)[-4096:]
                    yield chunk
            record_api_usage(tail)
        except Exception as e:
            yield (
                b"data: "
                + json.dumps({
                    "error": {
                        "message": f"proxy error: {type(e).__name__}: {e}",
                        "type": "proxy_error",
                    }
                }).encode("utf-8")
                + b"\n\n"
            )
        finally:
            await upstream.aclose()
            await client.aclose()

    from fastapi.responses import StreamingResponse
    return StreamingResponse(
        _relay(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Munin-Raw-Mode": "1",
        },
    )


@app.post("/api/chat/completions")
async def api_chat_completions(request: Request):
    """
    Streaming chat completion with persona injection, optional RAG, and
    mid-stream tool execution. Emits SSE events consumed by the Munin frontend.
    """
    user_email = _require_user_email(request)
    # Cost/privacy guard: honour an X-Munin-Egress header so a benchmark run
    # can disable the live web tier (Brave = paid) and scholarly API (S2 =
    # rate-limited) per-request, without a global config change and without
    # affecting real users. Set on the request context BEFORE the detached
    # runner task is created (asyncio.create_task copies the current context),
    # so chat_service's tools inherit it. Default stays "full" when absent.
    _egress = (request.headers.get("X-Munin-Egress") or "").strip().lower()
    if _egress:
        import provenance
        if _egress in provenance.EGRESS_LEVELS:
            from mcp.context import current_egress
            current_egress.set(_egress)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Invalid JSON body"}},
        )
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Request body must be an object"}},
        )

    # ------------------------------------------------------------------
    # Raw-mode passthrough for OpenAI-compatible /v1/ callers.
    #
    # External API users (Cursor, aider, custom scripts) hit
    # api.muninai.org/v1/chat/completions. The VPS gateway proxies that
    # path to this endpoint without setting a persona. If we let the
    # usual persona resolver fall through it would prepend Meitner's
    # system prompt to their messages — those callers provide their own
    # system prompt and don't want Munin's persona layered on top.
    #
    # Detection (no gateway change required):
    #   - persona is the literal string "raw" or "none", OR
    #   - persona absent AND conversation_id absent AND project_id
    #     absent (the shape of every external /v1/ call).
    #
    # Frontend flows never hit the second condition: new chats always
    # carry an explicit persona from the picker, existing chats always
    # carry conversation_id, ephemeral chats always carry a persona.
    if _is_raw_mode_request(body):
        return await _raw_chat_proxy(request, body, user_email)
    # Before anything is checked, deleted or stored: can this be answered at all?
    await own_model.ensure()

    conversation_id = body.get("conversation_id")
    messages = body.get("messages") or []
    rag_config = body.get("rag") or {}
    # `X-Munin-Ephemeral: true` is stamped by the VPS gateway on every
    # /v1/* API-key request so external callers never create persistent
    # chat records even if they bypass raw-mode detection (e.g. a
    # future Munin-aware client that hits /v1/ with an explicit
    # persona). An explicit header wins over body.ephemeral=false —
    # we OR the two so either signal forces the ephemeral path.
    ephemeral = bool(body.get("ephemeral", False)) or _header_ephemeral_flag(
        request.headers.get("X-Munin-Ephemeral", "")
    )
    # §21: the body may carry a project_id so brand-new conversations
    # can be created pre-filed into a project (and get that project's
    # default_persona). Ignored on ephemeral chats (refused below) and
    # on existing conversations (the conversation already has a
    # project, if any).
    body_project_id = body.get("project_id")

    # Resolve the project for this conversation (if any). Ephemeral
    # chats cannot belong to a project by design - the two features
    # have incompatible persistence stories. For existing conversations
    # we look up the project through the conversation row; for new
    # conversations we look up via body_project_id if provided.
    project_for_request: Optional[dict] = None
    if not ephemeral:
        if conversation_id:
            try:
                project_for_request = (
                    await project_store.get_project_for_conversation(
                        conversation_id, user_email
                    )
                )
            except Exception:
                project_for_request = None
        elif body_project_id:
            try:
                project_for_request = await project_store.get_project(
                    body_project_id, user_email
                )
            except Exception:
                project_for_request = None
            if project_for_request is None:
                raise HTTPException(
                    status_code=404,
                    detail={"error": {"message": "Project not found"}},
                )
    if ephemeral and body_project_id:
        raise HTTPException(
            status_code=400,
            detail={
                "error": {
                    "message": (
                        "projects and ephemeral chats are mutually "
                        "exclusive; drop either ephemeral or project_id"
                    )
                }
            },
        )

    # Persona resolution:
    #   1. Body `persona` always wins.
    #   2. Existing conversations keep their stored persona (we do NOT
    #      switch personas mid-flight when a conversation is filed into
    #      a project later). The body_project_id path is skipped.
    #   3. Brand-new conversations resolve project > profile > global.
    explicit_persona = body.get("persona")
    if explicit_persona:
        persona_id = explicit_persona
    elif conversation_id:
        # Existing conversation - read the stored persona and use it.
        existing_conv = await chat_store.get_conversation(
            conversation_id, user_email
        )
        if existing_conv is None:
            raise _error_404("Conversation not found")
        # Legacy conversations with no stored persona auto-route (munin).
        persona_id = existing_conv.get("persona") or persona_module.AUTO_PERSONA_ID
    else:
        project_default = (
            (project_for_request or {}).get("default_persona")
        )
        try:
            profile = await user_profile_store.get_profile(user_email)
        except Exception:
            profile = None
        # Unspecified -> the user-facing Munin identity, i.e. auto-route. A
        # project/profile default_persona still pins if explicitly set.
        persona_id = (
            project_default
            or (profile or {}).get("default_persona")
            or persona_module.AUTO_PERSONA_ID
        )

    if not isinstance(messages, list) or not messages:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "messages must be a non-empty list"}},
        )
    user_message = messages[-1]
    if not isinstance(user_message, dict) or user_message.get("role") != "user":
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "last message must be from role 'user'"}},
        )
    # Shallow validation of multimodal content: if the frontend sent an
    # OpenAI-style content list, check the per-turn image cap and the
    # shape of each block. The actual image resolution (data URL parsing,
    # document reference lookup, size caps, funnelling to the documents
    # store) happens inside chat_service which has access to the user
    # context it needs. See retrieval/vision.py.
    user_content = user_message.get("content")
    if isinstance(user_content, list):
        image_count = 0
        for block in user_content:
            if not isinstance(block, dict):
                raise HTTPException(
                    status_code=400,
                    detail={"error": {"message": "content blocks must be objects"}},
                )
            btype = block.get("type")
            if btype == "text":
                if not isinstance(block.get("text"), str):
                    raise HTTPException(
                        status_code=400,
                        detail={"error": {"message": "text block missing text field"}},
                    )
            elif btype == "image_url":
                image_count += 1
                iu = block.get("image_url") or {}
                if not isinstance(iu, dict) or not isinstance(iu.get("url"), str):
                    raise HTTPException(
                        status_code=400,
                        detail={"error": {"message": "image_url block missing url"}},
                    )
            elif btype == "document":
                # A reference to an already-uploaded text document
                # (.pdf/.txt/.md/.docx/.eml). chat_service resolves it to the
                # document's extracted text. Deliberately NOT counted
                # against the image cap. See chat_service.py
                # _resolve_user_content_images.
                if not isinstance(block.get("document_id"), str) or not block.get(
                    "document_id"
                ):
                    raise HTTPException(
                        status_code=400,
                        detail={
                            "error": {"message": "document block missing document_id"}
                        },
                    )
            else:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": {
                            "message": f"unknown content block type: {btype!r}"
                        }
                    },
                )
        if image_count > 3:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": {
                        "message": "at most 3 image attachments per turn"
                    }
                },
            )
    # In ephemeral mode the frontend echoes the full thread; everything
    # before the trailing user turn is the prior history.
    prior_messages = messages[:-1] if ephemeral else None

    # §28: #tag chips from the composer, normalised by chat_service.
    query_tags = body.get("tags")
    # Voice mode: the turn was spoken and the answer will be read aloud.
    voice = body.get("voice") is True

    # ------------------------------------------------------------------
    # Safeguards, check point 1 (docs/agent-track/SAFEGUARDS-PLAN.md).
    #
    # The user's message goes to the guard before the turn starts. Raw mode
    # returned above and is exempt by decision 8, so this covers browser chat,
    # harness API calls and voice transcripts. Admins are log-only; everyone
    # else is enforced; a failed role lookup enforces.
    #
    # It ships with SAFEGUARD_MODE=log, where `check` records a verdict and
    # always returns allow, so this costs one CPU call per turn and changes
    # nothing a user sees until enforcement is switched on.
    # ------------------------------------------------------------------
    # NOTE: this runs BEFORE `replace_from` below, which DELETES messages. A
    # blocked turn must not first destroy the conversation it is refusing:
    # under enforcement an edit-and-retry whose new text is blocked would
    # otherwise drop the earlier turns and then refuse, losing them for good.
    guard_policy = await safeguard.policy_for(request)
    if guard_policy != safeguard.EXEMPT:
        guard_decision = await safeguard.check(
            chat_service.content_text(user_message.get("content", "")),
            policy=guard_policy,
            point="user_message",
            lang="de" if (request.headers.get("Accept-Language") or "").lower().startswith("de") else "en",
            user_key=user_email,   # already the numeric user key (u<id>)
            source="voice" if voice else "chat",
            conversation_id=conversation_id or "",
            message_index=max(len(messages) - 1, 0),
        )
        if guard_decision.action in ("block", "unavailable"):
            # The turn does not reach the model. A stream is still registered
            # so the client's normal SSE path, resume included, is unchanged.
            refused = stream_registry_module.Stream(
                user_email=user_email,
                conversation_id=conversation_id,
            )
            stream_registry_module.registry.register(refused)
            message = (guard_decision.refusal
                       or safeguard.unavailable_message())
            for event in (chat_service._sse("token", {"content": message}),
                          chat_service._sse("done", {"stopped": True})):
                refused.record(event["event"], event["data"])
            refused.mark_done()
            return EventSourceResponse(
                stream_registry_module.serve_stream(refused),
                ping=int(stream_registry_module.KEEPALIVE_S),
            )


    # Retry and Edit: `replace_from` names a saved user message of this
    # conversation. It and everything after it go before the turn runs, so the
    # trailing user message (the same text for Retry, a new one for Edit) takes
    # its place and the model never sees the replaced turns. Done here rather
    # than in the stream so a bad id is a plain 4xx, not a failed stream.
    replace_from = body.get("replace_from")
    if replace_from is not None:
        if not isinstance(replace_from, str) or not replace_from:
            raise HTTPException(
                status_code=400,
                detail={"error": {"message": "replace_from must be a message id"}},
            )
        if ephemeral or not conversation_id:
            raise HTTPException(
                status_code=400,
                detail={"error": {"message": "replace_from needs a saved conversation"}},
            )
        if await chat_store.get_conversation(conversation_id, user_email) is None:
            raise _error_404("Conversation not found")

    # The user moves on: actions still waiting for approval are withdrawn, and
    # the replaced messages go, in one step. Limited to this user's own rows.
    if not ephemeral and conversation_id:
        try:
            await action_store.user_moves_on(
                conversation_id, user_email, replace_from,
                # Asked inside the transaction: a user blocked meanwhile loses nothing.
                lambda: user_blocks.check(user_email) or action_runner.is_busy(user_email, conversation_id))
        except action_store.ActionRunning:
            raise action_routes.fail(409, "action_running", action_routes.ACTION_RUNNING)
        except action_store.MessageNotFound:
            raise _error_404("Message not found in this conversation")
    if replace_from is not None and skills.enabled():
        skills.forget(conversation_id)  # the dropped turns' bodies may be needed again

    # P1 #10: the listener and the work are decoupled via a Stream in
    # the registry. The chat_service generator runs as its own task,
    # appending events to the stream's log. A grace timer (default 60s)
    # absorbs brief disconnects; past the grace window the stream is
    # promoted to background and runs to completion anyway (bounded by
    # per-user and wall-clock caps in stream_registry), so a closed tab
    # still gets its answer persisted. A WiFi blip or browser refresh
    # resumes the in-flight turn via GET /api/chat/completions/resume;
    # explicit cancellation is POST /api/chat/completions/{id}/cancel.
    turn = dict(
        persona_id=persona_id,
        user_message=user_message,
        rag_config=rag_config,
        ephemeral=ephemeral,
        prior_messages=prior_messages,
        project=project_for_request,
        file_into_project_id=body_project_id if not conversation_id else None,
        query_tags=query_tags,
        voice=voice,
    )
    try:
        stream = turn_runner.start_turn(user_email=user_email, conversation_id=conversation_id, **turn)
    except user_blocks.AccessBlocked:
        # Blocked while the deletion above was written: the question it took
        # away must not be gone. Otherwise nothing has changed.
        if replace_from is not None:
            await turn_runner.end_blocked(conversation_id, user_email, turn)
        raise

    return EventSourceResponse(
        stream_registry_module.serve_stream(stream),
        ping=int(stream_registry_module.KEEPALIVE_S),
    )


@app.get("/api/chat/completions/resume")
async def api_chat_completions_resume(stream_id: str, request: Request):
    """Resume an in-flight (or just-completed) chat completion stream.

    The client carries ``Last-Event-ID: <stream_id>-<seq>`` to indicate
    the last event it applied; the server replays everything strictly
    newer and continues live. Used by the frontend for mid-stream
    reconnects (WiFi blip) and on-page-load resume after a browser
    refresh (sessionStorage carries stream_id + last_event_id across
    the reload). P1 #10."""
    user_email = _require_user_email(request)
    stream = stream_registry_module.registry.get(stream_id)
    if stream is None:
        # Unknown id, or evicted by the janitor. 410 is the right signal:
        # the resource is gone, don't retry blindly.
        raise HTTPException(
            status_code=410,
            detail={"error": {"message": "stream is gone"}},
        )
    if stream.user_email and stream.user_email != user_email:
        # Belt-and-braces: stream_id is a UUID so guessing is infeasible,
        # but never let user A resume user B's stream.
        raise HTTPException(
            status_code=403,
            detail={"error": {"message": "stream does not belong to this user"}},
        )

    parsed = stream_registry_module.parse_last_event_id(
        request.headers.get("Last-Event-ID")
    )
    after_seq = 0
    if parsed is not None:
        parsed_sid, parsed_seq = parsed
        # If the header's stream_id disagrees with the path, trust the
        # path (the client may have stale Last-Event-ID state) and
        # replay from 0.
        if parsed_sid == stream_id:
            after_seq = parsed_seq

    # Refuse ONLY when this client's checkpoint has actually fallen out of the
    # buffer. The previous check was `stream.truncated`, a stream-level flag
    # that latches on the first overflow and never clears, so any turn longer
    # than MAX_LOG_EVENTS became permanently unresumable even for a client
    # reconnecting one event behind the head. Measured 2026-08-27 on a real
    # user: 78% of his turns exceed the cap (median ~2,061 events against a
    # 1,000 cap), which is why he saw "stream is no longer available" on most
    # long answers. Note the Last-Event-ID parse HAS to happen first; it used
    # to run sixteen lines after the refusal it should have informed.
    if not stream.can_resume_from(after_seq):
        raise HTTPException(
            status_code=410,
            detail={"error": {"message": (
                "stream is no longer resumable from that point: the replay "
                "buffer has advanced past the requested event"
            )}},
        )

    return EventSourceResponse(
        stream_registry_module.serve_stream(stream, after_seq=after_seq),
        ping=int(stream_registry_module.KEEPALIVE_S),
    )


@app.post("/api/chat/completions/{stream_id}/cancel")
async def api_chat_completions_cancel(stream_id: str, request: Request):
    """Explicitly cancel an in-flight chat completion.

    Used by the frontend Stop button. Before background turns, Stop
    only aborted the client fetch and relied on the grace timer to
    cancel 60s later; now that grace expiry promotes to background
    instead of cancelling, stopping requires this explicit signal —
    which also makes Stop take effect immediately rather than after
    the grace window. Idempotent: cancelling a completed or already-
    cancelled stream is a no-op 204."""
    user_email = _require_user_email(request)
    stream = stream_registry_module.registry.get(stream_id)
    if stream is None:
        raise HTTPException(
            status_code=410,
            detail={"error": {"message": "stream is gone"}},
        )
    if stream.user_email and stream.user_email != user_email:
        raise HTTPException(
            status_code=403,
            detail={"error": {"message": "stream does not belong to this user"}},
        )
    if not stream.done:
        stream.cancel_reason = "stopped by user"
        stream.cancel_event.set()
    return Response(status_code=204)


# Tags, the knowledge map and paper ingest. Included here and not at the top, so
# that the order of the routes stays what it was.
app.include_router(corpus_router, dependencies=packs.guard("corpus_routes"))


# ==============================================================================
# Frontend Profile Routes (/api/profile)
# ==============================================================================
@app.get("/api/profile")
async def api_get_profile(request: Request):
    """Load the authenticated user's profile (all-None if never set)."""
    user_email = _require_user_email(request)
    return await user_profile_store.get_profile(user_email)


@app.put("/api/profile")
async def api_put_profile(request: Request):
    """Upsert profile fields. Body keys are merged onto the existing row."""
    user_email = _require_user_email(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Invalid JSON body"}},
        )
    try:
        cleaned = user_profile_store.validate_profile_input(body)
    except ValueError as e:
        raise HTTPException(
            status_code=400, detail={"error": {"message": str(e)}}
        )
    return await user_profile_store.upsert_profile(user_email, cleaned)


@app.delete("/api/profile")
async def api_delete_profile(request: Request):
    """Reset the profile to defaults (deletes the row)."""
    user_email = _require_user_email(request)
    removed = await user_profile_store.delete_profile(user_email)
    return {"removed": removed}


# ==============================================================================
# Frontend Project Routes (/api/projects) — §21
# ==============================================================================
@app.post("/api/projects")
async def api_create_project(request: Request):
    user_email = _require_user_email(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Invalid JSON body"}},
        )
    try:
        cleaned = project_store.validate_project_input(body)
        if not cleaned.get("name"):
            raise ValueError("name is required")
        return await project_store.create_project(user_email, cleaned)
    except ValueError as e:
        raise HTTPException(
            status_code=400, detail={"error": {"message": str(e)}}
        )


@app.get("/api/projects")
async def api_list_projects(
    request: Request,
    archived: bool = Query(False),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    user_email = _require_user_email(request)
    return await project_store.list_projects(
        user_email=user_email,
        include_archived=archived,
        limit=limit,
        offset=offset,
    )


@app.get("/api/projects/{project_id}")
async def api_get_project(project_id: str, request: Request):
    user_email = _require_user_email(request)
    proj = await project_store.get_project(
        project_id, user_email, include_counts=True
    )
    if proj is None:
        raise _error_404("Project not found")
    # Document count comes from Qdrant rather than project_store so
    # the store module stays Qdrant-free.
    try:
        proj["document_count"] = await document_store.count_project_documents(
            user_email, project_id
        )
    except Exception:
        proj["document_count"] = 0
    return proj


@app.patch("/api/projects/{project_id}")
async def api_update_project(project_id: str, request: Request):
    user_email = _require_user_email(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Invalid JSON body"}},
        )
    try:
        cleaned = project_store.validate_project_input(body)
    except ValueError as e:
        raise HTTPException(
            status_code=400, detail={"error": {"message": str(e)}}
        )
    updated = await project_store.update_project(
        project_id, user_email, cleaned
    )
    if updated is None:
        raise _error_404("Project not found")
    return updated


@app.delete("/api/projects/{project_id}")
async def api_delete_project(project_id: str, request: Request):
    """
    Hard-delete the project row, unfile its conversations (project_id
    -> NULL), and unfile its documents in Qdrant (project_id payload
    cleared). No tombstones - the user's data stays in the Unfiled
    bucket and is not reaped. See §21 Status block in future_features.
    """
    user_email = _require_user_email(request)
    ok = await project_store.delete_project(project_id, user_email)
    if not ok:
        raise _error_404("Project not found")
    # Sweep the documents for any that were filed into this project
    # and clear their project_id payload so search treats them as
    # user-global again. project_store already unfiled the
    # conversations SQL rows before we got here.
    try:
        await document_access.unfile_project(user_email, project_id)
    except Exception as e:
        logger.warning("unfiling the documents of %s: %s", project_id, e)
    return {"deleted": True}


@app.post("/api/projects/{project_id}/conversations/{conversation_id}")
async def api_file_conversation(
    project_id: str,
    conversation_id: str,
    request: Request,
):
    """File a conversation into a project."""
    user_email = _require_user_email(request)
    result = await project_store.file_conversation(
        project_id=project_id,
        conversation_id=conversation_id,
        user_email=user_email,
    )
    if result is None:
        raise _error_404("Project or conversation not found")
    return result


@app.delete("/api/projects/{project_id}/conversations/{conversation_id}")
async def api_unfile_conversation(
    project_id: str,
    conversation_id: str,
    request: Request,
):
    """Remove a conversation from a project (moves to Unfiled)."""
    user_email = _require_user_email(request)
    # project_id is part of the URL for symmetry with the file route
    # but we don't actually need to verify it matches - the caller is
    # just saying "get this conversation out of whatever project it's in".
    _ = project_id
    ok = await project_store.unfile_conversation(conversation_id, user_email)
    if not ok:
        raise _error_404("Conversation not found")
    return {"unfiled": True}


# ==============================================================================
# Frontend Sandbox Artifacts (/api/artifacts/{cid}/{aid})
# ==============================================================================
async def _proxy_sandbox_stream(path: str, params: Optional[dict] = None,
                                default_disposition: str = "attachment") -> StreamingResponse:
    """Stream a sandbox response to the browser without buffering it.

    Before 2026-11 the whole file was read into memory under a 15 s timeout,
    so large artifacts failed to download."""
    sandbox_url = os.environ.get("SANDBOX_URL", "http://sandbox:8090")
    client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=300.0))
    try:
        upstream = await client.send(
            client.build_request("GET", f"{sandbox_url}{path}", params=params), stream=True
        )
    except httpx.RequestError as e:
        await client.aclose()
        raise HTTPException(
            status_code=502,
            detail={"error": {"message": f"sandbox unreachable: {type(e).__name__}"}},
        )
    if upstream.status_code != 200:
        try:
            detail = (await upstream.aread()).decode(errors="replace")[:300]
        finally:
            await upstream.aclose()
            await client.aclose()
        if upstream.status_code == 404:
            raise _error_404("Artifact not found")
        status = upstream.status_code if upstream.status_code in (400, 413) else 502
        raise HTTPException(status_code=status, detail={"error": {"message": detail}})

    async def _body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    headers = {
        "Content-Disposition": upstream.headers.get("content-disposition", default_disposition),
    }
    if "content-length" in upstream.headers:
        headers["Content-Length"] = upstream.headers["content-length"]
    digest = upstream.headers.get("x-munin-sha256")
    if digest:
        # Content-addressed and immutable: the bytes behind this URL never change.
        headers["X-Munin-Sha256"] = digest
        headers["ETag"] = f'"{digest}"'
        headers["Cache-Control"] = "private, max-age=31536000, immutable"
    else:
        headers["Cache-Control"] = "private, max-age=300"
    return StreamingResponse(
        _body(),
        media_type=upstream.headers.get("content-type", "application/octet-stream"),
        headers=headers,
    )


async def _require_owned_conversation(request: Request, conversation_id: str) -> str:
    user_email = _require_user_email(request)
    # Ownership: the user must own the conversation row. Without this check,
    # anyone with an id could pull files from another user's chat.
    conv = await chat_store.get_conversation(conversation_id, user_email)
    if conv is None:
        raise _error_404("Artifact not found")
    return user_email


@app.get("/api/artifacts/{conversation_id}/{artifact_id}")
async def api_get_artifact(
    conversation_id: str,
    artifact_id: str,
    request: Request,
):
    """
    Serve an artifact (plot, file) produced by the run_python sandbox tool
    inside the given conversation. Auth via X-Munin-Email + ownership of
    the conversation. The file lives in the sandbox sidecar's immutable
    store; we stream the bytes through so the host never needs to expose
    the sandbox container's port directly.
    """
    await _require_owned_conversation(request, conversation_id)
    return await _proxy_sandbox_stream(
        f"/artifacts/{conversation_id}/{artifact_id}",
        default_disposition=f'inline; filename="{artifact_id}"',
    )


@app.get("/api/artifacts/{conversation_id}")
async def api_list_sandbox_artifacts(conversation_id: str, request: Request):
    """Every sandbox artifact of a conversation, all versions, with sha256,
    version and the figure summary (for the version history in the UI)."""
    await _require_owned_conversation(request, conversation_id)
    sandbox_url = os.environ.get("SANDBOX_URL", "http://sandbox:8090")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{sandbox_url}/artifacts/{conversation_id}")
    except httpx.RequestError as e:
        raise HTTPException(
            status_code=502,
            detail={"error": {"message": f"sandbox unreachable: {type(e).__name__}"}},
        )
    if r.status_code != 200:
        return {"artifacts": []}
    return r.json()


@app.get("/api/bundles/{conversation_id}")
async def api_get_bundle(conversation_id: str, request: Request, ids: Optional[str] = None):
    """Zip of a conversation's artifacts (all, or the comma-separated sandbox
    artifact ids), with the input files, the code that produced them, the
    environment, a MANIFEST.json and SHA256SUMS."""
    await _require_owned_conversation(request, conversation_id)
    if ids is not None and not re.fullmatch(r"[0-9a-f]{1,64}(,[0-9a-f]{1,64})*", ids):
        raise HTTPException(status_code=400, detail={"error": {"message": "bad ids"}})
    return await _proxy_sandbox_stream(
        f"/bundle/{conversation_id}", params={"ids": ids} if ids else None
    )


# ==============================================================================
# Frontend Document Routes (/api/documents)
# ==============================================================================
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # Frontend enforces 50 MB; mirror on server.
# Data files (instrument exports, spreadsheets, zipped NMR experiments) go to
# the code sandbox (spreadsheets are searchable too), which takes up to 100 MB per file.
MAX_DATA_UPLOAD_BYTES = 100 * 1024 * 1024
_UPLOAD_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
upload_tracker = UploadTracker()


@app.post("/api/documents/upload")
async def api_upload_document(
    request: Request,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    conversation_id: Optional[str] = Form(None),
    project_id: Optional[str] = Form(None),
    upload_id: Optional[str] = Form(None),
):
    """Upload + embed a user document. Returns a document record.

    Optional ``project_id`` files the document into a project (§21) so
    subsequent project-scoped search finds it. The project must be owned
    by the requesting user or we return 404.

    Optional ``upload_id``, chosen by the browser, lets the user cancel this
    upload with the route below.
    """
    user_email = _require_user_email(request)
    if upload_id and not _UPLOAD_ID_RE.fullmatch(upload_id):
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Invalid upload_id"}},
        )
    if not file.filename:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "filename is required"}},
        )

    if project_id:
        owner_project = await project_store.get_project(
            project_id, user_email
        )
        if owner_project is None:
            raise _error_404("Project not found")

    contents = await file.read()
    if len(contents) == 0:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Uploaded file is empty"}},
        )
    # A mail is a document, but its attachments are inside, and they are not read.
    is_large = document_store.is_data_file(file.filename) or file.filename.lower().endswith(".eml")
    limit = MAX_DATA_UPLOAD_BYTES if is_large else MAX_UPLOAD_BYTES
    if len(contents) > limit:
        raise HTTPException(
            status_code=413,
            detail={"error": {"message": f"File exceeds {limit // (1024 * 1024)} MB limit"}},
        )

    try:
        result = await document_store.upload_document(
            filename=file.filename,
            file_bytes=contents,
            user_email=user_email,
            conversation_id=conversation_id,
            project_id=project_id,
            wait=False,
        )
        if upload_id:
            if upload_tracker.is_cancelled(user_email, upload_id):
                await document_access.delete(user_email, result["document_id"])
                return JSONResponse(
                    status_code=409,
                    content={"error": {"message": "Upload was cancelled"}},
                )
            upload_tracker.finish(user_email, upload_id, result["document_id"])
        # A PDF with scanned pages (or anything printed to PDF as pictures) needs
        # OCR, which costs seconds to hours. It runs beside the
        # response so the upload returns at its normal speed; the document
        # flips from "stored" to "embedded" a minute or so later and
        # list_documents reflects that. Scheduling lives here rather than in
        # document_store so that module stays free of request-lifecycle
        # concerns and remains callable from the maintenance sweep.
        if result.pop("ocr_pending", False):
            document_store.start_ocr(result["document_id"], user_email, conversation_id, project_id)
        # A document that found the parser busy is read afterwards too, and so is a large spreadsheet.
        elif result.pop("read_pending", False):
            background.add_task(
                document_store.read_later,
                document_id=result["document_id"],
                user_email=user_email,
                conversation_id=conversation_id,
                project_id=project_id,
            )
        return result
    except ValueError as e:
        raise HTTPException(
            status_code=400, detail={"error": {"message": str(e)}}
        )
    except Exception as e:
        logger.exception("Upload failed")
        raise HTTPException(
            status_code=500,
            detail={"error": {"message": "Upload processing failed"}},
        )


@app.post("/api/documents/upload/{upload_id}/cancel")
async def api_cancel_upload(request: Request, upload_id: str):
    """Cancel an upload and remove its document, whenever this request lands."""
    user_email = _require_user_email(request)
    if not _UPLOAD_ID_RE.fullmatch(upload_id):
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Invalid upload_id"}},
        )
    document_id = upload_tracker.cancel(user_email, upload_id)
    deleted = False
    if document_id:
        deleted = await document_access.delete(user_email, document_id)
    return {"cancelled": True, "deleted": deleted}


@app.get("/api/documents")
async def api_list_documents(
    request: Request, conversation_id: Optional[str] = None
):
    """List the authenticated user's uploaded documents."""
    user_email = _require_user_email(request)
    docs, answered = await document_store.inventory(
        user_email=user_email, conversation_id=conversation_id
    )
    filed = await document_access.collection_of(d["document_id"] for d in docs)
    docs = [{**d, "collection_id": filed[d["document_id"]]} if d["document_id"] in filed else d for d in docs]
    return {"documents": docs, "index_available": answered}


@app.delete("/api/documents/{document_id}")
async def api_delete_document(document_id: str, request: Request):
    """Delete a document and all of its embeddings. 404 if the user never had it."""
    user_email = _require_user_email(request)
    deleted = await document_access.delete(user_email, document_id)
    if not deleted:
        raise _error_404("Document not found")
    return {"deleted": True}


# ==============================================================================
# Memory (P2 #25) — accepted + auto-proposed
# ==============================================================================
@app.get("/api/memories")
async def api_list_memories(request: Request):
    """Return both user-accepted memories and pending auto-proposed
    candidates for this user. The frontend uses pending entries for
    the post-turn accept/reject pills; accepted entries are surfaced
    in a future Memory settings tab (P2 #25 follow-up)."""
    user_email = _require_user_email(request)
    import memory_store
    import memory_proposals_store

    accepted = await memory_store.recall_all(user_email)
    pending = await memory_proposals_store.list_pending(user_email)
    return {"accepted": accepted, "pending": pending}


@app.post("/api/memories/proposed/{proposal_id}/accept")
async def api_accept_proposal(proposal_id: str, request: Request):
    """Upsert the proposed (key, value) into user_memory and delete the
    proposal. Returns the upserted entry (including any LRU eviction
    from user_memory's 20-entry cap)."""
    user_email = _require_user_email(request)
    import memory_store
    import memory_proposals_store

    proposal = await memory_proposals_store.get_proposal(proposal_id, user_email)
    if proposal is None:
        raise _error_404("Proposal not found")
    try:
        accepted = await memory_store.remember(
            user_email, proposal["key"], proposal["value"],
        )
    except memory_store.MemoryError as e:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": str(e)}},
        )
    await memory_proposals_store.delete_proposal(proposal_id, user_email)
    return {"accepted": accepted}


@app.post("/api/memories/proposed/{proposal_id}/reject")
async def api_reject_proposal(proposal_id: str, request: Request):
    """Delete the proposal and remember the key so the classifier
    doesn't re-propose it next turn. The key is recorded even if the
    proposal row no longer exists (concurrent reject + page refresh
    race) so a double-tap doesn't surface the same proposal."""
    user_email = _require_user_email(request)
    import memory_proposals_store

    proposal = await memory_proposals_store.get_proposal(proposal_id, user_email)
    if proposal is not None:
        await memory_proposals_store.delete_proposal(proposal_id, user_email)
        await memory_proposals_store.add_rejection(user_email, proposal["key"])
        return {"rejected": True, "key": proposal["key"]}
    # Idempotent on re-reject: the row's already gone but we still
    # record the key (if the caller supplied one in a query param,
    # they would — but to keep this stateless, just 404).
    raise _error_404("Proposal not found")


# ==============================================================================
# Plan mode (P2 #24 Phase 1) — structural plan per conversation
# ==============================================================================
@app.get("/api/chats/{conversation_id}/plan")
async def api_get_plan(conversation_id: str, request: Request):
    """Return the current plan for this conversation, or 404 if no
    plan has been set. Frontend uses this on transcript reload to
    re-attach the plan snapshot to the assistant message that last
    touched it. Ownership is enforced via the conversation row."""
    user_email = _require_user_email(request)
    import plan_store

    conversation = await chat_store.get_conversation(conversation_id, user_email)
    if conversation is None:
        raise _error_404("Conversation not found")
    plan = await plan_store.get_plan(conversation_id)
    if plan is None:
        raise _error_404("No plan for this conversation")
    return plan


@app.delete("/api/chats/{conversation_id}/plan")
async def api_delete_plan(conversation_id: str, request: Request):
    """Drop the conversation's plan. Used by the frontend's 'clear
    plan' affordance (Phase 1 has no UI for this yet) and as the
    cleanup path after a Phase 2 rejection. Returns 204 even if no
    plan existed (idempotent)."""
    user_email = _require_user_email(request)
    import plan_store

    conversation = await chat_store.get_conversation(conversation_id, user_email)
    if conversation is None:
        raise _error_404("Conversation not found")
    deleted = await plan_store.clear_plan(conversation_id=conversation_id)
    return {"deleted": deleted}


# ==============================================================================
# Plan-mode approval gate (P2 #24 Phase 2)
# ==============================================================================
@app.post("/api/chats/{conversation_id}/plan/approve")
async def api_approve_plan(conversation_id: str, request: Request):
    """Mark the plan approved with the supplied ``mode`` ('each' or
    'auto'). Body: ``{"mode": "each" | "auto"}`` (default 'each').

    Frontend's Approve button posts ``mode='each'``; Approve-all
    posts ``mode='auto'``; the "revoke auto" affordance posts
    ``mode='each'`` again to flip back to per-call gating without
    losing the existing approval state for the next call."""
    user_email = _require_user_email(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    mode = (body.get("mode") if isinstance(body, dict) else None) or "each"
    import plan_store

    conversation = await chat_store.get_conversation(conversation_id, user_email)
    if conversation is None:
        raise _error_404("Conversation not found")
    try:
        plan = await plan_store.mark_approved(
            conversation_id=conversation_id, approval_mode=mode,
        )
    except plan_store.PlanError as e:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": str(e)}},
        )
    return {"approved": True, "plan": plan}


@app.post("/api/chats/{conversation_id}/plan/reject")
async def api_reject_plan(conversation_id: str, request: Request):
    """Drop the plan and surface the rejection. Frontend's Reject
    button posts here; on success the user is expected to type a
    follow-up message describing the new direction (the model sees
    no plan block in its next system prompt + the user's prose, and
    recovers naturally — no synthetic system message needed)."""
    user_email = _require_user_email(request)
    import plan_store

    conversation = await chat_store.get_conversation(conversation_id, user_email)
    if conversation is None:
        raise _error_404("Conversation not found")
    deleted = await plan_store.clear_plan(conversation_id=conversation_id)
    return {"rejected": True, "deleted": deleted}


@app.patch("/api/chats/{conversation_id}/plan")
async def api_edit_plan(conversation_id: str, request: Request):
    """Replace the plan items with the user's edited list AND mark
    the plan approved with the supplied mode (implicit approve-on-
    save). Body: ``{"items": [...], "mode"?: "each" | "auto"}``.

    Distinct from `set_plan` (the MCP tool) in that this preserves
    `requires_approval=True` — the model still wanted approval; the
    user has edited + reviewed, so this revision is implicitly OK
    to proceed."""
    user_email = _require_user_email(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "Body must be a JSON object"}},
        )
    items = body.get("items")
    if not isinstance(items, list):
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "items must be a list"}},
        )
    mode = body.get("mode") or "each"
    import plan_store

    conversation = await chat_store.get_conversation(conversation_id, user_email)
    if conversation is None:
        raise _error_404("Conversation not found")
    try:
        plan = await plan_store.replace_items(
            user_email=user_email,
            conversation_id=conversation_id,
            items=items,
            approval_mode=mode,
        )
    except plan_store.PlanError as e:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": str(e)}},
        )
    return {"plan": plan}


@app.get("/sources")
async def list_sources():
    """List available knowledge base sources."""
    qdrant = get_qdrant()

    # Count PDF files available for download
    pdf_count = 0
    try:
        if os.path.exists(PAPERS_PDF_DIR):
            pdf_count = len([f for f in os.listdir(PAPERS_PDF_DIR) if f.endswith('.pdf')])
    except Exception as e:
        logger.warning("Failed to count PDFs: %s", e)

    sources = {
        "papers": {
            "name": "Scientific Papers",
            "description": "Academic papers indexed with SPECTER embeddings",
            "available": False,
            "count": 0,
            "pdf_count": pdf_count
        },
        "notion": {
            "name": "Notion Workspace",
            "description": "Team Notion pages indexed with BGE embeddings",
            "available": False,
            "count": 0
        },
        "web": {
            "name": "Web Search",
            "description": "Live web search via SearXNG",
            "available": True,
            "count": None  # Real-time, no fixed count
        }
    }

    if qdrant:
        try:
            collections = qdrant.get_collections().collections
            for coll in collections:
                if coll.name == "papers" and packs.on("corpus"):
                    info = qdrant.get_collection(coll.name)
                    sources["papers"]["available"] = True
                    sources["papers"]["count"] = info.points_count
                elif coll.name == "notion":
                    info = qdrant.get_collection(coll.name)
                    sources["notion"]["available"] = True
                    sources["notion"]["count"] = info.points_count
        except Exception as e:
            logger.exception("Failed to get collection info")

    return sources


@app.post("/retrieve", response_model=RetrieveResponse)
async def retrieve(request: RetrieveRequest):
    """
    Retrieve documents from selected knowledge bases.

    Sources:
    - papers: Scientific papers (Qdrant + SPECTER)
    - notion: Notion workspace (Qdrant + BGE)
    - web: Live web search (SearXNG)
    """
    if not request.query.strip():
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    if not request.sources:
        raise HTTPException(status_code=400, detail="At least one source must be specified")

    valid_sources = {"papers", "notion", "web"}
    invalid = set(request.sources) - valid_sources
    if invalid:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid sources: {invalid}. Valid: {valid_sources}"
        )

    # Query sources in parallel
    tasks = []
    if "papers" in request.sources:
        tasks.append(("papers", search_papers(request.query, request.top_k)))
    if "notion" in request.sources:
        tasks.append(("notion", search_notion(request.query, request.top_k)))
    if "web" in request.sources:
        tasks.append(("web", search_web(request.query, request.top_k)))

    # Execute all searches in parallel
    results = await asyncio.gather(*[t[1] for t in tasks], return_exceptions=True)

    # Combine results
    all_documents = []
    for i, (source_name, _) in enumerate(tasks):
        if isinstance(results[i], Exception):
            logger.error("%s search failed: %s", source_name, results[i])
            continue
        all_documents.extend(results[i])

    # Sort by score (highest first)
    all_documents.sort(key=lambda d: d.score, reverse=True)

    # Limit total results
    all_documents = all_documents[:request.top_k * len(request.sources)]

    return RetrieveResponse(
        query=request.query,
        documents=all_documents,
        sources_queried=request.sources
    )


# Papers, the citation graph and hybrid search.
app.include_router(paper_router, dependencies=packs.guard("paper_routes"))


# ==============================================================================
# Deep Research Endpoints
# ==============================================================================
# Past reports from the retired research queue (DECISIONS.md, 2026-11). Those jobs
# never recorded who submitted them, so no per-user ownership check is
# possible: every route is admin-only. The gateway's /api/X -> /X fallback made
# them reachable by any logged-in user, listing and serving everyone's reports.
def _legacy_dr_request_id(request_id: str) -> str:
    try:
        return str(uuid.UUID(request_id))
    except ValueError:
        raise HTTPException(status_code=404, detail={"error": {"message": "Job not found"}})


@app.get("/deepresearch/status/{request_id}", response_model=DeepResearchStatus)
async def get_deepresearch_status(request_id: str, request: Request):
    """
    Get the status of a deep research job.
    """
    await _require_admin_email(request)
    request_id = _legacy_dr_request_id(request_id)
    # First check if still in queue (not yet picked up by daemon)
    queue_file = os.path.join(DEEPRESEARCH_QUEUE_DIR, f"{request_id}.json")
    if os.path.exists(queue_file):
        try:
            with open(queue_file) as f:
                data = json.load(f)
            return DeepResearchStatus(
                request_id=request_id,
                status="queued",
                question=data.get("question", ""),
                submitted_at=data.get("submitted_at", ""),
                output_available=False,
                pdf_available=False
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to read queue file: {str(e)}")

    # Check job directory
    job_dir = os.path.join(DEEPRESEARCH_JOBS_DIR, request_id)
    status_file = os.path.join(job_dir, "status.json")

    if not os.path.exists(status_file):
        raise HTTPException(status_code=404, detail="Job not found")

    try:
        with open(status_file) as f:
            status_data = json.load(f)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read status file: {str(e)}")

    # Check for output files
    output_md = os.path.join(job_dir, "output.md")
    output_pdf = os.path.join(job_dir, "output.pdf")

    return DeepResearchStatus(
        request_id=request_id,
        job_id=status_data.get("slurm_job_id"),
        status=status_data.get("status", "unknown"),
        question=status_data.get("question", ""),
        submitted_at=status_data.get("submitted_at", ""),
        started_at=status_data.get("started_at"),
        completed_at=status_data.get("completed_at"),
        slurm_state=status_data.get("slurm_state"),
        queue_position=status_data.get("queue_position"),
        output_available=os.path.exists(output_md),
        pdf_available=os.path.exists(output_pdf),
        error=status_data.get("error")
    )


@app.get("/deepresearch/output/{request_id}")
async def get_deepresearch_output(request_id: str, request: Request,
                                  format: str = Query("md", regex="^(md|pdf)$")):
    """
    Get the output of a completed deep research job.

    Args:
        request_id: The job request ID
        format: Output format - 'md' for Markdown or 'pdf' for PDF
    """
    await _require_admin_email(request)
    request_id = _legacy_dr_request_id(request_id)
    job_dir = os.path.join(DEEPRESEARCH_JOBS_DIR, request_id)

    if not os.path.exists(job_dir):
        raise HTTPException(status_code=404, detail="Job not found")

    if format == "md":
        output_file = os.path.join(job_dir, "output.md")
        media_type = "text/markdown"
        filename = f"research_{request_id[:8]}.md"
    else:
        output_file = os.path.join(job_dir, "output.pdf")
        media_type = "application/pdf"
        filename = f"research_{request_id[:8]}.pdf"

    if not os.path.exists(output_file):
        raise HTTPException(
            status_code=404,
            detail=f"Output not available yet. The job may still be processing."
        )

    return FileResponse(output_file, media_type=media_type, filename=filename)


@app.get("/deepresearch/queue", response_model=SlurmQueueResponse)
async def get_slurm_queue(request: Request):
    """
    Get the current SLURM queue status and GPU information.

    This shows all jobs in the cluster queue and GPU usage,
    helping users understand wait times for their deep research jobs.
    """
    await _require_admin_email(request)
    if not os.path.exists(SLURM_QUEUE_FILE):
        return SlurmQueueResponse(
            total_jobs=0,
            deepresearch_jobs=0,
            queue=[],
            gpus=[],
            updated_at=None
        )

    try:
        with open(SLURM_QUEUE_FILE) as f:
            data = json.load(f)

        # Parse queue entries
        queue_entries = []
        for entry in data.get("queue", []):
            try:
                queue_entries.append(SlurmQueueEntry(**entry))
            except Exception as e:
                logger.warning("Failed to parse queue entry: %s", e)

        # Parse GPU info
        gpu_entries = []
        for gpu_data in data.get("gpus", []):
            try:
                # Handle error case
                if "error" in gpu_data and len(gpu_data) == 1:
                    gpu_entries.append(GpuInfo(
                        index=0, name="Unknown", memory_used_mb=0,
                        memory_total_mb=0, error=gpu_data["error"]
                    ))
                else:
                    # Parse processes
                    processes = [
                        GpuProcess(**proc)
                        for proc in gpu_data.get("processes", [])
                    ]
                    gpu_entries.append(GpuInfo(
                        index=gpu_data.get("index", 0),
                        name=gpu_data.get("name", "Unknown"),
                        memory_used_mb=gpu_data.get("memory_used_mb", 0),
                        memory_total_mb=gpu_data.get("memory_total_mb", 0),
                        utilization_percent=gpu_data.get("utilization_percent", 0),
                        processes=processes
                    ))
            except Exception as e:
                logger.warning("Failed to parse GPU data: %s", e)

        return SlurmQueueResponse(
            total_jobs=data.get("total_jobs", 0),
            deepresearch_jobs=data.get("deepresearch_jobs", 0),
            queue=queue_entries,
            gpus=gpu_entries,
            updated_at=data.get("updated_at")
        )
    except Exception as e:
        logger.exception("Failed to read SLURM queue file")
        return SlurmQueueResponse(
            total_jobs=0,
            deepresearch_jobs=0,
            queue=[],
            gpus=[],
            updated_at=None
        )


@app.get("/deepresearch/jobs")
async def list_deepresearch_jobs(request: Request, limit: int = Query(20, ge=1, le=100)):
    """
    List recent deep research jobs.

    Returns a summary of recent jobs with their status.
    """
    await _require_admin_email(request)
    jobs = []

    # Check queue directory for pending jobs
    if os.path.exists(DEEPRESEARCH_QUEUE_DIR):
        for filename in os.listdir(DEEPRESEARCH_QUEUE_DIR):
            if filename.endswith(".json"):
                try:
                    with open(os.path.join(DEEPRESEARCH_QUEUE_DIR, filename)) as f:
                        data = json.load(f)
                    jobs.append({
                        "request_id": data.get("request_id"),
                        "question": data.get("question", "")[:100] + "..." if len(data.get("question", "")) > 100 else data.get("question", ""),
                        "status": "queued",
                        "submitted_at": data.get("submitted_at"),
                        "completed_at": None
                    })
                except Exception:
                    pass

    # Check jobs directory for processed jobs
    if os.path.exists(DEEPRESEARCH_JOBS_DIR):
        for job_id in os.listdir(DEEPRESEARCH_JOBS_DIR):
            job_dir = os.path.join(DEEPRESEARCH_JOBS_DIR, job_id)
            status_file = os.path.join(job_dir, "status.json")
            if os.path.exists(status_file):
                try:
                    with open(status_file) as f:
                        data = json.load(f)
                    jobs.append({
                        "request_id": data.get("request_id"),
                        "question": data.get("question", "")[:100] + "..." if len(data.get("question", "")) > 100 else data.get("question", ""),
                        "status": data.get("status"),
                        "submitted_at": data.get("submitted_at"),
                        "completed_at": data.get("completed_at")
                    })
                except Exception:
                    pass

    # Sort by submitted_at descending
    jobs.sort(key=lambda x: x.get("submitted_at", ""), reverse=True)

    return jobs[:limit]


# ==============================================================================
# Startup
# ==============================================================================
@app.on_event("startup")
async def startup():
    """Initialize connections on startup."""
    print("=" * 60)
    print("MUNIN RETRIEVAL SERVICE")
    print("=" * 60)

    logger.info("Packs: %s", ", ".join(packs.active()) or "none")
    own_model.report()

    # Tools, hooks and personas come first: what is wrong with them stops the
    # start, and once the chat store is open its thread keeps the failed process
    # alive, so the container would hang instead of restarting.
    #
    # Load hooks (P2 #23). Auto-imports every hooks/*.py so module-
    # level @register decorators populate the registry. Hook
    # exceptions during import are logged but don't block startup.
    try:
        import hooks as hooks_pkg

        n_hooks = hooks_pkg.load_all()
        logger.info("Loaded %d hooks", n_hooks)
    except Exception:
        logger.exception("Failed to load hooks")

    # Extensions (MUNIN_EXTENSIONS, ADR 0005): after the core hooks, so theirs run
    # last, and before the personas, which may name an extension's tool. A broken
    # one raises and the service does not start.
    import extension_loader

    extension_loader.load_all()

    # Load persona definitions from disk
    try:
        loaded = persona_module.load_personas()
        logger.info(
            "Loaded %d personas from %s", len(loaded), persona_module.PERSONAS_DIR
        )
    except persona_module.CorePromptError:
        raise  # do not start: the model would run with half a prompt
    except Exception:
        logger.exception("Failed to load personas")

    # MCP dispatch registry consistency check (P2 #19). Catches the
    # three drift modes the old if/elif chain allowed: schema entry
    # with no executor branch, executor branch with no schema entry,
    # duplicate registration. Failure raises — internal developer
    # invariant, container restarts until fixed.
    from mcp._dispatch import verify_dispatch_registry

    verify_dispatch_registry()
    extension_loader.verify(persona_module.persona_ids())
    logger.info("MCP dispatch registry verified")

    # Initialize database connections
    logger.info("Initializing database connections...")
    qdrant = get_qdrant()
    neo4j = get_neo4j()

    # The document index and its encoders. Before the chat store, like all that can stop
    # the start: every document search would be noise, or every upload would fail.
    document_access.ensure_collection()
    for index in document_access.WRITTEN:
        database.get_doc_encoder(index.encoder)
    logger.info("Document index: %s", document_access.in_use())
    doc_ocr.report()

    # Spawn the SSE stream-registry janitor (P1 #10). Drops streams
    # that have been done > 60s so the in-memory log doesn't grow
    # unbounded.
    stream_registry_module.registry.start_janitor()

    # Initialize chat persistence (SQLite)
    try:
        await chat_store.init_db()
        logger.info("Chat store initialized at %s", chat_store.CHATS_DB_PATH)
        by_address = await chat_store.users_keyed_by_address()
        if by_address:
            logger.warning(
                "%d user(s) have chats stored under an e-mail address. After an "
                "upgrade from v1.0.0, run scripts/upgrade.sh: until then these people "
                "do not see them. Expected for scripts that send only an address.",
                by_address)
    except Exception:
        logger.exception("Failed to initialize chat store")
    await user_blocks.load()

    # Records for documents from before the table. The start does not wait: a
    # document without a record belongs to whoever it belonged to before.
    app.state.documents_backfill = document_access.start_backfill()

    # §28 Sprint B: payload indexes on the `papers` collection so
    # contributor/topic filters on paper_search don't do full scans.
    # Qdrant create_payload_index raises if the index already exists;
    # we swallow and move on so repeated starts are idempotent.
    try:
        qd = get_qdrant() if packs.has("paper_indexes") else None
        if qd is not None:
            from qdrant_client.http import models as qm
            for key, schema in (
                ("contributors[].group_slug", qm.PayloadSchemaType.KEYWORD),
                ("contributors[].username", qm.PayloadSchemaType.KEYWORD),
                ("contributors[].email", qm.PayloadSchemaType.KEYWORD),
                ("topic_slug", qm.PayloadSchemaType.KEYWORD),
                ("cluster_id", qm.PayloadSchemaType.INTEGER),
            ):
                try:
                    qd.create_payload_index(
                        collection_name=database.PAPERS_COLLECTION,
                        field_name=key,
                        field_schema=schema,
                    )
                except Exception:
                    pass  # already exists or collection not present yet
    except Exception as e:
        logger.warning("Failed to ensure papers payload indexes: %s", e)

    # P1 #11: pull contributors.yml from the VPS auth service. The
    # auth DB is the source of truth; we mirror its YAML projection
    # to CONTRIBUTORS_CONFIG every CONTRIBUTORS_SYNC_INTERVAL_SECS
    # so the existing mtime-watch in _load_contributors() picks up
    # changes without a restart.
    try:
        import contributors_sync

        if packs.has("contributors_sync"):
            contributors_sync.start_sync_task()
    except Exception:
        logger.exception("Failed to start contributors_sync")

    # Eager-load embedding models so /api/status reflects real
    # readiness instead of "unavailable" (which used to mean
    # either failed-to-load or lazy-not-yet-called — confusing
    # both operators and the dashboard). Each model is wrapped
    # individually so a single failure doesn't block the other.
    logger.info("Loading embedding models (this may take a moment)...")
    if packs.has("paper_encoders"):
        try:
            get_specter()
        except Exception:
            logger.exception("SPECTER preload failed")
        try:
            # Preload the ACTIVE paper encoder (BGE-large when PAPER_ENCODER=bge-large;
            # a no-op alias of SPECTER otherwise).
            database.get_paper_encoder()
        except Exception:
            logger.exception("paper encoder preload failed")

        # Encoder and collection are a pair. A half-flip is a dimension mismatch
        # that makes every paper search fail at query time, so fail the boot
        # instead of serving a broken corpus. Deliberately NOT wrapped in
        # try/except: the raise is the point.
        database.verify_paper_space()
    try:
        get_bge()
    except Exception:
        logger.exception("BGE preload failed")

    logger.info(
        "Service ready (qdrant=%s neo4j=%s searxng=%s vllm=%s)",
        f"{QDRANT_HOST}:{QDRANT_PORT}" + (" [OK]" if qdrant else " [UNAVAILABLE]"),
        NEO4J_URI + (" [OK]" if neo4j else " [UNAVAILABLE]"),
        SEARXNG_URL,
        VLLM_URL,
    )
    print("\n" + "=" * 60)
    print("Service ready!")
    print("=" * 60)
    print(f"  Qdrant:  {QDRANT_HOST}:{QDRANT_PORT} {'[OK]' if qdrant else '[UNAVAILABLE]'}")
    print(f"  Neo4j:   {NEO4J_URI} {'[OK]' if neo4j else '[UNAVAILABLE]'}")
    print(f"  SearXNG: {SEARXNG_URL}")
    print(f"  vLLM:    {VLLM_URL}")
    import llm_roles
    import personas as _personas
    _scope = llm_roles.orchestrator_config().personas
    _unknown = sorted(p for p in (_scope or ()) if _personas.get_persona(p) is None)
    if _unknown:
        raise RuntimeError(f"MUNIN_ROLE_ORCHESTRATOR_PERSONAS names unknown profile(s) {_unknown}")
    _mapped = {r: d for r, d in llm_roles.describe().items() if not llm_roles.llm_for(r).is_default}
    print("  Roles:   " + ("; ".join(f"{r} -> {d}" for r, d in _mapped.items())
                           if _mapped else "all on the default backbone"))
    print("=" * 60)
    print("\nEndpoints:")
    print("  Core:")
    print("    GET  /health                    - Health check")
    print("    GET  /sources                   - List knowledge sources")
    print("    POST /retrieve                  - RAG retrieval")
    print("  MCP (Model Context Protocol):")
    print("    GET  /mcp/sse                   - SSE endpoint (Open WebUI)")
    print("    POST /mcp/messages              - JSON-RPC messages")
    print("    POST /mcp/call                  - REST tool execution")
    print("    GET  /mcp/tools                 - List available tools")
    if packs.on("corpus"):
        print("  Citation Graph:")
        print("    GET  /citations/{doi}           - Papers citing a paper")
        print("    GET  /references/{doi}          - Papers cited by a paper")
        print("    GET  /author/{name}/papers      - Papers by author")
        print("    GET  /co-authors/{id}           - Co-author network")
        print("    GET  /graph/stats               - Graph statistics")
        print("  PDF Downloads:")
        print("    GET  /paper/{doi}/pdf           - Download paper PDF")
        print("    GET  /paper/{doi}/pdf/exists    - Check PDF availability")
        print("  Hybrid Search:")
        print("    POST /search/hybrid             - Vector + citation search")
        print("    POST /search/similar-by-authors - Papers by same authors")
        print("    GET  /paper/{doi}/enriched      - Paper with citation metadata")
    print("=" * 60)


# ============================================================================
# ADMIN METRICS PROXY (2026-06-02)
# ============================================================================
# Forwards PromQL queries from the webui Admin panel -> Metrics tab to
# the Prometheus container next door. Gated by checking that the
# caller (user_key.role_subject) has role=admin via the auth service's
# /admin/check-role. See metrics_proxy.py for the
# wire details.


async def _require_admin_email(request: Request) -> str:
    """Verify that the caller has the admin role. Returns the user key, or
    the address of a caller without one, on success; raises HTTPException on missing header / unknown user /
    non-admin role / proxy not configured."""
    if not metrics_proxy.is_configured():
        raise HTTPException(
            status_code=503,
            detail={"error": {"message": "Metrics proxy not configured (KB_GATE_TOKEN unset)"}},
        )
    subject = role_subject(request.headers)
    if not subject:
        raise HTTPException(
            status_code=401,
            detail={"error": {"message": "Missing X-Munin-User or X-Munin-Email header"}},
        )
    try:
        async with httpx.AsyncClient() as client:
            role = await metrics_proxy.lookup_role(client, subject)
    except httpx.HTTPError as e:
        raise HTTPException(
            status_code=502,
            detail={"error": {"message": f"auth role lookup failed: {e}"}},
        )
    if role != "admin":
        raise HTTPException(
            status_code=403,
            detail={"error": {"message": "Admin role required"}},
        )
    return subject


# Weekly chat review, read-only (review_routes.py; REVIEW-LOOP-PLAN.md).
# Mounted here because it shares the Metrics tab's admin check.
from review_routes import router as review_router  # noqa: E402
from fastapi import Depends as _Depends  # noqa: E402
app.include_router(review_router, dependencies=[_Depends(_require_admin_email)])

# Munin jobs admin (all users' jobs, limits, pause); the same admin check.
from jobs_admin_routes import router as jobs_admin_router  # noqa: E402
app.include_router(jobs_admin_router, dependencies=[_Depends(_require_admin_email)])


@app.post("/api/admin/metrics/query")
async def api_admin_metrics_query(request: Request):
    """Proxy a Prometheus instant query.

    Body (JSON):
        {"query": "<promql>", "time": "<rfc3339>"?}

    Returns Prometheus's raw response body. Errors are forwarded as
    JSONResponse with the upstream status code so the frontend can
    distinguish auth failures from query syntax errors."""
    await _require_admin_email(request)
    body = await request.json()
    query = (body.get("query") or "").strip()
    if not query:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "`query` is required"}},
        )
    time_param = body.get("time") or None
    try:
        async with httpx.AsyncClient() as client:
            return JSONResponse(
                await metrics_proxy.query_instant(client, query, time_param)
            )
    except httpx.HTTPStatusError as e:
        return JSONResponse(
            {"error": {"message": e.response.text[:500]}},
            status_code=e.response.status_code,
        )
    except httpx.HTTPError as e:
        raise HTTPException(
            status_code=502,
            detail={"error": {"message": f"prometheus unreachable: {e}"}},
        )


@app.post("/api/admin/metrics/query_range")
async def api_admin_metrics_query_range(request: Request):
    """Proxy a Prometheus range query.

    Body (JSON):
        {"query": "<promql>", "start": "<rfc3339>", "end": "<rfc3339>", "step": "15s"}
    """
    await _require_admin_email(request)
    body = await request.json()
    query = (body.get("query") or "").strip()
    start = (body.get("start") or "").strip()
    end = (body.get("end") or "").strip()
    step = (body.get("step") or "").strip()
    missing = [k for k, v in (("query", query), ("start", start),
                              ("end", end), ("step", step)) if not v]
    if missing:
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": f"missing fields: {', '.join(missing)}"}},
        )
    try:
        async with httpx.AsyncClient() as client:
            return JSONResponse(
                await metrics_proxy.query_range(client, query, start, end, step)
            )
    except httpx.HTTPStatusError as e:
        return JSONResponse(
            {"error": {"message": e.response.text[:500]}},
            status_code=e.response.status_code,
        )
    except httpx.HTTPError as e:
        raise HTTPException(
            status_code=502,
            detail={"error": {"message": f"prometheus unreachable: {e}"}},
        )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
