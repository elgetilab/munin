"""Per-user limits, admin overrides and pause, and the ceiling for all Munin
jobs together (section 2.4)."""
from __future__ import annotations

from munin_jobs.config import GIB

from conftest import ADMIN, ALICE, BOB


def err(r):
    return r.status_code, r.json()["error"]["code"]


def test_third_active_job_refused(h):
    h.submitted()
    h.submitted()
    d = h.draft()
    r = h.submit(d["id"])
    assert err(r) == (409, "limit_active") and r.json()["error"]["limit"] == 2
    assert "2 jobs" in r.json()["error"]["message"]
    assert h.job(d["id"])["state"] == "draft"
    # Another user is not affected.
    h.submitted(BOB)


def test_ended_jobs_free_the_slot(h):
    a = h.submitted()
    h.submitted()
    h.req("POST", f"/jobs/{a['id']}/cancel")
    h.submitted()


def test_second_gpu_job_refused(h):
    h.submitted(image="pytorch-cuda", resources={"gpus": 1})
    r = h.submit(h.draft(image="pytorch-cuda", resources={"gpus": 1})["id"])
    assert err(r) == (409, "limit_gpu") and r.json()["error"]["limit"] == 1


def test_resources_over_limit(h):
    for field, value, limit in (("cpus", 9, 8), ("mem_gb", 33, 32), ("time_min", 241, 240)):
        r = h.req("POST", "/jobs", json={"name": "x", "resources": {field: value}})
        assert err(r) == (400, "resources_exceed_limit")
        assert r.json()["error"]["field"] == field and r.json()["error"]["limit"] == limit


def test_resources_below_minimum_is_invalid_request(h):
    r = h.req("POST", "/jobs", json={"name": "x", "resources": {"cpus": 0}})
    assert err(r) == (400, "invalid_request") and r.json()["error"]["field"].endswith("cpus")


def test_gpu_on_cpu_image(h):
    r = h.req("POST", "/jobs", json={"name": "x", "image": "sci-python", "resources": {"gpus": 1}})
    assert err(r) == (400, "image_no_gpu")
    j = h.create(image="pytorch-cuda", resources={"gpus": 1})
    r = h.req("PATCH", f"/jobs/{j['id']}", json={"image": "sci-python"})
    assert err(r) == (400, "image_no_gpu")


def test_unknown_image_and_bad_entry(h):
    assert err(h.req("POST", "/jobs", json={"name": "x", "image": "nope"})) == (400, "unknown_image")
    assert err(h.req("POST", "/jobs", json={"name": "x", "entry": "run.exe"})) == (400, "invalid_entry")
    assert err(h.req("POST", "/jobs", json={"name": "x", "entry": "../run.py"})) == (400, "invalid_path")
    assert err(h.req("POST", "/jobs", json={"name": "   "})) == (400, "invalid_request")
    assert err(h.req("POST", "/jobs", json={"name": "a\x07b"})) == (400, "invalid_request")
    assert err(h.req("POST", "/jobs", json={"name": "x", "args": ["a" * 257]})) == (400, "invalid_request")
    assert err(h.req("POST", "/jobs", json={"name": "x", "args": ["a"] * 33})) == (400, "invalid_request")
    assert err(h.req("POST", "/jobs", json={"name": "x", "bogus": 1})) == (400, "invalid_request")


def test_entry_missing_at_submit(h):
    j = h.create()
    assert err(h.submit(j["id"])) == (400, "entry_missing")
    h.req("PATCH", f"/jobs/{j['id']}", json={"entry": "main.py"})
    assert err(h.submit(j["id"])) == (400, "entry_missing")
    h.upload(j["id"], "main.py", b"x")
    assert h.submit(j["id"]).status_code == 200


def test_drafts_limit(h):
    for _ in range(3):
        h.create()
    r = h.req("POST", "/jobs", json={"name": "x"})
    assert err(r) == (409, "limit_drafts") and r.json()["error"]["limit"] == 3


def test_admin_override_lowers_and_raises(h):
    r = h.req("PUT", "/admin/jobs/users/u12", ADMIN, json={"overrides": {"max_mem_gb": 16, "max_active": 1},
                                                           "note": "asked for less"})
    assert r.status_code == 200
    body = r.json()
    assert body["overrides"]["max_mem_gb"] == 16 and body["effective"]["max_mem_gb"] == 16
    assert body["updated_by"] == "admin@example.org" and body["note"] == "asked for less"
    r = h.req("POST", "/jobs", json={"name": "x", "resources": {"mem_gb": 17}})
    assert err(r) == (400, "resources_exceed_limit") and r.json()["error"]["limit"] == 16
    opts = h.req("GET", "/jobs/options").json()
    assert opts["limits"]["max_mem_gb"] == 16 and opts["defaults"]["mem_gb"] == 8
    h.submitted()
    assert err(h.submit(h.draft()["id"])) == (409, "limit_active")
    # Raise CPUs within the ceiling; a key left out stays, null clears.
    r = h.req("PUT", "/admin/jobs/users/u12", ADMIN, json={"overrides": {"max_active": None}}).json()
    assert r["overrides"]["max_active"] is None and r["overrides"]["max_mem_gb"] == 16
    assert r["effective"]["max_active"] == 2


def test_override_above_ceiling_refused(h):
    for field, value, limit in (("max_cpus", 9, 8), ("max_mem_gb", 49, 48), ("max_gpu_jobs", 2, 1),
                                ("max_active", 9, 8), ("max_time_min", 241, 240)):
        r = h.req("PUT", "/admin/jobs/users/u12", ADMIN, json={"overrides": {field: value}})
        assert err(r) == (400, "resources_exceed_limit"), field
        assert r.json()["error"]["limit"] == limit
    r = h.req("PUT", "/admin/jobs/users/u12", ADMIN, json={"overrides": {"max_cpus": 0}})
    assert err(r) == (400, "invalid_request")


def test_admin_override_allows_more_memory_up_to_ceiling(h):
    h.req("PUT", "/admin/jobs/users/u12", ADMIN, json={"overrides": {"max_mem_gb": 48}})
    assert h.create(resources={"mem_gb": 48})["resources"]["mem_gb"] == 48


def test_pause_user(h):
    d = h.draft()
    r = h.req("PUT", "/admin/jobs/users/u12", ADMIN, json={"paused": True}).json()
    assert r["paused"] is True
    assert err(h.submit(d["id"])) == (403, "jobs_paused")
    assert err(h.req("POST", "/jobs", json={"name": "x"})) == (403, "jobs_paused")
    assert h.req("GET", "/jobs/options").json()["paused"] is True
    h.create(BOB)  # others unaffected
    h.req("PUT", "/admin/jobs/users/u12", ADMIN, json={"paused": False})
    assert h.submit(d["id"]).status_code == 200


def test_pause_does_not_cancel_running(h):
    j = h.submitted(entry="hang.py")
    h.tick()
    h.tick(5)
    h.req("PUT", "/admin/jobs/users/u12", ADMIN, json={"paused": True})
    h.tick(5)
    assert h.job(j["id"])["state"] == "running"


def test_options_shape(h):
    o = h.req("GET", "/jobs/options").json()
    assert [i["id"] for i in o["images"]] == ["sci-python", "pytorch-cuda"]
    assert o["limits"] == {"max_active": 2, "max_gpu_jobs": 1, "max_cpus": 8, "max_mem_gb": 32,
                           "max_time_min": 240, "max_input_bytes": 2147483648, "max_output_bytes": 10737418240,
                           "max_files": 1000, "max_drafts": 3, "retention_days": 3,
                           "max_retained_bytes": 30 * GIB}
    assert o["defaults"] == {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60}
    assert o["entry_extensions"] == [".py", ".sh", ".ipynb"]
    assert o["usage"] == {"active": 0, "gpu_active": 0, "drafts": 0}
    assert o["capacity"] == {"cpus_total": 8, "cpus_used": 0, "mem_gb_total": 48, "mem_gb_used": 0,
                             "gpus_total": 1, "gpus_used": 0, "queued": 0, "running": 0}
    assert o["accepting"] is True and o["paused"] is False and o["notice"] is None
    assert o["next_drain"] == "2026-12-28T03:00:00Z"


def test_ceiling_never_oversubscribed(h):
    users = [{"X-Munin-User": f"u{100 + i}", "X-Munin-Email": "x@example.org"} for i in range(6)]
    jobs = [h.submitted(u, entry="hang.py", resources={"cpus": 3, "mem_gb": 20}) for u in users]
    for step in range(6):
        h.tick(5 if step else 0)
        cap = h.broker.capacity()
        assert cap.cpus_used <= 8 and cap.mem_gb_used <= 48 and cap.gpus_used <= 1
    # Two fit (6 CPUs, 40 GiB); the rest wait for capacity.
    held = [j for j in jobs if h.row(j["id"])["slurm_job_id"]]
    assert len(held) == 2
    waiting = [h.row(j["id"])["wait_reason"] for j in jobs if not h.row(j["id"])["slurm_job_id"]]
    assert waiting == ["capacity"] * 4


def test_gpu_ceiling_first_fit(h):
    g1 = h.submitted(ALICE, image="pytorch-cuda", entry="hang.py", resources={"gpus": 1, "cpus": 1})
    g2 = h.submitted(BOB, image="pytorch-cuda", resources={"gpus": 1, "cpus": 1})
    c = h.submitted({"X-Munin-User": "u77"}, resources={"cpus": 1})
    h.tick()
    assert h.row(g1["id"])["slurm_job_id"] and not h.row(g2["id"])["slurm_job_id"]
    assert h.row(c["id"])["slurm_job_id"]  # first fit: the CPU job behind it goes ahead
    assert h.row(g2["id"])["wait_reason"] == "capacity"
