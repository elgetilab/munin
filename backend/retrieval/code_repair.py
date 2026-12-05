"""
Repair a failed run_python script inside the tool (small-context harness, Phase 3.2).

When a script raises, the main loop used to get the traceback and spend a
turn (and context) writing the fix itself; in the 2026-12-02 A/A runs about a
quarter of run_python calls returned an error. Here the tool repairs it in
its own bounded loop (``inner_loop.run_inner_loop`` on the ``repair`` role)
and the main loop sees either the working result with what changed, or its
own original error. The failed attempts never enter the main context.

What the repair model gets: the script, the error, the tails of stderr and
stdout, and three tools that work in the conversation's own kernel:
``run_script`` (at most ``MAX_RUNS`` runs), ``list_files`` and ``head_file``
(the commonest failures are a wrong file name or column). It is told to make
the smallest fix and keep what the script computes and writes, and
``vet`` rejects a candidate that deletes computation, adds random or
placeholder data, adds try/except or prints and saves less, before it runs.

``repair_latex`` does the same for a compile_latex build that produced no
PDF, with search/replace edits and at most ``MAX_COMPILES`` builds.

Off unless ``MUNIN_RUN_REPAIR=on``.
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

from agent_trace import AgentTrace
from inner_loop import InnerTool, run_inner_loop

logger = logging.getLogger(__name__)

MAX_RUNS = 2
MAX_STEPS = 5
DIFF_CHARS = 2500

# Errors a code change cannot fix, or should not try to.
_SKIP = ("MemoryError", "KeyboardInterrupt", "SystemExit")

SYSTEM = (
    "You fix a Python script that raised an error in a persistent Jupyter-style "
    "kernel (the user's uploads are files in the working directory or under "
    "inputs/). Make the smallest change that fixes the error. Keep what the "
    "script computes, the files it writes, their names and what it prints. "
    "Your script is checked before it runs and REJECTED if it deletes or comments "
    "out lines of the computation, adds random, dummy or placeholder data, adds "
    "try/except, or prints or saves less than before. If the error is about a "
    "file or a column, call list_files or head_file first and use the real name. "
    "Then call run_script with the COMPLETE corrected script. When it runs, reply "
    "with one sentence saying what you changed. If the only way to make it run "
    "changes what the script computes (the data or column does not exist, the "
    "method cannot work), do not run anything: reply CANNOT FIX and why."
)

def repair_on() -> bool:
    return (os.environ.get("MUNIN_RUN_REPAIR") or "off").strip().lower() in ("on", "1", "true")


def eligible(payload: dict) -> bool:
    """A Python exception from the user's code (not a timeout, not an outage)."""
    if not isinstance(payload, dict) or not payload.get("error"):
        return False
    if payload.get("timed_out") or "stderr" not in payload:
        return False
    return not str(payload["error"]).startswith(_SKIP)


def first_line(error: str) -> str:
    lines = [ln for ln in str(error or "").strip().splitlines() if ln.strip()]
    return (lines[-1] if lines else "")[:300]


def diff(old: str, new: str) -> str:
    text = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                        "ran", "repaired", n=1))
    return text if len(text) <= DIFF_CHARS else text[:DIFF_CHARS] + "\n... [diff cut]"


# -- vetting a candidate --------------------------------------------------------
# A repair that makes a script run by computing something else is worse than
# none: the main loop gets a clean result for a different computation and no
# error to tell it so (3.2 A/B, 2026-12-05). These checks are deliberately
# blunt; a rejected candidate counts as one of the MAX_RUNS attempts.

_FAKE = re.compile(r"np\.random|\brandom\.|default_rng|\brng\b|\bdummy\b|placeholder|\bfake|synthetic"
                   r"|made[- ]up|\bexample data\b", re.I)
_HANDLER = re.compile(r"^\s*(try\s*:|except\b)")
_OUTPUT = re.compile(r"\bprint\s*\(|savefig\s*\(|\.to_(csv|excel|json|parquet)\s*\(|json\.dump\s*\("
                     r"|np\.save(txt|z)?\s*\(|\.write\s*\(|\bdisplay\s*\(")
DROP_MIN = 3          # dropped statements before the share test applies
DROP_SHARE = 0.15     # ... and the share of the original's statements


def _statements(code: str) -> list[str]:
    out = []
    for ln in code.splitlines():
        t = ln.strip()
        if t and not t.startswith("#"):
            out.append(t)
    return out


def _count(rx: re.Pattern, lines: list[str]) -> int:
    return sum(len(rx.findall(ln)) for ln in lines)


def vet(original: str, candidate: str) -> Optional[str]:
    """Why ``candidate`` is not an acceptable repair of ``original``, or None."""
    old, new = _statements(original), _statements(candidate)
    if _count(_FAKE, new) > _count(_FAKE, old):
        return "it adds random, dummy, placeholder or simulated data"
    if sum(bool(_HANDLER.match(ln)) for ln in new) > sum(bool(_HANDLER.match(ln)) for ln in old):
        return "it adds try/except, which hides the error instead of fixing it"
    if _count(_OUTPUT, new) < _count(_OUTPUT, old):
        return "it prints or saves less than the original"
    kept = set(new)
    dropped = [ln for ln in old if ln not in kept and not ln.startswith(("import ", "from "))
               and max((difflib.SequenceMatcher(None, ln, c).ratio() for c in new), default=0) < 0.6]
    if len(dropped) >= DROP_MIN and len(dropped) >= DROP_SHARE * max(len(old), 1):
        return (f"it removes {len(dropped)} of {len(old)} lines of the original "
                f"(for example: {dropped[0][:120]})")
    return None


@dataclass
class Repair:
    ok: bool
    code: str = ""
    payload: dict = field(default_factory=dict)
    runs: int = 0
    note: str = ""
    stopped: str = ""


ExecFn = Callable[[str], Awaitable[dict]]


def _task(code: str, payload: dict) -> str:
    return (
        f"The script:\n```python\n{code}\n```\n\n"
        f"It raised:\n{payload.get('error')}\n\n"
        f"stderr (end):\n{str(payload.get('stderr') or '')[-1500:]}\n\n"
        f"stdout (end):\n{str(payload.get('stdout') or '')[-800:]}"
    )


_LIST = (
    "import os as _munin_os\n"
    "print('\\n'.join(sorted(_munin_os.path.join(r, f)[2:] for r, _d, fs in _munin_os.walk('.') "
    "for f in fs if not f.startswith('.'))[:200]))\n"
    "del _munin_os\n"
)


def _head(path: str, lines: int) -> str:
    return (
        f"with open({path!r}, errors='replace') as _munin_f:\n"
        f"    for _munin_i, _munin_l in zip(range({int(lines)}), _munin_f):\n"
        "        print(_munin_l.rstrip()[:300])\n"
        "del _munin_f\n"
    )


async def repair(code: str, payload: dict, exec_fn: ExecFn) -> Repair:
    """Try to fix ``code``, which produced the error ``payload``.

    ``exec_fn(code)`` runs code in the conversation's kernel and returns the
    raw sandbox payload. Returns the working code and its payload, or ok=False.
    """
    tr = AgentTrace("run_repair", error=first_line(payload.get("error")))
    runs: list[str] = []
    rejected: list[str] = []
    last_ok: dict = {}
    original = code

    async def run_script(code: str) -> dict:
        if len(runs) >= MAX_RUNS:
            return {"error": "no runs left"}
        runs.append(code)
        why = vet(original, code)
        if why:
            rejected.append(why)
            return {"error": f"rejected, not run: {why}. Keep what the script computes, "
                             "or reply CANNOT FIX."}
        r = await exec_fn(code)
        if r.get("error") or r.get("timed_out"):
            return {"error": r.get("error") or "timed out",
                    "stderr_tail": str(r.get("stderr") or "")[-1500:]}
        last_ok.clear()
        last_ok.update({"code": code, "payload": r})
        return {"ok": True, "stdout_tail": str(r.get("stdout") or "")[-800:]}

    async def list_files() -> dict:
        r = await exec_fn(_LIST)
        return {"files": str(r.get("stdout") or "").splitlines()[:200]} if not r.get("error") \
            else {"error": r.get("error")}

    async def head_file(path: str, lines: int = 15) -> dict:
        r = await exec_fn(_head(path, max(1, min(int(lines), 60))))
        return {"head": str(r.get("stdout") or "")} if not r.get("error") \
            else {"error": first_line(r.get("error"))}

    tools = [
        InnerTool("run_script", "Run the complete corrected script in the kernel.",
                  {"type": "object", "properties": {"code": {"type": "string"}},
                   "required": ["code"]}, run_script),
        InnerTool("list_files", "List the files in the working directory (uploads and outputs).",
                  {"type": "object", "properties": {}}, list_files),
        InnerTool("head_file", "Print the first lines of a text or CSV file.",
                  {"type": "object", "properties": {"path": {"type": "string"},
                                                    "lines": {"type": "integer"}},
                   "required": ["path"]}, head_file),
    ]

    def stop(calls: list) -> bool:
        return bool(last_ok) or len(runs) >= MAX_RUNS

    res = await run_inner_loop("repair", SYSTEM, _task(code, payload), tools,
                               max_steps=MAX_STEPS, stop=stop, purpose="run_repair",
                               trace=tr)
    ok = bool(last_ok)
    tr.finish(outcome="resolved" if ok else "failed", runs=len(runs), stopped=res.stopped)
    logger.info("run_repair outcome=%s runs=%d stopped=%s rejected=%d", "fixed" if ok else "failed",
                len(runs), res.stopped, len(rejected))
    if ok:
        return Repair(True, last_ok["code"], last_ok["payload"], len(runs),
                      (res.text or "").strip()[:300], res.stopped)
    note = (res.text or res.error or "").strip()[:300]
    if rejected and not note:
        note = f"a candidate was rejected because {rejected[-1]}"
    return Repair(False, runs=len(runs), note=note, stopped=res.stopped)


def annotate(original: str, payload: dict, rep: Repair) -> dict:
    """The fields the main loop sees about a repair (added to the payload)."""
    if rep.ok:
        return {"repaired": {
            "original_error": first_line(payload.get("error")),
            "change": rep.note or "the repair did not describe its change",
            "diff": diff(original, rep.code),
            "note": ("Your script failed and was repaired automatically; this is the "
                     "result of the repaired script, which is now the current code "
                     "(edit_python patches it). Check the diff still does what you meant."),
        }, "resulting_code": rep.code}
    return {"repair_tried": {
        "runs": rep.runs,
        "note": ("Automatic repair did not fix it" + (f": {rep.note}" if rep.note else ".")),
    }}



# -- LaTeX ---------------------------------------------------------------------
#
# The same idea for compile_latex: a build that produced no PDF is fixed inside
# the tool with search/replace edits (text_edits, the format update_artifact
# and compile_latex already use), at most MAX_COMPILES builds. A build that
# produced a PDF with warnings is left alone.

MAX_COMPILES = 3
LATEX_STEPS = 6
SOURCE_INLINE_CHARS = 12000

LATEX_SYSTEM = (
    "You fix a LaTeX document that failed to compile with pdflatex. Make the "
    "smallest edits that make it compile: a missing package, a typo in a "
    "command, an unbalanced brace or environment, a character that needs "
    "escaping. Do not rewrite or shorten the text, and do not remove content "
    "to make an error go away. Use view_source to read lines around an error "
    "(the error line numbers refer to the source). Call patch_and_compile with "
    "search/replace edits; each old_str must occur exactly once. When it "
    "compiles, reply with one sentence saying what you changed. If it cannot be "
    "fixed by editing, reply CANNOT FIX and why."
)


def latex_eligible(payload: dict) -> bool:
    """A build that produced no PDF because of the document (not an outage or timeout)."""
    return (isinstance(payload, dict) and payload.get("success") is False
            and not payload.get("timed_out") and "log_tail" in payload)


def _numbered(source: str, start: int = 1, end: Optional[int] = None) -> str:
    lines = source.splitlines()
    end = len(lines) if end is None else min(end, len(lines))
    return "\n".join(f"{i:5d}| {lines[i - 1]}" for i in range(max(1, start), end + 1))


def _latex_errors(payload: dict, n: int = 8) -> list:
    return [{k: e.get(k) for k in ("line", "message")} for e in (payload.get("errors") or [])[:n]]


CompileFn = Callable[[str], Awaitable[dict]]


async def repair_latex(source: str, payload: dict, compile_fn: CompileFn) -> Repair:
    """Edit ``source`` until ``compile_fn(source)`` succeeds, within MAX_COMPILES builds."""
    from text_edits import apply_edits

    tr = AgentTrace("latex_repair", errors=len(payload.get("errors") or []))
    state = {"source": source, "builds": 0, "ok": None}

    async def view_source(start_line: int, end_line: int) -> dict:
        start, end = int(start_line), int(end_line)
        return {"lines": _numbered(state["source"], start, min(end, start + 120))}

    async def patch_and_compile(edits: list) -> dict:
        if state["builds"] >= MAX_COMPILES:
            return {"error": "no builds left"}
        try:
            new, _ = apply_edits(state["source"], edits, old_key="old_str", new_key="new_str")
        except ValueError as e:
            return {"error": f"edit not applied: {e}"}
        state["builds"] += 1
        r = await compile_fn(new)
        state["source"] = new
        if r.get("success"):
            state["ok"] = {"source": new, "payload": r}
            return {"success": True}
        return {"success": False, "errors": _latex_errors(r),
                "log_tail": str(r.get("log_tail") or "")[-1500:]}

    tools = [
        InnerTool("patch_and_compile", "Apply search/replace edits to the source and compile it.",
                  {"type": "object", "properties": {"edits": {
                      "type": "array", "items": {"type": "object", "properties": {
                          "old_str": {"type": "string"}, "new_str": {"type": "string"}},
                          "required": ["old_str", "new_str"]}}},
                   "required": ["edits"]}, patch_and_compile),
        InnerTool("view_source", "Show source lines start_line..end_line (numbered, at most 120).",
                  {"type": "object", "properties": {"start_line": {"type": "integer"},
                                                    "end_line": {"type": "integer"}},
                   "required": ["start_line", "end_line"]}, view_source),
    ]
    shown = (f"The source (numbered):\n{_numbered(source)}" if len(source) <= SOURCE_INLINE_CHARS
             else f"The source has {len(source.splitlines())} lines; read the parts you need "
                  "with view_source.")
    task = (f"pdflatex produced no PDF. Errors:\n{json.dumps(_latex_errors(payload), ensure_ascii=False)}\n\n"
            f"Log (end):\n{str(payload.get('log_tail') or '')[-1500:]}\n\n{shown}")

    def stop(calls: list) -> bool:
        return state["ok"] is not None or state["builds"] >= MAX_COMPILES

    res = await run_inner_loop("repair", LATEX_SYSTEM, task, tools, max_steps=LATEX_STEPS,
                               stop=stop, purpose="latex_repair", trace=tr)
    ok = state["ok"] is not None
    tr.finish(outcome="resolved" if ok else "failed", builds=state["builds"], stopped=res.stopped)
    logger.info("latex_repair outcome=%s builds=%d stopped=%s", "fixed" if ok else "failed",
                state["builds"], res.stopped)
    if ok:
        return Repair(True, state["ok"]["source"], state["ok"]["payload"], state["builds"],
                      (res.text or "").strip()[:300], res.stopped)
    return Repair(False, runs=state["builds"], note=(res.text or res.error or "").strip()[:300],
                  stopped=res.stopped)


def annotate_latex(original: str, payload: dict, rep: Repair) -> dict:
    """What the main loop sees about a LaTeX repair."""
    if rep.ok:
        return {"repaired": {
            "original_errors": [e.get("message") for e in (payload.get("errors") or [])[:3]],
            "change": rep.note or "the repair did not describe its change",
            "diff": diff(original, rep.code),
            "note": ("The document did not compile and was repaired automatically; the "
                     ".tex artifact holds the repaired source, so later edits apply to it."),
        }}
    return {"repair_tried": {
        "builds": rep.runs,
        "note": ("Automatic repair did not fix the build" + (f": {rep.note}" if rep.note else ".")),
    }}
