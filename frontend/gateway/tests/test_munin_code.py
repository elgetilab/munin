"""Munin Code: connect codes, redeem, settings.json, latest.json and the mirror."""
import asyncio
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest

BROWSER = {"X-Munin-User": "u7", "X-Munin-Email": "ann@gmx.de", "X-Munin-Name": "Ann K"}
FACTS = {"available": True, "backbone": {"display": "Qwen4-35B-A3B", "context_window": 262144, "vision": False}}


@pytest.fixture
def mc(gw_env, monkeypatch):
    mod = gw_env.munin_code
    mod._redeem_hits.clear()
    monkeypatch.setenv("MUNIN_DOMAIN", "example.org")

    async def facts():
        return FACTS

    monkeypatch.setattr(gw_env, "get_system_facts", facts)
    return mod


def _connect(client):
    r = client.post("/api/munin-code/connect", headers=BROWSER)
    assert r.status_code == 200, r.text
    return r.json()


def _redeem(client, code, ip="203.0.113.5", **extra):
    body = {"code": code, "hostname": "ann-laptop", "platform": "linux-x64", **extra}
    return client.post("/munin-code/redeem", json=body, headers={"X-Forwarded-For": ip})


# ── connect ─────────────────────────────────────────────────────────────────

def test_connect_requires_session(client, mc):
    assert client.post("/api/munin-code/connect").status_code == 401


def test_connect_code_format_and_commands(client, mc, gw_env):
    body = _connect(client)
    assert re.fullmatch(r"[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}", body["code"])
    expires = datetime.fromisoformat(body["expires_at"])
    left = expires - datetime.now(timezone.utc)
    assert timedelta(minutes=14) < left <= timedelta(minutes=15)
    code = body["code"]
    assert body["linux"] == f"curl -fsSL https://example.org/munin-code/install.sh | sh -s -- {code}"
    assert body["windows"] == (
        'powershell -NoProfile -ExecutionPolicy Bypass -Command "& ([scriptblock]::Create('
        f'(irm https://example.org/munin-code/install.ps1))) -Code {code}"')
    # Stored hashed, never in clear.
    conn = gw_env.get_db()
    rows = conn.execute("SELECT * FROM munin_code_codes").fetchall()
    conn.close()
    assert len(rows) == 1
    assert rows[0]["code_hash"] == gw_env.hash_key(code.replace("-", ""))
    assert code not in json.dumps([dict(r) for r in rows])


def test_connect_keeps_at_most_five_open(client, mc, gw_env):
    codes = [_connect(client)["code"] for _ in range(7)]
    now = datetime.now(timezone.utc).isoformat()
    conn = gw_env.get_db()
    n = conn.execute("SELECT COUNT(*) FROM munin_code_codes WHERE user_key='u7' AND used_at IS NULL "
                     "AND expires_at > ?", (now,)).fetchone()[0]
    conn.close()
    assert n == 5
    # The two oldest no longer work, the newest does.
    assert _redeem(client, codes[0]).status_code == 400
    assert _redeem(client, codes[1]).status_code == 400
    assert _redeem(client, codes[-1]).status_code == 200


def test_connect_not_on_api_host_without_identity(client, mc):
    """The api host strips identity headers; a Bearer key alone is not a session."""
    r = client.post("/api/munin-code/connect", headers={"Authorization": "Bearer sk-munin-x"})
    assert r.status_code == 401


# ── redeem ──────────────────────────────────────────────────────────────────

def test_redeem_creates_named_key(client, mc, gw_env):
    code = _connect(client)["code"]
    r = _redeem(client, code.lower(), hostname="Ann's  Laptop; rm -rf /" + "x" * 60)
    assert r.status_code == 200, r.text
    body = r.json()
    key = body["api_key"]
    assert key.startswith("sk-munin-") and len(key) == 9 + 32
    assert body["key_name"].startswith("Munin Code (Anns Laptop rm -rf ")
    inner = body["key_name"][len("Munin Code ("):-1]
    assert len(inner) <= 40
    assert body["settings"]["modelProviders"]["openai"][0]["baseUrl"] == "https://api.example.org/v1"
    assert body["latest"] is None
    conn = gw_env.get_db()
    row = conn.execute("SELECT * FROM api_keys").fetchone()
    conn.close()
    assert row["key_hash"] == gw_env.hash_key(key)
    assert row["key_prefix"] == key[:16]
    assert row["user_email"] == "u7"
    assert row["name"] == body["key_name"]
    assert gw_env.validate_api_key(key)["email"] == "u7"


def test_redeem_single_use(client, mc):
    code = _connect(client)["code"]
    assert _redeem(client, code).status_code == 200
    r = _redeem(client, code)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_code"


def test_redeem_unknown_and_malformed(client, mc):
    for bad in ("ABCD-EFGH", "short", "", "IIII-OOOO"):
        r = _redeem(client, bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_code"
    r = _redeem(client, "ABCD-EFGH", platform="mac-arm64")
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"


def test_redeem_expired(client, mc, gw_env):
    code = _connect(client)["code"]
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    conn = gw_env.get_db()
    conn.execute("UPDATE munin_code_codes SET expires_at = ?", (past,))
    conn.commit()
    conn.close()
    r = _redeem(client, code)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_code"


def test_client_ip_trusts_forwarded_only_from_loopback(mc):
    from types import SimpleNamespace as NS

    def req(peer, xff=None):
        return NS(client=NS(host=peer), headers={"X-Forwarded-For": xff} if xff else {})

    assert mc.client_ip(req("127.0.0.1", "1.2.3.4")) == "1.2.3.4"
    assert mc.client_ip(req("127.0.0.1", "6.6.6.6, 1.2.3.4")) == "1.2.3.4"
    assert mc.client_ip(req("127.0.0.1")) == "127.0.0.1"
    assert mc.client_ip(req("8.8.8.8", "1.2.3.4")) == "8.8.8.8"


def test_redeem_rate_limited_per_ip(client, mc, monkeypatch):
    # TestClient's peer is "testclient"; take the forwarded address as Caddy's.
    monkeypatch.setattr(mc, "client_ip", lambda r: r.headers["X-Forwarded-For"].split(",")[-1].strip())
    for _ in range(10):
        assert _redeem(client, "ABCD-EFGH", ip="198.51.100.1").status_code == 400
    assert _redeem(client, "ABCD-EFGH", ip="198.51.100.1").status_code == 429
    # Another address is not affected; the rightmost forwarded entry counts.
    assert _redeem(client, "ABCD-EFGH", ip="198.51.100.1, 198.51.100.2").status_code == 400


# ── settings.json ───────────────────────────────────────────────────────────

def test_settings_from_facts(client, mc):
    r = client.get("/munin-code/settings.json")
    assert r.status_code == 200
    s = r.json()
    assert "sk-munin" not in r.text and "apiKey" not in r.text
    p = s["modelProviders"]["openai"][0]
    assert p == {
        "id": "munin", "name": "Munin (Qwen4-35B-A3B)", "envKey": "MUNIN_API_KEY",
        "baseUrl": "https://api.example.org/v1",
        "generationConfig": {"contextWindowSize": 262144, "modalities": {"image": False}},
    }
    assert s["security"]["auth"]["selectedType"] == "openai"
    assert s["model"] == {"name": "munin", "catalogRefresh": False}
    assert s["privacy"]["usageStatisticsEnabled"] is False
    assert s["general"]["enableAutoUpdate"] is False
    ui = s["ui"]
    assert ui["customBannerTitle"] == "Munin Code"
    assert ui["customBannerSubtitle"] == "powered by Qwen Code"
    assert ui["hideTips"] is False
    art = ui["customAsciiArt"]
    lines = art.split("\n")
    assert 8 <= len(lines) <= 12 and max(map(len, lines)) <= 30
    assert art.isascii()
    assert "approvalMode" not in r.text


def test_settings_defaults_without_facts(client, mc, gw_env, monkeypatch):
    async def none():
        return {"available": False, "stale": True}

    monkeypatch.setattr(gw_env, "get_system_facts", none)
    p = client.get("/munin-code/settings.json").json()["modelProviders"]["openai"][0]
    assert p["name"] == "Munin"
    assert p["generationConfig"] == {"contextWindowSize": 131072, "modalities": {"image": True}}


# ── mirror, latest.json, files ──────────────────────────────────────────────

BLOBS = {
    "qwen-code-linux-x64.tar.gz": b"linux x64 build",
    "qwen-code-linux-arm64.tar.gz": b"linux arm64 build",
    "qwen-code-win-x64.zip": b"windows build",
}
PLATS = {"linux-x64": "qwen-code-linux-x64.tar.gz", "linux-arm64": "qwen-code-linux-arm64.tar.gz",
         "win-x64": "qwen-code-win-x64.zip"}


def _approved(version, blobs=BLOBS, bad=None):
    assets = {}
    for plat, name in PLATS.items():
        sha = hashlib.sha256(blobs[name]).hexdigest()
        if name == bad:
            sha = "0" * 64
        assets[plat] = {"name": name, "sha256": sha}
    return {"version": version, "tag": f"v{version}", "tested_at": "2026-12-18T00:00:00+00:00",
            "assets": assets, "suite": {"passed": 5, "total": 5}}


@pytest.fixture
def fake(gw_env, mc, monkeypatch):
    state = {"approved": None, "downloads": []}

    def cluster(request):
        assert request.url.path == "/api/munin-code/approved"
        if state["approved"] is None:
            return httpx.Response(404, json={"detail": "none approved"})
        return httpx.Response(200, json=state["approved"])

    def github(request):
        state["downloads"].append(str(request.url))
        m = re.fullmatch(r"/QwenLM/qwen-code/releases/download/(v[^/]+)/([^/]+)", request.url.path)
        assert m, request.url
        return httpx.Response(200, content=BLOBS[m.group(2)])

    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url="http://cluster", transport=httpx.MockTransport(cluster)))
    monkeypatch.setattr(mc, "_download_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(github), follow_redirects=True))
    return state


def run(coro):
    return asyncio.run(coro)


def test_latest_404_then_published(client, mc, fake):
    assert client.get("/munin-code/latest.json").status_code == 404
    assert run(mc.mirror_once()) == "none-approved"
    assert client.get("/munin-code/latest.json").status_code == 404

    fake["approved"] = _approved("0.30.6")
    assert run(mc.mirror_once()) == "published"
    assert len(fake["downloads"]) == 3
    assert all(u.startswith("https://github.com/QwenLM/qwen-code/releases/download/v0.30.6/")
               for u in fake["downloads"])
    assert sorted(p.name for p in (mc.MIRROR_DIR / "0.30.6").iterdir()) == sorted(
        [*BLOBS, "manifest.json"])

    r = client.get("/munin-code/latest.json")
    assert r.status_code == 200
    latest = r.json()
    assert latest["version"] == "0.30.6" and latest["tag"] == "v0.30.6" and latest["promoted_at"]
    a = latest["assets"]["win-x64"]
    assert a == {"url": "https://example.org/munin-code/files/0.30.6/qwen-code-win-x64.zip",
                 "sha256": hashlib.sha256(BLOBS["qwen-code-win-x64.zip"]).hexdigest(),
                 "size": len(BLOBS["qwen-code-win-x64.zip"])}
    assert set(latest["assets"]) == set(PLATS)

    f = client.get("/munin-code/files/0.30.6/qwen-code-linux-x64.tar.gz")
    assert f.status_code == 200 and f.content == BLOBS["qwen-code-linux-x64.tar.gz"]
    assert client.get("/munin-code/files/0.30.6/manifest.json").status_code == 404
    assert client.get("/munin-code/files/..%2F..%2Fetc/passwd").status_code == 404

    # Second pass: nothing to do, nothing downloaded.
    assert run(mc.mirror_once()) == "current"
    assert len(fake["downloads"]) == 3

    # Redeem now carries latest.
    code = _connect(client)["code"]
    assert _redeem(client, code).json()["latest"]["version"] == "0.30.6"


def test_bad_sha_publishes_nothing(client, mc, fake):
    fake["approved"] = _approved("0.30.6", bad="qwen-code-win-x64.zip")
    assert run(mc.mirror_once()) == "failed"
    assert client.get("/munin-code/latest.json").status_code == 404
    assert not (mc.MIRROR_DIR / "0.30.6").exists()
    assert [p.name for p in mc.MIRROR_DIR.iterdir()] == []
    assert client.get("/munin-code/files/0.30.6/qwen-code-linux-x64.tar.gz").status_code == 404


def test_bad_sha_keeps_previous_version(client, mc, fake):
    fake["approved"] = _approved("0.30.6")
    assert run(mc.mirror_once()) == "published"
    fake["approved"] = _approved("0.31.0", bad="qwen-code-linux-arm64.tar.gz")
    assert run(mc.mirror_once()) == "failed"
    assert client.get("/munin-code/latest.json").json()["version"] == "0.30.6"


def test_malformed_approval_ignored(client, mc, fake):
    bad = _approved("0.30.6")
    bad["version"] = "../../etc"
    fake["approved"] = bad
    assert run(mc.mirror_once()) == "error"
    assert fake["downloads"] == []


def test_prunes_to_two_versions(client, mc, fake):
    for v in ("0.30.6", "0.31.0", "0.32.1"):
        fake["approved"] = _approved(v)
        assert run(mc.mirror_once()) == "published"
    kept = sorted(p.name for p in mc.MIRROR_DIR.iterdir() if p.is_dir())
    assert kept == ["0.31.0", "0.32.1"]
    assert client.get("/munin-code/latest.json").json()["version"] == "0.32.1"
    assert client.get("/munin-code/files/0.30.6/qwen-code-win-x64.zip").status_code == 404
    assert client.get("/munin-code/files/0.31.0/qwen-code-win-x64.zip").status_code == 200


def test_rollback_reuses_mirrored_copy(client, mc, fake):
    fake["approved"] = _approved("0.30.6")
    run(mc.mirror_once())
    fake["approved"] = _approved("0.31.0")
    run(mc.mirror_once())
    n = len(fake["downloads"])
    fake["approved"] = _approved("0.30.6")
    assert run(mc.mirror_once()) == "published"
    assert len(fake["downloads"]) == n
    assert client.get("/munin-code/latest.json").json()["version"] == "0.30.6"
