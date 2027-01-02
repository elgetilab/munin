"""The plain pages under another name, as Caddy serves them (docs/PRODUCT-NAME.md)."""
import base64
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "frontend/static"
PAGES = ["landing/index", "landing/cite", "docs/index", "docs/guide", "docs/architecture",
         "search/index", "upload/index", "maintenance/index"]
IMAGE = re.search(r"image: (caddy:\S+)", (ROOT / "frontend/docker-compose.yml").read_text())[1]
CADDYFILE = """{
	auto_https off
	admin off
}
:80 {
	handle /_facts.json {
		respond `{$FACTS}` 200
	}
	root * /srv
	templates
	file_server
}
"""
# The block of the real Caddyfile that serves the installers of Munin Code.
CADDYFILE += re.search(r"^\(munin-code\) \{\n.*?^\}\n", (ROOT / "frontend/caddy/Caddyfile").read_text(), re.M | re.S)[0] \
    .replace("/srv/static", "/srv").replace("127.0.0.1:8070", "127.0.0.1:1") + ":81 {\n\timport munin-code\n}\n"
INSTALLERS = sorted(f.name for f in (STATIC / "landing/munin-code").iterdir())
FACTS = {"backbone": {"display": "Some Model", "since": "2026-12-07"}, "serving": {"always_on": True}, "quota": {}}
OWN = {"MUNIN_PRODUCT_NAME": "Ada Lab", "MUNIN_LOGO": "ada.svg", "MUNIN_ACCENT_DARK": "#aabbcc", "MUNIN_ACCENT_LIGHT": "#112233",
       "MUNIN_CONTACT_URL": "mailto:ada@example.org", "MUNIN_IMPRINT_URL": "https://example.org/i?a=1&b=2",
       "MUNIN_PRIVACY_URL": "https://example.org/p"}
# What may still say Munin, and why.
ALLOWED = [
    (r"Munin Code", "the name of the tool"),
    (r"Cite Munin", "the page about citing the software"),
    (r"MuninAI: A Self-Hosted[^<]*", "the title of the paper"),
    (r"Based on Munin, an", "where the software comes from"),
    (r"window\.MuninSupport\b", "a name in a script"),
    (r"X-Munin-[A-Za-z-]+", "the name of a header"),
]
PAGE_ALLOWED = {
    "landing/index": [(r"Accuracy on LitQA2.*?</section>", "results measured with Munin")],
    "landing/cite": [(r"Ada Lab is based on Munin", "origin"), (r"How to credit Munin,", "the page is about the software"),
                     (r"to the Munin paper", "the paper"), (r"<h3>Munin</h3>", "the reference"), (r"based on Munin \(Fischer", "the statement says the origin")],
    "docs/guide": [(r"cite the Munin paper", "the paper")],
}


def served(tmp_path, env):
    if not shutil.which("docker"):
        pytest.skip("needs docker")
    (tmp_path / "Caddyfile").write_text(CADDYFILE)
    script = "caddy run --config /etc/caddy/Caddyfile >/tmp/log 2>&1 & for i in $(seq 50); do wget -qO /dev/null 127.0.0.1/shared/style.css && break; sleep 0.1; done; " \
             + "; ".join(f"echo '@@@{p}'; wget -qO - 127.0.0.1/{p}.html || cat /tmp/log" for p in PAGES) \
             + "".join(f"; echo '@@@{f}'; wget -qO - 127.0.0.1:81/munin-code/{f} || cat /tmp/log" for f in INSTALLERS)
    args = [a for k, v in {"FACTS": json.dumps(FACTS), **env}.items() for a in ("-e", f"{k}={v}")]
    r = subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{STATIC}:/srv:ro",
                        "-v", f"{tmp_path / 'Caddyfile'}:/etc/caddy/Caddyfile:ro", *args, IMAGE, "sh", "-c", script],
                       capture_output=True, timeout=120)
    parts = re.split(r"^@@@(.+)\n", r.stdout.decode(), flags=re.M)[1:]
    pages = dict(zip(parts[::2], parts[1::2]))
    assert list(pages) == PAGES + INSTALLERS, r.stderr
    global installers
    installers = {f: pages.pop(f) for f in INSTALLERS}
    return pages


def test_without_settings_the_pages_say_munin(tmp_path):
    before = None
    for env in ({}, dict.fromkeys(OWN, ""), dict.fromkeys(OWN, "  "), {"MUNIN_PRODUCT_NAME": "Munin"}):
        pages = served(tmp_path, env)
        assert before in (None, pages), env
        before = pages
        for page, html in pages.items():
            assert html.startswith("<!DOCTYPE html>\n<html"), page
            assert "/brand/" not in html and "shared/brand-" not in html, page
            assert 'alt="Munin" class="logo-img"' in html and "Munin can make mistakes" in html, page
            assert "<p>An open-source research assistant by" in html, page
            assert ">Imprint<" not in html and ">Privacy<" not in html, page


def test_another_name_logo_and_links_reach_every_page(tmp_path):
    for page, html in served(tmp_path, OWN).items():
        text = re.sub(r"<!--.*?-->|<style>.*?</style>", "", html, flags=re.S)
        text = re.sub(r"^\s*//.*$", "", text, flags=re.M)
        for pattern, _why in PAGE_ALLOWED.get(page, []) + ALLOWED:
            text = re.sub(pattern, "", text, flags=re.S)
        assert not re.findall(r".*\bMunin.*", text), page
        assert html.count("Ada Lab") >= 4 and 'alt="Ada Lab" class="logo-img"' in html, page
        assert html.count('"/brand/ada.svg"') == 5, page        # two icons, the head's variable, header, footer
        assert "munin_logo_horizon" not in re.sub(r"<style>.*?</style>", "", html, flags=re.S), page
        assert "--brand-dark:#aabbcc;--brand-light:#112233" in html and "/shared/brand-colors.css" in html, page
        for link in ('"mailto:ada@example.org">Contact', '"https://example.org/i?a=1&amp;b=2">Imprint', '"https://example.org/p">Privacy'):
            assert link in html, (page, link)
        assert "Based on Munin, an open-source research assistant" in html, page


def test_the_installers_name_the_installation_and_are_the_same_without_settings(tmp_path):
    action = re.compile(r'\{\{\$name := [^}]*\}\}')
    for name, env in (("Munin", {}), ("Ada Lab", OWN)):
        served(tmp_path, env)
        for f, text in installers.items():
            source = (STATIC / "landing/munin-code" / f).read_bytes().decode()
            assert text == action.sub("", source).replace("{{$name}}", name), f
            assert "{{" not in text
            if env:
                assert "Munin" not in text.replace("Munin Code", ""), f
        assert subprocess.run(["sh", "-n"], input=installers["install.sh"].encode()).returncode == 0
        assert subprocess.run(["sh", "-n"], input=installers["munin-code.sh"].encode()).returncode == 0
    local = (ROOT / "frontend/caddy/Caddyfile.local").read_text()
    block = re.search(r"\t@munin-code-installer path .*?\n\t\}\n", (ROOT / "frontend/caddy/Caddyfile").read_text(), re.S)[0]
    assert block in local


def test_a_value_that_is_markup_is_escaped(tmp_path):
    # Caddy does not check the settings; the services beside it do and stop.
    bad = {k: '"><script>x</script>' for k in OWN}
    for page, html in served(tmp_path, bad).items():
        assert "<script>x</script>" not in html, page


def test_spaces_around_a_value_do_not_count(tmp_path):
    assert served(tmp_path, {k: f" {v} " for k, v in OWN.items()}) == served(tmp_path, OWN)


def test_a_link_that_is_no_address_is_not_shown(tmp_path):
    links = ["MUNIN_CONTACT_URL", "MUNIN_IMPRINT_URL", "MUNIN_PRIVACY_URL"]
    for value in ("javascript:alert(1)", "//example.org", " java\nscript:x//https://a"):
        for page, html in served(tmp_path, dict.fromkeys(links, value)).items():
            assert ">Contact</a>" not in html and ">Imprint</a>" not in html and ">Privacy</a>" not in html, (page, value)
    for page, html in served(tmp_path, dict.fromkeys(links, "mailto:a@b.c")).items():
        assert ">Contact</a>" in html and ">Imprint</a>" not in html and ">Privacy</a>" not in html, page


@pytest.mark.parametrize("name", ["Munin", "Ñandú Lab", "Ôscar", "研究助手"])
def test_windows_can_read_the_launcher(tmp_path, name):
    served(tmp_path, {"MUNIN_PRODUCT_NAME": name})
    saved = installers["munin-code.ps1"].encode()       # install.ps1 and updates save the bytes as they come
    # Windows PowerShell 5.1 reads a file without a byte order mark in the ANSI code page.
    text = saved.decode("utf-8-sig") if saved.startswith(b"\xef\xbb\xbf") else saved.decode("cp1252", "replace")
    assert name in text and text.startswith("# munin-code-launcher\n")
    image = "mcr.microsoft.com/powershell:latest"
    pwsh = ["pwsh"] if shutil.which("pwsh") else ["docker", "run", "--rm", "-i", "--network", "none", image, "pwsh"]
    if pwsh[0] == "docker" and subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode:
        pytest.skip("needs PowerShell to parse it")
    for source in (text, installers["install.ps1"]):
        check = "$e = $null; [void][Management.Automation.Language.Parser]::ParseInput([Text.Encoding]::UTF8.GetString(" \
                f"[Convert]::FromBase64String('{base64.b64encode(source.encode()).decode()}')), [ref]$null, [ref]$e); " \
                "\"errors: $($e.Count)\""
        r = subprocess.run([*pwsh, "-NoProfile", "-Command", "-"], input=check + "\n", capture_output=True, text=True, timeout=120)
        assert "errors: 0" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("caddyfile", ["Caddyfile", "Caddyfile.local"])
def test_of_the_brand_folder_only_the_logo_is_served(tmp_path, caddyfile):
    if not shutil.which("docker"):
        pytest.skip("needs docker")
    source = (ROOT / "frontend/caddy" / caddyfile).read_text()
    blocks = [re.search(rf"^\({name}\) \{{\n.*?^\}}\n", source, re.M | re.S)[0] for name in ("static-templates", "shared-assets")]
    (tmp_path / "Caddyfile").write_text("{\n\tauto_https off\n\tadmin off\n}\n" + "".join(blocks) + ":80 {\n\timport shared-assets\n\trespond 418\n}\n")
    brand = tmp_path / "brand"
    brand.mkdir()
    for f in ("ada.svg", "notes.txt", "my logo.svg"):
        (brand / f).write_text(f)
    script = "caddy run --config /etc/caddy/Caddyfile >/tmp/log 2>&1 & for i in $(seq 50); do nc -z 127.0.0.1 80 && break; sleep 0.1; done; " \
             "for f in ada.svg notes.txt my%20logo.svg ../Caddyfile '*' ''; do echo \"$(wget -qO - \"127.0.0.1/brand/$f\" 2>&1 | head -1)\"; done"
    no = "wget: server returned error: HTTP/1.1 418 I'm a teapot"
    for logo, first in (("ada.svg", "ada.svg"), (" ada.svg ", "ada.svg"), ("", no), ("*", no), ("my logo.svg", no), ("notes.txt", no), ("../Caddyfile", no)):
        r = subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{brand}:/srv/brand:ro", "-e", f"MUNIN_LOGO={logo}",
                            "-v", f"{tmp_path / 'Caddyfile'}:/etc/caddy/Caddyfile:ro", IMAGE, "sh", "-c", script], capture_output=True, text=True, timeout=60)
        assert r.stdout.splitlines() == [first] + [no] * 5, (logo, r.stdout, r.stderr)


def test_every_entry_of_the_allow_list_is_needed(tmp_path):
    pages = served(tmp_path, OWN)
    for page, entries in PAGE_ALLOWED.items():
        for pattern, _why in entries:
            assert re.search(pattern, pages[page], re.S), pattern
    for pattern, _why in ALLOWED:
        assert any(re.search(pattern, html, re.S) for html in pages.values()), pattern
