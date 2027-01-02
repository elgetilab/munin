"""Uses Munin through the sample host, as its people and as somebody who tries
to get around it. run_sample_host.sh runs it inside the project's network:

    check.py before-the-page | page | work | use | refuse | hidden | block | block-while-down | after-restart

Only HTTP; browser.mjs is the real browser. Mostly the sample host is asked, as a browser would. GATEWAY and
RETRIEVAL are asked directly where the question is what they do on their own.
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx

import packs

HOST = "http://sample-host:8000"
GATEWAY = "http://api-gateway:8070"
RETRIEVAL = "http://retrieval:8080"
MODEL = "http://stub-llm:8000"
ORIGIN = os.environ["HOST_ORIGIN"]
SECRET = os.environ["MUNIN_HOST_TOKEN"]
ADA, NIKOS, CLEO = "h-p-1001", "h-p-1002", "h-p-1003"
OPENED = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}    # somebody opens an address
LOCKED = "sandbox; default-src 'none'"
NIKOS_NAME = "Νίκος Παράδειγμα"

problems = []


def check(what: str, ok: bool, seen: object = "") -> None:
    print("ok  " if ok else "FAIL", what, "" if ok else f"-> {seen}")
    if not ok:
        problems.append(what)


def refused(what: str, r: httpx.Response, status: int, code: str | None = None) -> None:
    """Refused, for this reason, and by the part that has to refuse."""
    try:
        found = r.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        found = None
    check(f"{what}: {status} {code or ''}", r.status_code == status and found == code, f"{r.status_code} {r.text[:300]}")


def wait_for(what: str, ready, seconds: float = 60) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if ready():
                return check(what, True)
        except (httpx.HTTPError, ValueError, KeyError):
            pass
        time.sleep(0.5)
    check(what, False, f"not within {seconds} s")


def browser(name: str) -> httpx.Client:
    """Somebody's browser, signed in to the sample host. Like every browser it
    sends the address of the page with each change."""
    c = httpx.Client(base_url=HOST, headers={"Origin": ORIGIN}, timeout=60)
    r = c.post("/login", data={"name": name, "password": f"{name}-sample"})
    if r.status_code != 303:
        sys.exit(f"{name} cannot sign in to the sample host: {r.status_code} {r.text}")
    return c


def ask(c: httpx.Client, text: str, chat: str | None = None):
    """The request for one answer, for `with`."""
    return c.stream("POST", "/munin/api/chat/completions", json={
        "persona": "chat", "conversation_id": chat, "messages": [{"role": "user", "content": text}], "stream": True})


class Answer:
    """One streamed answer, read in the background."""

    def __init__(self, c: httpx.Client, text: str, chat: str | None = None) -> None:
        self.text, self.chat, self.whole, self.broken = "", None, False, None
        self.parts, self.tools = 0, []
        self.growing, self.ended_at = threading.Event(), None
        self.thread = threading.Thread(target=self._read, args=(c, text, chat), daemon=True)
        self.thread.start()

    def _read(self, c: httpx.Client, text: str, chat: str | None) -> None:
        event = ""
        try:
            with ask(c, text, chat) as r:
                self.status = r.status_code
                for line in r.iter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        data = json.loads(line[6:])
                        if event == "conversation":
                            self.chat = data["id"]
                        elif event == "token":
                            self.text += data["content"]
                            self.parts += 1
                            self.growing.set()
                        elif event == "answer_revised":     # with links in place of the model's short marks
                            self.text = data["content"]
                        elif event == "tool_call":
                            self.tools.append(data["name"])
                        elif event == "done":
                            self.whole = True
        except httpx.HTTPError as e:
            self.broken = type(e).__name__
        self.ended_at = time.monotonic()
        self.growing.set()


def as_host(user: str | None, secret: str = SECRET, **headers: str) -> dict:
    """What the host's server sends to the gateway for one person."""
    h = {"X-Munin-Host-Token": secret, "Origin": ORIGIN, **{k.replace("_", "-"): v for k, v in headers.items()}}
    return h if user is None else {**h, "X-Munin-Host-User": user}


def blocked_in_retrieval() -> list[str]:
    r = httpx.get(f"{RETRIEVAL}/internal/user-blocks", headers={"X-Munin-Gateway-Token": os.environ["MUNIN_GATEWAY_TOKEN"]})
    return r.json()["blocked"]


def last_message(c: httpx.Client, chat: str) -> str:
    r = c.get(f"/munin/api/chats/{chat}")
    messages = r.json().get("messages") or []
    return messages[-1]["content"] if messages and messages[-1]["role"] == "assistant" else ""


# ── The page ─────────────────────────────────────────────────────────────────

def before_the_page() -> None:
    wait_for("the sample host registered its people", lambda: httpx.get(HOST).status_code == 200)
    r = browser("nikos").get("/munin/", headers=OPENED)
    check("before the page is built, a sentence says so",
          r.status_code == 503 and "text/html" in r.headers["content-type"] and "not ready yet" in r.text, r.text)


def page() -> None:
    """What the host has to pass on so that the page works and its files stay files."""
    nikos = browser("nikos")
    r = nikos.get("/munin/", headers=OPENED)
    check("without a restart of the gateway the page is there",
          r.status_code == 200 and '<meta name="munin-base" content="/munin/">' in r.text
          and '<meta name="munin-embedded" content="1">' in r.text, r.text[:500])
    policy = r.headers.get_list("content-security-policy")
    check("its policy names who may show it in a frame", len(policy) == 1 and "default-src 'self'" in policy[0]
          and policy[0].endswith(f"frame-ancestors 'self' {ORIGIN}"), policy)
    check("it is asked for again each time", "no-cache" in r.headers["cache-control"], r.headers)
    script = re.search(r'src="(/munin/assets/[^"]+\.js)"', r.text)[1]
    first = nikos.get(script)
    check("its script comes with all headers", first.status_code == 200 and "immutable" in first.headers["cache-control"]
          and first.headers["x-content-type-options"] == "nosniff" and "etag" in first.headers, first.headers)
    again = nikos.get(script, headers={"If-None-Match": first.headers["etag"]})
    check("a file the browser has is not sent again", (again.status_code, again.content) == (304, b""), again.status_code)
    part = nikos.get(script, headers={"Range": "bytes=10-19"})
    check("a part of a file is a part", part.status_code == 206 and part.content == first.content[10:20]
          and part.headers["content-range"].startswith("bytes 10-19/"), part.headers)
    r = nikos.get("/munin/api/chats")
    check("everything else from Munin cannot act as a page of the host", r.status_code == 200
          and r.headers.get_list("content-security-policy") == [LOCKED] and r.headers["x-content-type-options"] == "nosniff", r.headers)
    r = nikos.get("/munin?x=1")
    check("without the slash the host adds it", r.status_code == 307 and r.headers["location"] == "/munin/?x=1", r.headers)

    # No session at the host.
    for what, path, headers in (("a question in the background", "/munin/api/chats", {}), ("who am I", "/munin/auth/me", {}),
                                ("an address of the API that somebody opens", "/munin/api/chats", OPENED)):
        refused(f"session over, {what}", httpx.get(HOST + path, headers=headers), 401, "session_ended")
    refused("session over, a new question", httpx.post(f"{HOST}/munin/api/chat/completions", json={}), 401, "session_ended")
    for path in ("/munin/", "/munin/c/abc"):
        r = httpx.get(HOST + path, headers=OPENED)
        check(f"session over, {path} opened: to the host's login", r.status_code == 303 and r.headers["location"] == "/", r)
    only_what_munin_needs()


def only_what_munin_needs() -> None:
    """A second sample host in front of a listener, to see what it passes on."""
    got = []

    class Listener(BaseHTTPRequestHandler):
        def do_PUT(self) -> None:       # the host registers its people
            self.rfile.read(int(self.headers["Content-Length"]))
            self._answer()

        def do_GET(self) -> None:
            got.append(self.headers)
            self._answer()

        def _answer(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args) -> None:
            pass

    listener = HTTPServer(("127.0.0.1", 8101), Listener)
    threading.Thread(target=listener.serve_forever, daemon=True).start()
    host = subprocess.Popen([sys.executable, "/host.py"], stdout=subprocess.DEVNULL, env={
        **os.environ, "MUNIN_GATEWAY": "http://127.0.0.1:8101", "PORT": "8102"})
    try:
        c = httpx.Client(base_url="http://127.0.0.1:8102", headers={"Origin": ORIGIN})
        wait_for("a second sample host", lambda: c.get("/").status_code == 200, 20)
        c.post("/login", data={"name": "nikos", "password": "nikos-sample"})
        c.get("/munin/api/chats", headers={"Cookie": f"session={c.cookies['session']}; theirs=1", "Authorization": "Bearer x",
                                           "X-Munin-User": ADA, "X-Munin-Host-User": "p-1001", "X-Forwarded-For": "1.2.3.4"})
        names = {k.lower() for k in got[0]} if got else set()
        check("the host passes on neither its cookie nor identity headers",
              names == {"host", "accept", "origin", "x-munin-host-token", "x-munin-host-user"}
              and got[0].get_all("X-Munin-Host-User") == ["p-1002"], names)
    finally:
        host.terminate()
        listener.shutdown()


# ── Work without the packs ───────────────────────────────────────────────────

def work() -> None:
    """What is left without corpus and science does its work (ADR 0015). The stub calls the
    tool a message names, if it is offered, and answers with what the tool gave back."""
    wait_for("the sample host registered its people", lambda: httpx.get(HOST).status_code == 200)
    ada = browser("ada")       # browser.mjs needs a Cleo who has nothing

    def answered(what: str, text: str, chat: str | None = None) -> Answer:
        """Ask, and compare what was streamed with what the chat has when it is opened again."""
        a = Answer(ada, text, chat)
        a.thread.join(120)
        check(f"{what}: the answer comes piece by piece and to its end", a.whole and a.parts > 1, vars(a))
        saved = ada.get(f"/munin/api/chats/{a.chat}").json().get("messages") or []
        check(f"{what}: it is saved as it was shown", [(m["role"], m["content"]) for m in saved[-2:]]
              == [("user", text), ("assistant", a.text)], saved[-2:])
        return a

    a = answered("a chat", "How do I true a wheel?")
    check("a chat: the model's words", a.text == "The stub answers.", a.text)
    b = answered("its next question", "And the other one?", a.chat)
    saved = ada.get(f"/munin/api/chats/{a.chat}").json()["messages"]
    check("its next question: in the same chat", b.chat == a.chat and len(saved) == 4, saved)

    # The one that is asked for is the smaller one and came first.
    wanted = "The rear axle nut of the Kestrel is tightened to 37 newton metres."
    other = "Opening hours: the shop is closed on Mondays and during the village fair. " * 20
    docs = {}
    for name, text in (("kestrel.txt", wanted), ("hours.txt", other)):
        r = ada.post("/munin/api/documents/upload", files={"file": (name, text, "text/plain")})
        check(f"{name} is uploaded and in the index", r.status_code == 200 and r.json().get("status") == "embedded", r.text)
        docs[name] = r.json().get("document_id")
    call = json.dumps({"query": "rear axle nut of the Kestrel", "top_k": 1})
    a = answered("a question about a document", f"How tight is the rear axle nut? [[search_user_docs {call}]]")
    check("a question about a document: it was searched", a.tools[-1:] == ["search_user_docs"], a.tools)
    check("a question about a document: the answer has its text, and not the other one's",
          wanted in a.text and "kestrel.txt" in a.text and "Opening hours" not in a.text, a.text)

    call = json.dumps({"code": "import csv\nwith open('spokes.csv', 'w', newline='') as f:\n"
                               "    csv.writer(f).writerows([['wheels', 'spokes'], *([n, n * 36] for n in (1, 2, 3))])"})
    a = answered("a file", f"Make a table of spokes. [[run_python {call}]]")
    check("a file: code ran", a.tools == ["run_python"], a.tools)
    links = re.findall(rf"\[spokes\.csv\]\((/api/artifacts/{a.chat}/\w+)\)", a.text)
    check("a file: the answer links to it", len(links) == 1, a.text)
    r = ada.get(f"/munin{links[0]}") if links else None
    check("a file: it can be downloaded and has the numbers",
          r is not None and r.status_code == 200 and r.content == b"wheels,spokes\r\n1,36\r\n2,72\r\n3,108\r\n"
          and "spokes.csv" in r.headers["content-disposition"], r and (r.status_code, r.headers, r.content))

    a = answered("a tool of the corpus", "What did others find? [[paper_search {}]]")
    check("a tool of the corpus: it is not there", a.tools == ["tool_search"]
          and a.text == "There is no tool paper_search.", (a.tools, a.text))

    asked = httpx.get(f"{MODEL}/requests").json()["requests"]
    offers = [{t["function"]["name"] for t in r["tools"]} for r in asked if r.get("tools")]
    offered = set().union(*offers)
    # A name that is in no list is a mistake too: nobody decided where that tool belongs.
    check("the model was offered tools of the core and no others", len(offers) >= 8 and offered <= packs.CORE_TOOLS
          and {"search_user_docs", "run_python"} <= offered, offered - packs.CORE_TOOLS or offers)
    # The descriptions of the tools are read by the model as well.
    prompts = json.dumps([[[m for m in r["messages"] if m["role"] == "system"], r.get("tools")] for r in asked])
    named = [t for p in packs.PACKS.values() for t in p.tools if re.search(rf"\b{t}\b", prompts)]
    check("and no prompt or tool description names one of theirs", "system" in prompts and not named, named)


# ── What people do ───────────────────────────────────────────────────────────

def use() -> None:
    wait_for("the sample host registered its people", lambda: httpx.get(HOST).status_code == 200)
    r = httpx.get(f"{HOST}/munin/api/chats")
    check("without the host's login there is no Munin", r.status_code == 401, r.text)
    r = httpx.post(f"{HOST}/login", data={"name": "ada", "password": "x"}, headers={"Origin": ORIGIN})
    check("a wrong password at the host does not sign in", r.status_code == 403, r.text)

    ada, nikos, cleo = browser("ada"), browser("nikos"), browser("cleo")

    a = Answer(nikos, "What does a brake service cost?")
    a.thread.join(60)
    check("a host user gets an answer", a.whole and "The stub answers." in a.text, vars(a))
    mine = [c["id"] for c in nikos.get("/munin/api/chats").json()["conversations"]]
    check("the chat is in his list", a.chat in mine, mine)
    check("another host user cannot read it", ada.get(f"/munin/api/chats/{a.chat}").status_code == 404)
    owner = nikos.get(f"/munin/api/chats/{a.chat}").json().get("user_email")
    check("it is stored under the host's id", owner == NIKOS, owner)

    resume(nikos)

    # Share a document through a group. Cleo is in another one.
    text = "Brake pads are in the third drawer.\n"
    r = ada.post("/munin/api/documents/upload", files={"file": ("drawers.txt", text, "text/plain")})
    check("a document can be uploaded", r.status_code == 200, r.text)
    doc = r.json().get("document_id")
    groups = ada.get("/munin/api/collections").json()
    check("Munin knows her groups by the host's names",
          groups["groups"] == [{"key": "hg-g-17", "name": "Bicycle workshop"}, {"key": "hg-g-4", "name": "Office"}], groups)
    made = ada.post("/munin/api/collections", json={"name": "Drawers"})
    check("a collection can be made", made.status_code == 200, made.text)
    col = made.json().get("id")
    check("the document goes into it",
          ada.put(f"/munin/api/documents/{doc}/collection", json={"collection_id": col}).status_code == 200)
    check("before it is shared nobody else has it",
          nikos.get(f"/munin/api/documents/{doc}/file").status_code == 404)
    r = ada.patch(f"/munin/api/collections/{col}", json={"add": ["hg-g-17"]})
    check("it is shared with a group", r.status_code == 200 and r.json()["readers"][0]["name"] == "Bicycle workshop", r.text)
    shared = nikos.get("/munin/api/documents/shared").json()["documents"]
    check("somebody in the group sees it with its owner's name",
          [(d["document_id"], d["owner"]) for d in shared] == [(doc, "Ada Example")], shared)
    r = nikos.get(f"/munin/api/documents/{doc}/file")
    check("and can open it", r.status_code == 200 and r.text == text, r.text)
    check("as a file that cannot act as a page of the host", LOCKED in r.headers.get_list("content-security-policy")
          and r.headers["x-content-type-options"] == "nosniff" and "drawers.txt" in r.headers["content-disposition"], r.headers)
    check("somebody outside the group cannot",
          cleo.get(f"/munin/api/documents/{doc}/file").status_code == 404
          and cleo.get("/munin/api/documents/shared").json() == {"documents": []})
    r = ada.post("/munin/api/collections/people", json={"email": "nikos@example.org"})
    check("a person is found by address, with a name in any script", r.json() == {"key": NIKOS, "name": NIKOS_NAME}, r.text)

    # Admin rights come from the directory.
    for who, c, admin in (("the host's admin", ada, True), ("nikos, whom ADMIN_EMAILS names,", nikos, False)):
        seen = (c.get("/munin/api/admin/user-blocks").status_code, c.get("/munin/api/admin/review/weeks").status_code,
                c.get("/munin/api/collections").json()["can_share_with_everyone"])
        check(f"{who} is {'' if admin else 'not '}an admin in the gateway and in retrieval",
              seen[2] is admin and (seen[:2] == (200, 200) if admin else set(seen[:2]) <= {401, 403}), seen)

    # The page leaves out what belongs to a missing pack by this list.
    r = nikos.get("/munin/api/system")
    check("the page learns that no pack is on", r.json().get("packs") == [], r.text[:300])

    link = os.environ["PAPER_LINK"]     # as retrieval makes it, from MUNIN_PUBLIC_URL
    check("a paper link in an answer leads to the host", link.startswith(ORIGIN + "/munin/paper/"), link)
    r = nikos.get(link.removeprefix(ORIGIN))
    # Without a corpus the route refuses. Any other address would be a 404 without this code.
    check("and reaches its route through host and gateway, with a slash in the DOI",
          r.status_code == 404 and r.json()["detail"]["error"]["code"] == "pack_off", r.text)


def resume(c: httpx.Client) -> None:
    """A streamed answer whose connection broke goes on after the last event the page has."""
    def number(line: str) -> int:
        return int(line.rpartition("-")[2])

    stream, last = None, ""
    with ask(c, "Tell me slowly about chains.") as r:
        for line in r.iter_lines():
            if line.startswith("id: "):
                last = line[4:]
            elif line.startswith("data: ") and '"stream_id"' in line:
                stream = json.loads(line[6:])["stream_id"]
            if "word3" in line:
                break
    with c.stream("GET", "/munin/api/chat/completions/resume", params={"stream_id": stream},
                  headers={"Accept": "text/event-stream", "Last-Event-ID": last}) as r:
        first = next((line[4:] for line in r.iter_lines() if line.startswith("id: ")), "")
    check("a broken answer goes on after the last event, not from its beginning",
          bool(first) and number(first) == number(last) + 1, (r.status_code, last, first))
    check("and can be stopped", c.post(f"/munin/api/chat/completions/{stream}/cancel").status_code == 204)


# ── What must not work ───────────────────────────────────────────────────────

def refuse() -> None:
    nikos = browser("nikos")
    one = "/api/profile"
    ok = httpx.get(GATEWAY + one, headers=as_host("p-1002"))
    check("the gateway answers the host", ok.status_code == 200, ok.text)
    ok = httpx.get(GATEWAY + one, headers=as_host("p-1002", os.environ["MUNIN_HOST_TOKEN_NEXT"]))
    check("also with the next secret", ok.status_code == 200, ok.text)

    # Through the host, a browser cannot say who it is.
    forged = {"X-Munin-User": ADA, "X-Munin-Email": "ada@example.org", "X-Munin-Role": "admin",
              "X-Munin-Host-User": "p-1001", "X-Munin-Gateway-Token": "x"}
    key = nikos.post("/munin/api/collections", json={"name": "Mine"}, headers=forged).json().get("id")
    ids = [c["id"] for c in nikos.get("/munin/api/collections").json()["collections"]]
    check("identity headers from a browser change nothing", key in ids, ids)
    r = nikos.get("/munin/api/admin/user-blocks", headers=forged)
    refused("and make nobody an admin", r, 403, "forbidden")

    # The gateway itself, as a browser that reaches it, or a careless host.
    identity = {"X-Munin-User": ADA, "X-Munin-Email": "ada@example.org", "X-Munin-Role": "admin"}
    refused("forged identity without the secret", httpx.get(GATEWAY + one, headers=identity), 401, "host_required")
    refused("no headers at all", httpx.get(GATEWAY + one), 401, "host_required")
    refused("a wrong secret", httpx.get(GATEWAY + one, headers=as_host("p-1002", "x" * 64)), 401, "host_required")
    r = httpx.get(f"{GATEWAY}/api/admin/user-blocks", headers=as_host("p-1002", **identity))
    refused("a careless host that lets the identity headers through", r, 403, "forbidden")
    refused("an unknown id", httpx.get(GATEWAY + one, headers=as_host("p-9999")), 403, "unknown_user")
    refused("an id with capitals", httpx.get(GATEWAY + one, headers=as_host("P-1002")), 400, "invalid_request")
    refused("the secret without a user", httpx.get(GATEWAY + one, headers=as_host(None)), 400, "invalid_request")

    body = {"name": "From another site"}
    for what, headers in (("a foreign Origin", {"Origin": "https://evil.example.net"}),
                          ("an Origin that only begins like ours", {"Origin": ORIGIN + ".example.net"}),
                          ("Origin null", {"Origin": "null"})):
        refused(what, nikos.post("/munin/api/collections", json=body, headers=headers), 403, "wrong_origin")
    del nikos.headers["Origin"]
    refused("no Origin", nikos.post("/munin/api/collections", json=body), 403, "wrong_origin")
    nikos.headers["Origin"] = ORIGIN
    names = [c["name"] for c in nikos.get("/munin/api/collections").json()["collections"]]
    check("nothing of it was done", names == ["Mine"], names)

    bearer = {"Authorization": "Bearer sk-munin-0123456789abcdef"}
    refused("an API key", httpx.get(f"{GATEWAY}/v1/models", headers=bearer), 403, "not_in_embedded_mode")
    refused("an API key beside a valid secret",
            httpx.get(GATEWAY + one, headers={**as_host("p-1002"), **bearer}), 403, "not_in_embedded_mode")
    refused("making an API key", nikos.post("/munin/api/keys", json={"name": "laptop"}), 403, "not_in_embedded_mode")
    refused("with a newline at the end of the path", nikos.post("/munin/api/keys%0A", json={"name": "laptop"}),
            400, "invalid_path")

    # The host's own routes.
    entry = {"name": "Nikos", "admin": True}
    # By its own text: the gateway would answer 404 as well, with JSON.
    check("the host does not pass on /host", all(
        nikos.put(f"/munin{p}", json=entry).text == "Not found."
        for p in ("/host/users/p-1002", "/%68ost/users/p-1002", "//host/users/p-1002", "/api/%2e%2e/host/users/p-1002")))
    r = httpx.put(f"{GATEWAY}/host/users/p-1002", json=entry, headers=as_host("p-1002"))
    refused("a host that passes it on for a user", r, 404, "not_found")
    refused("the directory without the secret", httpx.put(f"{GATEWAY}/host/users/p-1002", json=entry), 401, "host_required")
    who = f"{GATEWAY}/host/check-role?email={ADA}"
    refused("the role answers with the host's secret", httpx.get(who, headers=as_host(None)), 401, "unauthorized")
    r = httpx.get(who, headers={"Authorization": f"Bearer {os.environ['KB_GATE_TOKEN']}"})
    check("they are for Munin's own services", r.status_code == 200 and r.json()["role"] == "admin", r.text)
    r = httpx.get(RETRIEVAL + one, headers=identity)
    check("retrieval refuses identity that did not come from the gateway", r.status_code == 401, r.text)


# ── What the page hides ──────────────────────────────────────────────────────

def hidden() -> None:
    """The page does not show these. They have to be closed all the same, for a
    Munin admin too, who is the one with the most rights."""
    ada, nikos = browser("ada"), browser("nikos")
    table = [(method, path, 403, "not_in_embedded_mode") for method, path in (
        ("GET", "/api/keys"), ("POST", "/api/keys"), ("DELETE", "/api/keys/1"), ("POST", "/api/munin-code/connect"),
        ("POST", "/munin-code/redeem"), ("GET", "/munin-code/settings.json"), ("GET", "/munin-code/latest.json"),
        ("GET", "/munin-code/files/1/x"), ("GET", "/api/admin/api-access"), ("GET", f"/api/admin/api-access/{NIKOS}"),
        ("PUT", f"/api/admin/api-access/{NIKOS}"), ("POST", f"/api/admin/api-access/{NIKOS}/grant"),
        ("POST", f"/api/admin/api-access/{NIKOS}/reset"))]
    for method, path, status, code in table:
        refused(f"{method} {path}", ada.request(method, f"/munin{path}", json=None if method == "GET" else {}), status, code)

    # Every address of munin-auth: login, account, e-mail addresses, users, groups, support form.
    routes = re.findall(r'^@app\.(get|post|put|patch|delete)\("([^"]+)"', Path("/munin_auth.py").read_text(), re.M)
    routes = [(m.upper(), re.sub(r"\{\w+\}", "1", p)) for m, p in routes]
    check("munin-auth's addresses were found", len(routes) > 30 and ("GET", "/admin/users") in routes, routes)
    shown = {("GET", "/auth/me"), ("GET", "/health")}       # the gateway answers these itself
    for method, path in sorted({*routes, ("PUT", "/auth/me"), ("DELETE", "/auth/me"), ("GET", "/auth/x")} - shown):
        r = ada.request(method, f"/munin{path}", headers=OPENED)
        check(f"{method} {path} is not there", r.status_code == 404 and "munin-base" not in r.text, f"{r.status_code} {r.text[:200]}")

    me = nikos.get("/munin/auth/me").json()
    check("who am I, from the host", (me["user"], me["name"], me["email"]) == (NIKOS, NIKOS_NAME, "nikos@example.org"), me)
    refused("the list of users, for nikos", nikos.get("/munin/api/admin/host-users"), 403, "forbidden")
    refused("blocking somebody, for nikos", nikos.put(f"/munin/api/admin/user-blocks/{CLEO}", json={"blocked": True}), 403, "forbidden")
    users = ada.get("/munin/api/admin/host-users").json()["users"]
    check("an admin sees the host's people", [(u["key"], u["groups"], u["admin"], u["blocked"]) for u in users] == [
        (ADA, ["Office", "Bicycle workshop"], True, False), (CLEO, ["Office"], False, False),
        (NIKOS, ["Bicycle workshop"], False, False)], users)


# ── A block ──────────────────────────────────────────────────────────────────

def block() -> None:
    ada, nikos = browser("ada"), browser("nikos")
    check("only a manager can block at the host", nikos.post("/block", data={"name": "ada"}).status_code == 403)

    # One answer he watches, and one that goes on after he closed the page.
    left = None
    with ask(nikos, "Tell me slowly about hubs.") as r:
        for line in r.iter_lines():
            if line.startswith("data: ") and '"id"' in line:
                left = left or json.loads(line[6:]).get("id")
            if "word1" in line:
                break
    watched = Answer(nikos, "Tell me slowly about spokes.")
    check("an answer is being written", watched.growing.wait(30) and watched.ended_at is None, vars(watched))
    r = nikos.get(f"/munin/api/chats/{left}").json()
    check("the one he left is still being written", (r.get("active_stream") or {}).get("done") is False, r.get("active_stream"))

    start = time.monotonic()
    r = ada.post("/block", data={"name": "nikos"})
    done = r.json()
    check("the block is confirmed by every part", r.status_code == 200 and done["confirmed"] is True
          and done["waiting"] == [] and done["user_key"] == NIKOS and done["by"] == "host", r.text)
    refused("access is refused at once", nikos.get("/munin/api/chats"), 403, "user_blocked")
    watched.thread.join(10)
    took = (watched.ended_at or time.monotonic() + 999) - start
    check("the answer he was watching stopped", took < 5 and not watched.whole and "word60" not in watched.text,
          (took, vars(watched)))
    check("and the browser can tell that it is not whole", watched.broken is not None, vars(watched))
    check("retrieval has the block", blocked_in_retrieval() == [NIKOS], blocked_in_retrieval())
    for what, path in (("papers", "/munin/paper/10.1000/x/pdf"), ("shared documents", "/munin/api/documents/shared")):
        refused(f"{what} are closed too", nikos.get(path), 403, "user_blocked")
    with ask(nikos, "Hello?") as r:
        r.read()
        refused("he cannot start an answer", r, 403, "user_blocked")
    check("others go on", ada.get("/munin/api/chats").status_code == 200)

    r = ada.post("/unblock", data={"name": "nikos"})
    check("the unblock is confirmed", r.status_code == 200 and r.json()["confirmed"] is True, r.text)
    check("he has access again", nikos.get("/munin/api/chats").status_code == 200)
    check("retrieval has no block", blocked_in_retrieval() == [], blocked_in_retrieval())
    for what, chat in (("watched", watched.chat), ("left", left)):
        saved = last_message(nikos, chat)
        check(f"the answer he {what} is saved as far as it came, with the reason",
              saved.startswith("word0") and "access blocked" in saved and "word60" not in saved, saved)
        active = nikos.get(f"/munin/api/chats/{chat}").json().get("active_stream")
        check("and nothing goes on", not active or active["done"], active)
    a = Answer(nikos, "Hello again.")
    a.thread.join(60)
    check("he gets answers again", a.whole, vars(a))


def block_while_down() -> None:
    ada, nikos = browser("ada"), browser("nikos")
    r = ada.post("/block", data={"name": "nikos"})
    check("the answer says who is still behind", r.status_code == 200 and r.json()["confirmed"] is False
          and r.json()["waiting"] == ["backend"], r.text)
    refused("access is refused all the same", nikos.get("/munin/api/chats"), 403, "user_blocked")


def after_restart() -> None:
    ada, nikos = browser("ada"), browser("nikos")
    wait_for("retrieval got the block afterwards", lambda: blocked_in_retrieval() == [NIKOS])
    refused("the gateway still knows it after its restart", nikos.get("/munin/api/chats"), 403, "user_blocked")
    check("and its users", ada.get("/munin/api/chats").status_code == 200)
    r = ada.post("/unblock", data={"name": "nikos"})
    check("unblocked", r.json().get("confirmed") is True and nikos.get("/munin/api/chats").status_code == 200, r.text)


if __name__ == "__main__":
    {"before-the-page": before_the_page, "page": page, "work": work, "use": use, "refuse": refuse, "hidden": hidden, "block": block,
     "block-while-down": block_while_down, "after-restart": after_restart}[sys.argv[1]]()
    if problems:
        sys.exit(f"{len(problems)} failed")
