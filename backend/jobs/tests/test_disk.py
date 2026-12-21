"""Disk use (finding: 'disk exhaustion'): the log is capped and counted, a
user's retained results are capped at submit, and one upload at a time per
job so parallel streams cannot multiply the input budget. The running-job
quota itself is in munin-jobdir (lease) and the preflight (test_end_order)."""
from __future__ import annotations

import asyncio
from dataclasses import replace

import httpx

from munin_jobs.config import GIB, JobsConfig, Limits
from munin_jobs.fake_slurm import Outcome

from conftest import ALICE


def _log(h, job_id: str):
    return h.jobdirs.path(job_id) / "out" / "log.txt"


def _run_with_log(h, nbytes: int, **body) -> dict:
    j = h.submitted(**body)
    h.tick()
    h.tick(5)
    with open(_log(h, j["id"]), "ab") as f:
        f.write(b"".join(b"line %06d\n" % i for i in range(nbytes // 12)) + b"THE END\n")
    h.tick(30)
    return h.job(j["id"])


def test_oversize_output_caps_the_log_too(make_harness):
    h = make_harness(replace(JobsConfig(), limits=replace(Limits(), max_output_bytes=10_000)))
    total = 0
    for _ in range(4):
        r = _run_with_log(h, 50_000)
        assert (r["state"], r["reason"]) == ("failed", "output_too_large")
        size = _log(h, r["id"]).stat().st_size
        assert size <= 5_000
        assert r["output_bytes"] <= 10_000
        assert _log(h, r["id"]).read_bytes().endswith(b"[fake] t=20s\n")
        total += size
        h.tick(5)
    assert total <= 4 * 5_000


def test_long_log_keeps_its_tail(make_harness):
    h = make_harness(replace(JobsConfig(), log_keep_bytes=2_000))
    r = _run_with_log(h, 50_000)
    assert r["state"] == "done"
    data = _log(h, r["id"]).read_bytes()
    assert len(data) <= 2_200
    assert data.startswith(b"[munin] log truncated") and data.endswith(b"[fake] t=20s\n")
    assert r["output_bytes"] < 5_000


def test_retained_results_are_capped_per_user(make_harness):
    h = make_harness(replace(JobsConfig(), limits=replace(Limits(), max_retained_bytes=40_000)))
    first = _run_with_log(h, 50_000)
    assert first["state"] == "done" and first["output_bytes"] > 50_000
    j = h.draft()
    r = h.submit(j["id"])
    assert r.status_code == 409, r.text
    err = r.json()["error"]
    assert err["code"] == "limit_storage" and err["limit"] == 40_000 and err["used"] >= 40_000
    # Deleting the old job's files frees the space.
    assert h.req("DELETE", f"/jobs/{first['id']}").status_code == 200
    assert h.submit(j["id"]).status_code == 200


def test_options_report_the_retained_limit(h):
    lim = h.req("GET", "/jobs/options").json()["limits"]
    assert lim["max_retained_bytes"] == 30 * GIB


def test_one_upload_at_a_time_per_job(make_harness):
    h = make_harness(replace(JobsConfig(), limits=replace(Limits(), max_input_bytes=1000)))
    job = h.create(entry="fit.py")
    jd = h.jobdirs.path(job["id"])
    peak = {"bytes": 0}

    def part_bytes() -> int:
        return sum(p.stat().st_size for p in jd.glob(".part-*"))

    async def body():
        for _ in range(9):
            yield b"x" * 100
            await asyncio.sleep(0.005)
            peak["bytes"] = max(peak["bytes"], part_bytes())

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url="http://broker") as c:
            return await asyncio.gather(*[
                c.put(f"/jobs/{job['id']}/files/in/fit.py", content=body(),
                      headers={**ALICE, "Content-Type": "application/octet-stream"}) for _ in range(10)])
    rs = asyncio.run(go())
    codes = sorted(r.status_code for r in rs)
    assert codes.count(200) >= 1
    busy = [r for r in rs if r.status_code == 409]
    assert busy and all(r.json()["error"]["code"] == "upload_busy" for r in busy)
    assert peak["bytes"] <= 1000
    assert part_bytes() == 0
    # Afterwards the job takes uploads again.
    assert h.upload(job["id"], "fit.py", b"print(1)\n").status_code == 200
