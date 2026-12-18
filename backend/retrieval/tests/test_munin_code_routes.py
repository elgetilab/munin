"""GET /api/munin-code/approved serves the gate's approved.json, 404s with
{"detail": "none approved"} when there is none (missing, corrupt, wrong
shape), and is registered on the main app without auth.

Hermetic. Standalone: prints [PASS]/[FAIL] and exits non-zero on failure.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

TMP = Path(tempfile.mkdtemp())
os.environ["MUNIN_CODE_APPROVED"] = str(TMP / "approved.json")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import munin_code_routes  # noqa: E402

failures = 0


def check(name, ok):
    global failures
    failures += 0 if ok else 1
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")


app = FastAPI()
app.include_router(munin_code_routes.router)
client = TestClient(app)
path = TMP / "approved.json"

DOC = {
    "version": "0.30.6", "tag": "v0.30.6", "tested_at": "2026-12-18T09:30:00Z",
    "assets": {
        "linux-x64": {"name": "qwen-code-linux-x64.tar.gz", "sha256": "a" * 64},
        "linux-arm64": {"name": "qwen-code-linux-arm64.tar.gz", "sha256": "b" * 64},
        "win-x64": {"name": "qwen-code-win-x64.zip", "sha256": "c" * 64},
    },
    "suite": {"passed": 3, "total": 3},
}


def test_missing_is_404():
    if path.exists():
        path.unlink()
    r = client.get("/api/munin-code/approved")
    check("missing file -> 404 none approved",
          r.status_code == 404 and r.json() == {"detail": "none approved"})


def test_approved_served():
    path.write_text(json.dumps({**DOC, "extra": "not served"}))
    r = client.get("/api/munin-code/approved")
    check("approved.json -> 200 with the contract fields",
          r.status_code == 200 and r.json() == DOC)


def test_corrupt_and_partial_are_404():
    path.write_text("{not json")
    check("corrupt -> 404", client.get("/api/munin-code/approved").status_code == 404)
    bad = json.loads(json.dumps(DOC))
    del bad["assets"]["win-x64"]
    path.write_text(json.dumps(bad))
    check("missing platform -> 404", client.get("/api/munin-code/approved").status_code == 404)


def test_registered_on_main_app():
    # Read main.py rather than importing it (heavy, needs the container).
    src = (HERE.parent / "main.py").read_text()
    check("main.py includes the router",
          "from munin_code_routes import router" in src
          and "app.include_router(munin_code_router)" in src)


if __name__ == "__main__":
    test_missing_is_404()
    test_approved_served()
    test_corrupt_and_partial_are_404()
    test_registered_on_main_app()
    sys.exit(1 if failures else 0)
