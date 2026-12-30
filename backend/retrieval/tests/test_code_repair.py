"""Repair of a failed run_python script inside the tool (code_repair, Phase 3.2)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import code_repair  # noqa: E402
import vllm_client  # noqa: E402
from mcp.tools import sandbox  # noqa: E402

BROKEN = "import pandas as pd\ndf = pd.read_csv('data.csv')\nprint(df['Time'].mean())\n"
FIXED = "import pandas as pd\ndf = pd.read_csv('inputs/data.csv')\nprint(df['time'].mean())\n"
FAIL = {"stdout": "", "stderr": "Traceback ...\nFileNotFoundError: data.csv",
        "error": "FileNotFoundError: [Errno 2] No such file or directory: 'data.csv'",
        "artifacts": [], "timed_out": False}
OK = {"stdout": "4.5\n", "stderr": "", "error": None, "artifacts": [], "timed_out": False}


def _call(name, args, i=0):
    return {"id": f"c{i}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def _reply(content="", calls=None):
    msg = {"content": content, **({"tool_calls": calls} if calls else {})}
    return {"choices": [{"message": msg}], "usage": {}, "model": "m"}


@pytest.fixture
def model(monkeypatch):
    script: list = []

    async def fake(body, **kw):
        assert kw.get("role") == "repair"
        return script.pop(0)
    monkeypatch.setattr(vllm_client, "vllm_post_json", fake)
    return script


def _kernel(results):
    """A fake kernel: returns OK for FIXED, FAIL otherwise; listing/head snippets answer."""
    ran: list = []

    async def exec_fn(code):
        ran.append(code)
        if "_munin_os" in code:
            return {"stdout": "inputs/data.csv\n", "stderr": "", "error": None}
        if "_munin_f" in code:
            return {"stdout": "time,value\n0,1\n", "stderr": "", "error": None}
        return dict(results.get(code, FAIL))
    return exec_fn, ran


def test_eligible_only_for_exceptions_from_the_code():
    assert code_repair.eligible(FAIL)
    assert not code_repair.eligible(OK)
    assert not code_repair.eligible({**FAIL, "timed_out": True})
    assert not code_repair.eligible({"error": "sandbox unreachable: ConnectError"})
    assert not code_repair.eligible({**FAIL, "error": "MemoryError: out of memory"})


def test_a_repair_that_works(model):
    model += [_reply(calls=[_call("list_files", {}), _call("head_file", {"path": "inputs/data.csv"}, 1)]),
              _reply(calls=[_call("run_script", {"code": FIXED}, 2)]),
              _reply("Read the file from inputs/ and used the lower-case column.")]
    exec_fn, ran = _kernel({FIXED: OK})
    rep = asyncio.run(code_repair.repair(BROKEN, FAIL, exec_fn))
    assert rep.ok and rep.code == FIXED and rep.payload["stdout"] == "4.5\n" and rep.runs == 1
    assert rep.stopped == "stop"    # stops as soon as the script runs
    fields = code_repair.annotate(BROKEN, FAIL, rep)
    assert fields["resulting_code"] == FIXED
    r = fields["repaired"]
    assert r["original_error"].startswith("FileNotFoundError")
    assert "+df = pd.read_csv('inputs/data.csv')" in r["diff"]


def test_at_most_two_runs_then_the_original_error_stands(model):
    model += [_reply(calls=[_call("run_script", {"code": "x = 1/0"})]),
              _reply(calls=[_call("run_script", {"code": "y = 1/0"}, 1)]),
              _reply(calls=[_call("run_script", {"code": FIXED}, 2)])]
    exec_fn, ran = _kernel({FIXED: OK})
    rep = asyncio.run(code_repair.repair(BROKEN, FAIL, exec_fn))
    assert not rep.ok and rep.runs == 2 and FIXED not in ran
    fields = code_repair.annotate(BROKEN, FAIL, rep)
    assert "repaired" not in fields and fields["repair_tried"]["runs"] == 2


def test_cannot_fix_is_reported(model):
    model += [_reply("CANNOT FIX: the column 'Time' does not exist in any upload")]
    exec_fn, _ = _kernel({})
    rep = asyncio.run(code_repair.repair(BROKEN, FAIL, exec_fn))
    assert not rep.ok and "CANNOT FIX" in code_repair.annotate(BROKEN, FAIL, rep)["repair_tried"]["note"]


# -- run_python wiring --------------------------------------------------------

@pytest.fixture
def conv(monkeypatch):
    import mcp.context as ctx
    t1 = ctx.current_user_email.set("u@example.org")
    t2 = ctx.current_conversation_id.set("conv-repair")
    yield "conv-repair"
    ctx.current_user_email.reset(t1)
    ctx.current_conversation_id.reset(t2)
    sandbox.forget_source("conv-repair")


def _stub_exec(monkeypatch, results):
    ran = []

    async def fake_exec(conv_id, code, timeout_s):
        ran.append(code)
        return dict(results.get(code, FAIL))
    monkeypatch.setattr(sandbox, "_exec", fake_exec)

    async def no_uploads(user, name):       # the real one opens the chat database, which nobody closes here
        return []
    monkeypatch.setattr(sandbox, "_uploads_named", no_uploads)
    return ran


def test_run_python_returns_the_repaired_run(monkeypatch, conv, model):
    monkeypatch.setenv("MUNIN_RUN_REPAIR", "on")
    _stub_exec(monkeypatch, {FIXED: OK})
    # the loop stops as soon as the script runs, so no description is asked for
    model += [_reply(calls=[_call("run_script", {"code": FIXED})])]
    res = asyncio.run(sandbox.run_python(BROKEN))
    assert res["stdout"] == "4.5\n" and not res.get("error")
    assert res["resulting_code"] == FIXED and res["repaired"]["change"]
    # the repaired code is what edit_python patches next
    assert asyncio.run(sandbox._base_source(conv)) == FIXED


def test_run_python_without_the_flag_or_for_compute_is_unchanged(monkeypatch, conv, model):
    ran = _stub_exec(monkeypatch, {})
    res = asyncio.run(sandbox.run_python(BROKEN))              # flag off by default
    assert res["error"] and "repaired" not in res and "repair_tried" not in res and ran == [BROKEN]
    monkeypatch.setenv("MUNIN_RUN_REPAIR", "on")
    res = asyncio.run(sandbox.run_python(BROKEN, repair=False))  # compute's own loop
    assert "repair_tried" not in res and ran == [BROKEN, BROKEN]


def test_a_crashing_repair_keeps_the_original_error(monkeypatch, conv):
    monkeypatch.setenv("MUNIN_RUN_REPAIR", "on")
    _stub_exec(monkeypatch, {})

    async def boom(*a, **k):
        raise RuntimeError("repair broke")
    monkeypatch.setattr(code_repair, "repair", boom)
    res = asyncio.run(sandbox.run_python(BROKEN))
    assert res["error"].startswith("FileNotFoundError") and "repaired" not in res


# -- LaTeX --------------------------------------------------------------------

TEX = "\\documentclass{article}\n\\begin{document}\nHello \\textbf{world\n\\end{document}\n"
TEX_FIXED = TEX.replace("\\textbf{world\n", "\\textbf{world}\n")
NO_PDF = {"success": False, "timed_out": False, "log_tail": "! Runaway argument?",
          "errors": [{"file": "main.tex", "line": 3, "message": "! Runaway argument?"}]}
BUILT = {"success": True, "timed_out": False, "log_tail": "Output written", "errors": [],
         "tex_artifact": None, "pdf_artifact": None}


def _builder():
    built: list = []

    async def build(src):
        built.append(src)
        return dict(BUILT if src == TEX_FIXED else NO_PDF)
    return build, built


def test_latex_eligible_only_without_a_pdf():
    assert code_repair.latex_eligible(NO_PDF)
    assert not code_repair.latex_eligible(BUILT)
    assert not code_repair.latex_eligible({**NO_PDF, "timed_out": True})
    assert not code_repair.latex_eligible({"error": "sandbox unreachable"})


def test_latex_repair_with_edits(model):
    edit = [{"old_str": "\\textbf{world\n", "new_str": "\\textbf{world}\n"}]
    model += [_reply(calls=[_call("view_source", {"start_line": 2, "end_line": 4})]),
              _reply(calls=[_call("patch_and_compile", {"edits": edit}, 1)]),
              _reply("Closed the brace of \\textbf.")]
    build, built = _builder()
    rep = asyncio.run(code_repair.repair_latex(TEX, NO_PDF, build))
    assert rep.ok and rep.code == TEX_FIXED and built == [TEX_FIXED]
    f = code_repair.annotate_latex(TEX, NO_PDF, rep)["repaired"]
    assert f["original_errors"] == ["! Runaway argument?"] and "+Hello \\textbf{world}" in f["diff"]


def test_latex_bad_edit_is_reported_and_builds_are_bounded(model):
    miss = [{"old_str": "not in the source", "new_str": "x"}]
    # each edit applies (its old_str stays in the source) and the build still fails
    model += [_reply(calls=[_call("patch_and_compile", {"edits": miss})])]
    model += [_reply(calls=[_call("patch_and_compile", {"edits": [
        {"old_str": "\\begin{document}", "new_str": f"\\begin{{document}}%{i}"}]}, i)])
        for i in range(1, 6)]
    build, built = _builder()
    rep = asyncio.run(code_repair.repair_latex(TEX, NO_PDF, build))
    assert not rep.ok and rep.runs == code_repair.MAX_COMPILES == len(built)
    assert "builds" in code_repair.annotate_latex(TEX, NO_PDF, rep)["repair_tried"]


# -- vetting (3.2 round 2) ------------------------------------------------------

LONG = ("import numpy as np\nx = np.loadtxt('inputs/a.txt')\ny = x * 2\nz = y.sum()\n"
        "w = z / len(x)\nprint(z)\nprint(w)\nnp.savetxt('out.txt', y)\n")


@pytest.mark.parametrize("candidate, why", [
    (LONG.replace("a.txt", "b.txt"), None),
    (LONG.replace("np.loadtxt('inputs/a.txt')", "np.random.rand(10)"), "random"),
    (LONG.replace("y = x * 2\n", "try:\n    y = x * 2\nexcept Exception:\n    y = x\n"), "try/except"),
    (LONG.replace("print(w)\n", ""), "prints or saves less"),
    ("import numpy as np\nx = np.loadtxt('inputs/a.txt')\nprint(x.sum())\nprint(0)\n"
     "np.savetxt('out.txt', x)\n", "removes"),
    (LONG.replace("y = x * 2", "# y = x * 2").replace("z = y.sum()", "# z = y.sum()")
         .replace("w = z / len(x)", "# w = z / len(x)"), "removes"),
])
def test_vet(candidate, why):
    got = code_repair.vet(LONG, candidate)
    assert (got is None) if why is None else (why in got)
    assert code_repair.vet(BROKEN, FIXED) is None


def test_a_rejected_candidate_is_not_run_and_counts_as_a_run(model):
    faked = BROKEN.replace("pd.read_csv('data.csv')", "pd.DataFrame({'Time': [1.0]})  # placeholder")
    model += [_reply(calls=[_call("run_script", {"code": faked})]),
              _reply(calls=[_call("run_script", {"code": FIXED}, 1)])]
    exec_fn, ran = _kernel({FIXED: OK})
    rep = asyncio.run(code_repair.repair(BROKEN, FAIL, exec_fn))
    assert rep.ok and rep.runs == 2 and faked not in ran and ran == [FIXED]


def test_only_rejections_end_as_repair_tried(model):
    faked = BROKEN.replace("pd.read_csv('data.csv')", "pd.DataFrame({'Time': [1.0]})  # dummy")
    model += [_reply(calls=[_call("run_script", {"code": faked})]),
              _reply(calls=[_call("run_script", {"code": faked + "\n"}, 1)])]
    exec_fn, ran = _kernel({})
    rep = asyncio.run(code_repair.repair(BROKEN, FAIL, exec_fn))
    assert not rep.ok and ran == []
    assert "rejected" in code_repair.annotate(BROKEN, FAIL, rep)["repair_tried"]["note"]
