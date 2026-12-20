"""User-failure track: schema, mechanical checks, judge parsing, compare.

Synthetic cases only: the real cases are private user text outside git.
"""
import json
from types import SimpleNamespace

import pytest

from munin_bench.userfail import checks as ck
from munin_bench.userfail.cases import CaseError, load_cases, parse_case
from munin_bench.userfail.judge import build_prompt, cost_usd, parse_verdict, request_params
from munin_bench.userfail.run import compare, mcnemar_p, noise_model, run_level, run_totals


def _case(**over):
    base = {"id": "uf-t1", "category": "wrong_fact", "tier": "rubric", "egress": "off",
            "turns": [{"text": "What is the g-factor of a free electron?"}],
            "checks": [{"type": "nonempty"}, {"type": "no_error_marker"}],
            "rubric": ["States g is about 2.0023"], "truth": "g_e = 2.00231930436",
            "source": {"conv": "x"}}
    base.update(over)
    return base


def _rec(*answers, tools=(), artifacts=(), error=None):
    return {"turns": [{"answer": a, "tools": list(tools), "error": None, "seconds": 5} for a in answers],
            "artifacts": list(artifacts), "error": error}


def test_parse_ok_and_errors():
    c = parse_case(_case())
    assert c.tier == "rubric" and c.turns[0].text.startswith("What")
    with pytest.raises(CaseError):
        parse_case(_case(category="nope"))
    with pytest.raises(CaseError):
        parse_case(_case(tier="rubric", rubric=[]))
    with pytest.raises(CaseError):
        parse_case(_case(checks=[{"type": "contains"}]))           # missing pattern
    with pytest.raises(CaseError):
        parse_case(_case(turns=[{"text": "x", "attachments": ["/etc/passwd"]}]))
    with pytest.raises(CaseError):
        parse_case(_case(turns=[{"text": "x"}] * 5))


def test_load_cases_checks_attachments(tmp_path):
    (tmp_path / "cases").mkdir()
    (tmp_path / "cases" / "uf-t1.json").write_text(json.dumps(
        _case(turns=[{"text": "see file", "attachments": ["files/uf-t1/a.csv"]}])))
    with pytest.raises(CaseError):
        load_cases(tmp_path)
    (tmp_path / "files" / "uf-t1").mkdir(parents=True)
    (tmp_path / "files" / "uf-t1" / "a.csv").write_text("x,y\n")
    assert [c.id for c in load_cases(tmp_path)] == ["uf-t1"]


def test_error_markers_and_phantoms():
    res = ck.run_checks([{"type": "no_error_marker"}],
                        _rec("ok", "_(stream interrupted: vLLM returned 400)_"))
    assert not res[0]["pass"] and "turn 2" in res[0]["detail"]
    assert not ck.run_checks([{"type": "no_error_marker"}], _rec("ok", ""))[0]["pass"]
    phantom = _rec("see /api/artifacts/c1/deadbeef12345678/view")
    assert not ck.run_checks([{"type": "no_phantom_artifact"}], phantom)[0]["pass"]
    real = _rec("see /api/artifacts/c1/deadbeef12345678/view",
                artifacts=[{"id": "deadbeef12345678", "filename": "a.pdf"}])
    out = ck.run_checks([{"type": "no_phantom_artifact"}, {"type": "artifact", "ext": ".PDF"}], real)
    assert all(x["pass"] for x in out)


def test_text_checks():
    r = _rec("Die Antwort ist nicht trivial und das ist auch gut so.", tools=["paper_search"])
    out = {x["type"]: x["pass"] for x in ck.run_checks([
        {"type": "language", "lang": "de"}, {"type": "tool_used", "name": "paper_search"},
        {"type": "tool_not_used", "name": "web_search"}, {"type": "contains", "pattern": "antwort"},
        {"type": "not_contains", "pattern": "falsch"}, {"type": "max_words", "n": 5}], r)}
    assert out == {"language": True, "tool_used": True, "tool_not_used": True,
                   "contains": True, "not_contains": True, "max_words": False}
    assert not ck.run_checks([{"type": "no_clarification"}], _rec("Which format do you want?"))[0]["pass"]
    assert not ck.run_checks([{"type": "no_clarification"}],
                             _rec("ok", tools=["ask_clarification"]))[0]["pass"]


def test_dois_resolve_uses_lookup(monkeypatch):
    monkeypatch.setattr(ck, "doi_exists", lambda d: d != "10.9999/fake.1")
    good = _rec("See 10.1145/3600006.3613165.")
    bad = _rec("See 10.1145/3600006.3613165 and 10.9999/fake.1")
    assert ck.run_checks([{"type": "dois_resolve"}], good)[0]["pass"]
    assert not ck.run_checks([{"type": "dois_resolve"}], bad)[0]["pass"]


def test_judge_prompt_and_parse():
    c = parse_case(_case(rubric=["a", "b"]))
    p = build_prompt(c, _rec("g is 2.0023", tools=["paper_search"]))
    assert "<rubric>\n1. a\n2. b" in p and "g_e = 2.00231930436" in p and "paper_search" in p
    params = request_params(c, _rec("x"))
    assert params["model"] == "claude-opus-5-5" and params["thinking"] == {"type": "adaptive"}
    assert params["output_config"]["format"]["type"] == "json_schema"
    msg = SimpleNamespace(stop_reason="end_turn",
                          usage=SimpleNamespace(input_tokens=1000, output_tokens=500,
                                                cache_read_input_tokens=0),
                          content=[SimpleNamespace(type="text", text=json.dumps(
                              {"criteria": [{"index": 1, "pass": True, "reason": "ok"}],
                               "summary": "s"}))])
    v = parse_verdict(msg, 2)
    assert v["pass"] is False and v["criteria"][1]["reason"] == "not graded"
    refused = SimpleNamespace(stop_reason="refusal", usage=msg.usage, content=[])
    assert parse_verdict(refused, 1)["pass"] is None
    assert cost_usd({"input": 1_000_000, "output": 0}, batch=False) == 4.0
    assert cost_usd({"input": 0, "output": 1_000_000}) == 10.0


def test_compare_paired():
    def sc(tag, passes):
        return {"tag": tag, "harness": {"git_sha": tag}, "model": {"served_name": "m"},
                "cases": [{"id": f"uf-{i}", "tier": "rubric" if i % 2 else "mechanical", "pass": p}
                          for i, p in enumerate(passes)]}
    res = compare(sc("a", [0, 0, 1, 1, 0]), sc("b", [1, 1, 1, 0, 0]))
    assert res["all"]["fixed"] == ["uf-0", "uf-1"] and res["all"]["regressed"] == ["uf-3"]
    assert "harness" in res["changed"] and "model" not in res["changed"]
    assert mcnemar_p(0, 0) == 1.0 and mcnemar_p(10, 0) < 0.01


def test_infra_errors_are_retried_not_scored():
    from munin_bench.userfail.run import infra_error
    assert infra_error({"error": "RemoteProtocolError: Server disconnected without sending a response."})
    assert infra_error({"error": "ReadError: [Errno 104] Connection reset by peer"})
    assert not infra_error({"error": "RuntimeError: no conversation id"})
    assert not infra_error({"error": None})


def test_extract_dois_keeps_parentheses_and_drops_markup():
    text = ("J Mol Biol 10.1016/0022-2836(91)90127-X. See (https://doi.org/10.1103/PhysRevB.101.161109) "
            "and `10.1002/prot.10140` plus {10.1021/acs.nanolett.2c02500}, also **10.1038/nature12373**, "
            "and a footnote [^10.1016/j.molcel.2008.08.028^], "
            "https://www.biorxiv.org/content/10.1101/2020.01.01.123456v2.full and 10.1016/j.bpj.2019.01.001?via=ihub.")
    assert ck.extract_dois(text) == ["10.1002/prot.10140", "10.1016/0022-2836(91)90127-X", "10.1016/j.bpj.2019.01.001",
                                     "10.1016/j.molcel.2008.08.028", "10.1021/acs.nanolett.2c02500",
                                     "10.1038/nature12373", "10.1101/2020.01.01.123456",
                                     "10.1103/PhysRevB.101.161109"]


def test_compare_replicates_and_criteria():
    def sc(tag, rows):
        return {"tag": tag, "harness": {"git_sha": "x"}, "model": {"served_name": "m"},
                "cases": [{"id": i, "tier": "rubric", "pass": all(c), "criteria": c} for i, c in rows]}
    a = [sc("a1", [("uf-1", [False, True]), ("uf-2", [True, True])]),
         sc("a2", [("uf-1", [False, False]), ("uf-2", [True, True])])]
    b = [sc("b1", [("uf-1", [True, True]), ("uf-2", [True, False])]),
         sc("b2", [("uf-1", [False, True]), ("uf-2", [True, True])])]
    res = compare(a, b)
    assert res["replicates"] == [2, 2]
    assert res["all"]["fixed"] == ["uf-1"] and res["all"]["regressed"] == ["uf-2"]
    assert res["criteria"]["up"] == 2 and res["criteria"]["down"] == 1


def test_grounding_checks():
    rec = {"prompts": ["What is 10.1000/user.1 about?"],
           "turns": [{"answer": "Found [x](https://doi.org/10.1000/tool.1) and 10.1000/user.1 and 10.1000/mem.9.",
                      "tool_results": [{"name": "search", "result": '{"doi": "10.1000/TOOL.1"}'}]}]}
    ok, detail = ck._REGISTRY["dois_grounded"]({}, rec)
    assert not ok and "10.1000/mem.9" in detail and "tool.1" not in detail
    assert ck._REGISTRY["min_dois"]({"n": 3}, rec)[0] and not ck._REGISTRY["min_dois"]({"n": 4}, rec)[0]


def test_citations_clean_uses_citecheck(monkeypatch):
    cc = ck._citecheck()

    async def fake_lookup(doi, client):
        return ("missing", None) if doi == "10.1000/bad" else ("unknown", None)
    monkeypatch.setattr(cc, "lookup", fake_lookup)
    good = {"turns": [{"answer": "See 10.1000/ok."}]}
    bad = {"turns": [{"answer": "See 10.1000/bad."}]}
    marked = {"turns": [{"answer": "x **[unverified: y]**"}]}
    assert ck._REGISTRY["citations_clean"]({}, good)[0]
    assert not ck._REGISTRY["citations_clean"]({}, bad)[0]
    assert not ck._REGISTRY["citations_clean"]({}, marked)[0]


def _run(tag, mech, rub):
    """A scorecard with `mech` mechanical and `rub` rubric passes out of 10 each."""
    cases = [{"id": f"m{i}", "tier": "mechanical", "pass": i < mech, "criteria": []} for i in range(10)]
    cases += [{"id": f"r{i}", "tier": "rubric", "pass": i < rub, "criteria": [i < rub, True]}
              for i in range(10)]
    return {"tag": tag, "cases": cases}


def test_run_totals():
    t = run_totals(_run("x", 3, 4))
    assert t == {"pass": 7, "mechanical": 3, "rubric": 4, "criteria": 14}


def test_noise_model_separates_batch_from_replicate_noise():
    # Two same-code groups: replicates agree within a group, the groups sit 4 rubric passes apart.
    sets = [[[_run("a1", 5, 2), _run("a2", 5, 2), _run("a3", 5, 2)],
             [_run("b1", 5, 6), _run("b2", 5, 6), _run("b3", 5, 6)]]]
    n = noise_model(sets)
    assert n["mechanical"] == {"within": 0.0, "between": 0.0, "df_within": 4, "df_between": 1}
    assert n["rubric"]["within"] == 0.0 and n["rubric"]["between"] == 8.0


def test_run_level_uses_the_batch_term():
    a = [_run("a", 5, 2)] * 3
    b = [_run("b", 5, 6)] * 3
    own = run_level(a, b, None)
    assert own["rubric"]["diff"] == 4.0 and own["rubric"]["verdict"] == "b better"  # no spread at all
    noise = {m: {"within": 0.0, "between": 8.0} for m in ("pass", "mechanical", "rubric", "criteria")}
    ref = run_level(a, b, noise)
    assert ref["rubric"]["se"] == 4.0 and ref["rubric"]["verdict"] == "within noise"
    assert ref["a_runs"][0]["rubric"] == 2


def test_judge_sees_the_users_images_scaled_and_labelled(tmp_path):
    from PIL import Image
    import base64, io
    from munin_bench.userfail import judge
    d = tmp_path / "files" / "uf-t1"
    d.mkdir(parents=True)
    Image.new("RGB", (4000, 3000), "white").save(d / "page1.jpg")
    (d / "notes.txt").write_text("x")
    (d / "missing.png").write_bytes(b"not an image")
    c = parse_case(_case(rubric=["a"], turns=[
        {"text": "read these", "attachments": ["files/uf-t1/page1.jpg", "files/uf-t1/notes.txt",
                                                "files/uf-t1/missing.png"]}]), store=tmp_path)
    content = request_params(c, _rec("x"), store=tmp_path)["messages"][0]["content"]
    kinds = [b["type"] for b in content]
    assert kinds == ["text", "image", "text", "text"], "label, image, unreadable note, prompt"
    assert content[0]["text"] == "<user_attachment turn=1 file=page1.jpg>"
    img = Image.open(io.BytesIO(base64.b64decode(content[1]["source"]["data"])))
    assert max(img.size) == judge.JUDGE_IMAGE_EDGE and content[1]["source"]["media_type"] == "image/jpeg"
    assert "missing.png> (not available to the grader)" in content[2]["text"]
    assert "<rubric>" in content[3]["text"]
    assert "How Munin looked at them" in judge.SYSTEM


def test_judge_without_images_sends_plain_text(tmp_path):
    c = parse_case(_case(rubric=["a"]))
    assert isinstance(request_params(c, _rec("x"), store=tmp_path)["messages"][0]["content"], str)


def test_judge_sees_each_runs_outcome_and_tail():
    from munin_bench.userfail import judge
    fail = {"stdout": "", "stderr": "Traceback ...\nFileNotFoundError: data.txt", "error": "FileNotFoundError: data.txt",
            "artifacts": [], "timed_out": False}
    ok = {"stdout": "fit 1 done\n" + "x" * 5000 + "\nall fits done", "stderr": "", "error": None,
          "artifacts": [{"filename": "fit_A.pdf"}, {"filename": "fit_B.pdf"}], "timed_out": False}
    slow = {"stdout": "", "stderr": "", "error": None, "artifacts": [], "timed_out": True}
    rec = {"turns": [{"answer": "Getestet, läuft durch.", "tools": ["run_python"] * 3 + ["paper_search"],
                      "tool_results": [{"name": "run_python", "result": json.dumps(fail)},
                                       {"name": "run_python", "result": json.dumps(slow)},
                                       {"name": "run_python", "result": json.dumps(ok)},
                                       {"name": "paper_search", "result": json.dumps({"results": []})}]}],
           "artifacts": [{"filename": "fit_A.pdf", "turn": 1}], "error": None}
    p = build_prompt(parse_case(_case()), rec)
    report = p.split("<munin_tool_results>")[1].split("</munin_tool_results>")[0]
    assert "- run_python: error" in report and "FileNotFoundError: data.txt" in report
    assert "- run_python: timed out" in report
    assert "- run_python: ok (files: fit_A.pdf, fit_B.pdf; output ends: " in report and "all fits done" in report
    assert "- paper_search: ok\n" in report and "results" not in report      # no tail for non-code tools
    assert "files created in turn 1: fit_A.pdf" in report
    assert max(len(line) for line in report.splitlines()) < judge.RUN_TAIL_CHARS + 120
    assert "against this run's tool results" in judge.SYSTEM


def test_tool_outcome_shapes():
    from munin_bench.userfail.judge import tool_outcome
    assert tool_outcome(json.dumps({"ran": False, "verify_level": "failed", "errors": []})) == "error"   # compute
    assert tool_outcome(json.dumps({"ran": True, "verify_level": "executed"})) == "ok"
    assert tool_outcome(json.dumps(json.dumps({"error": "boom"}))) == "error"                         # encoded twice
    assert tool_outcome(json.dumps({"stdout": "a" * 30, "timed_out": True})[:25] + '"timed_out": true') == "timed out"
    assert tool_outcome('{"stdout": "aaaa') == "unknown"
    assert tool_outcome(None) == "unknown"


def test_judge_falls_back_to_names_without_results():
    p = build_prompt(parse_case(_case()), _rec("x", tools=["paper_search"]))
    assert "- paper_search: outcome not recorded" in p


def test_runner_keeps_the_end_of_long_results():
    from munin_bench.labanalysis.client import TOOL_RESULT_KEEP, keep_result
    big = {"stdout": "start " + "y" * 50_000 + " THE END", "error": None, "timed_out": False}
    s = keep_result(big)
    assert len(s) <= TOOL_RESULT_KEEP
    d = json.loads(s)
    assert d["stdout"].endswith("THE END") and d["timed_out"] is False
    assert keep_result({"a": 1}) == '{"a": 1}'
    assert len(keep_result("z" * 30_000)) == TOOL_RESULT_KEEP
