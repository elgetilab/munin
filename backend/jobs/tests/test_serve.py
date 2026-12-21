"""The service end to end in --fake mode: a real process on a unix socket
(0660), driven over HTTP the way retrieval will, plus the helper script's
syntax. Uses the real clock with short fake timings."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

JOBS = Path(__file__).resolve().parent.parent
HELPER = JOBS.parent / "scripts" / "munin-jobdir"


@pytest.fixture
def served(tmp_path):
    sock = tmp_path / "run" / "broker.sock"
    (tmp_path / "jobs.yml").write_text("poll_seconds: 1\n")
    env = {**os.environ, "MUNIN_JOBS_FAKE_START_S": "0", "MUNIN_JOBS_FAKE_RUN_S": "1",
           "MUNIN_JOBS_CONFIG": str(tmp_path / "jobs.yml"), "SMTP_HOST": "", "JOBS_SMTP_HOST": ""}
    proc = subprocess.Popen(
        [sys.executable, "-m", "munin_jobs", "serve", "--fake", "--socket", str(sock),
         "--root", str(tmp_path / "root"), "--db", str(tmp_path / "jobs.db")],
        cwd=JOBS, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    client = httpx.Client(transport=httpx.HTTPTransport(uds=str(sock)), base_url="http://broker", timeout=5)
    try:
        for _ in range(100):
            try:
                if client.get("/health").status_code == 200:
                    break
            except httpx.TransportError:
                time.sleep(0.1)
        else:
            proc.kill()
            raise AssertionError(proc.stdout.read().decode() if proc.stdout else "no output")
        yield client, sock
    finally:
        client.close()
        proc.terminate()
        proc.wait(10)


def test_fake_service_runs_a_job(served):
    client, sock = served
    assert stat.S_IMODE(os.stat(sock).st_mode) == 0o660
    assert client.get("/health").json()["backend"] == "fake"
    who = {"X-Munin-User": "u12", "X-Munin-Email": "person@example.org"}
    job = client.post("/jobs", headers=who, json={"name": "smoke", "entry": "run.py"}).json()
    assert client.put(f"/jobs/{job['id']}/files/in/run.py", headers=who, content=b"print(1)\n").status_code == 200
    assert client.post(f"/jobs/{job['id']}/submit", headers=who).json()["state"] == "queued"
    deadline = time.time() + 20
    state = None
    while time.time() < deadline:
        state = client.get(f"/jobs/{job['id']}", headers=who).json()["state"]
        if state == "done":
            break
        time.sleep(0.2)
    assert state == "done"
    files = [f["path"] for f in client.get(f"/jobs/{job['id']}/files", headers=who).json()["files"]]
    assert "work/result.txt" in files


def test_helper_script_syntax_and_root_check():
    assert subprocess.run(["bash", "-n", str(HELPER)]).returncode == 0
    if os.geteuid() == 0:
        pytest.skip("running as root")
    r = subprocess.run(["bash", str(HELPER), "create", "j3f9a0c1b2d4e"], capture_output=True, text=True)
    assert r.returncode == 2 and "must run as root" in r.stderr
