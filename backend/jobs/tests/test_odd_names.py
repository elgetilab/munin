"""Output names outside the upload segment rule (finding: 'listed but not
downloadable; a non-UTF-8 name makes the listing 500 and the zip empty').
A job may write any name; reading an ended job's files accepts any segment
without '/' or NUL that is not '.' or '..'."""
from __future__ import annotations

import io
import os
import zipfile
from urllib.parse import quote

import pytest

from munin_jobs.errors import JobError
from munin_jobs.paths import split_wire_read

ODD = ["plot(1).png", "Ergebnis_\u00e4.csv", ".hidden", "a\\b.txt", "#x?.txt", "-rf", "x" * 200, "50%.txt"]


def _ended_with_odd_names(h) -> dict:
    j = h.submitted()
    h.tick()
    h.tick(5)
    h.tick(30)
    work = h.jobdirs.path(j["id"]) / "work"
    for name in ODD:
        (work / name).write_bytes(name.encode() + b"\n")
    (work / "sub dir").mkdir()
    (work / "sub dir" / "deep(2).txt").write_bytes(b"deep\n")
    fd = os.open(os.fsencode(str(work)) + b"/bad\xff.txt", os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, b"bad\n")
    os.close(fd)
    return j


def test_listing_skips_non_utf8_and_every_listed_file_downloads(h):
    j = _ended_with_odd_names(h)
    r = h.req("GET", f"/jobs/{j['id']}/files")
    assert r.status_code == 200, r.text
    paths = [f["path"] for f in r.json()["files"]]
    for name in ODD:
        assert f"work/{name}" in paths
    assert "work/sub dir/deep(2).txt" in paths
    assert not any("bad" in p for p in paths)
    for p in paths:
        url = f"/jobs/{j['id']}/files/" + "/".join(quote(s, safe="") for s in p.split("/"))
        d = h.req("GET", url)
        assert d.status_code == 200, (p, d.text)
    d = h.req("GET", f"/jobs/{j['id']}/files/work/" + quote("Ergebnis_\u00e4.csv", safe=""))
    assert d.content == "Ergebnis_\u00e4.csv\n".encode()
    assert "filename*=UTF-8''Ergebnis_%C3%A4.csv" in d.headers["content-disposition"]


def test_zip_carries_odd_names_and_skips_non_utf8(h):
    j = _ended_with_odd_names(h)
    r = h.req("GET", f"/jobs/{j['id']}/zip?area=results")
    assert r.status_code == 200 and len(r.content) > 0
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "work/plot(1).png" in names and "work/Ergebnis_\u00e4.csv" in names
    assert "work/a_b.txt" in names and not any("\\" in n for n in names)
    assert not any("bad" in n for n in names)
    assert "work/result.txt" in names


@pytest.mark.parametrize("path", [
    "work/..", "work/.", "work/../in/x", "work/a\x00b", "etc/passwd", "work", "work/", "work//a",
    "work/" + "a" * 256,
])
def test_read_rule_still_refuses_dot_segments_and_nul(path):
    with pytest.raises(JobError):
        split_wire_read(path)


def test_read_rule_accepts_odd_names():
    assert split_wire_read("work/sub dir/plot(1).png") == ("work", ["sub dir", "plot(1).png"])
    assert split_wire_read("work/.hidden") == ("work", [".hidden"])
