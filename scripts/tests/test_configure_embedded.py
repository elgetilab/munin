"""configure.sh --embedded takes the addresses the gateway takes, and builds the page."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "frontend/gateway"))
import host_login  # noqa: E402
import host_page  # noqa: E402


@pytest.fixture
def configure(tmp_path):
    for f in ("scripts/configure.sh", "frontend/config/quotas.yml.example", "shared/config/contributors.yml.example"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / f, tmp_path / f)

    def run(url):
        r = subprocess.run(["bash", "scripts/configure.sh", "--non-interactive", "--mode", "all", "--embedded", url,
                            "--llm-url", "http://gpu:8000", "--llm-model", "m"],
                           cwd=tmp_path, capture_output=True, text=True)
        env = tmp_path / ".env"
        return r, dict(re.findall(r"^([A-Z_]+)=(.*)$", env.read_text(), re.M)) if env.exists() else None
    return run


@pytest.mark.parametrize("url, base", [
    ("https://lab.example.edu/munin", "/munin/"), ("http://lab.example.edu:8080/apps/ai.v2/", "/apps/ai.v2/"),
    ("https://Lab.example.edu/~m/_x-y", "/~m/_x-y/"),
    # Only a whole first part is one of Munin's own.
    ("https://lab.example.edu/apis", "/apis/"), ("https://lab.example.edu/apps/api", "/apps/api/")])
def test_the_gateway_starts_with_what_it_writes(configure, url, base):
    r, env = configure(url)
    assert r.returncode == 0, r.stderr
    assert host_login.load(env).base == base
    assert "webui" in env["COMPOSE_PROFILES"].split(",")
    assert env["COMPOSE_FILE"].endswith(":frontend/embedded.yml")


@pytest.mark.parametrize("url", [
    "https://lab.example.edu", "https://lab.example.edu/", "https://lab.example.edu//munin", "https://lab.example.edu/munin//",
    "https://lab.example.edu/a/../b", "https://lab.example.edu/./munin", "https://lab.example.edu/mu nin",
    'https://lab.example.edu/mu"nin', "https://lab.example.edu/m%75nin", "lab.example.edu/munin"])
def test_both_refuse(configure, url):
    r, env = configure(url)
    assert r.returncode != 0 and env is None and "--embedded needs" in r.stderr
    with pytest.raises(ValueError, match="MUNIN_PUBLIC_URL"):
        host_login._base(url, frozenset({"https://lab.example.edu"}))


def test_both_refuse_munins_own_addresses(configure):
    assert host_page.OWN == set("api c shared paper knowledge compute jobs demo auth host assets vad icons brand".split())
    for name in host_page.OWN:
        url = f"https://lab.example.edu/{name}/x" if name == "api" else f"https://lab.example.edu/{name}"
        r, env = configure(url)
        assert r.returncode != 0 and env is None and f"does not begin with /{name}," in r.stderr, name
        with pytest.raises(ValueError, match=f"must not begin with /{name},"):
            host_login._base(url, frozenset({"https://lab.example.edu"}))
