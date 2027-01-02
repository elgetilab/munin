"""Unit tests for the Munin Code gate: release picking, checksums, state
transitions, the serving check and qwen output parsing. No network.

  python3 -m pytest backend/munin_code/tests -q
  python3 backend/munin_code/tests/test_gate.py
"""

import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import gate  # noqa: E402
import suite  # noqa: E402

FIX = HERE / "fixtures"
NOW = datetime(2026, 12, 18, 9, 30, tzinfo=timezone.utc)  # 10:30 Berlin


def setUpModule():
    """At night the gate skips, so the tests must not run on the real clock."""
    clock = mock.patch.object(gate, "now_utc", lambda: NOW)
    clock.start()
    unittest.addModuleCleanup(clock.stop)


def asset(name, size=100):
    return {"name": name, "size": size,
            "browser_download_url": f"https://github.com/QwenLM/qwen-code/releases/download/x/{name}"}


def release(tag, draft=False, pre=False, names=None):
    names = names if names is not None else [*gate.ASSETS.values(), gate.SUMS,
                                             "qwen-code-linux-x64-opentui-preview.tar.gz"]
    return {"tag_name": tag, "draft": draft, "prerelease": pre, "assets": [asset(n) for n in names]}


class PickRelease(unittest.TestCase):
    def test_newest_complete_release(self):
        rels = [release("v0.31.0", pre=True), release("v0.30.10"), release("v0.30.9"),
                release("v0.32.0", draft=True), release("nightly-2026"),
                release("v0.31.1", names=[gate.ASSETS["linux-x64"], gate.SUMS])]
        r = gate.pick_release(rels)
        self.assertEqual(r["tag"], "v0.30.10")       # semver, not string order
        self.assertEqual(r["version"], "0.30.10")
        self.assertEqual(set(r["assets"]), {"linux-x64", "linux-arm64", "win-x64"})
        self.assertEqual(r["assets"]["win-x64"]["name"], "qwen-code-win-x64.zip")

    def test_needs_sha256sums(self):
        self.assertIsNone(gate.pick_release([release("v1.0.0", names=list(gate.ASSETS.values()))]))

    def test_explicit_tag(self):
        rels = [release("v0.30.10"), release("v0.30.6")]
        self.assertEqual(gate.pick_release(rels, "v0.30.6")["tag"], "v0.30.6")
        self.assertIsNone(gate.pick_release(rels, "v9.9.9"))

    def test_github_digest_kept(self):
        rel = release("v1.0.0")
        rel["assets"][0]["digest"] = "sha256:" + "ab" * 32
        self.assertEqual(gate.pick_release([rel])["assets"]["linux-x64"]["digest"], "ab" * 32)


class Checksums(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.rel = gate.pick_release([release("v1.2.3")])
        self.files, lines = {}, []
        for plat, a in self.rel["assets"].items():
            p = self.tmp / a["name"]
            p.write_bytes(plat.encode() * 1000)
            self.files[plat] = p
            lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {a['name']}")
        lines.append("0" * 64 + "  qwen-code-darwin-x64.tar.gz")
        self.sums = gate.parse_sums("\n".join(lines) + "\n")

    def test_parse_sums(self):
        s = gate.parse_sums("ABCD" * 16 + " *a.zip\nnot a line\n" + "12" * 32 + "  b.tar.gz\n")
        self.assertEqual(s, {"a.zip": "abcd" * 16, "b.tar.gz": "12" * 32})

    def test_all_match(self):
        shas = gate.verify_assets(self.rel, self.sums, self.files)
        self.assertEqual(set(shas), {"linux-x64", "linux-arm64", "win-x64"})

    def test_one_mismatch_fails_all(self):
        self.files["win-x64"].write_bytes(b"tampered")
        with self.assertRaisesRegex(gate.ChecksumError, "win-x64"):
            gate.verify_assets(self.rel, self.sums, self.files)

    def test_missing_from_sums(self):
        del self.sums[self.rel["assets"]["linux-arm64"]["name"]]
        with self.assertRaisesRegex(gate.ChecksumError, "not in SHA256SUMS"):
            gate.verify_assets(self.rel, self.sums, self.files)

    def test_github_digest_disagrees(self):
        self.rel["assets"]["linux-x64"]["digest"] = "f" * 64
        with self.assertRaisesRegex(gate.ChecksumError, "digest disagree"):
            gate.verify_assets(self.rel, self.sums, self.files)


class Decide(unittest.TestCase):
    def fail(self, tag, hours_ago, dry=False):
        return {"tag": tag, "result": "failed", "dry_run": dry,
                "at": gate.iso(NOW - timedelta(hours=hours_ago))}

    def test_new(self):
        self.assertEqual(gate.decide("v1.0.1", {"tag": "v1.0.0"}, [], NOW), (True, "new release"))

    def test_already_approved(self):
        self.assertFalse(gate.decide("v1.0.0", {"tag": "v1.0.0"}, [], NOW)[0])

    def test_older_than_approved(self):
        ok, why = gate.decide("v0.9.0", {"tag": "v1.0.0"}, [], NOW)
        self.assertFalse(ok)
        self.assertIn("older", why)

    def test_failed_once_today_waits(self):
        self.assertEqual(gate.decide("v1.0.1", None, [self.fail("v1.0.1", 2)], NOW),
                         (False, "failed once, retrying tomorrow"))

    def test_failed_once_yesterday_retries(self):
        self.assertTrue(gate.decide("v1.0.1", None, [self.fail("v1.0.1", 24)], NOW)[0])

    def test_failed_twice_skips(self):
        log = [self.fail("v1.0.1", 48), self.fail("v1.0.1", 24)]
        self.assertEqual(gate.decide("v1.0.1", None, log, NOW), (False, "failed twice"))

    def test_dry_runs_and_other_tags_do_not_count(self):
        log = [self.fail("v1.0.1", 48, dry=True), self.fail("v1.0.1", 24, dry=True),
               self.fail("v1.0.0", 1), {"tag": "v1.0.1", "result": "skipped", "at": gate.iso(NOW)}]
        self.assertTrue(gate.decide("v1.0.1", None, log, NOW)[0])

    def test_force(self):
        log = [self.fail("v1.0.1", 48), self.fail("v1.0.1", 24)]
        self.assertTrue(gate.decide("v1.0.1", {"tag": "v1.0.1"}, log, NOW, force=True)[0])


class ServingCheck(unittest.TestCase):
    FACTS = {"served": True, "fallback": {"active": False},
             "serving": {"always_on": False,
                         "service_window": {"stop": "02:00", "start": "06:00", "tz": "Europe/Berlin"}}}

    def facts(self, **kw):
        f = json.loads(json.dumps(self.FACTS))
        f.update(kw)
        return f

    def test_ok(self):
        self.assertTrue(gate.serving_check(self.facts(), NOW)[0])

    def test_not_served(self):
        self.assertFalse(gate.serving_check(self.facts(served=False), NOW)[0])

    def test_fallback_active(self):
        self.assertFalse(gate.serving_check(self.facts(fallback={"active": True}), NOW)[0])

    def test_stop_window(self):
        at_3_berlin = datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc)
        self.assertEqual(gate.serving_check(self.facts(), at_3_berlin),
                         (False, "inside the nightly stop window"))
        f = self.facts(serving={"always_on": True})
        self.assertTrue(gate.serving_check(f, at_3_berlin)[0])
        # No window reported: the default 02:00-06:00 Berlin applies.
        self.assertFalse(gate.serving_check(self.facts(serving={}), at_3_berlin)[0])

    def test_window_over_midnight(self):
        w = {"stop": "23:00", "start": "05:00", "tz": "UTC"}
        self.assertTrue(gate.in_stop_window(datetime(2026, 1, 1, 23, 30, tzinfo=timezone.utc), w))
        self.assertTrue(gate.in_stop_window(datetime(2026, 1, 1, 4, 59, tzinfo=timezone.utc), w))
        self.assertFalse(gate.in_stop_window(datetime(2026, 1, 1, 5, 0, tzinfo=timezone.utc), w))


class ParseOutput(unittest.TestCase):
    def test_bugfix_pass(self):
        p = suite.parse_output((FIX / "qwen-bugfix-pass.json").read_text())
        self.assertFalse(p["is_error"])
        self.assertEqual(p["api_requests"], 4)
        self.assertEqual(p["api_errors"], 0)
        self.assertEqual(suite.count_tools(p, suite.EDIT_TOOLS), 1)
        self.assertEqual(suite.count_tools(p, suite.SHELL_TOOLS), 1)
        self.assertIn("5", p["text"])
        self.assertEqual(p["models"], ["qwen4-35b-a3b-nvfp4-abl"])

    def test_long_context_pass(self):
        p = suite.parse_output((FIX / "qwen-longctx-pass.json").read_text())
        self.assertEqual(p["api_requests"], 7)
        self.assertGreater(p["prompt_tokens"], 100_000)
        self.assertGreaterEqual(suite.count_tools(p, ("read_file",)), 1)
        self.assertIn("ORCHID-4471", p["text"])

    def test_api_error(self):
        p = suite.parse_output((FIX / "qwen-api-error.json").read_text())
        self.assertTrue(p["is_error"])
        self.assertEqual(p["api_errors"], 2)
        self.assertEqual(suite.count_tools(p, suite.EDIT_TOOLS), 0)

    def test_noise_and_json_lines(self):
        arr = json.loads((FIX / "qwen-bugfix-pass.json").read_text())
        noisy = "warning: something\n" + json.dumps(arr)
        self.assertEqual(suite.parse_output(noisy)["api_requests"], 4)
        lines = "\n".join(json.dumps(e) for e in arr)
        self.assertEqual(suite.parse_output(lines)["api_requests"], 4)

    def test_no_result(self):
        with self.assertRaises(ValueError):
            suite.parse_output('[{"type": "system"}]')
        with self.assertRaises(ValueError):
            suite.parse_output("")


class LongContextLog(unittest.TestCase):
    def test_seeded_and_labelled(self):
        a, b = suite.make_log(42), suite.make_log(42)
        self.assertEqual(a, b)
        log, secret, line = a
        lines = log.splitlines()
        self.assertEqual(len(lines), suite.LONG_LINES)
        self.assertIn(secret, lines[line - 1])
        self.assertTrue(lines[line - 1].startswith(f"log {line:05d}: NOTE"))
        self.assertEqual(sum("NOTE" in x for x in lines), 1)
        self.assertNotEqual(suite.make_log(43)[1:], (secret, line))


class FakeRunner:
    """Stands in for qwen: returns a fixture and lets the real checks run."""
    def __init__(self, fixture, python=sys.executable):
        self.fixture, self.python = fixture, python

    def give(self, path):
        pass

    def qwen(self, prompt, cwd, timeout):
        return SimpleNamespace(stdout=(FIX / self.fixture).read_text(), stderr="", returncode=0)

    def run(self, args, cwd, timeout):
        import subprocess
        return subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, timeout=timeout)


class Cases(unittest.TestCase):
    def test_bugfix_unfixed_file_fails(self):
        # The model "says" it fixed it, but calc.py still subtracts.
        r = suite.bugfix_case(FakeRunner("qwen-bugfix-pass.json"), Path(tempfile.mkdtemp()))
        self.assertFalse(r.passed)
        self.assertFalse(r.checks["add_2_3_is_5"])
        self.assertTrue(r.checks["edit_calls"] and r.checks["shell_calls"])

    def test_long_context_checks_the_seeded_secret(self):
        # The fixture names ORCHID-4471 on line 6123; another seed must fail.
        r = suite.long_context_case(FakeRunner("qwen-longctx-pass.json"), Path(tempfile.mkdtemp()), seed=7)
        self.assertFalse(r.passed)
        self.assertFalse(r.checks["secret_found"])
        self.assertTrue(r.checks["no_api_errors"])


class GateFlow(unittest.TestCase):
    """run() end to end with the network and the suite mocked."""

    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.rel = release("v1.2.3")
        self.sums = "".join(f"{'ab' * 32}  {n}\n" for n in gate.ASSETS.values())
        self.facts = ServingCheck.FACTS
        self.alerts = []

    def run_gate(self, results, *argv, facts=None):
        def http_json(url, timeout=30, headers=None):
            if "api.github.com" in url:
                return [self.rel]
            if url.endswith("/api/system"):
                return facts or self.facts
            raise OSError("offline")

        def fake_test(g, release, facts, key, work):
            shas = {p: "ab" * 32 for p in release["assets"]}
            g.entry["tests"] = [r.as_dict() for r in results]
            passed = sum(r.passed for r in results)
            if passed == len(results):
                if not g.args.dry_run:
                    gate.write_json_atomic(g.approved_path,
                                           gate.approved_doc(release, shas, results, gate.now_utc()))
                return g.finish("approved", "ok", 0)
            return g.finish("failed", "suite", 1, "failed")

        args = gate.argparse.Namespace(dry_run=False, force=False, tag=None, qwen_dir=None,
                                       only=None, state_dir=str(self.state))
        for a in argv:
            setattr(args, a, True)
        with mock.patch.object(gate, "http_json", http_json), \
             mock.patch.object(gate.Gate, "_test", fake_test), \
             mock.patch.object(gate, "alert", lambda m, d: self.alerts.append(m)), \
             mock.patch.dict(gate.os.environ, {"MUNIN_CODE_GATE_KEY": "k"}), \
             mock.patch.object(gate.os, "geteuid", lambda: 1000):
            return gate.Gate(args).run()

    def ok(self):
        return [suite.TestResult(n, passed=True) for n in ("bugfix", "package", "long_context")]

    def bad(self):
        return [suite.TestResult("bugfix", passed=True), suite.TestResult("package", passed=False),
                suite.TestResult("long_context", passed=True)]

    def log(self):
        return gate.read_log(self.state / "gate-log.jsonl")

    def test_approve_then_skip(self):
        self.assertEqual(self.run_gate(self.ok()), 0)
        doc = json.loads((self.state / "approved.json").read_text())
        self.assertEqual(doc["tag"], "v1.2.3")
        self.assertEqual(doc["suite"], {"passed": 3, "total": 3})
        self.assertEqual(set(doc["assets"]), {"linux-x64", "linux-arm64", "win-x64"})
        self.run_gate(self.ok())
        self.assertEqual([e["result"] for e in self.log()], ["approved", "skipped"])
        self.assertEqual(self.log()[-1]["reason"], "already approved")

    def test_fail_keeps_previous_and_alerts(self):
        prev = {"tag": "v1.2.2", "version": "1.2.2"}
        gate.write_json_atomic(self.state / "approved.json", prev)
        self.assertEqual(self.run_gate(self.bad()), 1)
        self.assertEqual(json.loads((self.state / "approved.json").read_text()), prev)
        self.assertEqual(len(self.alerts), 1)
        # Same day: no retry. Two failures: never again without --force.
        self.run_gate(self.bad())
        self.assertEqual(self.log()[-1]["reason"], "failed once, retrying tomorrow")
        entries = self.log()
        entries[0]["at"] = gate.iso(gate.now_utc() - timedelta(days=1))
        (self.state / "gate-log.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries))
        self.run_gate(self.bad())
        self.run_gate(self.ok())
        self.assertEqual(self.log()[-1]["reason"], "failed twice")
        self.assertEqual(self.run_gate(self.ok(), "force"), 0)
        self.assertEqual(json.loads((self.state / "approved.json").read_text())["tag"], "v1.2.3")

    def test_skip_when_not_on_vllm(self):
        facts = dict(self.facts, fallback={"active": True})
        self.assertEqual(self.run_gate(self.ok(), facts=facts), 0)
        self.assertEqual(self.log()[-1]["result"], "skipped")
        self.assertFalse((self.state / "approved.json").exists())

    def test_dry_run_writes_nothing(self):
        self.run_gate(self.ok(), "dry_run")
        self.assertEqual(list(self.state.iterdir()), [])

    def test_no_key_skips(self):
        with mock.patch.dict(gate.os.environ, {"MUNIN_CODE_GATE_KEY": ""}):
            args = gate.argparse.Namespace(dry_run=False, force=False, tag=None, qwen_dir=None,
                                           only=None, state_dir=str(self.state))
            self.assertEqual(gate.Gate(args).run(), 0)
        self.assertEqual(self.log()[-1]["result"], "skipped")


class AnsweredBy(unittest.TestCase):
    """The gate counts a run only if vLLM's model answered every request."""
    VLLM = "qwen4-35b-a3b-nvfp4-abl"

    def res(self, *models, passed=True):
        return suite.TestResult("x", passed=passed, stats={"models": list(models)})

    def facts(self, served_model=VLLM, **kw):
        f = dict(ServingCheck.FACTS, backbone={"served_name": self.VLLM}, **kw)
        f["serving"] = dict(f["serving"], served_model=served_model)
        return f

    def test_all_vllm(self):
        self.assertTrue(gate.answered_by_check(self.VLLM, [self.res(self.VLLM)] * 3)[0])

    def test_standby_answered(self):
        ok, why = gate.answered_by_check(self.VLLM, [self.res(self.VLLM),
                                                     self.res("claude-haiku-4-5")])
        self.assertFalse(ok)
        self.assertIn("claude-haiku-4-5", why)

    def test_unknown_expected_or_unseen(self):
        self.assertFalse(gate.answered_by_check(None, [self.res(self.VLLM)])[0])
        self.assertFalse(gate.answered_by_check(self.VLLM, [self.res()])[0])
        # Nothing passed and nothing answered: a real failure, not a skip.
        self.assertTrue(gate.answered_by_check(self.VLLM, [self.res(passed=False)])[0])

    def test_expected_model_falls_back_to_profile(self):
        self.assertEqual(gate.expected_model(self.facts(served_model=None)), self.VLLM)

    def run_after(self, after, results):
        g = gate.Gate(gate.argparse.Namespace(dry_run=True, force=False, tag=None, qwen_dir=None,
                                              only=None, state_dir=tempfile.mkdtemp()))
        side = after if isinstance(after, Exception) else None
        with mock.patch.object(gate, "http_json", side_effect=side, return_value=after), \
             mock.patch.object(gate, "now_utc", lambda: NOW):
            return g.still_on_vllm(self.facts(), results)

    def test_still_on_vllm(self):
        good = [self.res(self.VLLM)]
        self.assertTrue(self.run_after(self.facts(), good)[0])
        self.assertFalse(self.run_after(self.facts(fallback={"active": True}), good)[0])
        self.assertFalse(self.run_after(self.facts(served=False), good)[0])
        self.assertFalse(self.run_after(self.facts(served_model="other"), good)[0])
        self.assertFalse(self.run_after(OSError("down"), good)[0])
        self.assertFalse(self.run_after(self.facts(), [self.res("claude-haiku-4-5")])[0])


class SkipWhenNotVllm(unittest.TestCase):
    """_test ends as skipped (not failed) when another model answered."""

    def test_skipped_not_failed(self):
        state = Path(tempfile.mkdtemp())
        qdir = Path(tempfile.mkdtemp())
        (qdir / "bin").mkdir()
        args = gate.argparse.Namespace(dry_run=False, force=False, tag=None, qwen_dir=str(qdir),
                                       only=None, state_dir=str(state))
        g = gate.Gate(args)
        g.entry["tag"] = "v1.2.3"
        rel = {"tag": "v1.2.3", "sums_url": "u",
               "assets": {p: {"name": n} for p, n in gate.ASSETS.items()}}
        bad = [suite.TestResult(n, passed=False, stats={"models": ["claude-haiku-4-5"]})
               for n in ("bugfix", "package", "long_context")]
        facts = AnsweredBy().facts()
        with mock.patch.object(gate, "http_get", return_value=b""), \
             mock.patch.object(gate, "load_settings", return_value=({}, "template")), \
             mock.patch.object(gate.suite, "run_suite", return_value=bad), \
             mock.patch.object(gate, "http_json", return_value=facts), \
             mock.patch.object(gate, "alert", lambda m, d: self.fail("alerted")), \
             mock.patch.object(gate.os, "geteuid", lambda: 1000):
            self.assertEqual(g._test(rel, facts, "k", Path(tempfile.mkdtemp())), 0)
        last = gate.read_log(state / "gate-log.jsonl")[-1]
        self.assertEqual(last["result"], "skipped")
        self.assertIn("claude-haiku-4-5", last["reason"])
        self.assertFalse((state / "approved.json").exists())


class Settings(unittest.TestCase):
    def test_template_matches_contract(self):
        s = json.loads(gate.TEMPLATE.read_text())
        p = s["modelProviders"]["openai"][0]
        self.assertEqual((p["id"], p["envKey"], p["baseUrl"]),
                         ("munin", "MUNIN_API_KEY", "https://api.muninai.org/v1"))
        self.assertEqual(s["security"]["auth"]["selectedType"], "openai")
        self.assertEqual(s["model"]["name"], "munin")
        self.assertIs(s["model"]["catalogRefresh"], False)
        self.assertIs(s["privacy"]["usageStatisticsEnabled"], False)
        self.assertIs(s["general"]["enableAutoUpdate"], False)
        self.assertEqual(s["ui"]["customBannerTitle"], "Munin Code")
        self.assertIsInstance(s["ui"]["customAsciiArt"], str)
        self.assertNotIn("approvalMode", json.dumps(s))   # upstream's default stays

    def test_fallback_fills_from_facts(self):
        facts = {"backbone": {"display": "Qwen4-35B-A3B", "context_window": 262144, "vision": False}}
        with mock.patch.object(gate, "http_json", side_effect=OSError("down")):
            s, src = gate.load_settings("https://example.invalid", facts)
        p = s["modelProviders"]["openai"][0]
        self.assertEqual(src, "template")
        self.assertEqual(p["name"], "Munin (Qwen4-35B-A3B)")
        self.assertEqual(p["generationConfig"]["contextWindowSize"], 262144)
        self.assertIs(p["generationConfig"]["modalities"]["image"], False)

    def test_g4_used_when_valid(self):
        g4 = json.loads(gate.TEMPLATE.read_text())
        with mock.patch.object(gate, "http_json", return_value=g4):
            self.assertEqual(gate.load_settings("https://x", None)[1], "https://x/munin-code/settings.json")
        with mock.patch.object(gate, "http_json", return_value={"oops": 1}):
            self.assertEqual(gate.load_settings("https://x", None)[1], "template")


if __name__ == "__main__":
    unittest.main()
