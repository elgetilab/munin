"""The broker's HTTP API on its unix socket (section 1.3 and section 4 with
the ``/api`` prefix removed). Every /jobs route is keyed by X-Munin-User:
another user's job answers 404 ``job_not_found``, never 403."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import mimetypes
import os
import re
import secrets
import stat
import unicodedata
import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Any, AsyncIterator, Iterator, Optional
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, limits
from .clock import Clock
from .config import OVERRIDABLE, JobsConfig
from .db import Conflict, Store
from .errors import JobError, files_expired, invalid, not_found, wrong_state
from .jobdir import JobDirs
from .load import ClusterLoadCache
from .mail import Mailer
from .models import (
    ACTIVE_STATES, ENDED_STATES, ENTRY_EXTENSIONS, AdminJobList, AdminJobsStatus, CreateJobRequest,
    DeleteFileResult, ImageInfo, JobFile, JobFileList, JobList, JobOptions, JobsSettings, JobsSettingsPatch,
    JobUsageCounts, JobUserList, LimitOverrides, LogChunk, NodeStatus, PoolReleaseResult, PoolStatus, Resources,
    UpdateJobRequest, UpdateUserJobSettings, UploadResult, UserJobSettings, iso,
)
from .paths import file_size, open_dir, open_file_read, split_rel, split_wire_read, walk_files, check_entry
from .poller import Poller
from .product import PRODUCT
from .service import Broker
from .slurm import BackendError, SlurmBackend

log = logging.getLogger("munin-jobs")

MAX_LIST_FILES = 5000
INLINE_TYPES = {"text/plain", "text/csv", "image/png", "image/jpeg", "image/svg+xml"}
_USER_KEY = re.compile(r"^[A-Za-z0-9._@+-]{1,200}$")
_CHUNK = 1024 * 1024


# ── helpers ─────────────────────────────────────────────────────────────────

def _user(request: Request) -> tuple[str, str]:
    key = (request.headers.get("x-munin-user") or "").strip()
    if not key or not _USER_KEY.fullmatch(key):
        raise JobError(401, "unauthorized", f"Sign in to use {PRODUCT.name} jobs.")
    email = (request.headers.get("x-munin-email") or "").strip()
    if len(email) > 320 or any(ord(ch) < 32 for ch in email):
        email = ""
    return key, email


def _mail_to(key: str, email: str, before: str) -> str:
    """Where a job's mail goes. A caller that sends no address keeps the one from
    before, but not a user from a host (ADR 0016): there none means none, and the
    old one may be somebody else's by now."""
    return email if key.startswith("h-") else email or before


def _admin_email(request: Request) -> Optional[str]:
    v = (request.headers.get("x-munin-admin-email") or "").strip()
    return v[:320] or None


def _clean_name(name: str) -> str:
    n = (name or "").strip()
    if not 1 <= len(n) <= 80 or any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in n):
        raise invalid("name", "Give the job a name of 1 to 80 characters.")
    return n


def _check_args(args: list[str]) -> list[str]:
    if len(args) > 32:
        raise invalid("args", "A job takes at most 32 arguments.")
    for a in args:
        if len(a) > 256 or "\x00" in a:
            raise invalid("args", "Each argument can be at most 256 characters.")
    return list(args)


def _int_param(request: Request, name: str, default: Optional[int], lo: int, hi: Optional[int]) -> Optional[int]:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return default
    try:
        v = int(raw)
    except ValueError:
        raise invalid(name, f"{name} must be a whole number.") from None
    if v < lo or (hi is not None and v > hi):
        raise invalid(name, f"{name} must be between {lo} and {hi}." if hi is not None else f"{name} is too small.")
    return v


def _utf8_complete(data: bytes) -> int:
    """Length of ``data`` without a multi-byte character cut at its end."""
    n = len(data)
    for back in range(1, min(4, n) + 1):
        b = data[n - back]
        if b & 0b1100_0000 == 0b1000_0000:
            continue  # continuation byte, look further back
        if b & 0b1000_0000 == 0:
            return n  # ASCII: nothing cut
        need = 2 if b & 0b1110_0000 == 0b1100_0000 else 3 if b & 0b1111_0000 == 0b1110_0000 else 4
        return n - back if back < need else n
    return n


def _disposition(kind: str, filename: str) -> str:
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", filename) or "file"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower())
    return s.strip("-")[:40] or "job"


class _Sink:
    """Write-only stream for zipfile; the response drains it between writes."""

    def __init__(self) -> None:
        self.parts: list[bytes] = []

    def write(self, b: bytes) -> int:
        self.parts.append(bytes(b))
        return len(b)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        out = b"".join(self.parts)
        self.parts.clear()
        return out


def _iter_fd(fd: int) -> Iterator[bytes]:
    try:
        while True:
            chunk = os.read(fd, _CHUNK)
            if not chunk:
                break
            yield chunk
    finally:
        os.close(fd)


# ── app ─────────────────────────────────────────────────────────────────────

def create_app(config: JobsConfig, backend: SlurmBackend, jobdirs: JobDirs, mailer: Mailer, clock: Clock, *,
               store: Optional[Store] = None, run_poller: bool = False) -> FastAPI:
    cfg = config
    store = store or Store(cfg.db)
    broker = Broker(cfg, store, backend, jobdirs, mailer, clock)
    poller = Poller(broker)
    cluster_load = ClusterLoadCache(backend, jobdirs, clock, compute_node=cfg.node)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(poller.run_forever()) if run_poller else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="munin-jobs broker", version=__version__, lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None)
    app.state.broker = broker
    app.state.poller = poller
    app.state.store = store
    app.state.cluster_load = cluster_load

    @app.exception_handler(JobError)
    async def _job_error(_: Request, e: JobError) -> JSONResponse:
        return JSONResponse(e.body(), status_code=e.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError) -> JSONResponse:
        errs = e.errors()
        loc = [str(x) for x in (errs[0].get("loc", ()) if errs else ()) if x not in ("body", "query", "path")]
        field = ".".join(loc) or "body"
        return JSONResponse(invalid(field, f"The field {field} is not valid.").body(), status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, e: StarletteHTTPException) -> JSONResponse:
        # Unknown routes and methods: keep the error shape of section 4.1.
        return JSONResponse({"error": {"code": "invalid_request", "message": "There is no such route."}},
                            status_code=e.status_code)

    @app.exception_handler(Exception)
    async def _internal(request: Request, e: Exception) -> JSONResponse:
        log.exception("internal error on %s %s", request.method, request.url.path)
        return JSONResponse(JobError(500, "internal_error", "Something went wrong in the job service.").body(),
                            status_code=500)

    def lim_for(user_key: str):
        return limits.effective(store, cfg, user_key)

    def image_or_400(image_id: str) -> dict[str, Any]:
        img = cfg.image(image_id)
        if img is None:
            raise JobError(400, "unknown_image", "That image is not offered.")
        return img

    def default_resources(lim) -> dict[str, int]:
        d = cfg.default_resources
        return {"cpus": min(d["cpus"], lim.max_cpus), "mem_gb": min(d["mem_gb"], lim.max_mem_gb),
                "gpus": 0, "time_min": min(d["time_min"], lim.max_time_min)}

    def paginate(where: str, args: tuple, limit: int, before: Optional[str],
                 owner: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
        if before:
            # A user's cursor resolves among their own jobs only (no id probing).
            ref = store.query("SELECT created_at, rowid AS r FROM jobs WHERE id=?"
                              + (" AND user_key=?" if owner else ""), (before, owner) if owner else (before,))
            if not ref:
                raise invalid("before", "Unknown job id in before.")
            where += " AND (created_at < ? OR (created_at = ? AND rowid < ?))"
            args = (*args, ref[0]["created_at"], ref[0]["created_at"], ref[0]["r"])
        rows = store.query(f"SELECT rowid AS _r, * FROM jobs WHERE {where} "
                           f"ORDER BY created_at DESC, rowid DESC LIMIT {int(limit) + 1}", args)
        jobs = [_job_from_dict(r) for r in rows]
        more = len(jobs) > limit
        jobs = jobs[:limit]
        return jobs, (jobs[-1]["id"] if more and jobs else None)

    def state_where(f: str, admin: bool) -> tuple[str, tuple]:
        if f == "all":
            return "1", ()
        if f == "active":
            return "state IN ('queued','running')", ()
        if f == "ended":
            return "state IN ('done','failed','cancelled','timeout','oom','expired')", ()
        if f == "draft":
            return "state='draft'", ()
        if admin and f in ("queued", "running", "done", "failed", "cancelled", "timeout", "oom", "expired"):
            return "state=?", (f,)
        raise invalid("state", "Unknown state filter.")

    # ── health ──────────────────────────────────────────────────────────

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "backend": backend.name, "version": __version__}

    # ── options ─────────────────────────────────────────────────────────

    @app.get("/jobs/options")
    async def options(request: Request) -> JSONResponse:
        key, _ = _user(request)
        lim = lim_for(key)
        n = limits.counts(store, key)
        body = JobOptions(
            images=[ImageInfo(**i) for i in cfg.images], limits=limits.to_model(lim),
            defaults=Resources(**default_resources(lim)), entry_extensions=list(ENTRY_EXTENSIONS),
            usage=JobUsageCounts(**n), capacity=broker.capacity(), paused=limits.paused(store, key),
            accepting=store.accepting(), notice=store.notice(), next_drain=broker.next_drain())
        return JSONResponse(body.model_dump(mode="json"))

    # ── cluster load ────────────────────────────────────────────────────
    # Before /jobs/{job_id}. Every signed-in user sees the same aggregates.

    @app.get("/jobs/cluster")
    async def cluster(request: Request) -> JSONResponse:
        _user(request)
        try:
            body = await cluster_load.get()
        except (BackendError, OSError) as e:
            log.warning("cluster load: %s", e)
            raise JobError(503, "cluster_unavailable", "The cluster's load cannot be read right now.")
        return JSONResponse(body.model_dump(mode="json"))

    # ── list, create, detail, patch, delete ─────────────────────────────

    @app.get("/jobs")
    async def list_jobs(request: Request) -> JSONResponse:
        key, _ = _user(request)
        where, args = state_where(request.query_params.get("state") or "all", admin=False)
        lim = _int_param(request, "limit", 50, 1, 200)
        jobs, nxt = paginate(f"user_key=? AND {where}", (key, *args), lim, request.query_params.get("before"),
                             owner=key)
        pos = broker.queue_positions()
        return JSONResponse(JobList(jobs=[broker.job_model(j, pos) for j in jobs], next_before=nxt)
                            .model_dump(mode="json"))

    @app.post("/jobs", status_code=201)
    async def create(request: Request, body: CreateJobRequest) -> JSONResponse:
        key, email = _user(request)
        name = _clean_name(body.name)
        img = image_or_400(body.image or cfg.images[0]["id"])
        entry = check_entry(body.entry) if body.entry is not None else None
        args = _check_args(body.args)
        lim = lim_for(key)
        limits.check_open(store, key)
        res = default_resources(lim)
        if body.resources is not None:
            res.update({k: v for k, v in body.resources.model_dump().items() if v is not None})
        limits.check_resources(cfg, lim, res, img)
        row = await _new_draft(key, email, name=name, image=img["id"], entry=entry, args=args, res=res,
                               notify=body.notify, lim=lim)
        return JSONResponse(broker.job_model(row).model_dump(mode="json"), status_code=201)

    async def _new_draft(key: str, email: str, *, name: str, image: str, entry: Optional[str], args: list[str],
                         res: dict[str, int], notify: bool, lim, rerun_of: Optional[str] = None) -> dict[str, Any]:
        now = broker.now()
        with store.tx() as c:
            limits.check_drafts(store, lim, key, c)
            job_id = "j" + secrets.token_hex(6)
            while store.get(job_id, c) is not None:
                job_id = "j" + secrets.token_hex(6)
            store.insert_job(c, dict(
                id=job_id, user_key=key, user_email=email, name=name, image=image, entry=entry, args=args,
                cpus=res["cpus"], mem_gb=res["mem_gb"], gpus=res["gpus"], time_min=res["time_min"],
                notify=1 if notify else 0, origin="page", rerun_of=rerun_of, state="draft",
                created_at=iso(now), expires_at=iso(now + timedelta(hours=cfg.draft_ttl_hours))))
            c.execute("INSERT INTO job_events(job_id, at, from_state, to_state, detail) VALUES (?,?,?,?,?)",
                      (job_id, iso(now), None, "draft", "created"))
        try:
            await jobdirs.create(job_id)
        except Exception:
            with store.tx() as c:
                store.delete_job(c, job_id)
            raise
        return store.get(job_id)  # type: ignore[return-value]

    @app.get("/jobs/{job_id}")
    async def detail(request: Request, job_id: str) -> JSONResponse:
        key, _ = _user(request)
        return JSONResponse(broker.job_model(broker.user_job(key, job_id)).model_dump(mode="json"))

    @app.patch("/jobs/{job_id}")
    async def patch(request: Request, job_id: str, body: UpdateJobRequest) -> JSONResponse:
        key, _ = _user(request)
        row = broker.user_job(key, job_id)
        if row["state"] != "draft":
            raise wrong_state(row["state"], "Only a job that has not been submitted can be changed.")
        upd: dict[str, Any] = {}
        sets = body.model_fields_set
        if "name" in sets and body.name is not None:
            upd["name"] = _clean_name(body.name)
        if "image" in sets and body.image is not None:
            upd["image"] = image_or_400(body.image)["id"]
        if "entry" in sets:
            upd["entry"] = check_entry(body.entry) if body.entry is not None else None
        if "args" in sets and body.args is not None:
            upd["args"] = _check_args(body.args)
        if "notify" in sets and body.notify is not None:
            upd["notify"] = 1 if body.notify else 0
        res = {k: row[k] for k in ("cpus", "mem_gb", "gpus", "time_min")}
        if body.resources is not None:
            res.update({k: v for k, v in body.resources.model_dump().items() if v is not None})
        upd.update(res)
        limits.check_resources(cfg, lim_for(key), res, image_or_400(upd.get("image", row["image"])))
        try:
            with store.tx() as c:
                store.update(c, job_id, guard="state='draft'", **upd)
        except Conflict:
            cur = store.get(job_id)
            raise wrong_state(cur["state"] if cur else "expired",
                              "Only a job that has not been submitted can be changed.") from None
        return JSONResponse(broker.job_model(store.get(job_id)).model_dump(mode="json"))

    @app.delete("/jobs/{job_id}")
    async def delete(request: Request, job_id: str) -> Response:
        key, _ = _user(request)
        row = broker.user_job(key, job_id)
        st = row["state"]
        if st == "draft":
            with store.tx() as c:
                cur = store.get(job_id, c)
                if cur is None or cur["state"] != "draft":
                    raise wrong_state(cur["state"] if cur else "expired", "This job was submitted meanwhile.")
                store.delete_job(c, job_id)
            await jobdirs.delete(job_id)
            return Response(status_code=204)
        if st in ACTIVE_STATES:
            raise wrong_state(st, "Cancel the job before deleting its files.")
        if st in ENDED_STATES:
            await jobdirs.delete(job_id)
            try:
                with store.tx() as c:
                    store.transition(c, job_id, "expired", broker.now(), expect=ENDED_STATES, reason="deleted",
                                     expires_at=None)
            except Conflict:
                pass
        return JSONResponse(broker.job_model(store.get(job_id)).model_dump(mode="json"))

    # ── uploads ─────────────────────────────────────────────────────────

    uploading: set[str] = set()

    @app.put("/jobs/{job_id}/files/in/{path:path}")
    async def upload(request: Request, job_id: str, path: str) -> JSONResponse:
        key, _ = _user(request)
        row = broker.user_job(key, job_id)
        # One upload per job at a time: each stream is checked against the
        # budget on its own, so parallel ones would hold many times it in
        # .part files. One process serves the socket, so a set is the lock.
        if job_id in uploading:
            raise JobError(409, "upload_busy", "Another upload to this job is still running. Try again when it ends.")
        uploading.add(job_id)
        try:
            return await _upload(request, key, row, job_id, path)
        finally:
            uploading.discard(job_id)

    async def _upload(request: Request, key: str, row: dict[str, Any], job_id: str, path: str) -> JSONResponse:
        if row["state"] != "draft":
            raise wrong_state(row["state"], "Files can only be added before the job is submitted.")
        segs = split_rel(path)
        if len(segs) + 1 > 8:
            raise JobError(400, "invalid_path", "That file path is too deep.")
        rel = "/".join(segs)
        offset = _int_param(request, "offset", 0, 0, None) or 0
        lim = lim_for(key)
        job_dir = jobdirs.path(job_id)
        in_dir = job_dir / "in"
        cur_size = file_size(in_dir, segs)
        manifest = {m["path"]: m["size"] for m in store.inputs(job_id)}
        if offset > 0 and offset != (cur_size or 0):
            raise JobError(409, "offset_mismatch", "The upload does not continue where the file ends.",
                           size=cur_size or 0)
        if rel not in manifest and len(manifest) + 1 > lim.max_files:
            raise JobError(413, "too_many_files", f"A job can have at most {lim.max_files} input files.",
                           limit=lim.max_files)
        others = sum(s for p, s in manifest.items() if p != rel)
        base = offset
        budget = lim.max_input_bytes - others - base

        def too_large() -> JobError:
            return JobError(413, "input_too_large",
                            f"A job's input files can be at most {lim.max_input_bytes // (1024 ** 3)} GiB together.",
                            limit=lim.max_input_bytes, used=others + base)

        clen = request.headers.get("content-length")
        if clen and clen.isdigit() and int(clen) > budget:
            raise too_large()
        tmp_name = f".part-{secrets.token_hex(8)}"
        written = 0
        with open_dir(job_dir, []) as jfd:
            fd = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=jfd)
            ok = False
            try:
                try:
                    async for chunk in request.stream():
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > budget:
                            raise too_large()
                        os.write(fd, chunk)
                finally:
                    os.close(fd)
                with store.tx() as c:
                    cur = store.get(job_id, c)
                    if cur is None or cur["state"] != "draft":
                        raise wrong_state(cur["state"] if cur else "expired",
                                          "Files can only be added before the job is submitted.")
                    man = {m["path"]: m["size"] for m in store.inputs(job_id, c)}
                    others_now = sum(s for p, s in man.items() if p != rel)
                    if rel not in man and len(man) + 1 > lim.max_files:
                        raise JobError(413, "too_many_files", f"A job can have at most {lim.max_files} input files.",
                                       limit=lim.max_files)
                    with open_dir(in_dir, segs[:-1], create=True) as dfd:
                        if offset == 0:
                            new_size = written
                            if others_now + new_size > lim.max_input_bytes:
                                raise too_large()
                            try:
                                st = os.stat(segs[-1], dir_fd=dfd, follow_symlinks=False)
                                if not stat.S_ISREG(st.st_mode):
                                    raise JobError(400, "invalid_path", "A folder with that name already exists.")
                            except FileNotFoundError:
                                pass
                            os.replace(tmp_name, segs[-1], src_dir_fd=jfd, dst_dir_fd=dfd)
                        else:
                            tfd = os.open(segs[-1], os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, dir_fd=dfd)
                            try:
                                size_now = os.fstat(tfd).st_size
                                if size_now != offset:
                                    raise JobError(409, "offset_mismatch",
                                                   "The upload does not continue where the file ends.", size=size_now)
                                new_size = size_now + written
                                if others_now + new_size > lim.max_input_bytes:
                                    raise too_large()
                                sfd = os.open(tmp_name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=jfd)
                                try:
                                    while True:
                                        b = os.read(sfd, _CHUNK)
                                        if not b:
                                            break
                                        os.write(tfd, b)
                                finally:
                                    os.close(sfd)
                            finally:
                                os.close(tfd)
                    c.execute("INSERT INTO job_inputs(job_id, path, size) VALUES (?,?,?) "
                              "ON CONFLICT(job_id, path) DO UPDATE SET size=excluded.size", (job_id, rel, new_size))
                    total = others_now + new_size
                    store.update(c, job_id, input_bytes=total)
                ok = True
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp_name, dir_fd=jfd)
                if not ok:
                    log.info("upload to job %s aborted after %d bytes", job_id, written)
        return JSONResponse(UploadResult(path=f"in/{rel}", size=new_size, input_bytes=total).model_dump())

    @app.delete("/jobs/{job_id}/files/in/{path:path}")
    async def delete_input(request: Request, job_id: str, path: str) -> JSONResponse:
        key, _ = _user(request)
        row = broker.user_job(key, job_id)
        if row["state"] != "draft":
            raise wrong_state(row["state"], "Files can only be removed before the job is submitted.")
        segs = split_rel(path)
        rel = "/".join(segs)
        with store.tx() as c:
            cur = store.get(job_id, c)
            if cur is None or cur["state"] != "draft":
                raise wrong_state(cur["state"] if cur else "expired", "The job was submitted meanwhile.")
            try:
                with open_dir(jobdirs.path(job_id) / "in", segs[:-1]) as dfd:
                    st = os.stat(segs[-1], dir_fd=dfd, follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode):
                        raise JobError(404, "file_not_found", "There is no such file.")
                    os.unlink(segs[-1], dir_fd=dfd)
            except FileNotFoundError:
                if not c.execute("SELECT 1 FROM job_inputs WHERE job_id=? AND path=?", (job_id, rel)).fetchone():
                    raise JobError(404, "file_not_found", "There is no such file.") from None
            c.execute("DELETE FROM job_inputs WHERE job_id=? AND path=?", (job_id, rel))
            total = c.execute("SELECT COALESCE(SUM(size),0) FROM job_inputs WHERE job_id=?", (job_id,)).fetchone()[0]
            store.update(c, job_id, input_bytes=total)
        return JSONResponse(DeleteFileResult(path=f"in/{rel}", input_bytes=total).model_dump())

    # ── files and results ───────────────────────────────────────────────

    def _owned_by_job(row: dict[str, Any]) -> bool:
        return row["state"] == "running" or (row["state"] == "queued" and
                                             (row["slurm_job_id"] is not None or row["pool_user"] is not None))

    @app.get("/jobs/{job_id}/files")
    async def list_files(request: Request, job_id: str) -> JSONResponse:
        key, _ = _user(request)
        row = broker.user_job(key, job_id)
        if row["state"] == "expired":
            body = JobFileList(files=[], input_bytes=row["input_bytes"] or 0, output_bytes=row["output_bytes"],
                               truncated=False, complete=True)
        elif row["state"] in ACTIVE_STATES:
            files = [JobFile(path=f"in/{m['path']}", size=m["size"], mtime=None) for m in store.inputs(job_id)]
            body = JobFileList(files=files[:MAX_LIST_FILES], input_bytes=row["input_bytes"] or 0,
                               output_bytes=row["output_bytes"], truncated=len(files) > MAX_LIST_FILES,
                               complete=not _owned_by_job(row))
        else:
            def _walk() -> tuple[list[JobFile], bool]:
                out: list[JobFile] = []
                d = jobdirs.path(job_id)
                for area in ("in", "work", "out"):
                    for p, size, mtime in walk_files(d / area, area):
                        out.append(JobFile(path=p, size=size, mtime=iso(_ts(mtime))))
                        if len(out) > MAX_LIST_FILES:
                            break
                out.sort(key=lambda f: f.path)
                return out[:MAX_LIST_FILES], len(out) > MAX_LIST_FILES
            files, truncated = await asyncio.to_thread(_walk)
            body = JobFileList(files=files, input_bytes=row["input_bytes"] or 0, output_bytes=row["output_bytes"],
                               truncated=truncated, complete=True)
        return JSONResponse(body.model_dump(mode="json"))

    @app.get("/jobs/{job_id}/files/{path:path}")
    async def get_file(request: Request, job_id: str, path: str) -> Response:
        key, _ = _user(request)
        row = broker.user_job(key, job_id)
        st = row["state"]
        if st == "expired":
            raise files_expired()
        if st != "draft" and st not in ENDED_STATES:
            raise wrong_state(st, "Files can be downloaded once the job has ended.")
        area, segs = split_wire_read(path)
        try:
            fd = open_file_read(jobdirs.path(job_id) / area, segs)
        except FileNotFoundError:
            raise JobError(404, "file_not_found", "There is no such file.") from None
        size = os.fstat(fd).st_size
        name = segs[-1]
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if name.endswith(".csv"):
            ctype = "text/csv"
        inline = request.query_params.get("inline") == "1" and ctype in INLINE_TYPES
        media = f"{ctype}; charset=utf-8" if ctype.startswith("text/") else ctype
        headers = {"Content-Disposition": _disposition("inline" if inline else "attachment", name),
                   "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox",
                   "Content-Length": str(size)}
        return StreamingResponse(_iter_fd(fd), media_type=media, headers=headers)

    @app.get("/jobs/{job_id}/zip")
    async def zip_files(request: Request, job_id: str) -> Response:
        key, _ = _user(request)
        row = broker.user_job(key, job_id)
        area = request.query_params.get("area") or "results"
        if area not in ("results", "inputs", "all"):
            raise invalid("area", "area must be results, inputs or all.")
        st = row["state"]
        if st == "expired":
            raise files_expired()
        if not (st in ENDED_STATES or (st == "draft" and area == "inputs")):
            raise wrong_state(st, "A zip is available once the job has ended.")
        areas = {"results": ("work", "out"), "inputs": ("in",), "all": ("in", "work", "out")}[area]
        d = jobdirs.path(job_id)
        files = [(p, size, mtime) for a in areas for p, size, mtime in walk_files(d / a, a)]

        def gen() -> Iterator[bytes]:
            sink = _Sink()
            with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:  # type: ignore[arg-type]
                for p, _size, mtime in files:
                    a, segs = p.split("/", 1)[0], p.split("/")[1:]
                    try:
                        fd = open_file_read(d / a, segs)
                    except (OSError, JobError):
                        continue
                    t = _ts(mtime).timetuple()[:6]
                    # Some unzip tools take a backslash for a separator.
                    zi = zipfile.ZipInfo(p.replace("\\", "_"),
                                         date_time=t if t[0] >= 1980 else (1980, 1, 1, 0, 0, 0))
                    zi.compress_type = zipfile.ZIP_STORED
                    with zf.open(zi, "w", force_zip64=True) as w:
                        for chunk in _iter_fd(fd):
                            w.write(chunk)
                            yield sink.take()
                    yield sink.take()
            yield sink.take()

        fname = f"{_slug(row['name'])}-{job_id}.zip"
        return StreamingResponse(gen(), media_type="application/zip",
                                 headers={"Content-Disposition": _disposition("attachment", fname),
                                          "X-Content-Type-Options": "nosniff",
                                          "Content-Security-Policy": "sandbox"})

    # ── submit, log, cancel, rerun ──────────────────────────────────────

    @app.post("/jobs/{job_id}/submit")
    async def submit(request: Request, job_id: str) -> JSONResponse:
        key, email = _user(request)
        row = broker.user_job(key, job_id)
        if row["state"] != "draft":
            raise wrong_state(row["state"], "This job has already been submitted.")
        lim = lim_for(key)
        limits.check_open(store, key)
        img = image_or_400(row["image"])
        limits.check_resources(cfg, lim, {k: row[k] for k in ("cpus", "mem_gb", "gpus", "time_min")}, img)
        if not row["entry"] or row["entry"] not in {m["path"] for m in store.inputs(job_id)}:
            raise JobError(400, "entry_missing", "Pick the file to run from the uploaded files.")
        wait = broker.wait_reason_now(row)
        now = broker.now()
        with store.tx() as c:
            cur = store.get(job_id, c)
            if cur is None or cur["state"] != "draft":
                raise wrong_state(cur["state"] if cur else "expired", "This job has already been submitted.")
            limits.check_submit_counts(store, lim, key, row["gpus"], c)
            limits.check_retained(store, lim, key, cur["input_bytes"] or 0, c)
            seq = c.execute("SELECT COALESCE(MAX(submit_seq), 0) + 1 FROM jobs").fetchone()[0]
            store.transition(c, job_id, "queued", now, expect={"draft"}, submitted_at=iso(now), expires_at=None,
                             wait_reason=wait, submit_seq=seq, user_email=_mail_to(key, email, cur["user_email"]))
        poller.wake()
        return JSONResponse(broker.job_model(store.get(job_id)).model_dump(mode="json"))

    @app.get("/jobs/{job_id}/log")
    async def get_log(request: Request, job_id: str) -> JSONResponse:
        key, _ = _user(request)
        row = broker.user_job(key, job_id)
        mx = _int_param(request, "max", 65536, 1, 1048576)
        frm = _int_param(request, "from", None, 0, None)
        st = row["state"]
        if st == "expired":
            raise files_expired()
        if st == "draft":
            return JSONResponse(LogChunk(from_=0, next=0, size=0, text="", eof=False).model_dump(by_alias=True))
        if frm is None:
            _, size = await jobdirs.read_log(job_id, 0, 0)
            frm = max(0, size - mx)
        data, size = await jobdirs.read_log(job_id, frm, mx)
        if frm > size:
            frm, data = size, b""
        n = _utf8_complete(data)
        nxt = frm + n
        eof = st in ENDED_STATES and nxt >= size
        return JSONResponse(LogChunk(from_=frm, next=nxt, size=size, text=data[:n].decode("utf-8", "replace"),
                                     eof=eof).model_dump(by_alias=True))

    @app.post("/jobs/{job_id}/cancel")
    async def cancel(request: Request, job_id: str) -> JSONResponse:
        key, _ = _user(request)
        row = broker.user_job(key, job_id)
        new = await broker.cancel(row, "user")
        return JSONResponse(broker.job_model(new).model_dump(mode="json"))

    @app.post("/jobs/{job_id}/rerun", status_code=201)
    async def rerun(request: Request, job_id: str) -> JSONResponse:
        key, email = _user(request)
        src = broker.user_job(key, job_id)
        st = src["state"]
        if st == "expired":
            raise files_expired()
        if st in ACTIVE_STATES:
            raise wrong_state(st, "A job can be run again once it has ended.")
        limits.check_open(store, key)
        lim = lim_for(key)
        row = await _new_draft(key, _mail_to(key, email, src["user_email"]), name=src["name"], image=src["image"],
                               entry=src["entry"], args=src["args"],
                               res={k: src[k] for k in ("cpus", "mem_gb", "gpus", "time_min")},
                               notify=bool(src["notify"]), lim=lim, rerun_of=job_id)
        new_id = row["id"]
        try:
            await asyncio.to_thread(_copy_inputs, jobdirs.path(job_id) / "in", jobdirs.path(new_id) / "in")
        except Exception:
            with store.tx() as c:
                store.delete_job(c, new_id)
            await jobdirs.delete(new_id)
            raise
        dst = jobdirs.path(new_id) / "in"
        with store.tx() as c:
            total = 0
            for p, size, _m in walk_files(dst, ""):
                rel = p.lstrip("/")
                c.execute("INSERT OR REPLACE INTO job_inputs(job_id, path, size) VALUES (?,?,?)", (new_id, rel, size))
                total += size
            store.update(c, new_id, input_bytes=total)
        return JSONResponse(broker.job_model(store.get(new_id)).model_dump(mode="json"), status_code=201)

    # ── admin ───────────────────────────────────────────────────────────

    @app.get("/admin/jobs")
    async def admin_list(request: Request) -> JSONResponse:
        where, args = state_where(request.query_params.get("state") or "all", admin=True)
        user = request.query_params.get("user")
        if user:
            where, args = f"{where} AND user_key=?", (*args, user)
        lim = _int_param(request, "limit", 100, 1, 500)
        jobs, nxt = paginate(where, args, lim, request.query_params.get("before"))
        pos = broker.queue_positions()
        return JSONResponse(AdminJobList(jobs=[broker.admin_job_model(j, pos) for j in jobs], next_before=nxt)
                            .model_dump(mode="json"))

    @app.get("/admin/jobs/status")
    async def admin_status() -> JSONResponse:
        try:
            node = await backend.node_info()
        except Exception:  # noqa: BLE001
            node = None
        body = AdminJobsStatus(
            backend=backend.name, accepting=store.accepting(), notice=store.notice(), capacity=broker.capacity(),
            pool=PoolStatus(**broker.pool.status()),
            node=NodeStatus(name=node.name, state=node.state, cpu_load=node.cpu_load, cpus_alloc=node.cpus_alloc,
                            cpus_total=node.cpus_total) if node else None,
            next_drain=broker.next_drain())
        return JSONResponse(body.model_dump(mode="json"))

    @app.post("/admin/jobs/{job_id}/cancel")
    async def admin_cancel(request: Request, job_id: str) -> JSONResponse:
        row = store.get(job_id) if re.fullmatch(r"j[0-9a-f]{12}", job_id) else None
        if row is None:
            raise not_found()
        new = await broker.cancel(row, "admin", _admin_email(request) or "admin")
        return JSONResponse(broker.admin_job_model(new).model_dump(mode="json"))

    @app.get("/admin/jobs/settings")
    async def admin_settings() -> JSONResponse:
        return JSONResponse(JobsSettings(accepting=store.accepting(), notice=store.notice()).model_dump())

    @app.put("/admin/jobs/settings")
    async def admin_put_settings(body: JobsSettingsPatch) -> JSONResponse:
        with store.tx() as c:
            if body.accepting is not None:
                store.set_setting(c, "accepting", "1" if body.accepting else "0")
            if "notice" in body.model_fields_set:
                notice = (body.notice or "").strip() or None
                store.set_setting(c, "notice", notice)
        poller.wake()
        return JSONResponse(JobsSettings(accepting=store.accepting(), notice=store.notice()).model_dump())

    def user_settings_model(user_key: str) -> UserJobSettings:
        row = store.user_settings(user_key) or {}
        last = store.query("SELECT user_email FROM jobs WHERE user_key=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                           (user_key,))
        since = iso(broker.now() - timedelta(days=30))
        n30 = store.query("SELECT COUNT(*) AS n FROM jobs WHERE user_key=? AND created_at >= ?", (user_key, since))[0]["n"]
        return UserJobSettings(
            user_key=user_key, user_email=row.get("user_email") or (last[0]["user_email"] if last else None) or None,
            paused=bool(row.get("paused")), overrides=LimitOverrides(**{k: row.get(k) for k in OVERRIDABLE}),
            effective=limits.to_model(lim_for(user_key)), active=limits.counts(store, user_key)["active"],
            jobs_30d=n30, note=row.get("note"), updated_by=row.get("updated_by"), updated_at=row.get("updated_at"))

    def check_user_key(user_key: str) -> str:
        if not _USER_KEY.fullmatch(user_key or ""):
            raise invalid("user_key", "That is not a user key.")
        return user_key

    @app.get("/admin/jobs/users")
    async def admin_users() -> JSONResponse:
        since = iso(broker.now() - timedelta(days=30))
        keys = [r["k"] for r in store.query(
            "SELECT user_key AS k FROM user_settings UNION SELECT user_key AS k FROM jobs WHERE created_at >= ? "
            "ORDER BY k", (since,))]
        body = JobUserList(defaults=limits.to_model(cfg.limits), users=[user_settings_model(k) for k in keys])
        return JSONResponse(body.model_dump(mode="json"))

    @app.get("/admin/jobs/users/{user_key}")
    async def admin_user(user_key: str) -> JSONResponse:
        return JSONResponse(user_settings_model(check_user_key(user_key)).model_dump(mode="json"))

    @app.put("/admin/jobs/users/{user_key}")
    async def admin_put_user(request: Request, user_key: str, body: UpdateUserJobSettings) -> JSONResponse:
        check_user_key(user_key)
        bounds = limits.override_bounds(cfg)
        changes: dict[str, Any] = {}
        if body.overrides is not None:
            for k in body.overrides.model_fields_set:
                v = getattr(body.overrides, k)
                if v is not None:
                    lo, hi = bounds[k]
                    if v > hi:
                        raise JobError(400, "resources_exceed_limit",
                                       f"{k} can be at most {hi} (the limit for all {PRODUCT.name} jobs together).",
                                       field=k, limit=hi)
                    if v < lo:
                        raise invalid(k, f"{k} must be at least {lo}.")
                changes[k] = v
        if body.paused is not None:
            changes["paused"] = 1 if body.paused else 0
        if "note" in body.model_fields_set:
            changes["note"] = (body.note or "").strip() or None
        last = store.query("SELECT user_email FROM jobs WHERE user_key=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                           (user_key,))
        with store.tx() as c:
            c.execute("INSERT OR IGNORE INTO user_settings(user_key, user_email) VALUES (?, ?)",
                      (user_key, last[0]["user_email"] if last else None))
            changes.update(updated_by=_admin_email(request), updated_at=broker.now_iso())
            sets = ",".join(f"{k}=?" for k in changes)
            c.execute(f"UPDATE user_settings SET {sets} WHERE user_key=?", (*changes.values(), user_key))
        return JSONResponse(user_settings_model(user_key).model_dump(mode="json"))

    @app.post("/admin/jobs/pool/{pool_user}/release")
    async def admin_pool_release(pool_user: str) -> JSONResponse:
        try:
            state = await broker.pool.retry(pool_user)
        except KeyError:
            raise invalid("pool_user", "There is no such pool account.") from None
        return JSONResponse(PoolReleaseResult(user=pool_user, state=state).model_dump())  # type: ignore[arg-type]

    return app


# ── module helpers used by the routes ───────────────────────────────────────

def _ts(mtime: float):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(mtime, tz=timezone.utc)


def _job_from_dict(r: dict[str, Any]) -> dict[str, Any]:
    import json
    d = {k: v for k, v in r.items() if k != "_r"}
    d["args"] = json.loads(d.get("args") or "[]")
    return d


def _copy_inputs(src: Path, dst: Path) -> None:
    """Copy a job's in/ tree without following symlinks anywhere."""
    for p, _size, _m in walk_files(src, ""):
        segs = p.lstrip("/").split("/")
        fd = open_file_read(src, segs)
        try:
            with open_dir(dst, segs[:-1], create=True) as dfd:
                out = os.open(segs[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
                try:
                    while True:
                        b = os.read(fd, _CHUNK)
                        if not b:
                            break
                        os.write(out, b)
                finally:
                    os.close(out)
        finally:
            os.close(fd)
