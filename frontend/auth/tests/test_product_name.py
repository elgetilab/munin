"""Sign-in pages and mails under another name (docs/PRODUCT-NAME.md). The name is read
once at the start, so each case is a process of its own."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

AUTH = Path(__file__).resolve().parent.parent
CODE = """
import asyncio, json, main
from fastapi.testclient import TestClient
main.init_db()
mails = []
async def keep(msg, what): mails.append(msg)
main._smtp_send = keep
out = {}
with TestClient(main.app) as c:
    out["login"] = c.get("/login").text
    out["unknown"] = c.post("/login", data={"email": "x@example.org", "redirect": ""}).text
for name, v in (("verify", {}), ("blocked", {"blocked": True})):
    out[name] = main.templates.get_template("verify.html").render(email="a@example.org", site_url="", support_email="", **v)
for purpose in main.OTP_MAIL_TEXT:
    mails.append(main.build_otp_message("a@example.org", "123456", "Ada", purpose))
asyncio.run(main.send_alias_added_notice("a@example.org", "Ada", "b@example.org"))
for i, m in enumerate(mails):
    parts = [p.get_payload(decode=True).decode() for p in m.walk() if not p.is_multipart()]
    out[f"mail {i}"] = "\\n".join([m["Subject"], *parts])
print("@@@" + json.dumps(out))
"""
OWN = {"MUNIN_PRODUCT_NAME": "Ada Lab", "MUNIN_LOGO": "ada.png", "MUNIN_ACCENT_DARK": "#aabbcc", "MUNIN_ACCENT_LIGHT": "#112233",
       "MUNIN_CONTACT_URL": "mailto:ada@example.org", "MUNIN_IMPRINT_URL": "https://example.org/i?a=1&b=2"}


def run(tmp_path, **env):
    return subprocess.run([sys.executable, "-c", CODE], cwd=AUTH, capture_output=True, text=True, env={
        "PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", ""), "SECRET_KEY": "test-only", "SMTP_HOST": "localhost",
        "DB_PATH": str(tmp_path / "s.db"), "WHITELIST_PATH": str(tmp_path / "w.csv"), "CONTRIBUTORS_PATH": str(tmp_path / "c.yml"), **env})


def texts(tmp_path, **env):
    r = run(tmp_path, **env)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.split("@@@", 1)[1])


def test_pages_and_mails_have_the_name_logo_colour_and_links(tmp_path):
    found = texts(tmp_path, **OWN)
    assert len(found) >= 7
    for where, text in found.items():
        assert "Munin" not in text and "Ada Lab" in text, where
        if not where.startswith("mail"):
            assert text.count('"/brand/ada.png"') == 3 and "munin_favicon" not in text, where
            assert "--brand-dark:#aabbcc;--brand-light:#112233" in text, where
            assert '<a href="https://example.org/i?a=1&amp;b=2">Imprint</a>' in text and ">Privacy<" not in text, where
    assert "/brand/ada.png" in found["mail 0"] and "#d9b56f" not in found["mail 0"]


def test_without_settings_they_are_munins(tmp_path):
    for env in ({}, dict.fromkeys(OWN, "")):
        for where, text in texts(tmp_path, **env).items():
            assert "Munin" in text and "brand" not in text and ">Imprint<" not in text, where
            assert where.startswith("mail") or len(re.findall("/shared/munin_(?:favicon|apple)", text)) == 3, where


def test_a_bad_value_stops_the_start(tmp_path):
    r = run(tmp_path, MUNIN_PRODUCT_NAME="Ada\nBcc: x@example.org")
    assert r.returncode == 1 and r.stderr.startswith("MUNIN_PRODUCT_NAME:") and "Traceback" not in r.stderr
