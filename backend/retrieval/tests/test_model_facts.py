"""model_facts: the active profile, the model history and the references
behind /api/system (docs) and the publication-usage summary. Pure file
parsing, so no retrieval runtime is needed."""
import json
import os
import shutil
import sys
from pathlib import Path

try:
    import pytest
except ImportError:  # the production image has no pytest (suite.txt runner)
    print("[SKIP] test_model_facts.py needs pytest fixtures")
    raise SystemExit(0)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
REPO_BACKEND = HERE.parent.parent


@pytest.fixture
def facts(tmp_path, monkeypatch):
    (tmp_path / "models").mkdir()
    for f in (REPO_BACKEND / "config" / "models").glob("*.env"):
        shutil.copy(f, tmp_path / "models" / f.name)
    active = (REPO_BACKEND / "config" / "models" / "sage-a1.5.env").read_text()
    (tmp_path / "active-model.env").write_text(active + "\nACTIVATED_AT=2026-11-21T10:00:00Z\n")
    shutil.copy(REPO_BACKEND / "config" / "model-history.jsonl", tmp_path / "model-history.jsonl")
    for mod in [m for m in sys.modules if m == "model_facts"]:
        del sys.modules[mod]
    monkeypatch.setenv("MUNIN_CONFIG_DIR", str(tmp_path))
    import model_facts
    return model_facts, tmp_path


def test_env_parser_never_executes(tmp_path):
    import model_facts
    p = tmp_path / "x.env"
    p.write_text('# c\nA="quoted value"\nB=plain # trailing\nC=$(touch /tmp/pwned)\nlower=x\n')
    d = model_facts.parse_env_file(str(p))
    assert d == {"A": "quoted value", "B": "plain", "C": "$(touch /tmp/pwned)"}


def test_backbone_from_profile(facts):
    mf, _ = facts
    b = mf.backbone()
    assert b["display"] == "Sage-A1.5" and b["served_name"] == "sage-a1.5"
    assert b["revision"].startswith("12e664cc") and b["vllm_version"] == "0.33.0"
    assert b["vision"] is False and b["context_window"] == 65536
    # A same-slug re-activation (ACTIVATED_AT 11-21) does not move "since".
    assert b["since"] == "2026-11-12T17:46:00Z"
    assert "arXiv:2610.28578" in b["reference"]["apa"]
    assert b["reference"]["bibtex"].startswith("@misc{")


def test_history_periods_and_lookup(facts):
    mf, _ = facts
    h = mf.history()
    assert [r["slug"] for r in h] == ["qwen3.6-35b-a3b", "qwen3.8-27b", "claude-haiku-5-5", "sage-a1.5"]
    assert h[-1]["to"] is None and h[0]["to"] == h[1]["from"]
    assert mf.model_at("2026-09-01T00:00:00Z")["slug"] == "qwen3.8-27b"
    assert mf.model_at("2026-11-01T00:00:00+00:00")["slug"] == "claude-haiku-5-5"
    assert mf.model_at("2026-01-01T00:00:00Z") is None


def test_history_appends_unrecorded_active_profile(facts):
    mf, cfg = facts
    (cfg / "active-model.env").write_text(
        (REPO_BACKEND / "config" / "models" / "gpt-oss-20b.env").read_text()
        + "\nACTIVATED_AT=2026-12-01T00:00:00Z\n")
    h = mf.history()
    assert h[-1]["slug"] == "gpt-oss-20b" and h[-1]["from"] == "2026-12-01T00:00:00Z"
    assert h[-2]["to"] == "2026-12-01T00:00:00Z"


def test_profile_without_citation_keys_has_no_reference(facts):
    mf, cfg = facts
    (cfg / "active-model.env").write_text("MODEL_SLUG=old\nMODEL_NAME=old\nMODEL_DESC=\"Old\"\n")
    assert mf.backbone()["reference"] == {}


def test_system_facts_shape(facts):
    mf, _ = facts
    f = mf.system_facts(served=True, fallback={"active": False, "standby_model": "claude-haiku-5-5"},
                        paper_encoder="bge-large", fallback_model="claude-haiku-5-5")
    assert f["embeddings"]["papers"] == {"model": "BGE-large-en-v1.5", "dims": 1024}
    assert f["fallback"] == {"model": "claude-haiku-5-5", "display": "Claude Haiku 5.5",
                             "active": False, "since": None, "hosted_by": "Anthropic API"}
    assert {"sage-a1.5", "qwen3.8-27b", "claude-haiku-5-5"} <= set(f["catalog"])
    assert f["references"]["vllm"]["doi"] == "10.1145/3600006.3613165"
    assert f["references"]["munin"]["arxiv"] == "2610.23480"
    text = json.dumps(f)
    for secret_ish in ("host.docker.internal", ":8000", "API_KEY", "/opt/munin"):
        assert secret_ish not in text


def test_every_profile_has_citation_keys():
    import model_facts
    for f in (REPO_BACKEND / "config" / "models").glob("*.env"):
        p = model_facts.parse_env_file(str(f))
        ref = model_facts.model_reference(p)
        assert ref.get("title") and ref.get("year") and ref.get("url"), f.name
        assert len(p["MODEL_REVISION"]) == 40, f.name


def test_seed_history_is_valid():
    rows = [json.loads(l) for l in (REPO_BACKEND / "config" / "model-history.jsonl").read_text().splitlines() if l]
    assert [r["at"] for r in rows] == sorted(r["at"] for r in rows)
    profiles = {p.stem for p in (REPO_BACKEND / "config" / "models").glob("*.env")}
    import model_facts
    for r in rows:
        assert r["slug"] in profiles or r["slug"] in model_facts.HOSTED_MODELS, r


# --- what vLLM actually serves (backbone.context_window, serving) ----------

VLLM_UP = {"object": "list", "data": [{"id": "sage-a1.5", "owned_by": "vllm", "max_model_len": 262144}],
           "munin_llm": {"fallback_active": False, "route": "primary"}}
# llm-failover while the standby answers: the primary's id, no max_model_len.
FAILOVER = {"object": "list", "data": [{"id": "sage-a1.5", "owned_by": "munin", "created": 0,
                                        "root": "claude-haiku-5-5"}],
            "munin_llm": {"fallback_active": True, "model": "claude-haiku-5-5"}}


@pytest.fixture
def clean_env(monkeypatch):
    for k in ("VLLM_MAX_MODEL_LEN", "VLLM_SERVE_PROFILE", "VLLM_MAX_NUM_SEQS", "VLLM_MAX_OUTPUT_TOKENS"):
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def test_parse_vllm_models_up_down_failover(facts):
    mf, _ = facts
    assert mf.parse_vllm_models(VLLM_UP, "sage-a1.5") == {"served_model": "sage-a1.5", "max_model_len": 262144}
    assert mf.parse_vllm_models(FAILOVER, "sage-a1.5") == {"served_model": None, "max_model_len": None}
    # Same shape without the fallback flag: still no max_model_len, still not vLLM.
    no_flag = {"data": FAILOVER["data"]}
    assert mf.parse_vllm_models(no_flag, "sage-a1.5")["served_model"] is None
    assert mf.parse_vllm_models({"error": {"message": "no LLM upstream"}}, "sage-a1.5")["served_model"] is None
    assert mf.parse_vllm_models(None, "x") == {"served_model": None, "max_model_len": None}
    other = {"data": [{"id": "other-model", "max_model_len": 65536}]}
    assert mf.parse_vllm_models(other, "sage-a1.5") == {"served_model": "other-model", "max_model_len": 65536}


def test_context_window_precedence(facts):
    mf, _ = facts
    p = {"VLLM_MAX_MODEL_LEN": "65536", "VLLM_MAX_MODEL_LEN_TP2": "262144"}
    assert mf.context_window(131072, p, {"VLLM_MAX_MODEL_LEN": "65536"}) == 131072      # live wins
    assert mf.context_window(None, p, {"VLLM_MAX_MODEL_LEN": "200000"}) == 200000      # then container env
    assert mf.context_window(None, p, {"VLLM_SERVE_PROFILE": "tp2"}) == 262144         # then profile per mode
    assert mf.context_window(None, p, {"VLLM_SERVE_PROFILE": "single"}) == 65536
    assert mf.context_window(None, p, {}) == 65536
    assert mf.context_window(None, {}, {}) is None
    assert mf.context_window(None, {"VLLM_MAX_MODEL_LEN": "junk"}, {"VLLM_MAX_MODEL_LEN": ""}) is None


def test_system_facts_vllm_up(facts, clean_env):
    mf, _ = facts
    clean_env.setenv("VLLM_MAX_MODEL_LEN", "65536")      # a stale container env
    clean_env.setenv("VLLM_SERVE_PROFILE", "tp2")
    clean_env.setenv("VLLM_MAX_NUM_SEQS", "8")
    clean_env.setenv("VLLM_MAX_OUTPUT_TOKENS", "16384")
    f = mf.system_facts(served=True, fallback=None, paper_encoder="bge-large", fallback_model=None,
                        live=mf.parse_vllm_models(VLLM_UP, "sage-a1.5"))
    assert f["backbone"]["context_window"] == 262144
    s = f["serving"]
    assert s["profile"] == "tp2" and s["max_num_seqs"] == 8 and s["max_output_tokens"] == 16384
    assert s["served_model"] == "sage-a1.5" and s["model_mismatch"] is False
    assert s["always_on"] is None and s["service_window"] is None   # no service-hours.env
    # The catalog keeps each profile's own window.
    assert f["catalog"]["sage-a1.5"]["context_window"] == 262144
    assert f["catalog"]["qwen3.8-27b"]["context_window"] == 65536


def test_system_facts_vllm_down_uses_env(facts, clean_env):
    mf, _ = facts
    clean_env.setenv("VLLM_MAX_MODEL_LEN", "131072")
    f = mf.system_facts(served=False, fallback=None, paper_encoder="bge-large", fallback_model=None,
                        live=None)
    assert f["backbone"]["context_window"] == 131072
    s = f["serving"]
    assert s["served_model"] is None and s["model_mismatch"] is False
    assert s["profile"] is None and s["max_num_seqs"] is None and s["max_output_tokens"] is None


def test_system_facts_failover_is_not_vllm(facts, clean_env):
    mf, _ = facts
    clean_env.setenv("VLLM_MAX_MODEL_LEN", "262144")
    f = mf.system_facts(served=False, fallback={"active": True}, paper_encoder="bge-large",
                        fallback_model="claude-haiku-5-5",
                        live=mf.parse_vllm_models(FAILOVER, "sage-a1.5"))
    assert f["serving"]["served_model"] is None and f["serving"]["model_mismatch"] is False
    assert f["backbone"]["context_window"] == 262144


def test_model_mismatch(facts, clean_env):
    mf, _ = facts
    live = mf.parse_vllm_models({"data": [{"id": "qwen4", "max_model_len": 65536}]}, "sage-a1.5")
    f = mf.system_facts(served=False, fallback=None, paper_encoder="bge-large", fallback_model=None,
                        live=live)
    assert f["serving"]["served_model"] == "qwen4" and f["serving"]["model_mismatch"] is True


def test_service_hours(facts):
    mf, cfg = facts
    path = cfg / "service-hours.env"
    assert mf.service_hours() == {"always_on": None, "service_window": None}
    path.write_text("# header\nALWAYS_ON=0\nWINDOW_STOP=02:00\nWINDOW_START=06:00\nTZ=Europe/Berlin\n")
    assert mf.service_hours() == {"always_on": False, "service_window": {
        "stop": "02:00", "start": "06:00", "tz": "Europe/Berlin"}}
    path.write_text("ALWAYS_ON=1\nWINDOW_STOP=02:00\nWINDOW_START=06:00\nTZ=Europe/Berlin\n")
    os.utime(path, (1, 1))     # a fresh mtime, so the cache re-reads
    assert mf.service_hours() == {"always_on": True, "service_window": None}
    path.write_text("ALWAYS_ON=\nWINDOW_STOP=02:00\n")
    os.utime(path, (2, 2))
    assert mf.service_hours() == {"always_on": None, "service_window": None}
    path.write_text("ALWAYS_ON=0\nWINDOW_STOP=2am\nWINDOW_START=06:00\nTZ=\n")
    os.utime(path, (3, 3))
    assert mf.service_hours() == {"always_on": False, "service_window": None}
    path.write_text("ALWAYS_ON=0\nWINDOW_STOP=01:30\nWINDOW_START=07:00\n")
    os.utime(path, (4, 4))
    assert mf.service_hours()["service_window"] == {"stop": "01:30", "start": "07:00", "tz": None}
