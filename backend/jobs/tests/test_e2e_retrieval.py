"""End to end: the public /api/jobs/* and /api/admin/jobs* routes of retrieval
in front of the real broker app (FakeSlurm, FakeClock, LocalJobDirs) served by
uvicorn on a temporary unix socket. Nothing is mocked between the two: the
request goes through retrieval's jobs_client over the real httpx unix-socket
transport, the broker answers, and every body is checked against the wire
models (models.py, extra fields forbidden).

Covers: draft, chunked upload with offsets, submit, running with a live log,
done, list, file list, download, zip, cancel, limits refusals, early upload
refusals with a large body, another user's job, and the admin routes.

Retrieval's modules (jobs_client, jobs_routes, jobs_admin_routes) are
imported from backend/retrieval; they need only fastapi and httpx.

    python -m pytest backend/jobs/tests/test_e2e_retrieval.py
"""
from __future__ import annotations

import asyncio
import io
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

import pytest

uvicorn = pytest.importorskip("uvicorn")

from fastapi import Depends, FastAPI, HTTPException, Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from conftest import T0  # noqa: E402
from munin_jobs import models  # noqa: E402
from munin_jobs.app import create_app  # noqa: E402
from munin_jobs.clock import FakeClock  # noqa: E402
from munin_jobs.config import JobsConfig  # noqa: E402
from munin_jobs.db import Store  # noqa: E402
from munin_jobs.fake_slurm import FakeSlurm  # noqa: E402
from munin_jobs.jobdir import LocalJobDirs  # noqa: E402
from munin_jobs.mail import RecordingMailer  # noqa: E402

RETRIEVAL = Path(__file__).resolve().parents[2] / "retrieval"
sys.path.append(str(RETRIEVAL))

import jobs_admin_routes  # noqa: E402
import jobs_client  # noqa: E402
import jobs_routes  # noqa: E402
import metrics_proxy  # noqa: E402

ALICE = {"X-Munin-User": "u12", "X-Munin-Email": "person@example.org"}
BOB = {"X-Munin-User": "u34", "X-Munin-Email": "other@example.org"}
ADMIN = {"X-Munin-User": "u1", "X-Munin-Email": "admin@example.org"}

FIT = b"import sys\nprint('fit', sys.argv[1:])\n"


async def _admin_stand_in(request: Request) -> str:
    # main._require_admin_email for a bare app (main.py pulls in Qdrant,
    # Neo4j and vLLM); test_jobs_routes pins that main.py uses the real one.
    if not await jobs_client.is_admin(request):
        raise HTTPException(status_code=403, detail={"error": {"message": "Admin role required"}})
    return request.headers["X-Munin-Email"]


class Stack:
    """Broker on a unix socket (own thread, own loop) and retrieval in front."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch):
        # AF_UNIX paths are at most 108 bytes; pytest's tmp_path can be longer.
        self.dir = Path(tempfile.mkdtemp(prefix="mj-e2e-"))
        self.sock = str(self.dir / "broker.sock")
        self.cfg = JobsConfig(root=str(self.dir / "root"), db=str(self.dir / "jobs.db"), backend="fake",
                              chat_url="https://chat.example.org", socket=self.sock)
        self.clock = FakeClock(T0)
        self.jobdirs = LocalJobDirs(self.cfg.root)
        self.slurm = FakeSlurm(self.clock, self.jobdirs, start_after_s=5, run_s=20, ceiling=self.cfg.ceiling)
        self.mailer = RecordingMailer()
        self.store = Store(self.cfg.db)
        self.broker_app = create_app(self.cfg, self.slurm, self.jobdirs, self.mailer, self.clock, store=self.store)
        self.poller = self.broker_app.state.poller
        self.server = uvicorn.Server(uvicorn.Config(self.broker_app, uds=self.sock, log_level="warning",
                                                    lifespan="off"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

        monkeypatch.setattr(jobs_client, "_transport", None)
        monkeypatch.setenv("MUNIN_JOBS_SOCKET", self.sock)
        monkeypatch.setenv("JOBS_ENABLED", "all")
        monkeypatch.setattr(metrics_proxy, "is_configured", lambda: True)

        async def role(_client, email):
            return "admin" if email == ADMIN["X-Munin-Email"] else "user"
        monkeypatch.setattr(metrics_proxy, "lookup_role", role)

        app = FastAPI()
        app.include_router(jobs_routes.router)
        app.include_router(jobs_admin_routes.router, dependencies=[Depends(_admin_stand_in)])
        self.app = app

    def __enter__(self) -> "Stack":
        self.thread.start()
        for _ in range(250):
            if self.server.started:
                break
            time.sleep(0.02)
        assert self.server.started, "broker did not start"
        self.client = TestClient(self.app, raise_server_exceptions=False).__enter__()
        return self

    def __exit__(self, *exc) -> None:
        self.client.__exit__(*exc)
        self.server.should_exit = True
        self.thread.join(timeout=5)
        shutil.rmtree(self.dir, ignore_errors=True)

    def tick(self, advance: float = 0) -> None:
        if advance:
            self.clock.advance(advance)
        asyncio.run(self.poller.tick())

    def req(self, method: str, url: str, who: dict, **kw):
        return self.client.request(method, url, headers={**who, **kw.pop("headers", {})}, **kw)

    def put(self, job_id: str, path: str, data: bytes, who: dict = ALICE, offset: int | None = None):
        url = f"/api/jobs/{job_id}/files/in/{path}" + ("" if offset is None else f"?offset={offset}")
        return self.req("PUT", url, who, content=data, headers={"Content-Type": "application/octet-stream"})


def err(resp) -> dict:
    body = resp.json()
    return body.get("error") or body["detail"]["error"]


@pytest.fixture
def stack(monkeypatch):
    with Stack(monkeypatch) as s:
        yield s


def job_of(resp, status: int = 200) -> dict:
    assert resp.status_code == status, resp.text
    return models.Job.model_validate(resp.json()).model_dump(mode="json")


def test_whole_flow_through_retrieval(stack: Stack):
    s = stack

    # Options, as the webui asks on load.
    r = s.req("GET", "/api/jobs/options", ALICE)
    assert r.status_code == 200, r.text
    opts = models.JobOptions.model_validate(r.json())
    assert [i.id for i in opts.images] == ["sci-python", "pytorch-cuda"]
    assert opts.limits.max_active == 2 and opts.usage.active == 0

    # The cluster load card.
    r = s.req("GET", "/api/jobs/cluster", ALICE)
    assert r.status_code == 200, r.text
    load = models.ClusterLoad.model_validate(r.json())
    assert load.nodes[0].name == "sleipnir" and load.nodes[0].compute

    # Draft.
    job = job_of(s.req("POST", "/api/jobs", ALICE, json={"name": "fit spectra", "entry": "fit.py",
                                                            "args": ["--n", "100"]}), 201)
    jid = job["id"]
    assert job["state"] == "draft" and job["resources"] == {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60}

    # Chunked upload: the entry in two chunks, then a 3 MiB data file.
    r1 = s.put(jid, "fit.py", FIT[:10], offset=0)
    assert r1.status_code == 200, r1.text
    r2 = s.put(jid, "fit.py", FIT[10:], offset=10)
    assert models.UploadResult.model_validate(r2.json()).size == len(FIT)
    big = b"x" * (3 * 1024 * 1024)
    r3 = s.put(jid, "data/big.bin", big)
    assert r3.json() == {"path": "in/data/big.bin", "size": len(big), "input_bytes": len(big) + len(FIT)}

    # A chunk that does not continue where the file ends, with a large body
    # the broker refuses before reading it: the client sees the broker's 409,
    # not a 503 from a broken write.
    r = s.put(jid, "data/big.bin", b"y" * (8 * 1024 * 1024), offset=5)
    assert r.status_code == 409, r.text
    assert err(r) == {"code": "offset_mismatch", "message": err(r)["message"], "size": len(big)}

    files = models.JobFileList.model_validate(s.req("GET", f"/api/jobs/{jid}/files", ALICE).json())
    assert [f.path for f in files.files] == ["in/data/big.bin", "in/fit.py"] and files.complete

    # Another user: 404 job_not_found on every kind of route, nothing changes.
    for method, url in (("GET", f"/api/jobs/{jid}"), ("GET", f"/api/jobs/{jid}/files"),
                        ("GET", f"/api/jobs/{jid}/files/in/fit.py"), ("POST", f"/api/jobs/{jid}/submit"),
                        ("POST", f"/api/jobs/{jid}/cancel"), ("DELETE", f"/api/jobs/{jid}")):
        r = s.req(method, url, BOB)
        assert r.status_code == 404 and err(r)["code"] == "job_not_found", (method, url, r.text)
    r = s.put(jid, "evil.py", b"print(1)\n", who=BOB)
    assert r.status_code == 404 and err(r)["code"] == "job_not_found"
    assert s.req("GET", "/api/jobs", BOB).json() == {"jobs": [], "next_before": None}

    # Submit.
    queued = job_of(s.req("POST", f"/api/jobs/{jid}/submit", ALICE, json={}))
    assert queued["state"] == "queued" and queued["queue_position"] == 1

    # Uploading to a submitted job: refused before the body is read, again
    # with a body too large for the socket buffers.
    r = s.put(jid, "late.bin", b"z" * (8 * 1024 * 1024))
    assert r.status_code == 409 and err(r)["code"] == "wrong_state", r.text

    # Limits through the whole stack: a second job is fine, the third active
    # one is refused at submit, and too many CPUs at create.
    hang = job_of(s.req("POST", "/api/jobs", ALICE, json={"name": "long one", "entry": "hang.py"}), 201)
    assert s.put(hang["id"], "hang.py", b"import time\ntime.sleep(1e6)\n").status_code == 200
    assert job_of(s.req("POST", f"/api/jobs/{hang['id']}/submit", ALICE))["state"] == "queued"
    third = job_of(s.req("POST", "/api/jobs", ALICE, json={"name": "third", "entry": "fit.py"}), 201)
    assert s.put(third["id"], "fit.py", FIT).status_code == 200
    r = s.req("POST", f"/api/jobs/{third['id']}/submit", ALICE)
    assert r.status_code == 409 and err(r) == {"code": "limit_active", "message": err(r)["message"], "limit": 2}
    r = s.req("POST", "/api/jobs", ALICE, json={"name": "big", "resources": {"cpus": 9}})
    assert r.status_code == 400 and err(r)["code"] == "resources_exceed_limit"
    assert err(r)["field"] == "cpus" and err(r)["limit"] == 8

    # Running: the log grows, the file list falls back to the manifest.
    s.tick()
    s.tick(6)
    running = job_of(s.req("GET", f"/api/jobs/{jid}", ALICE))
    assert running["state"] == "running" and running["started_at"]
    s.tick(4)
    log = models.LogChunk.model_validate(s.req("GET", f"/api/jobs/{jid}/log", ALICE).json())
    assert "[fake] t=" in log.text and not log.eof
    files = models.JobFileList.model_validate(s.req("GET", f"/api/jobs/{jid}/files", ALICE).json())
    assert not files.complete and all(f.mtime is None for f in files.files)
    r = s.req("GET", f"/api/jobs/{jid}/files/in/fit.py", ALICE)
    assert r.status_code == 409 and err(r)["code"] == "wrong_state"

    # Done.
    s.tick(20)
    done = job_of(s.req("GET", f"/api/jobs/{jid}", ALICE))
    assert done["state"] == "done" and done["exit_code"] == 0 and done["usage"]["elapsed_s"] == 20
    assert done["expires_at"] and done["ended_at"]
    tail = s.req("GET", f"/api/jobs/{jid}/log?from={log.next}", ALICE).json()
    assert tail["eof"] is True and tail["from"] == log.next

    listing = models.JobList.model_validate(s.req("GET", "/api/jobs?state=ended", ALICE).json())
    assert [j.id for j in listing.jobs] == [jid]
    active = models.JobList.model_validate(s.req("GET", "/api/jobs?state=active", ALICE).json())
    assert [j.id for j in active.jobs] == [hang["id"]] and active.jobs[0].state == "running"
    page = s.req("GET", "/api/jobs?limit=1", ALICE).json()
    assert len(page["jobs"]) == 1 and page["next_before"] == page["jobs"][0]["id"]

    # Results: list, one file inline, a CSV, the zip, all streamed through.
    files = models.JobFileList.model_validate(s.req("GET", f"/api/jobs/{jid}/files", ALICE).json())
    paths = [f.path for f in files.files]
    assert {"work/result.txt", "work/table.csv", "out/log.txt", "in/fit.py"} <= set(paths)
    r = s.req("GET", f"/api/jobs/{jid}/files/work/result.txt?inline=1", ALICE)
    assert r.status_code == 200 and r.content == f"ok {jid}\n".encode()
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "sandbox"
    r = s.req("GET", f"/api/jobs/{jid}/files/work/table.csv", ALICE)
    assert r.headers["content-type"].startswith("text/csv") and r.headers["content-disposition"].startswith("attachment")
    r = s.req("GET", f"/api/jobs/{jid}/files/in/data/big.bin", ALICE)
    assert r.status_code == 200 and len(r.content) == len(big)
    r = s.req("GET", f"/api/jobs/{jid}/files/work/missing.txt", ALICE)
    assert r.status_code == 404 and err(r)["code"] == "file_not_found"
    r = s.req("GET", f"/api/jobs/{jid}/zip", ALICE)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "work/result.txt" in names and "out/log.txt" in names and "in/fit.py" not in names
    assert s.req("GET", f"/api/jobs/{jid}/zip", BOB).status_code == 404

    # Mail once, to the address retrieval passed on.
    assert [m.to for m in s.mailer.sent] == ["person@example.org"]

    # Cancel: the hanging job is running; cancel asks SLURM, the next poll ends it.
    c = job_of(s.req("POST", f"/api/jobs/{hang['id']}/cancel", ALICE))
    assert c["state"] == "running" and c["cancel_requested"] is True
    s.tick(1)
    c = job_of(s.req("GET", f"/api/jobs/{hang['id']}", ALICE))
    assert c["state"] == "cancelled" and c["reason"] == "user"
    assert len(s.mailer.sent) == 1  # no mail for one's own cancel

    # With one slot free again the third job goes in; rerun gives a draft copy.
    assert job_of(s.req("POST", f"/api/jobs/{third['id']}/submit", ALICE))["state"] == "queued"
    again = job_of(s.req("POST", f"/api/jobs/{jid}/rerun", ALICE), 201)
    assert again["state"] == "draft" and again["rerun_of"] == jid and again["input_bytes"] == len(big) + len(FIT)

    # Delete the done job's files: expired, downloads answer files_expired.
    gone = job_of(s.req("DELETE", f"/api/jobs/{jid}", ALICE))
    assert gone["state"] == "expired" and gone["reason"] == "deleted"
    r = s.req("GET", f"/api/jobs/{jid}/files/work/result.txt", ALICE)
    assert r.status_code == 409 and err(r)["code"] == "files_expired"
    # A draft is removed with 204.
    r = s.req("DELETE", f"/api/jobs/{again['id']}", ALICE)
    assert r.status_code == 204 and r.content == b""


def test_admin_routes_through_retrieval(stack: Stack):
    s = stack
    job = job_of(s.req("POST", "/api/jobs", ALICE, json={"name": "admin target", "entry": "hang.py"}), 201)
    assert s.put(job["id"], "hang.py", b"pass\n").status_code == 200
    job_of(s.req("POST", f"/api/jobs/{job['id']}/submit", ALICE))
    s.tick()

    # Non-admins are refused by retrieval's admin check.
    assert s.req("GET", "/api/admin/jobs/status", ALICE).status_code == 403

    st = s.req("GET", "/api/admin/jobs/status", ADMIN)
    assert st.status_code == 200, st.text
    status = models.AdminJobsStatus.model_validate(st.json())
    assert status.backend == "fake" and status.pool.leased == 1 and status.capacity.cpus_used == 2

    lst = models.AdminJobList.model_validate(s.req("GET", "/api/admin/jobs?state=active", ADMIN).json())
    assert [(j.id, j.user_key, j.pool_user) for j in lst.jobs] == [(job["id"], "u12", "munin-job-001")]
    assert lst.jobs[0].queue_position == 1 and lst.jobs[0].wait_reason == "slurm"

    # Per-user limits and pause, as the admin tab sets them.
    r = s.req("PUT", "/api/admin/jobs/users/u34", ADMIN, json={"paused": True, "overrides": {"max_cpus": 4}})
    assert r.status_code == 200, r.text
    u = models.UserJobSettings.model_validate(r.json())
    assert u.paused and u.effective.max_cpus == 4 and u.updated_by == "admin@example.org"
    r = s.req("POST", "/api/jobs", BOB, json={"name": "paused"})
    assert r.status_code == 403 and err(r)["code"] == "jobs_paused"
    r = s.req("PUT", "/api/admin/jobs/users/u34", ADMIN, json={"overrides": {"max_mem_gb": 64}})
    assert r.status_code == 400 and err(r)["code"] == "resources_exceed_limit"
    users = models.JobUserList.model_validate(s.req("GET", "/api/admin/jobs/users", ADMIN).json())
    assert {"u12", "u34"} <= {x.user_key for x in users.users}

    # Close Munin jobs with a notice: the user sees it on options and at create.
    r = s.req("PUT", "/api/admin/jobs/settings", ADMIN, json={"accepting": False, "notice": "Back on Tuesday."})
    assert models.JobsSettings.model_validate(r.json()).accepting is False
    opts = s.req("GET", "/api/jobs/options", ALICE).json()
    assert opts["accepting"] is False and opts["notice"] == "Back on Tuesday."
    r = s.req("POST", "/api/jobs", ALICE, json={"name": "closed"})
    assert r.status_code == 503 and err(r)["code"] == "jobs_closed"

    # Admin cancel: reason admin, one mail.
    c = s.req("POST", f"/api/admin/jobs/{job['id']}/cancel", ADMIN)
    assert c.status_code == 200, c.text
    assert models.AdminJob.model_validate(c.json()).cancel_requested
    s.tick(1)
    j = job_of(s.req("GET", f"/api/jobs/{job['id']}", ALICE))
    assert j["state"] == "cancelled" and j["reason"] == "admin"
    assert len(s.mailer.sent) == 1 and "cancelled by an admin" in s.mailer.sent[0].subject

    r = s.req("POST", "/api/admin/jobs/pool/munin-job-001/release", ADMIN)
    assert r.status_code == 200 and r.json()["user"] == "munin-job-001"


def test_broker_down_is_503(stack: Stack, monkeypatch):
    monkeypatch.setenv("MUNIN_JOBS_SOCKET", str(stack.dir / "nothing.sock"))
    r = stack.req("GET", "/api/jobs/options", ALICE)
    assert r.status_code == 503 and err(r)["code"] == "jobs_unavailable"
