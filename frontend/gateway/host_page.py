"""Embedded mode: Munin's page under the host's path.

docs/adr/0016-embedded-mode.md, "D7 in detail". In Munin itself Caddy serves the
page. It does not run in embedded mode, so the gateway does it, from the same
build. Nothing here is registered without MUNIN_EMBEDDED.

The page: index.html says which path it is under, for the script and in its own
links. The host removes that path again before it passes a request on.

The headers: the page runs on the host's own address. So everything else that
comes from here (files of chats, papers, JSON) is locked: opened as a page it
could otherwise act as one of the host's.
"""

import json
import logging
import os
import re
import stat
from html import escape
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.staticfiles import NotModifiedResponse, StaticFiles

from api_access import _err
from product import PRODUCT, Product, head_html

log = logging.getLogger("api-gateway.host-page")

# frontend/embedded.yml mounts the chat build, static/shared and caddy/ here.
ROOT = Path("/srv/munin")

# What is a file, and what is an address of the page. Nothing else is answered
# here, so an unknown address can never turn into the page.
FILES = {"assets": "chat/assets", "vad": "chat/vad", "icons": "chat/icons", "demo": "chat/demo", "shared": "shared",
         "brand": "brand"}
PAGES = ("c", "knowledge", "compute", "jobs")      # and what is below; also "/" and "/demo"
READ = ("GET", "HEAD")

# What Munin's own addresses begin with. The host's path for Munin must not begin
# like that: "/api/chats" in a stored answer would look as if it had the path already.
# scripts/configure.sh has the same list.
OWN = frozenset((*FILES, *PAGES, "api", "paper", "auth", "host"))

# Opened in a tab: no script, no form, nothing loaded, and not the host's origin.
LOCKED = "sandbox; default-src 'none'"

# Named here, so that it does not depend on the machine's own list.
TYPES = {
    ".css": "text/css", ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript",
    ".json": "application/json", ".txt": "text/plain", ".wasm": "application/wasm",
    ".png": "image/png", ".svg": "image/svg+xml", ".webp": "image/webp", ".jpg": "image/jpeg",
    ".ttf": "font/ttf", ".woff": "font/woff", ".woff2": "font/woff2",
}


# ── Addresses ────────────────────────────────────────────────────────────────

def is_file(path: str) -> bool:
    _, _, rest = path.partition("/")
    name, _, rest = rest.partition("/")
    return path.startswith("/") and name in FILES and rest != ""


def is_page(path: str) -> bool:
    if path in ("/", "/demo"):
        return True
    parts = path.split("/")
    return parts[0] == "" and parts[1:2] != [] and parts[1] in PAGES and not {".", ".."} & set(parts)


def find_file(name: str, rest: str) -> tuple[Path, os.stat_result] | None:
    """The file with this address. None for everything that is not a plain file in its folder."""
    parts = rest.split("/")
    if any(not p or p.startswith(".") or "\\" in p for p in parts):
        return None
    if name == "brand" and rest != PRODUCT.logo:    # the folder is the operator's, one file is public
        return None
    top, _, below = FILES[name].partition("/")
    try:
        # Only the mounted folder itself may be a link.
        folder = (ROOT / top).resolve(strict=True) / below
        found = folder.joinpath(*parts).resolve(strict=True)
        info = found.stat()
    except (OSError, ValueError, RuntimeError):     # not there, NUL in the name, links in a circle
        return None
    if not stat.S_ISREG(info.st_mode) or not found.is_relative_to(folder):
        return None
    if any(p.startswith(".") for p in found.relative_to(folder).parts):
        return None
    return found, info


# ── The page ─────────────────────────────────────────────────────────────────

class Watched:
    """A file's text, parsed again when the file has changed. OSError: not there. ValueError: not usable."""

    def __init__(self, path: Path, parse) -> None:
        self.path, self.parse = path, parse
        self.stamp = self.value = None

    def get(self) -> str:
        # Before reading: a change in between is then seen the next time.
        info = self.path.stat()
        stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
        if stamp != self.stamp:
            self.value = self.parse(self.path.read_text(encoding="utf-8"))
            self.stamp = stamp
        return self.value


BASE_META = '<meta name="munin-base" content="/">'
EMBEDDED_META = '<meta name="munin-embedded" content="0">'


def page_under(base: str, html: str) -> str:
    """index.html for this path. `base` has a slash at both ends."""
    if html.count(BASE_META) != 1 or html.count(EMBEDDED_META) != 1 or "</html>" not in html:
        raise ValueError("index.html is incomplete or from an older Munin. Build the page again (webui-build).")
    html = re.sub(r'(\s(?:src|href)=")/(?!/)', lambda m: m[1] + base, html)
    return (html.replace(BASE_META, BASE_META.replace('"/"', f'"{base}"'))
            .replace(EMBEDDED_META, EMBEDDED_META.replace('"0"', '"1"')))


def page_named(product: Product, base: str, html: str) -> str:
    """The page with this installation's name, colours, logo and links, as webui/publish.sh
    writes them. It may have been there already, so the result is the same twice."""
    if product == Product():
        return html
    values = {"product": product.name, "logo": product.logo, "contact": product.contact_url,
              "imprint": product.imprint_url, "privacy": product.privacy_url}
    for name, value in values.items():
        html, n = re.subn(rf'(<meta name="munin-{name}" content=")[^"]*(">)', lambda m: m[1] + escape(value) + m[2], html)
        if n != 1:
            raise ValueError("index.html is from an older Munin. Build the page again (webui-build).")
    html = re.sub(r"<title>[^<]*</title>", lambda m: f"<title>Chat - {escape(product.name)}</title>", html, count=1)
    if product.logo:
        html = re.sub(r'(<link rel="(?:icon|apple-touch-icon)")[^>]*>', lambda m: f'{m[1]} href="{base}brand/{product.logo}">', html)
    html = re.sub(r"<!--brand-->.*?<!--/brand-->", "", html)
    return html.replace("</head>", f"<!--brand-->{head_html(product, base)}<!--/brand--></head>", 1)


def page_policy(origins, caddy: str) -> str:
    """The policy of caddy/chat-csp.caddy, without the login's address, for a page in the host's frame."""
    found = re.findall(r'^header Content-Security-Policy "([^"]+)"$', caddy, re.M)
    if len(found) != 1:
        raise ValueError("no policy found in chat-csp.caddy")
    rules = [" ".join(r.replace("{args[0]}", "").split()) for r in found[0].split(";")]
    # Of two rules with one name the browser takes the first.
    rules = [r for r in rules if r and r.split()[0] != "frame-ancestors"]
    if any(c in r for r in rules for c in "{}"):
        raise ValueError("chat-csp.caddy has a placeholder the gateway does not know")
    return "; ".join([*rules, " ".join(["frame-ancestors 'self'", *sorted(origins)])])


def _not_built(e: Exception) -> JSONResponse:
    log.warning("the page cannot be shown: %s: %s. webui-build makes it; that needs webui in COMPOSE_PROFILES (.env).",
                type(e).__name__, e)
    r = _err(503, "page_not_ready", f"{PRODUCT.name}'s page is not ready yet. Try again in a few minutes.")
    r.headers["Retry-After"] = "30"
    return r


# ── Headers on every answer ──────────────────────────────────────────────────

def _sentence(body: bytes) -> bytes:
    """For a person instead of JSON. The messages are Munin's own; nothing in them comes from the request."""
    try:
        text = str(json.loads(body)["error"]["message"])
    except (ValueError, KeyError, TypeError):
        text = f"{PRODUCT.name} cannot be opened right now. Try again in a moment."
    return ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="color-scheme" content="light dark">'
            f"<title>{escape(PRODUCT.name)}</title></head>"
            f"<body><p>{escape(text)}</p></body></html>\n").encode()


class PageHeaders:
    """Outside everything else, so that no answer gets past it."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        # A route that answers with a part of the page puts its policy in here.
        own: dict[str, str] = {}
        opens_page = (scope["method"] in READ and is_page(scope["path"])
                      and "text/html" in Headers(scope=scope).get("accept", "").lower())
        started = False
        refusal, body = None, b""

        async def out(message) -> None:
            nonlocal started, refusal, body
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(raw=list(message.get("headers", [])))
                headers["X-Content-Type-Options"] = "nosniff"
                # Added, not replaced: with two policies the browser applies both.
                headers.append("Content-Security-Policy", own.get("policy", LOCKED))
                message = {**message, "headers": headers.raw}
                if opens_page and message["status"] >= 400:
                    refusal = message
                    return
            elif refusal is not None and message["type"] == "http.response.body":
                body += message.get("body", b"")
                if message.get("more_body"):
                    return
                text = _sentence(body)
                headers = MutableHeaders(raw=refusal["headers"])
                headers["Content-Type"] = "text/html; charset=utf-8"
                headers["Content-Length"] = str(len(text))
                headers["Cache-Control"] = "no-store"
                await send(refusal)
                message = {**message, "body": text}
            await send(message)

        try:
            await self.app({**scope, "munin_page": own}, receive, out)
        except Exception:
            # Starlette's own answer to this is made outside this layer.
            if not started:
                own.clear()
                await _err(500, "internal_error", f"Something went wrong in {PRODUCT.name}.")(scope, receive, out)
            raise


# ── Routes ───────────────────────────────────────────────────────────────────

def register(app: FastAPI, settings) -> None:
    """Call after HostLogin was added: the layer added last is the outermost one."""
    app.add_middleware(PageHeaders)
    index = Watched(ROOT / "chat/index.html", lambda text: page_named(PRODUCT, settings.base, page_under(settings.base, text)))
    policy = Watched(ROOT / "caddy/chat-csp.caddy", lambda text: page_policy(settings.origins, text))
    compare = StaticFiles(directory=ROOT, check_dir=False)      # for its rule on If-None-Match

    async def page(request: Request):
        if not is_page(request.scope["path"]):      # "/c/../x"
            return _err(404, "not_found", "Not found.")
        try:
            html, rules = index.get(), policy.get()
        except (OSError, ValueError) as e:
            return _not_built(e)
        request.scope["munin_page"]["policy"] = rules
        return HTMLResponse(html, headers={"Cache-Control": "no-cache, private"})

    async def file(request: Request, path: str):
        name = request.scope["path"].split("/")[1]
        found = find_file(name, path)
        if found is None:
            r = _err(404, "not_found", "Not found.")
            # Asked again after the next build it may be there.
            r.headers["Cache-Control"] = "no-store"
            return r
        try:
            rules = policy.get()
        except (OSError, ValueError) as e:
            return _not_built(e)
        # Built files have a hash in their name. The others keep theirs.
        cache = "private, max-age=31536000, immutable" if name == "assets" else "private, no-cache"
        r = FileResponse(found[0], stat_result=found[1], headers={"Cache-Control": cache},
                         media_type=TYPES.get(found[0].suffix.lower(), "application/octet-stream"))
        request.scope["munin_page"]["policy"] = rules
        if compare.is_not_modified(r.headers, request.headers):
            return NotModifiedResponse(r.headers)
        return r

    for path in ("/", "/demo", *(p for name in PAGES for p in (f"/{name}", f"/{name}/{{rest:path}}"))):
        app.add_api_route(path, page, methods=list(READ))
    for name in FILES:
        app.add_api_route(f"/{name}/{{path:path}}", file, methods=list(READ))
