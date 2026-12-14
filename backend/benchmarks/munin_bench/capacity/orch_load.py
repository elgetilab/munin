"""Load a mapped orchestrator endpoint with main-loop-shaped streams (Phase 3.4g, C1).

    python -m munin_bench.capacity.orch_load dump-schema --out schema.json
    python -m munin_bench.capacity.orch_load run --url http://127.0.0.1:8202 \\
        --model qwen3.8-flash-next --schema schema.json --out c1.jsonl \\
        --prompt-tokens 8000,24000,40000 --turns 1,2,3,4 [--cold-join] [--overflow]
    python -m munin_bench.capacity.orch_load run ... --dry-run     # print one request's shape

Sends nothing to the default backbone: only --url is contacted. The key comes
from --key-file (default ~/.config/munin-flash/api-key) and is never printed.

A "turn" is ``--calls`` streaming calls (default 6) that share a growing
prefix: each call appends the previous answer and a synthetic tool result of
about ``--grow`` tokens, the shape of a main-loop turn. Turns in one step
start ``--stagger`` seconds apart. Per call it records the time to the first
SSE line and to the first non-empty delta (separately: Basalt sends a
role-only chunk and keep-alives before any token), completion tokens, decode
rate after the first delta, cached prompt tokens, and any error.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Optional

import httpx

KEY_FILE = Path.home() / ".config" / "munin-flash" / "api-key"
CHARS_PER_TOKEN = 4.0     # synthetic English filler; the server's count is recorded too

_FILLER = (
    "The protein was expressed in E. coli, purified by affinity chromatography and "
    "labelled at two engineered cysteines. Distance distributions were measured at "
    "50 K with a four-pulse sequence and analysed by Tikhonov regularisation. "
)


def filler(tokens: int, nonce: str) -> str:
    """About ``tokens`` tokens of text, unique per ``nonce`` so prefixes differ by turn."""
    n = max(1, int(tokens * CHARS_PER_TOKEN / len(_FILLER)))
    return f"[{nonce}] " + _FILLER * n


def build_body(model: str, messages: list, *, schema: Optional[list], max_tokens: int,
               budget: int, effort: str) -> dict:
    body = {"model": model, "messages": messages, "stream": True,
            "stream_options": {"include_usage": True}, "max_tokens": max_tokens,
            "temperature": 1.0, "top_p": 0.95, "top_k": 20,
            "chat_template_kwargs": {"enable_thinking": True, "reasoning_effort": effort}}
    if budget:
        body["reasoning_budget_tokens"] = min(budget, max_tokens // 2)
    if schema:
        body["tools"] = schema
        body["tool_choice"] = "auto"
    return body


def first_messages(prompt_tokens: int, nonce: str) -> list:
    return [{"role": "system", "content": "You are a research assistant. " + filler(1000, "sys")},
            {"role": "user", "content": filler(max(0, prompt_tokens - 1000), nonce)
             + "\n\nSummarise the methods above in three sentences."}]


def _delta_has_text(chunk: dict) -> bool:
    for ch in chunk.get("choices") or []:
        d = (ch or {}).get("delta") or {}
        if d.get("content") or d.get("reasoning") or d.get("reasoning_content") or d.get("tool_calls"):
            return True
    return False


async def one_call(client: httpx.AsyncClient, url: str, headers: dict, body: dict) -> dict:
    t0 = time.monotonic()
    out: dict = {"t_first_line": None, "t_first_delta": None, "t_end": None,
                 "completion_tokens": None, "prompt_tokens": None, "cached_tokens": None,
                 "error": None, "inband_error": None, "text": ""}
    text: list[str] = []
    try:
        async with client.stream("POST", f"{url}/v1/chat/completions", json=body,
                                 headers=headers) as r:
            if r.status_code != 200:
                out["error"] = f"HTTP {r.status_code}: {(await r.aread()).decode(errors='ignore')[:300]}"
                return out
            async for line in r.aiter_lines():
                if out["t_first_line"] is None and line:
                    out["t_first_line"] = time.monotonic() - t0
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except ValueError:
                    continue
                if chunk.get("error"):
                    out["inband_error"] = str(chunk["error"])[:300]
                if out["t_first_delta"] is None and _delta_has_text(chunk):
                    out["t_first_delta"] = time.monotonic() - t0
                for ch in chunk.get("choices") or []:
                    c = ((ch or {}).get("delta") or {}).get("content")
                    if c:
                        text.append(c)
                u = chunk.get("usage")
                if u:
                    out["completion_tokens"] = u.get("completion_tokens")
                    out["prompt_tokens"] = u.get("prompt_tokens")
                    out["cached_tokens"] = (u.get("prompt_tokens_details") or {}).get("cached_tokens")
    except httpx.HTTPError as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    out["t_end"] = time.monotonic() - t0
    out["text"] = "".join(text)[-2000:]
    if out["completion_tokens"] and out["t_first_delta"] is not None:
        span = out["t_end"] - out["t_first_delta"]
        out["decode_tok_s"] = round(out["completion_tokens"] / span, 1) if span > 0 else None
    return out


async def one_turn(client, args, headers, schema, prompt_tokens: int, nonce: str,
                   delay: float, step: str, sink) -> None:
    await asyncio.sleep(delay)
    messages = first_messages(prompt_tokens, nonce)
    for i in range(args.calls):
        body = build_body(args.model, messages, schema=schema, max_tokens=args.max_tokens,
                          budget=args.budget, effort=args.effort)
        res = await one_call(client, args.url, headers, body)
        res.update(step=step, turn=nonce, call=i + 1, prompt_tokens_local=_approx(messages, schema))
        sink(res)
        messages = messages + [
            {"role": "assistant", "content": res.get("text") or "(no answer)"},
            {"role": "user", "content": "Tool result:\n" + filler(args.grow, f"{nonce}-{i}")
             + "\n\nContinue."}]


def _approx(messages: list, schema: Optional[list]) -> int:
    chars = sum(len(m.get("content") or "") for m in messages) + len(json.dumps(schema or []))
    return int(chars / CHARS_PER_TOKEN)


def summarise(rows: list[dict]) -> dict:
    out: dict = {}
    for step in dict.fromkeys(r["step"] for r in rows):
        rs = [r for r in rows if r["step"] == step]
        fd = sorted(r["t_first_delta"] for r in rs if r["t_first_delta"] is not None)
        dec = [r["decode_tok_s"] for r in rs if r.get("decode_tok_s")]
        out[step] = {
            "calls": len(rs),
            "errors": sum(bool(r["error"]) for r in rs),
            "inband_errors": sum(bool(r["inband_error"]) for r in rs),
            "first_delta_p50": round(statistics.median(fd), 1) if fd else None,
            "first_delta_p95": round(fd[min(len(fd) - 1, int(0.95 * len(fd)))], 1) if fd else None,
            "first_line_p50": round(statistics.median(
                [r["t_first_line"] for r in rs if r["t_first_line"] is not None] or [0]), 2),
            "decode_tok_s_mean": round(statistics.mean(dec), 1) if dec else None,
            "cached_share": round(sum(r.get("cached_tokens") or 0 for r in rs)
                                  / max(1, sum(r.get("prompt_tokens") or 0 for r in rs)), 3),
        }
    return out


def _key(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        sys.exit(f"cannot read the key file {path}")


async def cmd_run(args) -> int:
    schema = json.loads(Path(args.schema).read_text()) if args.schema else None
    if args.dry_run:
        body = build_body(args.model, first_messages(8000, "dry"), schema=schema,
                          max_tokens=args.max_tokens, budget=args.budget, effort=args.effort)
        shown = {k: v for k, v in body.items() if k not in ("messages", "tools")}
        shown["messages"] = [{"role": m["role"], "chars": len(m["content"])} for m in body["messages"]]
        shown["tools"] = len(body.get("tools") or [])
        print(json.dumps(shown, indent=1))
        return 0
    headers = {"Authorization": f"Bearer {_key(Path(args.key_file))}"}
    rows: list[dict] = []
    out = open(args.out, "a")

    def sink(r: dict) -> None:
        rows.append(r)
        out.write(json.dumps({k: v for k, v in r.items() if k != "text"}) + "\n")
        out.flush()
        print(f"[{r['step']}] {r['turn']} call {r['call']}: first line "
              f"{r['t_first_line']}, first delta {r['t_first_delta']}, "
              f"{r.get('decode_tok_s')} tok/s, err={r['error'] or r['inband_error']}", flush=True)

    async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=15.0)) as client:
        for pt in args.prompt_tokens:
            for n in args.turns:
                step = f"p{pt // 1000}k-x{n}"
                await asyncio.gather(*(one_turn(client, args, headers, schema, pt, f"{step}-t{j}",
                                                j * args.stagger, step, sink) for j in range(n)))
        if args.cold_join:
            step = "cold-join"
            warm = [one_turn(client, args, headers, schema, 24000, f"{step}-w{j}", j * args.stagger,
                             step, sink) for j in range(3)]
            cold = one_turn(client, args, headers, schema, 40000, f"{step}-cold",
                            3 * args.stagger + 30, step + "-cold", sink)
            await asyncio.gather(*warm, cold)
        if args.overflow:
            msgs = first_messages(70000, "overflow")
            res = await one_call(client, args.url, headers, build_body(
                args.model, msgs, schema=schema, max_tokens=4096, budget=0, effort=args.effort))
            res.update(step="overflow", turn="overflow", call=1)
            sink(res)
    out.close()
    print(json.dumps(summarise(rows), indent=1))
    return 0


def cmd_dump_schema(args) -> int:
    """The decides=model tool schema of a routed profile, from the retrieval code."""
    import contextvars
    retrieval = Path(__file__).resolve().parents[3] / "retrieval"
    sys.path.insert(0, str(retrieval))
    import chat_service  # noqa: E402
    import personas  # noqa: E402
    from llm_roles import TurnModel, current_turn_model, llm_for  # noqa: E402
    persona = personas.get_persona(args.persona) or {"id": args.persona, "params": {}}

    def build():
        current_turn_model.set(TurnModel(profile=llm_for(None), decides=args.decides))
        return chat_service._openai_tools_schema(persona)
    schema = contextvars.copy_context().run(build)
    Path(args.out).write_text(json.dumps(schema))
    print(f"{len(schema)} tools -> {args.out}")
    return 0


def _ints(s: str) -> list[int]:
    return [int(x) for x in s.split(",") if x.strip()]


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dump-schema")
    d.add_argument("--persona", default="research")
    d.add_argument("--decides", default="model", choices=("harness", "model"))
    d.add_argument("--out", required=True)
    r = sub.add_parser("run")
    r.add_argument("--url", default="http://127.0.0.1:8202")
    r.add_argument("--model", default="qwen3.8-flash-next")
    r.add_argument("--key-file", default=str(KEY_FILE))
    r.add_argument("--schema", default=None, help="tools JSON from dump-schema")
    r.add_argument("--out", default="orch_load.jsonl")
    r.add_argument("--prompt-tokens", type=_ints, default=[8000, 24000, 40000])
    r.add_argument("--turns", type=_ints, default=[1, 2, 3, 4])
    r.add_argument("--calls", type=int, default=6)
    r.add_argument("--grow", type=int, default=2000)
    r.add_argument("--stagger", type=float, default=20.0)
    r.add_argument("--max-tokens", type=int, default=4096)
    r.add_argument("--budget", type=int, default=2048)
    r.add_argument("--effort", default="medium")
    r.add_argument("--cold-join", action="store_true")
    r.add_argument("--overflow", action="store_true")
    r.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if args.cmd == "dump-schema":
        return cmd_dump_schema(args)
    if httpx.URL(args.url).port == 8000:
        sys.exit("refusing to load :8000, the shared default backbone")
    return asyncio.run(cmd_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
