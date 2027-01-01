"""A small host application: people sign in here, and Munin is a part of it.

It shows what docs/EMBEDDING.md asks of a host, with Python's standard library
only. The people are made up and have their passwords in this file; everything
else is meant to be copied. Five parts:

  register()   tells Munin who the users are
  block()      closes Munin for one of them, and opens it again
  signed_in()  this application's own login. Munin never sees it
  TAB          shows Munin in a tab of this application
  proxy()      passes /munin/... on to Munin's gateway

Settings from the environment: MUNIN_GATEWAY (http://api-gateway:8070),
MUNIN_HOST_TOKEN, HOST_ORIGIN (the address people have in their browser), PORT.
"""

import hmac
import html
import http.client
import json
import os
import secrets
import sys
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

GATEWAY = urlsplit(os.environ["MUNIN_GATEWAY"]).netloc
SECRET = os.environ["MUNIN_HOST_TOKEN"]
ORIGIN = os.environ["HOST_ORIGIN"]
PREFIX = "/munin"

# Munin in a frame below this application's own navigation. `allow` is for voice, the
# copy buttons and full screen. A page on another address than Munin's needs it.
TAB = (f'<iframe src="{PREFIX}/" title="Munin" allow="microphone; clipboard-write; fullscreen" '
       'style="flex:1;border:0"></iframe>')

# Login name -> person. "id" is what Munin knows them by: it never changes and
# is never given to somebody else, so it is not the login name or the address.
WORKSHOP = {"id": "g-17", "name": "Bicycle workshop"}
OFFICE = {"id": "g-4", "name": "Office"}
PEOPLE = {
    "ada": {"password": "ada-sample", "id": "p-1001", "name": "Ada Example", "manager": True,
            "email": "ada@example.org", "groups": [OFFICE, WORKSHOP]},
    "nikos": {"password": "nikos-sample", "id": "p-1002", "name": "Νίκος Παράδειγμα", "manager": False,
              "email": "nikos@example.org", "groups": [WORKSHOP]},
    "cleo": {"password": "cleo-sample", "id": "p-1003", "name": "Cleo Sample", "manager": False,
             "email": None, "groups": [OFFICE]},
}

# A real application keeps these in its database, with an end date.
SESSIONS: dict[str, str] = {}

# Only what Munin needs goes to it. A list of what to leave out would miss the
# next header; this application's cookie and any X-Munin-* header stay here.
PASS_ON = ("Accept", "Content-Type", "Content-Length", "Origin", "Last-Event-ID",
           "Range", "If-Range", "If-None-Match", "If-Modified-Since")
# These belong to one connection, not to the answer.
NOT_BACK = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
            "proxy-authenticate", "proxy-authorization", "server", "date"}


# ── This application's server to Munin ───────────────────────────────────────

def call_munin(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    """A call of the server itself. Without X-Munin-Host-User: with it, it
    would be a user's request, and /host/... answers those with 404."""
    c = http.client.HTTPConnection(GATEWAY, timeout=30)
    try:
        c.request(method, path, json.dumps(body) if body is not None else None,
                  {"X-Munin-Host-Token": SECRET, "Content-Type": "application/json"})
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


def register(person: dict) -> None:
    """The whole entry each time: what is left out is empty afterwards. Call it
    again when the name, the address, the groups or the role change."""
    status, answer = call_munin("PUT", f"/host/users/{person['id']}", {
        "name": person["name"], "email": person["email"], "admin": person["manager"], "groups": person["groups"]})
    if status != 200:
        raise RuntimeError(f"Munin did not take {person['id']}: {status} {answer}")


def block(person: dict, blocked: bool) -> tuple[int, dict]:
    """In force when Munin answers 200. "confirmed": false means that a part of
    it is still behind; Munin repeats that itself."""
    path = f"/host/users/{person['id']}/block"
    return call_munin("PUT", path, {"reason": "left the workshop"}) if blocked else call_munin("DELETE", path)


# ── People's browsers ────────────────────────────────────────────────────────

class Host(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def session(self) -> str:
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get("session")
        except CookieError:
            return ""
        return cookie.value if cookie else ""

    def signed_in(self) -> dict | None:
        return PEOPLE.get(SESSIONS.get(self.session(), ""))

    def answer(self, status: int, text: str, headers: dict | None = None, kind: str = "text/plain") -> None:
        body = text.encode()
        self.send_response(status)
        for k, v in {"Content-Type": f"{kind}; charset=utf-8", "Content-Length": str(len(body)),
                     "Connection": "close", **(headers or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.close_connection = True

    def handle_request(self) -> None:
        path, _, query = self.path.partition("?")
        if path.startswith(PREFIX + "/"):
            return self.proxy()
        if self.command == "GET" and path == PREFIX:
            # With the slash, or the page's own links would lead out of the path.
            return self.answer(307, "", {"Location": f"{PREFIX}/" + (f"?{query}" if query else "")})
        if self.command == "GET" and path in ("/", "/tab"):
            return self.home(TAB if path == "/tab" else "<p>Three bicycles are waiting for repair.</p>")
        if self.command != "POST":
            return self.answer(404, "Not found.")
        # Protection of this application's own changes against other sites,
        # together with SameSite on the cookie.
        if self.headers.get("Origin") != ORIGIN:
            return self.answer(403, "This did not come from our own page.")
        if path == "/login":
            return self.login()
        if path == "/logout":
            return self.logout()
        if path in ("/block", "/unblock"):
            return self.change_block(path == "/block")
        self.answer(404, "Not found.")

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = handle_request

    def form(self) -> dict[str, str]:
        size = self.headers.get("Content-Length", "")
        raw = self.rfile.read(min(int(size), 10_000)) if size.isdigit() else b""
        return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}

    def home(self, content: str) -> None:
        person = self.signed_in()
        if person:
            page = (f"<nav><a href='/'>Workshop</a> <a href='/tab'>Munin</a> "
                    f"<a href='{PREFIX}/' target=_blank>Munin on its own</a> {html.escape(person['name'])} "
                    f"<form method=post action=/logout style='display:inline'><button>Sign out</button></form></nav>{content}")
        else:
            # target: this page may have opened inside the frame, after the session ended.
            page = ("<form method=post action=/login target=_top><input name=name placeholder=Name> "
                    "<input name=password type=password placeholder=Password> <button>Sign in</button></form>")
        self.answer(200, "<!doctype html><meta charset=utf-8><title>Sample host</title>"
                    f"<body style='margin:0;height:100vh;display:flex;flex-direction:column'>{page}", kind="text/html")

    def login(self) -> None:
        form = self.form()
        person = PEOPLE.get(form.get("name", ""))
        if not person or not hmac.compare_digest(form.get("password", "").encode(), person["password"].encode()):
            return self.answer(403, "Wrong name or password.")
        session = secrets.token_urlsafe(32)
        SESSIONS[session] = form["name"]
        # Behind TLS add "; Secure".
        self.answer(303, "", {"Location": "/", "Set-Cookie": f"session={session}; Path=/; HttpOnly; SameSite=Lax"})

    def logout(self) -> None:
        SESSIONS.pop(self.session(), None)
        self.answer(303, "", {"Location": "/", "Set-Cookie": "session=; Path=/; Max-Age=0"})

    def change_block(self, blocked: bool) -> None:
        """A real application would end the person's session here as well. This
        one keeps it, so that its test sees Munin refuse on its own."""
        person = self.signed_in()
        if not person or not person["manager"]:
            return self.answer(403, "Only a manager can do this.")
        other = PEOPLE.get(self.form().get("name", ""))
        if not other:
            return self.answer(404, "Nobody has this name.")
        try:
            status, answer = block(other, blocked)
        except (OSError, http.client.HTTPException, ValueError):
            return self.answer(502, "Munin does not answer. Nothing was changed.")
        self.answer(status, json.dumps(answer), kind="application/json")

    def session_over(self) -> None:
        """Munin's page asks in the background. It has to get a plain 401: then it
        says that the session has ended, and keeps what the person was writing. It
        may take a login page for an answer. Only an address that somebody
        opens leads to the login. A real application leads back there afterwards."""
        opened = self.command == "GET" and "text/html" in self.headers.get("Accept", "")
        if opened and not self.path.startswith(f"{PREFIX}/api/"):
            return self.answer(303, "", {"Location": "/"})
        self.answer(401, json.dumps({"error": {"code": "session_ended", "message": "Your session has ended."}}),
                    kind="application/json")

    def proxy(self) -> None:
        person = self.signed_in()
        if not person:
            return self.session_over()
        # The path as the browser sent it, without our prefix. Not decoded and
        # encoded again: a DOI in it may contain "%2F" or "%3F".
        target = self.path[len(PREFIX):]
        # Not urlsplit: it takes "//host/users" for a server called "host".
        parts = unquote(target.partition("?")[0]).split("/")
        # /host/... is for our server alone. Munin refuses it as well, and also
        # dots that lead somewhere else.
        if "." in parts or ".." in parts or [p for p in parts if p][:1] == ["host"]:
            return self.answer(404, "Not found.")
        size = self.headers.get_all("Content-Length") or ["0"]
        if self.headers.get("Transfer-Encoding") or len(size) != 1 or not size[0].isdigit():
            return self.answer(411, "Send the length of the content.")

        # The time limit is for a silence. Munin sends a sign of life every
        # 15 seconds while an answer is being written.
        munin = http.client.HTTPConnection(GATEWAY, timeout=300)
        try:
            try:
                munin.putrequest(self.command, target, skip_accept_encoding=True)
                for name in PASS_ON:
                    if name in self.headers:
                        munin.putheader(name, self.headers[name])
                munin.putheader("X-Munin-Host-Token", SECRET)
                munin.putheader("X-Munin-Host-User", person["id"])
                munin.endheaders()
                left = int(size[0])
                while left and (piece := self.rfile.read(min(left, 65536))):
                    munin.send(piece)
                    left -= len(piece)
                answer = munin.getresponse()
            except (OSError, http.client.HTTPException, ValueError):
                return self.answer(502, "Munin does not answer.")
            self.pass_back(answer)
        finally:
            munin.close()
            self.close_connection = True

    def pass_back(self, answer: http.client.HTTPResponse) -> None:
        """Piece by piece as it comes, so that people see an answer grow. With
        Munin's headers, all of them and unchanged: Content-Security-Policy and
        X-Content-Type-Options keep a file from Munin from acting as a page of
        this application. Add no policy of your own to them."""
        self.send_response(answer.status)
        for k, v in answer.getheaders():
            if k.lower() not in NOT_BACK:
                self.send_header(k, v)
        self.send_header("Connection", "close")
        has_body = self.command != "HEAD" and answer.status not in (204, 304)
        chunked = has_body and answer.length is None
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        if not has_body:
            return
        try:
            while piece := answer.read1(65536):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece) if chunked else piece)
                self.wfile.flush()
        except (OSError, http.client.HTTPException):
            # Munin broke off, for example because of a block, or the browser
            # is gone. Without the end mark below the browser knows that the
            # answer is not whole.
            return
        if chunked:
            self.wfile.write(b"0\r\n\r\n")

    def log_message(self, fmt: str, *args) -> None:
        print(f"[sample host] {fmt % args}", flush=True)


def main() -> None:
    # Everybody at every start: it repeats without harm, and repairs a Munin
    # that was set up again.
    for attempt in range(60):
        try:
            for person in PEOPLE.values():
                register(person)
            break
        except (OSError, http.client.HTTPException, ValueError):
            time.sleep(1)       # Munin is still starting
    else:
        sys.exit("Munin's gateway does not answer.")
    print(f"[sample host] registered {len(PEOPLE)} people", flush=True)
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8000"))), Host).serve_forever()


if __name__ == "__main__":
    main()
