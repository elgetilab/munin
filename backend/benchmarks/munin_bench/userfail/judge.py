"""Judge for rubric-tier cases: Claude by default (pinned model, Message Batches API).

With ``run judge --judge-url`` an OpenAI-compatible server grades instead
(OutsideJudge), with the same prompt, and nothing is sent to Anthropic.

Only the case's turns, verified truth, rubric, Munin's final answer, the
run's tool outcomes (code runs with a short error/output tail) and the
images the user attached (scaled down; decided 2026-12-15 so photo cases are
graded on what the photos show, not on which tool opened them) go to the judge. The judge returns a per-criterion verdict as structured JSON; a case
passes the judge when every criterion passes.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

JUDGE_MODEL = "claude-opus-5-5"
JUDGE_EFFORT = "high"
MAX_ANSWER_CHARS = 60_000
MAX_TURN_CHARS = 12_000
# Images the user attached are shown to the judge, scaled so the long edge is
# at most JUDGE_IMAGE_EDGE (the API's sweet spot; larger is downscaled anyway).
JUDGE_IMAGE_EDGE = 1568
MAX_JUDGE_IMAGES = 12
RAW_IMAGE_LIMIT = 3_700_000          # without Pillow: send as is only below this (base64 < 5 MB)
# Per turn, the judge sees each tool call's outcome; code runs also show the
# end of their error or output and the files they made, so a claim that code
# ran or was tested is graded against this run, not the original chat.
CODE_RUNNERS = {"run_python", "edit_python", "compute"}
RUN_TAIL_CHARS = 400
MAX_CALLS_PER_TURN = 40
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".gif": "image/gif"}

SYSTEM = """You grade one answer from Munin, a scientific research assistant, against a fixed rubric.

You get the user's message(s), reference facts verified by a human-supervised curator, a numbered rubric, Munin's final answer, and what happened in this run: per turn, each tool call with its outcome (ok, error, timed out), for code runs the end of the error or output, and the files created.

Rules:
- Judge each rubric criterion independently, only from the answer text, this run's tool results and files, and the user's attached images.
- When the user's attached images are included, they are exactly what the user sent and what Munin was given. Check what the answer says about them against the images themselves. How Munin looked at them (directly or through a tool) is not a criterion unless the rubric says so.
- Use the reference facts as ground truth for facts about the subject. Do not reward claims that contradict them, however well argued.
- The reference facts may describe the original conversation the case was built from. Judge statements about what Munin did in this run (tested, ran, read, created files) against this run's tool results instead: a code run that ended ok with fitting output backs a claim that it ran; an error, a timeout or no run does not.
- A criterion about citations fails if any cited work is clearly not real or misattributed according to the reference facts.
- Partial fulfilment of a criterion is a fail; say what is missing.
- Ignore style unless a criterion is about style, length or language.
- Keep each reason to one or two sentences."""

SCHEMA = {
    "type": "object",
    "properties": {
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "pass": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["index", "pass", "reason"],
                "additionalProperties": False,
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["criteria", "summary"],
    "additionalProperties": False,
}


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 2000] + f"\n[... {len(s) - n} chars omitted ...]\n" + s[-2000:]


def _result_dict(raw) -> Optional[dict]:
    """A recorded tool result (the runner stores it JSON-encoded) as a dict."""
    for _ in range(2):           # a tool that returned a JSON string is encoded twice
        if isinstance(raw, dict):
            return raw
        if not isinstance(raw, str):
            return None
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def _oneline(s, n: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else "..." + s[-(n - 3):]


def tool_outcome(raw) -> str:
    """"ok", "error", "timed out" or "unknown" for one recorded tool result."""
    d = _result_dict(raw)
    if d is None:     # cut at the record limit or not JSON: look for the markers
        s = raw if isinstance(raw, str) else ""
        if re.search(r'\\?"timed_out\\?": true', s):
            return "timed out"
        if re.search(r'\\?"error\\?": \\?"', s):
            return "error"
        return "unknown"
    if d.get("timed_out"):
        return "timed out"
    if (d.get("error") or d.get("success") is False or d.get("ok") is False
            or d.get("ran") is False or d.get("verify_level") == "failed"
            or str(d.get("status") or "").lower() in ("error", "failed")):
        return "error"
    return "ok"


def _code_detail(d: dict, outcome: str) -> str:
    """Files made and the end of the error or output of one code run."""
    parts = []
    names = [a.get("filename") for a in d.get("artifacts") or [] if isinstance(a, dict) and a.get("filename")]
    if names:
        parts.append("files: " + ", ".join(names))
    if outcome == "ok":
        tail = d.get("stdout") or d.get("result") or ""
        label = "output ends"
    else:
        last = (d.get("errors") or [{}])[-1] if isinstance(d.get("errors"), list) else {}
        err = d.get("error") or (last.get("reason") if isinstance(last, dict) else "") or ""
        stderr = d.get("stderr") or (last.get("stderr_tail") if isinstance(last, dict) else "") or ""
        tail = f"{err} {stderr}".strip()
        label = "error ends"
    if tail:
        parts.append(f'{label}: "{_oneline(tail, RUN_TAIL_CHARS)}"')
    return "; ".join(parts)


def tool_report(rec: dict) -> str:
    """Per turn: each tool call with its outcome, code-run details, files created."""
    lines = []
    for i, t in enumerate(rec.get("turns") or [], 1):
        results = t.get("tool_results")
        calls = []
        if results:
            for r in results:
                name = r.get("name") or "?"
                outcome = tool_outcome(r.get("result"))
                line = f"- {name}: {outcome}"
                d = _result_dict(r.get("result")) if name in CODE_RUNNERS else None
                if d is not None:
                    detail = _code_detail(d, outcome)
                    if detail:
                        line += f" ({detail})"
                calls.append(line)
        else:     # an older record without results: names only
            calls = [f"- {n}: outcome not recorded" for n in t.get("tools") or []]
        if len(calls) > MAX_CALLS_PER_TURN:
            calls = calls[:MAX_CALLS_PER_TURN] + [f"- ... {len(calls) - MAX_CALLS_PER_TURN} more calls"]
        files = [a.get("filename") for a in rec.get("artifacts") or [] if a.get("turn") == i]
        lines.append(f"turn {i}:")
        lines += calls or ["- no tool calls"]
        if files:
            lines.append(f"- files created in turn {i}: {', '.join(files)}")
    return "\n".join(lines) or "none"


def build_prompt(case, rec: dict) -> str:
    turns = "\n\n".join(f"<user_turn n={i}>\n{_clip(t.text, MAX_TURN_CHARS)}\n</user_turn>"
                        for i, t in enumerate(case.turns, 1))
    final = rec["turns"][-1] if rec.get("turns") else {}
    files = [a.get("filename") for a in rec.get("artifacts") or []]
    rubric = "\n".join(f"{i}. {r}" for i, r in enumerate(case.rubric, 1))
    return (f"{turns}\n\n<reference_facts>\n{case.truth or '(none)'}\n</reference_facts>\n\n"
            f"<rubric>\n{rubric}\n</rubric>\n\n"
            f"<munin_tool_results>\n{tool_report(rec)}\n</munin_tool_results>\n"
            f"<munin_files_created>{', '.join(files) or 'none'}</munin_files_created>\n\n"
            f"<munin_final_answer>\n{_clip(final.get('answer') or '', MAX_ANSWER_CHARS)}\n</munin_final_answer>\n\n"
            f"Grade criteria 1 to {len(case.rubric)}.")


def _scaled(path: Path) -> Optional[tuple[str, bytes]]:
    """(media type, bytes) small enough for the API, or None."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        if path.stat().st_size > RAW_IMAGE_LIMIT:
            return None
        return IMAGE_TYPES[path.suffix.lower()], path.read_bytes()
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)          # phone photos carry their rotation in EXIF
        im.thumbnail((JUDGE_IMAGE_EDGE, JUDGE_IMAGE_EDGE))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        return "image/jpeg", buf.getvalue()


def image_blocks(case, store: Optional[Path]) -> list[dict]:
    """Content blocks for the images attached to the case's turns, each after a
    label naming its turn and file. Unreadable or oversized ones are named in
    a note so the judge knows it has not seen them."""
    if store is None:
        from .cases import store_dir
        store = store_dir()
    out, shown = [], 0
    for i, t in enumerate(case.turns, 1):
        for a in t.attachments:
            p = Path(store) / a
            if p.suffix.lower() not in IMAGE_TYPES:
                continue
            label = f"<user_attachment turn={i} file={p.name}>"
            img = None
            if shown < MAX_JUDGE_IMAGES and p.is_file():
                try:
                    img = _scaled(p)
                except Exception:
                    img = None
            if img is None:
                out.append({"type": "text", "text": f"{label} (not available to the grader)"})
                continue
            shown += 1
            out.append({"type": "text", "text": label})
            out.append({"type": "image", "source": {"type": "base64", "media_type": img[0],
                                                    "data": base64.b64encode(img[1]).decode()}})
    return out


def request_params(case, rec: dict, store: Optional[Path] = None) -> dict:
    images = image_blocks(case, store)
    content = images + [{"type": "text", "text": build_prompt(case, rec)}] if images \
        else build_prompt(case, rec)
    return {
        "model": JUDGE_MODEL,
        "max_tokens": 16000,
        "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": content}],
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": JUDGE_EFFORT,
                          "format": {"type": "json_schema", "schema": SCHEMA}},
    }


def parse_verdict(msg, n_criteria: int) -> dict:
    """Message -> {"pass", "criteria", "summary", "usage"}; refusals become errors."""
    usage = {"input": getattr(msg.usage, "input_tokens", 0),
             "output": getattr(msg.usage, "output_tokens", 0),
             "cache_read": getattr(msg.usage, "cache_read_input_tokens", 0) or 0}
    if msg.stop_reason == "refusal":
        return {"pass": None, "error": "judge refused", "usage": usage}
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except ValueError:
        return {"pass": None, "error": f"unparseable judge output ({msg.stop_reason})", "usage": usage}
    crit = {c["index"]: c for c in data.get("criteria") or []}
    rows = [crit.get(i, {"index": i, "pass": False, "reason": "not graded"})
            for i in range(1, n_criteria + 1)]
    return {"pass": all(r["pass"] for r in rows), "criteria": rows,
            "summary": data.get("summary", ""), "usage": usage}


def judge_batch(client, items: list[tuple], poll_s: int = 60, log=print,
                batch_id: Optional[str] = None, store: Optional[Path] = None) -> dict[str, dict]:
    """items: [(case, rec)] -> {case_id: verdict}. Blocks until the batch ends.

    batch_id collects an already submitted batch instead of creating one (for
    when the create call reached the API but its response was lost)."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    if not items:
        return {}
    by_id = {c.id: c for c, _ in items}
    if batch_id:
        batch = client.messages.batches.retrieve(batch_id)
    else:
        batch = client.messages.batches.create(requests=[
            Request(custom_id=c.id, params=MessageCreateParamsNonStreaming(**request_params(c, r, store)))
            for c, r in items])
    log(f"[judge] batch {batch.id}: {len(items)} requests")
    while True:
        b = client.messages.batches.retrieve(batch.id)
        if b.processing_status == "ended":
            break
        log(f"[judge] {b.request_counts.processing} processing, {b.request_counts.succeeded} done")
        time.sleep(poll_s)
    out: dict[str, dict] = {}
    for res in client.messages.batches.results(batch.id):
        case = by_id.get(res.custom_id)
        if case is None:   # batch_id names a batch with other cases
            continue
        if res.result.type == "succeeded":
            out[case.id] = parse_verdict(res.result.message, len(case.rubric))
        else:
            out[case.id] = {"pass": None, "error": f"batch {res.result.type}"}
    out["_batch"] = {"id": batch.id}
    return out


def judge_one(client, case, rec: dict, store: Optional[Path] = None) -> dict:
    """Synchronous retry for one case, with server-side refusal fallback."""
    params = request_params(case, rec, store)
    msg = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                      fallbacks="default", **params)
    return parse_verdict(msg, len(case.rubric))


def cost_usd(usage: dict, batch: bool = True) -> float:
    """Opus 5.5 list price: $4 in, $20 out, $0.20 cache read per MTok; batch halves it."""
    c = (usage.get("input", 0) * 4 + usage.get("output", 0) * 20
         + usage.get("cache_read", 0) * 0.2) / 1e6
    return c / 2 if batch else c


def make_client(api_key: Optional[str] = None):
    import importlib
    # An older system `brotli` (anaconda ships 1.0.9) lacks the
    # output_buffer_limit argument the SDK's HTTP client passes, so a brotli
    # response crashes with "process() takes no keyword arguments". Drop the
    # br decoder from the HTTP client so no request asks for brotli, the OAuth
    # token refresh included; the gzip header below covers API calls too.
    import anthropic
    for pkg in ("httpx2", "httpx"):
        try:
            dec = importlib.import_module(f"{pkg}._decoders")
            cli = importlib.import_module(f"{pkg}._client")
        except ImportError:
            continue
        dec.SUPPORTED_DECODERS.pop("br", None)
        cli.ACCEPT_ENCODING = ", ".join(k for k in dec.SUPPORTED_DECODERS if k != "identity")
    headers = {"Accept-Encoding": "gzip, deflate"}
    return anthropic.Anthropic(api_key=api_key, default_headers=headers) if api_key \
        else anthropic.Anthropic(default_headers=headers)


def claude_record(client) -> dict:
    """Which judge ``client`` is, for the scorecard. The SDK follows
    ANTHROPIC_BASE_URL, so the address is read from the client; only whether it
    is Anthropic's own is kept."""
    own = urlsplit(str(client.base_url)).hostname == "api.anthropic.com"
    return {"model": JUDGE_MODEL, "effort": JUDGE_EFFORT, "endpoint": "anthropic" if own else "custom"}


# -- a judge the operator runs ----------------------------------------------------

class JudgeError(RuntimeError):
    """No usable verdict. The text never holds the address, the key or the reply."""


@dataclass
class OutsideJudge:
    """An OpenAI-compatible server (vLLM and most others) as the judge."""
    url: str          # without /v1
    model: str

    def record(self) -> dict:
        return {"model": self.model, "endpoint": "custom"}

    def grade(self, case, rec: dict, store: Optional[Path] = None) -> dict:
        import httpx

        parts = []
        for b in image_blocks(case, store):
            if b["type"] == "image":
                src = b["source"]
                b = {"type": "image_url",
                     "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}}
            parts.append(b)
        prompt = build_prompt(case, rec)
        body = {"model": self.model, "max_tokens": 16000,
                "messages": [{"role": "system", "content": SYSTEM},
                             {"role": "user", "content": parts + [{"type": "text", "text": prompt}]
                              if parts else prompt}],
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": "verdict", "schema": SCHEMA, "strict": True}}}
        # Its own variable: ANTHROPIC_API_KEY must not go to another server.
        key = os.environ.get("MUNIN_JUDGE_API_KEY", "").strip()
        try:
            r = httpx.post(f"{self.url}/v1/chat/completions", json=body, timeout=600,
                           headers={"Authorization": f"Bearer {key}"} if key else {})
        except Exception as exc:   # the message can hold the address or the key: name the type only
            raise JudgeError(type(exc).__name__) from None
        if r.status_code != 200:
            raise JudgeError(f"HTTP {r.status_code}")
        try:
            data = r.json()
            verdict = json.loads(data["choices"][0]["message"]["content"])
            rows = sorted(verdict["criteria"], key=lambda c: c["index"])
            # Not every server enforces the schema: a "false" string must not
            # count as a pass, nor may numbering from 0 shift the verdicts.
            if ([c["index"] for c in rows] != list(range(1, len(case.rubric) + 1))
                    or not all(isinstance(c["pass"], bool) for c in rows)):
                raise ValueError
            usage = data.get("usage") or {}
            return {"pass": all(c["pass"] for c in rows),
                    "criteria": [{"index": c["index"], "pass": c["pass"], "reason": str(c.get("reason", ""))}
                                 for c in rows],
                    "summary": str(verdict.get("summary", "")),
                    "usage": {"input": usage.get("prompt_tokens", 0), "output": usage.get("completion_tokens", 0)}}
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise JudgeError("the reply is not a verdict in the requested format") from None
