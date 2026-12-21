"""The cluster load card (GET /jobs/cluster): every node's CPU, memory and
GPU allocation plus the cluster's running and waiting job counts, cached for
CACHE_S so many open Compute pages share one round of scontrol, squeue and
nvidia-smi calls. Aggregates only: no job, user or pool names."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import Callable, Optional

from .clock import Clock
from .jobdir import JobDirs
from .models import ClusterGpu, ClusterLoad, ClusterNode, iso
from .slurm import ClusterNodes, GpuLoad, NodeLoad, SlurmBackend

log = logging.getLogger("munin-jobs")

CACHE_S = 15.0
# How long a refresh waits for the job node's GPUs (ssh). A slower call goes
# on in the background (bounded by SshJobDirs' own timeout) and its answer
# is used by the next refresh; meanwhile that node's gpus is null.
REMOTE_GPU_WAIT_S = 8.0
# A late answer is used by the next refresh only while it is this many
# cache lifetimes old; an older one (nobody opened the page for a while)
# is dropped and the GPUs are asked again.
LATE_GPU_MAX_AGE_TTLS = 2.0


def _node_model(n: NodeLoad, compute: bool) -> ClusterNode:
    gpus = None if n.gpus is None else [ClusterGpu(index=g.index, name=g.name, mem_used_mb=g.mem_used_mb,
                                                   mem_total_mb=g.mem_total_mb, util_pct=g.util_pct)
                                        for g in n.gpus]
    return ClusterNode(name=n.name, compute=compute, state=n.state, cpus_alloc=n.cpus_alloc,
                       cpus_total=n.cpus_total, cpu_load=n.cpu_load, mem_alloc_mb=n.mem_alloc_mb,
                       mem_total_mb=n.mem_total_mb, gpus_alloc=n.gpus_alloc, gpus_total=n.gpus_total, gpus=gpus)


def build(raw: ClusterNodes, compute_node: str, updated_at: str) -> ClusterLoad:
    """The wire model: the compute node first, the others by name."""
    nodes = sorted(raw.nodes, key=lambda n: (n.name != compute_node, n.name))
    return ClusterLoad(nodes=[_node_model(n, n.name == compute_node) for n in nodes],
                       jobs_running=raw.jobs_running, jobs_pending=raw.jobs_pending, updated_at=updated_at)


class ClusterLoadCache:
    """One refresh in flight at a time; callers that arrive meanwhile await
    the same one. A failed refresh is not cached (the next call tries
    again) and raises BackendError to every caller that waited for it."""

    def __init__(self, backend: SlurmBackend, jobdirs: JobDirs, clock: Clock, *, compute_node: str,
                 ttl_s: float = CACHE_S, remote_wait_s: float = REMOTE_GPU_WAIT_S,
                 monotonic: Callable[[], float] = time.monotonic):
        self.backend, self.jobdirs, self.clock = backend, jobdirs, clock
        self.compute_node = compute_node
        self.ttl_s, self.remote_wait_s = ttl_s, remote_wait_s
        self._monotonic = monotonic
        self._snap: Optional[ClusterLoad] = None
        self._expires = 0.0
        self._task: Optional[asyncio.Task] = None
        self._task_loop: Optional[asyncio.AbstractEventLoop] = None
        self._gpu_task: Optional[asyncio.Task] = None
        self._gpu_used = False
        self._gpu_done_at: Optional[float] = None
        self.refreshes = 0              # for tests

    async def get(self) -> ClusterLoad:
        if self._snap is not None and self._monotonic() < self._expires:
            return self._snap
        loop = asyncio.get_running_loop()
        if self._task is None or self._task.done() or self._task_loop is not loop:
            self._task, self._task_loop = loop.create_task(self._refresh()), loop
        # shield: a caller that goes away does not cancel the others' refresh
        return await asyncio.shield(self._task)

    async def _remote_gpus(self) -> Optional[tuple[GpuLoad, ...]]:
        """The job node's GPUs through jobdirs (ssh). A call still running
        from an earlier refresh is awaited again rather than doubled, and an
        answer that came in after its refresh stopped waiting is used now,
        if it is not older than LATE_GPU_MAX_AGE_TTLS cache lifetimes."""
        loop = asyncio.get_running_loop()
        t = self._gpu_task
        if t is None or t.get_loop() is not loop or (t.done() and (self._gpu_used or self._gpu_stale())):
            t = self._gpu_task = loop.create_task(self.jobdirs.gpus())
            self._gpu_used, self._gpu_done_at = False, None
            t.add_done_callback(self._gpu_finished)
        done, _ = await asyncio.wait({t}, timeout=self.remote_wait_s)
        if not done:
            return None
        self._gpu_used = True
        try:
            return t.result()
        except Exception as e:  # noqa: BLE001
            log.debug("job node gpus: %s", e)
            return None

    def _gpu_finished(self, t: asyncio.Task) -> None:
        if t is self._gpu_task:
            self._gpu_done_at = self._monotonic()

    def _gpu_stale(self) -> bool:
        return (self._gpu_done_at is None
                or self._monotonic() - self._gpu_done_at > LATE_GPU_MAX_AGE_TTLS * self.ttl_s)

    async def _refresh(self) -> ClusterLoad:
        self.refreshes += 1
        raw, remote = await asyncio.gather(self.backend.cluster_nodes(), self._remote_gpus())
        if remote is not None:
            raw = replace(raw, nodes=tuple(replace(n, gpus=remote) if n.name == self.compute_node else n
                                           for n in raw.nodes))
        snap = build(raw, self.compute_node, iso(self.clock.now()) or "")
        self._snap, self._expires = snap, self._monotonic() + self.ttl_s
        return snap
