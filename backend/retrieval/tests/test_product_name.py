"""The assistant under another name (docs/PRODUCT-NAME.md): prompts, tools, answers.

The name is read once at the start, so each case is a process of its own.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
ROOT = Path("/repo") if Path("/repo/shared").is_dir() else HERE.parents[1]

# Everything with the name in it that reaches the model or a person.
DUMP = """
import json, sys
import action_store, capabilities, own_model, personas, site_config
from mcp.schemas import MCP_TOOLS
import mcp.tools.faq
personas.load_personas()
print("@@@" + json.dumps({
    "prompts": personas._personas, "shown": personas.public_personas(), "tools": MCP_TOOLS,
    "capabilities": capabilities.build_capabilities_block(), "faq": sys.modules["mcp.tools.faq"]._load_topics(),
    "sentences": [action_store.NOTICE, action_store.LOST, own_model.UNAVAILABLE],
    "agent": [site_config.bot_user_agent(kind=k) for k in ("api", "web", "browser")]}, default=str))
"""
FILES = {"PERSONAS_DIR": str(ROOT / "shared/personas"), "FAQ_PATH": str(ROOT / "backend/config/faq.yml")}


def run(code, **env):
    return subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(HERE), **FILES, **env})


def dump(**env):
    r = run(DUMP, **env)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.split("@@@", 1)[1])


@pytest.fixture(scope="module")
def munin():
    return dump(MUNIN_PRODUCT_NAME="", MUNIN_BOT_NAME="")


@pytest.fixture(scope="module")
def ada():
    return dump(MUNIN_PRODUCT_NAME="Ada Lab", MUNIN_BOT_NAME="AdaBot")


def test_without_a_name_it_is_munin(munin):
    text = json.dumps(munin)
    assert "{{MUNIN" not in text and "{{ MUNIN" not in text
    assert text.count("Munin") > 20
    assert '"name": "Munin"' in json.dumps(munin["shown"])
    assert munin["agent"][0].startswith("MuninBot/1.0")


def test_another_name_replaces_every_munin(ada):
    assert "{{MUNIN" not in json.dumps(ada)
    for part, value in ada.items():
        found = re.findall(r".{0,40}\bMunin.{0,40}", json.dumps(value))
        assert not found, (part, found)
        assert ("AdaBot" if part == "agent" else "Ada Lab") in json.dumps(value), part


def test_nothing_else_changes(munin, ada):
    assert list(munin["tools"]) == list(ada["tools"])
    as_ada = json.dumps(munin).replace("MuninBot", "AdaBot").replace("Munin", "Ada Lab")
    assert json.loads(as_ada) == ada


def test_an_author_with_a_word_of_the_name_is_still_checked():
    # A group is often called after its leader, who is also cited most.
    code = "from science_checks import audit_citation_claims_in_content as a; print(a('Meiler et al. (2031) showed this.', [{'result': 'nothing'}])[1:])"
    for name in ("", "Meiler Lab", "Meiler"):
        r = run(code, MUNIN_PRODUCT_NAME=name)
        assert r.stdout.splitlines()[-1:] == ["(['Meiler'], 0)"], (name, r.stdout, r.stderr[-2000:])


@pytest.mark.parametrize("env,said", [
    ({"MUNIN_PRODUCT_NAME": "<b>Ada</b>"}, "MUNIN_PRODUCT_NAME: '<b>Ada</b>' cannot be used."),
    ({"MUNIN_BOT_NAME": "Ada Bot\n"}, None), ({"MUNIN_BOT_NAME": "Ada (x)"}, "MUNIN_BOT_NAME"),
    ({"MUNIN_ACCENT_DARK": "#123456"}, "MUNIN_ACCENT_DARK and MUNIN_ACCENT_LIGHT belong together"),
])
def test_a_bad_value_stops_the_start_with_a_sentence(env, said):
    r = run("import site_config", **env)
    assert r.returncode == 1 and "Traceback" not in r.stderr and (said or "MUNIN_BOT_NAME") in r.stderr
