"""munin-jobdir's per-job scratch dir (tmp/, mounted as /tmp in the job):
a fresh one at every lease, gone after reclaim. The helper runs here as a
copy with stubs for the root-only tools (id, chown, install -o, getent,
pgrep, findmnt), so the file layout is real and nothing needs root."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[2] / "scripts" / "munin-jobdir"
JID = "j3f9a0c1b2d4e"

STUBS = {
    "id": '#!/bin/bash\ncase "$1" in -u) echo 0 ;; -g) echo 61007 ;; *) /usr/bin/id "$@" ;; esac\n',
    # like coreutils: a numeric owner with an empty group ("61031:") is an
    # "invalid spec" (found on sleipnir 2026-12-21, step 10)
    "chown": ('#!/bin/bash\nfor a in "$@"; do case "$a" in [0-9]*:) echo "chown: invalid spec: $a" >&2; exit 1 ;; esac; done\n'
              'echo "chown $*" >> "$STUB_LOG"\n'),
    "getent": '#!/bin/bash\necho "munin-job-007:x:61007:61007::/nonexistent:/usr/sbin/nologin"\n',
    "pgrep": "#!/bin/bash\nexit 1\n",
    # a file system without project quotas: quota_mode says none, project() does nothing
    "findmnt": '#!/bin/bash\ncase "$*" in *TARGET*) echo /fake ;; *FSTYPE*) echo tmpfs ;; esac\n',
    # install -o/-g need root: drop them, keep the rest (mode, -d, paths).
    "install": ('#!/bin/bash\nargs=()\nwhile [ $# -gt 0 ]; do\n'
                '  case "$1" in -o|-g) echo "install $1 $2" >> "$STUB_LOG"; shift 2 ;; *) args+=("$1"); shift ;; esac\n'
                'done\nexec /usr/bin/install "${args[@]}"\n'),
}


@pytest.fixture
def helper(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in STUBS.items():
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    src = HELPER.read_text()
    assert "\nexport PATH=/usr/sbin:/usr/bin:/sbin:/bin\n" in src and "\nROOT=/srv/munin-jobs\n" in src
    src = src.replace("\nexport PATH=/usr/sbin:/usr/bin:/sbin:/bin\n", f"\nexport PATH={stubs}:/usr/sbin:/usr/bin:/sbin:/bin\n")
    src = src.replace("\nROOT=/srv/munin-jobs\n", f"\nROOT={root}\n")
    h = tmp_path / "munin-jobdir"
    h.write_text(src)
    h.chmod(0o755)
    log = tmp_path / "stub.log"

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(h), *args], env={"STUB_LOG": str(log), "PATH": "/usr/bin:/bin"},
                              capture_output=True, text=True, timeout=30)
    run.root = root
    run.log = log
    return run


def _prepare(helper) -> Path:
    r = helper("create", JID)
    assert r.returncode == 0, r.stderr
    d = helper.root / JID
    (d / "job.sh").write_text("#!/bin/bash\n")
    (d / "job.json").write_text("{}\n")
    return d


def test_lease_makes_a_private_scratch_dir_for_the_uid(helper):
    d = _prepare(helper)
    assert not (d / "tmp").exists()
    r = helper("lease", JID, "61007")
    assert r.returncode == 0, r.stderr
    assert (d / "tmp").is_dir() and not (d / "tmp").is_symlink()
    assert oct((d / "tmp").stat().st_mode & 0o777) == "0o700"
    assert "install -o 61007" in helper.log.read_text()


def test_reclaim_deletes_the_scratch_and_a_new_lease_starts_empty(helper):
    d = _prepare(helper)
    assert helper("lease", JID, "61007").returncode == 0
    (d / "tmp" / "matplotlib").mkdir()
    (d / "tmp" / "big.bin").write_bytes(b"x" * 1000)
    r = helper("reclaim", JID)
    assert r.returncode == 0, r.stderr
    assert not (d / "tmp").exists()
    assert {p.name for p in d.iterdir()} >= {"in", "work", "out"}
    # a requeued job is leased again: fresh, empty scratch
    os.chmod(d, 0o700)
    assert helper("lease", JID, "61007").returncode == 0
    assert list((d / "tmp").iterdir()) == []


def test_lease_replaces_a_stale_scratch(helper):
    d = _prepare(helper)
    (d / "tmp").mkdir()
    (d / "tmp" / "old").write_text("left over")
    assert helper("lease", JID, "61007").returncode == 0
    assert list((d / "tmp").iterdir()) == []


def test_scratch_symlink_is_refused(helper, tmp_path):
    d = _prepare(helper)
    (d / "tmp").symlink_to(tmp_path)
    r = helper("lease", JID, "61007")
    assert r.returncode == 2 and "tmp is a symlink" in r.stderr
    assert tmp_path.exists()
