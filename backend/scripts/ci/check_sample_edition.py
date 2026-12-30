"""The sample edition uses only what Munin promises to editions. Run in the
edition's folder, with Munin's source in munin/; run_sample_edition.sh does that.
"""
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path.cwd()
problems = []

# Of Munin, the extension imports munin_ext and nothing else.
for path in sorted((HERE / "extensions").rglob("*.py")):
    for node in ast.walk(ast.parse(path.read_text())):
        names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                 else [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else [])
        for name in names:
            if name != "munin_ext" and name.split(".")[0] not in sys.stdlib_module_names:
                problems.append(f"{path.name} imports {name}")

# Compose ignores a setting it does not know, so a renamed one would go unnoticed.
docs = "".join((HERE / "munin" / p).read_text() for p in (".env.example", "docs/EXTENSIONS.md"))
for name in re.findall(r"^(\w+)=", (HERE / ".env").read_text(), re.M):
    if not name.startswith("EDITION_") and not re.search(rf"\b{name}=", docs):
        problems.append(f"{name} is not a documented setting")

# Nothing points outside the edition, for example to a default under /opt/munin.
config = json.loads(subprocess.run(["docker", "compose", "config", "--format", "json"],
                                   check=True, capture_output=True, text=True).stdout)
for name, service in config["services"].items():
    paths = [v["source"] for v in service.get("volumes") or [] if v["type"] == "bind"]
    if service.get("build"):
        paths.append(service["build"]["context"])
    problems += [f"{name} uses {p}" for p in paths if not Path(p).is_relative_to(HERE)]
    if not service["container_name"].startswith("wheelhouse-"):
        problems.append(f"container {service['container_name']} is not named after MUNIN_PREFIX")
if config["name"] != "wheelhouse":
    problems.append(f"the project is called {config['name']}")

for p in problems:
    print("FAIL", p)
if not problems:
    print("sample edition: public interface and documented settings only")
sys.exit(bool(problems))
