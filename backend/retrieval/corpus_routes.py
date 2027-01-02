"""Routes of the shared corpus as a whole: the knowledge map, tags and paper ingest.

Moved out of main.py as they were (core slice E2), and included where they stood.
Without the corpus pack they answer 404 (packs.py); the upload service then keeps its
files and tries again later.
"""

import asyncio
import json
import logging
import os
import secrets
import shutil
import uuid
from datetime import datetime, timezone
from typing import Dict, Optional

import yaml
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse

import database  # for the runtime-configurable PAPERS_COLLECTION
import tag_browse  # shared by /api/tags browse and the browse_tag_papers MCP tool
from database import PAPERS_PDF_DIR, get_qdrant

logger = logging.getLogger(__name__)
router = APIRouter()


# ==============================================================================
# Embedding Map (/api/embedding_map) — §15
# ==============================================================================
EMBEDDING_MAP_PATH = os.getenv(
    "EMBEDDING_MAP_PATH", "/knowledge/embedding_map.json"
)


@router.get("/api/embedding_map")
async def api_embedding_map():
    """Serve the flat JSON produced by scripts/knowledge/build_embedding_map.py.

    Returns 404 with the standard error envelope if the map hasn't been
    built yet (first-run state before the nightly timer fires).
    """
    if not os.path.isfile(EMBEDDING_MAP_PATH):
        raise HTTPException(
            status_code=404,
            detail={"error": {"message": "Embedding map not yet built"}},
        )
    return FileResponse(EMBEDDING_MAP_PATH, media_type="application/json")



@router.get("/api/tags/{kind}/{slug}/papers")
async def api_tag_papers(
    kind: str,
    slug: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    sort: str = Query("year_desc", pattern="^(year_desc|year_asc|upload_desc)$"),
):
    """Paginated list of papers matching a tag.

    Unlike `paper_search`, this is a **browse** view - no ranking, no
    query embedding, ordered by metadata (year descending by default).
    Used by the knowledge browser page in the frontend, and by the
    `browse_tag_papers` MCP tool, which shares the implementation in
    `tag_browse.py` so the model and the UI can never disagree about
    what is in a collection.

    `kind` is one of `topic` / `group` / `contributor`; `slug` is the
    value (topic_slug, research_group slug, or username). Returns
    small paper stubs (title/doi/year/authors/contributors/topic/
    download_url). Clients paginate with `offset` + `limit`.
    """
    try:
        return tag_browse.browse_tag_papers(
            kind=kind, slug=slug, offset=offset, limit=limit, sort=sort
        )
    except tag_browse.TagBrowseError as e:
        raise HTTPException(
            status_code=e.status, detail={"error": {"message": str(e)}}
        )


def _dedup_contributor_people(known: dict[str, dict]) -> list[dict]:
    """Collapse the email-keyed contributors map into distinct people.

    `_load_contributors` keys by email, so a multi-email person appears
    once per address. Returns one record per person:
    ``{"emails": set[str], "entry": dict}``.
    """
    people: dict[int, dict] = {}
    for addr, entry in known.items():
        p = people.setdefault(id(entry), {"emails": set(), "entry": entry})
        if addr:
            p["emails"].add(addr)
    return list(people.values())


def _build_group_contributor_lists(
    people: list[dict],
    group_counts: dict[str, int],
    contributor_counts: dict[str, int],
) -> tuple[list[dict], list[dict]]:
    """Assemble the /api/tags ``groups`` and ``contributors`` lists.

    Groups dedup by slug; the contributor mention list dedups by username.
    The two are INDEPENDENT — contributor collection used to be nested
    under the group dedup, which silently dropped any contributor sharing
    a research group with another. Both lists are sorted by paper_count
    descending.
    """
    groups: list[dict] = []
    contributors: list[dict] = []
    seen_groups: set[str] = set()
    seen_contributors: set[str] = set()
    for p in people:
        entry = p["entry"]
        slug = (entry.get("research_group") or "").strip()
        if slug and slug not in seen_groups:
            seen_groups.add(slug)
            groups.append({
                "slug": slug,
                "display_name": entry.get("research_group_display_name") or slug,
                "paper_count": group_counts.get(slug, 0),
            })
        username = entry.get("username")
        if username and username not in seen_contributors:
            seen_contributors.add(username)
            contributors.append({
                "username": username,
                "display_name": entry.get("display_name") or username,
                "group_slug": slug,
                "paper_count": contributor_counts.get(username, 0),
            })
    groups.sort(key=lambda g: -g["paper_count"])
    contributors.sort(key=lambda c: -c["paper_count"])
    return groups, contributors


@router.get("/api/tags")
async def api_tags():
    """Tag autocomplete catalog for the chat composer (§28 Sprint B).

    Returns three families:

    - `topics`: distinct `{slug, label, paper_count}` from the §15
      embedding map. Noise/unclustered bucket is omitted.
    - `groups`: one entry per research group in `contributors.yml`,
      `paper_count` counted from Qdrant via distinct paper IDs whose
      payload `contributors[].group_slug` matches.
    - `contributors`: individual uploaders that have a `username`, for
      the `#@username` mention shortcut. This is intentionally a subset
      (only mentionable people), so it is NOT a contributor headcount.
    - `contributor_count`: distinct contributors (by email) with at
      least one paper in the KB. This is the "Contributors" stat the
      knowledge overview shows.

    No auth — tag names are public (the model already sees them in
    search results).
    """
    topics: list[dict] = []
    if os.path.isfile(EMBEDDING_MAP_PATH):
        try:
            with open(EMBEDDING_MAP_PATH, encoding="utf-8") as f:
                emb_map = json.load(f)
            for cluster in emb_map.get("clusters", []) or []:
                slug = cluster.get("slug")
                if not slug or slug == "unclustered":
                    continue
                topics.append({
                    "slug": slug,
                    "label": cluster.get("label"),
                    "paper_count": cluster.get("size", 0),
                })
            topics.sort(key=lambda t: -t["paper_count"])
        except (OSError, json.JSONDecodeError):
            pass

    known = _load_contributors()
    people = _dedup_contributor_people(known)

    # Count papers per group/username via Qdrant. Uses payload filters; a
    # missing payload index just makes the scan slower, not wrong (we
    # lazy-create the indexes at startup; see `_ensure_contributor_indexes`).
    qdrant = get_qdrant()
    group_counts: dict[str, int] = {}
    contributor_counts: dict[str, int] = {}
    # Distinct contributors with >= 1 paper in the KB, matched by their
    # indexed `contributors[].email`. This is the "Contributors" stat the
    # knowledge overview shows (people who actually contributed), as opposed
    # to the username-keyed mention list below.
    contributor_count = 0
    if qdrant is not None:
        try:
            from qdrant_client.http import models as qm

            for slug in {
                (p["entry"].get("research_group") or "").strip()
                for p in people
            }:
                if not slug:
                    continue
                try:
                    res = qdrant.count(
                        collection_name=database.PAPERS_COLLECTION,
                        count_filter=qm.Filter(must=[
                            qm.FieldCondition(
                                key="contributors[].group_slug",
                                match=qm.MatchValue(value=slug),
                            )
                        ]),
                        exact=True,
                    )
                    group_counts[slug] = getattr(res, "count", 0)
                except Exception:
                    group_counts[slug] = 0

            for p in people:
                entry = p["entry"]
                username = entry.get("username")
                if username:
                    try:
                        res = qdrant.count(
                            collection_name=database.PAPERS_COLLECTION,
                            count_filter=qm.Filter(must=[
                                qm.FieldCondition(
                                    key="contributors[].username",
                                    match=qm.MatchValue(value=username),
                                )
                            ]),
                            exact=True,
                        )
                        contributor_counts[username] = getattr(res, "count", 0)
                    except Exception:
                        contributor_counts[username] = 0

                emails = [e for e in p["emails"] if e]
                if emails:
                    try:
                        res = qdrant.count(
                            collection_name=database.PAPERS_COLLECTION,
                            count_filter=qm.Filter(should=[
                                qm.FieldCondition(
                                    key="contributors[].email",
                                    match=qm.MatchValue(value=e),
                                )
                                for e in emails
                            ]),
                            exact=True,
                        )
                        if getattr(res, "count", 0) > 0:
                            contributor_count += 1
                    except Exception:
                        pass
        except Exception as e:
            logger.warning("tag catalog Qdrant counts failed: %s", e)

    groups, contributors = _build_group_contributor_lists(
        people, group_counts, contributor_counts
    )

    return {
        "topics": topics,
        "groups": groups,
        "contributors": contributors,
        "contributor_count": contributor_count,
    }


# ==============================================================================
# Admin Ingest (/api/admin/ingest) — §28
#
# Accepts a single PDF from the VPS-side hook_service (upload.muninai.org →
# tusd → hook_service → POST /api/admin/ingest over the autossh tunnel),
# looks up the uploader against contributors.yml, drops the file into
# pdf/inbox/ with a sidecar, and invokes paper_pipeline.py --single
# synchronously. Returns 200 only after the paper is fully indexed.
# ==============================================================================
ADMIN_INGEST_TOKEN = os.getenv("ADMIN_INGEST_TOKEN", "")
CONTRIBUTORS_CONFIG_PATH = os.getenv(
    "CONTRIBUTORS_CONFIG", "/app/config/contributors.yml"
)
PAPER_PIPELINE_SCRIPT = os.getenv(
    "PAPER_PIPELINE_SCRIPT", "/app/pipeline/paper_pipeline.py"
)
PAPERS_INBOX_DIR = os.path.join(PAPERS_PDF_DIR, "inbox")
# Quarantine sidesteps — PDFs that finished the pipeline but weren't
# usable (quality filter, duplicate DOI, non-research content) land in
# SKIPPED_DIR; PDFs where the pipeline crashed/timed out land in
# FAILED_DIR. Both directories keep the file + sidecar + a small
# skip_info.json for auditing. Keeps /inbox/ clean and makes it
# trivial to `ls pdf/skipped/` to see what didn't make it.
PAPERS_SKIPPED_DIR = os.path.join(PAPERS_PDF_DIR, "skipped")
PAPERS_FAILED_DIR = os.path.join(PAPERS_PDF_DIR, "failed")
# paper_pipeline.py --watch looks at THIS directory for marker files
# matching a PDF's basename; if one exists, it skips that PDF. We
# write one here on successful /api/admin/ingest so the new
# pipeline-daemon doesn't re-ingest papers the admin-ingest path
# just handled.
PAPERS_PROCESSED_MARKER_DIR = os.getenv(
    "PAPERS_PROCESSED_DIR", "/papers-processed"
)
PIPELINE_TIMEOUT_SECS = int(os.getenv("PIPELINE_TIMEOUT_SECS", "600"))

# Max concurrent /api/admin/ingest pipelines. GROBID has 10 engine
# slots (grobid.yaml: concurrency: 10) so we cap at 4 by default,
# leaving 6 engines headroom for the watcher (--workers 2) plus
# ad-hoc test calls. Without this cap a VPS-side hook + cron
# combination forked 37+ paper_pipeline subprocesses simultaneously,
# saturating GROBID's pool and producing sustained 503s
# (2026-04-23 incident).
INGEST_CONCURRENCY = int(os.getenv("INGEST_CONCURRENCY", "4"))
# How long to wait for a free slot before rejecting with 503.
# Fast-fail keeps the VPS-side cron retry from accumulating
# in-flight HTTP connections; the cron picks the file up next pass.
INGEST_ACQUIRE_TIMEOUT_SECS = float(os.getenv("INGEST_ACQUIRE_TIMEOUT_SECS", "5"))
_ingest_semaphore: Optional[asyncio.Semaphore] = None


def _get_ingest_semaphore() -> asyncio.Semaphore:
    """Lazy-init so the semaphore binds to the running event loop
    instead of the import-time absence of one."""
    global _ingest_semaphore
    if _ingest_semaphore is None:
        _ingest_semaphore = asyncio.Semaphore(INGEST_CONCURRENCY)
    return _ingest_semaphore


def _doi_from_upload_filename(name: Optional[str]) -> Optional[str]:
    """Extract a DOI from the uploader's original filename when it
    follows the `doi_<doi>.pdf` convention used by the crawler.

    Mirrors paper_pipeline._extract_doi_from_filename (doi_filename.decode)
    so uploaded PDFs whose user named them that way can feed the same
    filename-DOI-authoritative path that protects crawler downloads
    against GROBID picking up a citation DOI. Returns None when the
    filename doesn't match the convention, and also when it is ambiguous:
    the name maps `/` (and `:`) to `_`, so with more than one `_` after
    the prefix the original DOI cannot be read back. The old decode
    restored only the first `_` and handed the pipeline a DOI that does
    not exist; those uploads now take the GROBID path and its title-based
    DOI recovery instead.
    """
    if not name:
        return None
    base = os.path.basename(name)
    if not base.startswith("doi_"):
        return None
    doi_part = base[4:]
    if doi_part.endswith(".pdf"):
        doi_part = doi_part[:-4]
    if not doi_part.startswith("10."):
        return None
    idx = 3
    while idx < len(doi_part) and doi_part[idx].isdigit():
        idx += 1
    if idx < len(doi_part) and doi_part[idx] == "_":
        suffix = doi_part[idx + 1:]
        if suffix and "_" not in suffix:
            return doi_part[:idx] + "/" + suffix
    return None


def _quarantine_inbox_paper(
    inbox_pdf: str,
    sidecar_path: str,
    dest_dir: str,
    skip_info: dict,
) -> None:
    """Move a stuck inbox paper + its sidecar to a quarantine dir and
    write a companion skip_info.json. Best-effort: logs and swallows
    failures so the caller's error path isn't clobbered by a
    secondary move-error. Idempotent across retries — same UUID
    overwrites."""
    try:
        os.makedirs(dest_dir, exist_ok=True)
        uuid_stem = os.path.splitext(os.path.basename(inbox_pdf))[0]
        dest_pdf = os.path.join(dest_dir, f"{uuid_stem}.pdf")
        dest_sidecar = os.path.join(dest_dir, f"{uuid_stem}.contributor.json")
        dest_info = os.path.join(dest_dir, f"{uuid_stem}.skip_info.json")
        if os.path.isfile(inbox_pdf):
            shutil.move(inbox_pdf, dest_pdf)
        if os.path.isfile(sidecar_path):
            shutil.move(sidecar_path, dest_sidecar)
        with open(dest_info, "w", encoding="utf-8") as f:
            json.dump(skip_info, f, indent=2)
    except OSError as e:
        logger.warning("quarantine move failed (%s): %s", dest_dir, e)

_contributors_cache: Optional[dict[str, dict]] = None
_contributors_cache_mtime: float = 0.0


def _load_contributors() -> dict[str, dict]:
    """Parse contributors.yml, keyed by lowercased email. Auto-reloads
    when the YAML file's mtime changes so editing the allowlist doesn't
    require a container restart.

    Each entry may declare its email(s) in EITHER form:

        - email: alice@x        # single-email entry (one person)

        - emails:               # multi-email entry (several aliases
            - bob@x             # / a shared lab account; all map to
            - bob@y.de          # the same contributor identity)

    Multiple PEOPLE in one research group should be separate entries
    that share the same `research_group` slug (preserves per-person
    attribution while keeping `#group` filtering correct).
    """
    global _contributors_cache, _contributors_cache_mtime
    try:
        mtime = os.path.getmtime(CONTRIBUTORS_CONFIG_PATH)
    except OSError:
        return {}
    if _contributors_cache is not None and mtime == _contributors_cache_mtime:
        return _contributors_cache
    try:
        with open(CONTRIBUTORS_CONFIG_PATH, encoding="utf-8") as f:
            doc = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as e:
        logger.warning("contributors.yml unreadable: %s", e)
        return {}
    out: dict[str, dict] = {}
    for entry in doc.get("contributors", []) or []:
        # Collect every email this entry claims (both forms allowed).
        addrs: list[str] = []
        single = entry.get("email")
        if isinstance(single, str) and single.strip():
            addrs.append(single.strip().lower())
        listed = entry.get("emails")
        if isinstance(listed, list):
            for a in listed:
                if isinstance(a, str) and a.strip():
                    addrs.append(a.strip().lower())
        for addr in addrs:
            if addr in out:
                logger.warning(
                    "contributors.yml: duplicate email %r, later entry wins (%r)",
                    addr,
                    entry.get("display_name"),
                )
            out[addr] = entry
    _contributors_cache = out
    _contributors_cache_mtime = mtime
    return out


def _require_admin_token(request: Request) -> None:
    if not ADMIN_INGEST_TOKEN:
        raise HTTPException(
            status_code=503,
            detail={"error": {"message": "Admin ingest not configured (ADMIN_INGEST_TOKEN unset)"}},
        )
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail={"error": {"message": "Missing bearer token"}},
        )
    if not secrets.compare_digest(header[7:], ADMIN_INGEST_TOKEN):
        raise HTTPException(
            status_code=401,
            detail={"error": {"message": "Invalid admin token"}},
        )


@router.post("/api/admin/ingest")
async def api_admin_ingest(
    request: Request,
    file: UploadFile = File(...),
    email: str = Form(...),
    filename: Optional[str] = Form(None),
    upload_time: Optional[str] = Form(None),
):
    """Shared-corpus ingest for files arriving from upload.muninai.org.

    Synchronous: returns 200 only after the pipeline has fully processed
    the PDF (GROBID → CrossRef → SPECTER → Qdrant `papers` + Neo4j).

    Concurrency-capped: at most ``INGEST_CONCURRENCY`` (default 4)
    pipeline subprocesses run in parallel. Over-cap requests fail
    fast with 503 + Retry-After so the VPS-side cron can retry next
    pass instead of stacking up subprocess fork bombs that saturate
    GROBID's engine pool (2026-04-23 incident).
    """
    _require_admin_token(request)

    email = (email or "").strip().lower()
    if not email:
        raise HTTPException(
            status_code=400, detail={"error": {"message": "email is required"}}
        )

    sem = _get_ingest_semaphore()
    try:
        await asyncio.wait_for(
            sem.acquire(), timeout=INGEST_ACQUIRE_TIMEOUT_SECS
        )
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=503,
            detail={
                "error": {
                    "message": (
                        f"Ingest pipeline saturated "
                        f"(>= {INGEST_CONCURRENCY} concurrent jobs). "
                        f"Retry after the cooldown."
                    )
                }
            },
            headers={"Retry-After": "60"},
        )

    try:
        return await _api_admin_ingest_inner(
            request=request,
            file=file,
            email=email,
            filename=filename,
            upload_time=upload_time,
        )
    finally:
        sem.release()


async def _api_admin_ingest_inner(
    request: Request,
    file: UploadFile,
    email: str,
    filename: Optional[str],
    upload_time: Optional[str],
):
    contents = await file.read()
    if not contents or not contents.startswith(b"%PDF"):
        raise HTTPException(
            status_code=400,
            detail={"error": {"message": "File is empty or not a PDF"}},
        )

    os.makedirs(PAPERS_INBOX_DIR, exist_ok=True)
    inbox_id = uuid.uuid4().hex[:16]
    inbox_pdf = os.path.join(PAPERS_INBOX_DIR, f"{inbox_id}.pdf")
    sidecar_path = os.path.join(PAPERS_INBOX_DIR, f"{inbox_id}.contributor.json")
    with open(inbox_pdf, "wb") as f:
        f.write(contents)

    # Resolve uploader against the allowlist. Unknown emails still
    # ingest (per USER-DOCUMENTS-ANSWERS §4) — they land with
    # research_group="unknown" and no display name.
    known = _load_contributors().get(email)
    sidecar_payload = {
        "contributor_email": email,
        "contributor_username": (known or {}).get("username"),
        "contributor_display_name": (known or {}).get("display_name"),
        "research_group": (known or {}).get("research_group") or "unknown",
        "research_group_display_name": (known or {}).get("research_group_display_name"),
        "uploaded_at": upload_time or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "original_filename": filename,
    }
    # Stage 1.5: if the user uploaded a `doi_*.pdf`-named file, hand
    # the parsed DOI to the pipeline so it can be used as the
    # authoritative source instead of relying on GROBID extraction
    # (which is what produces the LIGPLOT/JSTOR-style splices).
    filename_doi_hint = _doi_from_upload_filename(filename)
    if filename_doi_hint:
        sidecar_payload["filename_doi_hint"] = filename_doi_hint
    with open(sidecar_path, "w", encoding="utf-8") as f:
        json.dump(sidecar_payload, f)

    # Run the pipeline synchronously. Pipeline auto-detects the sidecar.
    # Phase B (2026-05-13): pass --ingest-path upload so paper_pipeline.py
    # stamps the state sidecar with the correct provenance. The pipeline
    # subprocess itself handles the PDF move + Qdrant pdf_path update +
    # processed-marker write via _process_and_dispose; this endpoint
    # parses the resulting "[DISPOSE] {...}" line from stdout to build
    # the HTTP response.
    pipeline_env = {**os.environ}
    try:
        proc = await asyncio.create_subprocess_exec(
            "python3",
            PAPER_PIPELINE_SCRIPT,
            "--single",
            inbox_pdf,
            "--ingest-path", "upload",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=pipeline_env,
        )
        try:
            stdout_bytes, _ = await asyncio.wait_for(
                proc.communicate(), timeout=PIPELINE_TIMEOUT_SECS
            )
        except asyncio.TimeoutError:
            proc.kill()
            _quarantine_inbox_paper(
                inbox_pdf,
                sidecar_path,
                PAPERS_FAILED_DIR,
                {
                    "outcome": "timeout",
                    "reason": f"Pipeline timed out after {PIPELINE_TIMEOUT_SECS}s",
                    "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "email": email,
                    "group_slug": sidecar_payload["research_group"],
                    "original_filename": filename,
                },
            )
            raise HTTPException(
                status_code=504,
                detail={"error": {"message": f"Pipeline timed out after {PIPELINE_TIMEOUT_SECS}s"}},
            )
    except FileNotFoundError as e:
        raise HTTPException(
            status_code=500,
            detail={"error": {"message": f"Pipeline script not found: {e}"}},
        )

    full_stdout = stdout_bytes.decode("utf-8", errors="replace")
    tail = full_stdout[-2000:]
    if proc.returncode != 0:
        _quarantine_inbox_paper(
            inbox_pdf,
            sidecar_path,
            PAPERS_FAILED_DIR,
            {
                "outcome": "pipeline_error",
                "reason": f"Pipeline exited {proc.returncode}",
                "returncode": proc.returncode,
                "log_tail": tail,
                "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "email": email,
                "group_slug": sidecar_payload["research_group"],
                "original_filename": filename,
            },
        )
        raise HTTPException(
            status_code=500,
            detail={"error": {"message": f"Pipeline exited {proc.returncode}", "log_tail": tail}},
        )

    # Phase B (2026-05-13): the subprocess prints "[DISPOSE] {...}"
    # as its last meaningful line with the result of
    # _process_and_dispose. That's the authoritative outcome — PDF
    # is already at its final location, the state sidecar is
    # written, Qdrant has the pdf_path + state mirror. We just parse
    # the line and build the response.
    dispose: Optional[Dict] = None
    for line in reversed(full_stdout.splitlines()):
        line = line.strip()
        if line.startswith("[DISPOSE]"):
            try:
                dispose = json.loads(line.split(" ", 1)[1])
            except (IndexError, json.JSONDecodeError):
                dispose = None
            break

    if dispose is None:
        # Subprocess exited 0 but didn't emit a [DISPOSE] line. Could
        # be an old paper_pipeline.py that predates Phase B, or the
        # disposal helper threw before printing. Fall back to the
        # legacy quarantine-to-failed for safety; the inbox PDF still
        # exists in this branch (dispose would have moved it).
        if os.path.isfile(inbox_pdf):
            _quarantine_inbox_paper(
                inbox_pdf,
                sidecar_path,
                PAPERS_FAILED_DIR,
                {
                    "outcome": "pipeline_no_dispose_line",
                    "reason": "Pipeline did not emit a [DISPOSE] result line",
                    "log_tail": tail,
                    "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "email": email,
                    "group_slug": sidecar_payload["research_group"],
                    "original_filename": filename,
                },
            )
        raise HTTPException(
            status_code=500,
            detail={"error": {"message": "Pipeline produced no [DISPOSE] result", "log_tail": tail}},
        )

    # Inbox sidecar is moved alongside the PDF by dispose. If it's
    # still here (e.g. dispose failed to move it), clean up.
    try:
        if os.path.isfile(sidecar_path):
            os.remove(sidecar_path)
    except OSError:
        pass

    state = dispose.get("state", "quarantine")
    if state != "live":
        return {
            "status": "skipped",
            "reason": "; ".join(dispose.get("quarantine_reasons") or ["unknown"]),
            "log_tail": tail,
            "quarantined_to": os.path.dirname(dispose.get("final_pdf_path", "")) or "quarantine",
        }

    return {
        "status": "ingested",
        "doi": dispose.get("doi"),
        "final_pdf_path": dispose.get("final_pdf_path"),
        "contributor": {
            "email": email,
            "group_slug": sidecar_payload["research_group"],
            "known": known is not None,
        },
    }
