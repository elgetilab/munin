#!/bin/bash
# ==============================================================================
# check-context-window.sh EXPECTED_WINDOW
# ==============================================================================
# Post-launch assertion: confirm the BACKEND (retrieval service) actually
# budgets answers against EXPECTED_WINDOW tokens, not a smaller stale window.
#
# This guards the exact failure mode that slipped through once: vLLM serves the
# right window (/v1/models max_model_len is correct) but the retrieval container
# was left on an old VLLM_MAX_MODEL_LEN, so the backend silently clamps every
# long answer to the floor (256 tokens, finish_reason=length). The vLLM-layer
# checks all pass while users get truncated replies.
#
# It sends one large probe prompt through /api/chat/completions and inspects the
# `done` event usage. Non-fatal by design: it logs a loud WARNING and returns 1
# on mismatch (the live service is fine; this is a config-drift alarm, not a
# reason to fail the job or kill vLLM).
# ==============================================================================
set -u
EXPECTED="${1:?usage: check-context-window.sh EXPECTED_WINDOW}"
BACKEND_URL="${BACKEND_URL:-http://127.0.0.1:8080}"
# With MUNIN_GATEWAY_TOKEN set on retrieval, this probe's identity header must
# carry the gateway token (gateway_token_guard.py), or it gets a 401 and raises
# a false drift warning. The vLLM job runs as root and sources cluster.env
# without exporting it, so fall back to reading the key from the file.
HUGIN_ENV="${HUGIN_ENV:-/opt/hugin/config/cluster.env}"
if [ -z "${MUNIN_GATEWAY_TOKEN:-}" ] && [ -r "$HUGIN_ENV" ]; then
    MUNIN_GATEWAY_TOKEN=$(grep -E '^MUNIN_GATEWAY_TOKEN=' "$HUGIN_ENV" | tail -n1 | cut -d= -f2- | tr -d '"')
fi
export MUNIN_GATEWAY_TOKEN="${MUNIN_GATEWAY_TOKEN:-}"

# Wait for the failover router (llm-failover) to route to vLLM again. During a
# vLLM restart it moves to the hosted standby and comes back only after a run of
# healthy probes, about 25 s after vLLM answers. A probe sent in that gap is
# answered by the standby (or refused by it: 401 on 2026-12-14 06:01), which
# says nothing about the window. CTX_ROUTE_CMD prints the router's `munin_llm`
# JSON (route, primary_model); empty output or a failure means no router, so
# the probe goes ahead unchanged.
ROUTE_WAIT="${CTX_ROUTE_WAIT:-90}"
ROUTE_POLL="${CTX_ROUTE_POLL:-5}"
ROUTE_CMD="${CTX_ROUTE_CMD:-docker exec munin-retrieval python3 -c 'import json,urllib.request; print(json.dumps(json.load(urllib.request.urlopen(\"http://llm-failover:8000/v1/models\", timeout=5)).get(\"munin_llm\") or {}))'}"
ROUTE=""; PRIMARY_MODEL=""
_route_info() {
    bash -c "$ROUTE_CMD" 2>/dev/null | python3 -c '
import json, sys
try:
    d = json.loads(sys.stdin.read() or "{}")
except Exception:
    d = {}
print(d.get("route") or "", d.get("primary_model") or "")' 2>/dev/null
}
_waited=0
while :; do
    read -r ROUTE PRIMARY_MODEL <<< "$(_route_info)"
    [ -z "$ROUTE" ] || [ "$ROUTE" = "primary" ] && break
    if [ "$_waited" -ge "$ROUTE_WAIT" ]; then
        echo "[ctx-check] WARN: llm-failover still routes to '$ROUTE' after ${ROUTE_WAIT}s; skipping assertion (a probe now would test the standby, not vLLM)"
        exit 0
    fi
    sleep "$ROUTE_POLL"; _waited=$((_waited + ROUTE_POLL))
done
[ "$_waited" -gt 0 ] && echo "[ctx-check] llm-failover back on vLLM after ${_waited}s"

python3 - "$EXPECTED" "$BACKEND_URL" "$PRIMARY_MODEL" <<'PY'
import json, os, sys, urllib.request

expected = int(sys.argv[1])
url = sys.argv[2].rstrip("/") + "/api/chat/completions"
primary_model = sys.argv[3] if len(sys.argv) > 3 else ""

# Prompt sized to ~55% of the expected window: comfortably inside the right
# window (leaves ~45% headroom for output) but LARGER than the next-smaller
# mode's window, so a backend stuck on a stale-small window trims this prompt
# and floors the output -> the clamp signature we assert against below.
sentence = "The quick brown fox jumps over the lazy dog near the riverbank. "
reps = max(1, int(expected * 0.55) // 16)  # ~16 tokens per repetition
filler = sentence * reps
prompt = ("Below is filler text to IGNORE.\n\n" + filler +
          "\n\nEND OF FILLER.\n\nNow your only task: count from 1 to 600, "
          "one integer per line, nothing else. Do not stop early.")

body = {"persona": "munin", "ephemeral": True,
        "messages": [{"role": "user", "content": prompt}]}
_gw = os.environ.get("MUNIN_GATEWAY_TOKEN", "").strip()
gw_headers = {"X-Munin-Gateway-Token": _gw} if _gw else {}
req = urllib.request.Request(
    url, data=json.dumps(body).encode(),
    headers={"Content-Type": "application/json",
             **gw_headers,
             "X-Munin-Email": "ctx-probe@localhost",
             "X-Munin-Ephemeral": "true",
             "Accept": "text/event-stream"},
    method="POST")

done = None
event = None
try:
    with urllib.request.urlopen(req, timeout=180) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").rstrip("\n")
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                p = line[5:].strip()
                if not p or p == "[DONE]":
                    continue
                try:
                    obj = json.loads(p)
                except Exception:
                    continue
                if event == "done" or (isinstance(obj, dict) and "usage" in obj):
                    done = obj
except Exception as e:
    # A transient probe failure is not evidence of a window regression; don't
    # cry wolf. Warn quietly and pass.
    print(f"[ctx-check] WARN: could not reach backend ({e}); skipping assertion")
    sys.exit(0)

if not done:
    print("[ctx-check] WARN: no done event captured; skipping assertion")
    sys.exit(0)

# Answered by anything but vLLM (the router fell back mid-probe): the result
# says nothing about the window, so don't raise a drift alarm.
answered_by = done.get("model") or ""
if primary_model and answered_by and answered_by != primary_model:
    print(f"[ctx-check] WARN: probe answered by {answered_by!r}, not {primary_model!r} "
          "(failover standby); skipping assertion")
    sys.exit(0)

u = done.get("usage") or {}
pt = u.get("prompt_tokens", 0)
ct = u.get("completion_tokens", 0)
fr = done.get("finish_reason")
print(f"[ctx-check] expected_window={expected} prompt_tokens={pt} "
      f"completion_tokens={ct} finish_reason={fr}")

# Two failure signatures, both meaning the backend isn't serving this window:
#   - clamp: a large prompt whose answer was floored and cut off
#     (completion_tokens at the floor, finish_reason=length).
#   - no answer: the probe produced no usable output at all (zero tokens) -
#     e.g. the prompt overflowed a too-small window and errored out.
# A backend on the correct window finishes the count (finish_reason=stop) with
# completion_tokens well above the 256-token floor.
clamped = ct <= 300 and fr == "length"
no_answer = pt == 0 or ct == 0
if clamped or no_answer:
    reason = ("clamped a %d-token prompt to %d output tokens (%s)" % (pt, ct, fr)
              if clamped else
              "produced no usable answer (prompt_tokens=%d completion_tokens=%d)"
              % (pt, ct))
    bar = "=" * 70
    print(bar)
    print("[ctx-check] WARN: BACKEND CONTEXT WINDOW LOOKS WRONG.")
    print(f"  vLLM serves {expected} tokens but the backend {reason}.")
    print("  The retrieval container is probably on a stale VLLM_MAX_MODEL_LEN.")
    print("  Recreate it with the right window:")
    print(f"    cd /opt/munin/docker && sudo VLLM_MAX_MODEL_LEN={expected} \\")
    print("      docker compose --profile rag up -d --force-recreate retrieval")
    print(bar)
    sys.exit(1)

print(f"[ctx-check] OK: backend budgets against the full {expected}-token window.")
PY
