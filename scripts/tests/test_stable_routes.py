"""Every route BACKEND-API.md calls stable exists in the backend."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_stable_routes_exist():
    doc = (ROOT / "shared/docs/BACKEND-API.md").read_text(encoding="utf-8")
    block = re.search(r"<!-- stable-routes.*?-->\n```\n(.*?)```", doc, re.S).group(1)
    stable = {tuple(line.split()) for line in block.splitlines()}
    assert len(stable) > 20
    code = (ROOT / "backend/retrieval/main.py").read_text(encoding="utf-8")
    real = {(m.upper(), p) for m, p in
            re.findall(r'^@app\.(get|post|put|patch|delete)\(\s*"([^"]+)"', code, re.M)}
    assert stable - real == set()
