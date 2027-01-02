"""The gateway under another name (docs/PRODUCT-NAME.md). The name is read once at the
start, so each case is a process of its own. That publish.sh writes the same page is in
scripts/tests/test_product_name.py."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

GATEWAY = Path(__file__).resolve().parent.parent
START = """
import json, sys
from pathlib import Path
import host_page
host_page.ROOT = Path(sys.argv[1])
import main
main.init_db()
"""
FACTS = """
m = {"model": "x", "display": "X", "requests": 1, "deep_research_jobs": 0, "hosted_by": None,
     "first_use": "2026-10-01T00:00:00+00:00", "last_use": "2026-10-02T00:00:00+00:00"}
print("@@@" + json.dumps({"reduced": main.REDUCED_NOTE, "statement": main.build_statement([m], {})}))
"""


def run(tmp_path, code, **env):
    return subprocess.run([sys.executable, "-c", START + code, str(tmp_path)], cwd=GATEWAY, capture_output=True, text=True, env={
        "PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", ""), "DB_PATH": str(tmp_path / "g.db"),
        "QUOTAS_PATH": str(tmp_path / "q.yml"), "MUNIN_CODE_MIRROR_DISABLED": "1", "USER_BLOCKS_SYNC_DISABLED": "1", **env})


def facts(tmp_path, **env):
    r = run(tmp_path, FACTS, **env)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.split("@@@", 1)[1])


def test_the_sentences(tmp_path):
    ada, munin = facts(tmp_path, MUNIN_PRODUCT_NAME="Ada Lab"), facts(tmp_path)
    assert ada["reduced"] == munin["reduced"].replace("Munin", "Ada Lab") and "Munin" in munin["reduced"]
    # The paper that is cited is Munin's, and the statement says why.
    assert ada["statement"]["methods"].startswith("We used Ada Lab, an assistant based on Munin (Fischer et al., 2026), between")
    assert ada["statement"]["acknowledgment"] == ""
    assert munin["statement"]["methods"].startswith("We used Munin, ") and "based on" not in munin["statement"]["methods"]
    host = facts(tmp_path, MUNIN_PRODUCT_NAME="Ada Lab", MUNIN_HOST_LINE="the assistant of Ada's lab")
    assert host["statement"]["methods"].startswith("We used Ada Lab, the assistant of Ada's lab based on Munin (")


def test_in_a_host_the_logo_file_has_to_be_there(tmp_path):
    embedded = {"MUNIN_EMBEDDED": "1", "MUNIN_LOGO": "ada.svg", "MUNIN_HOST_TOKEN": "h" * 32, "MUNIN_GATEWAY_TOKEN": "g" * 32,
                "KB_GATE_TOKEN": "k" * 32, "MUNIN_HOST_ORIGIN": "https://h.example.org", "MUNIN_PUBLIC_URL": "https://h.example.org/munin"}
    r = run(tmp_path, "", **embedded)
    assert r.returncode == 1 and "there is no file ada.svg in MUNIN_BRAND_DIR." in r.stderr and "Traceback" not in r.stderr
    (tmp_path / "brand").mkdir()
    (tmp_path / "brand/ada.svg").write_text("<svg/>")
    r = run(tmp_path, "print('started')", **embedded)
    assert r.stdout.strip() == "started", r.stderr


@pytest.mark.parametrize("env,name", [({"MUNIN_PRODUCT_NAME": "<i>"}, "MUNIN_PRODUCT_NAME"), ({"MUNIN_PRIVACY_URL": "javascript:x"}, "MUNIN_PRIVACY_URL")])
def test_a_bad_value_stops_the_start(tmp_path, env, name):
    r = run(tmp_path, "", **env)
    assert r.returncode == 1 and r.stderr.startswith(f"{name}:") and "Traceback" not in r.stderr
