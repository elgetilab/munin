"""The job state machine (section 2): allowed transitions and the mapping
from SLURM states to job states."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .models import ACTIVE_STATES, ENDED_STATES  # noqa: F401  (re-exported)

ALLOWED: dict[str, frozenset[str]] = {
    "draft": frozenset({"queued"}),
    "queued": frozenset({"running", "cancelled", "failed", "done", "timeout", "oom"}),
    "running": frozenset({"done", "failed", "cancelled", "timeout", "oom"}),
    "done": frozenset({"expired"}),
    "failed": frozenset({"expired"}),
    "cancelled": frozenset({"expired"}),
    "timeout": frozenset({"expired"}),
    "oom": frozenset({"expired"}),
    "expired": frozenset(),
}


class InvalidTransition(Exception):
    """A state change the machine does not allow: a bug, never user input."""


def check(from_state: str, to_state: str) -> None:
    if to_state not in ALLOWED.get(from_state, frozenset()):
        raise InvalidTransition(f"{from_state} -> {to_state}")


PENDING = frozenset({"PENDING", "CONFIGURING", "REQUEUED", "REQUEUE_HOLD", "REQUEUE_FED", "SUSPENDED", "RESIZING"})
RUNNING = frozenset({"RUNNING", "COMPLETING", "STAGE_OUT", "SIGNALING"})
NODE_FAIL = frozenset({"NODE_FAIL", "BOOT_FAIL", "PREEMPTED", "DEADLINE"})
# Pending reasons that mean "waiting for the maintenance drain".
MAINTENANCE_REASONS = frozenset({"ReqNodeNotAvail", "Reservation", "ReqNodeNotAvail,_UnavailableNodes",
                                 "Nodes_required_for_job_are_DOWN,_DRAINED_or_reserved_for_jobs_in_higher_priority_partitions",
                                 "PartitionDown", "NodeDown"})


@dataclass(frozen=True)
class Mapped:
    state: str
    reason: Optional[str] = None
    wait_reason: Optional[str] = None
    exit_code: Optional[int] = None


def _maintenance(reason: Optional[str]) -> bool:
    if not reason:
        return False
    return reason in MAINTENANCE_REASONS or reason.startswith("ReqNodeNotAvail") or reason.startswith("Reservation")


def from_slurm(slurm_state: str, *, exit_code: Optional[int] = None, pending_reason: Optional[str] = None,
               cancel_requested_by: Optional[str] = None, node_draining: bool = False) -> Mapped:
    """Section 2.2's table. ``slurm_state`` may carry sacct's suffix
    ("CANCELLED by 61007"); only the first word counts."""
    s = (slurm_state or "").split()[0].upper() if slurm_state else "GONE"
    s = s.rstrip("+")
    if s in PENDING:
        wait = "maintenance" if (node_draining or _maintenance(pending_reason)) else "slurm"
        return Mapped("queued", wait_reason=wait)
    if s in RUNNING:
        return Mapped("running")
    if s == "COMPLETED":
        if exit_code in (0, None):
            return Mapped("done", exit_code=0 if exit_code is None else exit_code)
        return Mapped("failed", "exit_nonzero", exit_code=exit_code)
    if s == "FAILED":
        return Mapped("failed", "exit_nonzero", exit_code=exit_code)
    if s == "TIMEOUT":
        return Mapped("timeout", "time_limit", exit_code=exit_code)
    if s == "OUT_OF_MEMORY":
        return Mapped("oom", "memory_limit", exit_code=exit_code)
    if s == "CANCELLED":
        if cancel_requested_by in ("user", "admin"):
            return Mapped("cancelled", cancel_requested_by, exit_code=exit_code)
        return Mapped("failed", "cancelled_externally", exit_code=exit_code)
    if s == "DEADLINE" and cancel_requested_by in ("user", "admin"):
        # Dropped on the drain deadline after a cancel request: the cancel wins.
        return Mapped("cancelled", cancel_requested_by, exit_code=exit_code)
    if s in NODE_FAIL:
        return Mapped("failed", "node_fail", exit_code=exit_code)
    if s == "GONE":
        return Mapped("failed", "lost")
    # An unknown end state: report it as failed rather than leave it hanging.
    return Mapped("failed", "exit_nonzero", exit_code=exit_code)
