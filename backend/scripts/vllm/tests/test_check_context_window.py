"""
check-context-window.sh must not raise a window-drift alarm when the failover
router, not vLLM, would answer (or did answer) the probe.

Regression for 2026-12-14 06:01: the probe went out 3 s after vLLM came back,
llm-failover still routed to the hosted standby, the standby refused it (401),
and the check reported "BACKEND CONTEXT WINDOW LOOKS WRONG" on a correct window.

A stub backend serves /api/chat/completions on localhost and CTX_ROUTE_CMD
stands in for the router; no docker, vLLM or /opt access.

Run:
    python backend/scripts/vllm/tests/test_check_context_window.py
"""

from __future__ import annotations

import http.server
import json
import subprocess
import sys
import threading
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "check-context-window.sh"


class _Backend(http.server.BaseHTTPRequestHandler):
    done: dict = {}
    hits = 0

    def do_POST(self):  # noqa: N802
        type(self).hits += 1
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = f"event: done\ndata: {json.dumps(type(self).done)}\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _serve():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Backend)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


try:
    import pytest

    @pytest.fixture(scope="module")
    def srv():
        s = _serve()
        yield s
        s.shutdown()
except ImportError:
    pass


def _run(srv, route_json: str | None, done: dict, wait: int = 2):
    _Backend.done, _Backend.hits = done, 0
    route_cmd = "false" if route_json is None else f"echo '{route_json}'"
    env = {"PATH": "/usr/bin:/bin", "HUGIN_ENV": "/nonexistent",
           "BACKEND_URL": f"http://127.0.0.1:{srv.server_port}",
           "CTX_ROUTE_CMD": route_cmd, "CTX_ROUTE_WAIT": str(wait), "CTX_ROUTE_POLL": "1"}
    r = subprocess.run(["bash", str(SCRIPT), "131072"], env=env,
                       capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout + r.stderr, _Backend.hits


PRIMARY = json.dumps({"route": "primary", "primary_model": "qwen4"})
STANDBY = json.dumps({"route": "secondary", "primary_model": "qwen4"})
EMPTY = {"usage": {"prompt_tokens": 0, "completion_tokens": 0}, "finish_reason": "stop"}
GOOD = {"usage": {"prompt_tokens": 72000, "completion_tokens": 2400},
        "finish_reason": "stop", "model": "qwen4"}


def test_waits_out_the_standby_and_skips_without_probing(srv):
    code, out, hits = _run(srv, STANDBY, EMPTY)
    assert code == 0 and hits == 0, out
    assert "skipping assertion" in out and "LOOKS WRONG" not in out, out


def test_answer_from_the_standby_is_not_a_window_alarm(srv):
    code, out, hits = _run(srv, PRIMARY, dict(EMPTY, model="claude-haiku-5-5"))
    assert code == 0 and hits == 1, out
    assert "failover standby" in out and "LOOKS WRONG" not in out, out


def test_empty_answer_from_vllm_still_alarms(srv):
    code, out, _ = _run(srv, PRIMARY, dict(EMPTY, model="qwen4"))
    assert code == 1 and "LOOKS WRONG" in out, out


def test_good_answer_passes(srv):
    code, out, _ = _run(srv, PRIMARY, GOOD)
    assert code == 0 and "[ctx-check] OK" in out, out


def test_no_router_probes_as_before(srv):
    code, out, hits = _run(srv, None, GOOD)
    assert code == 0 and hits == 1 and "[ctx-check] OK" in out, out
    code, out, _ = _run(srv, None, EMPTY)
    assert code == 1 and "LOOKS WRONG" in out, out


if __name__ == "__main__":
    server = _serve()
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t(server)
            print(f"PASS {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
    server.shutdown()
    sys.exit(1 if failed else 0)
