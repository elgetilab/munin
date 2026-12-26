"""Admin API for the weekly chat review (review_routes.py): serves
metrics.json plus decisions and worker steps, takes decisions, behind the
admin check."""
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
            "triage": {"failures": 2, "rows": [
                {"conv": "abcd1234", "turn": 5, "category": "wrong_fact", "judges": ["qwen", "claude"]},
                {"conv": "abcd1234", "turn": 9, "category": "code_error", "judges": ["claude"]},
            ]} if week == "2026-W50" else None}))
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
    assert TestClient(app).get("/api/admin/review/weeks").json() == {"weeks": [], "judges": {}}


D = "/api/admin/review/weeks/2026-W50/decisions"


def test_decision_is_appended_and_the_last_one_wins(client, tmp_path):
    r = client.post(D, json={"finding": "abcd1234:5", "action": "wrong"}, headers={**H, "X-Munin-User": "u1"})
    assert r.status_code == 200 and r.json()["decision"]["by"] == "u1"
    client.post(D, json={"finding": "abcd1234:5", "action": "case"}, headers=H)
    lines = (tmp_path / "2026-W50" / "decisions.jsonl").read_text().splitlines()
    assert len(lines) == 2, "append-only"
    week = client.get("/api/admin/review/weeks/2026-W50", headers=H).json()
    assert week["decisions"]["abcd1234:5"]["action"] == "case"
    assert week["triage"]["rows"][0]["id"] == "abcd1234:5", "ids added on read"
    assert week["actions"] == {}


def test_decision_carries_operator_facts_when_given(client, tmp_path):
    r = client.post(D, json={"finding": "abcd1234:5", "action": "case", "truth": "  clipped at 255  "}, headers=H)
    assert r.status_code == 200 and r.json()["decision"]["truth"] == "clipped at 255"
    r = client.post(D, json={"finding": "abcd1234:5", "action": "case", "truth": "   "}, headers=H)
    assert "truth" not in r.json()["decision"], "blank facts are not recorded"
    assert client.post(D, json={"finding": "abcd1234:5", "action": "case", "truth": "x" * 8001},
                       headers=H).status_code == 422


def test_weeks_count_undecided_and_judges_kept(client):
    client.post(D, json={"finding": "abcd1234:5", "action": "case"}, headers=H)
    client.post(D, json={"finding": "abcd1234:9", "action": "wrong"}, headers=H)
    client.post(D, json={"finding": "abcd1234:9", "action": "known", "reason": "tracked"}, headers=H)
    body = client.get("/api/admin/review/weeks", headers=H).json()
    w50 = body["weeks"][1]
    assert w50["undecided"] == 0 and body["weeks"][0]["undecided"] is None
    # known is neither kept nor wrong; the latest decision counts
    assert body["judges"] == {"qwen": {"kept": 1, "wrong": 0}, "claude": {"kept": 1, "wrong": 0}}


def test_group_decision_writes_every_finding_tagged_with_the_first(client, tmp_path):
    r = client.post(D, json={"findings": ["abcd1234:9", "abcd1234:5", "abcd1234:9"], "action": "case"}, headers=H)
    assert r.status_code == 200
    recs = r.json()["decisions"]
    assert [d["finding"] for d in recs] == ["abcd1234:9", "abcd1234:5"], "deduplicated, order kept"
    assert {d["group"] for d in recs} == {"abcd1234:9"} and r.json()["decision"] == recs[0]
    lines = (tmp_path / "2026-W50" / "decisions.jsonl").read_text().splitlines()
    assert len(lines) == 2
    # a one-finding list is a plain decision, no group tag
    r = client.post(D, json={"findings": ["abcd1234:5"], "action": "fix"}, headers=H)
    assert "group" not in r.json()["decision"]


def test_worker_steps_are_served(client, tmp_path):
    (tmp_path / "2026-W50" / "actions.jsonl").write_text(
        json.dumps({"finding": "abcd1234:5", "step": "drafted", "case_id": "uf-r2026W50_1"}) + "\n"
        + json.dumps({"finding": "abcd1234:5", "step": "promoted", "case_id": "uf-r2026W50_1", "passes": 1}) + "\n"
        + json.dumps({"finding": "abcd1234:5", "step": "noted", "note": {"kind": "unclear"}}) + "\n")
    week = client.get("/api/admin/review/weeks/2026-W50", headers=H).json()
    assert week["actions"]["abcd1234:5"]["step"] == "promoted", "a legacy note never hides the case"
    assert week["notes"]["abcd1234:5"]["note"] == {"kind": "unclear"}
    (tmp_path / "2026-W50" / "notes.jsonl").write_text(
        json.dumps({"finding": "abcd1234:5", "step": "note_failed", "detail": "x"}) + "\n")
    week = client.get("/api/admin/review/weeks/2026-W50", headers=H).json()
    assert week["notes"]["abcd1234:5"]["step"] == "note_failed", "notes.jsonl wins over the legacy line"


@pytest.mark.parametrize("body,code", [
    ({"finding": "abcd1234:6", "action": "case"}, 404),          # not a judged failure
    ({"finding": "abcd1234:5", "action": "deploy"}, 422),        # not an action
    ({"finding": "abcd1234:5", "action": "known"}, 422),         # known needs a reason
    ({"finding": "abcd1234:5", "action": "known", "reason": "  "}, 422),
    ({"action": "case"}, 422),                                    # names no finding
    ({"findings": [], "action": "case"}, 422),
    ({"findings": ["abcd1234:5", "abcd1234:6"], "action": "case"}, 404),  # one unknown: none written
])
def test_bad_decisions(client, tmp_path, body, code):
    assert client.post(D, json=body, headers=H).status_code == code
    assert not (tmp_path / "2026-W50" / "decisions.jsonl").exists()


def test_decisions_are_admin_only(client, tmp_path):
    assert client.post(D, json={"finding": "abcd1234:5", "action": "case"}).status_code == 403
    assert not (tmp_path / "2026-W50" / "decisions.jsonl").exists()
    assert client.post("/api/admin/review/weeks/2026-W49/decisions",
                       json={"finding": "abcd1234:5", "action": "case"}, headers=H).status_code == 404
