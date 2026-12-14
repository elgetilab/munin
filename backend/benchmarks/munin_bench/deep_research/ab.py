"""Deep Research A/B: one lead model against another (small-context harness, Phase 3.3).

Runs Deep Research jobs through the HTTP API of a retrieval arm, one at a time,
and records what each produced; then a blind pairwise Claude judge compares the
two arms' reports question by question.

    python -m munin_bench.deep_research.ab run   --tag T --base URL [--questions F] [--funnel ...]
    python -m munin_bench.deep_research.ab judge --a TAG_A --b TAG_B --out NAME
    python -m munin_bench.deep_research.ab score --a TAGS_A --b TAGS_B [--judged NAME,...]

Records live in the private eval store (runs/<tag>/records.jsonl), like the
userfail track. Every job is sent with egress off (no paid web search).

Per job the record keeps: the report, structural counts from the event log
(sub-questions resolved, notes, notes with a verbatim quote, full-text reads),
the job's token usage by model, and wall time. ``run`` waits while the
backbone (``--wait-url``) is down, e.g. during the nightly vLLM stop, instead
of failing the job; a job that still ends in an error is retried on resume.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx

from ..gateway import gateway_headers
from ..userfail.run import _jsonl, store_dir

EVAL_USER = "eval-dr@munin.local"
HERE = Path(__file__).parent
QUESTIONS = HERE / "questions_ab.json"
POLL_S = 15
JOB_TIMEOUT_S = 3 * 3600


# -- run ------------------------------------------------------------------------

def _client(base: str) -> httpx.Client:
    return httpx.Client(base_url=base.rstrip("/"), timeout=60.0, headers={
        "X-Munin-Email": EVAL_USER, "X-Munin-Egress": "off", **gateway_headers()})


def wait_backbone(url: Optional[str], log=print) -> float:
    """Block until ``url`` answers 200; return the seconds waited."""
    if not url:
        return 0.0
    t0, said = time.monotonic(), False
    while True:
        try:
            if httpx.get(url, timeout=10).status_code == 200:
                return time.monotonic() - t0
        except httpx.HTTPError:
            pass
        if not said:
            log(f"[wait] backbone {url} down, waiting")
            said = True
        time.sleep(60)


def summarise(job: dict) -> dict:
    """Structural counts from the job's event log."""
    ev = job.get("events") or []
    notes = [e for e in ev if e.get("type") == "note"]
    reads = [e for e in ev if e.get("type") == "tool_result" and "read_depth" in e]
    art = next((e for e in ev if e.get("type") == "artifact"), {})
    return {
        "n_sub_questions": art.get("n_sub_questions"),
        "n_resolved": art.get("n_resolved"),
        "n_citations": art.get("n_citations"),
        "n_reads": len(reads),
        "n_reads_resolved": sum(1 for e in reads if e.get("outcome") == "resolved"),
        "n_reads_full_text": sum(1 for e in reads if str(e.get("read_depth") or "").startswith("full")),
        "n_notes": len(notes),
        "n_notes_quoted": sum(1 for e in notes if (e.get("quote") or "").strip()),
        "read_tiers": sorted({e.get("tier") for e in reads if e.get("tier")}),
    }


def run_one(cli: httpx.Client, q: dict, funnel: dict, wait_url: Optional[str], log=print) -> dict:
    rec = {"id": q["id"], "question": q["question"], "funnel": funnel,
           "started": datetime.now(timezone.utc).isoformat(), "error": None}
    rec["waited_s"] = round(wait_backbone(wait_url, log), 1)
    t0 = time.monotonic()
    try:
        r = cli.post("/api/research/start", json={"question": q["question"], **funnel})
        r.raise_for_status()
        start = r.json()
        job_id, conv = start["job_id"], start["conversation_id"]
        rec.update(job_id=job_id, conversation_id=conv)
        while True:
            time.sleep(POLL_S)
            job = cli.get(f"/api/research/status/{job_id}").json()
            if job.get("status") in ("done", "error", "cancelled"):
                break
            if time.monotonic() - t0 > JOB_TIMEOUT_S:
                cli.post(f"/api/research/cancel/{job_id}")
                job["status"], job["error"] = "error", "runner timeout"
                break
        rec["seconds"] = round(time.monotonic() - t0, 1)
        rec["status"] = job.get("status")
        if job.get("status") != "done":
            rec["error"] = job.get("error") or job.get("status")
        rec["job_meta"] = {k: v for k, v in job.items()
                           if k not in ("events", "question", "user_email", "conversation_id")}
        rec.update(summarise(job))
        art = job.get("artifact_id")
        if art:
            a = cli.get(f"/api/chats/{conv}/artifacts/{art}").json()
            rec["document"] = a.get("content") or ""
    except Exception as exc:  # noqa: BLE001 - a runner failure is recorded and retried
        rec["error"] = f"{type(exc).__name__}: {exc}"[:300]
        rec["seconds"] = round(time.monotonic() - t0, 1)
    return rec


def cmd_run(args) -> int:
    qs = json.loads(Path(args.questions).read_text())["questions"]
    if args.ids:
        qs = [q for q in qs if q["id"] in set(args.ids)]
    out = store_dir() / "runs" / args.tag
    out.mkdir(parents=True, exist_ok=True)
    rec_path = out / "records.jsonl"
    done = {i for i, r in _jsonl(rec_path).items() if not r.get("error")}
    meta = out / "meta.json"
    if not meta.exists():
        meta.write_text(json.dumps({"tag": args.tag, "track": "deep_research_ab",
                                    "base": args.base, "retrieval_image": args.image,
                                    "egress": "off", "arm": args.arm,
                                    "started": datetime.now(timezone.utc).isoformat()}, indent=1))
    funnel = {k: getattr(args, k) for k in
              ("max_subq", "screen_keep", "read_cap", "snowball_reads", "snowball_depth")}
    todo = [q for q in qs if q["id"] not in done]
    print(f"[run] {len(qs)} questions, {len(qs) - len(todo)} done, {len(todo)} to run", flush=True)
    with _client(args.base) as cli, rec_path.open("a") as fh:
        for q in todo:
            r = run_one(cli, q, funnel, args.wait_url)
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"[run] {q['id']} {r.get('status')} {r.get('seconds')}s "
                  f"notes={r.get('n_notes')} {r.get('error') or ''}", flush=True)
    return 0


# -- judge ----------------------------------------------------------------------

JUDGE_MODEL = "claude-opus-5-5"
MAX_DOC_CHARS = 40_000

JUDGE_SYSTEM = """You compare two research reports written by two versions of a scientific research assistant for the same question. Both drew on the same paper corpus.

Judge each dimension independently and pick X, Y or tie:
- grounding: claims are specific and tied to named sources; nothing reads as unsupported or invented.
- coverage: the report addresses the parts of the question a domain expert would expect.
- accuracy: statements are scientifically correct as far as you can tell; penalise errors and overreach.
- synthesis: the report connects, contrasts and weighs findings rather than listing them; disagreements are named.
- usefulness: an expert asking this question would rather receive this report.
Then give an overall preference (X, Y or tie). Prefer tie when the difference is small. Ignore length as such and ignore formatting. Keep each reason to one sentence."""

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        **{d: {"type": "object", "properties": {
            "winner": {"type": "string", "enum": ["X", "Y", "tie"]},
            "reason": {"type": "string"}},
            "required": ["winner", "reason"], "additionalProperties": False}
           for d in ("grounding", "coverage", "accuracy", "synthesis", "usefulness", "overall")},
    },
    "required": ["grounding", "coverage", "accuracy", "synthesis", "usefulness", "overall"],
    "additionalProperties": False,
}
DIMS = ("grounding", "coverage", "accuracy", "synthesis", "usefulness", "overall")


def _clip(s: str) -> str:
    s = s or ""
    return s if len(s) <= MAX_DOC_CHARS else s[:MAX_DOC_CHARS] + "\n[... report cut ...]"


def a_is_x(qid: str, pair: str) -> bool:
    """Deterministic, balanced presentation order per question and pair."""
    return int(hashlib.sha256(f"{pair}|{qid}".encode()).hexdigest(), 16) % 2 == 0


def judge_params(question: str, x: str, y: str) -> dict:
    return {
        "model": JUDGE_MODEL, "max_tokens": 16000,
        "system": [{"type": "text", "text": JUDGE_SYSTEM, "cache_control": {"type": "ephemeral"}}],
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "high",
                          "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
        "messages": [{"role": "user", "content":
                      f"<question>\n{question}\n</question>\n\n<report_X>\n{_clip(x)}\n</report_X>\n\n"
                      f"<report_Y>\n{_clip(y)}\n</report_Y>"}],
    }


def cmd_judge(args) -> int:
    from ..userfail.judge import make_client
    store = store_dir() / "runs"
    A, B = _jsonl(store / args.a / "records.jsonl"), _jsonl(store / args.b / "records.jsonl")
    pair = f"{args.a}|{args.b}"
    out = store / "dr_judged" / f"{args.out}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    have = _jsonl(out)
    ids = [i for i in A if i in B and i not in have
           and A[i].get("document") and B[i].get("document")]
    print(f"[judge] {len(ids)} pairs to judge ({len(have)} already)", flush=True)
    if not ids:
        return 0
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request
    client = make_client()
    reqs = []
    for i in ids:
        ax = a_is_x(i, pair)
        x, y = (A[i], B[i]) if ax else (B[i], A[i])
        reqs.append(Request(custom_id=i, params=MessageCreateParamsNonStreaming(
            **judge_params(A[i]["question"], x["document"], y["document"]))))
    batch = client.messages.batches.create(requests=reqs)
    print(f"[judge] batch {batch.id}", flush=True)
    while client.messages.batches.retrieve(batch.id).processing_status != "ended":
        time.sleep(60)
    with out.open("a") as fh:
        for res in client.messages.batches.results(batch.id):
            i = res.custom_id
            row = {"id": i, "a": args.a, "b": args.b, "a_is_x": a_is_x(i, pair), "batch": batch.id}
            if res.result.type != "succeeded":
                row["error"] = res.result.type
            else:
                msg = res.result.message
                text = next((c.text for c in msg.content if c.type == "text"), "")
                try:
                    v = json.loads(text)
                    # map X/Y back to A/B
                    m = {"X": "a" if row["a_is_x"] else "b", "Y": "b" if row["a_is_x"] else "a",
                         "tie": "tie"}
                    row["verdict"] = {d: {"winner": m[v[d]["winner"]], "reason": v[d]["reason"]}
                                      for d in DIMS}
                except (ValueError, KeyError) as exc:
                    row["error"] = f"unparseable: {exc}"
                u = msg.usage
                row["usage"] = {"input": u.input_tokens, "output": u.output_tokens}
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"[judge] wrote {len(ids)} rows to {out}", flush=True)
    return 0


# -- score ----------------------------------------------------------------------

def _sign_p(w: int, l: int) -> float:
    n = w + l
    if n == 0:
        return 1.0
    k = min(w, l)
    return min(1.0, 2 * sum(math.comb(n, j) for j in range(k + 1)) / 2 ** n)


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 3) if xs else None


def arm_stats(tags: list[str]) -> dict:
    store = store_dir() / "runs"
    recs = [r for t in tags for r in _jsonl(store / t / "records.jsonl").values()]
    ok = [r for r in recs if not r.get("error")]
    def rate(num, den):
        return _mean([r[num] / r[den] if r.get(den) else None for r in ok])
    return {
        "tags": tags, "jobs": len(recs), "errors": len(recs) - len(ok),
        "seconds_median": sorted(r["seconds"] for r in ok)[len(ok) // 2] if ok else None,
        "resolution_rate": rate("n_resolved", "n_sub_questions"),
        "quoted_note_rate": rate("n_notes_quoted", "n_notes"),
        "full_text_read_rate": rate("n_reads_full_text", "n_reads"),
        "notes_mean": _mean([r.get("n_notes") for r in ok]),
        "citations_mean": _mean([r.get("n_citations") for r in ok]),
        "sub_questions_mean": _mean([r.get("n_sub_questions") for r in ok]),
        "doc_chars_mean": _mean([len(r.get("document") or "") for r in ok]),
    }


def cmd_score(args) -> int:
    A, B = args.a.split(","), args.b.split(",")
    res = {"a": arm_stats(A), "b": arm_stats(B)}
    if args.judged:
        rows = [r for n in args.judged.split(",")
                for r in _jsonl(store_dir() / "runs" / "dr_judged" / f"{n}.jsonl").values()
                if r.get("verdict")]
        pref = {}
        for d in DIMS:
            w = sum(1 for r in rows if r["verdict"][d]["winner"] == "b")
            l = sum(1 for r in rows if r["verdict"][d]["winner"] == "a")
            t = sum(1 for r in rows if r["verdict"][d]["winner"] == "tie")
            pref[d] = {"b_wins": w, "a_wins": l, "ties": t, "sign_p": round(_sign_p(w, l), 4)}
        res["pairwise"] = {"pairs": len(rows), **pref}
    print(json.dumps(res, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps(res, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--tag", required=True)
    r.add_argument("--arm", default="")
    r.add_argument("--image", default="", help="retrieval image tag of the arm, for the record")
    r.add_argument("--base", required=True)
    r.add_argument("--questions", default=str(QUESTIONS))
    r.add_argument("--ids", type=lambda s: s.split(","), default=None)
    r.add_argument("--wait-url", default=None,
                   help="backbone URL that must answer 200 before each job (e.g. .../v1/models)")
    r.add_argument("--max-subq", type=int, default=4)
    r.add_argument("--screen-keep", type=int, default=10)
    r.add_argument("--read-cap", type=int, default=3)
    r.add_argument("--snowball-reads", type=int, default=2)
    r.add_argument("--snowball-depth", type=int, default=1)
    j = sub.add_parser("judge")
    j.add_argument("--a", required=True)
    j.add_argument("--b", required=True)
    j.add_argument("--out", required=True)
    s = sub.add_parser("score")
    s.add_argument("--a", required=True)
    s.add_argument("--b", required=True)
    s.add_argument("--judged", default="")
    s.add_argument("--out", default="")
    args = ap.parse_args()
    return {"run": cmd_run, "judge": cmd_judge, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
