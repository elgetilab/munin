"""/api/system reports what the running vLLM serves (context window, serving
object), caches the /v1/models probe, and does not mistake the llm-failover
standby for vLLM. /api/models uses the same window.

Run in the retrieval image (see tests/README.md); the LLM endpoint is faked.
Standalone: prints [PASS]/[FAIL] and exits non-zero on failure.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

CFG = tempfile.mkdtemp()
PROFILE = """MODEL_SLUG=test-model
MODEL_NAME=test-model
MODEL_DISPLAY=Test Model
VLLM_MAX_MODEL_LEN=65536
VLLM_MAX_MODEL_LEN_TP2=262144
"""
Path(CFG, "active-model.env").write_text(PROFILE)
os.environ["MUNIN_CONFIG_DIR"] = CFG
os.environ["VLLM_MODEL_NAME"] = "test-model"
os.environ["VLLM_MAX_MODEL_LEN"] = "65536"     # a stale container value
os.environ["VLLM_SERVE_PROFILE"] = "tp2"
os.environ["VLLM_MAX_NUM_SEQS"] = "8"
os.environ["VLLM_MAX_OUTPUT_TOKENS"] = "16384"
for m in [m for m in sys.modules if m == "model_facts"]:
    del sys.modules[m]

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402

failures = 0
calls = []
answer = {"status": 200, "json": None, "raise": False}


def check(name, ok):
    global failures
    failures += 0 if ok else 1
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


class FakeClient:
    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, **k):
        calls.append(url)
        if answer["raise"]:
            raise main.httpx.ConnectError("down")
        return FakeResponse(answer["status"], answer["json"])


main.httpx.AsyncClient = FakeClient
client = TestClient(main.app, raise_server_exceptions=False)


def system(status=200, body=None, raise_=False):
    main._VLLM_PROBE.update(at=0.0, ttl=0.0, val=None)
    answer.update(status=status, json=body, **{"raise": raise_})
    r = client.get("/api/system")
    return r.json() if r.status_code == 200 else {"_status": r.status_code}


UP = {"object": "list", "data": [{"id": "test-model", "owned_by": "vllm", "max_model_len": 262144}],
      "munin_llm": {"fallback_active": False, "secondary_model": "claude-haiku-5-5"}}
FAILOVER = {"object": "list", "data": [{"id": "test-model", "owned_by": "munin", "root": "claude-haiku-5-5"}],
            "munin_llm": {"fallback_active": True, "model": "claude-haiku-5-5",
                          "secondary_model": "claude-haiku-5-5"}}

f = system(body=UP)
check("vLLM up: window is the served one", f["backbone"]["context_window"] == 262144)
check("vLLM up: served", f["served"] is True)
s = f.get("serving") or {}
check("vLLM up: serving object", s.get("profile") == "tp2" and s.get("max_num_seqs") == 8
      and s.get("max_output_tokens") == 16384 and s.get("served_model") == "test-model"
      and s.get("model_mismatch") is False)
check("no service-hours.env: nulls", s.get("always_on") is None and s.get("service_window") is None)

f = system(body=FAILOVER)
check("failover: not served by vLLM", f["served"] is False and f["serving"]["served_model"] is None)
check("failover: window falls back to the container env", f["backbone"]["context_window"] == 65536)
check("failover: fallback still named", f["fallback"]["active"] is True)

f = system(raise_=True)
check("vLLM down: route still answers", "_status" not in f and f["served"] is False)
check("vLLM down: env window", f["backbone"]["context_window"] == 65536)

f = system(status=503, body={"error": {"message": "no LLM upstream available"},
                            "munin_llm": {"fallback_active": False}})
check("503: no served model", f["serving"]["served_model"] is None)

f = system(body={"data": [{"id": "other", "owned_by": "vllm", "max_model_len": 131072}]})
check("other model: mismatch flagged", f["serving"]["model_mismatch"] is True
      and f["serving"]["served_model"] == "other")

# Cache: a second call inside the TTL does not probe again.
system(body=UP)
n = len(calls)
client.get("/api/system")
check("probe is cached", len(calls) == n)

Path(CFG, "service-hours.env").write_text("ALWAYS_ON=0\nWINDOW_STOP=02:00\nWINDOW_START=06:00\nTZ=Europe/Berlin\n")
f = system(body=UP)
check("service window from the file", f["serving"]["always_on"] is False and f["serving"]["service_window"]
      == {"stop": "02:00", "start": "06:00", "tz": "Europe/Berlin"})

answer.update(status=200, json=UP, **{"raise": False})
m = client.get("/api/models").json()["data"][0]
check("/api/models window is the served one", m["context_window"] == 262144 and m["served"] is True)
answer.update(**{"raise": True})
m = client.get("/api/models").json()["data"][0]
check("/api/models down: env window", m["context_window"] == 65536 and m["served"] is False)

shutil.rmtree(CFG, ignore_errors=True)
print(f"\n{'ALL PASS' if not failures else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
