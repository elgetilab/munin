"""Broker test harness: the real app on FakeSlurm + FakeClock + LocalJobDirs
in a tmp dir + RecordingMailer. No network, no sudo, no SLURM."""
from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from munin_jobs.app import create_app  # noqa: E402
from munin_jobs.clock import FakeClock  # noqa: E402
from munin_jobs.config import JobsConfig  # noqa: E402
from munin_jobs.db import Store  # noqa: E402
from munin_jobs.fake_slurm import FakeSlurm  # noqa: E402
from munin_jobs.jobdir import LocalJobDirs  # noqa: E402
from munin_jobs.mail import RecordingMailer  # noqa: E402

# Monday 2026-12-21 10:00 UTC: the weekly drain (Monday 04:00 Berlin = 03:00Z)
# is a week away, so nothing in an ordinary test crosses it.
T0 = datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone.utc)

ALICE = {"X-Munin-User": "u12", "X-Munin-Email": "person@example.org"}
BOB = {"X-Munin-User": "u34", "X-Munin-Email": "other@example.org"}
ADMIN = {"X-Munin-Admin-Email": "admin@example.org"}

PY = b"print('hello')\n"


class Harness:
    def __init__(self, tmp: Path, cfg: Optional[JobsConfig] = None, start: datetime = T0):
        self.tmp = tmp
        base = cfg or JobsConfig()
        self.cfg = replace(base, root=str(tmp / "root"), db=str(tmp / "jobs.db"), backend="fake",
                           chat_url="https://chat.example.org", socket=str(tmp / "broker.sock"))
        self.clock = FakeClock(start)
        self.jobdirs = LocalJobDirs(self.cfg.root)
        self.slurm = FakeSlurm(self.clock, self.jobdirs, start_after_s=5, run_s=20, ceiling=self.cfg.ceiling)
        self.mailer = RecordingMailer()
        self.store = Store(self.cfg.db)
        self.app = create_app(self.cfg, self.slurm, self.jobdirs, self.mailer, self.clock, store=self.store)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.broker = self.app.state.broker
        self.poller = self.app.state.poller

    # ── time ────────────────────────────────────────────────────────────

    def tick(self, advance: float = 0) -> None:
        if advance:
            self.clock.advance(advance)
        asyncio.run(self.poller.tick())

    def run(self, coro):
        return asyncio.run(coro)

    # ── HTTP ────────────────────────────────────────────────────────────

    def req(self, method: str, url: str, who: dict = ALICE, **kw: Any):
        return self.client.request(method, url, headers={**who, **kw.pop("headers", {})}, **kw)

    def create(self, who: dict = ALICE, **body: Any) -> dict:
        body.setdefault("name", "fit spectra")
        r = self.req("POST", "/jobs", who, json=body)
        assert r.status_code == 201, r.text
        return r.json()

    def upload(self, job_id: str, path: str, data: bytes, who: dict = ALICE, offset: Optional[int] = None):
        url = f"/jobs/{job_id}/files/in/{path}" + (f"?offset={offset}" if offset is not None else "")
        return self.req("PUT", url, who, content=data, headers={"Content-Type": "application/octet-stream"})

    def draft(self, who: dict = ALICE, entry: str = "fit.py", data: bytes = PY, **body: Any) -> dict:
        job = self.create(who, entry=entry, **body)
        r = self.upload(job["id"], entry, data, who)
        assert r.status_code == 200, r.text
        return job

    def submit(self, job_id: str, who: dict = ALICE):
        return self.req("POST", f"/jobs/{job_id}/submit", who)

    def submitted(self, who: dict = ALICE, entry: str = "fit.py", **body: Any) -> dict:
        job = self.draft(who, entry=entry, **body)
        r = self.submit(job["id"], who)
        assert r.status_code == 200, r.text
        return r.json()

    def job(self, job_id: str, who: dict = ALICE) -> dict:
        r = self.req("GET", f"/jobs/{job_id}", who)
        assert r.status_code == 200, r.text
        return r.json()

    def row(self, job_id: str) -> dict:
        return self.store.get(job_id)


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


@pytest.fixture
def make_harness(tmp_path: Path):
    n = {"i": 0}

    def _make(cfg: Optional[JobsConfig] = None, start: datetime = T0) -> Harness:
        n["i"] += 1
        d = tmp_path / f"h{n['i']}"
        d.mkdir()
        return Harness(d, cfg, start)
    return _make
