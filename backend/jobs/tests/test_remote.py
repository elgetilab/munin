"""munin-jobdir on sleipnir (Hugin docs/MUNIN-JOBS-BUILD.md sections 1 and 5):
SshJobDirs with a stubbed runner (exact argv per verb, ssh's exit 255, the
semaphore), the preflight's helper hash, enforcement and pool user checks,
the config keys, and the shell pieces (deploy.sh, the sudoers rendering, the
helper's whereami line) as far as they run without root."""
from __future__ import annotations

import asyncio
import hashlib
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from munin_jobs import config as config_mod
from munin_jobs.config import JobsConfig
from munin_jobs.jobdir import (
    OPTIONAL_REMOTE_VERBS, REMOTE_KILL_GRACE, REMOTE_TIMEOUTS, TIMEOUTS, SshJobDirs, SudoJobDirs, make_jobdirs,
)
from munin_jobs.preflight import PreflightError, PreflightUnreachable, enforce_values, preflight
from munin_jobs.slurm import RunResult

BACKEND = Path(__file__).resolve().parents[2]
DEPLOY = BACKEND / "deploy.sh"
HELPER = BACKEND / "scripts" / "munin-jobdir"
JID = "j3f9a0c1b2d4e"

SSH_PREFIX = [
    "ssh", "-F", "none", "-i", "/opt/munin/data/jobs/ssh/id_munin_jobdir",
    "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
    "-o", "UserKnownHostsFile=/opt/munin/data/jobs/ssh/known_hosts", "-o", "GlobalKnownHostsFile=/dev/null",
    "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
    "-o", "LogLevel=ERROR", "-o", "ControlMaster=auto", "-o", "ControlPersist=60",
    "-o", "ControlPath=/opt/munin/data/jobs/ssh/cm-%C",
    "-T", "root@10.77.77.2", "--"]


class Runner:
    """Replies by verb (the word after ``--`` for ssh, the helper's first
    argument for sudo, ``scontrol`` for the enforcement check)."""

    def __init__(self, replies=None, delay: float = 0):
        self.replies = dict(replies or {})
        self.calls: list[tuple[list[str], float]] = []
        self.delay = delay

    @staticmethod
    def verb(argv):
        if argv[0] == "ssh":
            return argv[argv.index("--") + 1]
        if argv[0] == "sudo":
            return argv[3]
        return Path(argv[0]).name

    async def run(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        if self.delay:
            await asyncio.sleep(self.delay)
        r = self.replies.get(self.verb(argv), "")
        if isinstance(r, RunResult):
            return r
        return RunResult(0, r.encode() if isinstance(r, str) else r, b"")


def ssh_jd(runner, **kw) -> SshJobDirs:
    cfg = JobsConfig()
    return SshJobDirs(cfg.root, runner, target=cfg.jobdir_ssh_target, key=cfg.jobdir_ssh_key,
                      known_hosts=cfg.jobdir_ssh_known_hosts, control_dir=cfg.jobdir_ssh_control_dir, **kw)


def run(c):
    return asyncio.run(c)


# ── SshJobDirs: argv ────────────────────────────────────────────────────────

def test_ssh_argv_and_timeout_per_verb():
    r = Runner({"log": b"12\nhello world!", "du": "4096\n", "whereami": "node=sleipnir\nquota=xfs\n"})
    d = ssh_jd(r)
    run(d.create(JID))
    run(d.lease(JID, 61007))
    run(d.reclaim(JID))
    run(d.delete(JID))
    assert run(d.read_log(JID, 0, 12)) == (b"hello world!", 12)
    assert run(d.usage_bytes(JID, "work")) == 4096
    assert run(d.uid_clean(61007)) == (True, "")
    assert run(d.kill_uid(61007)) == (True, "")
    assert run(d.whereami()) == {"node": "sleipnir", "quota": "xfs"}
    # wrapper T + kill grace 2 + ConnectTimeout 10 + margin 3
    assert r.calls == [
        (SSH_PREFIX + ["create", JID], 70), (SSH_PREFIX + ["lease", JID, "61007"], 125),
        (SSH_PREFIX + ["reclaim", JID], 605), (SSH_PREFIX + ["delete", JID], 605),
        (SSH_PREFIX + ["log", JID, "0", "12"], 40), (SSH_PREFIX + ["du", JID, "work"], 305),
        (SSH_PREFIX + ["check", "61007"], 125), (SSH_PREFIX + ["kill", "61007"], 125),
        (SSH_PREFIX + ["whereami"], 40)]


HUGIN_WRAPPER = Path("/home/vi/PycharmProjects/Hugin/scripts/munin-jobs/munin-jobs-node.sh")


def _wrapper_timeouts(text: str) -> tuple[dict[str, int], int]:
    """The verb timeouts and the SIGKILL grace from munin-jobs-node.sh's
    ``case "$verb"`` table (``a|b)   want=N; t=T ;;``) and KILL_GRACE=."""
    import re
    grace = int(re.search(r"^KILL_GRACE=(\d+)$", text, re.M).group(1))
    out: dict[str, int] = {}
    for verbs, t in re.findall(r"^\s+([a-z|]+)\)\s+want=\d+;\s*t=(\d+)\s*;;", text, re.M):
        for v in verbs.split("|"):
            out[v] = int(t)
    out.pop("ping", None)
    return out, grace


def _check_remote_timeouts(remote: dict[str, int], kill_grace: int) -> None:
    # The helper may live T + grace once ssh is connected, and connecting may
    # take ConnectTimeout first: the broker must still be waiting after both.
    assert set(remote) == set(TIMEOUTS)
    for ct in (5, 10, 30):
        d = ssh_jd(Runner(), connect_timeout=ct)
        for v, t in remote.items():
            assert d.timeout(v) > t + kill_grace + ct, (v, ct)


def test_remote_timeouts_stay_under_the_broker_timeouts():
    # The values the broker was built against (Hugin munin-jobs-node.sh).
    assert REMOTE_TIMEOUTS == {"log": 25, "whereami": 25, "create": 55, "lease": 110, "check": 110, "kill": 110,
                               "du": 290, "reclaim": 590, "delete": 590, "gpus": 10}
    assert REMOTE_KILL_GRACE == 2
    _check_remote_timeouts(REMOTE_TIMEOUTS, REMOTE_KILL_GRACE)


@pytest.mark.skipif(not HUGIN_WRAPPER.is_file(), reason="no Hugin checkout beside this one")
def test_remote_timeouts_match_the_hugin_wrapper():
    remote, grace = _wrapper_timeouts(HUGIN_WRAPPER.read_text())
    # A wrapper from before an optional verb (rollout: broker first) may lack
    # it; one that has it must agree on its timeout.
    for v in OPTIONAL_REMOTE_VERBS - set(remote):
        remote[v] = REMOTE_TIMEOUTS[v]
    assert (remote, grace) == (REMOTE_TIMEOUTS, REMOTE_KILL_GRACE), "munin-jobs-node.sh changed: update jobdir.py"
    _check_remote_timeouts(remote, grace)


def test_wrapper_table_parser():
    text = ('KILL_GRACE=3\ncase "$verb" in\n    ping)           want=0; t=0 ;;\n'
            "    log)            want=3; t=20 ;;\n    reclaim|delete) want=1; t=500 ;;\nesac\n")
    assert _wrapper_timeouts(text) == ({"log": 20, "reclaim": 500, "delete": 500}, 3)


def test_ssh_arguments_are_validated_before_anything_runs():
    r = Runner()
    d = ssh_jd(r)
    for bad in ("../etc", "j3f9a0c1b2d4e; id", "J3F9A0C1B2D4E", ""):
        with pytest.raises(ValueError):
            run(d.create(bad))
    with pytest.raises(ValueError):
        run(d.usage_bytes(JID, "in out"))
    with pytest.raises((ValueError, TypeError)):
        run(d.lease(JID, "61001 x"))  # type: ignore[arg-type]
    assert r.calls == []
    with pytest.raises(ValueError, match="ssh target"):
        SshJobDirs("/srv", Runner(), target="root@host -oProxyCommand=x", key="k", known_hosts="h", control_dir="c")
    with pytest.raises(ValueError, match="too long for a unix socket"):
        SshJobDirs("/srv", Runner(), target="root@10.77.77.2", key="k", known_hosts="h", control_dir="/x" * 30)
    # The real path fits (checked against a live sshd: the socket binds).
    SshJobDirs("/srv", Runner(), target="root@10.77.77.2", key="k", known_hosts="h",
               control_dir=JobsConfig().jobdir_ssh_control_dir)


# ── SshJobDirs: exit codes ──────────────────────────────────────────────────

UNREACHABLE = RunResult(255, b"", b"ssh: connect to host 10.77.77.2 port 22: No route to host\n")


@pytest.mark.parametrize("call", [
    lambda d: d.create(JID), lambda d: d.lease(JID, 61001), lambda d: d.reclaim(JID), lambda d: d.delete(JID),
    lambda d: d.read_log(JID, 0, 10), lambda d: d.usage_bytes(JID, "out"), lambda d: d.whereami()])
def test_unreachable_is_an_oserror_for_plain_verbs(call):
    d = ssh_jd(Runner({v: UNREACHABLE for v in TIMEOUTS}))
    with pytest.raises(OSError, match="cannot reach the job node: ssh: connect to host"):
        run(call(d))


def test_unreachable_check_and_kill_are_not_clean():
    d = ssh_jd(Runner({"check": UNREACHABLE, "kill": RunResult(255, b"", b"")}))
    ok, note = run(d.uid_clean(61003))
    assert not ok and note.startswith("ssh: connect to host 10.77.77.2")
    assert run(d.kill_uid(61003)) == (False, "ssh: cannot reach the job node")


def test_helper_and_wrapper_failures_keep_their_codes():
    d = ssh_jd(Runner({
        "create": RunResult(2, b"", b"munin-jobdir: exists\n"),
        "lease": RunResult(3, b"", b"munin-jobs-node: munin-jobdir not installed\n"),
        "check": RunResult(1, b"process left: 4242\n", b""),
        "kill": RunResult(2, b"", b"munin-jobs-node: refused kill\n")}))
    with pytest.raises(OSError, match="create exited 2: munin-jobdir: exists"):
        run(d.create(JID))
    with pytest.raises(OSError, match="lease exited 3: munin-jobs-node: munin-jobdir not installed"):
        run(d.lease(JID, 61001))
    assert run(d.uid_clean(61001)) == (False, "process left: 4242")
    assert run(d.kill_uid(61001)) == (False, "munin-jobs-node: refused kill")


def test_sudo_transport_has_no_unreachable_code():
    # 255 from sudo is just a failure, not "cannot reach".
    d = SudoJobDirs("/srv/munin-jobs", Runner({"create": RunResult(255, b"", b"x")}))
    with pytest.raises(OSError, match="create exited 255"):
        run(d.create(JID))


# ── SshJobDirs: semaphore ───────────────────────────────────────────────────

@pytest.mark.parametrize("parallel", [1, 4])
def test_calls_in_flight_are_bounded(parallel):
    r = Runner({"log": b"0\n"}, delay=0.02)
    d = ssh_jd(r, parallel=parallel)

    async def many():
        await asyncio.gather(*(d.read_log(JID, 0, 10) for _ in range(12)))

    run(many())
    assert len(r.calls) == 12
    assert d.max_in_flight == parallel
    assert d.in_flight == 0


def test_semaphore_survives_a_second_event_loop():
    # The preflight runs in its own asyncio.run before uvicorn's loop.
    r = Runner({"log": b"0\n"}, delay=0.01)
    d = ssh_jd(r, parallel=1)

    async def two():
        await asyncio.gather(d.read_log(JID, 0, 1), d.read_log(JID, 0, 1))

    run(two())
    run(two())
    assert len(r.calls) == 4 and d.max_in_flight == 1


class Gate(Runner):
    """Long verbs (delete, reclaim, du) wait for ``release``; the rest answer
    at once. Records how many long calls were in flight at most."""

    def __init__(self, replies=None):
        super().__init__(replies)
        self.release = asyncio.Event()
        self.long_now = 0
        self.long_max = 0

    async def run(self, argv, timeout):
        if self.verb(argv) in ("delete", "reclaim", "du"):
            self.long_now += 1
            self.long_max = max(self.long_max, self.long_now)
            try:
                await self.release.wait()
            finally:
                self.long_now -= 1
        return await super().run(argv, timeout)


def test_long_calls_leave_a_slot_for_short_ones():
    # LOW 7: slow reclaim/delete/du must not hold every slot, or log reads
    # (retrieval waits 10 s) and the poller's short calls stall behind them.
    r = Gate({"log": b"0\n", "du": b"0\n"})
    d = ssh_jd(r, parallel=4)

    async def scenario():
        longs = [asyncio.ensure_future(d.delete(JID)) for _ in range(3)]
        longs += [asyncio.ensure_future(d.reclaim(JID)), asyncio.ensure_future(d.usage_bytes(JID, "work"))]
        await asyncio.sleep(0.05)
        assert r.long_max == 3                      # parallel - 1
        await asyncio.wait_for(d.read_log(JID, 0, 1), timeout=1)   # not stuck behind them
        r.release.set()
        await asyncio.gather(*longs)

    run(scenario())
    assert r.long_max == 3 and d.in_flight == 0


def test_long_calls_with_one_slot_still_run():
    r = Gate({"du": b"0\n"})
    r.release.set()
    d = ssh_jd(r, parallel=1)

    async def two():
        await asyncio.gather(d.delete(JID), d.reclaim(JID))

    run(two())
    assert r.long_max == 1 and d.in_flight == 0


def test_slow_calls_are_logged(caplog, monkeypatch):
    import munin_jobs.jobdir as jd
    monkeypatch.setattr(jd, "SLOW_CALL_S", 0.01)
    d = ssh_jd(Runner({"log": b"0\n"}, delay=0.03), parallel=2)
    with caplog.at_level("WARNING", logger="munin-jobs"):
        run(d.read_log(JID, 0, 1))
    assert any("munin-jobdir log took" in m for m in caplog.messages)


def test_a_failed_call_releases_its_slot():
    class Boom(Runner):
        async def run(self, argv, timeout):
            raise RuntimeError("runner broke")

    d = ssh_jd(Boom(), parallel=1)
    for _ in range(3):
        with pytest.raises(RuntimeError):
            run(d.create(JID))
    assert d.in_flight == 0


# ── make_jobdirs and config ─────────────────────────────────────────────────

def test_make_jobdirs_picks_the_transport():
    d = make_jobdirs(JobsConfig(), Runner())
    assert isinstance(d, SshJobDirs) and d.target == "root@10.77.77.2" and d.parallel == 4
    s = make_jobdirs(replace(JobsConfig(), jobdir_transport="sudo"), Runner())
    assert type(s) is SudoJobDirs and s.helper == "/usr/local/sbin/munin-jobdir"


def test_config_env_keys(tmp_path):
    env = {"MUNIN_JOBS_CONFIG": str(tmp_path / "none.yml"), "MUNIN_JOBS_JOBDIR_TRANSPORT": "sudo",
           "MUNIN_JOBS_SSH_TARGET": "root@192.0.2.7", "MUNIN_JOBS_SSH_KEY": "/k/id",
           "MUNIN_JOBS_SSH_KNOWN_HOSTS": "/k/kh", "MUNIN_JOBS_REQUIRE_HELPER_MATCH": "0",
           "MUNIN_JOBS_REQUIRE_ENFORCE": "0"}
    c = config_mod.load(env=env)
    assert (c.jobdir_transport, c.jobdir_ssh_target, c.jobdir_ssh_key, c.jobdir_ssh_known_hosts) == \
        ("sudo", "root@192.0.2.7", "/k/id", "/k/kh")
    assert (c.require_helper_match, c.require_enforce) == (False, False)
    d = config_mod.load(env={"MUNIN_JOBS_CONFIG": str(tmp_path / "none.yml")})
    assert (d.jobdir_transport, d.require_helper_match, d.require_enforce) == ("ssh", True, True)
    with pytest.raises(ValueError, match="ssh or sudo"):
        config_mod.load(env={**env, "MUNIN_JOBS_JOBDIR_TRANSPORT": "rsh"})


def test_shipped_yaml_matches_the_defaults():
    c = config_mod.load(str(BACKEND / "config" / "munin-jobs.yml"), env={})
    d = JobsConfig()
    for k in ("jobdir_transport", "jobdir_ssh_target", "jobdir_ssh_key", "jobdir_ssh_known_hosts",
              "jobdir_ssh_control_dir", "jobdir_ssh_parallel", "jobdir_helper_copy", "jobdir_helper"):
        assert getattr(c, k) == getattr(d, k), k


# ── preflight ───────────────────────────────────────────────────────────────

ENFORCED = ("AccountingStorageBackupHost = (null)\n"
            "AccountingStorageEnforce = associations,limits,qos\n"
            "AccountingStorageHost   = hugin\n")


class Env:
    """A broker host where every check passes; tests break one thing."""

    def __init__(self, tmp: Path):
        self.copy = tmp / "munin-jobdir"
        self.copy.write_bytes(HELPER.read_bytes())
        self.key = tmp / "id_munin_jobdir"
        self.key.write_text("not a real key\n")
        self.sha = hashlib.sha256(self.copy.read_bytes()).hexdigest()
        self.cfg = replace(JobsConfig(), jobdir_helper_copy=str(self.copy), jobdir_ssh_key=str(self.key))
        self.whereami = f"node=sleipnir\nquota=xfs\nhelper={self.sha}\n"
        self.scontrol: object = ENFORCED
        self.users = {name: uid for name, uid in self.cfg.pool()}
        self.runner: Runner | None = None

    def lookup(self, name):
        if name not in self.users:
            raise KeyError(name)
        return SimpleNamespace(pw_uid=self.users[name])

    def check(self, **cfg_changes):
        cfg = replace(self.cfg, **cfg_changes)
        self.runner = Runner({"whereami": self.whereami, "scontrol": self.scontrol})
        return run(preflight(cfg, make_jobdirs(cfg, self.runner), self.runner, lookup_user=self.lookup))


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def test_preflight_passes_and_asks_scontrol(env):
    assert env.check() == {"node": "sleipnir", "quota": "xfs", "helper": env.sha}
    assert [Runner.verb(a) for a, _ in env.runner.calls] == ["whereami", "scontrol"]
    assert env.runner.calls[1] == (["/usr/bin/scontrol", "show", "config"], 30)


def test_preflight_refuses_a_different_helper(env):
    env.whereami = "node=sleipnir\nquota=xfs\nhelper=" + "0" * 64 + "\n"
    with pytest.raises(PreflightError, match="not the one this broker was deployed with.*deploy.sh munin-jobs-node"):
        env.check()


def test_preflight_refuses_a_helper_without_a_hash(env):
    env.whereami = "node=sleipnir\nquota=xfs\n"
    with pytest.raises(PreflightError, match="no helper= line.*MUNIN_JOBDIR_SRC"):
        env.check()


def test_preflight_refuses_without_the_reference_copy(env):
    env.copy.unlink()
    with pytest.raises(PreflightError, match="no reference copy.*deploy.sh jobs"):
        env.check()


def test_helper_match_can_be_turned_off_for_a_trial(env, caplog):
    env.whereami = "node=sleipnir\nquota=xfs\nhelper=abc\n"
    assert env.check(require_helper_match=False)["helper"] == "abc"
    assert "UNSAFE" in caplog.text and "MUNIN_JOBS_REQUIRE_HELPER_MATCH" not in caplog.text


@pytest.mark.parametrize("out", [
    "AccountingStorageEnforce = none\n",
    "AccountingStorageEnforce = associations,limits\n",
    "AccountingStorageEnforce = associations,safe\n",
    "AccountingStorageHost = hugin\n",
])
def test_preflight_refuses_without_enforcement(env, out):
    env.scontrol = out
    with pytest.raises(PreflightError, match="does not enforce associations,limits,qos.*MUNIN_JOBS_REQUIRE_ENFORCE=0"):
        env.check()


def test_preflight_accepts_more_enforcement(env):
    env.scontrol = "AccountingStorageEnforce = associations,limits,nojobs,nosteps,qos,safe,wckeys\n"
    env.check()


def test_preflight_refuses_when_scontrol_fails(env):
    env.scontrol = RunResult(1, b"", b"slurm_load_ctl_conf error: Unable to contact slurm controller\n")
    with pytest.raises(PreflightError, match="scontrol show config exited 1"):
        env.check()


def test_enforcement_can_be_turned_off_for_a_trial(env, caplog):
    env.scontrol = "AccountingStorageEnforce = none\n"
    env.check(require_enforce=False)
    assert "UNSAFE: SLURM does not enforce" in caplog.text


def test_enforce_values_parse():
    assert enforce_values(ENFORCED) == {"associations", "limits", "qos"}
    assert enforce_values("") == set()


def test_preflight_refuses_missing_or_renumbered_pool_users(env):
    del env.users["munin-job-032"]
    env.users["munin-job-005"] = 1234
    with pytest.raises(PreflightError, match="munin-job-005 has uid 1234, not 61005; munin-job-032 missing"):
        env.check()
    # No opt-out: sbatch as a missing pool user cannot work anyway.
    with pytest.raises(PreflightError):
        env.check(require_job_node=False, require_quota=False, require_helper_match=False, require_enforce=False)


def test_preflight_refuses_without_the_ssh_key(env):
    env.key.unlink()
    with pytest.raises(PreflightError, match="no ssh key.*MUNIN_JOBS_BROKER_PUBKEY"):
        env.check()
    assert env.runner is None or env.runner.calls == []
    # The sudo transport needs no key.
    env.check(jobdir_transport="sudo")


def test_preflight_unreachable_sleipnir_names_the_fix(env):
    env.whereami = UNREACHABLE
    with pytest.raises(PreflightError, match="whereami failed.*cannot reach the job node.*deploy.sh munin-jobs-node"):
        env.check()


TIMED_OUT = RunResult(-9, b"", b"timeout after 40s")


@pytest.mark.parametrize("reply", [UNREACHABLE, TIMED_OUT], ids=["ssh-255", "timeout"])
def test_preflight_unreachable_sleipnir_is_temporary(env, reply):
    """sleipnir down or not answering at broker start: the unit must retry
    (not exit 2, which RestartPreventExitStatus keeps down for good)."""
    env.whereami = reply
    with pytest.raises(PreflightUnreachable, match="cannot reach the job node"):
        env.check()


@pytest.mark.parametrize("whereami", [
    "node=sleipnir\nquota=xfs\nhelper=" + "0" * 64 + "\n",   # another helper
    None,                                                       # wrong node (set below)
    "node=sleipnir\nquota=none\n",                            # no quota
])
def test_preflight_wrong_but_reachable_is_permanent(env, whereami):
    env.whereami = whereami if whereami is not None else f"node=hugin\nquota=xfs\nhelper={env.sha}\n"
    with pytest.raises(PreflightError) as e:
        env.check()
    assert not isinstance(e.value, PreflightUnreachable)


def test_preflight_scontrol_missing_is_a_clean_refusal(env):
    class Missing(Runner):
        async def run(self, argv, timeout):
            if Runner.verb(argv) == "scontrol":
                raise FileNotFoundError(2, "No such file or directory", argv[0])
            return await super().run(argv, timeout)
    cfg = env.cfg
    r = Missing({"whereami": env.whereami})
    with pytest.raises(PreflightError, match="scontrol.*/usr/bin/scontrol"):
        run(preflight(cfg, make_jobdirs(cfg, r), r, lookup_user=env.lookup))


@pytest.mark.parametrize("exc,code", [("unreachable", 75), ("refused", 2)])
def test_main_exit_code_lets_systemd_retry_only_when_unreachable(monkeypatch, caplog, exc, code):
    from munin_jobs import __main__ as entry

    def build(args):
        raise (PreflightUnreachable("cannot reach the job node") if exc == "unreachable"
               else PreflightError("helper mismatch"))
    monkeypatch.setattr(entry, "build", build)
    assert entry.main(["serve"]) == code
    assert ("will retry" in caplog.text) == (exc == "unreachable")


def test_unit_retries_every_exit_but_2():
    unit = (BACKEND / "config" / "munin-jobs.service").read_text()
    assert "Restart=on-failure" in unit and "RestartPreventExitStatus=2\n" in unit


# ── shell: deploy.sh, sudoers, the helper ───────────────────────────────────

def _bash(script: str, **env) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", **env})


def _funcs(*names: str) -> str:
    """The named functions of deploy.sh, as source text (deploy.sh itself
    acts on its arguments when sourced)."""
    text = DEPLOY.read_text()
    out = []
    for n in names:
        start = text.index(f"\n{n}() {{\n") + 1
        out.append(text[start:text.index("\n}\n", start) + 3])
    return "".join(out)


def test_deploy_sh_parses():
    r = _bash(f"bash -n {DEPLOY}")
    assert r.returncode == 0, r.stderr


def test_deploy_usage_mentions_the_cluster_order():
    text = DEPLOY.read_text()
    head = text[:text.index("set -e\n")]
    assert "munin-jobs (uid/gid 61000)" in head and "MUNIN-JOBS-RUNBOOK.md" in head
    assert "\u2014" not in text[text.index("# jobs: the Munin jobs broker"):text.index("# munin-code:")]


@pytest.mark.parametrize("transport", ["ssh", "sudo"])
def test_sudoers_rendering(tmp_path, transport):
    tpl = BACKEND / "config" / "sudoers.d" / "munin-jobs.template"
    r = _bash(f"JOBS_USER=munin-jobs\n{_funcs('jobs_render_sudoers')}\n"
              f"jobs_render_sudoers {transport} munin-job-001,munin-job-002 < {tpl}")
    assert r.returncode == 0, r.stderr
    rules = [ln for ln in r.stdout.splitlines() if ln and not ln.startswith("#")]
    assert "@" not in r.stdout.replace("munin-jobs-broker@", "")
    assert ("munin-jobs ALL=(MUNIN_JOB_POOL) NOPASSWD: MUNIN_JOBS_SBATCH, MUNIN_JOBS_SCANCEL") in rules
    has_dir = any("munin-jobdir" in ln for ln in rules)
    assert has_dir == (transport == "sudo")
    if transport == "sudo":
        assert "munin-jobs ALL=(root) NOPASSWD: MUNIN_JOBS_DIR" in rules
    # The explanation stays whole in both renderings.
    assert "Lines ending in the SUDO_ONLY tag" in r.stdout
    visudo = shutil.which("visudo") or ("/usr/sbin/visudo" if Path("/usr/sbin/visudo").exists() else None)
    if visudo:
        f = tmp_path / "munin-jobs"
        f.write_text(r.stdout)
        v = subprocess.run([visudo, "-cf", str(f)], capture_output=True, text=True)
        assert v.returncode == 0, v.stdout + v.stderr


@pytest.mark.parametrize("line,want", [
    ("", "ssh"), ("MUNIN_JOBS_JOBDIR_TRANSPORT=sudo", "sudo"),
    ('MUNIN_JOBS_JOBDIR_TRANSPORT="ssh"', "ssh"), ("OTHER=1", "ssh")])
def test_deploy_reads_the_transport_from_cluster_env(tmp_path, line, want):
    ce = tmp_path / "cluster.env"
    ce.write_text(line + "\n")
    r = _bash(f"{_funcs('clusterenv_get', 'jobs_transport')}\njobs_transport", HUGIN_ENV=str(ce))
    assert r.stdout.strip() == want, r.stderr


@pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="ssh-keygen not installed")
@pytest.mark.parametrize("hashed", [False, True])
def test_deploy_pins_sleipnir_from_roots_known_hosts(tmp_path, hashed):
    keys = {}
    for t in ("ed25519", "ecdsa"):
        subprocess.run(["ssh-keygen", "-q", "-t", t, "-N", "", "-f", str(tmp_path / t)], check=True)
        keys[t] = (tmp_path / f"{t}.pub").read_text().split()[:2]
    kh = tmp_path / "known_hosts"
    kh.write_text(f"192.0.2.1 {' '.join(keys['ed25519'])}\n"
                  f"sleipnir {' '.join(keys['ecdsa'])}\n"
                  f"sleipnir {' '.join(keys['ed25519'])}\n")
    if hashed:
        subprocess.run(["ssh-keygen", "-q", "-H", "-f", str(kh)], check=True, capture_output=True)
        assert "sleipnir" not in kh.read_text()
    r = _bash(f"JOBS_SSH_HOST=10.77.77.2\n{_funcs('jobs_known_host_line')}\njobs_known_host_line",
              JOBS_ROOT_KNOWN_HOSTS=str(kh))
    assert r.stdout.strip() == f"10.77.77.2 {' '.join(keys['ed25519'])}", r.stderr
    kh.write_text(f"192.0.2.1 {' '.join(keys['ed25519'])}\n")
    r = _bash(f"JOBS_SSH_HOST=10.77.77.2\n{_funcs('jobs_known_host_line')}\njobs_known_host_line",
              JOBS_ROOT_KNOWN_HOSTS=str(kh))
    assert r.returncode == 0 and r.stdout == ""


@pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="ssh-keygen not installed")
def test_deploy_checks_the_pinned_key_against_the_expected_fingerprint(tmp_path):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "k")], check=True)
    pub = " ".join((tmp_path / "k.pub").read_text().split()[:2])
    fp = subprocess.run(["ssh-keygen", "-lf", str(tmp_path / "k.pub")], capture_output=True, text=True).stdout.split()[1]
    ce = tmp_path / "cluster.env"
    funcs = _funcs('clusterenv_get', 'jobs_check_host_fp')
    ce.write_text(f"JOBS_SSH_HOSTKEY_FP={fp}\n")
    r = _bash(f"{funcs}\njobs_check_host_fp '10.77.77.2 {pub}'", HUGIN_ENV=str(ce))
    assert r.returncode == 0 and "matches" in r.stdout, r.stdout + r.stderr
    ce.write_text("JOBS_SSH_HOSTKEY_FP=SHA256:notthisone\n")
    r = _bash(f"{funcs}\njobs_check_host_fp '10.77.77.2 {pub}'", HUGIN_ENV=str(ce))
    assert r.returncode == 1 and "nothing pinned" in r.stdout
    ce.write_text("")
    r = _bash(f"{funcs}\njobs_check_host_fp '10.77.77.2 {pub}'", HUGIN_ENV=str(ce))
    assert r.returncode == 0 and r.stdout == ""


def test_helper_parses():
    r = _bash(f"bash -n {HELPER}")
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(not shutil.which("findmnt") or not shutil.which("sha256sum"), reason="needs util-linux, coreutils")
def test_helper_whereami_prints_its_own_hash(tmp_path):
    """whereami as far as it runs without root: a copy with the root check
    dropped and ROOT pointing at a scratch directory. The hash is of the copy
    itself, which is the point: the line hashes whatever file runs."""
    root = tmp_path / "root"
    root.mkdir()
    text = HELPER.read_text()
    assert '[ "$(id -u)" = 0 ] || die "must run as root"\n' in text and "\nROOT=/srv/munin-jobs\n" in text
    text = text.replace('[ "$(id -u)" = 0 ] || die "must run as root"\n', "")
    text = text.replace("\nROOT=/srv/munin-jobs\n", f"\nROOT={root}\n")
    copy = tmp_path / "bin" / "munin-jobdir"
    copy.parent.mkdir()
    copy.write_text(text)
    copy.chmod(0o755)
    link = tmp_path / "via-link"
    link.symlink_to(copy)
    want = hashlib.sha256(copy.read_bytes()).hexdigest()
    for path in (copy, link):
        r = subprocess.run([str(path), "whereami"], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        lines = dict(ln.split("=", 1) for ln in r.stdout.splitlines())
        assert set(lines) == {"node", "quota", "helper"}
        assert lines["helper"] == want
        assert lines["quota"] in ("xfs", "ext4", "none")


def _stub(bindir: Path, name: str, body: str) -> None:
    p = bindir / name
    p.write_text("#!/bin/bash\n" + body)
    p.chmod(0o755)


def _deploy_jobs_script(tmp_path, case, backend, fail_on=None, entry="deploy_jobs"):
    """deploy_jobs with DRY_RUN=1 against scratch paths and stubbed id/getent
    (and, with ``fail_on``, a ``run`` that fails on the step containing that
    text, to play a step that breaks)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    passwd = {"fresh": "", "renumber": "munin-jobs:x:998:997::/nonexistent:/usr/sbin/nologin",
              "clash": "someone:x:61000:61000::/home/someone:/bin/bash",
              "sudo": "munin-jobs:x:61000:61000::/nonexistent:/usr/sbin/nologin"}[case]
    group = {"fresh": "", "renumber": "munin-jobs:x:997:", "clash": "someone:x:61000:",
             "sudo": "munin-jobs:x:61000:"}[case]
    (tmp_path / "passwd").write_text(passwd + "\n")
    (tmp_path / "group").write_text(group + "\n")
    _stub(bindir, "getent", f'''db=$1; key=$2
f={tmp_path}/$db
while IFS=: read -r n x i rest; do
  [ -n "$n" ] || continue
  if [ "$n" = "$key" ] || [ "$i" = "$key" ]; then echo "$n:$x:$i:$rest"; exit 0; fi
done < "$f"
exit 2
''')
    _stub(bindir, "id", f'''[ "$1" = -u ] && shift && q=u
line=$(getent passwd "$1") || exit 1
[ "$q" = u ] && echo "$line" | cut -d: -f3
exit 0
''')
    ce = tmp_path / "cluster.env"
    ce.write_text(("JOBS_BACKEND=fake\n" if backend == "fake" else "")
                  + ("MUNIN_JOBS_JOBDIR_TRANSPORT=sudo\n" if case == "sudo" else ""))
    opt = tmp_path / "opt"
    fail = ""
    if fail_on:
        fail = (f'\nrun() {{ echo "  [dry-run] $*"; case "$*" in *"{fail_on}"*) return 1 ;; esac; }}\n')
    script = (
        f"set -e\nDRY_RUN=1\nREPO_DIR={BACKEND}\nMUNIN_ROOT={opt}\nMUNIN_DATA={opt}/data\nMUNIN_CONFIG={opt}/config\n"
        f"SYSTEMD_DIR={tmp_path}/systemd\nHUGIN_ENV={ce}\nJOBS_ROOT_KNOWN_HOSTS={tmp_path}/none\n"
        + "\n".join(ln for ln in DEPLOY.read_text().splitlines() if ln.startswith(("JOBS_USER=", "JOBS_UID=",
                    "JOBS_SSH_HOST=", "JOBS_SSH_DIR=", "JOBS_SSH_KEY=", "JOBS_SSH_COMMENT=")))
        + "\n" + _funcs("run", "need_file", "clusterenv_get", "jobs_transport", "jobs_user", "jobs_restart_if_stopped",
                        "jobs_ssh", "jobs_known_host_line", "jobs_check_host_fp", "deploy_jobs",
                        "deploy_jobs_key")
        + fail + f"\n{entry}\n")
    r = _bash(script, PATH=f"{bindir}:/usr/bin:/bin")
    assert not opt.exists(), "a dry run must not create anything"
    return r, opt


@pytest.mark.parametrize("case", ["fresh", "sudo"])
def test_deploy_jobs_key_makes_the_key_with_the_preview_on(tmp_path, case):
    """jobs-key: the broker key and the host key pin while JOBS_BACKEND=fake
    stays, the broker untouched; it needs the 61000 user from deploy.sh jobs."""
    r, _ = _deploy_jobs_script(tmp_path, case, "fake", entry="deploy_jobs_key")
    out = r.stdout
    if case == "fresh":
        assert r.returncode == 1 and "run 'sudo ./deploy.sh jobs' first" in out
        return
    assert r.returncode == 0, out + r.stderr
    assert "ssh-keygen -q -t ed25519" in out and "would ssh-keyscan 10.77.77.2" in out
    assert "systemctl" not in out and "usermod" not in out


@pytest.mark.parametrize("backend", ["fake", "slurm"])
@pytest.mark.parametrize("case", ["fresh", "renumber", "clash", "sudo"])
def test_deploy_jobs_dry_run(tmp_path, case, backend):
    """What deploy_jobs would run, never anything real."""
    r, opt = _deploy_jobs_script(tmp_path, case, backend)
    out = r.stdout
    if case == "clash":
        assert r.returncode == 1 and "uid 61000 belongs to 'someone'" in out
        return
    assert r.returncode == 0, out + r.stderr
    if case == "fresh":
        assert "[dry-run] groupadd -g 61000 munin-jobs" in out
        assert "[dry-run] useradd --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin -u 61000 -g munin-jobs munin-jobs" in out
    if case == "renumber":
        i = out.index("systemctl stop munin-jobs.service")
        assert i < out.index("groupmod -g 61000 munin-jobs") < out.index("usermod -u 61000 -g 61000 munin-jobs")
        assert f"chown -R --no-dereference munin-jobs:munin-jobs {opt}/data/jobs" not in out  # does not exist yet
        # It got to its own restart: no second start from the failure trap.
        assert "systemctl start munin-jobs.service" not in out
    assert f"install -m 0644 -o root -g root {BACKEND}/scripts/munin-jobdir {opt}/services/jobs/munin-jobdir" in out
    if backend == "fake":
        # The preview needs nothing of sleipnir: no key, no host key pin, and
        # whatever munin-jobdir this host has stays.
        assert "JOBS_BACKEND=fake: preview mode" in out
        assert "ssh-keygen" not in out and "ssh-keyscan" not in out and "known_hosts" not in out
        assert "/usr/local/sbin/munin-jobdir" not in out
        assert "MUNIN_JOBS_BROKER_PUBKEY" not in out
        return
    assert "JOBS_BACKEND=fake: preview mode" not in out
    if case == "sudo":
        assert f"install -m 0755 -o root -g root {BACKEND}/scripts/munin-jobdir /usr/local/sbin/munin-jobdir" in out
        assert "ssh-keygen" not in out
    else:
        # Where this host has a /usr/local/sbin/munin-jobdir (an earlier
        # sudo-transport install), deploy removes it: that is the only mention.
        rest = out.replace("removing the old /usr/local/sbin/munin-jobdir", "")
        rest = rest.replace("[dry-run] rm -f /usr/local/sbin/munin-jobdir", "")
        assert "/usr/local/sbin/munin-jobdir" not in rest
        assert f"ssh-keygen -q -t ed25519 -N '' -C munin-jobs-broker@hugin -f {opt}/data/jobs/ssh/id_munin_jobdir" in out
        assert "would ssh-keyscan 10.77.77.2" in out
        assert f"install -d -m 0700 -o munin-jobs -g munin-jobs {opt}/data/jobs/ssh" in out


@pytest.mark.parametrize("step", ["pip install", "rsync -a", "systemctl daemon-reload"])
def test_deploy_jobs_restarts_the_broker_it_stopped_when_a_later_step_fails(tmp_path, step):
    r, _ = _deploy_jobs_script(tmp_path, "renumber", "slurm", fail_on=step)
    out = r.stdout
    assert r.returncode != 0
    i = out.index("systemctl stop munin-jobs.service")
    assert i < out.index(step) < out.index("[dry-run] systemctl start munin-jobs.service")
    assert "starting the broker again" in out


def test_deploy_jobs_failure_before_any_stop_starts_nothing(tmp_path):
    r, _ = _deploy_jobs_script(tmp_path, "sudo", "slurm", fail_on="pip install")
    assert r.returncode != 0
    assert "systemctl start" not in r.stdout and "systemctl stop" not in r.stdout
