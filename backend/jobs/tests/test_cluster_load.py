"""The cluster load card (GET /jobs/cluster): scontrol / squeue / nvidia-smi
parsing, the job node's ``gpus`` verb over ssh, the 15 s cache with one
refresh in flight, and the route on the fake backend."""
from __future__ import annotations

import asyncio

from conftest import ALICE, T0, Harness
from munin_jobs import models
from munin_jobs.clock import FakeClock
from munin_jobs.config import JobsConfig
from munin_jobs.jobdir import LocalJobDirs, SshJobDirs, SudoJobDirs
from munin_jobs.load import ClusterLoadCache, build
from munin_jobs.slurm import (
    BackendError, ClusterNodes, GpuLoad, NodeLoad, RunResult, SudoSlurm, parse_gpus, parse_job_counts, parse_nodes,
)

HUGIN = ("NodeName=hugin Arch=x86_64 CoresPerSocket=12 CPUAlloc=12 CPUEfctv=20 CPUTot=24 CPULoad=0.35 "
         "AvailableFeatures=(null) ActiveFeatures=(null) Gres=gpu:2,shard:16 NodeAddr=hugin NodeHostName=hugin "
         "OS=Linux 7.0.0-44-generic #44-Ubuntu SMP RealMemory=122000 AllocMem=65536 FreeMem=7456 Sockets=1 "
         "State=MIXED ThreadsPerCore=2 Partitions=vllm-serving "
         "CfgTRES=cpu=20,mem=122000M,billing=20,gres/gpu=2,gres/shard=16 AllocTRES=cpu=12,mem=64G,gres/gpu=2")
SLEIPNIR = ("NodeName=sleipnir Arch=x86_64 CPUAlloc=0 CPUEfctv=16 CPUTot=24 CPULoad=0.07 RealMemory=125000 "
            "AllocMem=0 FreeMem=15681 State=IDLE "
            "CfgTRES=cpu=16,mem=125000M,billing=16,gres/gpu=2,gres/shard=16 AllocTRES= "
            "Reason=maint State=DOWN [root@2026-12-01]")
SMI = "0, NVIDIA GeForce RTX 5090, 29355, 32607, 0\n1, NVIDIA GeForce RTX 5090, 1200, 32607, 3\n"


def run(c):
    return asyncio.run(c)


class Runner:
    """Replies by program (scontrol, squeue, nvidia-smi) or, for ssh, by
    the verb after ``--``."""

    def __init__(self, replies=None, delay: float = 0):
        self.replies = dict(replies or {})
        self.calls: list[tuple[list[str], float]] = []
        self.delay = delay

    async def run(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        key = argv[argv.index("--") + 1] if argv[0] == "ssh" else argv[0].rsplit("/", 1)[-1]
        if self.delay:
            await asyncio.sleep(self.delay)
        r = self.replies.get(key, "")
        if isinstance(r, Exception):
            raise r
        if isinstance(r, RunResult):
            return r
        return RunResult(0, r.encode(), b"")


def ssh_jd(runner) -> SshJobDirs:
    cfg = JobsConfig()
    return SshJobDirs(cfg.root, runner, target=cfg.jobdir_ssh_target, key=cfg.jobdir_ssh_key,
                      known_hosts=cfg.jobdir_ssh_known_hosts, control_dir=cfg.jobdir_ssh_control_dir)


# ── parsing ─────────────────────────────────────────────────────────────────

def test_parse_nodes():
    hugin, sleipnir = parse_nodes(HUGIN + "\n" + SLEIPNIR + "\n\nnot a node line\n")
    assert hugin == NodeLoad("hugin", "MIXED", 0.35, 12, 20, 65536, 122000, 2, 2, None)
    # empty AllocTRES, the first State= wins over free text after Reason=
    assert sleipnir == NodeLoad("sleipnir", "IDLE", 0.07, 0, 16, 0, 125000, 0, 2, None)


def test_parse_nodes_fallbacks():
    line = "NodeName=n1 CPUAlloc=2 CPUTot=8 CPULoad=N/A RealMemory=1000 State=idle+drain CfgTRES=cpu=8,gres/gpu:a=1"
    (n,) = parse_nodes(line)
    assert (n.cpus_total, n.cpu_load, n.state, n.gpus_total, n.mem_alloc_mb) == (8, None, "IDLE+DRAIN", 0, 0)
    assert parse_nodes("NodeName=bad CPUAlloc=x") == []


def test_parse_nodes_counts_shard_jobs_as_gpus_in_use():
    cfg = "CfgTRES=cpu=16,mem=125000M,gres/gpu=2,gres/shard=16"

    def alloc(tres):
        (n,) = parse_nodes(f"NodeName=s CPUAlloc=1 CPUEfctv=16 RealMemory=1 State=MIXED {cfg} AllocTRES={tres}")
        return n.gpus_alloc

    assert alloc("cpu=1,gres/shard=1") == 1
    assert alloc("cpu=1,gres/shard=8") == 1
    assert alloc("cpu=1,gres/shard=9") == 2
    assert alloc("cpu=1,gres/gpu=1,gres/shard=3") == 2
    assert alloc("cpu=1,gres/gpu=2,gres/shard=3") == 2      # capped at the node's GPUs
    assert alloc("cpu=1,gres/shard=16") == 2
    assert alloc("") == 0
    (n,) = parse_nodes("NodeName=s CPUAlloc=1 CPUEfctv=4 State=MIXED CfgTRES=cpu=4,gres/shard=4 AllocTRES=gres/shard=2")
    assert (n.gpus_alloc, n.gpus_total) == (0, 0)             # shards without gres/gpu: no GPUs to count


def test_parse_job_counts():
    assert parse_job_counts("RUNNING\nPENDING\nRUNNING\nCOMPLETING\n\npending\n") == (2, 2)
    assert parse_job_counts("") == (0, 0)


def test_parse_gpus():
    g = parse_gpus(SMI)
    assert g == (GpuLoad(0, "NVIDIA GeForce RTX 5090", 29355, 32607, 0),
                 GpuLoad(1, "NVIDIA GeForce RTX 5090", 1200, 32607, 3))
    assert parse_gpus("0, GPU, 10, 100, [N/A]\n")[0].util_pct is None
    assert parse_gpus("") is None
    assert parse_gpus("unknown verb\n") is None
    assert parse_gpus("0, GPU, ten, 100, 1\n") is None


# ── SudoSlurm.cluster_nodes ─────────────────────────────────────────────────

def test_sudo_slurm_cluster_nodes():
    r = Runner({"scontrol": HUGIN + "\n" + SLEIPNIR + "\n", "squeue": "RUNNING\nRUNNING\nPENDING\n",
                "nvidia-smi": SMI})
    c = run(SudoSlurm(r, sacct=True, local_node="hugin").cluster_nodes())
    argvs = sorted(a for a, _ in r.calls)
    assert argvs == sorted([
        ["/usr/bin/scontrol", "show", "node", "--oneliner"], ["/usr/bin/squeue", "-a", "-h", "-o", "%T"],
        ["/usr/bin/nvidia-smi", "--query-gpu=index,name,memory.used,memory.total,utilization.gpu",
         "--format=csv,noheader,nounits"]])
    assert (c.jobs_running, c.jobs_pending) == (2, 1)
    hugin, sleipnir = c.nodes
    assert hugin.gpus == parse_gpus(SMI) and sleipnir.gpus is None


def test_sudo_slurm_cluster_nodes_failures():
    bad = RunResult(1, b"", b"slurm_load_node error")
    try:
        run(SudoSlurm(Runner({"scontrol": bad}), sacct=True, local_node="hugin").cluster_nodes())
        raise AssertionError("no BackendError")
    except BackendError as e:
        assert "scontrol" in str(e)
    try:
        run(SudoSlurm(Runner({"scontrol": HUGIN, "squeue": bad}), sacct=True, local_node="hugin").cluster_nodes())
        raise AssertionError("no BackendError")
    except BackendError as e:
        assert "squeue" in str(e)
    # nvidia-smi missing or failing: gpus unknown, the rest still there
    for smi in (FileNotFoundError("nvidia-smi"), RunResult(9, b"", b"NVML"), "garbage"):
        c = run(SudoSlurm(Runner({"scontrol": HUGIN, "squeue": "", "nvidia-smi": smi}), sacct=True,
                          local_node="hugin").cluster_nodes())
        assert c.nodes[0].gpus is None and c.nodes[0].cpus_alloc == 12


# ── the job node's gpus verb ────────────────────────────────────────────────

def test_ssh_gpus_verb():
    r = Runner({"gpus": SMI})
    d = ssh_jd(r)
    assert run(d.gpus()) == parse_gpus(SMI)
    argv, timeout = r.calls[0]
    assert argv[argv.index("--") + 1:] == ["gpus"]
    assert timeout == 10 + 2 + 10 + 3      # wrapper T + grace + ConnectTimeout + margin


def test_ssh_gpus_failures_are_none():
    # a wrapper from before the verb, nvidia-smi failing, ssh down, a timeout
    for reply in (RunResult(2, b"", b"munin-jobs-node: unknown verb\n"), RunResult(1, b"", b"NVML"),
                  RunResult(255, b"", b"ssh: connect to host"), RunResult(-9, b"", b"timeout after 25s"),
                  "not csv", OSError("boom")):
        assert run(ssh_jd(Runner({"gpus": reply})).gpus()) is None


def test_local_and_sudo_jobdirs_have_no_gpus(tmp_path):
    assert run(LocalJobDirs(tmp_path).gpus()) is None
    r = Runner()
    assert run(SudoJobDirs(tmp_path, r).gpus()) is None
    assert r.calls == []


# ── the cache ───────────────────────────────────────────────────────────────

class CountingBackend:
    name = "slurm"

    def __init__(self, delay: float = 0.05, fail: bool = False):
        self.calls, self.delay, self.fail = 0, delay, fail

    async def cluster_nodes(self) -> ClusterNodes:
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            raise BackendError("scontrol down")
        nodes = (NodeLoad("hugin", "MIXED", 0.3, 12, 20, 65536, 122000, 2, 2, parse_gpus(SMI)),
                 NodeLoad("sleipnir", "IDLE", None, 0, 16, 0, 125000, 0, 2, None),
                 NodeLoad("aardvark", "DOWN", None, 0, 4, 0, 8000, 0, 0, None))
        return ClusterNodes(nodes, 3, 1)


class GpuJobDirs:
    def __init__(self, result=None, delay: float = 0):
        self.result, self.delay, self.calls = result, delay, 0

    async def gpus(self):
        self.calls += 1
        await asyncio.sleep(self.delay)
        return self.result


class Mono:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_cache_shares_one_refresh_and_expires():
    b, mono = CountingBackend(), Mono()
    jd = GpuJobDirs(parse_gpus("0, RTX, 500, 1000, 7\n"))
    cache = ClusterLoadCache(b, jd, FakeClock(T0), compute_node="sleipnir", monotonic=mono)

    async def many():
        return await asyncio.gather(*(cache.get() for _ in range(10)))

    snaps = run(many())
    assert b.calls == 1 and jd.calls == 1 and all(s is snaps[0] for s in snaps)
    s = snaps[0]
    assert [n.name for n in s.nodes] == ["sleipnir", "aardvark", "hugin"]
    assert [n.compute for n in s.nodes] == [True, False, False]
    assert s.nodes[0].gpus[0].mem_used_mb == 500 and s.nodes[2].gpus[0].mem_used_mb == 29355
    assert s.nodes[1].gpus is None
    assert (s.jobs_running, s.jobs_pending, s.updated_at) == (3, 1, "2026-12-21T10:00:00Z")
    mono.t += 14
    assert run(cache.get()) is s and b.calls == 1
    mono.t += 2
    assert run(cache.get()) is not s and b.calls == 2


def test_cache_failure_is_not_cached():
    b = CountingBackend(fail=True)
    cache = ClusterLoadCache(b, GpuJobDirs(), FakeClock(T0), compute_node="sleipnir", monotonic=Mono())

    async def two():
        return await asyncio.gather(cache.get(), cache.get(), return_exceptions=True)

    assert all(isinstance(e, BackendError) for e in run(two())) and b.calls == 1
    b.fail = False
    assert run(cache.get()).jobs_running == 3 and b.calls == 2


def test_slow_remote_gpus_do_not_hold_the_snapshot():
    async def scenario():
        b, mono = CountingBackend(delay=0), Mono()
        jd = GpuJobDirs(parse_gpus("0, RTX, 500, 1000, 7\n"), delay=0.3)
        cache = ClusterLoadCache(b, jd, FakeClock(T0), compute_node="sleipnir", remote_wait_s=0.05,
                                 monotonic=mono)
        first = await cache.get()
        assert first.nodes[0].gpus is None
        mono.t += 20
        second = await cache.get()            # the first call is still running: not doubled
        assert second.nodes[0].gpus is None and jd.calls == 1
        await asyncio.sleep(0.4)
        mono.t += 20
        third = await cache.get()             # its late answer is used now
        assert third.nodes[0].gpus[0].mem_used_mb == 500 and jd.calls == 1
        mono.t += 20
        cache.remote_wait_s = 1
        await cache.get()
        assert jd.calls == 2
    run(scenario())


def test_late_remote_gpus_expire():
    """A late answer is used by the next refresh only while it is fresh; an
    hour later the GPUs are asked again instead of showing old memory."""
    async def scenario():
        b, mono = CountingBackend(delay=0), Mono()
        jd = GpuJobDirs(parse_gpus("0, RTX, 500, 1000, 7\n"), delay=0.2)
        cache = ClusterLoadCache(b, jd, FakeClock(T0), compute_node="sleipnir", remote_wait_s=0.02,
                                 monotonic=mono)
        assert (await cache.get()).nodes[0].gpus is None
        await asyncio.sleep(0.3)              # the answer arrives late, unused
        jd.result = parse_gpus("0, RTX, 900, 1000, 7\n")
        mono.t += 3600
        cache.remote_wait_s = 1
        snap = await cache.get()
        assert jd.calls == 2 and snap.nodes[0].gpus[0].mem_used_mb == 900
    run(scenario())


def test_build_model_validates():
    raw = ClusterNodes((NodeLoad("sleipnir", "IDLE", 0.07, 0, 16, 0, 125000, 0, 2, None),), 0, 0)
    m = build(raw, "sleipnir", "2026-12-22T01:00:00Z")
    assert models.ClusterLoad.model_validate(m.model_dump(mode="json")) == m


# ── the route ───────────────────────────────────────────────────────────────

def test_route_on_the_fake_backend(h: Harness):
    r = h.req("GET", "/jobs/cluster")
    assert r.status_code == 200, r.text
    body = models.ClusterLoad.model_validate(r.json())
    sleipnir, hugin = body.nodes
    assert (sleipnir.name, sleipnir.compute, sleipnir.state, sleipnir.cpus_total) == ("sleipnir", True, "IDLE", 16)
    assert (hugin.name, hugin.compute, hugin.gpus_alloc) == ("hugin", False, 2)
    assert len(sleipnir.gpus) == 2 and body.jobs_running == 1 and body.jobs_pending == 0
    text = r.text
    for word in ("u12", "example.org", "munin-job", "fit spectra"):
        assert word not in text


def test_route_counts_fake_jobs(h: Harness):
    h.submitted(resources={"cpus": 2, "mem_gb": 4})
    h.tick()
    h.tick(10)
    h.app.state.cluster_load._expires = 0
    body = h.req("GET", "/jobs/cluster").json()
    s = body["nodes"][0]
    assert (s["cpus_alloc"], s["mem_alloc_mb"], s["state"]) == (2, 4096, "MIXED")
    assert body["jobs_running"] == 2


def test_route_needs_a_user_and_answers_503(h: Harness):
    assert h.client.get("/jobs/cluster").status_code == 401

    async def boom():
        raise BackendError("scontrol down")
    h.slurm.cluster_nodes = boom
    r = h.req("GET", "/jobs/cluster", ALICE)
    assert r.status_code == 503 and r.json()["error"]["code"] == "cluster_unavailable"
