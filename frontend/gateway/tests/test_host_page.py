"""Embedded mode: the gateway serves Munin's page (host_page.py)."""
import asyncio
import os
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import host_page
from product import Product

from .test_host_login import HOST, ORIGIN, embedded, put, seen, user  # noqa: F401
from .test_user_blocks import BLOCKED, calls, set_block, world  # noqa: F401

FRONTEND = Path(__file__).resolve().parents[2]
INDEX = """<!doctype html>
<html lang="en"><head>
<meta name="munin-base" content="/">
<meta name="munin-embedded" content="0">
<link rel="icon" href="/shared/favicon.svg" /><link href="//elsewhere.example/x"><a data-src="/keep">
<script type="module" crossorigin src="/assets/index-1a.js"></script>
</head><body><div id="root"></div></body></html>
"""
LOCKED = "sandbox; default-src 'none'"
HTML = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch, embedded):  # noqa: F811
    """Before gw_env. The policy is the real one."""
    at = tmp_path / "munin"
    for path, text in {"chat/index.html": INDEX, "chat/assets/index-1a.js": "run()", "chat/assets/.hidden": "x",
                       "chat/assets/sub/f.woff2": "font", "chat/vad/1/model.onnx": "model", "chat/vad/1/ort.wasm": "wasm",
                       "chat/icons/a.png": "png", "chat/demo/demo.json": "{}", "chat/sw.js": "sw", "chat/manifest.json": "{}",
                       "shared/style.css": "css", "shared/favicon.svg": "<svg/>", "secret.txt": "SECRET",
                       "chat/.env": "SECRET"}.items():
        (at / path).parent.mkdir(parents=True, exist_ok=True)
        (at / path).write_text(text)
    (at / "caddy").mkdir()
    (at / "caddy/chat-csp.caddy").write_text((FRONTEND / "caddy/chat-csp.caddy").read_text())
    monkeypatch.setattr(host_page, "ROOT", at)
    return at


def policies(r):
    return r.headers.get_list("content-security-policy")


# ── The page ─────────────────────────────────────────────────────────────────

def test_index_says_where_it_is(client):
    put(client)
    r = client.get("/", headers=user())
    assert r.status_code == 200
    assert r.text == (INDEX.replace('munin-base" content="/"', 'munin-base" content="/munin/"')
                      .replace('munin-embedded" content="0"', 'munin-embedded" content="1"')
                      .replace('href="/shared/favicon.svg"', 'href="/munin/shared/favicon.svg"')
                      .replace(' src="/assets/', ' src="/munin/assets/'))
    assert r.headers["content-type"] == "text/html; charset=utf-8"
    assert r.headers["cache-control"] == "no-cache, private"
    assert r.headers["x-content-type-options"] == "nosniff"
    head = client.head("/", headers=user())
    assert (head.status_code, head.headers["content-length"]) == (200, r.headers["content-length"])


def test_the_page_has_the_name_of_the_installation(client, root, monkeypatch):
    ada = Product(name="Ada Lab", logo="ada.svg", accent_dark="#aabbcc", accent_light="#112233", imprint_url="https://example.org/i?a=1&b=2")
    monkeypatch.setattr(host_page, "PRODUCT", ada)
    (root / "chat/index.html").write_text((FRONTEND / "webui/index.html").read_text())
    (root / "brand").mkdir()
    for name in ("ada.svg", "other.svg"):
        (root / "brand" / name).write_text("<svg/>")
    put(client)
    page = client.get("/", headers=user()).text
    assert '<meta name="munin-product" content="Ada Lab">' in page and "<title>Chat - Ada Lab</title>" in page
    assert '<meta name="munin-imprint" content="https://example.org/i?a=1&amp;b=2">' in page
    assert page.count('href="/munin/brand/ada.svg"') == 3 and 'url("/munin/brand/ada.svg")' in page
    assert 'href="/munin/shared/brand-colors.css"' in page and "--brand-dark:#aabbcc;--brand-light:#112233" in page
    assert not re.search(r'(?:src|href|url\()="?/(?!munin/|/)', page)
    # Of the folder that one file, and nothing else.
    assert client.get("/brand/ada.svg", headers=user()).text == "<svg/>"
    for path in ("other.svg", "", "../secret.txt", "ada.svg/", "%2e%2e/secret.txt"):
        assert client.get(f"/brand/{path}", headers=user()).status_code == 404, path


def test_page_addresses_and_nothing_else(client, seen):  # noqa: F811
    put(client, admin=True)
    page = client.get("/", headers=user()).text
    for path in ("/c/abc", "/c/a/b", "/c", "/knowledge", "/knowledge/x.y", "/compute", "/compute/new", "/jobs/7", "/demo",
                 "/?project=p"):
        r = client.get(path, headers=user(), follow_redirects=False)
        assert (r.status_code, r.text) == (200, page), path
    for path in ("/api/chats", "/api", "/paper/10.1/x/pdf", "/v1/models", "/auth/me", "/auth/x", "/host/x", "/sw.js",
                 "/manifest.json", "/docs", "/redoc", "/openapi.json", "/metrics", "/index.html", "/cx", "/demo/", "/assets",
                 "/assets/", "/shared", "/login", "/admin/users", "/search", "/knowledgex", "/c/%2e%2e/x",
                 "/munin/", "/.env", "/c%2Fx%2F..", "/favicon.ico"):
        r = client.get(path, headers=user(**HTML), follow_redirects=False)
        assert "munin-base" not in r.text and not r.is_redirect, path
        assert policies(r) == [LOCKED], path
    for method in ("POST", "PUT", "DELETE"):
        for path in ("/", "/c/x", "/assets/index-1a.js"):
            assert client.request(method, path, headers=user()).status_code == 405


def test_the_policy_has_one_source(client, root):
    put(client)
    source = re.search(r'"(.+)"', (FRONTEND / "caddy/chat-csp.caddy").read_text().splitlines()[-1]).group(1)
    wanted = [" ".join(r.replace("{args[0]}", "").split()) for r in source.split(";")]
    wanted = [r for r in wanted if not r.startswith("frame-ancestors")]
    assert len(wanted) > 10
    for path in ("/", "/assets/index-1a.js", "/shared/style.css"):
        [got] = policies(client.get(path, headers=user()))
        assert got.split("; ") == [*wanted, f"frame-ancestors 'self' http://localhost:3000 {ORIGIN}"], path
    # Changed there, changed here, whether or not the line names the frames itself.
    (root / "caddy/chat-csp.caddy").write_text(
        "header Content-Security-Policy \"default-src 'self' {args[0]}; frame-ancestors 'self'; img-src data:\"\n")
    assert policies(client.get("/", headers=user())) == [
        f"default-src 'self'; img-src data:; frame-ancestors 'self' http://localhost:3000 {ORIGIN}"]


@pytest.mark.parametrize("text", [None, "", "# nothing\n", 'header Content-Security-Policy "default-src {args[1]}"\n',
                                  'header Content-Security-Policy "a"\nheader Content-Security-Policy "b"\n'])
def test_without_a_policy_there_is_no_page(client, root, text):
    put(client)
    path = root / "caddy/chat-csp.caddy"
    path.unlink() if text is None else path.write_text(text)
    for address in ("/", "/assets/index-1a.js"):
        r = client.get(address, headers=user())
        assert (r.status_code, r.json()["error"]["code"], policies(r)) == (503, "page_not_ready", [LOCKED])


def test_the_page_may_come_later_and_change(client, root, caplog):
    """A build copied by hand may be seen half done."""
    put(client)
    index = root / "chat/index.html"
    index.unlink()
    r = client.get("/c/x", headers=user(**HTML))
    assert r.status_code == 503 and "<p>Munin&#x27;s page is not ready yet." in r.text and r.headers["retry-after"]
    assert "webui in COMPOSE_PROFILES" in caplog.text       # an installation from before the page lacks it
    index.write_text(INDEX[:-20])          # half of it
    assert client.get("/", headers=user()).status_code == 503
    index.write_text("<html><head></head></html>")      # a build that knows no path
    assert client.get("/", headers=user()).status_code == 503
    index.write_text(INDEX)
    assert "index-1a.js" in client.get("/", headers=user()).text
    index.write_text(INDEX.replace("index-1a", "index-2b"))
    os.utime(index, ns=(1, 1))              # `cp -a` keeps the older time of the build
    assert "index-2b.js" in client.get("/", headers=user()).text
    index.write_text(INDEX.replace("index-1a", "index-3cc"))
    os.utime(index, ns=(1, 1))              # another build with the same time
    assert "index-3cc.js" in client.get("/", headers=user()).text


# ── Files ────────────────────────────────────────────────────────────────────

def test_files_need_the_secret_and_no_person(client, gw_env):
    put(client)
    set_block(gw_env, "h-ada")
    for who in (HOST, user("nobody"), user("ada")):
        for path, text, kind in (
                ("/assets/index-1a.js", "run()", "text/javascript; charset=utf-8"), ("/assets/sub/f.woff2", "font", "font/woff2"),
                ("/vad/1/model.onnx", "model", "application/octet-stream"), ("/vad/1/ort.wasm", "wasm", "application/wasm"),
                ("/icons/a.png", "png", "image/png"), ("/demo/demo.json", "{}", "application/json"),
                ("/shared/style.css", "css", "text/css; charset=utf-8"), ("/shared/favicon.svg", "<svg/>", "image/svg+xml")):
            r = client.get(path, headers=who)
            assert (r.status_code, r.text, r.headers["content-type"]) == (200, text, kind), path
            assert r.headers["x-content-type-options"] == "nosniff" and len(policies(r)) == 1
            assert r.headers["cache-control"] == ("private, max-age=31536000, immutable" if path.startswith("/assets/")
                                                  else "private, no-cache")
            assert client.head(path, headers=who).headers["content-length"] == str(len(text))
    for headers in ({}, {"X-Munin-Host-User": "ada"}, {"X-Munin-Host-Token": "x" * 40}):
        r = client.get("/assets/index-1a.js", headers=headers)
        assert (r.status_code, r.json()["error"]["code"]) == (401, "host_required")
    assert client.get("/", headers=HOST).status_code == 400         # the page itself needs a person
    assert client.post("/assets/index-1a.js", headers={**HOST, "Origin": ORIGIN}).status_code == 400   # all but reading too


def test_files_are_revalidated_and_sent_in_parts(client, root):
    first = client.get("/shared/style.css", headers=HOST)
    asked = {**HOST, "If-None-Match": first.headers["etag"]}
    again = client.get("/shared/style.css", headers=asked)
    assert (again.status_code, again.content) == (304, b"")
    assert again.headers["cache-control"] == "private, no-cache" and len(policies(again)) == 1
    (root / "shared/style.css").write_text("new css")
    assert client.get("/shared/style.css", headers=asked).text == "new css"
    part = client.get("/vad/1/model.onnx", headers={**HOST, "Range": "bytes=1-2"})
    assert (part.status_code, part.text) == (206, "od")


def test_a_missing_file_is_404(client):
    put(client)
    for path in ("/assets/index-0.js", "/assets/sub", "/assets/sub/", "/assets/index-1a.js/", "/shared/x/y", "/vad/1", "/demo/x",
                 "/icons/" + "a" * 5000, "/assets/index-1a.js%20"):
        r = client.get(path, headers=user(**HTML))
        assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found"), path
        assert r.headers["cache-control"] == "no-store" and policies(r) == [LOCKED]


def test_no_path_leaves_the_folders(world, root):  # noqa: F811
    """Over a real connection: httpx would tidy the paths up."""
    (root / "chat/assets/out.txt").symlink_to(root / "secret.txt")
    (root / "chat/assets/index.txt").symlink_to(root / "chat/index.html")      # inside the build, outside the folder
    (root / "chat/assets/hid.txt").symlink_to(root / "chat/assets/.hidden")
    (root / "chat/assets/dir").symlink_to(root)
    (root / "chat/assets/loop").symlink_to(root / "chat/assets/loop")
    (root / "chat/assets/near.txt").symlink_to(root / "chat/assets/index-1a.js")
    (root / "chat/assets/a\\b.txt").write_text("SECRET")
    os.mkfifo(root / "chat/assets/pipe")        # opening it would wait for ever
    (root / "chat/demo/demo.json").unlink()
    (root / "chat/demo").rmdir()
    (root / "chat/demo").symlink_to(root)

    async def ask(port, path, *more):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        lines = [f"GET {path} HTTP/1.1", "Host: x", "Connection: close", *(f"{k}: {v}" for k, v in HOST.items()), *more]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        data = await asyncio.wait_for(reader.read(), 10)
        writer.close()
        return data

    async def go():
        async with world(up=()) as w:
            port = w.gateway.port
            assert b"200 OK" in await ask(port, "/assets/near.txt")
            for path in ("/assets/../../secret.txt", "/assets/%2e%2e/%2e%2e/secret.txt", "/assets/..%2f..%2fsecret.txt",
                         "/assets/%252e%252e/%252e%252e/secret.txt", "/assets/..%5c..%5csecret.txt", "/assets/a%5cb.txt",
                         "/assets//etc/passwd", "/assets/%2Fetc%2Fpasswd", "/shared/../chat/.env", "/shared/../secret.txt",
                         "/assets/.hidden", "/assets/%2ehidden", "/assets/./index-1a.js", "/assets/sub/../index-1a.js",
                         "/assets/out.txt", "/assets/index.txt", "/assets/hid.txt", "/assets/dir/secret.txt", "/assets/loop",
                         "/demo/secret.txt", "/assets/pipe", "/assets/%ff"):
                got = await ask(port, path)
                assert got.startswith(b"HTTP/1.1 404") and b"SECRET" not in got, path
            async with httpx.AsyncClient(base_url=w.gateway.url, headers=HOST) as host:
                await host.put("/host/users/ada", json={"name": "Ada"})
            assert b"munin-base" in await ask(port, "/c/x", "X-Munin-Host-User: ada")
            for path in ("//", "//c/x", "//assets/index-1a.js", "/c/../x", "/c/%2e%2e/%2e%2e/api/chats", "/.", "/%2e%2e"):
                got = await ask(port, path, "X-Munin-Host-User: ada")
                assert got.startswith(b"HTTP/1.1 404") and b"munin-base" not in got, path
            for path in ("/assets/index-1a.js%00", "/assets/%00/../index-1a.js", "/assets/a%0a"):
                assert b"invalid_path" in await ask(port, path), path
    asyncio.run(go())


# ── Refusals ─────────────────────────────────────────────────────────────────

def test_a_person_gets_a_sentence(client, gw_env, monkeypatch):
    put(client)
    set_block(gw_env, "h-ada")
    for who, status, says in ((user("ada"), 403, "Your access has been blocked by an admin."),
                              (user("eve"), 403, "This user has not been registered with Munin."),
                              ({}, 401, "Open Munin through the application it is part of."),
                              (user("<script>"), 400, "X-Munin-Host-User must name one user.")):
        for path in ("/", "/c/<b>x", "/knowledge"):
            r = client.get(path, headers={**who, **HTML})
            assert r.status_code == status and says in r.text, (path, r.text)
            assert r.headers["content-type"] == "text/html; charset=utf-8"
            assert (r.headers["cache-control"], policies(r)) == ("no-store", [LOCKED])
            assert int(r.headers["content-length"]) == len(r.content)
            assert "<script" not in r.text and "<b>" not in r.text and "error" not in r.text
            assert client.head(path, headers={**who, **HTML}).status_code == status
        # The page's own requests, and everything that is not an address of it, get JSON.
        assert "error" in client.get("/", headers={**who, "Accept": "*/*"}).json()
        assert "error" in client.get("/api/chats", headers={**who, **HTML}).json()

    def broken():
        raise OSError("disk")
    monkeypatch.setattr(gw_env, "get_db", broken)
    r = client.get("/", headers=user(**HTML))
    assert r.status_code == 503 and "<p>Munin cannot look up its users right now." in r.text
    assert r.headers["retry-after"] == "5"


def test_blocked_people_do_not_get_the_page(client, gw_env):
    put(client)
    assert client.get("/c/x", headers=user()).status_code == 200
    set_block(gw_env, "h-ada")
    assert client.get("/c/x", headers=user()).json() == BLOCKED


# ── The lock on everything else ──────────────────────────────────────────────

def test_every_other_answer_is_locked(client, gw_env, seen):  # noqa: F811
    client = TestClient(gw_env.app, raise_server_exceptions=False)      # some routes crash without a body
    put(client, admin=True)
    todo = [*calls(gw_env.app, public=False), *calls(gw_env.app, public=True), ("GET", "/no/such"), ("GET", "/api/files/x")]
    for headers in (user(), {}):
        for method, path in todo:
            r = client.request(method, path, headers=headers)
            assert r.headers.get_list("x-content-type-options") == ["nosniff"], (method, path)
            if "frame-ancestors" in (r.headers.get("content-security-policy") or ""):
                assert r.status_code == 200 and headers and host_page.is_page(path), (method, path)
            else:
                assert policies(r) == [LOCKED], (method, path)


def test_a_policy_from_the_backend_stays(client, gw_env, monkeypatch):
    def handler(request):
        async def body():
            yield b"<script>1</script>"
        return httpx.Response(200, content=body(), headers={
            "Content-Type": "text/html", "Content-Security-Policy": "default-src 'self'", "X-Content-Type-Options": "nosniff"})
    monkeypatch.setattr(gw_env, "http_client", httpx.AsyncClient(
        base_url="http://cluster", transport=httpx.MockTransport(handler)))
    put(client)
    for path in ("/api/artifacts/c/a", "/api/jobs/1/files/x.html", "/api/chats", "/paper/10.1/x/pdf"):
        r = client.get(path, headers=user())
        assert policies(r)[-1] == LOCKED, path
        assert r.headers.get_list("x-content-type-options") == ["nosniff"]
        if path != "/paper/10.1/x/pdf":
            assert policies(r) == ["default-src 'self'", LOCKED], path


def test_a_crash_is_locked_too(gw_env, monkeypatch):
    gw_env.init_db()

    def crash(*a, **k):
        raise RuntimeError("bug")
    with TestClient(gw_env.app, raise_server_exceptions=False) as client:
        put(client)
        monkeypatch.setattr(host_page, "find_file", crash)
        r = client.get("/assets/index-1a.js", headers=HOST)
        assert (r.status_code, r.json()["error"]["code"], policies(r)) == (500, "internal_error", [LOCKED])
        monkeypatch.setattr(host_page.Watched, "get", crash)
        r = client.get("/", headers=user(**HTML))
        assert r.status_code == 500 and "<p>Something went wrong in Munin.</p>" in r.text and "bug" not in r.text


# ── What is shipped ──────────────────────────────────────────────────────────

def test_the_image_has_every_module():
    gateway = FRONTEND / "gateway"
    copied = re.search(r"^COPY (main\.py .*) \./$", (gateway / "Dockerfile").read_text(), re.M).group(1).split()
    assert {p.name for p in gateway.glob("*.py")} <= set(copied)


def test_the_folders_are_mounted_where_they_are_read():
    import yaml
    mounts = yaml.safe_load((FRONTEND / "embedded.yml").read_text())["services"]["api-gateway"]["volumes"]
    assert sorted(m.split("}", 1)[1] for m in mounts) == [
        "/caddy:/srv/munin/caddy:ro", "/static/chat:/srv/munin/chat:ro", "/static/shared:/srv/munin/shared:ro",
        "/static/shared}:/srv/munin/brand:ro"]
    assert 'ROOT = Path("/srv/munin")' in (FRONTEND / "gateway/host_page.py").read_text()
    assert "/srv/munin" not in (FRONTEND / "docker-compose.yml").read_text()


def test_every_kind_of_shared_file_has_a_type():
    names = [p for p in (FRONTEND / "static/shared").rglob("*") if p.is_file()]
    assert names and {p.suffix for p in names} <= set(host_page.TYPES)
