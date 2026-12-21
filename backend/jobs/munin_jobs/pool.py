"""The uid pool (section 2.5): munin-job-001..032. A uid is leased at
dispatch, never to two live jobs, and goes back only after the cleanup
checks pass; otherwise it is quarantined until an admin retries."""
from __future__ import annotations

import logging
from typing import Any, Optional

from .clock import Clock
from .config import JobsConfig
from .db import Store
from .jobdir import JobDirs
from .models import iso

log = logging.getLogger("munin-jobs")


class Pool:
    def __init__(self, store: Store, cfg: JobsConfig, jobdirs: JobDirs, clock: Clock):
        self.store, self.cfg, self.jobdirs, self.clock = store, cfg, jobdirs, clock
        self.ensure()

    def ensure(self) -> None:
        """Rows for every configured pool user; existing rows keep their state."""
        with self.store.tx() as c:
            for user, uid in self.cfg.pool():
                c.execute("INSERT OR IGNORE INTO pool(user, uid, state, job_id, since, note) VALUES (?,?,?,?,?,?)",
                          (user, uid, "free", None, "1970-01-01T00:00:00Z", None))

    def lease(self, job_id: str) -> Optional[tuple[str, int]]:
        """Lease the free uid that has been free longest (lowest uid on a tie)
        and record it on the job, in one transaction. None when none is free."""
        names = [u for u, _ in self.cfg.pool()]
        if not names:
            return None
        marks = ",".join("?" * len(names))
        with self.store.tx() as c:
            rows = c.execute(
                f"SELECT user, uid FROM pool WHERE state='free' AND user IN ({marks}) "
                "AND user NOT IN (SELECT pool_user FROM jobs WHERE pool_user IS NOT NULL "
                "AND state IN ('queued','running')) ORDER BY since, uid LIMIT 1", names).fetchall()
            if not rows:
                return None
            user, uid = rows[0]["user"], rows[0]["uid"]
            c.execute("UPDATE pool SET state='leased', job_id=?, since=?, note=NULL WHERE user=? AND state='free'",
                      (job_id, iso(self.clock.now()), user))
            self.store.update(c, job_id, pool_user=user, guard="state='queued' AND pool_user IS NULL")
            return user, uid

    def unlease_unused(self, user: str, job_id: str) -> None:
        """Give back a uid that never ran anything (dispatch failed before
        sbatch): nothing to clean, so no checks."""
        with self.store.tx() as c:
            c.execute("UPDATE pool SET state='free', job_id=NULL, since=?, note=NULL WHERE user=? AND job_id=?",
                      (iso(self.clock.now()), user, job_id))
            c.execute("UPDATE jobs SET pool_user=NULL WHERE id=? AND pool_user=?", (job_id, user))

    def uid_of(self, user: str) -> Optional[int]:
        rows = self.store.query("SELECT uid FROM pool WHERE user=?", (user,))
        return rows[0]["uid"] if rows else None

    async def release(self, user: str) -> str:
        """After the job ended and its directory was reclaimed: free when the
        uid is clean, else quarantined with a note. Returns the new state."""
        row = self.store.query("SELECT * FROM pool WHERE user=?", (user,))
        if not row:
            raise KeyError(user)
        row = row[0]
        if row["state"] == "free":
            return "free"
        live = self.store.query("SELECT id FROM jobs WHERE pool_user=? AND state IN ('queued','running')", (user,))
        if live and live[0]["id"] != row["job_id"]:
            note = f"still leased by live job {live[0]['id']}"
            return self._quarantine(user, note)
        if live:
            # The job this uid belongs to has not ended: never release.
            return row["state"]
        try:
            clean, note = await self.jobdirs.uid_clean(int(row["uid"]))
        except Exception as e:  # noqa: BLE001
            clean, note = False, f"check failed: {type(e).__name__}"
        if not clean:
            return self._quarantine(user, note or "not clean")
        with self.store.tx() as c:
            c.execute("UPDATE pool SET state='free', job_id=NULL, since=?, note=NULL WHERE user=?",
                      (iso(self.clock.now()), user))
        return "free"

    def quarantine(self, user: str, note: str) -> str:
        """Out of the pool until a check passes (keeps the row's job_id)."""
        return self._quarantine(user, note)

    def _quarantine(self, user: str, note: str) -> str:
        log.warning("pool user %s quarantined: %s", user, note)
        with self.store.tx() as c:
            c.execute("UPDATE pool SET state='quarantined', since=?, note=? WHERE user=?",
                      (iso(self.clock.now()), note[:300], user))
        return "quarantined"

    async def retry(self, user: str) -> str:
        """Admin: re-run the checks on a quarantined uid. Other states are
        returned unchanged (a leased uid is never released from here)."""
        row = self.store.query("SELECT state FROM pool WHERE user=?", (user,))
        if not row:
            raise KeyError(user)
        if row[0]["state"] != "quarantined":
            return row[0]["state"]
        return await self.release(user)

    def status(self) -> dict[str, Any]:
        rows = self.store.query("SELECT * FROM pool ORDER BY uid")
        return {
            "size": len(rows),
            "free": sum(r["state"] == "free" for r in rows),
            "leased": sum(r["state"] == "leased" for r in rows),
            "quarantined": [{"user": r["user"], "uid": r["uid"], "job_id": r["job_id"], "since": r["since"],
                             "note": r["note"]} for r in rows if r["state"] == "quarantined"],
        }
