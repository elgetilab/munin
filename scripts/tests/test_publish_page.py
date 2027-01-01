"""webui-build puts a new page where the old one is being served."""
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COPY = '''#!/bin/sh
# cp, and a look at what can be seen while it is half done.
for to; do :; done
head -c 1 "$2" > "$to"
find "$OUT" -type f ! -name '.*' -exec cat {} + >> "$SEEN"
echo "| $2" >> "$SEEN"
exec /bin/cp "$@"
'''


@pytest.fixture
def publish(tmp_path):
    dist, out, tools = tmp_path / "dist", tmp_path / "out", tmp_path / "bin"
    for d in (dist / "assets/sub", out, tools):
        d.mkdir(parents=True)
    (tools / "cp").write_text(COPY)
    (tools / "cp").chmod(0o755)
    script = (ROOT / "frontend/webui/publish.sh").read_text().replace("/dist", str(dist)).replace("/out", str(out))

    def run():
        seen = tmp_path / "seen"
        seen.write_text("")
        r = subprocess.run(["sh", "-c", script], capture_output=True, text=True,
                           env={"PATH": f"{tools}:/usr/bin:/bin", "OUT": str(out), "SEEN": str(seen)})
        return r, seen.read_text().splitlines()
    return dist, out, run


def test_a_visible_file_is_complete(publish):
    dist, out, run = publish
    files = {"index.html": "<1>", "assets/a-1.js": "<2>", "assets/sub/f g.woff2": "<3>", "z.png": "<4>"}
    for name, text in files.items():
        (dist / name).write_text(text)
    for again in (False, True):         # every `docker compose up` runs it, mostly with the same build
        r, seen = run()
        assert r.returncode == 0, r.stderr
        assert {str(p.relative_to(out)): p.read_text() for p in out.rglob("*") if p.is_file()} == files
        assert len(seen) == 4 and seen[-1].endswith("| ./index.html")
        for line in seen:
            shown = line.split("|")[0].strip()
            assert shown.count("<") == shown.count(">") == (4 if again else shown.count("<")), line
    assert seen[0].count("<") == 4      # nothing disappears in between


def test_a_failed_copy_is_an_error(publish):
    dist, out, run = publish
    (dist / "index.html").write_text("<1>")
    (dist / "assets/a.js").write_text("<2>")
    (out / "assets").write_text("in the way")
    r, _ = run()
    assert r.returncode != 0 and not (out / "index.html").exists()


def test_the_image_runs_this_script_and_compose_does_not_replace_it():
    service = yaml.safe_load((ROOT / "frontend/docker-compose.yml").read_text())["services"]["webui-build"]
    assert not {"command", "entrypoint"} & set(service)
    last = (ROOT / "frontend/webui/Dockerfile").read_text().strip().splitlines()
    assert last[-2:] == ["COPY publish.sh /publish.sh", 'CMD ["sh", "/publish.sh"]']
