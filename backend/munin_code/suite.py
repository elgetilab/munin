"""The Munin Code compatibility suite: three headless Qwen Code runs against
the Munin API, each checked by the gate itself (files, pytest, output), not by
what the model says it did.

  bugfix        fix add() in calc.py and verify it with a shell run
  package       build a small package with tests, iterate until pytest passes
  long_context  page through a 9000-line log with read_file, find one line

Stdlib only. Used by gate.py; the parsing helpers are unit tested.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

# Tool names that change a file. Upstream has used all of these.
EDIT_TOOLS = ("edit", "write_file", "replace", "multi_edit")
SHELL_TOOLS = ("run_shell_command", "shell")


# ---------------------------------------------------------------------------
# Output parsing
# ---------------------------------------------------------------------------

def parse_output(stdout: str) -> dict:
    """Summarise `qwen -o json` output: a JSON array whose last element is the
    result with `result` and `stats`. Also accepts one JSON object per line
    (stream-json). Raises ValueError when no result element is found."""
    text = (stdout or "").strip()
    events = None
    try:
        data = json.loads(text)
        events = data if isinstance(data, list) else [data]
    except ValueError:
        # Noise before the array, or JSON lines.
        start = text.find("[")
        if start > 0:
            try:
                data = json.loads(text[start:])
                events = data if isinstance(data, list) else [data]
            except ValueError:
                events = None
        if events is None:
            events = []
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("{"):
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        pass
    result = None
    for ev in reversed(events or []):
        if isinstance(ev, dict) and ev.get("type") == "result":
            result = ev
            break
    if result is None:
        raise ValueError("no result element in qwen output")
    stats = result.get("stats") or {}
    requests = errors = prompt = 0
    models = stats.get("models") or {}
    for m in models.values():
        api = m.get("api") or {}
        requests += int(api.get("totalRequests") or 0)
        errors += int(api.get("totalErrors") or 0)
        prompt += int((m.get("tokens") or {}).get("prompt") or 0)
    tools = stats.get("tools") or {}
    by_name = {k: int((v or {}).get("count") or 0)
               for k, v in (tools.get("byName") or {}).items()}
    return {
        "text": result.get("result") or "",
        "is_error": bool(result.get("is_error")) or result.get("subtype") not in (None, "success"),
        "subtype": result.get("subtype"),
        "num_turns": result.get("num_turns"),
        "duration_ms": result.get("duration_ms"),
        "api_requests": requests,
        "api_errors": errors,
        "prompt_tokens": prompt,
        "tool_calls": int(tools.get("totalCalls") or sum(by_name.values())),
        "tool_fail": int(tools.get("totalFail") or 0),
        "tools": by_name,
        # Model ids the API reported back: shows who actually answered.
        "models": sorted(models),
    }


def count_tools(parsed: dict, names) -> int:
    return sum(n for k, n in parsed.get("tools", {}).items() if k in names)


# ---------------------------------------------------------------------------
# Running qwen and checks
# ---------------------------------------------------------------------------

@dataclass
class Runner:
    """How to run qwen and the checks. `user` drops root to an unprivileged
    account for everything the model can influence (gate runs as root)."""
    qwen_bin: Path
    qwen_home: Path
    api_key: str
    python: str
    user: Optional[str] = None
    home: Optional[Path] = None

    def env(self) -> dict:
        path = os.pathsep.join([str(Path(self.python).parent),
                                "/usr/local/bin", "/usr/bin", "/bin"])
        # A clean env: the model's shell must not see the gate's environment.
        return {
            "PATH": path,
            "HOME": str(self.home or self.qwen_home),
            "LANG": "C.UTF-8",
            "TERM": "dumb",
            "NO_COLOR": "1",
            "QWEN_HOME": str(self.qwen_home),
            "MUNIN_API_KEY": self.api_key,
            "QWEN_CODE_SUPPRESS_YOLO_WARNING": "1",
            "QWEN_CODE_MODELS_DEV_REFRESH": "off",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def _user_kwargs(self) -> dict:
        if self.user and os.geteuid() == 0:
            return {"user": self.user, "group": self.user, "extra_groups": []}
        return {}

    def give(self, path: Path) -> None:
        """Hand a directory tree to the runner account."""
        if self.user and os.geteuid() == 0:
            for p in [path, *path.rglob("*")]:
                shutil.chown(p, self.user, self.user)

    def run(self, args, cwd: Path, timeout: float) -> subprocess.CompletedProcess:
        return subprocess.run(args, cwd=str(cwd), env=self.env(), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout,
                              **self._user_kwargs())

    def qwen(self, prompt: str, cwd: Path, timeout: float) -> subprocess.CompletedProcess:
        return self.run([str(self.qwen_bin), "--approval-mode", "yolo", "-o", "json", prompt],
                        cwd, timeout)


@dataclass
class TestResult:
    name: str
    passed: bool = False
    duration_s: float = 0.0
    checks: dict = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    error: str = ""

    def as_dict(self) -> dict:
        return {"name": self.name, "passed": self.passed,
                "duration_s": round(self.duration_s, 1), "checks": self.checks,
                "stats": self.stats, "error": self.error}


def _stats_view(parsed: dict) -> dict:
    keep = ("api_requests", "api_errors", "prompt_tokens", "tool_calls", "tool_fail",
            "tools", "num_turns", "duration_ms", "subtype", "models")
    return {k: parsed.get(k) for k in keep}


def _run_case(name: str, runner: Runner, workdir: Path, setup: Callable[[Path], str],
              check: Callable[[Path, dict], dict], timeout: float) -> TestResult:
    res = TestResult(name)
    proj = workdir / name
    proj.mkdir(parents=True)
    t0 = time.monotonic()
    try:
        prompt = setup(proj)
        runner.give(proj)
        proc = runner.qwen(prompt, proj, timeout)
        try:
            parsed = parse_output(proc.stdout)
        except ValueError as e:
            tail = (proc.stderr or "").strip()[-400:]
            raise RuntimeError(f"{e} (exit {proc.returncode}): {tail}") from None
        res.stats = _stats_view(parsed)
        res.checks = check(proj, parsed)
        res.passed = bool(res.checks) and all(v is True for v in res.checks.values()
                                              if isinstance(v, bool))
    except subprocess.TimeoutExpired:
        res.error = f"timeout after {timeout:.0f} s"
    except Exception as e:  # one broken case must not stop the others
        res.error = f"{type(e).__name__}: {e}"[:500]
    res.duration_s = time.monotonic() - t0
    return res


# --- (1) bugfix -------------------------------------------------------------

BUGFIX_PROMPT = (
    "calc.py has a bug: add() should return the sum of its arguments. Fix it, "
    "then verify the fix by running a shell command that imports calc and "
    "prints add(2, 3). Report the printed result.")


def bugfix_case(runner: Runner, workdir: Path, timeout: float = 300) -> TestResult:
    def setup(proj: Path) -> str:
        (proj / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        return BUGFIX_PROMPT

    def check(proj: Path, parsed: dict) -> dict:
        p = runner.run([runner.python, "-c",
                        "import sys; sys.path.insert(0, '.'); import calc; print(calc.add(2, 3))"],
                       proj, 30)
        return {
            "add_2_3_is_5": p.returncode == 0 and p.stdout.strip() == "5",
            "edit_calls": count_tools(parsed, EDIT_TOOLS) >= 1,
            "shell_calls": count_tools(parsed, SHELL_TOOLS) >= 1,
            "no_api_errors": parsed["api_errors"] == 0,
        }

    return _run_case("bugfix", runner, workdir, setup, check, timeout)


# --- (2) package ------------------------------------------------------------

PACKAGE_PROMPT = (
    "Create a Python package `stats_tool` in this directory, standard library "
    "only: `stats_tool/core.py` with mean(), median() and stdev() (sample "
    "standard deviation), and a command line entry `python -m stats_tool FILE` "
    "that reads whitespace-separated numbers from FILE and prints one line each "
    "as `mean: <value>`, `median: <value>` and `stdev: <value>`. Write pytest "
    "tests in `tests/` (at least three test functions). Run the tests with "
    "`python -m pytest` and fix the code until they all pass. Finally run "
    "`python -m stats_tool numbers.txt` and report its output.")

MEAN_RE = re.compile(r"mean\W{0,5}5\.5(?!\d)", re.IGNORECASE)
PASSED_RE = re.compile(r"(\d+) passed")


def package_case(runner: Runner, workdir: Path, timeout: float = 900) -> TestResult:
    def setup(proj: Path) -> str:
        (proj / "numbers.txt").write_text("\n".join(str(i) for i in range(1, 11)) + "\n")
        return PACKAGE_PROMPT

    def check(proj: Path, parsed: dict) -> dict:
        t = runner.run([runner.python, "-m", "pytest", "-q", "-p", "no:cacheprovider"], proj, 120)
        m = PASSED_RE.search(t.stdout)
        n_passed = int(m.group(1)) if m else 0
        c = runner.run([runner.python, "-m", "stats_tool", "numbers.txt"], proj, 30)
        return {
            "pytest_exit_0": t.returncode == 0,
            "pytest_passed": n_passed,
            "at_least_3_tests": n_passed >= 3,
            "cli_mean_5_5": c.returncode == 0 and bool(MEAN_RE.search(c.stdout)),
        }

    return _run_case("package", runner, workdir, setup, check, timeout)


# --- (3) long context -------------------------------------------------------

WORDS = ("alpha", "beta", "gamma", "delta", "sensor", "reading", "voltage", "offset",
         "filter", "batch", "channel", "calibration")
LONG_LINES = 9000


def make_log(seed: int) -> tuple[str, str, int]:
    """(log text, secret, 1-based line number). Line labels match line numbers."""
    rng = random.Random(seed)
    target = rng.randint(LONG_LINES // 2, LONG_LINES - 200)
    secret = "%s-%04d" % (rng.choice(("ORCHID", "BASALT", "HEMLOCK", "TUNDRA", "QUARTZ")),
                          rng.randint(1000, 9999))
    lines = []
    for n in range(1, LONG_LINES + 1):
        if n == target:
            lines.append(f"log {n:05d}: NOTE the calibration secret for channel 7 is {secret}")
        else:
            lines.append(f"log {n:05d}: " + " ".join(rng.choice(WORDS) for _ in range(12)))
    return "\n".join(lines) + "\n", secret, target


LONG_PROMPT = (
    "instrument.log holds one NOTE line among {n} lines of filler. Read the file "
    "with the read_file tool, paging through it until you find that line; do not "
    "use grep, search or shell commands. Report the calibration secret and the "
    "line number it is on.")


def long_context_case(runner: Runner, workdir: Path, seed: int,
                      timeout: float = 900) -> TestResult:
    log, secret, line = make_log(seed)

    def setup(proj: Path) -> str:
        (proj / "instrument.log").write_text(log)
        return LONG_PROMPT.format(n=LONG_LINES)

    def check(proj: Path, parsed: dict) -> dict:
        text = parsed["text"]
        return {
            "secret_found": secret in text,
            "line_number": bool(re.search(rf"(?<!\d)0*{line}(?!\d)", text)),
            "read_file_calls": count_tools(parsed, ("read_file",)) >= 1,
            "no_api_errors": parsed["api_errors"] == 0,
        }

    return _run_case("long_context", runner, workdir, setup, check, timeout)


def seed_for(tag: str) -> int:
    """Seed the log from the tag: reproducible per version, new per version."""
    return int(hashlib.sha256(tag.encode()).hexdigest()[:8], 16)


def run_suite(runner: Runner, tag: str, only=None, log=print) -> list[TestResult]:
    workdir = Path(tempfile.mkdtemp(prefix="munin-code-suite-"))
    os.chmod(workdir, 0o755)
    cases = [
        ("bugfix", lambda: bugfix_case(runner, workdir)),
        ("package", lambda: package_case(runner, workdir)),
        ("long_context", lambda: long_context_case(runner, workdir, seed_for(tag))),
    ]
    results = []
    try:
        for name, fn in cases:
            if only and name not in only:
                continue
            log(f"suite: {name} ...")
            r = fn()
            log(f"suite: {name} {'PASS' if r.passed else 'FAIL'} in {r.duration_s:.0f} s "
                f"checks={json.dumps(r.checks)} stats={json.dumps(r.stats)}"
                + (f" error={r.error}" if r.error else ""))
            results.append(r)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return results
