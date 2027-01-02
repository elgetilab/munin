"""backend/deploy.sh on a cluster without the corpus pack: docker compose has to read
no-corpus.yml too, or the paper pipeline is mounted and the image has the Sci-Hub code.
Only dry runs, with a docker that does nothing.
"""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
KEYS = "MUNIN_DOMAIN=lab.example\nMUNIN_CLUSTER_NAME=c\nNEO4J_PASSWORD=x\nSEARXNG_SECRET=x\n"
LINE = "COMPOSE_FILE=docker-compose.yml:no-corpus.yml"


def plan(tmp_path, mode, settings):
    env = tmp_path / "cluster.env"
    env.write_text(KEYS + settings)
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\nexit 1\n")
    docker.chmod(0o755)
    r = subprocess.run(["bash", str(ROOT / "backend/deploy.sh"), "--dry-run", mode],
                       env={**os.environ, "HUGIN_ENV": str(env), "PATH": f"{tmp_path}:{os.environ['PATH']}"},
                       capture_output=True, text=True)
    return r.stdout


@pytest.mark.parametrize("settings", ["", "MUNIN_PACKS=corpus,science\n", "MUNIN_PACKS='corpus'\n"])
def test_with_the_corpus_nothing_changes(tmp_path, settings):
    out = plan(tmp_path, "compose", settings)
    assert "/docker/docker-compose.yml" in out
    assert "no-corpus.yml" not in out


@pytest.mark.parametrize("mode", ["compose", "retrieval"])
@pytest.mark.parametrize("packs", ["", "none", "science"])
def test_without_the_corpus_the_overlay_is_installed(tmp_path, mode, packs):
    out = plan(tmp_path, mode, f"MUNIN_PACKS={packs}\n{LINE}\n")
    assert "docker/no-corpus.yml /opt/munin/docker/no-corpus.yml" in out
    assert "[ERROR]" not in out


@pytest.mark.parametrize("compose_file", ["", "COMPOSE_FILE=docker-compose.yml\n"])
def test_a_missing_line_is_an_error(tmp_path, compose_file):
    out = plan(tmp_path, "retrieval", f"MUNIN_PACKS=science\n{compose_file}")
    assert "[ERROR]" in out and LINE in out
    assert out.index("[ERROR]") < out.index("[retrieval]")


def test_the_pipeline_is_not_installed(tmp_path):
    assert "nothing to install" in plan(tmp_path, "pipeline", f"MUNIN_PACKS=none\n{LINE}\n")
