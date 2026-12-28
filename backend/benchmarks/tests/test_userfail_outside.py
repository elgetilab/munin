"""User-failure track with cases, checks and a judge from outside Munin.

Synthetic cases, a stubbed replay and a fake judge server.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from munin_bench.userfail import cases as cs, checks as ck, judge as jd, run as uf

KEY = "synthetic-key-123"
CHECK_FILE = '''
from munin_bench.userfail.checks import register_category, register_check

register_category("wrong_part")

@register_check("names_part", needs=("part",))
def names_part(params, record):
    """The final answer names the part."""
    return params["part"] in record["turns"][-1]["answer"], "looked for the part"

@register_check("broken")
def broken(params, record):
    raise KeyError("oops")
'''


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    """The registries are per process, and no test may reach the real store."""
    monkeypatch.setattr(cs, "CATEGORIES", set(cs.CATEGORIES))
    for reg in (cs.CHECKS, ck._REGISTRY):
        for k in list(reg):
            monkeypatch.setitem(reg, k, reg[k])
    before = set(cs.CHECKS)
    monkeypatch.setenv("MUNIN_USERFAIL_DIR", str(tmp_path / "default"))
    monkeypatch.setattr(uf, "SCORECARDS", tmp_path / "default-cards")
    monkeypatch.setattr(uf, "BENCH", tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-stay-here")
    monkeypatch.setenv("MUNIN_JUDGE_API_KEY", KEY)
    yield
    for name in set(cs.CHECKS) - before:
        del cs.CHECKS[name]
        del ck._REGISTRY[name]


def _case(cid, **over):
    return {"id": cid, "category": "wrong_fact", "tier": "rubric", "turns": [{"text": "Which bearing?"}],
            "checks": [{"type": "nonempty"}], "rubric": ["Names 6204", "States the source"],
            "truth": "6204", **over}


def _folder(root, *cases):
    (root / "cases").mkdir(parents=True)
    for i, c in enumerate(cases):
        (root / "cases" / f"Secret customer {i}.json").write_text(json.dumps(c))
    return root


@pytest.fixture
def server():
    """A fake OpenAI-compatible judge; tests set `reply` or `status`."""
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(SimpleNamespace(path=self.path, headers=dict(self.headers), body=body))
            out = json.dumps({"choices": [{"message": {"content": json.dumps(srv.reply)}}],
                              "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
                             if srv.status == 200 else {"error": self.headers["Authorization"]}).encode()
            self.send_response(srv.status)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    srv.seen, srv.status = seen, 200
    srv.reply = {"criteria": [{"index": 1, "pass": True, "reason": "ok"},
                              {"index": 2, "pass": False, "reason": "no source"}], "summary": "s"}
    srv.url = f"http://127.0.0.1:{srv.server_port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def replayed(monkeypatch):
    def fake(case, store, base, **kw):
        rec = {"id": case.id, "turns": [{"answer": "It is a 6204.", "tools": [], "error": None, "seconds": 1}],
               "artifacts": [], "error": None, "retrieval_image": "sha256:x"}
        rec["checks"] = ck.run_checks(case.checks, rec)
        rec["mech_pass"] = all(c["pass"] for c in rec["checks"])
        return rec
    monkeypatch.setattr(uf, "replay", fake)
    monkeypatch.setattr(uf, "stamps", lambda *a: {"harness": {"git_sha": "x"}, "model": {"served_name": "m"}})


def test_outside_folder_from_run_to_scorecard(tmp_path, server, replayed, capsys):
    folder = _folder(tmp_path / "Example Corp",
                     _case("acme-1", category="wrong_part",
                           checks=[{"type": "names_part", "part": "6204"}, {"type": "broken"}]),
                     _case("acme-2"))
    checks = tmp_path / "own_checks.py"
    checks.write_text(CHECK_FILE)
    out = tmp_path / "out"
    own = ["--cases", str(folder), "--id-prefix", "acme", "--out", str(out)]
    assert uf.main(["run", "--tag", "t", "--quiet", "none", "--always-on", *own, "--checks", str(checks)]) == 0
    assert uf.main(["score", "--tag", "t", *own]) == 0
    assert json.loads((out / "scorecards" / "t.json").read_text())["judge"] is None
    judge = ["judge", "--tag", "t", *own, "--judge-url", server.url + "/v1", "--judge-model", "local-judge"]
    assert uf.main(judge) == 0
    assert uf.main(["score", "--tag", "t", *own]) == 0

    text = (out / "scorecards" / "t.json").read_text()
    sc = json.loads(text)
    assert sc["judge"] == {"model": "local-judge", "endpoint": "custom"}
    rows = {r["id"]: r for r in sc["cases"]}
    assert rows["acme-1"]["category"] == "wrong_part" and rows["acme-1"]["failed_checks"] == ["broken"]
    assert rows["acme-2"]["criteria"] == [True, False] and rows["acme-2"]["pass"] is False
    for private in ("Example Corp", "Secret customer", str(tmp_path), "own_checks", KEY, "127.0.0.1"):
        assert private not in text
    printed = capsys.readouterr()
    everything = printed.out + printed.err + "".join(p.read_text() for p in out.rglob("*.json*"))
    assert KEY not in everything and server.url not in everything

    assert len(server.seen) == 2
    req = server.seen[0]
    assert req.path == "/v1/chat/completions" and req.headers["Authorization"] == f"Bearer {KEY}"
    assert "must-stay-here" not in json.dumps([req.headers, req.body])
    assert req.body["messages"][0] == {"role": "system", "content": jd.SYSTEM}
    assert "<rubric>\n1. Names 6204" in req.body["messages"][1]["content"]
    # nothing went to the default places or into the case folder
    assert not (tmp_path / "default").exists() and not (tmp_path / "default-cards").exists()
    assert [p.name for p in folder.iterdir()] == ["cases"]
    assert (out / "runs").stat().st_mode & 0o077 == 0


def test_a_failed_verdict_is_tried_again_and_one_run_has_one_judge(tmp_path, server, replayed, capsys):
    folder = _folder(tmp_path / "c", _case("acme-1"))
    own = ["--tag", "t", "--cases", str(folder), "--id-prefix", "acme", "--out", str(tmp_path / "out")]
    uf.main(["run", *own, "--quiet", "none", "--always-on"])
    judge = ["judge", *own, "--judge-url", server.url, "--judge-model", "a"]
    good = server.reply
    server.status = 401
    assert uf.main(judge) == 1
    server.status = 200
    for bad in ({"criteria": [{"index": 1, "pass": "false"}, {"index": 2, "pass": True}]},
                {"criteria": [{"index": 0, "pass": True}, {"index": 1, "pass": True}]},
                {"criteria": []}, []):
        server.reply = bad
        assert uf.main(judge) == 1
    printed = capsys.readouterr().out
    assert "acme-1: HTTP 401" in printed and KEY not in printed
    server.reply = good
    assert uf.main(judge) == 0
    assert uf.main(judge[:-1] + ["b"]) == 1 and "another judge" in capsys.readouterr().out
    assert len((tmp_path / "out" / "runs" / "t" / "judged.jsonl").read_text().splitlines()) == 1


def test_attached_images_reach_the_outside_judge(tmp_path, server):
    from PIL import Image
    d = tmp_path / "files" / "uf-1"
    d.mkdir(parents=True)
    Image.new("RGB", (8, 8), "white").save(d / "a.png")
    case = cs.parse_case(_case("uf-1", turns=[{"text": "x", "attachments": ["files/uf-1/a.png"]}]), store=tmp_path)
    jd.OutsideJudge(server.url, "m").grade(case, {"turns": [{"answer": "x"}]}, tmp_path)
    content = server.seen[0].body["messages"][1]["content"]
    assert [b["type"] for b in content] == ["text", "image_url", "text"]
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_default_store_and_default_judge_stay(tmp_path, replayed, monkeypatch):
    store = tmp_path / "default"
    (store / "cases").mkdir(parents=True)
    for name in ("uf-1", "gr-2", "acme-3"):
        (store / "cases" / f"{name}.json").write_text(json.dumps(_case(name)))
    seen = {}

    def batch(client, items, batch_id=None, store=None):
        seen["ids"] = [c.id for c, _ in items]
        return {**{i: {"pass": True, "criteria": [{"index": 1, "pass": True}]} for i in seen["ids"]},
                "_batch": {"id": "b1"}}
    monkeypatch.setattr(jd, "make_client", lambda: SimpleNamespace(base_url="https://api.anthropic.com"))
    monkeypatch.setattr(jd, "judge_batch", batch)
    uf.main(["run", "--tag", "t", "--quiet", "none", "--always-on"])
    assert uf.main(["judge", "--tag", "t"]) == 0 and sorted(seen["ids"]) == ["gr-2", "uf-1"]
    assert uf.main(["score", "--tag", "t"]) == 0
    sc = json.loads((tmp_path / "default-cards" / "t.json").read_text())
    assert sc["judge"] == {"model": "claude-opus-5-5", "effort": "high", "endpoint": "anthropic"}
    assert jd.claude_record(SimpleNamespace(base_url="https://gateway.example/"))["endpoint"] == "custom"


def test_compare_refuses_different_judges(tmp_path, capsys):
    def card(name, judge):
        p = tmp_path / f"{name}.json"
        p.write_text(json.dumps({"tag": name, "cases": [], **({"judge": judge} if judge else {})}))
        return str(p)
    old = card("old", {"model": "claude-opus-5-5", "effort": "high"})
    new = card("new", uf.FIRST_JUDGE)
    other = card("other", {"model": "m", "endpoint": "custom"})
    assert uf.main(["compare", old, new, "--no-noise"]) == 0
    capsys.readouterr()
    assert uf.main(["compare", new, other, "--no-noise"]) == 1
    assert "different judges" in capsys.readouterr().err


def test_the_noise_reference_is_not_used_for_outside_runs(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(uf, "load_noise", lambda path: None)
    row = {"tier": "mechanical", "pass": True}
    for cid, judge, code in (("uf-1", uf.FIRST_JUDGE, 0), ("acme-1", uf.FIRST_JUDGE, 1),
                             ("uf-1", {"model": "m", "endpoint": "custom"}, 1)):
        p = tmp_path / "card.json"
        p.write_text(json.dumps({"tag": "t", "judge": judge, "cases": [{"id": cid, **row}]}))
        assert uf.main(["compare", str(p), str(p)]) == code
        assert uf.main(["compare", str(p), str(p), "--no-noise"]) == 0


@pytest.mark.parametrize("cases, message", [
    ([_case("uf-1")], "bad id"),
    ([_case("acme-1"), _case("acme-1")], "used twice"),
    ([], "no cases"),
    ([_case("acme-1", turns=[{"text": "x", "attachments": ["files/acme-1/../../x"]}])], "must not contain"),
])
def test_outside_folder_is_checked(tmp_path, cases, message):
    with pytest.raises(cs.CaseError, match=message):
        cs.load_outside(_folder(tmp_path / "c", *cases), "acme")


def test_outside_ids_select(tmp_path):
    folder = _folder(tmp_path / "c", _case("acme-1"), _case("acme-2"))
    assert [c.id for c in cs.load_outside(folder, "acme", ["acme-2"])] == ["acme-2"]
    with pytest.raises(cs.CaseError, match="acme-9"):
        cs.load_outside(folder, "acme", ["acme-9"])


@pytest.mark.parametrize("link", ["file", "folder"])
def test_attachments_cannot_link_out(tmp_path, link):
    folder = _folder(tmp_path / "c", _case("acme-1", turns=[{"text": "x", "attachments": ["files/acme-1/a.txt"]}]))
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "a.txt").write_text("not part of the case")
    (folder / "files").mkdir()
    if link == "folder":
        (folder / "files" / "acme-1").symlink_to(other)
    else:
        (folder / "files" / "acme-1").mkdir()
        (folder / "files" / "acme-1" / "a.txt").symlink_to(other / "a.txt")
    with pytest.raises(cs.CaseError, match="links out"):
        cs.load_outside(folder, "acme")


def test_check_file_may_hold_a_dataclass(tmp_path):
    f = tmp_path / "own.py"
    f.write_text("from __future__ import annotations\nfrom dataclasses import dataclass\n"
                 "@dataclass\nclass Part:\n    number: str\n" + CHECK_FILE)
    ck.load_check_file(f)
    assert "names_part" in cs.CHECKS


def test_only_the_named_check_file_is_loaded(tmp_path):
    folder = _folder(tmp_path / "c", _case("acme-1"))
    bomb = "raise SystemExit('loaded')"
    for p in (folder / "conftest.py", folder / "checks.py", folder / "cases" / "checks.py", tmp_path / "json.py"):
        p.write_text(bomb)
    named = tmp_path / "mine.py"
    named.write_text("import json\n" + CHECK_FILE)
    assert uf.main(["validate", "--cases", str(folder), "--id-prefix", "acme"]) == 0
    assert "names_part" not in cs.CHECKS
    assert uf.main(["validate", "--cases", str(folder), "--id-prefix", "acme", "--checks", str(named)]) == 0
    assert "names_part" in cs.CHECKS and "wrong_part" in cs.CATEGORIES


def test_registering_cannot_replace_or_smuggle_a_path():
    for bad in ("nonempty", "/srv/x", "Two Words"):
        with pytest.raises(cs.CaseError):
            ck.register_check(bad)
    for bad in ("wrong_fact", "../x"):
        with pytest.raises(cs.CaseError):
            cs.register_category(bad)


@pytest.mark.parametrize("argv", [
    ["run", "--tag", "t", "--cases", "{c}", "--id-prefix", "acme"],
    ["validate", "--cases", "{c}/cases", "--id-prefix", "acme"],
    ["validate", "--cases", "{c}"],
    ["validate", "--cases", "{c}", "--id-prefix", "uf"],
    ["validate", "--id-prefix", "acme"],
    ["judge", "--tag", "t", "--judge-url", "http://h"],
    ["judge", "--tag", "t", "--judge-url", "http://u:hunter2@h", "--judge-model", "m"],
    ["judge", "--tag", "t", "--judge-url", "http://h?key=hunter2", "--judge-model", "m"],
    ["judge", "--tag", "t", "--judge-url", "http://h", "--judge-model", "m", "--batch", "b"],
])
def test_wrong_options_are_refused(tmp_path, argv, capsys):
    folder = _folder(tmp_path / "c", _case("acme-1"))
    with pytest.raises(SystemExit):
        uf.main([a.replace("{c}", str(folder)) for a in argv])
    assert "hunter2" not in capsys.readouterr().err
