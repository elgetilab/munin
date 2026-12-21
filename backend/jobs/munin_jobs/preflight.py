"""Startup checks for the real SLURM backend. The broker refuses to start
(exit 2, no restart) unless the checks below pass. A job node that cannot
be reached at all (ssh fails or times out) is not a refusal: the broker
exits 75 and systemd starts it again (PreflightUnreachable). The checks:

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
  partition and under the QOS ceiling (SudoSlurm checks this again before
  every sbatch, cached, since it can be switched off while the broker
  runs: see SudoSlurm.ensure_enforced);
- the pool users resolve here with the expected uids (sbatch and scancel
  run as them on this host).

Each check except the pool users can be turned into a logged warning by
the config, for an admin-only trial only."""
from __future__ import annotations

import hashlib
import logging
import pwd
from pathlib import Path
from typing import Callable, Optional

from .config import JobsConfig
from .jobdir import JobDirs, JobNodeUnreachable
from .slurm import ENFORCE_NEEDED, CommandRunner, enforce_problem, enforce_values  # noqa: F401  (re-exported)

log = logging.getLogger("munin-jobs")

SLEIPNIR_FIX = ("on sleipnir: git pull the munin checkout named by MUNIN_JOBDIR_SRC in cluster.env "
                "(the same commit as this broker), then sudo ./deploy.sh munin-jobs-node in the Hugin repo")


class PreflightError(RuntimeError):
    """A check refused: restarting will not fix it (exit 2)."""


class PreflightUnreachable(PreflightError):
    """The job node did not answer: worth another try (exit 75)."""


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


async def preflight(cfg: JobsConfig, jobdirs: JobDirs, runner: CommandRunner,
                    lookup_user: Callable[[str], object] = pwd.getpwnam) -> dict[str, str]:
    if cfg.jobdir_transport == "ssh" and not Path(cfg.jobdir_ssh_key).is_file():
        raise PreflightError(f"no ssh key {cfg.jobdir_ssh_key} for munin-jobdir on {cfg.node}: "
                             "run sudo ./deploy.sh jobs on hugin and put the printed MUNIN_JOBS_BROKER_PUBKEY "
                             "line in sleipnir's cluster.env (Hugin deploy.sh munin-jobs-node)")
    try:
        info = await jobdirs.whereami()
    except JobNodeUnreachable as e:
        raise PreflightUnreachable(f"munin-jobdir whereami failed: {e} (is {cfg.node} up? if it is: "
                                   f"{SLEIPNIR_FIX})") from e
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

    try:
        r = await runner.run([cfg.scontrol, "show", "config"], 30)
    except OSError as e:  # scontrol missing or not executable
        raise PreflightError(f"cannot run {cfg.scontrol} show config: {e} (scontrol: in munin-jobs.yml, "
                             "or install the SLURM client on this host)") from e
    problem = enforce_problem(r)
    _gate(problem is None, cfg.require_enforce, problem or "", "MUNIN_JOBS_REQUIRE_ENFORCE")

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
