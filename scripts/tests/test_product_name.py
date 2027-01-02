"""An installation's own name (docs/PRODUCT-NAME.md): one set of rules in every service,
and the page gets the same from publish.sh and from the gateway."""
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "backend/retrieval/product.py"
COPIES = ["backend/jobs/munin_jobs", "backend/sandbox/app", "frontend/auth", "frontend/gateway"]
OWN = {"MUNIN_PRODUCT_NAME": "Büro Ada 2.0", "MUNIN_LOGO": "logo.svg", "MUNIN_ACCENT_DARK": "#AAbbcc",
       "MUNIN_ACCENT_LIGHT": "#112233", "MUNIN_CONTACT_URL": "mailto:help@example.org?subject=a&body=b",
       "MUNIN_IMPRINT_URL": "https://example.org/imprint?x=1&y=(2)#top", "MUNIN_PRIVACY_URL": "http://example.org/p"}
BAD = [("MUNIN_PRODUCT_NAME", v) for v in ("<b>x</b>", "a\"b", "a'b", "a&b", "a$b", "a`b", "a\\b", "a{b", "x" * 41, "a\nb",
                                            "...", ".a", "-a", "a_b", "a/b", "a  b", "a\u202eb", "a\u200bb", "a\u00adb", "\ufeffa")]
BAD += [("MUNIN_LOGO", v) for v in ("../logo.svg", "/logo.svg", "a/logo.svg", ".logo.svg", "logo.exe", "logo.svg\"", "*.svg", "-a.svg", "my logo.svg")]
BAD += [("MUNIN_ACCENT_DARK", v) for v in ("red", "#abc", "#12345g", "112233", "#112233;}", "#112233")]
BAD += [(n, v) for n in ("MUNIN_CONTACT_URL", "MUNIN_IMPRINT_URL", "MUNIN_PRIVACY_URL")
        for v in ("javascript:alert(1)", "//example.org", "example.org", "https://", "https://a\"b", "https://a'b", "https://a b",
                  "https://a<b", "https://a\\b", "https://a`b", "https://a$b", "https://a\nb", "https://" + "a" * 301)]
BAD += [(n, "mailto:a@b.c") for n in ("MUNIN_IMPRINT_URL", "MUNIN_PRIVACY_URL")]
GOOD_NAMES = ("Ada", "C++ Help", "Kamerad-Schnürschuh", "Ñandú Lab", "Ελλάδα", "研究助手", "हिन्दी", "3D Lab", "x" * 40, "é" * 40, " Ada ")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


product = load(MODULE, "product")


def test_every_service_has_the_same_file():
    for folder in COPIES:
        assert (ROOT / folder / "product.py").read_bytes() == MODULE.read_bytes(), \
            f"cp backend/retrieval/product.py {folder}/"


def test_the_images_contain_it():
    for folder in ("frontend/auth", "frontend/gateway"):
        assert " product.py" in (ROOT / folder / "Dockerfile").read_text()


def test_empty_is_munin():
    for env in ({}, dict.fromkeys(OWN, ""), dict.fromkeys(OWN, "  ")):
        got = product.resolve(env)
        assert got == product.Product() and got.name == "Munin" and not got.own_name
    assert product.head_html(product.Product()) == ""


def test_good_values():
    got = product.resolve(OWN)
    assert [got.name, got.logo, got.accent_dark, got.accent_light, got.contact_url, got.imprint_url, got.privacy_url] \
        == list(OWN.values())
    for name in GOOD_NAMES:
        assert product.resolve({"MUNIN_PRODUCT_NAME": name}).name == name.strip()


@pytest.mark.parametrize("name,value", BAD)
def test_a_bad_value_is_refused_with_a_sentence(name, value):
    with pytest.raises(ValueError) as e:
        product.resolve({name: value})
    assert name in str(e.value) and str(e.value).endswith(".")


def test_names_that_only_the_services_refuse():
    # publish.sh cannot tell letters from other characters above 127.
    with pytest.raises(ValueError):
        product.resolve({"MUNIN_PRODUCT_NAME": "a\u2192b"})


def test_a_service_ends_with_the_sentence_alone():
    r = subprocess.run([sys.executable, str(MODULE)], env={"MUNIN_PRODUCT_NAME": "<b>"}, capture_output=True, text=True)
    assert r.returncode == 1 and r.stderr.startswith("MUNIN_PRODUCT_NAME: '<b>' cannot be used.")
    assert "Traceback" not in r.stderr


def test_compose_passes_every_setting_and_the_example_lists_it():
    example = (ROOT / ".env.example").read_text()
    listed = set(re.findall(r"^#? ?(MUNIN_\w+)=", example, re.M))
    front = yaml.safe_load((ROOT / "frontend/docker-compose.yml").read_text())["services"]
    for name in OWN:
        assert name in listed
        for service in ("caddy", "munin-auth", "api-gateway", "webui-build"):
            assert front[service]["environment"][name] == f"${{{name}:-}}", (service, name)
    assert {"MUNIN_BRAND_DIR", "MUNIN_BOT_NAME"} <= listed
    back = (ROOT / "backend/docker/docker-compose.yml").read_text()
    assert back.count("MUNIN_PRODUCT_NAME") >= 2 and "MUNIN_BOT_NAME" in back


# ── The page ─────────────────────────────────────────────────────────────────

SOURCE = ROOT / "frontend/webui"


@pytest.fixture
def publish(tmp_path):
    dist, brand = tmp_path / "dist", tmp_path / "brand"
    dist.mkdir(), brand.mkdir()
    shutil.copy(SOURCE / "index.html", dist)
    shutil.copy(SOURCE / "public/manifest.json", dist)
    (brand / "logo.svg").write_text("<svg/>")

    def run(env):
        out = tmp_path / "out"
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir()
        r = subprocess.run(["sh", str(SOURCE / "publish.sh")], capture_output=True, text=True,
                           env={"PATH": os.environ["PATH"], "DIST": str(dist), "OUT": str(out), "BRAND": str(brand), **env})
        return r, out
    return run


def test_without_settings_the_page_is_published_as_it_is(publish):
    for env in ({}, dict.fromkeys(OWN, ""), dict.fromkeys(OWN, "  "), {"MUNIN_PRODUCT_NAME": "Munin"}):
        r, out = publish(env)
        assert r.returncode == 0, r.stderr
        assert (out / "index.html").read_bytes() == (SOURCE / "index.html").read_bytes()
        assert (out / "manifest.json").read_bytes() == (SOURCE / "public/manifest.json").read_bytes()


@pytest.mark.parametrize("names", [list(OWN), ["MUNIN_PRODUCT_NAME"], ["MUNIN_LOGO"], ["MUNIN_IMPRINT_URL"],
                                   ["MUNIN_ACCENT_DARK", "MUNIN_ACCENT_LIGHT"]])
def test_the_script_and_the_gateway_write_the_same(publish, names, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "frontend/gateway"))
    import host_page
    env = {n: OWN[n] for n in names}
    r, out = publish(env)
    assert r.returncode == 0, r.stderr
    page = (out / "index.html").read_text()
    own = host_page.Product(**vars(product.resolve(env)))
    assert page == host_page.page_named(own, "/", (SOURCE / "index.html").read_text())
    # In embedded mode webui-build has written it before the gateway does.
    assert page == host_page.page_named(own, "/", page)
    if "MUNIN_PRODUCT_NAME" in env:
        assert '<meta name="munin-product" content="Büro Ada 2.0">' in page and "<title>Chat - Büro Ada 2.0</title>" in page
    if "MUNIN_IMPRINT_URL" in env:
        assert 'content="https://example.org/imprint?x=1&amp;y=(2)#top"' in page
    if "MUNIN_LOGO" in env:
        assert page.count('href="/brand/logo.svg"') == 3 and "munin_favicon" not in page
    manifest = json.loads((out / "manifest.json").read_text())
    own_name = env.get("MUNIN_PRODUCT_NAME")
    assert [manifest["name"], manifest["short_name"]] == ([own_name] * 2 if own_name else ["Munin AI", "Munin"])
    assert all(i["src"] == ("/brand/logo.svg" if "MUNIN_LOGO" in env else i["src"]) for i in manifest["icons"])


def test_the_script_takes_the_same_values_as_the_services(publish):
    for name in GOOD_NAMES:
        r, out = publish({"MUNIN_PRODUCT_NAME": name})
        assert r.returncode == 0, r.stderr
        assert f"<title>Chat - {name.strip()}</title>" in (out / "index.html").read_text()
        assert json.loads((out / "manifest.json").read_text())["name"] == name.strip()
    r, out = publish({k: f" {v} " for k, v in OWN.items()})
    assert r.returncode == 0, r.stderr
    page = (out / "index.html").read_text()
    assert publish(OWN)[0].returncode == 0 and page == (out / "index.html").read_text()
    for link in ("https://" + "a" * 300, "mailto:" + "a" * 300):
        assert publish({"MUNIN_CONTACT_URL": link})[0].returncode == 0 and product.resolve({"MUNIN_CONTACT_URL": link})


def test_in_a_host_only_the_gateway_writes_the_name():
    # Otherwise a setting that was removed would stay in the page on disk.
    hosted = yaml.safe_load((ROOT / "frontend/embedded.yml").read_text())["services"]["webui-build"]["environment"]
    assert hosted == dict.fromkeys(OWN, "")


@pytest.mark.parametrize("name,value", [*BAD, ("MUNIN_LOGO", "missing.svg")])
def test_the_script_refuses_a_bad_value_too(publish, name, value):
    r, out = publish({name: value})
    assert r.returncode != 0 and r.stderr.startswith("The page is not published: MUNIN_")
    assert not list(out.iterdir())


# ── Sentences in the services ────────────────────────────────────────────────

# Folders whose sentences reach people or the model, and what may still say Munin there.
SERVICES = ["backend/retrieval", "backend/jobs/munin_jobs", "backend/sandbox/app", "frontend/auth", "frontend/gateway", "frontend/upload"]
ALLOWED = [
    ("backend/retrieval/science_checks.py", "Munin", "a word that is no name of an author"),
    ("backend/retrieval/extension_loader.py", "", "for whoever starts the service"),
    ("backend/retrieval/main.py", "Munin Retrieval Service", "the title of the API description"),
    ("backend/retrieval/model_facts.py", "MuninAI: A Self-Hosted Agentic Framework", "the title of the paper"),
    ("backend/jobs/munin_jobs/jobscript.py", "# Generated by the Munin jobs broker", "a comment in a generated file"),
    ("frontend/gateway/host_login.py", "the path for Munin, for example", "for whoever starts the service"),
    ("frontend/gateway/host_login.py", "address of Munin's own", "for whoever starts the service"),
    ("frontend/gateway/host_page.py", "older Munin. Build the page again", "for whoever starts the service"),
    ("frontend/gateway/main.py", " based on Munin", "the statement for a paper says the origin"),
    ("frontend/gateway/main.py", "for providing the Munin research assistant", "only without an own name"),
]
NAME = re.compile(r"(?<!X-)\bMunin(?:AI)?\b(?! Code\b)")


def sentences(path):
    tree = ast.parse(path.read_text())
    skip = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):       # docstrings
            skip.add(id(body[0].value))
        f = getattr(node, "func", None)
        if isinstance(f, ast.Attribute) and getattr(f.value, "id", "") in ("log", "logger"):
            skip |= {id(n) for n in ast.walk(node)}
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip]


def test_no_sentence_says_munin_by_hand():
    used, wrong = set(), []
    for folder in SERVICES:
        for path in sorted((ROOT / folder).rglob("*.py")):
            name = str(path.relative_to(ROOT))
            if {"tests", "evals", ".venv"} & set(path.parts) or path.name == "product.py":
                continue
            for text in filter(NAME.search, sentences(path)):
                entry = next((i for i, (file, part, _) in enumerate(ALLOWED) if file == name and part in text), None)
                used.add(entry)
                if entry is None:
                    wrong.append(f"{name}: {text[:200]}")
    assert not wrong, "say product.PRODUCT.name instead, or add a line to ALLOWED:\n" + "\n".join(wrong)
    assert used == set(range(len(ALLOWED))), "an entry of ALLOWED is not needed any more"


def test_prompts_and_answers_in_files_use_the_placeholder():
    files = [ROOT / "backend/retrieval/core_prompt.txt", ROOT / "backend/config/faq.yml", *(ROOT / "shared/personas").glob("*.json"),
             *(p for d in ("roles", "skills") for p in (ROOT / "backend/config" / d).rglob("*") if p.is_file())]
    assert len(files) > 5
    for path in files:
        text = "\n".join(line for line in path.read_text().splitlines() if not line.startswith("#"))
        assert not NAME.search(text), path


def test_the_scripts_sign_with_the_bot_name():
    named = 0
    for path in (ROOT / "backend/scripts").rglob("*.py"):
        text = path.read_text()
        assert not re.search(r"Munin\w*/\d", text), f"{path}: use MUNIN_BOT_NAME in the User-Agent"
        for line in re.findall(r"^BOT_NAME = .*", text, re.M):
            named += 1
            for env, want in (({}, r"Munin(Bot|Cluster|Crawler|Cleanup)"), ({"MUNIN_BOT_NAME": "AdaBot"}, "AdaBot")):
                r = subprocess.run([sys.executable, "-c", f"import os\n{line}\nprint(BOT_NAME)"], env=env, capture_output=True, text=True)
                assert re.fullmatch(want, r.stdout.strip()), path
    assert named == 7
    compose = yaml.safe_load((ROOT / "backend/docker/docker-compose.yml").read_text())["services"]
    assert "MUNIN_BOT_NAME=${MUNIN_BOT_NAME:-}" in compose["pipeline-watcher"]["environment"]
