"""``python -m munin_jobs serve [--fake] [--socket P] [--root D] [--db F] [--config Y]``"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
from pathlib import Path


# The unit's RestartPreventExitStatus=2 keeps a refused broker down; any
# other failure (75, EX_TEMPFAIL: the job node did not answer) is retried.
EXIT_REFUSED = 2
EXIT_RETRY = 75


def build(args: argparse.Namespace):
    from . import config as config_mod
    from .app import create_app
    from .clock import RealClock
    from .fake_slurm import FakeSlurm
    from .jobdir import LocalJobDirs, make_jobdirs
    from .mail import RecordingMailer, SmtpMailer
    from .slurm import SubprocessRunner, SudoSlurm

    cfg = config_mod.load(args.config, socket=args.socket, root=args.root, db=args.db,
                          backend="fake" if args.fake else None)
    clock = RealClock()
    if cfg.backend == "fake":
        jobdirs = LocalJobDirs(cfg.root)
        backend = FakeSlurm(clock, jobdirs, start_after_s=cfg.fake_start_s, run_s=cfg.fake_run_s,
                            ceiling=cfg.ceiling)
        mailer = RecordingMailer()
    else:
        runner = SubprocessRunner()
        # ssh: munin-jobdir on sleipnir through the forced-command key;
        # sudo: on this host (single-host admin trial).
        jobdirs = make_jobdirs(cfg, runner)
        backend = SudoSlurm.from_config(cfg, runner)
        mailer = SmtpMailer(cfg)
        import asyncio

        from .preflight import preflight
        asyncio.run(preflight(cfg, jobdirs, runner))
    return cfg, create_app(cfg, backend, jobdirs, mailer, clock, run_poller=True)


def bind_socket(path: str) -> socket.socket:
    """Bind the unix socket ourselves so it is 0660 from the start (uvicorn's
    own ``uds`` would chmod it 0666)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists() or p.is_symlink():
        p.unlink()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o117)
    try:
        s.bind(str(p))
    finally:
        os.umask(old)
    os.chmod(p, 0o660)
    s.listen(128)
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="munin_jobs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("serve", help="run the broker on its unix socket")
    sp.add_argument("--fake", action="store_true", help="FakeSlurm, local directories, mail logged not sent")
    sp.add_argument("--socket")
    sp.add_argument("--root")
    sp.add_argument("--db")
    sp.add_argument("--config")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    import uvicorn

    from .preflight import PreflightError, PreflightUnreachable
    try:
        cfg, app = build(args)
    except PreflightUnreachable as e:
        # Not a refusal: systemd (Restart=on-failure) starts the broker again.
        logging.getLogger("munin-jobs").error("cannot start yet, will retry: %s", e)
        return EXIT_RETRY
    except PreflightError as e:
        logging.getLogger("munin-jobs").error("refusing to start: %s", e)
        return EXIT_REFUSED
    sock = bind_socket(cfg.socket)
    logging.getLogger("munin-jobs").info("munin-jobs %s backend on %s", cfg.backend, cfg.socket)
    server = uvicorn.Server(uvicorn.Config(app, log_level="info", access_log=False))
    server.run(sockets=[sock])
    return 0


if __name__ == "__main__":
    sys.exit(main())
