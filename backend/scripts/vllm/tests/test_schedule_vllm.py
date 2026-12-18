"""
schedule-vllm.sh writes service-hours.env (read by retrieval /api/system) on
start, stop, enable-24x7, disable-24x7 and service-hours, from the cron lines.

squeue, scancel and sbatch are stubbed on PATH and every path points into a
temp dir, so nothing touches SLURM, cron or /opt.

Run:
    python backend/scripts/vllm/tests/test_schedule_vllm.py
    (or under pytest)
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "schedule-vllm.sh"

CRON = """SHELL=/bin/bash
# vLLM serving window
{start}0 6 * * * root /opt/hugin/scripts/llm/schedule-vllm.sh start >> /var/log/x.log 2>&1
{stop}0 2 * * * root /opt/hugin/scripts/llm/schedule-vllm.sh stop >> /var/log/x.log 2>&1
15 3 * * * root /opt/other/job.sh
"""


def make_env(tmp: Path, cron: str | None, job: str = "") -> dict:
    bin_ = tmp / "bin"
    bin_.mkdir()
    (bin_ / "squeue").write_text(f"#!/bin/bash\nprintf '%s' '{job}'\n")
    (bin_ / "scancel").write_text("#!/bin/bash\nexit 0\n")
    (bin_ / "sbatch").write_text("#!/bin/bash\necho 42\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    (tmp / "config").mkdir()
    if cron is not None:
        (tmp / "cron").write_text(cron)
    return {
        "PATH": f"{bin_}:/usr/bin:/bin",
        "VLLM_SCHEDULE_LOG_DIR": str(tmp / "log"),
        "VLLM_CRON_FILE": str(tmp / "cron"),
        "VLLM_PROFILE_FILE": str(tmp / "vllm_profile"),
        "MUNIN_SERVICE_HOURS_FILE": str(tmp / "config" / "service-hours.env"),
        "MUNIN_SERVICE_TZ": "Europe/Berlin",
    }


def run(env: dict, *args: str) -> dict[str, str]:
    subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=30)
    path = Path(env["MUNIN_SERVICE_HOURS_FILE"])
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                out[k] = v
    return out


def test_scheduled_window_from_cron():
    with tempfile.TemporaryDirectory() as d:
        env = make_env(Path(d), CRON.format(start="", stop=""))
        got = run(env, "service-hours")
        assert got == {"ALWAYS_ON": "0", "WINDOW_STOP": "02:00", "WINDOW_START": "06:00",
                       "TZ": "Europe/Berlin"}


def test_other_times_are_parsed():
    with tempfile.TemporaryDirectory() as d:
        cron = CRON.format(start="", stop="").replace("0 6 *", "30 7 *").replace("0 2 *", "5 1 *")
        env = make_env(Path(d), cron)
        got = run(env, "service-hours")
        assert (got["WINDOW_STOP"], got["WINDOW_START"]) == ("01:05", "07:30")


def test_enable_and_disable_24x7():
    with tempfile.TemporaryDirectory() as d:
        # A running job, so enable-24x7 does not go on to submit one.
        env = make_env(Path(d), CRON.format(start="", stop=""), job="123")
        assert run(env, "enable-24x7")["ALWAYS_ON"] == "1"
        assert "#0 2 * * *" in (Path(d) / "cron").read_text()
        assert run(env, "disable-24x7")["ALWAYS_ON"] == "0"
        assert "\n0 2 * * *" in (Path(d) / "cron").read_text()


def test_commented_cron_reads_as_always_on():
    with tempfile.TemporaryDirectory() as d:
        env = make_env(Path(d), CRON.format(start="#", stop="#"))
        got = run(env, "stop")
        assert got["ALWAYS_ON"] == "1" and got["WINDOW_STOP"] == "02:00"


def test_start_writes_the_file():
    with tempfile.TemporaryDirectory() as d:
        env = make_env(Path(d), CRON.format(start="", stop=""))
        assert run(env, "start")["ALWAYS_ON"] == "0"


def test_no_cron_file_is_unknown():
    with tempfile.TemporaryDirectory() as d:
        env = make_env(Path(d), None)
        assert run(env, "service-hours")["ALWAYS_ON"] == ""


def test_status_does_not_write():
    with tempfile.TemporaryDirectory() as d:
        env = make_env(Path(d), CRON.format(start="", stop=""))
        assert run(env, "status") == {}


def main() -> int:
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"[PASS] {name}")
            except AssertionError as exc:
                failures += 1
                print(f"[FAIL] {name}: {exc!r}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
