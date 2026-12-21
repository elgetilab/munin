"""User A cannot reach user B's job through any broker route: every one
answers 404 job_not_found (never 403), and nothing about the job changes."""
from __future__ import annotations

import pytest

from conftest import ALICE, BOB

# Every /jobs route that takes a job id, with the method and an example tail.
JOB_ROUTES = [
    ("GET", "/jobs/{id}", None),
    ("PATCH", "/jobs/{id}", {"json": {"name": "stolen"}}),
    ("DELETE", "/jobs/{id}", None),
    ("PUT", "/jobs/{id}/files/in/fit.py", {"content": b"evil"}),
    ("DELETE", "/jobs/{id}/files/in/fit.py", None),
    ("GET", "/jobs/{id}/files", None),
    ("GET", "/jobs/{id}/files/in/fit.py", None),
    ("GET", "/jobs/{id}/zip", None),
    ("POST", "/jobs/{id}/submit", None),
    ("GET", "/jobs/{id}/log", None),
    ("POST", "/jobs/{id}/cancel", None),
    ("POST", "/jobs/{id}/rerun", None),
]


ROUTE_OF = {
    ("PUT", "/jobs/{id}/files/in/fit.py"): "/jobs/{id}/files/in/{path:path}",
    ("DELETE", "/jobs/{id}/files/in/fit.py"): "/jobs/{id}/files/in/{path:path}",
    ("GET", "/jobs/{id}/files/in/fit.py"): "/jobs/{id}/files/{path:path}",
}


def test_route_table_is_complete(h):
    """Fails when a new job route is added without a line above."""
    covered = {(m, ROUTE_OF.get((m, p), p)) for m, p, _ in JOB_ROUTES}
    for route in h.app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/jobs/{job_id}"):
            continue
        for m in route.methods:
            if m == "HEAD":
                continue
            assert (m, path.replace("{job_id}", "{id}")) in covered, (m, path)


@pytest.mark.parametrize("state", ["draft", "queued", "running", "done"])
@pytest.mark.parametrize("method,path,kw", JOB_ROUTES)
def test_other_user_gets_404(h, state, method, path, kw):
    if state == "draft":
        j = h.draft(ALICE)
    else:
        j = h.submitted(ALICE, entry="hang.py" if state == "running" else "fit.py")
        if state in ("running", "done"):
            h.tick()
            h.tick(5)
        if state == "done":
            h.slurm.jobs["f1001"].kind = "done"
            h.slurm.jobs["f1001"].run_s = 1
            h.tick(5)
    before = h.row(j["id"])
    assert before["state"] == state
    r = h.req(method, path.format(id=j["id"]), BOB, **(kw or {}))
    assert r.status_code == 404, (method, path, r.text)
    assert r.json()["error"]["code"] == "job_not_found"
    after = h.row(j["id"])
    assert after == before
    assert h.store.query("SELECT COUNT(*) AS n FROM jobs WHERE user_key='u34'")[0]["n"] == 0
    assert h.slurm.cancels == []


def test_list_only_shows_own_jobs(h):
    a = h.create(ALICE)
    b = h.create(BOB)
    assert [j["id"] for j in h.req("GET", "/jobs", ALICE).json()["jobs"]] == [a["id"]]
    assert [j["id"] for j in h.req("GET", "/jobs", BOB).json()["jobs"]] == [b["id"]]
    # Paging with another user's id as the cursor shows nothing of theirs.
    r = h.req("GET", f"/jobs?before={a['id']}", BOB)
    unknown = h.req("GET", "/jobs?before=j000000000000", BOB)
    assert (r.status_code, r.json()) == (unknown.status_code, unknown.json()) == (400, unknown.json())


def test_user_job_has_no_admin_fields(h):
    j = h.submitted()
    h.tick()
    body = h.job(j["id"])
    for k in ("user_key", "user_email", "pool_user", "slurm_job_id", "cancelled_by_admin"):
        assert k not in body


@pytest.mark.parametrize("method,path,kw", JOB_ROUTES + [("GET", "/jobs", None), ("POST", "/jobs", {"json": {"name": "x"}}),
                                                         ("GET", "/jobs/options", None)])
def test_no_user_key_is_401(h, method, path, kw):
    j = h.draft(ALICE)
    for headers in ({}, {"X-Munin-User": ""}, {"X-Munin-User": "u1 u2"}, {"X-Munin-User": "u1\tx"}):
        r = h.client.request(method, path.format(id=j["id"]), headers=headers, **(kw or {}))
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized", (method, path, headers)


def test_malformed_job_ids_are_404(h):
    for jid in ("j123", "J3f9a0c1b2d4e", "j3f9a0c1b2d4e0", "j3f9a0c1b2d4g", "%2e%2e"):
        r = h.req("GET", f"/jobs/{jid}")
        assert r.status_code == 404 and r.json()["error"]["code"] == "job_not_found"
