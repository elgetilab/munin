"""Extensions (munin_ext.py, extension_loader.py, ADR 0005).

Each case runs in its own interpreter, because loading fills registries that
last as long as the process, as in the real service.
"""
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent

BASE = '''
import asyncio, json, sys
import extension_loader as loader, munin_ext, personas, tool_traits
import hooks
from mcp import execute_mcp_tool
from mcp._dispatch import verify_dispatch_registry
from mcp.schemas import CORE_TOOLS, MCP_TOOLS
run = asyncio.run
'''


def _run(code: str, extensions: str = "", files: dict | None = None, **env) -> str:
    with tempfile.TemporaryDirectory() as d:
        for name, text in (files or {}).items():
            (Path(d) / f"{name}.py").write_text(textwrap.dedent(text))
        full = {**os.environ, "MUNIN_EXTENSIONS": extensions, "PYTHONDONTWRITEBYTECODE": "1",
                "CHATS_DB_PATH": f"{d}/chats.db",
                "PYTHONPATH": os.pathsep.join([d, str(HERE / "sample_extension"), str(APP)]), **env}
        p = subprocess.run([sys.executable, "-c", BASE + textwrap.dedent(code)], env=full, cwd=APP,
                           capture_output=True, text=True, timeout=180)
    return p.stdout + (p.stderr if p.returncode else "")


def _ok(out: str) -> None:
    assert out.rstrip().endswith("OK"), out[-3000:]


TOOL = '''
import munin_ext
MUNIN_EXT_API = "1.0"
async def h(args): return {"ok": True}
def tool(**kw):
    munin_ext.register_tool(**{**dict(name="my_tool", description="Does a thing.", input_schema={"type": "object"},
        handler=h, effect="read", timeout_s=5, max_output=100), **kw})
'''


def _broken(body: str, expect: str, head: str = TOOL) -> None:
    out = _run('''
        try:
            loader.load_all()
        except munin_ext.ExtensionError as e:
            print("STOPPED", e)
    ''', "bad_ext", {"bad_ext": textwrap.dedent(head) + textwrap.dedent(body)})
    assert "STOPPED" in out and "bad_ext" in out and expect in out, (expect, out[-2000:])


def test_sample_adds_a_tool_and_a_hook():
    _ok(_run('''
        before = set(MCP_TOOLS)
        hooks.load_all()
        assert loader.load_all() == ["sample_ext"]
        assert set(MCP_TOOLS) - before == {"part_lookup"}
        personas.load_personas() or personas._personas.update(chat={})
        verify_dispatch_registry(); loader.verify(personas.persona_ids())

        bad = run(execute_mcp_tool("part_lookup", {}))
        assert "invalid arguments" in bad["error"] and "part_no" in bad["error"], bad
        good = run(execute_mcp_tool("part_lookup", {"part_no": "a-100"}))
        assert good == {"part": "A-100", "stock": 3}, good

        import chat_service as cs
        names = [t["function"]["name"] for t in cs._openai_tools_schema(None)]
        assert "part_lookup" in names and set(names) == set(CORE_TOOLS) | {"part_lookup"}
        import capabilities
        assert "part_lookup: Look up a part by its number" in capabilities.build_capabilities_block()
        from mcp.context import current_user_email
        current_user_email.set("u7")
        after = run(hooks.dispatch_post_tool_use("part_lookup", {}, good, 1))
        assert after["source"] == "sample stock list" and after["for_user"] == "u7", after
        assert run(hooks.dispatch_post_tool_use("web_search", {}, {"x": 1}, 1)) == {"x": 1}
        assert munin_ext.caller() == munin_ext.Caller(user_id="u7", conversation_id=None)

        import router, numpy as np
        idx = router.RouterIndex.from_file(lambda q: np.ones((len(q), 3)))
        assert idx.queries[-1] == "how many A-100 are in stock"
        print("OK")
    ''', "sample_ext"))


def test_an_extension_tools_files_and_claims_count():
    _ok(_run('''
        loader.load_all()
        import claim_audit, turn_results
        entry = {"name": "part_lookup", "result": {"artifacts": [{"registered_artifact_id": "art_1",
                 "content_type": "text/markdown", "filename": "Part"}]}}
        assert [a["id"] for a in turn_results.artifacts_of(entry)] == ["art_1"]
        assert turn_results.artifacts_of({**entry, "name": "list_artifacts"}) == []
        assert tool_traits.backs("part_lookup", "read") and not tool_traits.backs("part_lookup", "artifact")
        said = "I have updated the draft; the updated draft is now in the side panel."
        assert claim_audit.claimed_actions(said, [entry]) == ["artifact"]
        assert claim_audit.claimed_actions(said, [{"name": "create_artifact", "result": {"id": "a"}}]) == []
        print("OK")
    ''', "sample_ext"))


def test_saving_an_artifact_is_refused_without_a_chat():
    _ok(_run('''
        loader.load_all()
        out = run(execute_mcp_tool("part_lookup", {"part_no": "A-100", "save": True}))
        assert "authenticated user" in out["error"], out
        print("OK")
    ''', "sample_ext"))


def test_tool_search_finds_a_tool_that_is_not_resident():
    files = {"other_ext": TOOL + '''
def register():
    tool(name="torque_table", description="Tightening torque for a screw.")
    tool(name="echo_note", description="Returns a note.", returns_model_text=True)
'''}
    _ok(_run('''
        loader.load_all()
        from mcp.context import current_unlocked_tools
        current_unlocked_tools.set(set())
        found = run(execute_mcp_tool("tool_search", {"query": "torque of a screw"}))
        assert found["matches"][0]["name"] == "torque_table", found
        found = run(execute_mcp_tool("tool_search", {"query": "part stock lookup"}))
        assert "part_lookup" not in [m["name"] for m in found["matches"]], "resident: nothing to unlock"
        import chat_service as cs
        for name, counted in (("torque_table", True), ("echo_note", False)):
            res = {**run(execute_mcp_tool(name, {})), "u": "https://a.example/x"}
            urls = set(); cs._record_tool_result_urls(res, {}, urls, name)
            assert bool(urls) is counted, (name, res)
        print("OK")
    ''', "other_ext,sample_ext", files))


def test_a_disabled_tool_is_not_offered():
    _ok(_run('''
        loader.load_all()
        verify_dispatch_registry()
        assert "part_lookup" not in MCP_TOOLS and "part_lookup" not in tool_traits.resident()
        assert "Unknown tool" in run(execute_mcp_tool("part_lookup", {"part_no": "A-100"}))["error"]
        print("OK")
    ''', "sample_ext", MUNIN_DISABLED_TOOLS="part_lookup"))


def test_limits_of_an_extension_tool_apply():
    files = {"slow_ext": TOOL + '''
import asyncio
async def slow(args): await asyncio.sleep(20)
async def big(args): return {"text": "x" * 5000}
def register():
    tool(name="slow_one", handler=slow, timeout_s=0.2)
    tool(name="big_one", handler=big, max_output=500)
'''}
    _ok(_run('''
        loader.load_all()
        assert run(execute_mcp_tool("slow_one", {}))["timed_out"]
        assert len(json.dumps(run(execute_mcp_tool("big_one", {})))) < 600
        assert tool_traits.effect("slow_one") == "read"
        print("OK")
    ''', "slow_ext", files))


def test_nothing_is_loaded_by_default():
    _ok(_run('''
        n = len(MCP_TOOLS)
        assert loader.load_all() == [] and len(MCP_TOOLS) == n and not tool_traits.resident()
        try:
            munin_ext.register_router_example("x", "chat")
        except munin_ext.ExtensionError as e:
            assert "outside register()" in str(e)
            print("OK")
    '''))


def test_broken_extensions_stop_the_start():
    reg = "\ndef register():\n    "
    _broken(reg + "1 / 0\n", "ZeroDivisionError")
    _broken("import no_such_module\n", "no_such_module")
    _broken("\n", "no plain function register()")
    _broken("async def register(): pass\n", "no plain function register()")
    _broken(reg + "pass\n", "MUNIN_EXT_API", head="")
    for v in ("2.0", "1.1"):
        _broken(f'MUNIN_EXT_API = "{v}"' + reg + "pass\n", f"needs munin_ext {v}")
    _broken("tool()\n" + reg + "pass\n", "outside register()")
    _broken(reg + "tool(); tool()\n", "already exists")
    _broken(reg + "tool(name='web_fetch')\n", "belongs to Munin")
    _broken(reg + "tool(name='get_citations')\n", "belongs to Munin")
    _broken(reg + "tool(name='My-Tool')\n", "lower-case")
    _broken(reg + "tool(input_schema={'type': 'object', 'properties': {'a': {'type': 'intgeer'}}})\n", "not a valid")
    _broken(reg + "tool(input_schema={})\n", "input_schema")
    _broken(reg + "tool(effect='write')\n", "effect must be")
    _broken(reg + "tool(timeout_s=0)\n", "positive")
    _broken(reg + "tool(handler=lambda a: {})\n", "async")
    _broken(reg + "tool(backs_claims=['wrote'])\n", "backs_claims")
    _broken(reg + "munin_ext.register_hook('before', h)\n", "unknown hook kind")
    _broken(reg + "munin_ext.register_hook('stop', print)\n", "hook")


def test_other_mistakes():
    _ok(_run('''
        try: loader.load_all("sample_ext,sample_ext")
        except munin_ext.ExtensionError as e: assert "twice" in str(e)
        else: raise SystemExit("accepted twice")
        try: loader.verify({"research"})
        except munin_ext.ExtensionError as e: assert "unknown profile 'chat'" in str(e)
        else: raise SystemExit("unknown profile accepted")
        print("OK")
    '''))
    _ok(_run('''
        loader.load_all()
        out = run(execute_mcp_tool("my_tool", {}))
        assert "no usable result" in out["error"], out
        print("OK")
    ''', "odd", {"odd": TOOL + "async def h2(args): return 'text'\ndef register(): tool(handler=h2)\n"}))


def test_startup_order():
    """Hooks, extensions, personas, verification: a persona may gate a tool that
    an extension adds, and an extension's hook runs after the core ones."""
    src = (APP / "main.py").read_text()
    src = src[src.index("async def startup():"):]
    marks = ["hooks_pkg.load_all()", "extension_loader.load_all()", "persona_module.load_personas()",
             "verify_dispatch_registry()\n", "extension_loader.verify("]
    at = [src.index(m) for m in marks]
    assert at == sorted(at), dict(zip(marks, at))


def test_external_tools_need_a_preview():
    _broken("""
        def register(): tool(effect="external")
    """, "preview")
    _broken("""
        def p(args): return {}
        def register(): tool(effect="external", preview=p)
    """, "preview")
    _broken("""
        async def p(args): return {}
        def register(): tool(preview=p)
    """, "preview")
    _broken("""
        def register(): tool(effect="workspace", recognises_repeats=True)
    """, "recognises_repeats")


def test_an_external_tool_is_registered_and_does_not_run():
    _ok(_run("""
        loader.load_all()
        verify_dispatch_registry()
        assert MCP_TOOLS["update_stock"]["is_concurrency_safe"] is False
        assert tool_traits.acts_outside("update_stock") and tool_traits.get("update_stock").preview
        import stock_ext
        out = run(execute_mcp_tool("update_stock", {"part_no": "A-100", "stock": 1}))
        assert out["action_refused"] and not stock_ext.CALLS, out
        print("OK")
    """, "stock_ext"))


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"[PASS] {name}")
            except AssertionError as e:
                failed += 1
                print(f"[FAIL] {name}: {e}")
    sys.exit(1 if failed else 0)
