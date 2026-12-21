"""The poller (section 2.6): one ``tick()`` polls SLURM, dispatches queued
jobs within the ceiling, and cleans up. The service calls it every
``poll_seconds`` (and right after a submit); tests call it directly after
FakeClock.advance()."""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import timedelta
from typing import Any, Optional

from . import states
from .db import Conflict
from .jobscript import job_json, job_sh
from .models import ENDED_STATES, iso
from .paths import open_dir
from .service import Broker, parse_iso
from .slurm import BackendError, EnforcementError, SubmitError, SubmitSpec

log = logging.getLogger("munin-jobs")

# A leased job without a SLURM id older than this is an orphan (a dispatch
# never takes longer: sbatch times out after 60 s).
ORPHAN_AFTER_S = 120


class Poller:
    def __init__(self, broker: Broker):
        self.b = broker
        self._wake: Optional[asyncio.Event] = None
        self._lock: Optional[asyncio.Lock] = None

    # ── loop ────────────────────────────────────────────────────────────

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def run_forever(self) -> None:
        self._wake = asyncio.Event()
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("poller tick failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.b.cfg.poll_seconds)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def tick(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            await self.reconcile()
            await self.poll()
            await self.dispatch()
            await self.cleanup()

    # ── 1. poll ─────────────────────────────────────────────────────────

    async def poll(self) -> None:
        b = self.b
        jobs = b.store.jobs("state IN ('queued','running') AND slurm_job_id IS NOT NULL")
        if not jobs:
            return
        try:
            statuses = await b.backend.poll([j["slurm_job_id"] for j in jobs])
        except BackendError as e:
            log.warning("poll skipped: %s", e)
            return
        node_draining: Optional[bool] = None
        for job in jobs:
            st = statuses.get(job["slurm_job_id"])
            if st is None:
                continue
            if st.state in states.PENDING and node_draining is None:
                try:
                    node = await b.backend.node_info()
                except Exception:  # noqa: BLE001
                    node = None
                node_draining = bool(node and node.state.split("+")[0] in ("DRAIN", "DRAINING", "DRAINED", "DOWN"))
            if (st.state.split()[0].upper() == "DEADLINE" and job["state"] == "queued"
                    and not job["cancel_requested_by"]):
                # Dropped by SLURM on the drain deadline before it started.
                try:
                    await self._back_to_queue(job)
                except Exception:  # noqa: BLE001
                    log.exception("requeue of job %s after its deadline failed", job["id"])
                continue
            mapped = states.from_slurm(st.state, exit_code=st.exit_code, pending_reason=st.reason,
                                       cancel_requested_by=job["cancel_requested_by"],
                                       node_draining=bool(node_draining))
            try:
                if mapped.state in ("queued", "running") and job["cancel_requested_by"]:
                    # scancel did not take (yet): ask again, it is idempotent.
                    await b.backend.cancel(job["slurm_job_id"], job["pool_user"])
                if mapped.state == "queued":
                    if job["state"] == "queued" and job["wait_reason"] != mapped.wait_reason:
                        with b.store.tx() as c:
                            b.store.update(c, job["id"], wait_reason=mapped.wait_reason, guard="state='queued'")
                elif mapped.state == "running":
                    if job["state"] == "queued":
                        with b.store.tx() as c:
                            b.store.transition(c, job["id"], "running", b.now(), expect={"queued"},
                                               started_at=iso(st.start or b.now()), wait_reason=None)
                else:
                    await b.finish(job, mapped, st)
            except Conflict:
                continue
            except Exception:  # noqa: BLE001  (one job must not stop the others)
                log.exception("poll handling failed for job %s", job["id"])

    async def _back_to_queue(self, job: dict[str, Any]) -> None:
        """SLURM dropped a job that never started because it could not end
        before the maintenance drain (sbatch --deadline). It stays queued for
        the user: the directory comes back to the broker, the uid goes back
        through the cleanup checks, and dispatch submits it again once it
        fits before the next drain."""
        b = self.b
        user = job["pool_user"]
        await b.jobdirs.reclaim(job["id"])
        with b.store.tx() as c:
            b.store.update(c, job["id"], slurm_job_id=None, pool_user=None, wait_reason="maintenance",
                           guard="state='queued' AND slurm_job_id=?", guard_args=(job["slurm_job_id"],))
        # A cancel that came in while the directory was taken back found a
        # SLURM id and a uid, so it only left a request: end the job now (as
        # a direct cancel would), it is no longer anyone else's to end.
        if b.end_cancel_requested(job["id"]) is not None:
            log.info("job %s: dropped by SLURM on the drain deadline and cancelled meanwhile", job["id"])
        else:
            log.info("job %s: dropped by SLURM on the drain deadline; back in the queue", job["id"])
        if user:
            await b.pool.release(user)

    # ── 2. dispatch ─────────────────────────────────────────────────────

    async def dispatch(self) -> None:
        b = self.b
        queued = b.store.jobs("state='queued' AND slurm_job_id IS NULL AND pool_user IS NULL",
                              order="submit_seq, submitted_at, rowid")
        if not queued:
            return
        cap = b.capacity()
        used = {"cpus": cap.cpus_used, "mem_gb": cap.mem_gb_used, "gpus": cap.gpus_used}
        accepting = b.store.accepting()
        now = b.now()
        enforced: Optional[bool] = None  # asked once, before the first lease
        for job in queued:
            if job["cancel_requested_by"]:
                # Neither SLURM nor a uid has it: a cancel request that came
                # in while another step held the job. Nothing else ends it.
                try:
                    b.end_cancel_requested(job["id"])
                except Conflict:
                    pass
                continue
            if not accepting:
                reason = "paused"
            elif not b.fits(job, used):
                reason = "capacity"
            elif b.cfg.drain.crosses(now, job["time_min"]):
                reason = "maintenance"
            else:
                reason = None
            if reason is None:
                if enforced is None:
                    enforced = await self._enforced()
                if not enforced:
                    reason = "slurm"
            if reason is None:
                lease = b.pool.lease(job["id"])
                if lease is None:
                    reason = "pool"
                else:
                    done = await self._dispatch_one(job, *lease)
                    if done is None:
                        # SLURM refused to be used (no enforcement): the
                        # rest wait for the next tick too.
                        break
                    if done:
                        for k in used:
                            used[k] += job[k]
                    continue
            if job["wait_reason"] != reason:
                try:
                    with b.store.tx() as c:
                        b.store.update(c, job["id"], wait_reason=reason, guard="state='queued'")
                except Conflict:
                    pass

    async def _enforced(self) -> bool:
        """The backend's enforcement check (SudoSlurm.ensure_enforced,
        cached there), once per dispatch and before any uid is leased: with
        enforcement off no job could be submitted anyway, and leasing,
        chowning and reclaiming for every queued job on every tick would
        only load sleipnir. Backends without the check (FakeSlurm) pass."""
        check = getattr(self.b.backend, "ensure_enforced", None)
        if check is None or not getattr(self.b.backend, "check_enforce", True):
            return True
        try:
            await check()
        except EnforcementError:
            return False  # logged by the backend
        except Exception:  # noqa: BLE001
            log.exception("SLURM enforcement check failed; not dispatching this tick")
            return False
        return True

    async def _dispatch_one(self, job: dict[str, Any], pool_user: str, uid: int) -> Optional[bool]:
        """Write job.sh and job.json (while the directory is still the
        broker's), hand the directory to the uid, sbatch. True when submitted,
        None when the backend refused before sbatch and the job went back to
        the queue."""
        b = self.b
        jid = job["id"]
        job_dir = b.jobdirs.path(jid)
        try:
            sh = job_sh(job_dir=str(job_dir), images_dir=b.cfg.images_path(), image=job["image"],
                        entry=job["entry"], args=job["args"], gpus=job["gpus"])
            await asyncio.to_thread(self._write_scripts, job_dir, sh, job_json(job))
            await b.jobdirs.lease(jid, uid)
        except Exception as e:  # noqa: BLE001
            log.exception("dispatch of job %s failed before sbatch", jid)
            try:
                await b.jobdirs.reclaim(jid)
            except Exception:  # noqa: BLE001
                pass
            b.pool.unlease_unused(pool_user, jid)
            b.fail_submit(job, f"{type(e).__name__}")
            return False
        if b.cfg.drain.crosses(b.now(), job["time_min"]):
            # Preparing took long enough that the job no longer ends before
            # the drain: no sbatch, it waits like any other such job.
            log.info("job %s: crosses the drain after preparing; not submitted", jid)
            await self._unlease(job, pool_user, reason="maintenance")
            return False
        drain = b.cfg.drain.window(b.now())
        spec = SubmitSpec(job_id=jid, pool_user=pool_user, job_dir=str(job_dir), cpus=job["cpus"],
                          mem_gb=job["mem_gb"], gpus=job["gpus"], time_min=job["time_min"], entry=job["entry"],
                          image=job["image"], deadline=drain[0] if drain else None)
        try:
            sid = await b.backend.submit(spec)
        except EnforcementError:
            # Logged by the backend; sbatch did not run, so nothing is lost.
            return await self._unlease(job, pool_user)
        except SubmitError as e:
            log.warning("sbatch refused job %s: %s", jid, e)
            await self._end_unsubmitted(job, pool_user, str(e))
            return False
        except Exception as e:  # noqa: BLE001  (sudo missing, a timeout: sbatch may or may not have run)
            log.exception("sbatch for job %s failed", jid)
            try:
                sid = await b.backend.find(jid)
            except Exception:  # noqa: BLE001  (SLURM cannot say: reconcile() asks again later)
                log.warning("job %s: cannot tell whether sbatch ran; left for reconcile", jid)
                return False
            if sid is None:
                await self._end_unsubmitted(job, pool_user, type(e).__name__)
                return False
            log.warning("job %s: sbatch raised but SLURM has it as %s; adopted", jid, sid)
        await self._adopt(jid, sid, pool_user)
        return True

    async def _adopt(self, jid: str, sid: str, pool_user: str) -> None:
        b = self.b
        with b.store.tx() as c:
            b.store.update(c, jid, slurm_job_id=sid, wait_reason="slurm")
            cur = b.store.get(jid, c)
        if cur and cur["cancel_requested_by"]:
            await b.backend.cancel(sid, pool_user)

    async def _unlease(self, job: dict[str, Any], pool_user: str, reason: str = "slurm") -> Optional[bool]:
        """sbatch did not run and the job is to wait (``reason``): the
        directory comes back to the broker, the unused uid is freed and the
        job stays queued for the next tick. When the directory cannot be
        taken back, the uid is quarantined and stays on the job, which stays
        queued for reconcile(). Returns None."""
        b = self.b
        try:
            await b.jobdirs.reclaim(job["id"])
        except Exception as e:  # noqa: BLE001
            # The directory may still belong to the uid: the uid stays out of
            # the pool and on the job (dispatch skips it), the job stays
            # queued, and reconcile() takes the directory back later.
            log.exception("reclaim of job %s failed after a refused submit; job kept, uid quarantined", job["id"])
            b.pool.quarantine(pool_user, f"reclaim of never-submitted job {job['id']} failed: {type(e).__name__}")
            reason = "slurm"
        else:
            b.pool.unlease_unused(pool_user, job["id"])
        try:
            with b.store.tx() as c:
                b.store.update(c, job["id"], wait_reason=reason, guard="state='queued'")
        except Conflict:
            pass
        return None

    async def _end_unsubmitted(self, job: dict[str, Any], pool_user: str, detail: str) -> None:
        """No SLURM job exists: take the directory back, end the job, and
        release the uid through the cleanup checks."""
        b = self.b
        try:
            await b.jobdirs.reclaim(job["id"])
        except Exception:  # noqa: BLE001  (the uid checks below decide whether it is reusable)
            log.exception("reclaim of job %s failed", job["id"])
        b.fail_submit(job, detail)
        await b.pool.release(pool_user)

    # ── 0. reconcile ────────────────────────────────────────────────────

    async def reconcile(self) -> None:
        """Queued jobs with a uid but no SLURM id outside a dispatch (the
        broker died between leasing and storing the id, or could not tell
        whether sbatch ran): adopt the SLURM job named munin-<id>, or end the
        job and release the uid through the checks."""
        b = self.b
        cutoff = iso(b.now() - timedelta(seconds=ORPHAN_AFTER_S))
        rows = b.store.jobs("state='queued' AND slurm_job_id IS NULL AND pool_user IS NOT NULL")
        for job in rows:
            lease = b.store.query("SELECT since FROM pool WHERE user=? AND job_id=?", (job["pool_user"], job["id"]))
            since = lease[0]["since"] if lease else None
            if since is not None and since > cutoff:
                continue
            try:
                sid = await b.backend.find(job["id"])
            except Exception as e:  # noqa: BLE001
                log.warning("reconcile of job %s skipped: %s", job["id"], type(e).__name__)
                continue
            try:
                if sid is not None:
                    log.warning("job %s: adopting SLURM job %s found by name", job["id"], sid)
                    await self._adopt(job["id"], sid, job["pool_user"])
                elif self._stuck_reclaim(job):
                    await self._retry_reclaim(job)
                else:
                    log.warning("job %s: leased but never submitted; ending it", job["id"])
                    await self._end_unsubmitted(job, job["pool_user"], "not submitted (broker restarted)")
            except Exception:  # noqa: BLE001
                log.exception("reconcile of job %s failed", job["id"])

    def _stuck_reclaim(self, job: dict[str, Any]) -> bool:
        """_unlease could not take the directory back: the uid is quarantined
        for this very job (no other path quarantines a uid while its own job
        is still queued)."""
        rows = self.b.store.query("SELECT state FROM pool WHERE user=? AND job_id=?", (job["pool_user"], job["id"]))
        return bool(rows) and rows[0]["state"] == "quarantined"

    async def _retry_reclaim(self, job: dict[str, Any]) -> None:
        """sbatch never ran for this job: once its directory is back, the
        job waits in the queue again (or ends, if it was cancelled
        meanwhile) and the uid goes through the cleanup checks."""
        b, user = self.b, job["pool_user"]
        try:
            await b.jobdirs.reclaim(job["id"])
        except Exception as e:  # noqa: BLE001
            log.warning("job %s: reclaim still failing (%s); trying again later", job["id"], type(e).__name__)
            b.pool.quarantine(user, f"reclaim of never-submitted job {job['id']} failed: {type(e).__name__}")
            return
        with b.store.tx() as c:
            b.store.update(c, job["id"], pool_user=None,
                           guard="state='queued' AND slurm_job_id IS NULL AND pool_user=?", guard_args=(user,))
        if b.end_cancel_requested(job["id"]) is None:
            log.info("job %s: directory taken back; back in the queue", job["id"])
        await b.pool.release(user)

    @staticmethod
    def _write_scripts(job_dir, sh: str, js: str) -> None:
        with open_dir(job_dir, []) as dfd:
            for name, text, mode in (("job.sh", sh, 0o700), ("job.json", js, 0o600)):
                try:
                    os.unlink(name, dir_fd=dfd)
                except FileNotFoundError:
                    pass
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=dfd)
                try:
                    os.write(fd, text.encode())
                finally:
                    os.close(fd)

    # ── 3. cleanup ──────────────────────────────────────────────────────

    async def cleanup(self) -> None:
        b = self.b
        now = b.now()
        marks = ",".join("?" * len(ENDED_STATES))
        for job in b.store.jobs(f"state IN ({marks}) AND expires_at IS NOT NULL AND expires_at <= ?",
                                (*sorted(ENDED_STATES), iso(now))):
            try:
                await b.jobdirs.delete(job["id"])
                with b.store.tx() as c:
                    b.store.transition(c, job["id"], "expired", now, expect=ENDED_STATES, reason="retention",
                                       expires_at=None)
            except Conflict:
                continue
            except Exception:  # noqa: BLE001
                log.exception("cleanup of job %s failed", job["id"])
        cutoff = iso(now - timedelta(hours=b.cfg.draft_ttl_hours))
        for job in b.store.jobs("state='draft' AND created_at <= ?", (cutoff,)):
            try:
                with b.store.tx() as c:
                    cur = b.store.get(job["id"], c)
                    if not cur or cur["state"] != "draft":
                        continue
                    b.store.delete_job(c, job["id"])
                await b.jobdirs.delete(job["id"])
            except Exception:  # noqa: BLE001
                log.exception("draft cleanup of job %s failed", job["id"])


__all__ = ["Poller", "parse_iso"]
