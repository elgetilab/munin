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
    (bin_ / "sbatch").write_text(f"#!/bin/bash\necho \"$*\" >> {tmp}/sbatch.txt\necho 42\n")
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
        "VLLM_CLUSTER_ENV": str(tmp / "cluster.env"),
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


def _start_with_scripts(env_text: str | None):
    # SCRIPT_DIR is fixed, so run a copy whose SCRIPT_DIR points at a temp dir.
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        env = make_env(tmp, CRON.format(start="", stop=""))
        if env_text is not None:
            (tmp / "cluster.env").write_text(env_text)
        sd = tmp / "llm"
        sd.mkdir()
        (sd / "start-vllm-service.sh").write_text("#!/bin/bash\n")
        copy = tmp / "schedule-vllm.sh"
        copy.write_text(SCRIPT.read_text().replace('SCRIPT_DIR="/opt/cluster/scripts/llm"', f'SCRIPT_DIR="{sd}"'))
        r = subprocess.run(["bash", str(copy), "start"], env=env, capture_output=True, text=True, timeout=30)
        log = (tmp / "log" / "vllm-schedule.log")
        return r, (tmp / "sbatch.txt").exists(), log.read_text() if log.exists() else ""


def test_start_refuses_a_cluster_env_that_does_not_parse():
    bad = "A=1\nJOBS_SMTP_SENDER=Munin <noreply@secret-value.example>\nB=2\n"
    r, submitted, log = _start_with_scripts(bad)
    assert r.returncode == 1, r.stdout
    assert not submitted
    assert "shell syntax error (line 2)" in log
    # Never a value from the file, not even a fragment bash quotes.
    assert "secret-value" not in log and "noreply" not in log and "secret-value" not in r.stdout


def test_start_submits_with_a_good_cluster_env():
    r, submitted, log = _start_with_scripts("A=1\nJOBS_SMTP_SENDER='Munin <noreply@x.example>'\n")
    assert r.returncode == 0 and submitted, log
    assert "vLLM service started (Job ID: 42)" in log


def test_start_without_cluster_env_still_submits():
    r, submitted, _ = _start_with_scripts(None)
    assert r.returncode == 0 and submitted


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
