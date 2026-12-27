import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_version as V  # noqa: E402


def tree(tmp, code, cite, *heads, link=None, editions=True):
    (tmp / "backend/retrieval").mkdir(parents=True)
    (tmp / "backend/retrieval/version.py").write_text(f'VERSION = "{code}"\n')
    (tmp / "CITATION.cff").write_text(f"cff-version: 1.2.0\nversion: {cite}\n")
    body = "\n### For downstream editions\n" if editions else ""
    (tmp / "CHANGELOG.md").write_text(
        "# Changelog\n" + "".join(f"\n## [{x}]\n{body}" for x in heads) + (f"\n[{link}]: http://x\n" if link else ""))
    return tmp


def test_this_checkout():
    assert V.problems(V.ROOT) == []


@pytest.mark.parametrize("args,tag,ok", [
    (("1.1.0-dev", "1.0.0", "Unreleased", "1.0.0"), None, True),
    (("1.0.0-dev", "1.0.0", "Unreleased"), None, False),
    (("1.1.0-dev", "1.0.0", "1.0.0"), None, False),
    (("1.1.0", "1.1.0", "1.1.0"), "v1.1.0", True),
    (("1.1.0-dev", "1.0.0", "Unreleased"), "v1.1.0", False),
    (("1.1.0", "1.0.0", "1.1.0"), "v1.1.0", False),
    (("1.1.0", "1.1.0", "1.1.0"), "v1.2.0", False),
])
def test_versions(tmp_path, args, tag, ok):
    assert (V.problems(tree(tmp_path, *args, link="1.1.0"), tag) == []) is ok


def test_editions_section_is_required(tmp_path):
    assert V.problems(tree(tmp_path, "1.1.0-dev", "1.0.0", "Unreleased", editions=False))
