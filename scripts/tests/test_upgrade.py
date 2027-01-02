"""scripts/upgrade.sh on a data set written by v1.0.0's own code.

The old release is taken from its git tag, so the starting point is what that
version really stored, not a guess. Docker is replaced by a small stand-in that
runs each container command on this machine; Qdrant by an in-memory one.
Afterwards the NEW code reads the data the way it does for a logged-in person.

    pytest scripts/tests/test_upgrade.py -q

Needs the auth, gateway and aiosqlite requirements, and the v1.0.0 tag.
"""
import hashlib
import http.server
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import textwrap
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
OLD = "v1.0.0"
D1, D2, D3 = "doc_000000000001", "doc_000000000002", "doc_000000000003"
ANN, ANN_ALT, BEN, GONE = "ann@lab.example", "ann@uni.example", "ben@lab.example", "gone@lab.example"


def h(key):
    return hashlib.sha256(key.encode()).hexdigest()[:16]


@pytest.fixture(scope="session")
def old_tree(tmp_path_factory):
    r = subprocess.run(["git", "archive", OLD, "frontend/auth", "frontend/gateway", "backend/retrieval"],
                       cwd=ROOT, capture_output=True)
    if r.returncode:
        if os.environ.get("CI"):
            pytest.fail(f"tag {OLD} is not available: the checkout needs fetch-depth: 0")
        pytest.skip(f"tag {OLD} is not available")
    d = tmp_path_factory.mktemp("old")
    tarfile.open(fileobj=io.BytesIO(r.stdout)).extractall(d, filter="data")
    return d


def py(cwd, env, code):
    r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], cwd=cwd,
                       env={**os.environ, "PYTHONPATH": str(cwd), **env}, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


class Qdrant:
    """The few calls the move makes, over a list of payloads."""
    def __init__(self, points):
        self.points = points
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def reply(self, body, code=200):
                self.send_response(code); self.end_headers(); self.wfile.write(json.dumps(body).encode())

            def do_GET(self):
                names = [] if outer.points is None else [{"name": "user_docs"}]
                self.reply({"result": {"collections": names}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if outer.points is None:
                    return self.reply({}, 404)
                must = body.get("filter", {}).get("must", [])
                hit = [p for p in outer.points if all(p[m["key"]] == m["match"]["value"] for m in must)]
                if "payload" in body:
                    for p in hit: p.update(body["payload"])
                self.reply({"result": {"count": len(hit)}})
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_port


DOCKER = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
c = json.load(open(os.environ["FAKE_DOCKER"]))
a = sys.argv[1:]
assert a.pop(0) == "compose", a
with open(c["log"], "a") as f: f.write(" ".join(a)[:60].replace("\n", " ") + "\n")
if a[0] == "config": print("\n".join(c["services"]))
elif a[0] == "run":
    mounts, rest = {}, a[1:]
    while rest[0].startswith("-"):
        if rest[0] == "-v":
            src, dst, _ = rest[1].split(":"); mounts[dst] = src; rest = rest[2:]
        else: rest = rest[1:]
    svc, sh, dash, cmd = rest
    if c.get("fail") and c["fail"] in cmd: sys.exit("simulated failure")
    for dst, src in mounts.items(): cmd = cmd.replace(dst, src)
    cmd = cmd.replace("python3 ", sys.executable + " ")
    sys.exit(subprocess.run([sh, dash, cmd], cwd=c["cwd"][svc], env={**os.environ, **c["env"][svc]}).returncode)
'''


class Install:
    def __init__(self, tmp, old, services=("munin-auth", "api-gateway", "caddy", "retrieval", "qdrant")):
        self.tmp, self.data = tmp, tmp / "data"
        self.root = tmp / "munin"
        for f in ("scripts/upgrade.sh", "backend/scripts/maintenance/converge_emails.py",
                  "backend/retrieval/version.py"):
            (self.root / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / f, self.root / f)
        (self.root / ".env").write_text("")
        self.data.mkdir()
        self.auth = {"DB_PATH": str(self.data / "sessions.db"), "SECRET_KEY": "x", "MUNIN_DOMAIN": "lab.example",
                     "WHITELIST_PATH": str(tmp / "none.csv"), "CONTRIBUTORS_PATH": str(tmp / "none.yml")}
        self.gateway = {"DB_PATH": str(self.data / "gateway.db"), "SECRET_KEY": "x", "MUNIN_DOMAIN": "lab.example"}
        self.chats = {"CHATS_DB_PATH": str(self.data / "chats.db"), "USER_DOCS_DIR": str(self.data / "user_docs")}
        self.qdrant = Qdrant([{"user_email": ANN, "document_id": D1}, {"user_email": ANN_ALT, "document_id": D2},
                              {"user_email": BEN, "document_id": D3}])
        self.seed(old)
        self.log = tmp / "docker.log"
        self.set(services)

    def set(self, services, **extra):
        self.log.write_text("")
        (self.tmp / "docker.json").write_text(json.dumps({
            "services": list(services), "log": str(self.log), **extra,
            "cwd": {"munin-auth": str(ROOT / "frontend/auth"), "api-gateway": str(ROOT / "frontend/gateway"),
                    "retrieval": str(ROOT / "backend/retrieval")},
            "env": {"munin-auth": self.auth, "api-gateway": self.gateway,
                    "retrieval": {**self.chats, "QDRANT_HOST": "127.0.0.1", "QDRANT_PORT": str(self.qdrant.port)}}}))
        b = self.tmp / "bin"; b.mkdir(exist_ok=True)
        (b / "docker").write_text(DOCKER); (b / "docker").chmod(0o755)

    def seed(self, old):
        py(old / "frontend/auth", self.auth, f"""
            import main
            main.init_db()
            c = main.get_db()
            for name, mails in (("Ann", {[ANN, ANN_ALT]!r}), ("Ben", {[BEN]!r})):
                u = main._insert_user(c, first_name=name, last_name=None, role="user")
                for i, m in enumerate(mails): main._attach_email(c, u, m, is_primary=i == 0)
            c.commit()""")
        py(old / "frontend/gateway", self.gateway, f"""
            import main
            main.init_db()
            c = main.get_db()
            for i, m in enumerate({[ANN, ANN_ALT, BEN]!r}):
                c.execute("INSERT INTO api_keys (id, key_hash, key_prefix, user_email, name, created_at) "
                          "VALUES (?, ?, 'sk', ?, 'k', '2026-10-10')", (f"k{{i}}", main.hash_key(f"sk-munin-{{i}}"), m))
                c.execute("INSERT INTO user_activity (email, last_seen_at) VALUES (?, ?)", (m, f"2026-10-1{{i}}"))
                c.execute("INSERT INTO usage_log (id, user_email, timestamp, source, endpoint, tokens_total) "
                          "VALUES (?, ?, '2026-10-10', 'api', '/v1', 5)", (f"l{{i}}", m))
            c.commit()""")
        py(old / "backend/retrieval", self.chats, f"""
            import asyncio, chat_store as cs
            async def go():
                for m in {[ANN, ANN_ALT, BEN, GONE]!r}:
                    c = await cs.create_conversation(m, persona="chat", title="about " + m)
                    await cs.add_message(c["id"] if isinstance(c, dict) else c, "user", "membrane question by " + m)
                await cs.close_db()
            asyncio.run(go())""")
        for m, d in ((ANN, D1), (ANN_ALT, D2), (BEN, D3)):
            p = self.data / "user_docs" / h(m) / d; p.mkdir(parents=True); (p / "f.txt").write_text(d)

    def upgrade(self, *args, ok=True):
        r = subprocess.run([str(self.root / "scripts/upgrade.sh"), *args], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL,
                           env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                                "FAKE_DOCKER": str(self.tmp / "docker.json")})
        assert (r.returncode == 0) == ok, r.stdout + r.stderr
        return r.stdout + r.stderr

    def snapshot(self):
        out = {str(p.relative_to(self.data)) for p in (self.data / "user_docs").rglob("*")}
        for f in ("sessions.db", "gateway.db", "chats.db"):
            c = sqlite3.connect(self.data / f); out.add((f, "\n".join(c.iterdump()))); c.close()
        return out, json.dumps(self.qdrant.points)

    def snapshot_of(self, name):
        c = sqlite3.connect(self.data / name)
        try:
            return "\n".join(c.iterdump())
        finally:
            c.close()

    def chats_of(self, key):
        """What the new backend lists and finds for this person."""
        return json.loads(py(ROOT / "backend/retrieval", self.chats, f"""
            import asyncio, json, chat_store as cs
            async def go():
                r = await cs.get_conversations({key!r})
                rows = r["conversations"] if isinstance(r, dict) else (r[0] if isinstance(r, tuple) else r)
                msgs = [m["content"] for c in rows for m in (await cs.get_conversation(c["id"], {key!r}))["messages"]]
                print(json.dumps(sorted(msgs))); await cs.close_db()
            asyncio.run(go())"""))

    def start_retrieval(self):
        """The first start of the new backend: it adds the document records.
        Returns {document id: owner}."""
        return json.loads(py(ROOT / "backend/retrieval", self.chats, f"""
            import asyncio, json, sys, types
            class Index:
                def get_collections(self):
                    return types.SimpleNamespace(collections=[types.SimpleNamespace(name="user_docs")])
                def scroll(self, **k):
                    return [types.SimpleNamespace(payload=p) for p in {self.qdrant.points!r}], None
            sys.modules["database"] = types.SimpleNamespace(
                get_qdrant=Index)
            import chat_store as cs, document_access as da
            da.ensure_collection = lambda: True
            async def go():
                await cs.init_db()
                await da.backfill()
                rows = await (await cs.get_db()).execute_fetchall("SELECT id, user_email FROM documents")
                for i, key in map(tuple, rows):
                    assert await da.file_path(key, i), i
                print(json.dumps(dict(map(tuple, rows)))); await cs.close_db()
            asyncio.run(go())"""))

    def docs_of(self, key):
        return sorted(p.name for p in (self.data / "user_docs" / h(key)).glob("*"))


@pytest.fixture
def install(tmp_path, old_tree):
    return Install(tmp_path, old_tree)


def assert_moved(i):
    assert i.chats_of("u1") == [f"membrane question by {ANN}", f"membrane question by {ANN_ALT}"]
    assert i.chats_of("u2") == [f"membrane question by {BEN}"]
    assert i.docs_of("u1") == [D1, D2] and i.docs_of("u2") == [D3]
    assert {(p["user_email"], p["document_id"]) for p in i.qdrant.points} == {("u1", D1), ("u1", D2), ("u2", D3)}


def assert_gateway_moved(i):
    c = sqlite3.connect(i.data / "gateway.db")
    assert c.execute("SELECT id, user_email FROM api_keys ORDER BY id").fetchall() == [
        ("k0", "u1"), ("k1", "u1"), ("k2", "u2")]
    assert c.execute("SELECT user_email, COUNT(*) FROM usage_log GROUP BY 1").fetchall() == [("u1", 2), ("u2", 1)]
    assert c.execute("SELECT email, address FROM user_activity ORDER BY 1").fetchall() == [("u1", ANN_ALT), ("u2", BEN)]
    # The new gateway starts on it: the keys are all there, without the switch "only our own model".
    py(ROOT / "frontend/gateway", i.gateway, "import main; main.init_db()")
    assert c.execute("SELECT id, own_model_only FROM api_keys ORDER BY id").fetchall() == [("k0", 0), ("k1", 0), ("k2", 0)]


def test_one_machine(install):
    out = install.upgrade("--yes")
    assert_moved(install)
    assert_gateway_moved(install)
    assert install.start_retrieval() == {D1: "u1", D2: "u1", D3: "u2"}
    # Data of an address without an account stays where it was, and is reported.
    assert install.chats_of(GONE) == [f"membrane question by {GONE}"]
    assert '"addresses_without_account": 1' in out
    log = install.log.read_text().splitlines()
    order = [next(n for n, l in enumerate(log) if l.startswith(x)) for x in ("build", "stop", "up -d --no-build qdrant")]
    assert order == sorted(order) and log[-1] == "up -d"
    assert list(install.data.glob("sessions.db.pre-upgrade-*")) and list(install.data.glob("chats.db.pre-converge-*"))
    # The new login service starts on the old database and agrees who is who.
    assert py(ROOT / "frontend/auth", install.auth, f"""
        import main
        main.init_db(); main.migrate_split_name_v1(); main.migrate_group_members_v1()
        main.migrate_identity_email_v1(); main.migrate_user_key_v1(); main.migrate_retired_user_ids_v1()
        print(main.lookup_user({ANN_ALT!r})["key"], main.lookup_user({BEN!r})["key"])""").split() == ["u1", "u2"]


def test_second_run_changes_nothing(install):
    install.upgrade("--yes")
    before = install.snapshot()
    install.upgrade("--yes")
    assert install.snapshot() == before


def test_dry_run_changes_nothing(install):
    before = install.snapshot()
    assert '"moved": 3' in install.upgrade("--dry-run")
    assert install.snapshot() == before
    assert not any(l.startswith(("build", "stop", "up")) for l in install.log.read_text().splitlines())


def test_asks_before_stopping(install):
    before = install.snapshot()
    assert "--yes" in install.upgrade(ok=False)
    assert install.snapshot() == before and "stop" not in install.log.read_text()


def test_continues_after_a_failure(install):
    services = ("munin-auth", "api-gateway", "retrieval", "qdrant")
    install.set(services, fail="converge.py files")
    assert "services are stopped" in install.upgrade("--yes", ok=False)
    install.set(services)
    install.upgrade("--yes")
    assert_moved(install)
    assert_gateway_moved(install)


def test_split_install(install):
    install.set(("retrieval", "qdrant"))
    before = install.snapshot()
    assert "frontend machine first" in install.upgrade("--yes", ok=False)
    assert install.snapshot() == before and "stop" not in install.log.read_text()

    install.set(("munin-auth", "api-gateway", "caddy"))
    install.upgrade("--yes")
    assert_gateway_moved(install)
    m = install.root / "munin-user-map.json"
    assert m.stat().st_mode & 0o777 == 0o600

    install.set(("retrieval", "qdrant"))
    install.upgrade("--yes", "--user-map", str(m))
    assert_moved(install)
    # Only an address without an account is left; that needs saying once more.
    install.upgrade("--yes", "--skip-unmapped")


def test_install_without_uploads_or_chats(install):
    (install.data / "chats.db").unlink()
    shutil.rmtree(install.data / "user_docs")
    install.qdrant.points = None
    install.upgrade("--yes")
    assert not (install.data / "chats.db").exists()
    assert_gateway_moved(install)


def test_ready_made_images(install):
    """images.yml: pull the release that is checked out and remember it."""
    env = install.root / ".env"
    env.write_text("MUNIN_VERSION=1.0.9\nCOMPOSE_FILE=a.yml:frontend/images.yml\nLAST=secret")
    assert "no ready-made images" in install.upgrade("--yes", ok=False)   # this checkout is -dev
    assert "stop" not in install.log.read_text()
    (install.root / "backend/retrieval/version.py").write_text('VERSION = "1.1.0"\n')
    install.upgrade("--yes")
    assert env.read_text() == "COMPOSE_FILE=a.yml:frontend/images.yml\nLAST=secret\nMUNIN_VERSION=1.1.0\n"
    assert "pull --ignore-buildable" in install.log.read_text()
    assert_moved(install)


def test_embedded_mode(install):
    """Munin inside another application: no login service, and nothing of it is started."""
    env = install.root / ".env"
    env.write_text("COMPOSE_FILE=a.yml:b.yml\nMUNIN_EMBEDDED=1\n")
    said = install.upgrade("--yes", ok=False)       # with munin-auth and caddy: they would start
    assert "frontend/embedded.yml" in said
    assert not any(l.startswith(("build", "stop", "up", "run")) for l in install.log.read_text().splitlines())

    # Users of a host, stored by key from the start.
    py(ROOT / "frontend/gateway", install.gateway, "import main; main.init_db()")
    c = sqlite3.connect(install.data / "gateway.db")
    c.execute("INSERT INTO host_users (id, name, created_at, updated_at) VALUES ('ada', 'Ada', '', '')")
    c.commit(); c.close()
    (install.data / "chats.db").unlink()
    install.gateway.update(MUNIN_EMBEDDED="1", MUNIN_HOST_TOKEN="a" * 32, MUNIN_GATEWAY_TOKEN="b" * 32, KB_GATE_TOKEN="c" * 32,
                           MUNIN_HOST_ORIGIN="https://lab.example", MUNIN_PUBLIC_URL="https://lab.example/shared")
    install.set(("api-gateway", "retrieval", "qdrant"))
    before = install.snapshot_of("gateway.db")
    said = install.upgrade("--yes", ok=False)       # a path that configure.sh took before the gateway had the page
    assert "must not begin with /shared" in said and "Traceback" not in said
    assert not any(l.startswith(("stop", "up")) for l in install.log.read_text().splitlines())
    install.gateway["MUNIN_PUBLIC_URL"] = "https://lab.example/munin"
    install.set(("api-gateway", "retrieval", "qdrant"))
    install.upgrade("--dry-run")
    assert not any(l.startswith(("build", "stop", "up")) for l in install.log.read_text().splitlines())
    assert "Add webui to COMPOSE_PROFILES" in install.upgrade("--yes")      # from before the gateway had the page
    assert install.snapshot_of("gateway.db") == before
    [saved] = install.data.glob("gateway.db.pre-upgrade-*")
    assert sqlite3.connect(saved).execute("SELECT id FROM host_users").fetchall() == [("ada",)]
    log = install.log.read_text()
    assert "munin-auth" not in log and "caddy" not in log and "stop api-gateway retrieval" in log
    assert log.splitlines()[-1] == "up -d"

    install.set(("api-gateway", "webui-build"))     # the gateway on a machine of its own
    assert "COMPOSE_PROFILES" not in install.upgrade("--yes")
