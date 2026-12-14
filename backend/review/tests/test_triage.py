"""Stage 2 (triage) and calibration, against a stub vLLM and a fake Claude
client. No model is called."""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from munin_review import calibrate, report, triage  # noqa: E402


def finding(turn, category="wrong_fact", severity="medium", confidence=0.9, complaint=None, justified="no_complaint"):
    return {"turn": turn, "category": category, "severity": severity, "confidence": confidence,
            "complaint_turn": complaint, "justified": justified, "summary": "s", "expected": "e",
            "evidence_turns": [turn]}


def packet(conv, signals=(), stratum="real"):
    return {"conv": conv + "-0000-0000", "stratum": stratum, "user": "U1", "title": f"title-{conv}", "reported": None,
            "signals": [{"turn": 1, "kind": k} for k in signals],
            "turns": [{"i": 0, "role": "user", "at": "2026-12-09T10:00:00Z", "text": "q"},
                      {"i": 1, "role": "assistant", "at": "2026-12-09T10:00:05Z", "text": "a"},
                      {"i": 2, "role": "user", "at": "2026-12-09T10:01:00Z", "text": "wrong"}]}


class StubVLLM:
    """Answers /v1/models and /v1/chat/completions with a canned verdict per
    conversation (looked up by the title-free JSON the judge receives)."""

    def __init__(self, verdicts: dict):
        self.verdicts = verdicts
        self.requests = []
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self._send({"data": [{"id": "qwen4-35b-a3b"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.requests.append(body)
                text = body["messages"][1]["content"]
                verdict = next((v for k, v in stub.verdicts.items() if k in text), None)
                if verdict == "500":
                    self.send_response(500)
                    self.end_headers()
                    return
                v = verdict or {"conversation_ok": True, "findings": []}
                self._send({"choices": [{"message": {"content": json.dumps(v)}}]})

            def _send(self, obj):
                data = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


class FakeClaude:
    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(
            stop_reason="end_turn", stop_details=None, model=kw["model"],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=200),
            content=[SimpleNamespace(type="text", text=json.dumps(self.verdict))])


@pytest.fixture
def vllm():
    stubs = []

    def make(verdicts):
        s = StubVLLM(verdicts)
        stubs.append(s)
        return s
    yield make
    for s in stubs:
        s.close()


def test_qwen_request_matches_production_settings(vllm):
    v = vllm({"aaaa": {"conversation_ok": False, "findings": [finding(1)]}})
    res = triage.qwen_judge(triage.packet_for_judge(packet("aaaa")), v.url, "qwen4-35b-a3b")
    assert res["findings"][0]["turn"] == 1
    body = v.requests[0]
    assert body["chat_template_kwargs"] == {"enable_thinking": True}
    assert body["response_format"]["json_schema"]["schema"] == triage.SCHEMA
    assert "Never quote the user" in body["messages"][0]["content"]


def test_second_opinion_rules():
    import random
    rng = random.Random(0)
    ok = {"conversation_ok": True, "findings": []}
    assert triage.needs_second_opinion(packet("a"), None, rng) == "qwen_failed"
    assert triage.needs_second_opinion(packet("a"), {"conversation_ok": False, "findings": [finding(1, confidence=0.5)]}, rng) == "low_confidence"
    assert triage.needs_second_opinion(packet("a"), {"conversation_ok": False, "findings": [finding(1, severity="high")]}, rng) == "high_severity"
    assert triage.needs_second_opinion(packet("a", ["stream_error"]), ok, rng) == "ok_despite_stream_error"
    rng = random.Random(1)
    picks = sum(triage.needs_second_opinion(packet("a"), ok, rng) == "sample" for _ in range(2000))
    assert 150 < picks < 250, "about 10% sampled"


def test_judge_week_runs_claude_where_needed_and_skips_admin(vllm, monkeypatch):
    v = vllm({"aaaa": {"conversation_ok": False, "findings": [finding(1, severity="high", complaint=2, justified="yes")]},
              "bbbb": {"conversation_ok": False, "findings": [finding(1, confidence=0.95)]},
              "cccc": "500"})
    claude = FakeClaude({"conversation_ok": False, "findings": [finding(1, category="claimed_action", severity="high")]})
    monkeypatch.setattr(triage, "claude_client", lambda: claude)
    packets = [packet("aaaa"), packet("bbbb"), packet("cccc"), packet("dddd", stratum="admin")]
    res = triage.judge_week(packets, "2026-W50", base_url=v.url,
                             prior={"wrong_fact": {"status": "KNOWN", "ref": "2026-W49 aaaa0000:3"}})
    s = res["summary"]
    assert s["packets"] == 3 and s["qwen_judged"] == 2 and s["qwen_errors"] == 1
    assert s["claude_judged"] == 2, "aaaa (high severity) and cccc (qwen failed); bbbb only by sample chance"
    assert len(claude.calls) == 2
    call = claude.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["fallbacks"] == "default"
    assert call["output_config"]["format"]["schema"] == triage.SCHEMA and call["output_config"]["effort"] == "high"
    assert s["claude_cost_usd"] == round(2 * (1000 * 4 + 200 * 20) / 1e6, 2)
    a = [f for f in res["findings"] if f["conv"].startswith("aaaa")]
    assert {f["judge"] for f in a} == {"qwen", "claude"} and all(f["agreed"] for f in a)
    q = next(f for f in a if f["judge"] == "qwen")
    assert (q["status"], q["status_ref"]) == ("KNOWN", "2026-W49 aaaa0000:3")
    assert next(f for f in a if f["judge"] == "claude")["status"] == "NEW"
    assert not any(f["conv"].startswith("dddd") for f in res["findings"]), "admin is not judged"


def test_no_vllm_skips_and_no_key_means_qwen_only(vllm, monkeypatch):
    res = triage.judge_week([packet("aaaa")], "2026-W50", base_url="http://127.0.0.1:9")
    assert res["summary"]["skipped"] == "vLLM not reachable" and res["findings"] == []
    monkeypatch.delenv("REVIEW_ANTHROPIC_API_KEY", raising=False)
    v = vllm({})
    res = triage.judge_week([packet("aaaa")], "2026-W50", base_url=v.url)
    assert res["summary"]["claude_available"] is False and res["summary"]["qwen_judged"] == 1


def test_a_failing_claude_never_fails_the_week(vllm, monkeypatch):
    v = vllm({"aaaa": {"conversation_ok": False, "findings": [finding(1, severity="high")]}})

    class Boom(FakeClaude):
        def create(self, **kw):
            raise RuntimeError("API down")
    monkeypatch.setattr(triage, "claude_client", lambda: Boom({}))
    res = triage.judge_week([packet("aaaa")], "2026-W50", base_url=v.url)
    assert res["summary"]["claude_errors"] == 1 and len(res["findings"]) == 1


def test_long_conversations_are_judged_in_overlapping_pieces():
    p = packet("aaaa", ["stream_error"])
    p["turns"] = [{"i": i, "role": "user" if i % 2 == 0 else "assistant", "at": "x", "text": "y" * 100}
                  for i in range(60)]
    p["signals"] = [{"turn": 41, "kind": "stream_error"}, {"turn": 5, "kind": "cjk_leak"}]
    pieces = [json.loads(t) for t in triage.packet_pieces(p)]
    assert len(pieces) == 4
    covered = set()
    for k, piece in enumerate(pieces):
        ids = [t["i"] for t in piece["turns"]]
        assert ids[0] == 0, "every piece opens with the first user turn"
        covered.update(ids)
        assert all(s["turn"] in ids for s in piece["signals"]), "only the piece's own signals"
        assert f"Part {k + 1}" in piece["note"]
    assert covered == set(range(60))
    short = packet("bbbb")
    assert len(triage.packet_pieces(short)) == 1 and "note" not in json.loads(triage.packet_pieces(short)[0])


def test_a_huge_piece_is_trimmed_to_its_signals():
    p = packet("aaaa")
    p["turns"] = [{"i": i, "role": "assistant", "at": "x", "text": "y" * 9000} for i in range(20)]
    p["signals"] = [{"turn": 12, "kind": "stream_error"}]
    shown = json.loads(triage.packet_pieces(p)[0])
    assert [t["i"] for t in shown["turns"]] == [0, 9, 10, 11, 12, 13, 14]


def test_pieces_merge_by_turn_keeping_the_most_confident():
    merged = triage.merge_pieces([
        {"conversation_ok": False, "findings": [finding(17, confidence=0.6), finding(5)]},
        {"conversation_ok": False, "findings": [finding(17, category="claimed_action", confidence=0.9)]},
        {"conversation_ok": True, "findings": []},
    ])
    assert [f["turn"] for f in merged["findings"]] == [5, 17]
    assert merged["findings"][1]["category"] == "claimed_action" and merged["conversation_ok"] is False


def test_stage_one_flags_claims_the_live_audit_would_have_caught():
    from munin_review import signals
    assert signals.claims("Done. The draft is now at version 4 in the side panel.", []) == ["claimed_update"]
    assert signals.claims("Done. The draft is now at version 4 in the side panel.",
                          [{"name": "update_artifact"}]) == []


def test_env_file_fills_unset_settings_only(tmp_path, monkeypatch):
    f = tmp_path / "env"
    f.write_text("# c\nREVIEW_X='a b'\nexport REVIEW_Y=\"2\"\nREVIEW_Z=3\n")
    monkeypatch.setenv("REVIEW_Z", "keep")
    for k in ("REVIEW_X", "REVIEW_Y"):
        monkeypatch.delenv(k, raising=False)
    triage.load_env_file(str(f))
    import os
    assert (os.environ["REVIEW_X"], os.environ["REVIEW_Y"], os.environ["REVIEW_Z"]) == ("a b", "2", "keep")
    triage.load_env_file(str(tmp_path / "missing"))  # unreadable: no error


# -- merging and calibration ------------------------------------------------------------------------

def _f(conv, turn, judge, **kw):
    return {"conv": conv, "user": "U1", "judge": judge, "second_judge": True, "status": "NEW",
            **finding(turn, **kw)}


def test_failures_merge_both_judges_per_turn():
    rows = report.failures([_f("a", 5, "qwen"), _f("a", 6, "claude", severity="high"), _f("b", 1, "qwen")])
    assert len(rows) == 2
    a = next(r for r in rows if r["conv"] == "a")
    assert sorted(a["judges"]) == ["claude", "qwen"] and a["agreed"] is True and a["severity"] == "high"
    b = next(r for r in rows if r["conv"] == "b")
    assert b["agreed"] is False, "Claude looked and found nothing there"
    s = report.triage_summary({"packets": 2, "claude_judged": 2}, [_f("a", 5, "qwen"), _f("a", 6, "claude")])
    assert s["failures"] == 1 and s["judge_agreement"] == 1.0


def test_calibration_scores_recall_precision_and_claims():
    gold = {"complaints": [{"conv": "a", "turn": 4, "justified": "yes"}, {"conv": "b", "turn": 9, "justified": "yes"},
                           {"conv": "c", "turn": 2, "justified": "no"}],
            "claims": [{"conv": "a", "turn": 3}, {"conv": "d", "turn": 7}]}
    found = [
        {"conv": "a", "turn": 3, "category": "claimed_action", "complaint_turn": 4, "justified": "yes"},
        {"conv": "x", "turn": 1, "category": "wrong_fact", "complaint_turn": 2, "justified": "yes"},  # not in gold
    ]
    m = calibrate.score(found, gold, {"a", "b", "x"})
    assert m["complaint_recall"] == 0.5 and m["missed"] == ["b:9"]
    assert m["justified_precision"] == 0.5
    assert m["claim_recall"] == 0.5 and m["claims_missed"] == ["d:7"]
    assert calibrate.gates(m) == {"complaint_recall": False, "justified_precision": False, "claim_recall": False}
    # a failed turn one to three turns before the complaint also matches
    assert calibrate.score([{"conv": "b", "turn": 7, "category": "x", "complaint_turn": None,
                             "justified": "no_complaint"}], gold, {"b"})["complaint_recall"] == 0.5
