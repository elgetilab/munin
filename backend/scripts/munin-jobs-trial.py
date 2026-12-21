#!/usr/bin/env python3
"""Munin jobs trial (Hugin docs/MUNIN-JOBS-RUNBOOK.md step 11) without a browser.

Runs the seven admin trial jobs one after another through the broker's own
socket, the same calls the Compute page makes through the gateway (draft,
upload, submit, poll, cancel, file list), and prints one line per trial.

    sudo python3 backend/scripts/munin-jobs-trial.py [--user KEY] [--email ADDR] [--only NAME ...]

--user is the X-Munin-User key the jobs belong to (default "trial-admin", a
key no person has; pass your own u<id> to see the jobs on your Compute page).
--email turns on the end-of-job mail to that address (default: no mail).
The broker must be accepting jobs (admin tab, or PUT /admin/jobs/settings).
Stdlib only, so the system python3 runs it as root.
"""
from __future__ import annotations

import argparse
import http.client
import json
import socket
import sys
import time

SOCK = "/opt/munin/run/jobs/broker.sock"

NOTEBOOK = json.dumps({
    "cells": [{"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [],
               "source": ["import os, matplotlib.pyplot as plt\n",
                          "plt.plot([1, 2, 3]); plt.savefig('p.png')\n",
                          "print('HOME', os.environ.get('HOME'))"]}],
    "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"}},
    "nbformat": 4, "nbformat_minor": 5}).encode()

# name, image, entry, file body, resources, expected state, expected output paths, cancel after running
TRIALS = [
    ("cpu", "sci-python", "fit.py",
     b"import numpy as np\nx = np.linspace(0, 1, 100)\nnp.savetxt('out.csv', np.c_[x, 3 * x + 1], delimiter=',')\nprint('ok')\n",
     {"cpus": 2, "mem_gb": 8, "time_min": 10}, "done", ["work/out.csv"], False),
    ("gpu", "pytorch-cuda", "gpu.py",
     b"import torch\nprint('devices', torch.cuda.device_count())\n"
     b"a = torch.randn(4096, 4096, device='cuda')\nprint('matmul', float((a @ a).sum()))\n",
     {"cpus": 2, "mem_gb": 8, "gpus": 1, "time_min": 10}, "done", [], False),
    ("notebook", "sci-python", "nb.ipynb", NOTEBOOK,
     {"cpus": 1, "mem_gb": 4, "time_min": 10}, "done", ["work/nb.out.ipynb", "work/p.png"], False),
    ("time limit", "sci-python", "sleep.py", b"import time\ntime.sleep(600)\n",
     {"cpus": 1, "mem_gb": 1, "time_min": 1}, "timeout", [], False),
    ("out of memory", "sci-python", "oom.py",
     b"import numpy as np\na = np.ones(4 * 1024 ** 3 // 8)\nprint(a.sum())\n",
     {"cpus": 1, "mem_gb": 1, "time_min": 5}, "oom", [], False),
    ("failing script", "sci-python", "fail.py", b"raise RuntimeError('deliberate failure')\n",
     {"cpus": 1, "mem_gb": 1, "time_min": 5}, "failed", [], False),
    ("cancel", "sci-python", "sleep.py", b"import time\ntime.sleep(600)\n",
     {"cpus": 1, "mem_gb": 1, "time_min": 10}, "cancelled", [], True),
]
END = {"done", "failed", "cancelled", "timeout", "oom", "expired"}


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path: str):
        super().__init__("broker", timeout=60)
        self.path = path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(60)
        s.connect(self.path)
        self.sock = s


class Broker:
    def __init__(self, sock: str, user: str, email: str):
        self.sock, self.hdr = sock, {"X-Munin-User": user}
        if email:
            self.hdr["X-Munin-Email"] = email

    def req(self, method: str, path: str, body: object = None, raw: bytes | None = None) -> tuple[int, object]:
        c = UnixHTTP(self.sock)
        h = dict(self.hdr)
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        if data is not None:
            h["Content-Length"] = str(len(data))
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        txt = r.read()
        c.close()
        try:
            return r.status, json.loads(txt or b"null")
        except ValueError:
            return r.status, txt.decode(errors="replace")


def ok(st: int, b: object, what: str) -> object:
    if st >= 300:
        raise RuntimeError(f"{what}: HTTP {st} {b}")
    return b


def run_trial(br: Broker, t: tuple, notify: bool, limit_s: int) -> dict:
    name, image, entry, data, res, want, outputs, cancel = t
    job = ok(*br.req("POST", "/jobs", {"name": f"trial: {name}", "image": image, "entry": entry,
                                       "resources": res, "notify": notify}), "create")
    jid = job["id"]
    ok(*br.req("PUT", f"/jobs/{jid}/files/in/{entry}", raw=data), "upload")
    ok(*br.req("POST", f"/jobs/{jid}/submit"), "submit")
    t0, cancelled, seen = time.time(), False, []
    while True:
        j = ok(*br.req("GET", f"/jobs/{jid}"), "get")
        if not seen or seen[-1] != j["state"]:
            seen.append(j["state"])
        if cancel and not cancelled and j["state"] == "running":
            time.sleep(5)
            ok(*br.req("POST", f"/jobs/{jid}/cancel"), "cancel")
            cancelled = True
        if j["state"] in END:
            break
        if time.time() - t0 > limit_s:
            return {"name": name, "id": jid, "pass": False, "note": f"still {j['state']} after {limit_s}s"}
        time.sleep(3)
    files = ok(*br.req("GET", f"/jobs/{jid}/files"), "files")
    paths = {f["path"] for f in files["files"]}
    _, log = br.req("GET", f"/jobs/{jid}/log?offset=0")
    text = log.get("text", "") if isinstance(log, dict) else str(log)
    notes = []
    if j["state"] != want:
        notes.append(f"state {j['state']} (want {want}, reason {j.get('reason')})")
    missing = [p for p in outputs if p not in paths]
    if missing:
        notes.append("missing " + ",".join(missing))
    stray = sorted(p for p in paths if p.startswith("work/") and ("/tmp" in p or p.split("/")[1].startswith(("tmp", "matplotlib", ".ipython"))))
    if stray:
        notes.append("scratch in results: " + ",".join(stray[:3]))
    if name == "gpu" and "devices 1" not in text:
        notes.append("log lacks 'devices 1'")
    if name == "failing script" and (j.get("exit_code") != 1 or "deliberate failure" not in text):
        notes.append(f"exit_code {j.get('exit_code')}, traceback {'in' if 'deliberate failure' in text else 'not in'} log")
    tail = " | ".join(l for l in text.strip().splitlines()[-2:])[:160]
    return {"name": name, "id": jid, "pass": not notes, "states": "->".join(seen), "secs": int(time.time() - t0),
            "files": sorted(paths), "note": "; ".join(notes) or "ok", "log": tail}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--user", default="trial-admin")
    ap.add_argument("--email", default="")
    ap.add_argument("--socket", default=SOCK)
    ap.add_argument("--only", nargs="*", default=None, help="trial names to run (default: all)")
    ap.add_argument("--timeout", type=int, default=900, help="seconds per trial (default 900)")
    ap.add_argument("--allow-fake", action="store_true", help=argparse.SUPPRESS)  # the script's own test
    a = ap.parse_args()
    br = Broker(a.socket, a.user, a.email)
    st, s = br.req("GET", "/admin/jobs/status")
    ok(st, s, "status")
    print(f"broker: backend {s['backend']}, accepting {s['accepting']}, pool {s['pool']['free']}/{s['pool']['size']} free")
    if (s["backend"] != "slurm" and not a.allow_fake) or not s["accepting"]:
        print("the broker must be on the slurm backend and accepting jobs", file=sys.stderr)
        return 2
    results = []
    for t in TRIALS:
        if a.only and t[0] not in a.only:
            continue
        print(f"--- {t[0]} ...", flush=True)
        try:
            r = run_trial(br, t, bool(a.email), a.timeout)
        except Exception as e:  # report and go on with the next trial
            r = {"name": t[0], "id": "-", "pass": False, "note": str(e)[:300]}
        results.append(r)
        print(f"    {'PASS' if r['pass'] else 'FAIL'} {r.get('states', '')} {r.get('secs', '')}s  {r['note']}")
        if r.get("files"):
            print(f"    files: {' '.join(r['files'])}")
        if r.get("log"):
            print(f"    log: {r['log']}")
    time.sleep(10)
    s = ok(*br.req("GET", "/admin/jobs/status"), "status")
    pool_ok = s["pool"]["free"] == s["pool"]["size"] and not s["pool"]["quarantined"]
    print(f"pool after: {s['pool']['free']}/{s['pool']['size']} free, quarantined {s['pool']['quarantined']}, "
          f"running {s['capacity']['running']}, queued {s['capacity']['queued']}")
    n = sum(r["pass"] for r in results)
    print(f"=== trials {n}/{len(results)} passed, pool {'clean' if pool_ok else 'NOT clean'}")
    return 0 if n == len(results) and pool_ok else 1


if __name__ == "__main__":
    sys.exit(main())
