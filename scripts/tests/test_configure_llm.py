"""configure.sh says whose model it is when that model needs a key (LLM_HOSTED)."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("options, hosted", [
    ([], None), (["--llm-own"], None),
    (["--llm-api-key", "k"], "1"), (["--llm-api-key", "k", "--llm-own"], "0"), (["--llm-own", "--llm-api-key", "k"], "0")])
@pytest.mark.parametrize("mode", ["all", "backend"])
def test_with_a_key_it_says_who_runs_the_model(tmp_path, options, hosted, mode):
    for f in ("scripts/configure.sh", "frontend/config/quotas.yml.example", "frontend/auth/whitelist.csv.example",
              "shared/config/contributors.yml.example"):
        if (ROOT / f).exists():
            (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / f, tmp_path / f)
    r = subprocess.run(["bash", "scripts/configure.sh", "--non-interactive", "--mode", mode, "--domain", "localhost" if mode == "all" else "lab.example",
                        "--admin-email", "me@lab.example", "--llm-url", "https://api.example.org", "--llm-model", "m", *options],
                       cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    env = dict(re.findall(r"^([A-Z0-9_]+)=(.*)$", (tmp_path / ".env").read_text(), re.M))
    assert env.get("LLM_HOSTED") == hosted
    assert env["NEO4J_PASSWORD"] and env["LLM_BASE_URL"] == "https://api.example.org"
