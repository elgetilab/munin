#!/usr/bin/env python3
"""Munin Code version gate (docs/agent-track/MUNIN-CODE-PLAN.md, step 2).

Daily on the cluster: find the newest upstream Qwen Code release, verify its
standalone builds against upstream's SHA256SUMS, run the compatibility suite
(suite.py) against the Munin API, and on a pass write approved.json, which the
retrieval API serves as GET /api/munin-code/approved and the VPS mirrors.
A failure keeps the previous approved.json and alerts.

State in MUNIN_CODE_STATE_DIR (default /opt/munin/data/munin-code):
  approved.json     the promoted version (C1 shape)
  gate-log.jsonl    one line per run

Stdlib only. Runs as root under systemd; everything the model can influence
runs as MUNIN_CODE_RUNNER_USER (default munin-code) with a clean environment.

  gate.py [--dry-run] [--force] [--tag vX.Y.Z] [--state-dir DIR]
          [--qwen-dir DIR] [--only bugfix,package,long_context]
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import pwd
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import suite  # noqa: E402

REPO = "QwenLM/qwen-code"
ASSETS = {
    "linux-x64": "qwen-code-linux-x64.tar.gz",
    "linux-arm64": "qwen-code-linux-arm64.tar.gz",
    "win-x64": "qwen-code-win-x64.zip",
}
SUMS = "SHA256SUMS"
TEMPLATE = HERE / "settings.template.json"
DEFAULT_WINDOW = {"stop": "02:00", "start": "06:00", "tz": "Europe/Berlin"}
RETRY_AFTER = timedelta(hours=20)
UA = "munin-code-gate"


def env(name: str, default: str) -> str:
    return os.environ.get(name, "").strip() or default


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def http_get(url: str, timeout: float = 30, headers: Optional[dict] = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_json(url: str, timeout: float = 30, headers: Optional[dict] = None):
    return json.loads(http_get(url, timeout, headers))


def github_headers() -> dict:
    h = {"Accept": "application/vnd.github+json"}
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def download(url: str, dest: Path, timeout: float = 600) -> None:
    """Stream to a temp file, then rename, so a dest never holds a partial file."""
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    os.replace(tmp, dest)


# ---------------------------------------------------------------------------
# Releases and checksums
# ---------------------------------------------------------------------------

TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def version_key(tag: str) -> Optional[tuple]:
    m = TAG_RE.match(tag or "")
    return tuple(int(x) for x in m.groups()) if m else None


def pick_release(releases: list, tag: Optional[str] = None) -> Optional[dict]:
    """Newest non-draft, non-prerelease vX.Y.Z release that ships all three
    builds and SHA256SUMS (or exactly `tag`, with the same requirements)."""
    best = None
    for rel in releases or []:
        t = rel.get("tag_name") or ""
        if rel.get("draft") or rel.get("prerelease") or version_key(t) is None:
            continue
        if tag and t != tag:
            continue
        by_name = {a.get("name"): a for a in rel.get("assets") or []}
        if SUMS not in by_name or any(n not in by_name for n in ASSETS.values()):
            continue
        cand = {
            "tag": t,
            "version": t[1:],
            "sums_url": by_name[SUMS].get("browser_download_url"),
            "assets": {
                plat: {
                    "name": name,
                    "url": by_name[name].get("browser_download_url"),
                    "size": by_name[name].get("size"),
                    # Newer GitHub APIs report "sha256:<hex>"; cross-checked when present.
                    "digest": (by_name[name].get("digest") or "").removeprefix("sha256:") or None,
                }
                for plat, name in ASSETS.items()
            },
        }
        if best is None or version_key(t) > version_key(best["tag"]):
            best = cand
    return best


def parse_sums(text: str) -> dict:
    """SHA256SUMS lines: '<hex>  <name>' (a '*' before the name marks binary mode)."""
    out = {}
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            out[parts[1].lstrip("*").strip()] = parts[0].lower()
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class ChecksumError(Exception):
    pass


def verify_assets(release: dict, sums: dict, files: dict) -> dict:
    """{platform: sha256} once every build matches SHA256SUMS (and GitHub's
    digest when it reports one). Raises ChecksumError naming every mismatch."""
    out, bad = {}, []
    for plat, a in release["assets"].items():
        want = sums.get(a["name"])
        if not want:
            bad.append(f"{a['name']}: not in {SUMS}")
            continue
        if a.get("digest") and a["digest"].lower() != want:
            bad.append(f"{a['name']}: {SUMS} and the GitHub digest disagree")
            continue
        path = files.get(plat)
        if path is None:
            bad.append(f"{a['name']}: not downloaded")
            continue
        got = sha256_file(path)
        if got != want:
            bad.append(f"{a['name']}: sha256 {got[:12]}.. != {want[:12]}..")
            continue
        out[plat] = want
    if bad:
        raise ChecksumError("; ".join(bad))
    return out


# ---------------------------------------------------------------------------
# Serving check
# ---------------------------------------------------------------------------

def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def in_stop_window(now: datetime, window: dict) -> bool:
    """True while vLLM is scheduled off (stop <= local time < start)."""
    local = now.astimezone(ZoneInfo(window.get("tz") or DEFAULT_WINDOW["tz"]))
    t = local.hour * 60 + local.minute
    stop, start = _hm(window["stop"]), _hm(window["start"])
    return stop <= t < start if stop <= start else (t >= stop or t < start)


def serving_check(facts: dict, now: datetime) -> tuple[bool, str]:
    """Test only against vLLM itself: never the hosted fallback, never in the
    nightly stop window."""
    if not facts.get("served"):
        return False, "vLLM is not serving the model"
    if (facts.get("fallback") or {}).get("active"):
        return False, "the hosted fallback is active"
    serving = facts.get("serving") or {}
    if not serving.get("always_on"):
        window = serving.get("service_window") or DEFAULT_WINDOW
        try:
            if in_stop_window(now, window):
                return False, "inside the nightly stop window"
        except (KeyError, ValueError):
            if in_stop_window(now, DEFAULT_WINDOW):
                return False, "inside the nightly stop window"
    return True, "vLLM serving"


def expected_model(facts: dict) -> Optional[str]:
    """The model id vLLM answers with: the live one, else the profile's."""
    return ((facts.get("serving") or {}).get("served_model")
            or (facts.get("backbone") or {}).get("served_name"))


def answered_by_check(expected: Optional[str], results: list) -> tuple[bool, str]:
    """Every model that answered during the suite must be vLLM's. The gateway
    can be on its standby or the fallback can take over mid run; then the
    answers came from another model and prove nothing about Qwen Code."""
    if not expected:
        return False, "served model unknown in /api/system"
    seen = set()
    for r in results:
        seen.update((r.stats or {}).get("models") or [])
    other = sorted(seen - {expected})
    if other:
        return False, f"answered by {', '.join(other)}, not {expected}"
    if not seen and any(r.passed for r in results):
        return False, "qwen did not report which model answered"
    return True, f"answered by {expected}"


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

def read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def read_log(path: Path) -> list:
    out = []
    try:
        for line in path.read_text().splitlines():
            with contextlib.suppress(ValueError):
                out.append(json.loads(line))
    except OSError:
        pass
    return out


def write_json_atomic(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def append_log(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(entry, separators=(",", ":")) + "\n")


def decide(tag: str, approved: Optional[dict], log: list, now: datetime,
           force: bool = False) -> tuple[bool, str]:
    """(test it?, why). Skips an approved or older tag, one that failed twice,
    and one that failed once less than a day ago (it gets one retry)."""
    if force:
        return True, "forced"
    if approved and approved.get("tag"):
        if approved["tag"] == tag:
            return False, "already approved"
        ak, tk = version_key(approved["tag"]), version_key(tag)
        if ak and tk and tk < ak:
            return False, f"older than the approved {approved['tag']}"
    fails = [e for e in log if e.get("tag") == tag and e.get("result") == "failed"
             and not e.get("dry_run")]
    if len(fails) >= 2:
        return False, "failed twice"
    if len(fails) == 1:
        at = parse_iso(fails[0].get("at", ""))
        if at and now - at < RETRY_AFTER:
            return False, "failed once, retrying tomorrow"
        return True, "retry after one failure"
    return True, "new release"


def approved_doc(release: dict, shas: dict, results: list, now: datetime) -> dict:
    return {
        "version": release["version"],
        "tag": release["tag"],
        "tested_at": iso(now),
        "assets": {plat: {"name": a["name"], "sha256": shas[plat]}
                   for plat, a in release["assets"].items()},
        "suite": {"passed": sum(1 for r in results if r.passed), "total": len(results)},
    }


# ---------------------------------------------------------------------------
# Alerts: the same three channels as scripts/vllm/check-vllm-health.sh
# ---------------------------------------------------------------------------

def _webhook_payload(url: str, text: str) -> tuple[bytes, str]:
    fmt = os.environ.get("MUNIN_ALERT_FORMAT", "").strip()
    if not fmt:
        fmt = ("slack" if "hooks.slack.com" in url else
               "discord" if "discord.com/api/webhooks" in url or "discordapp.com/api/webhooks" in url else
               "ntfy" if "ntfy" in url else
               "gotify" if "gotify" in url or "/message?token=" in url else "json")
    if fmt == "ntfy":
        return text.encode(), "text/plain"
    key = {"slack": "text", "discord": "content", "gotify": "message"}.get(fmt, "text")
    return json.dumps({key: text}).encode(), "application/json"


PLACEHOLDERS = ("CHANGE-ME", "CHANGE_ME", "change-me", "your-topic", "example.com", "EXAMPLE")


def alert(msg: str, dry_run: bool) -> None:
    host = socket.gethostname().split(".")[0]
    text = f"[munin/{host}] Munin Code gate: {msg}"
    if dry_run:
        print(f"[dry-run] would alert: {text}")
        return
    log_path = Path(env("MUNIN_CODE_ALERT_LOG", "/var/log/cluster-admin/munin-code-gate.log"))
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a") as f:
            f.write(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}: ALERT: {msg}\n")
    except OSError as e:
        print(f"alert log not writable: {e}", file=sys.stderr)
    banner = ("\n" + "=" * 61 + "\n  MUNIN CODE VERSION GATE\n" + "=" * 61 +
              f"\n{msg}\n\nSee {log_path}\n" + "=" * 61 + "\n")
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["wall"], input=banner, text=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = os.environ.get("MUNIN_ALERT_WEBHOOK", "").strip()
    if url and not any(p in url for p in PLACEHOLDERS):
        data, ctype = _webhook_payload(url, text)
        try:
            req = urllib.request.Request(url, data=data, method="POST",
                                         headers={"Content-Type": ctype, "User-Agent": UA})
            urllib.request.urlopen(req, timeout=15).close()
        except OSError as e:
            print(f"webhook failed: {type(e).__name__}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def _valid_settings(s) -> bool:
    try:
        p = s["modelProviders"]["openai"][0]
        return bool(p["baseUrl"]) and p["envKey"] == "MUNIN_API_KEY"
    except (KeyError, IndexError, TypeError):
        return False


def default_base() -> str:
    """https://<MUNIN_DOMAIN> (cluster.env), else the reference deployment."""
    return "https://" + env("MUNIN_DOMAIN", "muninai.org")


def load_settings(base: str, facts: Optional[dict]) -> tuple[dict, str]:
    """G4 from the VPS, else the template in this package with the window,
    vision and display name filled from /api/system."""
    url = base.rstrip("/") + "/munin-code/settings.json"
    with contextlib.suppress(OSError, ValueError):
        s = http_json(url, timeout=15)
        if _valid_settings(s):
            return s, url
    s = json.loads(TEMPLATE.read_text())
    bb = (facts or {}).get("backbone") or {}
    p = s["modelProviders"]["openai"][0]
    domain = os.environ.get("MUNIN_DOMAIN", "").strip()
    if domain:
        p["baseUrl"] = f"https://api.{domain}/v1"
    if bb.get("display"):
        p["name"] = f"Munin ({bb['display']})"
    if isinstance(bb.get("context_window"), int):
        p["generationConfig"]["contextWindowSize"] = bb["context_window"]
    if isinstance(bb.get("vision"), bool):
        p["generationConfig"]["modalities"]["image"] = bb["vision"]
    return s, "template"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def host_platform() -> str:
    return "linux-arm64" if platform.machine().lower() in ("aarch64", "arm64") else "linux-x64"


def extract(archive: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as t:
        t.extractall(dest, filter="data")
    root = dest / "qwen-code"
    if not (root / "bin" / "qwen").is_file():
        raise RuntimeError("archive has no qwen-code/bin/qwen")
    return root


def open_readable(root: Path) -> None:
    """Let the runner account read and run the extracted build (o+rX)."""
    for p in [root.parent, root, *root.rglob("*")]:
        if p.is_symlink():
            continue
        mode = os.stat(p).st_mode
        extra = 0o005 if p.is_dir() or mode & 0o100 else 0o004
        os.chmod(p, mode | extra)


class Gate:
    def __init__(self, args):
        self.args = args
        self.state = Path(args.state_dir or env("MUNIN_CODE_STATE_DIR", "/opt/munin/data/munin-code"))
        self.approved_path = self.state / "approved.json"
        self.log_path = self.state / "gate-log.jsonl"
        self.base = env("MUNIN_CODE_BASE", default_base())
        self.system_url = env("MUNIN_CODE_SYSTEM_URL", "http://localhost:8080/api/system")
        self.runner_user = env("MUNIN_CODE_RUNNER_USER", "munin-code")
        self.started = now_utc()
        self.entry = {"at": iso(self.started), "tag": args.tag, "result": None,
                      "reason": "", "dry_run": bool(args.dry_run)}

    def say(self, msg: str) -> None:
        print(msg, flush=True)

    def finish(self, result: str, reason: str, code: int, alert_msg: Optional[str] = None) -> int:
        self.entry.update(result=result, reason=reason,
                          duration_s=round((now_utc() - self.started).total_seconds(), 1))
        line = json.dumps(self.entry, separators=(",", ":"))
        if self.args.dry_run:
            self.say(f"[dry-run] gate-log entry: {line}")
        else:
            append_log(self.log_path, self.entry)
        self.say(f"result: {result} ({reason})")
        if alert_msg:
            alert(alert_msg, self.args.dry_run)
        return code

    def run(self) -> int:
        args = self.args
        key = os.environ.get("MUNIN_CODE_GATE_KEY", "").strip()
        if not key:
            return self.finish("skipped", "MUNIN_CODE_GATE_KEY is not set", 0)
        if os.geteuid() == 0:
            try:
                pwd.getpwnam(self.runner_user)
            except KeyError:
                return self.finish("error", f"runner account {self.runner_user} missing "
                                   "(deploy.sh munin-code creates it); refusing to run the model as root", 1,
                                   "runner account missing, see the gate log")
        if subprocess.run([sys.executable, "-c", "import pytest"],
                          capture_output=True).returncode != 0:
            return self.finish("error", f"pytest missing for {sys.executable}", 1,
                               "pytest missing in the gate's python")

        # 1. Release
        try:
            releases = http_json(f"https://api.github.com/repos/{REPO}/releases?per_page=30",
                                 headers=github_headers())
        except (OSError, ValueError) as e:
            return self.finish("error", f"GitHub releases: {type(e).__name__}: {e}"[:300], 1,
                               "cannot list upstream releases")
        release = pick_release(releases, args.tag)
        if release is None:
            what = args.tag or "a complete release"
            return self.finish("skipped" if not args.tag else "error",
                               f"no {what} with all builds and {SUMS}", 0 if not args.tag else 1)
        tag = release["tag"]
        self.entry["tag"] = tag
        self.say(f"release: {tag}")

        approved = read_json(self.approved_path)
        ok, why = decide(tag, approved, read_log(self.log_path), self.started, args.force)
        if not ok:
            return self.finish("skipped", why, 0)

        # 2. Only against vLLM
        try:
            facts = http_json(self.system_url, timeout=10)
        except (OSError, ValueError) as e:
            return self.finish("skipped", f"/api/system unreachable: {type(e).__name__}", 0)
        ok, why = serving_check(facts, self.started)
        if not ok:
            return self.finish("skipped", why, 0)

        work = Path(tempfile.mkdtemp(prefix="munin-code-gate-"))
        try:
            return self._test(release, facts, key, work)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def still_on_vllm(self, facts: dict, results: list) -> tuple[bool, str]:
        """Re-check serving after the suite and the model that answered."""
        try:
            after = http_json(self.system_url, timeout=10)
        except (OSError, ValueError) as e:
            return False, f"/api/system unreachable after the suite: {type(e).__name__}"
        ok, why = serving_check(after, now_utc())
        if not ok:
            return False, f"after the suite: {why}"
        expected = expected_model(facts)
        if expected_model(after) != expected:
            return False, f"served model changed to {expected_model(after)}"
        return answered_by_check(expected, results)

    def _test(self, release: dict, facts: dict, key: str, work: Path) -> int:
        args, tag = self.args, release["tag"]
        os.chmod(work, 0o755)
        t0 = time.monotonic()
        # 3. Download and verify
        try:
            sums = parse_sums(http_get(release["sums_url"], timeout=60).decode())
        except (OSError, UnicodeDecodeError) as e:
            return self.finish("error", f"{SUMS}: {type(e).__name__}", 1, f"{tag}: cannot fetch {SUMS}")
        files = {}
        if args.qwen_dir:
            qwen_root = Path(args.qwen_dir).resolve()
            self.say(f"using the build in {qwen_root} (no download; nothing can be approved)")
            shas = {p: sums.get(a["name"]) for p, a in release["assets"].items()}
        else:
            try:
                for plat, a in release["assets"].items():
                    self.say(f"download: {a['name']}")
                    files[plat] = work / a["name"]
                    download(a["url"], files[plat])
            except (OSError, ValueError) as e:
                return self.finish("error", f"download: {type(e).__name__}: {e}"[:300], 1,
                                   f"{tag}: download failed")
            try:
                shas = verify_assets(release, sums, files)
            except ChecksumError as e:
                return self.finish("failed", f"checksum: {e}", 1, f"{tag}: CHECKSUM MISMATCH: {e}")
            self.say("sha256: all builds match " + SUMS)
            try:
                qwen_root = extract(files[host_platform()], work / "x")
            except (OSError, RuntimeError, tarfile.TarError) as e:
                return self.finish("failed", f"extract: {e}"[:300], 1, f"{tag}: build does not extract")
            open_readable(qwen_root)
        self.entry["download_s"] = round(time.monotonic() - t0, 1)

        # 4. Settings and suite
        settings, source = load_settings(self.base, facts)
        self.entry["settings"] = source
        self.say(f"settings: {source}")
        home = work / "home"
        home.mkdir()
        (home / "settings.json").write_text(json.dumps(settings, indent=2))
        runner = suite.Runner(qwen_bin=qwen_root / "bin" / "qwen", qwen_home=home,
                              api_key=key, python=sys.executable,
                              user=self.runner_user if os.geteuid() == 0 else None)
        runner.give(home)
        only = set(args.only.split(",")) if args.only else None
        results = suite.run_suite(runner, tag, only=only, log=self.say)
        self.entry["tests"] = [r.as_dict() for r in results]
        passed = sum(1 for r in results if r.passed)
        self.entry["suite"] = {"passed": passed, "total": len(results)}

        # 5. Still on vLLM? Neither a pass nor a fail counts otherwise.
        ok, why = self.still_on_vllm(facts, results)
        if not ok:
            return self.finish("skipped", f"not tested on vLLM: {why}", 0)

        if results and passed == len(results) and not only:
            if args.dry_run or args.qwen_dir:
                return self.finish("approved", f"suite {passed}/{len(results)} "
                                   "(dry run or local build: approved.json not written)", 0)
            write_json_atomic(self.approved_path, approved_doc(release, shas, results, now_utc()))
            return self.finish("approved", f"suite {passed}/{len(results)}", 0)
        if only:
            return self.finish("partial", f"--only run, {passed}/{len(results)} passed",
                               0 if passed == len(results) else 1)
        failed = ", ".join(r.name for r in results if not r.passed)
        prev = (read_json(self.approved_path) or {}).get("tag", "none")
        return self.finish("failed", f"suite {passed}/{len(results)}, failed: {failed}", 1,
                           f"{tag} FAILED the suite ({failed}); keeping {prev}. "
                           f"See {self.log_path}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Munin Code version gate")
    ap.add_argument("--dry-run", action="store_true", help="no state writes, no alerts")
    ap.add_argument("--force", action="store_true", help="test even if approved or failed")
    ap.add_argument("--tag", help="test this release tag (vX.Y.Z)")
    ap.add_argument("--state-dir", help="override MUNIN_CODE_STATE_DIR")
    ap.add_argument("--qwen-dir", help="use this extracted qwen-code dir (needs --dry-run)")
    ap.add_argument("--only", help="comma list of suite cases (needs --dry-run)")
    args = ap.parse_args(argv)
    if (args.qwen_dir or args.only) and not args.dry_run:
        ap.error("--qwen-dir and --only need --dry-run")
    gate = Gate(args)
    if args.dry_run:
        return gate.run()
    gate.state.mkdir(parents=True, exist_ok=True)
    with open(gate.state / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another gate run holds the lock")
            return 0
        return gate.run()


if __name__ == "__main__":
    sys.exit(main())
