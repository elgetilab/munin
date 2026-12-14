"""Admin read API for the weekly chat review (review_routes.py): serves
metrics.json only, behind the admin check."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import review_routes  # noqa: E402

SECRET = "verbatim user text that must never be served"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REVIEW_DIR", str(tmp_path))
    for week, users in (("2026-W49", 8), ("2026-W50", 9)):
        d = tmp_path / week
        (d / "packets").mkdir(parents=True)
        (d / "metrics.json").write_text(json.dumps({
            "week": week, "real": {"users": users, "replies": 100, "tool_fail_rate": 0.1, "tools": {"x": {}}},
            "admin": {}, "regressions": ["x"] if week == "2026-W50" else [], "packets": 1,
            "conversations": [{"conv": "abcd1234", "user": "U1", "stratum": "real",
                               "signals": {"stream_error": 1}, "score": 3}],
            "triage": {"failures": 2, "rows": []} if week == "2026-W50" else None}))
        (d / "packets" / "abcd1234.json").write_text(json.dumps({"turns": [{"text": SECRET}]}))
        (d / "report.md").write_text(SECRET)
    (tmp_path / "pseudonyms.json").write_text(json.dumps({"u10": "U1"}))
    (tmp_path / "not-a-week").mkdir()

    async def admin(request: Request) -> str:
        if request.headers.get("X-Test-Admin") != "yes":
            raise HTTPException(status_code=403, detail={"error": {"message": "Admin role required"}})
        return "admin@x"

    app = FastAPI()
    app.include_router(review_routes.router, dependencies=[Depends(admin)])
    return TestClient(app)


H = {"X-Test-Admin": "yes"}


def test_weeks_lists_trend_fields_oldest_first(client):
    r = client.get("/api/admin/review/weeks", headers=H)
    assert r.status_code == 200
    weeks = r.json()["weeks"]
    assert [w["week"] for w in weeks] == ["2026-W49", "2026-W50"]
    assert weeks[1]["real"]["users"] == 9 and weeks[1]["regressions"] == ["x"]
    assert "tools" not in weeks[1]["real"], "the list carries the trend fields only"
    assert (weeks[0]["failures"], weeks[1]["failures"]) == (None, 2), "None: a week that was not judged"


def test_one_week_is_its_metrics(client):
    r = client.get("/api/admin/review/weeks/2026-W50", headers=H)
    assert r.status_code == 200
    assert r.json()["conversations"][0]["conv"] == "abcd1234"


@pytest.mark.parametrize("path", ["/api/admin/review/weeks", "/api/admin/review/weeks/2026-W50"])
def test_admin_only(client, path):
    assert client.get(path).status_code == 403


def test_bad_and_missing_weeks(client):
    assert client.get("/api/admin/review/weeks/..%2F..%2Fetc", headers=H).status_code in (400, 404)
    assert client.get("/api/admin/review/weeks/2026-50", headers=H).status_code == 400
    assert client.get("/api/admin/review/weeks/2026-W01", headers=H).status_code == 404


def test_no_route_serves_packets_reports_or_pseudonyms(client):
    for path in ("/api/admin/review/weeks", "/api/admin/review/weeks/2026-W50"):
        body = client.get(path, headers=H).text
        assert SECRET not in body and "u10" not in body


def test_no_review_dir_is_an_empty_list(tmp_path, monkeypatch):
    monkeypatch.setenv("REVIEW_DIR", str(tmp_path / "absent"))

    async def admin(request: Request) -> str:
        return "a"
    app = FastAPI()
    app.include_router(review_routes.router, dependencies=[Depends(admin)])
    assert TestClient(app).get("/api/admin/review/weeks").json() == {"weeks": []}
