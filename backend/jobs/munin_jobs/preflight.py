"""Startup checks for the real SLURM backend. The broker refuses to start
(exit 2, no restart) unless:

- the root helper runs on the node that runs the jobs (its process kill and
  /tmp checks mean nothing anywhere else);
- the job directories are under a project quota (the only thing that stops
  a running job from filling /srv/munin-jobs for everyone);
- the helper on the job node is the one this broker was deployed with
  (``helper=`` from ``whereami`` against the sha256 of the reference copy
  deploy.sh jobs installs): on the cluster the helper is installed on
  sleipnir by the Hugin repo's deploy, from a munin checkout there, so the
  two sides can drift;
- SLURM enforces associations, limits and QOS: the sbatch sudo rule lets a
  repeated --partition/--account through, and only enforcement (with
  DenyAccounts on people's partitions) keeps pool users in the munin-jobs
  partition and under the QOS ceiling;
- the pool users resolve here with the expected uids (sbatch and scancel
  run as them on this host).

Each check except the pool users can be turned into a logged warning by
the config, for an admin-only trial only."""
from __future__ import annotations

import hashlib
import logging
import pwd
import re
from pathlib import Path
from typing import Callable, Optional

from .config import JobsConfig
from .jobdir import JobDirs
from .slurm import CommandRunner

log = logging.getLogger("munin-jobs")

ENFORCE_NEEDED = ("associations", "limits", "qos")
SLEIPNIR_FIX = ("on sleipnir: git pull the munin checkout named by MUNIN_JOBDIR_SRC in cluster.env "
                "(the same commit as this broker), then sudo ./deploy.sh munin-jobs-node in the Hugin repo")


class PreflightError(RuntimeError):
    pass


def _gate(ok: bool, required: bool, msg: str, flag: str) -> None:
    if ok:
        return
    if required:
        raise PreflightError(f"{msg} (set {flag}=0 only for an admin-only trial)")
    log.warning("UNSAFE: %s", msg)


def file_sha256(path: str) -> Optional[str]:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def enforce_values(scontrol_config: str) -> set[str]:
    """The AccountingStorageEnforce values in ``scontrol show config``."""
    m = re.search(r"^AccountingStorageEnforce\s*=\s*(\S*)", scontrol_config, re.M)
    if not m:
        return set()
    return {v.strip().lower() for v in m.group(1).split(",") if v.strip()}


async def preflight(cfg: JobsConfig, jobdirs: JobDirs, runner: CommandRunner,
                    lookup_user: Callable[[str], object] = pwd.getpwnam) -> dict[str, str]:
    if cfg.jobdir_transport == "ssh" and not Path(cfg.jobdir_ssh_key).is_file():
        raise PreflightError(f"no ssh key {cfg.jobdir_ssh_key} for munin-jobdir on {cfg.node}: "
                             "run sudo ./deploy.sh jobs on hugin and put the printed MUNIN_JOBS_BROKER_PUBKEY "
                             "line in sleipnir's cluster.env (Hugin deploy.sh munin-jobs-node)")
    try:
        info = await jobdirs.whereami()
    except Exception as e:  # noqa: BLE001
        hint = f" ({SLEIPNIR_FIX})" if cfg.jobdir_transport == "ssh" else ""
        raise PreflightError(f"munin-jobdir whereami failed: {e}{hint}") from e

    node, quota = info.get("node", ""), info.get("quota", "none")
    _gate(node.split(".")[0] == cfg.node.split(".")[0], cfg.require_job_node,
          f"munin-jobdir runs on {node or 'an unknown host'}, not on the job node {cfg.node}: "
          "its process and file checks would look at the wrong machine", "MUNIN_JOBS_REQUIRE_JOB_NODE")
    _gate(quota not in ("", "none"), cfg.require_quota,
          f"no project quota on {cfg.root}: a running job could fill it for everyone", "MUNIN_JOBS_REQUIRE_QUOTA")

    want = file_sha256(cfg.jobdir_helper_copy)
    have = info.get("helper", "")
    if want is None:
        msg = f"no reference copy of munin-jobdir at {cfg.jobdir_helper_copy} (run sudo ./deploy.sh jobs)"
    elif not have:
        msg = f"munin-jobdir on {node or cfg.node} prints no helper= line: it is older than this broker; {SLEIPNIR_FIX}"
    else:
        msg = (f"munin-jobdir on {node or cfg.node} (sha256 {have[:12]}) is not the one this broker was deployed "
               f"with ({want[:12]}); {SLEIPNIR_FIX}")
    _gate(want is not None and have == want, cfg.require_helper_match, msg, "MUNIN_JOBS_REQUIRE_HELPER_MATCH")

    r = await runner.run([cfg.scontrol, "show", "config"], 30)
    if r.returncode != 0:
        values: set[str] = set()
        msg = f"scontrol show config exited {r.returncode}: {r.err.strip()[:200]}; cannot see AccountingStorageEnforce"
    else:
        values = enforce_values(r.out)
        msg = (f"SLURM does not enforce {','.join(ENFORCE_NEEDED)} (AccountingStorageEnforce="
               f"{','.join(sorted(values)) or 'none'}): pool users would not be held to the munin-jobs "
               "partition and QOS (Hugin docs/MUNIN-JOBS-BUILD.md section 6, step 7)")
    # "safe" implies associations and limits but not qos, so it is not a shortcut.
    _gate(all(v in values for v in ENFORCE_NEEDED), cfg.require_enforce, msg, "MUNIN_JOBS_REQUIRE_ENFORCE")

    wrong = []
    for name, uid in cfg.pool():
        try:
            got = getattr(lookup_user(name), "pw_uid")
        except KeyError:
            wrong.append(f"{name} missing")
            continue
        if got != uid:
            wrong.append(f"{name} has uid {got}, not {uid}")
    if wrong:
        raise PreflightError("pool users on this host are not as expected (Hugin deploy.sh munin-jobs-node on hugin): "
                             + "; ".join(wrong[:5]) + (f" and {len(wrong) - 5} more" if len(wrong) > 5 else ""))
    return info
