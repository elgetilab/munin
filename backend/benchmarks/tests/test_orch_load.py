"""The capacity load script's request builder and summary (no network)."""
from __future__ import annotations

import json
import sys

import pytest

from munin_bench.capacity import orch_load as L


def test_a_request_is_main_loop_shaped():
    msgs = L.first_messages(8000, "t0")
    body = L.build_body("qwen3.8-flash-next", msgs, schema=[{"type": "function"}],
                        max_tokens=4096, budget=8192, effort="medium")
    assert body["stream"] and body["stream_options"] == {"include_usage": True}
    assert body["reasoning_budget_tokens"] == 2048          # at most half of max_tokens
    assert "thinking_token_budget" not in body
    assert body["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "medium"}
    assert body["tool_choice"] == "auto"
    assert 7000 < L._approx(msgs, None) < 9500


def test_prefixes_differ_by_turn():
    assert L.first_messages(8000, "a")[1]["content"] != L.first_messages(8000, "b")[1]["content"]


def test_summary():
    rows = [{"step": "s", "t_first_delta": t, "t_first_line": 0.01, "decode_tok_s": 30.0,
             "error": None, "inband_error": None, "cached_tokens": 100, "prompt_tokens": 1000}
            for t in (1.0, 2.0, 3.0, 10.0)]
    s = L.summarise(rows)["s"]
    assert s["first_delta_p50"] == 2.5 and s["first_delta_p95"] == 10.0
    assert s["decode_tok_s_mean"] == 30.0 and s["cached_share"] == 0.1 and s["errors"] == 0


def test_dry_run_prints_no_text_and_needs_no_key(capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["x", "run", "--dry-run", "--key-file", str(tmp_path / "none")])
    assert L.main() == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["model"] == "qwen3.8-flash-next" and "content" not in json.dumps(shown["messages"])


def test_it_refuses_the_shared_backbone(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["x", "run", "--url", "http://127.0.0.1:8000"])
    with pytest.raises(SystemExit):
        L.main()
