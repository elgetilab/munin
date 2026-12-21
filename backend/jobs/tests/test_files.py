"""Uploads (chunks, offsets, size and count limits), path traversal in
uploads and downloads, symlinks, file listing, downloads, zip and the log."""
from __future__ import annotations

import io
import os
import zipfile
from dataclasses import replace

import pytest

from munin_jobs.config import JobsConfig, Limits
from munin_jobs.paths import check_entry, split_rel, split_wire
from munin_jobs.errors import JobError

from conftest import ALICE


def code(r):
    return r.status_code, r.json()["error"]["code"]


def finished(h, entry="fit.py"):
    j = h.submitted(entry=entry)
    h.tick()
    h.tick(5)
    h.tick(30)
    assert h.job(j["id"])["state"] == "done"
    return j


# ── path rules ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [
    "..", "../x", "a/../../etc/passwd", ".hidden", "-rf", "a//b", "/abs", "a/", "", "a\\b", "a\x00b",
    "x" * 129, "/".join(["a"] * 9), "ä.py", "a/./b", "a:b", "a\nb",
])
def test_split_rel_rejects(bad):
    with pytest.raises(JobError) as e:
        split_rel(bad)
    assert e.value.code == "invalid_path"


@pytest.mark.parametrize("ok", ["fit.py", "data/a.csv", "_x", "a b.txt", "A-1_2.tar.gz", "/".join(["a"] * 8)])
def test_split_rel_accepts(ok):
    assert "/".join(split_rel(ok)) == ok


def test_split_wire():
    assert split_wire("in/data/a.csv") == ("in", ["data", "a.csv"])
    for bad in ("etc/passwd", "in", "in/", "../in/a", "in/../work/a", "/in/a", "work/" + "/".join(["a"] * 8)):
        with pytest.raises(JobError):
            split_wire(bad)


def test_entry_rules():
    assert check_entry("src/run.sh") == "src/run.sh"
    for bad, c in (("run.exe", "invalid_entry"), (".py", "invalid_path"), ("../x.py", "invalid_path"),
                   ("x.PY", "invalid_entry")):
        with pytest.raises(JobError) as e:
            check_entry(bad)
        assert e.value.code == c


# ── uploads ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", [
    "../escape.py", "..%2Fescape.py", "%2e%2e/escape.py", "a/%2e%2e/%2e%2e/escape.py", ".bashrc",
    "a%5C..%5Cb", "x%00y", "sub/.git/config",
])
def test_upload_traversal_refused(h, path):
    j = h.create()
    r = h.upload(j["id"], path, b"pwned")
    assert r.status_code in (400, 404, 405), r.text  # 405: the client folded ".." into another route
    if r.status_code == 400:
        assert r.json()["error"]["code"] == "invalid_path"
    root = h.jobdirs.root
    assert not (root / "escape.py").exists() and not (root.parent / "escape.py").exists()
    assert not any(p.name == "escape.py" for p in root.rglob("*"))
    assert h.row(j["id"])["input_bytes"] == 0


def test_upload_through_symlinked_dir_refused(h, tmp_path):
    j = h.create()
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, h.jobdirs.path(j["id"]) / "in" / "link")
    r = h.upload(j["id"], "link/x.py", b"pwned")
    assert code(r) == (400, "invalid_path")
    assert list(outside.iterdir()) == []


def test_upload_replace_append_and_offsets(h):
    j = h.create()
    jid = j["id"]
    assert h.upload(jid, "data/a.csv", b"12345").json() == {"path": "in/data/a.csv", "size": 5, "input_bytes": 5}
    assert h.upload(jid, "data/a.csv", b"678", offset=5).json()["size"] == 8
    r = h.upload(jid, "data/a.csv", b"zz", offset=3)
    assert code(r) == (409, "offset_mismatch") and r.json()["error"]["size"] == 8
    assert h.upload(jid, "data/a.csv", b"new").json()["size"] == 3   # no offset: replace
    assert h.upload(jid, "b.txt", b"xy", offset=0).json() == {"path": "in/b.txt", "size": 2, "input_bytes": 5}
    assert (h.jobdirs.path(jid) / "in" / "data" / "a.csv").read_bytes() == b"new"
    # Appending to a file that does not exist yet with offset > 0.
    assert code(h.upload(jid, "c.txt", b"x", offset=4)) == (409, "offset_mismatch")
    # Nothing left behind in the job directory but in/, work/, out/.
    assert sorted(p.name for p in h.jobdirs.path(jid).iterdir()) == ["in", "out", "work"]


def test_upload_too_large_keeps_previous_size(make_harness):
    h = make_harness(replace(JobsConfig(), limits=replace(Limits(), max_input_bytes=10)))
    j = h.create()
    h.upload(j["id"], "a.bin", b"123456")
    r = h.upload(j["id"], "b.bin", b"12345")
    assert code(r) == (413, "input_too_large")
    assert r.json()["error"]["limit"] == 10 and r.json()["error"]["used"] == 6
    r = h.upload(j["id"], "a.bin", b"7890X", offset=6)
    assert code(r) == (413, "input_too_large")
    assert (h.jobdirs.path(j["id"]) / "in" / "a.bin").read_bytes() == b"123456"
    assert not (h.jobdirs.path(j["id"]) / "in" / "b.bin").exists()
    assert h.row(j["id"])["input_bytes"] == 6
    # Replacing the same file counts the new size, not old + new.
    assert h.upload(j["id"], "a.bin", b"0123456789").json()["input_bytes"] == 10


def test_streamed_upload_without_length_is_counted(make_harness):
    h = make_harness(replace(JobsConfig(), limits=replace(Limits(), max_input_bytes=10)))
    j = h.create()

    def body():
        for _ in range(5):
            yield b"abc"
    r = h.req("PUT", f"/jobs/{j['id']}/files/in/s.bin", content=body())
    assert code(r) == (413, "input_too_large")
    assert not (h.jobdirs.path(j["id"]) / "in" / "s.bin").exists()
    assert [p.name for p in h.jobdirs.path(j["id"]).iterdir() if p.name.startswith(".part")] == []


def test_too_many_files(make_harness):
    h = make_harness(replace(JobsConfig(), limits=replace(Limits(), max_files=2)))
    j = h.create()
    h.upload(j["id"], "a", b"1")
    h.upload(j["id"], "b", b"1")
    assert h.upload(j["id"], "a", b"22").status_code == 200  # replacing is fine
    r = h.upload(j["id"], "c", b"1")
    assert code(r) == (413, "too_many_files") and r.json()["error"]["limit"] == 2


def test_upload_only_while_draft(h):
    j = h.submitted()
    assert code(h.upload(j["id"], "x.py", b"1")) == (409, "wrong_state")
    assert code(h.req("DELETE", f"/jobs/{j['id']}/files/in/fit.py")) == (409, "wrong_state")


def test_upload_file_over_directory_refused(h):
    j = h.create()
    h.upload(j["id"], "d/a.txt", b"1")
    assert code(h.upload(j["id"], "d", b"1")) == (400, "invalid_path")
    assert code(h.upload(j["id"], "d/a.txt/b", b"1")) == (400, "invalid_path")


def test_delete_input(h):
    j = h.create()
    h.upload(j["id"], "a.txt", b"123")
    h.upload(j["id"], "b.txt", b"45")
    r = h.req("DELETE", f"/jobs/{j['id']}/files/in/a.txt")
    assert r.json() == {"path": "in/a.txt", "input_bytes": 2}
    assert code(h.req("DELETE", f"/jobs/{j['id']}/files/in/a.txt")) == (404, "file_not_found")
    assert code(h.req("DELETE", f"/jobs/{j['id']}/files/in/..%2Fb.txt")) == (400, "invalid_path")


# ── listing and downloads ───────────────────────────────────────────────────

def test_listing_while_running_is_manifest_only(h):
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(5)
    r = h.req("GET", f"/jobs/{j['id']}/files").json()
    assert r["complete"] is False and r["files"] == [{"path": "in/hang.py", "size": len(b"print('hello')\n"),
                                                       "mtime": None}]
    assert code(h.req("GET", f"/jobs/{j['id']}/files/out/log.txt")) == (409, "wrong_state")


def test_listing_and_download_after_end(h):
    j = finished(h)
    r = h.req("GET", f"/jobs/{j['id']}/files").json()
    paths = [f["path"] for f in r["files"]]
    assert paths == sorted(paths)
    assert {"in/fit.py", "work/result.txt", "work/table.csv", "out/log.txt", "out/exit_code"} <= set(paths)
    assert r["complete"] is True and r["truncated"] is False
    d = h.req("GET", f"/jobs/{j['id']}/files/work/result.txt")
    assert d.status_code == 200 and d.content == f"ok {j['id']}\n".encode()
    assert d.headers["content-disposition"].startswith("attachment;")
    assert d.headers["x-content-type-options"] == "nosniff"
    assert d.headers["content-security-policy"] == "sandbox"
    inline = h.req("GET", f"/jobs/{j['id']}/files/work/table.csv?inline=1")
    assert inline.headers["content-disposition"].startswith("inline;")
    assert inline.headers["content-type"].startswith("text/csv")
    assert code(h.req("GET", f"/jobs/{j['id']}/files/work/nope.txt")) == (404, "file_not_found")


def test_inline_refused_for_html(h):
    j = finished(h)
    (h.jobdirs.path(j["id"]) / "work" / "x.html").write_text("<script>alert(1)</script>")
    r = h.req("GET", f"/jobs/{j['id']}/files/work/x.html?inline=1")
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["content-security-policy"] == "sandbox"


@pytest.mark.parametrize("path", [
    "work/../../../etc/passwd", "work/%2e%2e/%2e%2e/jobs.db", "..%2F..%2Fjobs.db", "etc/passwd",
    "work/.secret", "in/..%2F..%2F..%2Fjobs.db", "job.sh", "out/../job.sh",
])
def test_download_traversal_refused(h, path):
    j = finished(h)
    r = h.req("GET", f"/jobs/{j['id']}/files/{path}")
    assert r.status_code in (400, 404), (path, r.status_code)
    assert b"root:" not in r.content and b"SQLite" not in r.content and b"apptainer" not in r.content


def test_download_symlink_planted_by_job_is_refused(h, tmp_path):
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(5)
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret")
    work = h.jobdirs.path(j["id"]) / "work"
    os.symlink(secret, work / "link.txt")
    os.symlink(tmp_path, work / "dirlink")
    h.req("POST", f"/jobs/{j['id']}/cancel")
    h.tick(1)
    for p in ("work/link.txt", "work/dirlink/secret.txt"):
        r = h.req("GET", f"/jobs/{j['id']}/files/{p}")
        assert r.status_code in (400, 404) and b"top secret" not in r.content
    listed = [f["path"] for f in h.req("GET", f"/jobs/{j['id']}/files").json()["files"]]
    assert "work/link.txt" not in listed and not any(p.startswith("work/dirlink") for p in listed)
    z = h.req("GET", f"/jobs/{j['id']}/zip?area=all")
    assert b"top secret" not in z.content


def test_zip(h):
    j = finished(h)
    r = h.req("GET", f"/jobs/{j['id']}/zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert f'filename="fit-spectra-{j["id"]}.zip"' in r.headers["content-disposition"]
    assert "content-length" not in r.headers
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert "work/result.txt" in names and "out/log.txt" in names and "in/fit.py" not in names
    assert zf.read("work/table.csv") == b"x,y\n1,2\n"
    assert zf.testzip() is None
    allz = zipfile.ZipFile(io.BytesIO(h.req("GET", f"/jobs/{j['id']}/zip?area=all").content))
    assert "in/fit.py" in allz.namelist()
    assert code(h.req("GET", f"/jobs/{j['id']}/zip?area=bogus")) == (400, "invalid_request")


def test_zip_and_download_states(h):
    d = h.draft()
    assert code(h.req("GET", f"/jobs/{d['id']}/zip")) == (409, "wrong_state")
    zf = zipfile.ZipFile(io.BytesIO(h.req("GET", f"/jobs/{d['id']}/zip?area=inputs").content))
    assert zf.namelist() == ["in/fit.py"]
    assert h.req("GET", f"/jobs/{d['id']}/files/in/fit.py").content == b"print('hello')\n"
    j = finished(h)
    h.req("DELETE", f"/jobs/{j['id']}")
    assert code(h.req("GET", f"/jobs/{j['id']}/zip")) == (409, "files_expired")
    assert code(h.req("GET", f"/jobs/{j['id']}/files/work/result.txt")) == (409, "files_expired")
    assert h.req("GET", f"/jobs/{j['id']}/files").json()["files"] == []


# ── log ─────────────────────────────────────────────────────────────────────

def test_log_tail_follow_and_eof(h):
    j = h.submitted()
    h.tick()
    h.tick(5)
    h.tick(10)
    first = h.req("GET", f"/jobs/{j['id']}/log?max=20").json()
    assert first["size"] > 20 and first["from"] == first["size"] - 20 and first["next"] == first["size"]
    assert first["eof"] is False
    h.tick(30)
    nxt = h.req("GET", f"/jobs/{j['id']}/log?from={first['next']}").json()
    assert nxt["from"] == first["next"] and "[fake] t=20s" in nxt["text"] and nxt["eof"] is True
    past = h.req("GET", f"/jobs/{j['id']}/log?from=999999").json()
    assert past["from"] == past["size"] and past["text"] == "" and past["eof"] is True
    assert code(h.req("GET", f"/jobs/{j['id']}/log?max=0")) == (400, "invalid_request")
    assert code(h.req("GET", f"/jobs/{j['id']}/log?max=1048577")) == (400, "invalid_request")
    assert code(h.req("GET", f"/jobs/{j['id']}/log?from=-1")) == (400, "invalid_request")


def test_log_holds_back_cut_utf8(h):
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(5)
    log = h.jobdirs.path(j["id"]) / "out" / "log.txt"
    log.write_bytes("ab\u00e9\u20ac".encode())  # a b, 2-byte, 3-byte
    r = h.req("GET", f"/jobs/{j['id']}/log?from=0&max=4").json()  # cuts the euro sign... and e-acute
    assert r["text"] == "ab\u00e9" and r["next"] == 4
    r = h.req("GET", f"/jobs/{j['id']}/log?from=0&max=6").json()
    assert r["text"] == "ab\u00e9" and r["next"] == 4
    r = h.req("GET", f"/jobs/{j['id']}/log?from=4").json()
    assert r["text"] == "\u20ac" and r["next"] == 7


def test_log_draft_and_expired(h):
    d = h.create()
    assert h.req("GET", f"/jobs/{d['id']}/log").json() == {"from": 0, "next": 0, "size": 0, "text": "",
                                                          "eof": False}
    j = finished(h)
    h.req("DELETE", f"/jobs/{j['id']}")
    assert code(h.req("GET", f"/jobs/{j['id']}/log")) == (409, "files_expired")


def test_unknown_area_listing_is_never_followed(h):
    j = finished(h)
    assert code(h.req("GET", f"/jobs/{j['id']}/files/tmp/x")) == (400, "invalid_path")
    assert ALICE  # keep import used
