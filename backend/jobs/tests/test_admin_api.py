"""Admin routes, list paging, the wire shapes against models.py, health."""
from __future__ import annotations

from munin_jobs import models

from conftest import ADMIN, ALICE, BOB


def test_health(h):
    assert h.client.get("/health").json() == {"ok": True, "backend": "fake", "version": "0.1.0"}


def test_job_shape_matches_models(h):
    j = h.submitted()
    h.tick()
    models.Job.model_validate(h.job(j["id"]))
    a = h.req("GET", "/admin/jobs", ADMIN).json()
    models.AdminJobList.model_validate(a)
    assert a["jobs"][0]["pool_user"] == "munin-job-001" and a["jobs"][0]["slurm_job_id"] == "f1001"
    assert a["jobs"][0]["user_email"] == "person@example.org"
    models.JobOptions.model_validate(h.req("GET", "/jobs/options").json())
    models.AdminJobsStatus.model_validate(h.req("GET", "/admin/jobs/status", ADMIN).json())
    models.JobUserList.model_validate(h.req("GET", "/admin/jobs/users", ADMIN).json())
    models.JobFileList.model_validate(h.req("GET", f"/jobs/{j['id']}/files").json())
    models.LogChunk.model_validate(h.req("GET", f"/jobs/{j['id']}/log").json())


def test_list_paging_and_filters(h):
    ids = []
    for i in range(3):
        ids.append(h.create(name=f"job {i}")["id"])
        h.clock.advance(1)
    r = h.req("GET", "/jobs?limit=2").json()
    assert [j["id"] for j in r["jobs"]] == [ids[2], ids[1]] and r["next_before"] == ids[1]
    r2 = h.req("GET", f"/jobs?limit=2&before={r['next_before']}").json()
    assert [j["id"] for j in r2["jobs"]] == [ids[0]] and r2["next_before"] is None
    h.upload(ids[0], "fit.py", b"1")
    h.req("PATCH", f"/jobs/{ids[0]}", json={"entry": "fit.py"})
    h.submit(ids[0])
    assert [j["id"] for j in h.req("GET", "/jobs?state=active").json()["jobs"]] == [ids[0]]
    assert len(h.req("GET", "/jobs?state=draft").json()["jobs"]) == 2
    assert h.req("GET", "/jobs?state=ended").json()["jobs"] == []
    assert h.req("GET", "/jobs?state=queued").status_code == 400  # concrete states are admin only
    assert h.req("GET", "/jobs?limit=0").status_code == 400
    assert h.req("GET", "/jobs?limit=201").status_code == 400


def test_patch_draft(h):
    j = h.create(entry="a.py")
    r = h.req("PATCH", f"/jobs/{j['id']}", json={"name": "  renamed  ", "resources": {"cpus": 4},
                                                 "entry": None, "args": ["x"], "notify": False}).json()
    assert (r["name"], r["resources"]["cpus"], r["resources"]["mem_gb"], r["entry"], r["args"], r["notify"]) == \
        ("renamed", 4, 8, None, ["x"], False)
    h.req("PATCH", f"/jobs/{j['id']}", json={"entry": "b.ipynb"})
    h.upload(j["id"], "b.ipynb", b"{}")
    h.submit(j["id"])
    r = h.req("PATCH", f"/jobs/{j['id']}", json={"name": "late"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "wrong_state"


def test_admin_list_filters(h):
    a = h.submitted(ALICE)
    b = h.create(BOB)
    assert {j["id"] for j in h.req("GET", "/admin/jobs", ADMIN).json()["jobs"]} == {a["id"], b["id"]}
    assert [j["id"] for j in h.req("GET", "/admin/jobs?user=u34", ADMIN).json()["jobs"]] == [b["id"]]
    assert [j["id"] for j in h.req("GET", "/admin/jobs?state=queued", ADMIN).json()["jobs"]] == [a["id"]]
    assert h.req("GET", "/admin/jobs?state=bogus", ADMIN).status_code == 400


def test_admin_status(h):
    h.submitted(entry="hang.py", resources={"cpus": 3, "mem_gb": 10})
    h.tick()
    h.tick(5)
    s = h.req("GET", "/admin/jobs/status", ADMIN).json()
    assert s["backend"] == "fake" and s["accepting"] is True
    assert s["capacity"]["cpus_used"] == 3 and s["capacity"]["mem_gb_used"] == 10 and s["capacity"]["running"] == 1
    assert s["pool"]["leased"] == 1 and s["pool"]["free"] == 31 and s["pool"]["quarantined"] == []
    assert s["node"] == {"name": "sleipnir", "state": "MIXED", "cpu_load": None, "cpus_alloc": 3, "cpus_total": 16}
    assert s["next_drain"] == "2026-12-28T03:00:00Z"


def test_admin_settings(h):
    assert h.req("GET", "/admin/jobs/settings", ADMIN).json() == {"accepting": True, "notice": None}
    r = h.req("PUT", "/admin/jobs/settings", ADMIN, json={"notice": "Slow today"}).json()
    assert r == {"accepting": True, "notice": "Slow today"}
    assert h.req("GET", "/jobs/options").json()["notice"] == "Slow today"
    r = h.req("PUT", "/admin/jobs/settings", ADMIN, json={"accepting": False}).json()
    assert r == {"accepting": False, "notice": "Slow today"}
    r = h.req("PUT", "/admin/jobs/settings", ADMIN, json={"accepting": True, "notice": None}).json()
    assert r == {"accepting": True, "notice": None}
    assert h.req("PUT", "/admin/jobs/settings", ADMIN, json={"notice": "x" * 501}).status_code == 400


def test_admin_users(h):
    h.create(ALICE)
    h.req("PUT", "/admin/jobs/users/u99", ADMIN, json={"paused": True})
    r = h.req("GET", "/admin/jobs/users", ADMIN).json()
    assert r["defaults"]["max_active"] == 2
    by = {u["user_key"]: u for u in r["users"]}
    assert set(by) == {"u12", "u99"}
    assert by["u12"]["user_email"] == "person@example.org" and by["u12"]["jobs_30d"] == 1
    assert by["u99"]["paused"] is True and by["u99"]["updated_by"] == "admin@example.org"
    one = h.req("GET", "/admin/jobs/users/u12", ADMIN).json()
    assert one["overrides"] == {"max_active": None, "max_gpu_jobs": None, "max_cpus": None, "max_mem_gb": None,
                                "max_time_min": None}
    assert h.req("GET", "/admin/jobs/users/bad%20key", ADMIN).status_code == 400
