"""docparse's child process: what it may do, and that damaged, locked and
hostile files end with a status, in time, and leave no process behind."""
import asyncio
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import document_testing
import docparse_testing as t
from docparse import child, run
from docparse_testing import W_NS, assemble, bomb, docx, p, parse, pdf, r, text

ROOT = os.geteuid() == 0
SIMPLE = pdf(text(72, 700, "Simple page"))


# --- damaged and locked files ------------------------------------------------------------

def zipped(**parts: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in parts.items():
            z.writestr(name.replace("__", "/") + ".xml", content)
    return out.getvalue()


def locked(user: str) -> bytes:
    import pypdf
    writer = pypdf.PdfWriter(clone_from=io.BytesIO(SIMPLE))
    writer.encrypt(user, "owner", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_damaged_and_locked_files():
    good = docx(p(r("Simple page")))
    loop = assemble([b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[2 0 R 2 0 R]/Count 9>>"])
    for what, data, ext, want in (
            ("no PDF", b"this is not a PDF", ".pdf", "damaged"), ("empty", b"", ".pdf", "damaged"),
            ("the first bytes of a PDF", SIMPLE[:60], ".pdf", "damaged"), ("a picture", document_testing.PNG, ".pdf", "damaged"),
            ("password", locked("secret"), ".pdf", "password"), ("no zip", b"this is not a zip", ".docx", "damaged"),
            ("half a zip", good[:len(good) // 2], ".docx", "damaged"), ("another zip", zipped(a="<a/>"), ".docx", "damaged"),
            ("broken XML", zipped(word__document="<a><b></a>"), ".docx", "damaged"),
            ("no body", zipped(word__document="<a/>"), ".docx", "damaged"),
            ("an old .doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 900, ".docx", "damaged"),
            ("a locked DOCX", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 900 + "EncryptedPackage".encode("utf-16-le"),
             ".docx", "password")):
        got = parse(data, ext)
        assert got.status == want and not got.blocks, (what, got)
    assert parse(locked("")).text() == "Simple page", "only the owner's password is set"
    got = parse(loop)
    assert not got.blocks, got
    half = parse(pdf(*[text(72, 700, f"Page number {n}") for n in range(40)])[:-3000])
    assert half.status in ("ok", "damaged"), "cut off at the end"
    assert not t.children()


def test_random_damage_never_hangs():
    import random
    rng = random.Random(3)
    base = pdf(*[text(72, 700 - 20 * n, f"Some words {n}") for n in range(5)])
    for _ in range(40):
        data = bytearray(base)
        for _ in range(rng.randint(1, 30)):
            data[rng.randrange(len(data))] = rng.randrange(256)
        assert parse(bytes(data)).status in ("ok", "damaged", "limit", "crashed")
    assert not t.children()


# --- too much ------------------------------------------------------------------------------

def big_docx(size: int, lie: bool = False) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        with z.open("word/document.xml", "w", force_zip64=True) as f:
            f.write(f"<w:document {W_NS}><w:body>".encode())
            block = p(r("too much")).encode() * 8000
            for _ in range(size // len(block)):
                f.write(block)
            f.write(b"</w:body></w:document>")
    data = out.getvalue()
    if lie:         # the directory says the part is small
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            info = z.getinfo("word/document.xml")
        for true in (info.file_size.to_bytes(4, "little"), info.file_size.to_bytes(8, "little")):
            data = data.replace(true, (1000).to_bytes(len(true), "little"))
    return data


def test_bombs():
    entities = "<!DOCTYPE d [<!ENTITY a \"" + "x" * 50 + "\">" + "".join(
        f'<!ENTITY {b} "{f"&{a};" * 20}">' for a, b in zip("abcdefgh", "bcdefghi")) + "]><d><body><p><r><t>&i;</t></r></p></body></d>"
    deep = "<d><body>" + "<sdt>" * 200_000 + "</sdt>" * 200_000 + "</body></d>"
    million = text(72, 700, "again").encode()
    for what, data, ext, want in (
            ("2 GB of nothing", bomb(2 << 30, b" "), ".pdf", ("ok", "limit")),
            ("4 GB, packed twice", bomb(4 << 30, b"0 0 m ", 2), ".pdf", ("limit",)),
            ("a million texts", bomb(len(million) * 1_000_000, million), ".pdf", ("limit",)),
            ("5 million paths", bomb(20 * 5_000_000, b"0 0 9 9 re f 1 1 9 9 re f\n"), ".pdf", ("limit",)),
            ("a DOCX of 2 GB", big_docx(2 << 30), ".docx", ("limit",)),
            ("a DOCX of 300 MB", big_docx(300 << 20), ".docx", ("limit", "damaged")),
            ("a DOCX that lies about its size", big_docx(600 << 20, lie=True), ".docx", ("damaged", "limit")),
            ("entities", zipped(word__document=entities), ".docx", ("ok", "damaged")),
            ("deep nesting", zipped(word__document=deep), ".docx", ("damaged",))):
        started = time.monotonic()
        got = parse(data, ext)
        took = time.monotonic() - started
        print(f"       {what}: {len(data)} bytes, {got.status}, {took:.1f} s")
        assert got.status in want and not got.blocks and took < 50, (what, got.status, took)
        assert not t.children(), what


def test_a_long_file_keeps_its_beginning():
    import docparse
    many = pdf(*[text(72, 700, f"Page number {n}") for n in range(1, docparse.MAX_PAGES + 51)])
    got = parse(many)
    assert got.status == "ok" and got.warnings == ["pages_cut"], (got.status, got.warnings)
    assert got.meta == {"pages": docparse.MAX_PAGES + 50, "pages_read": docparse.MAX_PAGES, "scans": ""}
    assert got.blocks[-1].text == f"Page number {docparse.MAX_PAGES}"
    from docparse import pdf as reader
    got = reader.parse(many, reader.reader(), time.monotonic())
    assert (got.warnings, got.meta["pages_read"]) == (["pages_cut"], 1), "its own time is up"
    got = parse(b"a paragraph of a hundred characters or so, as they are in a normal text file....................\n\n"
                * 300_000, ".txt")
    assert got.status == "ok" and got.warnings == ["text_cut"] and len(got.text()) == docparse.MAX_CHARS
    got = parse(b"word\n\n" * 1_000_000, ".txt")
    assert (got.status, got.warnings, len(got.blocks)) == ("ok", [], docparse.MAX_BLOCKS) and len(got.text()) == 5_999_998


def test_without_liteparse_the_text_still_comes():
    from docparse import pdf as reader

    class Broken:
        def parse_batches(self, data, size):
            raise RuntimeError("panic")
    page = text(72, 700, "First line") + text(72, 680, "white", before="1 g") + text(72, 660, "Last line")
    got = reader.parse(pdf(page, page), Broken(), time.monotonic() + 9)
    assert got.status == "ok" and got.warnings == ["plain"] and got.meta["hidden"] == {"colour": 10}, got
    assert [b.text.split("\n") for b in got.blocks] == [["First line", "Last line"]] * 2, got


# --- the limits themselves -------------------------------------------------------------------

@contextmanager
def child_that(does: str):
    """Another child in place of child.py: locked down, then it does this."""
    code = textwrap.dedent(f"""\
        import json, os, socket, sys, time
        sys.path.append({str(t.HERE.parent)!r})
        from docparse import child
        env = dict(os.environ)
        child.lock_down(int(sys.argv[2]))
        """) + textwrap.dedent(does)
    with tempfile.NamedTemporaryFile("w", suffix=".py") as f:
        f.write(code)
        f.flush()
        with patch.object(run, "CHILD", f.name):
            yield


async def raw(path: str = os.devnull) -> tuple[int, bytes]:
    """What the child of ``child_that`` writes, started as run.py starts it."""
    got = {}
    read = run._read

    async def keep(proc):
        out = await read(proc)
        got.update(out=out, code=proc.returncode)
        return out
    with patch.object(run, "_read", keep):
        await run.parse(path, ".txt")
    return got["code"], got["out"]


def test_what_the_child_may_do():
    os.environ["A_SECRET"] = "hunter2"
    with child_that("""
        def tried(what):
            try:
                what()
                return "worked"
            except OSError as e:
                return type(e).__name__
        import resource
        print(json.dumps({"env": sorted(env), "uid": os.getresuid(), "gid": os.getresgid(), "groups": os.getgroups(),
            "socket": tried(socket.socket), "file": tried(lambda: open("/etc/passwd")), "write": tried(lambda: open("x", "w")),
            "socket in place of stdin": (os.close(0), tried(socket.socket))[1],
            "fork": tried(os.fork) if os.getuid() == child.UID else "not tried", "root": tried(lambda: os.setuid(0)),
            "list": tried(lambda: os.listdir("/")), "kill": tried(lambda: os.kill(int(sys.argv[2]), 0)),
            "core": resource.getrlimit(resource.RLIMIT_CORE), "cpu": resource.getrlimit(resource.RLIMIT_CPU)}))
        """):
        code, out = asyncio.run(raw())
    del os.environ["A_SECRET"]
    got = json.loads(out)
    assert code == 0 and got["env"] == ["HOME", "LANG", "MIMALLOC_ARENA_EAGER_COMMIT", "PATH"], got
    assert set(run.child_env()) == set(got["env"]) and b"hunter2" not in out
    assert {got[k] for k in ("socket", "socket in place of stdin", "file", "write", "list")} == {"OSError"}, got
    assert got["core"] == [0, 0] and got["cpu"] == [child.CPU_S] * 2
    if ROOT:
        assert got["uid"] == got["gid"] == [child.UID] * 3 and got["groups"] == [], got
        assert got["root"] == got["kill"] == "PermissionError" and got["fork"] == "BlockingIOError", got
    else:
        print("[SKIP] not root: the user is not changed here")


def test_the_child_sees_no_files():
    if not ROOT:
        print("[SKIP] not root")
        return
    code = (f"import os, sys; sys.path.append({str(t.HERE.parent)!r}); from docparse import child; import resource\n"
            "resource.setrlimit = lambda *a: None\nchild.lock_down(os.getppid())\n"
            "for f in (lambda: os.listdir('/'), lambda: open('/etc/passwd'), lambda: open('/x', 'w'), "
            "lambda: os.listdir('/proc')):\n    try: print(f())\n    except OSError as e: print(type(e).__name__)")
    out = subprocess.run([sys.executable, "-P", "-c", code], capture_output=True, text=True)
    assert out.stdout.split() == ["PermissionError"] * 4, (out.stdout, out.stderr)


def test_what_goes_wrong_in_the_child_becomes_a_status():
    head = '{"format": 1, "parser": 1, "status": "ok", "chars": 1, "warnings": []}'
    for what, does, want in (
            ("memory", "x = bytearray(600 << 20)", "crashed"),      # child.main turns it into EXIT_MEMORY
            ("abort", "os.abort()", "limit"), ("ends early", "os._exit(3)", "crashed"),
            ("not ready", "os._exit(5)", "failed"), ("out of memory", "os._exit(4)", "limit"),
            ("nothing", "", "crashed"), ("no JSON", "print('{')", "crashed"),
            ("no header", "print('[1]')", "crashed"), ("deep", "print('[' * 200000)", "crashed"),
            ("a wrong status", f"print({head.replace('ok', 'great')!r})", "crashed"),
            ("a wrong number", f"print({head.replace(': 1, ', ': -1, ')!r})", "crashed"),
            ("a wrong block", f"print({head!r}); print('text')", "crashed"),
            ("a wrong page", f"print({head!r}); print('-1', '', '', '', 'text', 'x', sep=chr(31))", "crashed"),
            ("a wrong kind", f"print({head!r}); print('', '', '', '', '<b>', 'x', sep=chr(31))", "crashed"),
            ("less text than it says", f"print({head!r}); print('', '', '', '', 'text', '', sep=chr(31))", "crashed"),
            ("no end", f"print({head!r}); print('', '', '', '', 'text', 'x', sep=chr(31), end='')", "crashed"),
            ("no UTF-8", "sys.stdout.buffer.write(b'\\xff\\xfe')", "crashed"),
            ("good", f"print({head!r}); print('', '', '', '', 'text', 'x', sep=chr(31))", "ok")):
        with child_that(does):
            got = asyncio.run(run.parse(os.devnull, ".txt"))
        assert got.status == want, (what, got)
    with child_that("while True: sys.stdout.write('x' * 65536)"), patch.object(run, "MAX_OUTPUT", 1 << 20):
        assert asyncio.run(run.parse(os.devnull, ".txt")).status == "crashed"
    assert asyncio.run(run.parse("/no/such/file.pdf", ".pdf")).status == "failed"
    with patch.object(run.sys, "executable", "/no/such/python"):
        assert asyncio.run(run.parse(os.devnull, ".pdf")).status == "failed"
    assert not t.children()


def test_forged_output_costs_little():
    """The service reads this itself, so it must not blow up there."""
    import tracemalloc
    import docparse
    head = b'{"format": 1, "parser": 1, "status": "ok", "chars": 1, "warnings": []}\n'
    size = 8 << 20
    for what, data in (("one deep header", b"[]," * (size // 3)), ("empty lines", b"\n" * size), ("nested", head + b"[]," * (size // 3)),
                       ("objects", head + b"{}," * (size // 3)), ("separators", head + b"\x1f" * size),
                       ("empty blocks", head + b"\x1f\x1f\x1f\x1ftext\x1f\n" * (size // 10))):
        tracemalloc.start()
        try:
            docparse.load(data)
            raise AssertionError(what)
        except ValueError:
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 8 * size, (what, peak)


def test_what_is_stored_comes_back():
    import docparse
    blocks = [docparse.Block("a | b\nc | d", "table", 3, "Head"), docparse.Block('"q" \\ {[\t] \u00e4 \U0001f600')]
    kept = docparse.Parsed("ok", blocks, {"pages": 3, "pages_read": 3, "hidden": {"tiny": 2}}, ["plain"])
    assert docparse.load(kept.dump()) == kept
    odd = docparse.load(docparse.Parsed("ok", [docparse.Block("x\x1fy\x1ez\ud800")]).dump())
    assert odd.text() == "x y z?"
    try:
        docparse.load(kept.dump()[:-9])
        raise AssertionError("cut off")
    except ValueError:
        pass


def test_a_long_heading_does_not_fill_the_output():
    import docparse
    title = "A heading that goes on " * 90
    got = parse(docx(p(r(title), props='<w:outlineLvl w:val="0"/>') + p(r("short")) * 40_000), ".docx")
    assert got.status == "ok" and len(got.blocks) == 40_001 and got.blocks[0].text == title.strip(), got.status
    assert got.blocks[-1].heading == title[:docparse.MAX_HEADING]


def test_a_slow_page_costs_only_the_end():
    from docparse import pdf as reader
    real, clock = reader._page, [0.0]

    def slow(*args):
        try:
            return real(*args)
        finally:
            clock[0] += 10
    many = pdf(*[text(72, 700, f"Page number {n}") for n in range(1, 11)])
    with patch.object(reader, "_page", slow), patch.object(reader.time, "monotonic", lambda: clock[0]):
        got = reader.parse(many, reader.reader(), 30)
    assert (got.status, got.warnings, got.meta) == ("ok", ["pages_cut"], {"pages": 10, "pages_read": 4, "scans": ""}), got


SLEEP = "sys.stdout.write('x'); sys.stdout.flush(); time.sleep(60)"


def test_a_child_that_does_not_end_is_killed():
    with child_that(SLEEP), patch.object(run, "LIMIT_S", 0.7):
        started = time.monotonic()
        assert asyncio.run(run.parse(os.devnull, ".txt")).status == "limit"
        assert time.monotonic() - started < 3 and not t.children()

    async def cancelled():
        task = asyncio.create_task(run.parse(os.devnull, ".txt"))
        while not t.children():
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        task.cancel()
        try:
            await task
            raise AssertionError("not cancelled")
        except asyncio.CancelledError:
            pass
        assert not t.children() and run._places._value == run.CHILDREN
    with child_that(SLEEP):
        asyncio.run(cancelled())


def test_a_full_house_says_busy():
    async def body():
        with patch.object(run, "_places", asyncio.Semaphore(run.CHILDREN)), patch.object(run, "WAIT_S", 0.3):
            tasks = [asyncio.create_task(run.parse(os.devnull, ".txt")) for _ in range(run.CHILDREN)]
            await asyncio.sleep(0.1)
            assert (await run.parse(os.devnull, ".txt")).status == "busy" and len(t.children()) == run.CHILDREN
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    with child_that(SLEEP):
        asyncio.run(body())
    assert not t.children()


def test_one_user_has_one_place():
    async def body():
        with patch.object(run, "_places", asyncio.Semaphore(run.CHILDREN)), patch.object(run, "WAIT_S", 0.5):
            slow = [asyncio.create_task(run.parse(os.devnull, ".txt", "ann")) for _ in range(3)]
            await asyncio.sleep(0.2)
            assert len(t.children()) == 1
            other = asyncio.create_task(run.parse(os.devnull, ".txt", "ben"))
            await asyncio.sleep(0.2)
            assert len(t.children()) == 2, "the other user is read meanwhile"
            assert [(await x).status for x in slow[1:]] == ["busy"] * 2
            for task in (slow[0], other):
                task.cancel()
            await asyncio.gather(slow[0], other, return_exceptions=True)
            assert not run._owners and run._places._value == run.CHILDREN
    with child_that(SLEEP):
        asyncio.run(body())
    assert not t.children()


def test_the_child_ends_with_its_parent():
    with child_that(SLEEP):
        code = (f"import asyncio, sys; sys.path.append({str(t.HERE.parent)!r}); from docparse import run\n"
                f"run.CHILD = {run.CHILD!r}\nasyncio.run(run.parse('/dev/null', '.txt'))")
        parent = subprocess.Popen([sys.executable, "-c", code])
        try:
            until = time.monotonic() + 10
            found = []
            while not found and time.monotonic() < until:
                time.sleep(0.05)
                found = [int(e) for e in filter(str.isdigit, os.listdir("/proc"))
                         if _stat(e)[1:2] == [str(parent.pid)] and run.CHILD in _command(e)]
            time.sleep(0.5)     # until it has asked for the signal
        finally:
            parent.send_signal(signal.SIGKILL)
            parent.wait()
        time.sleep(0.3)
        assert found and all(_stat(e)[:1] in ([], ["Z"]) for e in map(str, found)), found


def _stat(pid: str) -> list[str]:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    except OSError:
        return []


def _command(pid: str) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_text()
    except OSError:
        return ""


def test_the_image_copies_the_package():
    dockerfile = t.HERE.parent / "Dockerfile"
    if not dockerfile.is_file():
        print("[SKIP] no Dockerfile here")
        return
    assert "COPY docparse /app/docparse/" in dockerfile.read_text().splitlines()


if __name__ == "__main__":
    sys.exit(document_testing.main(globals()))
