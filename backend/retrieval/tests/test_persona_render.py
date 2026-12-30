"""Persona placeholders render back to the measured prompts.

The persona files carry {{MUNIN_CLUSTER_NAME}}, {{MUNIN_PUBLIC_URL}} and
{{MUNIN_PUBLIC_HOST}} instead of the reference deployment's values. With the
reference env, rendering must reproduce the prompts every published number was
measured with, byte for byte: the hashes below are of the persona JSON before
the placeholders went in (2026-10-04), with the complete prompt in
`params.system`. The core rules now live in core_prompt.txt and are joined in
first, so a change there changes all three hashes. If you change a persona or
the core on purpose, update the hashes in the same commit and say so.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import personas  # noqa: E402
import site_config  # noqa: E402

PERSONAS = HERE.parent.parent.parent / "shared" / "personas"

REFERENCE_ENV = {
    "MUNIN_DOMAIN": "muninai.org",
    "MUNIN_CLUSTER_NAME": "the Hugin research cluster",
}

# All three changed on purpose 2026-10-16: the invoke_agent, deep_research,
# remember and forget tools were retired, so the shared frame's gated-tool and
# unlocked-tool examples name live tools, chat drops `remember` from its
# resident tools, research's memory rule no longer routes to `remember`, and
# every version is bumped.
# Renewed 2026-12-28 for the persona changes of November: this file was imported
# but never run in CI until then.
# chat and research changed on purpose 2026-12-29: they told the user to switch
# to another persona, which the user cannot do (B4).
# All three changed on purpose 2026-12-30: the core rules say what text from
# outside is (B9).
MEASURED_SHA256 = {
    "chat.json": "dd5a6cb5e10f05c16f434645bbbbdf23f1c01192dc681e08d391c7a212cc02c3",
    "code.json": "0e22f795b9542435e44b2b2ec56b0c7e773b9c570174382cbb03e6922d745cdc",
    # Changed on purpose 2026-10-15: `search` is the primary search tool, so
    # the "ALWAYS pass `queries`" and "paper_search first" guidance went.
    "research.json": "cff319aac9b8494fcdee7295473d7a3c822f470601dc31be4de98047c91174c5",
}


def _render(name: str, env: dict) -> dict:
    ph = personas.persona_placeholders(site_config.resolve(env))
    data = json.loads(personas.render_persona_text(
        (PERSONAS / name).read_text(encoding="utf-8"), ph))
    return personas.join_core_prompt(data, personas.load_core_prompt(ph))


def _digest(data: dict) -> str:
    s = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(s.encode()).hexdigest()


def test_reference_env_renders_the_measured_prompts():
    for name, want in MEASURED_SHA256.items():
        assert _digest(_render(name, REFERENCE_ENV)) == want, name


def test_no_placeholder_survives_and_no_reference_value_leaks():
    other = {"MUNIN_DOMAIN": "lab.example.edu"}
    for name in MEASURED_SHA256:
        text = json.dumps(_render(name, other))
        assert "{{" not in text, name
        assert "muninai.org" not in text and "Hugin" not in text, name
        assert "https://search.lab.example.edu/paper/" in text, name


def test_values_are_json_escaped():
    env = {"MUNIN_DOMAIN": "x.org", "MUNIN_CLUSTER_NAME": 'the "Odin" cluster'}
    data = _render("chat.json", env)
    assert 'the "Odin" cluster' in data["params"]["system"]
