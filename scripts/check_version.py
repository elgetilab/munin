#!/usr/bin/env python3
"""One version, everywhere it is written. Stdlib only.

    scripts/check_version.py              between releases: the parts agree
    scripts/check_version.py --tag v1.1.0 a release: they all say exactly this

backend/retrieval/version.py is the source. On a tag, CITATION.cff and the
newest CHANGELOG heading must name the same version. Between releases,
version.py carries the next version plus -dev, CITATION.cff the last release,
and CHANGELOG.md an Unreleased section.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def versions(root: Path) -> dict:
    def find(path, pattern):
        m = re.search(pattern, (root / path).read_text(encoding="utf-8"), re.M)
        return m.group(1) if m else None
    log = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    return {
        "code": find("backend/retrieval/version.py", r'^VERSION = "([^"]+)"$'),
        "citation": find("CITATION.cff", r'^version: "?([0-9][^"\s]*)"?$'),
        "changelog": re.findall(r"^## \[([^\]]+)\]", log, re.M),
        "links": re.findall(r"^\[([0-9][^\]]*)\]: \S+", log, re.M),
        "editions": bool(re.search(r"^### For downstream editions$",
                                   log.split("\n## [")[1] if "\n## [" in log else "", re.M)),
    }


def _num(v: str) -> tuple:
    return tuple(int(x) for x in v.split("-")[0].split("."))


def problems(root: Path, tag: str | None = None) -> list[str]:
    v, out = versions(root), []
    if not v["code"] or not re.fullmatch(r"\d+\.\d+\.\d+(-dev)?", v["code"]):
        return [f"version.py: {v['code']!r} is not X.Y.Z or X.Y.Z-dev"]
    if not v["changelog"]:
        return ["CHANGELOG.md has no '## [version]' heading"]
    if not v["editions"]:
        out.append("the newest CHANGELOG section has no 'For downstream editions' part")
    if tag:
        want = tag.removeprefix("v")
        if not tag.startswith("v"):
            out.append(f"tag {tag} does not start with v")
        for name, have in (("version.py", v["code"]), ("CITATION.cff", v["citation"]),
                           ("CHANGELOG.md", v["changelog"][0])):
            if have != want:
                out.append(f"{name} says {have}, the tag says {want}")
        if want not in v["links"]:
            out.append(f"CHANGELOG.md has no link for [{want}]")
        return out
    if v["code"].endswith("-dev"):
        if v["changelog"][0] != "Unreleased":
            out.append("a -dev version needs '## [Unreleased]' on top of CHANGELOG.md")
        if _num(v["code"]) <= _num(v["citation"] or "0.0.0"):
            out.append(f"version.py {v['code']} is not after the last release {v['citation']}")
    elif not v["code"] == v["citation"] == v["changelog"][0]:
        out.append(f"version.py {v['code']}, CITATION.cff {v['citation']} and CHANGELOG "
                   f"{v['changelog'][0]} differ")
    return out


if __name__ == "__main__":
    tag = sys.argv[2] if len(sys.argv) == 3 and sys.argv[1] == "--tag" else None
    if len(sys.argv) > 1 and tag is None:
        sys.exit(__doc__)
    found = problems(ROOT, tag)
    for p in found:
        print(f"[version] {p}", file=sys.stderr)
    if not found:
        print(f"[version] ok: {versions(ROOT)['code']}")
    sys.exit(1 if found else 0)
