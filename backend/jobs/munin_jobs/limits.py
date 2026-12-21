"""Per-user limits and the checks of section 2.4. The ceiling for all Munin
jobs together is not checked here: it decides dispatch (poller.py)."""
from __future__ import annotations

import sqlite3
from dataclasses import asdict, replace
from typing import Any, Optional

from .config import OVERRIDABLE, JobsConfig, Limits
from .db import Store
from .errors import JobError
from .models import JobLimits


def override_bounds(cfg: JobsConfig) -> dict[str, tuple[int, int]]:
    """What an admin override may be: never above the ceiling."""
    c = cfg.ceiling
    return {
        "max_active": (0, 8),
        "max_gpu_jobs": (0, min(1, c.gpus)),
        "max_cpus": (1, c.cpus),
        "max_mem_gb": (1, c.mem_gb),
        "max_time_min": (1, 240),
    }


def effective(store: Store, cfg: JobsConfig, user_key: str, c: Optional[sqlite3.Connection] = None) -> Limits:
    row = store.user_settings(user_key, c)
    lim = cfg.limits
    if row:
        lim = replace(lim, **{k: row[k] for k in OVERRIDABLE if row.get(k) is not None})
    return lim


def to_model(lim: Limits) -> JobLimits:
    return JobLimits(**asdict(lim))


def paused(store: Store, user_key: str, c: Optional[sqlite3.Connection] = None) -> bool:
    row = store.user_settings(user_key, c)
    return bool(row and row["paused"])


def check_open(store: Store, user_key: str, c: Optional[sqlite3.Connection] = None) -> None:
    """Checks 1 and 2: the user is not paused, Munin jobs are accepting."""
    if paused(store, user_key, c):
        raise JobError(403, "jobs_paused", "An admin has paused your jobs for now. Ask them if you need to run something.")
    if not store.accepting():
        notice = store.notice()
        raise JobError(503, "jobs_closed", notice or "Munin jobs are closed for now. Try again later.")


def check_resources(cfg: JobsConfig, lim: Limits, res: dict[str, int], image: dict[str, Any]) -> None:
    """Checks 3 and 4."""
    caps = (("cpus", lim.max_cpus, "CPUs"), ("mem_gb", lim.max_mem_gb, "GiB of memory"),
            ("time_min", lim.max_time_min, "minutes"), ("gpus", min(1, lim.max_gpu_jobs), "GPUs"))
    for field, cap, words in caps:
        if res[field] > cap:
            raise JobError(400, "resources_exceed_limit", f"You can ask for at most {cap} {words} per job.",
                           field=field, limit=cap)
    if res["gpus"] and not image.get("gpu"):
        raise JobError(400, "image_no_gpu", f"The {image.get('label') or image.get('id')} image has no GPU support. "
                                            "Pick a GPU image or ask for no GPU.")


def counts(store: Store, user_key: str, c: Optional[sqlite3.Connection] = None) -> dict[str, int]:
    r = store.query(
        "SELECT SUM(state IN ('queued','running')) AS active, "
        "SUM(state IN ('queued','running') AND gpus > 0) AS gpu_active, "
        "SUM(state = 'draft') AS drafts FROM jobs WHERE user_key=?", (user_key,), c)[0]
    return {k: int(r[k] or 0) for k in ("active", "gpu_active", "drafts")}


def check_submit_counts(store: Store, lim: Limits, user_key: str, gpus: int, c: sqlite3.Connection) -> None:
    """Checks 6 and 7, inside the submit transaction."""
    n = counts(store, user_key, c)
    if n["active"] + 1 > lim.max_active:
        raise JobError(409, "limit_active",
                       f"You already have {n['active']} job{'s' if n['active'] != 1 else ''} queued or running "
                       f"(the limit is {lim.max_active}). Wait for one to end or cancel one.",
                       limit=lim.max_active)
    if gpus and n["gpu_active"] + 1 > lim.max_gpu_jobs:
        raise JobError(409, "limit_gpu",
                       f"You can have {lim.max_gpu_jobs} GPU job{'s' if lim.max_gpu_jobs != 1 else ''} queued or "
                       "running at a time. Wait for it to end or cancel it.", limit=lim.max_gpu_jobs)


def check_drafts(store: Store, lim: Limits, user_key: str, c: sqlite3.Connection) -> None:
    """Check 8, inside the create transaction."""
    if counts(store, user_key, c)["drafts"] + 1 > lim.max_drafts:
        raise JobError(409, "limit_drafts",
                       f"You already have {lim.max_drafts} unsubmitted jobs. Submit or delete one first.",
                       limit=lim.max_drafts)
