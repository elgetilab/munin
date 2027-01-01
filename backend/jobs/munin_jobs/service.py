"""The broker core shared by the HTTP routes (app.py) and the poller
(poller.py): wire serialisation, capacity, queue positions, cancel and the
end-of-job handling (reclaim, size check, accounting, uid release, mail)."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import shutil
import stat
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from . import states
from .clock import Clock
from .config import JobsConfig
from .db import Conflict, Store
from .errors import not_found, wrong_state
from .jobdir import JobDirs, read_exit_code
from .mail import Mailer, end_mail, should_mail
from .models import ACTIVE_STATES, ENDED_STATES, JOB_ID_RE, AdminJob, Capacity, Job, iso
from .paths import open_dir
from .pool import Pool
from .slurm import SlurmBackend, SlurmStatus

log = logging.getLogger("munin-jobs")
_JOB_ID = re.compile(JOB_ID_RE)


def parse_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def cap_log(job_dir, keep: int) -> None:
    """Keep only the last ``keep`` bytes of out/log.txt (from a line start),
    behind a marker line. The directory must be the broker's (reclaimed)."""
    try:
        with open_dir(job_dir, ["out"]) as dfd:
            try:
                fd = os.open("log.txt", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dfd)
            except OSError:
                return
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_size <= keep:
                    return
                marker_max = len(f"[munin] log truncated: the first {st.st_size} bytes were dropped\n")
                start = st.st_size - max(0, keep - marker_max)
                head = os.pread(fd, 64 * 1024, start)
                nl = head.find(b"\n")
                if 0 <= nl < len(head) - 1:
                    start += nl + 1
                marker = f"[munin] log truncated: the first {start} bytes were dropped\n".encode()
                tmp = f".log-{secrets.token_hex(8)}"
                wfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
                try:
                    os.write(wfd, marker)
                    pos = start
                    while pos < st.st_size:
                        b = os.pread(fd, min(1024 * 1024, st.st_size - pos), pos)
                        if not b:
                            break
                        os.write(wfd, b)
                        pos += len(b)
                finally:
                    os.close(wfd)
                os.replace(tmp, "log.txt", src_dir_fd=dfd, dst_dir_fd=dfd)
            finally:
                os.close(fd)
    except Exception as e:  # noqa: BLE001  (never let the log stop a job from ending)
        log.warning("capping the log in %s failed: %s", job_dir, type(e).__name__)


class Broker:
    def __init__(self, cfg: JobsConfig, store: Store, backend: SlurmBackend, jobdirs: JobDirs,
                 mailer: Mailer, clock: Clock):
        self.cfg, self.store, self.backend, self.jobdirs = cfg, store, backend, jobdirs
        self.mailer, self.clock = mailer, clock
        self.pool = Pool(store, cfg, jobdirs, clock)

    def now(self) -> datetime:
        return self.clock.now()

    def now_iso(self) -> str:
        return iso(self.clock.now())  # type: ignore[return-value]

    # ── reading ─────────────────────────────────────────────────────────

    def queue_positions(self) -> dict[str, int]:
        rows = self.store.query("SELECT id FROM jobs WHERE state='queued' ORDER BY submit_seq, submitted_at, rowid")
        return {r["id"]: i + 1 for i, r in enumerate(rows)}

    def capacity(self) -> Capacity:
        held = self.store.query(
            "SELECT COALESCE(SUM(cpus),0) AS c, COALESCE(SUM(mem_gb),0) AS m, COALESCE(SUM(gpus),0) AS g "
            "FROM jobs WHERE state IN ('queued','running') AND slurm_job_id IS NOT NULL")[0]
        n = self.store.query("SELECT SUM(state='queued') AS q, SUM(state='running') AS r FROM jobs")[0]
        ce = self.cfg.ceiling
        return Capacity(cpus_total=ce.cpus, cpus_used=held["c"], mem_gb_total=ce.mem_gb, mem_gb_used=held["m"],
                        gpus_total=ce.gpus, gpus_used=held["g"], queued=n["q"] or 0, running=n["r"] or 0)

    def next_drain(self) -> Optional[str]:
        w = self.cfg.drain.window(self.now())
        return iso(w[0]) if w else None

    def job_model(self, row: dict[str, Any], positions: Optional[dict[str, int]] = None) -> Job:
        return Job(**self._job_fields(row, positions))

    def admin_job_model(self, row: dict[str, Any], positions: Optional[dict[str, int]] = None) -> AdminJob:
        return AdminJob(**self._job_fields(row, positions), user_key=row["user_key"], user_email=row["user_email"],
                        pool_user=row["pool_user"], slurm_job_id=row["slurm_job_id"],
                        cancelled_by_admin=row["cancelled_by_admin"])

    def _job_fields(self, row: dict[str, Any], positions: Optional[dict[str, int]]) -> dict[str, Any]:
        st = row["state"]
        if positions is None and st == "queued":
            positions = self.queue_positions()
        usage = None
        if row["elapsed_s"] is not None and row["cpu_seconds"] is not None:
            usage = {"elapsed_s": row["elapsed_s"], "cpu_seconds": row["cpu_seconds"],
                     "max_rss_mb": row["max_rss_mb"]}
        return dict(
            id=row["id"], name=row["name"], image=row["image"], entry=row["entry"], args=row["args"],
            resources={k: row[k] for k in ("cpus", "mem_gb", "gpus", "time_min")},
            notify=bool(row["notify"]), origin=row["origin"], conversation_id=row["conversation_id"],
            rerun_of=row["rerun_of"], state=st, reason=row["reason"],
            wait_reason=row["wait_reason"] if st == "queued" else None,
            queue_position=(positions or {}).get(row["id"]) if st == "queued" else None,
            cancel_requested=bool(row["cancel_requested_by"]) and st in ACTIVE_STATES,
            exit_code=row["exit_code"], input_bytes=row["input_bytes"] or 0, output_bytes=row["output_bytes"],
            usage=usage, created_at=row["created_at"], submitted_at=row["submitted_at"],
            started_at=row["started_at"], ended_at=row["ended_at"],
            expires_at=row["expires_at"] if st == "draft" or st in ENDED_STATES else None,
        )

    def user_job(self, user_key: str, job_id: str) -> dict[str, Any]:
        """A job of this user, else 404 (never 403: ids do not leak)."""
        row = self.store.get(job_id) if isinstance(job_id, str) and _JOB_ID.fullmatch(job_id) else None
        if row is None or row["user_key"] != user_key:
            raise not_found()
        return row

    # ── waiting ─────────────────────────────────────────────────────────

    def fits(self, job: dict[str, Any], used: Capacity | dict[str, int]) -> bool:
        u = used if isinstance(used, dict) else {"cpus": used.cpus_used, "mem_gb": used.mem_gb_used,
                                                   "gpus": used.gpus_used}
        ce = self.cfg.ceiling
        return (u["cpus"] + job["cpus"] <= ce.cpus and u["mem_gb"] + job["mem_gb"] <= ce.mem_gb
                and u["gpus"] + job["gpus"] <= ce.gpus)

    def wait_reason_now(self, job: dict[str, Any]) -> str:
        """Why a queued job without a SLURM id is still waiting, without
        leasing anything: the same order of checks as dispatch."""
        if not self.store.accepting():
            return "paused"
        if not self.fits(job, self.capacity()):
            return "capacity"
        if self.cfg.drain.crosses(self.now(), job["time_min"]):
            return "maintenance"
        if self.pool.status()["free"] == 0:
            return "pool"
        return "slurm"  # nothing holds it back: dispatch picks it up on the next tick

    # ── cancel ──────────────────────────────────────────────────────────

    async def cancel(self, job: dict[str, Any], by: str, admin_email: Optional[str] = None) -> dict[str, Any]:
        """User or admin cancel (section 2.6). A queued job nobody has picked
        up yet ends now; otherwise scancel goes out and the poll ends it."""
        st = job["state"]
        if st == "draft":
            raise wrong_state(st, "This job has not been submitted. Delete it instead.")
        if st not in ACTIVE_STATES:
            raise wrong_state(st, "This job has already ended.")
        now = self.now()
        with self.store.tx() as c:
            cur = self.store.get(job["id"], c)
            if cur is None or cur["state"] not in ACTIVE_STATES:
                raise wrong_state(cur["state"] if cur else st, "This job has already ended.")
            extra = {"cancelled_by_admin": admin_email} if by == "admin" else {}
            if cur["state"] == "queued" and cur["slurm_job_id"] is None and cur["pool_user"] is None:
                row = self._cancel_unsubmitted(c, cur, by, now, **extra)
                direct = True
            else:
                if cur["cancel_requested_by"] is None or by == "admin":
                    self.store.update(c, job["id"], cancel_requested_by=by, **extra)
                row = self.store.get(job["id"], c)
                direct = False
        if direct:
            self._mail_if_due(cur, row)
            return row
        if row["slurm_job_id"]:
            await self.backend.cancel(row["slurm_job_id"], row["pool_user"])
        # Without a SLURM id the dispatcher holds it: it cancels right after sbatch.
        return self.store.get(job["id"]) or row

    def _cancel_unsubmitted(self, c, cur: dict[str, Any], by: str, now: datetime, **extra: Any) -> dict[str, Any]:
        """End a queued job that has neither a SLURM id nor a uid as
        cancelled, inside the caller's transaction (the caller mails)."""
        return self.store.transition(
            c, cur["id"], "cancelled", now, expect={"queued"}, reason=by, cancel_requested_by=by,
            ended_at=iso(now), expires_at=iso(now + timedelta(days=self.cfg.limits.retention_days)),
            wait_reason=None, **extra,
            **({"notified_at": iso(now)} if should_mail(cur, "cancelled", by) else {}))

    def end_cancel_requested(self, job_id: str) -> Optional[dict[str, Any]]:
        """A queued job with a cancel request and neither a SLURM id nor a
        uid (the request came in while the poller or the dispatcher held it):
        nothing else would ever end it, so it ends now, exactly as a direct
        cancel would have. None when the row is not (or no longer) such a job."""
        now = self.now()
        with self.store.tx() as c:
            cur = self.store.get(job_id, c)
            if (cur is None or cur["state"] != "queued" or not cur["cancel_requested_by"]
                    or cur["slurm_job_id"] is not None or cur["pool_user"] is not None):
                return None
            row = self._cancel_unsubmitted(c, cur, cur["cancel_requested_by"], now)
        self._mail_if_due(cur, row)
        return row

    # ── end of a job ────────────────────────────────────────────────────

    async def finish(self, job: dict[str, Any], mapped: states.Mapped, status: Optional[SlurmStatus]) -> Optional[dict[str, Any]]:
        """Section 2.6 step 1 for one ended job. Returns the new row, or None
        when the job changed under us (another path ended it)."""
        jid = job["id"]
        if job["pool_user"]:
            # Kill the uid's leftovers first: a live process keeps its open
            # descriptors through the chown and could write on after the
            # size check, or race the special-file sweep.
            uid = self.pool.uid_of(job["pool_user"])
            ok, note = await self.jobdirs.kill_uid(uid) if uid is not None else (False, "unknown pool user")
            if not ok:
                log.warning("job %s ended but %s still has processes (%s); retrying next poll",
                            jid, job["pool_user"], note)
                return None
        await self.jobdirs.reclaim(jid)
        slurm_state = (status.state.split()[0].upper().rstrip("+") if status and status.state else "")
        if slurm_state == "GONE" and not self.cfg.sacct:
            code = await read_exit_code(self.jobdirs, jid)
            if code is None:
                mapped = states.Mapped("failed", "lost")
            elif code == 0:
                mapped = states.Mapped("done", exit_code=0)
            else:
                mapped = states.Mapped("failed", "exit_nonzero", exit_code=code)
        elif slurm_state in ("COMPLETED", "FAILED"):
            # The program's own status, as job.sh wrote it, wins over what
            # SLURM saw: squeue has no exit code at all, and a job.sh that
            # did not pass the status on would make every failure COMPLETED.
            code = await read_exit_code(self.jobdirs, jid)
            if code is not None and code != 0:
                mapped = states.Mapped("failed", "exit_nonzero", exit_code=code)
            elif code == 0 and slurm_state == "COMPLETED":
                mapped = states.Mapped("done", exit_code=0)
        await asyncio.to_thread(cap_log, self.jobdirs.path(jid), self.cfg.log_keep_bytes)
        out_bytes = await self.jobdirs.usage_bytes(jid, "work") + await self.jobdirs.usage_bytes(jid, "out")
        if out_bytes > self.cfg.limits.max_output_bytes:
            mapped = states.Mapped("failed", "output_too_large", exit_code=mapped.exit_code)
            self._empty_work(jid)
            # The log stays, but only its end: it counts against the limit too.
            await asyncio.to_thread(cap_log, self.jobdirs.path(jid),
                                    min(1024 * 1024, self.cfg.limits.max_output_bytes // 2))
            out_bytes = await self.jobdirs.usage_bytes(jid, "work") + await self.jobdirs.usage_bytes(jid, "out")
        acct = None
        if job["slurm_job_id"] and self.cfg.sacct:
            try:
                acct = await self.backend.accounting(job["slurm_job_id"])
            except Exception as e:  # noqa: BLE001
                log.warning("accounting for job %s failed: %s", jid, type(e).__name__)
        now = self.now()
        ended = (status.end if status and status.end else None) or now
        if ended > now:
            ended = now
        started = job["started_at"] or (iso(status.start) if status and status.start else None)
        fields: dict[str, Any] = dict(
            reason=mapped.reason, exit_code=mapped.exit_code, output_bytes=out_bytes, ended_at=iso(ended),
            started_at=started, wait_reason=None,
            expires_at=iso(ended + timedelta(days=self.cfg.limits.retention_days)))
        if acct is not None:
            fields.update(cpu_seconds=acct.cpu_seconds, max_rss_mb=acct.max_rss_mb, elapsed_s=acct.elapsed_s)
        try:
            with self.store.tx() as c:
                cur = self.store.get(jid, c)
                if cur is None or cur["state"] not in ACTIVE_STATES:
                    return None
                if should_mail(cur, mapped.state, mapped.reason):
                    fields["notified_at"] = iso(now)
                row = self.store.transition(c, jid, mapped.state, now, expect=ACTIVE_STATES, **fields)
        except Conflict:
            return None
        if row["pool_user"]:
            await self.pool.release(row["pool_user"])
        self._mail_if_due(cur, row)
        return row

    def _empty_work(self, job_id: str) -> None:
        work = self.jobdirs.path(job_id) / "work"
        if work.is_symlink() or not work.is_dir():
            return
        for entry in os.scandir(work):
            p = entry.path
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(p, ignore_errors=True)
            else:
                try:
                    os.unlink(p)
                except FileNotFoundError:
                    pass

    def _mail_if_due(self, before: dict[str, Any], after: dict[str, Any]) -> None:
        """Mail exactly when this transition set notified_at."""
        if before.get("notified_at") or not after.get("notified_at"):
            return
        if not after["user_email"]:     # a host's user may have none
            log.info("no mail for job %s: its owner has no address", after["id"])
            return
        subject, body = end_mail(self.cfg, after)
        try:
            self.mailer.send(after["user_email"], subject, body)
        except Exception as e:  # noqa: BLE001  (a mailer must never break the poller)
            log.warning("mail for job %s failed: %s", after["id"], type(e).__name__)

    def fail_submit(self, job: dict[str, Any], detail: str) -> Optional[dict[str, Any]]:
        """End a queued job that never reached SLURM: failed submit_error, or
        cancelled when a cancel came in meanwhile."""
        now = self.now()
        with self.store.tx() as c:
            cur = self.store.get(job["id"], c)
            if cur is None or cur["state"] != "queued":
                return None
            by = cur["cancel_requested_by"]
            state, reason = ("cancelled", by) if by in ("user", "admin") else ("failed", "submit_error")
            extra = {"notified_at": iso(now)} if should_mail(cur, state, reason) else {}
            row = self.store.transition(
                c, job["id"], state, now, expect={"queued"}, detail=f"submit_error: {detail[:200]}",
                reason=reason, ended_at=iso(now), wait_reason=None, output_bytes=0,
                expires_at=iso(now + timedelta(days=self.cfg.limits.retention_days)), **extra)
        self._mail_if_due(cur, row)
        return row
