"""Fix notes (REVIEW-LOOP-PLAN.md section 10e, step 1).

For a "fix" decision, Claude reads the finding, the pseudonymised packet, the
linked review cases and a read-only snapshot of the deployed source, and
writes a note: the cause with file and line, the proposed change, tests, the
cases that should then pass, the risk, and whether a replay can measure it.
Nothing is changed. The note is shown in the Review tab; the operator decides.

The snapshot is ``/opt/munin/services/review/src`` (``deploy.sh review``
copies it, with the commit in ``COMMIT``). Claude's tools are list_dir,
read_file and grep, confined to that directory, and submit_note. No shell, no
writes, no network beyond the API call itself.
"""
from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Optional

from . import triage

DEFAULT_SRC = "/opt/munin/services/review/src"
NOTE_BUDGET_USD = 1.50
MAX_TURNS = 40
MAX_READ_LINES = 400
MAX_FILE_BYTES = 2_000_000
MAX_GREP_HITS = 100
TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".json", ".md", ".yml", ".yaml", ".toml", ".txt", ".sh",
                 ".env", ".css", ".html", ".cfg", ".ini", ".service", ".timer", ".j2", ".sql", ""}
SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".pytest_cache"}

SYSTEM = """\
You diagnose one failure that the weekly chat review found in Munin, a
research assistant: a FastAPI harness (backend/retrieval) around a local LLM,
with tools, skills (backend/config/skills) and a React webui (frontend/webui).

You get the judged failure, the pseudonymised conversation excerpt (packet),
the review test cases linked to this kind of failure, and read-only access to
the source of the deployed commit through list_dir, read_file and grep. Find
the cause in the code and propose a change. You change nothing yourself; the
operator reads your note and decides.

How to work:
- Start from the failure, then look for the code path: the system prompt and
  skills the model saw, the tool that ran, the post-processing of its answer.
  The repo's CLAUDE.md files describe the layout.
- Be concrete: file paths and line numbers you have actually read.
- Say honestly when the cause is the model's own limit, not something the
  harness can fix (kind "model_limit"), when the finding looks wrong
  ("not_a_bug"), or when you could not pin it down ("unclear").
- Prefer the smallest change that addresses the cause. Name the tests that
  would prove it, and which linked cases should then pass.
- The change must fix the outcome for the user, not tune the harness to one
  test case.
- If the change falls in a hands-off path (listed below), say so and set
  hands_off; the operator is redesigning that area.
- Paraphrase the conversation. Never quote the user, and never put user text
  into proposed code, prompts or tests.
- You have a limited budget. When you have enough, call submit_note. Do not
  keep exploring once the cause is clear.
"""

TOOLS = [
    {"name": "list_dir", "description": "List a directory of the source snapshot (dirs end with /).",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["path"],
                      "properties": {"path": {"type": "string", "description": "relative to the repo root, '.' for the root"}}}},
    {"name": "read_file",
     "description": f"Read lines of a file, numbered. At most {MAX_READ_LINES} lines per call.",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["path"],
                      "properties": {"path": {"type": "string"},
                                     "start": {"type": "integer", "description": "first line, 1-based"},
                                     "end": {"type": "integer", "description": "last line, inclusive"}}}},
    {"name": "grep",
     "description": f"Search files for a Python regular expression. Returns up to {MAX_GREP_HITS} 'path:line: text' hits.",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["pattern"],
                      "properties": {"pattern": {"type": "string"},
                                     "path": {"type": "string", "description": "directory or file, default the root"},
                                     "glob": {"type": "string", "description": "file name filter, e.g. *.py"}}}},
    {"name": "submit_note", "description": "Submit the finished note. Call this once, at the end.",
     "strict": True,
     "input_schema": {
         "type": "object", "additionalProperties": False,
         "required": ["kind", "summary", "cause", "locations", "change", "tests", "cases", "risk",
                      "measurable_by_replay", "hands_off", "confidence"],
         "properties": {
             "kind": {"type": "string", "enum": ["harness_fix", "model_limit", "not_a_bug", "unclear"]},
             "summary": {"type": "string", "description": "one or two sentences for the operator"},
             "cause": {"type": "string"},
             "locations": {"type": "array", "items": {
                 "type": "object", "additionalProperties": False, "required": ["path", "line", "why"],
                 "properties": {"path": {"type": "string"}, "line": {"type": "integer"}, "why": {"type": "string"}}}},
             "change": {"type": "string", "description": "the proposed change, in prose; empty if none"},
             "tests": {"type": "array", "items": {"type": "string"}},
             "cases": {"type": "array", "items": {"type": "string"},
                       "description": "linked case ids that should pass after the change"},
             "risk": {"type": "string", "description": "what else the change could affect"},
             "measurable_by_replay": {"type": "boolean",
                                      "description": "true if replaying cases against the retrieval service can show the effect"},
             "hands_off": {"type": "boolean"},
             "confidence": {"type": "string", "enum": ["low", "medium", "high"]}}}},
]


class Snapshot:
    """Read-only access to the source snapshot; every path stays inside it."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def path(self, rel: str) -> Path:
        p = (self.root / (rel or ".").lstrip("/")).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError(f"{rel} is outside the source tree")
        return p

    def rel(self, p: Path) -> str:
        return str(p.relative_to(self.root)) or "."

    def list_dir(self, path: str = ".") -> str:
        d = self.path(path)
        if not d.is_dir():
            raise ValueError(f"{path} is not a directory")
        out = [e.name + ("/" if e.is_dir() else "") for e in sorted(d.iterdir())
               if e.name not in SKIP_DIRS and not e.is_symlink()]
        return "\n".join(out[:500]) or "(empty)"

    def read_file(self, path: str, start: Optional[int] = None, end: Optional[int] = None) -> str:
        f = self.path(path)
        if not f.is_file() or f.is_symlink():
            raise ValueError(f"{path} is not a file")
        if f.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"{path} is too large to read")
        lines = f.read_text(errors="replace").splitlines()
        a = max(1, start or 1)
        b = min(len(lines), end or a + MAX_READ_LINES - 1, a + MAX_READ_LINES - 1)
        body = "\n".join(f"{i}: {lines[i - 1]}" for i in range(a, b + 1))
        more = f"\n(lines {a}-{b} of {len(lines)})" if (a > 1 or b < len(lines)) else ""
        return (body or "(empty file)") + more

    def grep(self, pattern: str, path: str = ".", glob: Optional[str] = None) -> str:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise ValueError(f"bad pattern: {e}")
        base = self.path(path)
        files = [base] if base.is_file() else sorted(
            p for p in base.rglob("*")
            if p.is_file() and not p.is_symlink() and not (SKIP_DIRS & set(p.relative_to(self.root).parts)))
        hits: list[str] = []
        for f in files:
            if f.suffix not in TEXT_SUFFIXES or (glob and not fnmatch.fnmatch(f.name, glob)):
                continue
            if f.stat().st_size > MAX_FILE_BYTES:
                continue
            for i, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{self.rel(f)}:{i}: {line.strip()[:200]}")
                    if len(hits) >= MAX_GREP_HITS:
                        return "\n".join(hits) + f"\n(stopped at {MAX_GREP_HITS} hits; narrow the search)"
        return "\n".join(hits) or "(no matches)"

    def run(self, name: str, args: dict) -> str:
        if name == "list_dir":
            return self.list_dir(args.get("path") or ".")
        if name == "read_file":
            return self.read_file(args["path"], args.get("start"), args.get("end"))
        if name == "grep":
            return self.grep(args["pattern"], args.get("path") or ".", args.get("glob"))
        raise ValueError(f"unknown tool {name}")


def usage_cost(usage) -> float:
    """Opus 5.5: $4 in, $20 out, cache writes 1.25x, cache reads $0.20 per MTok."""
    g = lambda k: getattr(usage, k, 0) or 0  # noqa: E731
    return (g("input_tokens") * 4 + g("cache_creation_input_tokens") * 5
            + g("cache_read_input_tokens") * 0.2 + g("output_tokens") * 20) / 1e6


def hands_off(src: Path) -> list[str]:
    """Paths the operator is redesigning (backend/review/hands-off.txt in the snapshot)."""
    f = Path(src) / "backend" / "review" / "hands-off.txt"
    if not f.exists():
        return []
    return [ln.strip() for ln in f.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def commit_of(src: Path) -> Optional[str]:
    try:
        return (Path(src) / "COMMIT").read_text().strip() or None
    except OSError:
        return None


def write_note(client, src: Path, finding: dict, packet: dict, cases: list[dict], *,
               budget: float = NOTE_BUDGET_USD, max_turns: int = MAX_TURNS) -> dict:
    """Run the read-only tool loop. Returns the action record (without finding/at):
    step "noted" with the note, or "note_failed" with the reason."""
    snap = Snapshot(src)
    commit = commit_of(src)
    off = hands_off(src)
    intro = ("finding:\n" + json.dumps(finding, ensure_ascii=False)
             + "\n\nlinked review cases (id, category, what they check):\n" + json.dumps(cases, ensure_ascii=False)
             + "\n\nhands-off paths:\n" + ("\n".join(off) or "(none)")
             + f"\n\nsource snapshot: deployed commit {commit or 'unknown'}"
             + "\n\npacket:\n" + json.dumps(packet, ensure_ascii=False))
    messages: list = [{"role": "user", "content": intro}]
    cost, turns, nudged, warned = 0.0, 0, False, False

    def done(step: str, **kw) -> dict:
        return {"step": step, "commit": commit, "turns": turns, "cost_usd": round(cost, 4), **kw}

    while turns < max_turns:
        turns += 1
        try:
            resp = client.beta.messages.create(
                model=triage.CLAUDE_MODEL, max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                system=SYSTEM, tools=TOOLS, messages=messages,
                cache_control={"type": "ephemeral"},
                output_config={"effort": "high"})
        except Exception as e:  # SDK errors
            return done("note_failed", detail=f"{type(e).__name__}: {e}"[:300])
        cost += usage_cost(resp.usage)
        if resp.stop_reason == "refusal":
            return done("note_failed", detail=f"refused ({getattr(resp.stop_details, 'category', None)})")
        uses = [b for b in resp.content if b.type == "tool_use"]
        submit = next((u for u in uses if u.name == "submit_note"), None)
        if submit is not None:
            return done("noted", note=submit.input)
        messages.append({"role": "assistant", "content": resp.content})
        if cost >= budget:
            return done("note_failed", detail=f"budget of ${budget:.2f} used before a note was submitted")
        if not uses:
            if nudged or resp.stop_reason == "max_tokens":
                return done("note_failed", detail="no note submitted")
            nudged = True
            messages.append({"role": "user", "content": "Call submit_note now with what you have found."})
            continue
        results = []
        for u in uses:
            try:
                out = snap.run(u.name, dict(u.input or {}))
                results.append({"type": "tool_result", "tool_use_id": u.id, "content": out})
            except (ValueError, KeyError, OSError) as e:
                results.append({"type": "tool_result", "tool_use_id": u.id, "content": str(e), "is_error": True})
        if not warned and (cost >= budget * 0.75 or turns >= max_turns - 3):
            warned = True
            results.append({"type": "text", "text": "Budget nearly used: call submit_note next with what you have."})
        messages.append({"role": "user", "content": results})
    return done("note_failed", detail=f"no note after {max_turns} turns")
