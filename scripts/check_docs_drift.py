#!/usr/bin/env python3
"""Fail when a served page or the chat UI names a model by hand.

The docs render the model, embeddings and fallback from the running
deployment (gateway /api/system, through Caddy's /_facts.json), so a model
switch updates them. A model name typed into a page goes stale silently; the
2026-11 docs still said Qwen3.8-27B and SPECTER months after both were
replaced. This check keeps it from happening again.

Forbidden terms come from the profiles themselves (every MODEL_NAME,
MODEL_DISPLAY and MODEL_ID in backend/config/models/*.env), plus the
embedding models and the hosted fallbacks, so adding a profile extends the
check with no edit here. Matching is case-insensitive.

Scanned: frontend/static (html, js, css), frontend/webui/src (ts, tsx; tests
excluded) and frontend/auth/templates. A line that must name a model, such
as a paper result tied to the model it was measured on, goes in
scripts/docs-drift-allowlist.txt as `path<TAB or spaces>substring  # reason`.

Second check: numbers that have a live source. The docs pages
(frontend/static/docs and landing, *.html) must not hand-type the context
window, the output cap or the monthly token quota; /api/system serves them
(backbone.context_window, serving.max_output_tokens, quota.tokens_per_month).
Values come from the profiles (VLLM_MAX_MODEL_LEN*), the compose default for
VLLM_MAX_OUTPUT_TOKENS and frontend/config/quotas.yml.example, plus the
values the docs used before. Text inside template actions ({{ ... }}) and in
{{ else }} fallback branches is skipped. A historical mention (a benchmark
run at 64k, say) goes in the same allowlist.

Usage: python3 scripts/check_docs_drift.py   (exit 1 on a finding)
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ROOT / "backend" / "config" / "models"
ALLOWLIST = ROOT / "scripts" / "docs-drift-allowlist.txt"

# Not in any profile: the encoders and the hosted fallback models.
EXTRA_TERMS = ["SPECTER", "bge-large", "bge-base", "claude-haiku", "Claude Haiku",
               "claude-sonnet", "Claude Sonnet"]

SCAN = [
    (ROOT / "frontend" / "static", {".html", ".js", ".css"}),
    (ROOT / "frontend" / "webui" / "src", {".ts", ".tsx"}),
    (ROOT / "frontend" / "auth" / "templates", {".html"}),
]

# Live numbers: where they are scanned and where their values come from.
NUMBER_SCAN = [ROOT / "frontend" / "static" / "docs", ROOT / "frontend" / "static" / "landing"]
COMPOSE = ROOT / "backend" / "docker" / "docker-compose.yml"
QUOTAS_EXAMPLE = ROOT / "frontend" / "config" / "quotas.yml.example"
# Values the docs typed before, kept so an old number cannot come back.
KNOWN_WINDOWS = {65536, 131072, 262144}
KNOWN_OUTPUT_CAPS = {16384}
KNOWN_QUOTAS = {100_000_000}

_KV = re.compile(r'^(MODEL_NAME|MODEL_DISPLAY|MODEL_ID)=["\']?([^"\'\n#]+?)["\']?\s*$')


def terms() -> list[str]:
    out: set[str] = set(EXTRA_TERMS)
    for f in sorted(PROFILES.glob("*.env")):
        for line in f.read_text().splitlines():
            m = _KV.match(line.strip())
            if m and m.group(2).strip():
                val = m.group(2).strip()
                out.add(val)
                # The checkpoint's repo name without the quantizer prefix too:
                # "cyankiwi/Qwen3.8-27B-AWQ-INT4" -> "Qwen3.8-27B-AWQ-INT4".
                if "/" in val:
                    out.add(val.split("/", 1)[1])
    # Longest first, so a finding reports the most specific term.
    return sorted(out, key=lambda t: (-len(t), t.lower()))


def _num_variants(n: int) -> list[str]:
    """Regex alternatives for how a page might type n."""
    out = [str(n), f"{n:,}"]
    return [re.escape(v) for v in out]


def number_patterns() -> list[tuple[str, re.Pattern]]:
    windows, caps, quotas = set(KNOWN_WINDOWS), set(KNOWN_OUTPUT_CAPS), set(KNOWN_QUOTAS)
    for f in sorted(PROFILES.glob("*.env")):
        for m in re.finditer(r"^VLLM_MAX_MODEL_LEN\w*=[\"']?(\d+)", f.read_text(), re.M):
            windows.add(int(m.group(1)))
    if COMPOSE.exists():
        for m in re.finditer(r"VLLM_MAX_OUTPUT_TOKENS:-(\d+)", COMPOSE.read_text()):
            caps.add(int(m.group(1)))
    if QUOTAS_EXAMPLE.exists():
        m = re.search(r"^\s+tokens_per_month:\s*([\d_]+)", QUOTAS_EXAMPLE.read_text(), re.M)
        if m:
            quotas.add(int(m.group(1).replace("_", "")))

    def build(label: str, alts: list[str]) -> tuple[str, re.Pattern]:
        # Not part of a longer number, a decimal or a word.
        return label, re.compile(r"(?<![\w.,])(?:" + "|".join(alts) + r")(?![\w]|[.,]\d)", re.I)

    win_alts = [a for n in sorted(windows) for a in _num_variants(n)]
    # "256k", "256 K", "256K-token": the window in kibi-tokens.
    win_alts += [rf"{n // 1024}\s?k" for n in sorted(windows) if n % 1024 == 0]
    quota_alts = [a for n in sorted(quotas) for a in _num_variants(n)]
    quota_alts += [rf"{n // 1_000_000}\s?(?:M|million)" for n in sorted(quotas) if n % 1_000_000 == 0]
    return [
        build("context window (backbone.context_window)", win_alts),
        build("output cap (serving.max_output_tokens)", [a for n in sorted(caps) for a in _num_variants(n)]),
        build("monthly quota (quota.tokens_per_month)", quota_alts),
    ]


_ACTION = re.compile(r"\{\{-?(.*?)-?\}\}", re.S)
_OPENERS = ("if", "with", "range", "block", "define")


def strip_template(text: str) -> str:
    """Blank template actions and the text of {{ else }} branches, keeping
    line breaks so line numbers still match."""
    out, stack, pos = [], [], 0

    def keep(chunk: str, blank: bool) -> str:
        return re.sub(r"[^\n]", " ", chunk) if blank else chunk

    for m in _ACTION.finditer(text):
        out.append(keep(text[pos:m.start()], any(stack)))
        out.append(keep(m.group(0), True))
        words = m.group(1).strip().split()
        word = words[0] if words else ""
        if word in _OPENERS:
            stack.append(False)
        elif word == "else" and stack:
            stack[-1] = True
        elif word == "end" and stack:
            stack.pop()
        pos = m.end()
    out.append(keep(text[pos:], any(stack)))
    return "".join(out)


def number_files():
    for base in NUMBER_SCAN:
        if base.exists():
            for p in sorted(base.glob("*.html")):
                yield p.relative_to(ROOT).as_posix(), p


def allowlist() -> list[tuple[str, str]]:
    rules = []
    if not ALLOWLIST.exists():
        return rules
    for n, raw in enumerate(ALLOWLIST.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip() if not raw.lstrip().startswith("#") else ""
        if not line:
            continue
        parts = re.split(r"\s{2,}|\t", line, maxsplit=1)
        if len(parts) != 2 or "#" not in raw:
            raise SystemExit(f"{ALLOWLIST.name}:{n}: expected `path  substring  # reason`")
        rules.append((parts[0].strip(), parts[1].strip()))
    return rules


def files():
    for base, exts in SCAN:
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix not in exts:
                continue
            rel = p.relative_to(ROOT).as_posix()
            if "/node_modules/" in rel or ".test." in p.name or "/test/" in rel:
                continue
            # The built chat bundle (gitignored output of webui/src, which is
            # scanned); an old build would otherwise fail the deploy check.
            if rel.startswith("frontend/static/chat/"):
                continue
            yield rel, p


def main() -> int:
    ts = terms()
    pattern = re.compile("|".join(re.escape(t) for t in ts), re.IGNORECASE)
    rules = allowlist()
    used: set[int] = set()
    findings = []
    for rel, p in files():
        for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            m = pattern.search(line)
            if not m:
                continue
            hit = next((i for i, (path, sub) in enumerate(rules) if path == rel and sub in line), None)
            if hit is not None:
                used.add(hit)
                continue
            findings.append(f"{rel}:{n}: names {m.group(0)!r}: {line.strip()[:140]}")
    numbers = number_patterns()
    num_findings = []
    for rel, p in number_files():
        raw = p.read_text(errors="replace")
        for n, (line, live) in enumerate(zip(raw.splitlines(), strip_template(raw).splitlines()), 1):
            for label, pat in numbers:
                m = pat.search(live)
                if not m:
                    continue
                hit = next((i for i, (path, sub) in enumerate(rules) if path == rel and sub in line), None)
                if hit is not None:
                    used.add(hit)
                    continue
                num_findings.append(f"{rel}:{n}: hand-typed {label} {m.group(0)!r}: {line.strip()[:140]}")
    stale = [f"{ALLOWLIST.name}: unused entry {path}  {sub}" for i, (path, sub) in enumerate(rules)
             if i not in used]
    for f in findings + num_findings + stale:
        print(f)
    if findings or num_findings or stale:
        print(f"\n{len(findings)} hand-typed model name(s), {len(num_findings)} hand-typed live number(s), "
              f"{len(stale)} stale allowlist entr(ies). "
              "Render facts from /_facts.json (see frontend/static/docs/architecture.html), "
              "use the `munin` model alias in examples, or allowlist the line with a reason.")
        return 1
    print(f"[docs-drift] ok: {len(ts)} model terms and {len(numbers)} live numbers, "
          "none hand-typed in served pages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
