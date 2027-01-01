"""Uses Munin through the sample host, as its people and as somebody who tries
to get around it. run_sample_host.sh runs it inside the project's network:

    check.py use | refuse | block | block-while-down | after-restart

Only HTTP. Mostly the sample host is asked, as a browser would. GATEWAY and
RETRIEVAL are asked directly where the question is what they do on their own.
"""

import json
import os
import sys
import threading
import time

import httpx

HOST = "http://sample-host:8000"
GATEWAY = "http://api-gateway:8070"
RETRIEVAL = "http://retrieval:8080"
ORIGIN = os.environ["HOST_ORIGIN"]
SECRET = os.environ["MUNIN_HOST_TOKEN"]
ADA, NIKOS, CLEO = "h-p-1001", "h-p-1002", "h-p-1003"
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

    def __init__(self, c: httpx.Client, text: str) -> None:
        self.text, self.chat, self.whole, self.broken = "", None, False, None
        self.growing, self.ended_at = threading.Event(), None
        self.thread = threading.Thread(target=self._read, args=(c, text), daemon=True)
        self.thread.start()

    def _read(self, c: httpx.Client, text: str) -> None:
        event = ""
        try:
            with ask(c, text) as r:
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
                            self.growing.set()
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

    link = os.environ["PAPER_LINK"]     # as retrieval makes it, from MUNIN_PUBLIC_URL
    check("a paper link in an answer leads to the host", link.startswith(ORIGIN + "/munin/paper/"), link)
    r = nikos.get(link.removeprefix(ORIGIN))
    check("and opens through host and gateway, with a slash in the DOI",
          r.status_code == 200 and r.json() == {"doi": "10.1000/sample(1)", "pdf_available": False}, r.text)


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
    {"use": use, "refuse": refuse, "block": block,
     "block-while-down": block_while_down, "after-restart": after_restart}[sys.argv[1]]()
    if problems:
        sys.exit(f"{len(problems)} failed")
