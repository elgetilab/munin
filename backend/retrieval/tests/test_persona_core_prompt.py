"""The core prompt is stored once and joined into every persona (ADR 0010).

A domain block takes its place in the core, a complete prompt loads unchanged,
and a missing or damaged core file stops the start.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import personas  # noqa: E402

CORE = Path(personas.CORE_PROMPT_PATH).read_text(encoding="utf-8")


@pytest.fixture
def load(tmp_path, monkeypatch):
    """Load one persona with the given params from a directory of its own."""
    monkeypatch.setattr(personas, "_personas", {})
    monkeypatch.setattr(personas, "PERSONAS_DIR", str(tmp_path))

    def _load(params: dict):
        (tmp_path / "own.json").write_text(json.dumps({"id": "own", "params": params}))
        return personas.load_personas().get("own")

    return _load


def test_a_domain_block_is_joined_into_the_core(load):
    own = load({"domain": "=== MY FIELD ===\nKeep {{DOMAIN}} as text."})
    prefix, fragment, suffix = personas.split_system_prompt(own)
    assert fragment == "\n\n=== MY FIELD ===\nKeep {{DOMAIN}} as text.\n\n"
    rendered = personas.load_core_prompt()
    assert rendered.startswith(prefix) and rendered.endswith(suffix)
    assert "domain" not in own["params"]


def test_a_complete_prompt_is_used_as_it_is(load):
    text = "My own rules, {{DOMAIN}} included.\n"
    assert personas.build_system_prompt(load({"system": text})) == text


@pytest.mark.parametrize("params", [
    {"system": "a", "domain": "b"},
    {"domain": ""},
    {"domain": "x === TASK PLANNING === y"},
])
def test_an_ambiguous_domain_block_is_rejected(load, params):
    assert load(params) is None


@pytest.mark.parametrize("damaged", [
    "",
    CORE[: len(CORE) // 2],
    CORE[:-10],
    CORE.replace("{{DOMAIN}}", ""),
    CORE.replace("{{DOMAIN}}", "{{DOMAIN}}{{DOMAIN}}"),
    CORE.replace("=== END OUTPUT STYLE ===", ""),
])
def test_a_damaged_core_stops_the_load(load, tmp_path, monkeypatch, damaged):
    path = tmp_path / "core_prompt.txt"
    path.write_text(damaged, encoding="utf-8")
    monkeypatch.setattr(personas, "CORE_PROMPT_PATH", str(path))
    with pytest.raises(personas.CorePromptError, match="core_prompt.txt is damaged"):
        load({"domain": "x"})


def test_a_missing_or_unreadable_core_stops_the_load(load, tmp_path, monkeypatch):
    path = tmp_path / "core_prompt.txt"
    monkeypatch.setattr(personas, "CORE_PROMPT_PATH", str(path))
    with pytest.raises(personas.CorePromptError, match="Cannot read"):
        load({"domain": "x"})
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(personas.CorePromptError, match="Cannot read"):
        load({"domain": "x"})


def test_startup_does_not_swallow_the_error():
    """main.py logs other persona errors and goes on; this one must get out."""
    tree = ast.parse((HERE.parent / "main.py").read_text(encoding="utf-8"))
    block = next(n for n in ast.walk(tree) if isinstance(n, ast.Try)
                 and "persona_module.load_personas()" in ast.unparse(n.body))
    first = block.handlers[0]
    assert ast.unparse(first.type) == "persona_module.CorePromptError"
    assert ast.unparse(first.body) == "raise"


def test_the_image_ships_the_core_file():
    """These tests mount the whole tree, so they cannot notice a missing COPY."""
    dockerfile = HERE.parent / "Dockerfile"
    if not dockerfile.is_file():
        pytest.skip("no Dockerfile in the deployed image")
    assert "COPY core_prompt.txt ./" in dockerfile.read_text(encoding="utf-8")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
