"""Broker configuration: defaults from docs/MUNIN-JOBS-INTERFACES.md section 0,
overridden by the YAML file (MUNIN_JOBS_CONFIG), then by the environment, then
by command line flags (__main__)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields, replace
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

import yaml

GIB = 1024 ** 3


@dataclass(frozen=True)
class Limits:
    """Per-user defaults. An admin override replaces any of the first five."""
    max_active: int = 2
    max_gpu_jobs: int = 1
    max_cpus: int = 8
    max_mem_gb: int = 32
    max_time_min: int = 240
    max_input_bytes: int = 2 * GIB
    max_output_bytes: int = 10 * GIB
    max_files: int = 1000
    max_drafts: int = 3
    retention_days: int = 3
    # What a user's jobs keep on disk together (ended jobs' inputs and
    # results, active jobs' inputs), checked at submit.
    max_retained_bytes: int = 30 * GIB


OVERRIDABLE = ("max_active", "max_gpu_jobs", "max_cpus", "max_mem_gb", "max_time_min")


@dataclass(frozen=True)
class Ceiling:
    """All Munin jobs together (the SLURM QOS GrpTRES, which the broker also
    respects when it dispatches)."""
    cpus: int = 8
    mem_gb: int = 48
    gpus: int = 1


@dataclass(frozen=True)
class Drain:
    """sleipnir's weekly maintenance drain (Monday 04:00 Europe/Berlin, ~2 h)."""
    weekday: int = 0              # Monday = 0
    at: str = "04:00"
    duration_min: int = 120
    tz: str = "Europe/Berlin"
    enabled: bool = True

    def window(self, now: datetime) -> Optional[tuple[datetime, datetime]]:
        """(start, end) of the drain that is running now or comes next, in
        the timezone of ``now``; None when the drain is disabled."""
        if not self.enabled:
            return None
        zone = ZoneInfo(self.tz)
        local = now.astimezone(zone)
        hh, mm = (int(x) for x in self.at.split(":"))
        for k in range(-1, 9):
            day = local.date() + timedelta(days=k)
            if day.weekday() != self.weekday:
                continue
            start = datetime.combine(day, time(hh, mm), tzinfo=zone)
            end = start + timedelta(minutes=self.duration_min)
            if end > now:
                return start.astimezone(now.tzinfo), end.astimezone(now.tzinfo)
        return None  # unreachable with a weekday in 0..6

    def crosses(self, now: datetime, time_min: int) -> bool:
        """True when a job starting now with this time limit would still be
        running when the drain starts (or the drain is on now)."""
        w = self.window(now)
        if w is None:
            return False
        start, end = w
        return now < end and now + timedelta(minutes=time_min) > start


def default_images() -> list[dict[str, Any]]:
    base = ["python 3.12", "numpy", "scipy", "pandas", "scikit-learn", "matplotlib", "h5py",
            "numba", "papermill"]
    return [
        {"id": "sci-python", "label": "Scientific Python",
         "description": "Python 3.12 with the usual scientific stack.",
         "packages": base, "gpu": False},
        {"id": "pytorch-cuda", "label": "PyTorch with CUDA",
         "description": "The scientific stack plus PyTorch with CUDA for the GPU.",
         "packages": base + ["pytorch (CUDA)"], "gpu": True},
    ]


@dataclass(frozen=True)
class JobsConfig:
    socket: str = "/opt/munin/run/jobs/broker.sock"
    db: str = "/opt/munin/data/jobs/jobs.db"
    root: str = "/srv/munin-jobs"
    backend: str = "slurm"                 # "slurm" | "fake"
    sacct: bool = True
    chat_url: str = ""
    # Mail (JOBS_SMTP_* falling back to SMTP_*). Unset host: no mail, logged.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_sender: str = ""
    # Fake backend timings.
    fake_start_s: int = 5
    fake_run_s: int = 20

    limits: Limits = field(default_factory=Limits)
    ceiling: Ceiling = field(default_factory=Ceiling)
    drain: Drain = field(default_factory=Drain)
    default_resources: dict[str, int] = field(
        default_factory=lambda: {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60})
    draft_ttl_hours: int = 24
    # An ended job keeps at most this much of its log (the tail).
    log_keep_bytes: int = 100 * 1024 * 1024
    poll_seconds: int = 15
    images: list[dict[str, Any]] = field(default_factory=default_images)
    images_dir: str = ""                   # empty: <root>/images
    # Pool: munin-job-001 .. munin-job-032, UIDs 61001-61032.
    pool_prefix: str = "munin-job-"
    pool_size: int = 32
    pool_uid_base: int = 61001
    # SLURM.
    partition: str = "munin-jobs"
    account: str = "munin-jobs"
    node: str = "sleipnir"
    gres_gpu: str = "gpu:batch:1"
    sbatch: str = "/usr/bin/sbatch"
    scancel: str = "/usr/bin/scancel"
    squeue: str = "/usr/bin/squeue"
    sacct_bin: str = "/usr/bin/sacct"
    scontrol: str = "/usr/bin/scontrol"
    jobdir_helper: str = "/usr/local/sbin/munin-jobdir"   # sudo transport only
    # How the broker reaches munin-jobdir (Hugin docs/MUNIN-JOBS-BUILD.md 1):
    # "ssh" (the cluster: the helper runs on sleipnir behind a forced-command
    # root key) or "sudo" (the helper on this host; a single-host admin trial).
    jobdir_transport: str = "ssh"
    jobdir_ssh_target: str = "root@10.77.77.2"
    jobdir_ssh_key: str = "/opt/munin/data/jobs/ssh/id_munin_jobdir"
    jobdir_ssh_known_hosts: str = "/opt/munin/data/jobs/ssh/known_hosts"
    jobdir_ssh_control_dir: str = "/opt/munin/data/jobs/ssh"
    jobdir_ssh_parallel: int = 4           # ssh calls in flight at once
    # The copy of munin-jobdir deploy.sh jobs installs next to the broker; the
    # preflight compares its sha256 with the helper= line of `whereami`.
    jobdir_helper_copy: str = "/opt/munin/services/jobs/munin-jobdir"
    # Startup checks for the real backend (munin_jobs/preflight.py). The
    # helper's process and /tmp checks only mean something on the job node,
    # and only a project quota stops a running job from filling the disk.
    # Turn off (MUNIN_JOBS_REQUIRE_JOB_NODE=0, MUNIN_JOBS_REQUIRE_QUOTA=0)
    # only for an admin-only trial.
    require_job_node: bool = True
    require_quota: bool = True
    # The helper on the job node must be the one this broker was deployed
    # with (MUNIN_JOBS_REQUIRE_HELPER_MATCH=0), and SLURM must enforce
    # associations, limits and QOS (MUNIN_JOBS_REQUIRE_ENFORCE=0): the sbatch
    # sudo rule and the ceiling rely on it. Off only for an admin-only trial.
    require_helper_match: bool = True
    require_enforce: bool = True
    # The real backend repeats the enforcement check before each sbatch; a
    # pass is trusted this many seconds (a failure only briefly), so a
    # rollback of the enforcement stops new submits within this time.
    enforce_check_s: int = 120

    # ── Derived ──────────────────────────────────────────────────────────

    def pool(self) -> list[tuple[str, int]]:
        return [(f"{self.pool_prefix}{i + 1:03d}", self.pool_uid_base + i) for i in range(self.pool_size)]

    def image(self, image_id: str) -> Optional[dict[str, Any]]:
        return next((i for i in self.images if i.get("id") == image_id), None)

    def images_path(self) -> str:
        return self.images_dir or str(Path(self.root) / "images")

    def job_url(self, job_id: str) -> str:
        return f"{self.chat_url.rstrip('/')}/compute/{job_id}"


def _bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _merge_dataclass(cls, base, data: Mapping[str, Any]):
    names = {f.name for f in fields(cls)}
    unknown = set(data) - names
    if unknown:
        raise ValueError(f"unknown {cls.__name__} keys: {sorted(unknown)}")
    return replace(base, **dict(data))


def load(path: Optional[str] = None, env: Optional[Mapping[str, str]] = None, **overrides: Any) -> JobsConfig:
    """Defaults, then the YAML file, then the environment, then ``overrides``
    (command line flags). A missing YAML file is fine (defaults)."""
    env = os.environ if env is None else env
    cfg = JobsConfig()
    path = path or env.get("MUNIN_JOBS_CONFIG") or "/opt/munin/config/munin-jobs.yml"
    p = Path(path)
    if p.is_file():
        data = yaml.safe_load(p.read_text()) or {}
        if not isinstance(data, dict):
            raise ValueError(f"{path}: expected a mapping")
        data = dict(data)
        nested: dict[str, Any] = {}
        for key, cls in (("limits", Limits), ("ceiling", Ceiling), ("drain", Drain)):
            if key in data:
                nested[key] = _merge_dataclass(cls, getattr(cfg, key), data.pop(key) or {})
        if "defaults" in data:
            nested["default_resources"] = {**cfg.default_resources, **(data.pop("defaults") or {})}
        if "pool" in data:
            pool = data.pop("pool") or {}
            nested.update({k2: pool[k1] for k1, k2 in
                           (("prefix", "pool_prefix"), ("size", "pool_size"), ("uid_base", "pool_uid_base"))
                           if k1 in pool})
        cfg = _merge_dataclass(JobsConfig, cfg, {**data, **nested})

    def e(name: str, fallback: str = "") -> str:
        return env.get(name) or (env.get(fallback) if fallback else "") or ""

    upd: dict[str, Any] = {}
    for var, attr in (("MUNIN_JOBS_SOCKET", "socket"), ("MUNIN_JOBS_DB", "db"),
                      ("MUNIN_JOBS_ROOT", "root"), ("MUNIN_JOBS_BACKEND", "backend"),
                      ("MUNIN_JOBS_JOBDIR_TRANSPORT", "jobdir_transport"),
                      ("MUNIN_JOBS_SSH_TARGET", "jobdir_ssh_target"), ("MUNIN_JOBS_SSH_KEY", "jobdir_ssh_key"),
                      ("MUNIN_JOBS_SSH_KNOWN_HOSTS", "jobdir_ssh_known_hosts")):
        if env.get(var):
            upd[attr] = env[var]
    for var, attr in (("MUNIN_JOBS_SACCT", "sacct"), ("MUNIN_JOBS_REQUIRE_JOB_NODE", "require_job_node"),
                      ("MUNIN_JOBS_REQUIRE_QUOTA", "require_quota"),
                      ("MUNIN_JOBS_REQUIRE_HELPER_MATCH", "require_helper_match"),
                      ("MUNIN_JOBS_REQUIRE_ENFORCE", "require_enforce")):
        if env.get(var):
            upd[attr] = _bool(env[var])
    if env.get("MUNIN_JOBS_CHAT_URL"):
        upd["chat_url"] = env["MUNIN_JOBS_CHAT_URL"]
    elif not cfg.chat_url and env.get("MUNIN_DOMAIN"):
        upd["chat_url"] = f"https://chat.{env['MUNIN_DOMAIN']}"
    for var, attr in (("MUNIN_JOBS_FAKE_START_S", "fake_start_s"), ("MUNIN_JOBS_FAKE_RUN_S", "fake_run_s")):
        if env.get(var):
            upd[attr] = int(env[var])
    for suffix, attr in (("HOST", "smtp_host"), ("USERNAME", "smtp_username"),
                         ("PASSWORD", "smtp_password"), ("SENDER", "smtp_sender")):
        v = e(f"JOBS_SMTP_{suffix}", f"SMTP_{suffix}")
        if v:
            upd[attr] = v
    port = e("JOBS_SMTP_PORT", "SMTP_PORT")
    if port:
        upd["smtp_port"] = int(port)
    cfg = replace(cfg, **upd)
    overrides = {k: v for k, v in overrides.items() if v is not None}
    if overrides:
        cfg = replace(cfg, **overrides)
    if cfg.backend not in ("slurm", "fake"):
        raise ValueError(f"MUNIN_JOBS_BACKEND must be slurm or fake, not {cfg.backend!r}")
    if cfg.jobdir_transport not in ("ssh", "sudo"):
        raise ValueError(f"MUNIN_JOBS_JOBDIR_TRANSPORT must be ssh or sudo, not {cfg.jobdir_transport!r}")
    return cfg
