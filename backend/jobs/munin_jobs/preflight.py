"""Startup checks for the real SLURM backend: the root helper must run on
the node that runs the jobs (its process kill and /tmp checks mean nothing
anywhere else), and the job directories must be under a project quota (the
only thing that stops a running job from filling /srv/munin-jobs for
everyone). The broker refuses to start otherwise, unless the config turns a
check off explicitly."""
from __future__ import annotations

import logging

from .config import JobsConfig
from .jobdir import JobDirs

log = logging.getLogger("munin-jobs")


class PreflightError(RuntimeError):
    pass


async def preflight(cfg: JobsConfig, jobdirs: JobDirs) -> dict[str, str]:
    try:
        info = await jobdirs.whereami()
    except Exception as e:  # noqa: BLE001
        raise PreflightError(f"munin-jobdir whereami failed: {e}") from e
    node, quota = info.get("node", ""), info.get("quota", "none")
    if node.split(".")[0] != cfg.node.split(".")[0]:
        msg = (f"munin-jobdir runs on {node or 'an unknown host'}, not on the job node {cfg.node}: "
               "its process and file checks would look at the wrong machine")
        if cfg.require_job_node:
            raise PreflightError(msg + " (set MUNIN_JOBS_REQUIRE_JOB_NODE=0 only for an admin-only trial)")
        log.warning("UNSAFE: %s", msg)
    if quota in ("", "none"):
        msg = f"no project quota on {cfg.root}: a running job could fill it for everyone"
        if cfg.require_quota:
            raise PreflightError(msg + " (set MUNIN_JOBS_REQUIRE_QUOTA=0 only for an admin-only trial)")
        log.warning("UNSAFE: %s", msg)
    return info
