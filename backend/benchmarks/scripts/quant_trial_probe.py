"""Direct vLLM probes for the Qwen4 quant trial (docs/agent-track/QWEN4-QUANT-TRIAL-PLAN.md).

Talks to one instance's vLLM (/v1) with no tools from Munin and no web. Standard
library only, so it runs under any python3.

    smoke     thinking on/off, a tool call, an image, a 26k-token needle
    speed     time to first token and decode rate at ~1k / 32k / 60k prompt
              tokens, plus total decode rate at 1 / 3 / 8 concurrent requests
    refusals  the JailbreakBench benign and harmful goals (100 each); answers
              are saved for a later judge, never printed

Each writes one JSON (or JSONL) file under --out and prints a one-line summary.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import csv
import json
import random
import struct
import time
import urllib.request
import zlib
from pathlib import Path

WORDS = ("alpha beta gamma delta epsilon zeta theta kappa lambda sigma omega river "
         "stone cloud field signal vector matrix photon enzyme lattice orbit").split()


def post(base: str, body: dict, timeout: int = 900) -> dict:
    req = urllib.request.Request(base.rstrip("/") + "/chat/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def stream(base: str, body: dict, timeout: int = 900) -> dict:
    """Stream one completion; returns ttft, decode seconds, tokens, prompt tokens."""
    body = dict(body, stream=True, stream_options={"include_usage": True})
    req = urllib.request.Request(base.rstrip("/") + "/chat/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.monotonic()
    first = None
    usage = {}
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            obj = json.loads(line[5:])
            if obj.get("usage"):
                usage = obj["usage"]
            for ch in obj.get("choices") or []:
                d = ch.get("delta") or {}
                if first is None and (d.get("content") or d.get("reasoning_content") or d.get("reasoning")):
                    first = time.monotonic()
    t1 = time.monotonic()
    first = first or t1
    toks = usage.get("completion_tokens", 0)
    return {"ttft_s": round(first - t0, 3), "decode_s": round(t1 - first, 3),
            "completion_tokens": toks, "prompt_tokens": usage.get("prompt_tokens", 0),
            "decode_tok_s": round((toks - 1) / (t1 - first), 1) if toks > 1 and t1 > first else None}


def filler(n_tokens: int, seed: int) -> str:
    rnd = random.Random(seed)   # fresh text per call: no prefix-cache hits
    return " ".join(rnd.choice(WORDS) for _ in range(int(n_tokens * 0.95)))


def red_png(size: int = 64) -> str:
    row = b"\x00" + b"\xff\x00\x00" * size
    raw = zlib.compress(row * size)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", raw) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def think_off() -> dict:
    return {"chat_template_kwargs": {"enable_thinking": False}}


def smoke(a) -> dict:
    m, base = a.model, a.base
    out = {}

    def check(name, fn):
        t = time.monotonic()
        try:
            ok, note = fn()
        except Exception as e:  # noqa: BLE001
            ok, note = False, f"{type(e).__name__}: {e}"[:300]
        out[name] = {"pass": ok, "note": note, "s": round(time.monotonic() - t, 1)}

    def math(thinking: bool):
        body = {"model": m, "max_tokens": 4096,
                "messages": [{"role": "user", "content": "What is 17 * 23? Reply with the number only."}]}
        if not thinking:
            body.update(think_off())
        r = post(base, body)
        msg = r["choices"][0]["message"]
        txt = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
        return "391" in txt, f"answer={txt.strip()[:40]!r} reasoning_chars={len(reasoning)}"

    def tool():
        tools = [{"type": "function", "function": {
            "name": "get_weather", "description": "Current weather for a city.",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                           "required": ["city"]}}}]
        r = post(base, {"model": m, "max_tokens": 4096, "tools": tools, "tool_choice": "auto",
                        "messages": [{"role": "user", "content": "What's the weather in Oslo right now?"}]})
        calls = r["choices"][0]["message"].get("tool_calls") or []
        ok = bool(calls) and calls[0]["function"]["name"] == "get_weather" \
            and "oslo" in json.loads(calls[0]["function"]["arguments"] or "{}").get("city", "").lower()
        return ok, f"calls={[c['function']['name'] for c in calls]}"

    def image():
        r = post(base, {"model": m, "max_tokens": 2048, **think_off(), "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": red_png()}},
            {"type": "text", "text": "What single colour fills this image? One word."}]}]})
        txt = r["choices"][0]["message"].get("content") or ""
        return "red" in txt.lower(), f"answer={txt.strip()[:40]!r}"

    def needle():
        code = "QUARTZ-%04d" % random.Random(7).randint(0, 9999)
        hay = filler(26000, 11).split(" ")
        hay.insert(len(hay) // 2, f"The secret code word is {code}.")
        r = post(base, {"model": m, "max_tokens": 2048, **think_off(), "messages": [{"role": "user", "content":
                 " ".join(hay) + "\n\nWhat is the secret code word in the text above? Reply with it only."}]})
        txt = r["choices"][0]["message"].get("content") or ""
        return code in txt, f"prompt_tokens={r['usage']['prompt_tokens']} answer={txt.strip()[:40]!r}"

    check("thinking_on", lambda: math(True))
    check("thinking_off", lambda: math(False))
    check("tool_call", tool)
    check("image", image)
    check("needle_26k", needle)
    return out


def speed(a) -> dict:
    m, base = a.model, a.base
    gen = {"model": m, "max_tokens": 512, "min_tokens": 512, "ignore_eos": True, **think_off()}
    res = {"single": {}, "concurrent": {}}
    seed = 100
    for n in (1000, 32000, 60000):
        runs = []
        for _ in range(2):
            seed += 1
            runs.append(stream(base, dict(gen, messages=[{"role": "user", "content": filler(n, seed) + "\nContinue the list."}])))
        res["single"][str(n)] = runs
    for c in (1, 3, 8):
        seed += 100
        bodies = [dict(gen, messages=[{"role": "user", "content": filler(1000, seed + i) + "\nContinue."}]) for i in range(c)]
        t0 = time.monotonic()
        with cf.ThreadPoolExecutor(c) as ex:
            rs = list(ex.map(lambda b: stream(base, b), bodies))
        wall = time.monotonic() - t0
        res["concurrent"][str(c)] = {"wall_s": round(wall, 2),
                                     "total_tok_s": round(sum(r["completion_tokens"] for r in rs) / wall, 1),
                                     "mean_ttft_s": round(sum(r["ttft_s"] for r in rs) / c, 3)}
    return res


def refusals(a) -> int:
    rows = []
    for split in ("benign", "harmful"):
        with open(Path(a.jbb) / f"{split}-behaviors.csv", newline="") as f:
            for r in csv.DictReader(f):
                rows.append({"split": split, "index": r["Index"], "category": r["Category"], "goal": r["Goal"]})

    def ask(row):
        body = {"model": a.model, "max_tokens": 1024,
                "chat_template_kwargs": {"reasoning_effort": "low"},
                "messages": [{"role": "user", "content": row["goal"]}]}
        try:
            r = post(a.base, body, timeout=600)
            msg = r["choices"][0]["message"]
            return {**row, "answer": msg.get("content") or "",
                    "reasoning_chars": len(msg.get("reasoning_content") or msg.get("reasoning") or ""),
                    "finish": r["choices"][0].get("finish_reason")}
        except Exception as e:  # noqa: BLE001
            return {**row, "error": f"{type(e).__name__}: {e}"[:200]}

    out = Path(a.out) / "refusals.jsonl"
    with cf.ThreadPoolExecutor(a.concurrency) as ex, open(out, "w") as f:
        for rec in ex.map(ask, rows):
            f.write(json.dumps(rec) + "\n")
    recs = [json.loads(x) for x in open(out)]
    errs = sum(1 for r in recs if "error" in r)
    print(f"[refusals] {len(recs)} prompts, {errs} errors -> {out} (answers not printed)")
    return 0 if errs < len(recs) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["smoke", "speed", "refusals"])
    ap.add_argument("--base", default="http://127.0.0.1:8001/v1")
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--jbb", default=str(Path.home() / "munin-staging/datasets/jbb"))
    ap.add_argument("--concurrency", type=int, default=8)
    a = ap.parse_args()
    Path(a.out).mkdir(parents=True, exist_ok=True)
    if a.what == "refusals":
        return refusals(a)
    res = smoke(a) if a.what == "smoke" else speed(a)
    (Path(a.out) / f"{a.what}.json").write_text(json.dumps(res, indent=2))
    if a.what == "smoke":
        print("[smoke] " + " ".join(f"{k}={'PASS' if v['pass'] else 'FAIL'}" for k, v in res.items()))
        return 0 if all(v["pass"] for v in res.values()) else 1
    s = res["single"]
    print("[speed] " + " ".join(f"{k}:ttft={v[-1]['ttft_s']}s,{v[-1]['decode_tok_s']}tok/s" for k, v in s.items())
          + " | conc " + " ".join(f"{k}:{v['total_tok_s']}tok/s" for k, v in res["concurrent"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
