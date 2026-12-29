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
MEASURED_SHA256 = {
    "chat.json": "e1ecf82ef158f43ddb02ec5981c2149a8332db4cbd38b09b142886350fc4f590",
    "code.json": "a87a0e0e6ccc52a37b383201c81e7bc03957be57d8d43f678be6bf604bb98e58",
    # Changed on purpose 2026-10-15: `search` is the primary search tool, so
    # the "ALWAYS pass `queries`" and "paper_search first" guidance went.
    "research.json": "cf1887645c67ae7a5002b499774acd1fa587893af738579e58c94eaeeca5d194",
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
