"""`search`, `source` and Deep Research ask and answer as they did before they were taken
apart into tiers and resolvers (ADR 0015, slice E4), and they stand without a paper module.

data/evidence/both.jsonl was made by the code of main at 214e7aa2 with both packs on, and
data/evidence/science.jsonl (Lite) by that of 604a81c9, the version before this slice, which
answers the same as 214e7aa2 with both packs on. For each, its whole tree was exported and
evidence_probe.py run against it:

    git archive 214e7aa2 | tar -x -C /tmp/before     # then in the test image, in backend/retrieval
    MUNIN_PACKS=corpus,science python evidence_probe.py /tmp/before/backend/retrieval both.jsonl

The published results rest on these paths. Whoever changes one of them on purpose makes the
files anew with the new code, reads the difference and says in the commit what changed and
why. With EVIDENCE_FULL=1 the probe writes every call and trace out, for comparing versions.
"""
import ast
import json
import math
import os
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
APP = HERE.parent
sys.path.insert(0, str(APP))

import packs  # noqa: E402

STORED = {"corpus,science": "both", "science": "science"}
GENERAL = ("mcp/tools/search_agent.py", "mcp/tools/source.py", "mcp/tools/evidence_parts.py", "mcp/tools/query_expansion.py",
           "mcp/tools/compare_papers.py", "deep_research_agent.py", "deep_research_manager.py", "search_gather.py")


def _env(mode: str, **env) -> dict:
    drop = ("MUNIN_PACKS", "MUNIN_CORPUS", "MUNIN_DISABLED_TOOLS", "EVIDENCE_FULL")
    base = {k: v for k, v in os.environ.items() if k not in drop}
    return {**base, "PYTHONPATH": str(APP), "PYTHONDONTWRITEBYTECODE": "1", "MUNIN_PACKS": mode, **env}


@cache
def probe(mode: str) -> dict:
    with tempfile.TemporaryDirectory() as d:
        p = subprocess.run([sys.executable, str(HERE / "evidence_probe.py"), str(APP), f"{d}/out.jsonl"], env=_env(mode),
                           cwd=APP, capture_output=True, text=True, timeout=300)
        assert p.returncode == 0, p.stderr[-4000:]
        return {c["case"]: c for c in map(json.loads, Path(d, "out.jsonl").read_text().splitlines())}


@cache
def stored(mode: str) -> dict:
    lines = (HERE / "data" / "evidence" / f"{STORED[mode]}.jsonl").read_text().splitlines()
    return {c["case"]: c for c in map(json.loads, lines)}


def differences(was, now, at="") -> list[str]:
    if isinstance(was, dict) and isinstance(now, dict):
        out = [] if list(was) == list(now) else [f"{at}: fields {list(was)} are now {list(now)}"]
        return out + [d for k in was if k in now for d in differences(was[k], now[k], f"{at}.{k}")]
    if isinstance(was, list) and isinstance(now, list) and len(was) == len(now):
        return [d for i, (a, b) in enumerate(zip(was, now)) for d in differences(a, b, f"{at}[{i}]")]
    if isinstance(was, float) and isinstance(now, (int, float)) and math.isclose(was, now, abs_tol=2e-5):
        return []       # the last digits of a similarity depend on the CPU
    return [] if was == now and type(was) is type(now) else [f"{at}: {was!r} is now {now!r}"]


@pytest.mark.parametrize("mode", STORED)
def test_every_case_is_answered_as_before(mode):
    was, now = stored(mode), probe(mode)
    assert list(was) == list(now) and len(was) > 140
    changed = [f"{name}\n    " + "\n    ".join(differences(was[name], now[name])[:6]) for name in was
               if differences(was[name], now[name])]
    assert not changed, f"{len(changed)} of {len(was)} cases changed:\n" + "\n".join(changed[:12])


def test_the_cases_reach_what_they_are_named_after():
    """So that the comparison does not compare nothing with nothing."""
    c = stored("corpus,science")
    r = {n: v["result"] for n, v in c.items()}
    assert r["search: thin corpus, deep"]["counts"] == {"corpus_paper": 1, "oa_paper": 6, "web": 7}
    assert [h["source_type"] for h in r["search: thin corpus, deep"]["ranked"]] == ["corpus_paper"] + ["oa_paper"] * 4 + ["web"] * 3
    assert not r["search: rich corpus"]["escalated"] and r["search: thin corpus widens"]["escalated"]
    assert r["search: tags of the conversation, empty scope"]["coverage_note"]
    assert [a["grounded"] for a in r["search: read goes on after an abstention"]["answers"]] == [False, True]
    assert r["search: question with an answer in a passage"]["evidence"]
    assert r["search: the tool runs out of time"]["timed_out"] and c["search: semantic scholar hangs"]["ended"] > 30
    outcomes = {v.get("outcome") for v in r.values()}
    assert {"resolved", "not_found", "ambiguous", "extraction_failed", "out_of_scope", "unresolved", "withheld"} <= outcomes
    assert r["source: doi, extract"]["handle"].startswith("ex_") and c["source: doi, extract"]["files"] == 1
    assert ["doi" in a["ref"] for a in r["search: read goes from papers with a file to pages"]["answers"]] == [True, False, False]
    calls = " ".join(c["deep research"]["calls"].values())
    assert "/references" in calls and "1 x GET https://example.org/ilov" in calls and "p22u.pdf" in calls
    assert "POST llm.test screen" in str(c["deep research, few reads, no references"]["calls"])


# -- one pack, and none

def test_web_alone_returns_as_many_hits_as_asked():
    none = probe("none")
    deep = {k: none[f"search: {n}"]["result"] for k, n in
            ((10, "thin corpus, deep"), (30, "more hits than found"), (3, "fewer hits than found"), (1, "one hit"))}
    assert [len(deep[k]["ranked"]) for k in (10, 30, 3, 1)] == [7, 7, 3, 1]
    assert {h["source_type"] for h in deep[10]["ranked"]} == {"web"}
    assert not deep[10]["thin_evidence"] and deep[1]["thin_evidence"]
    # Beside another tier the web keeps its three places.
    assert sum(h["source_type"] == "web" for h in probe("corpus")["search: thin corpus, deep"]["result"]["ranked"]) == 3


@pytest.mark.parametrize("mode", ["none", "corpus"])
def test_compare_reads_pages(mode):
    c = probe(mode)
    pages = c["source: compare, pages only"]["result"]
    assert pages["outcome"] == "resolved" and pages["comparison"].startswith("## Methods") and not pages["failed"]
    assert [p["url"] for p in pages["papers"]] == ["https://example.org/a", "https://example.org/b"]
    mixed = c["source: compare, page and paper"]["result"]
    if mode == "corpus":
        assert [list(p)[0] for p in mixed["papers"]] == ["url", "doi"]
        assert [list(f)[0] for f in mixed["failed"]] == ["doi"]      # not in the corpus
    else:
        assert mixed["comparison"].startswith("Only one document")
        assert [f["ref"] for f in mixed["failed"]] == [{"doi": "10.1234/p1"}, {"doi": "10.1234/p21"}]
        assert all("cannot look up papers" in f["error"] for f in mixed["failed"])


def _python(code: str, mode: str) -> str:
    with tempfile.TemporaryDirectory() as d:
        p = subprocess.run([sys.executable, "-c", code], env=_env(mode, CHATS_DB_PATH=f"{d}/chats.db", AGENT_TRACE_DIR=d),
                           cwd=APP, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr[-3000:]
    return p.stdout.strip().splitlines()[-1]        # the log goes to stdout too


def test_comparing_an_upload_with_a_page():
    out = _python("""
import asyncio, importlib
S = importlib.import_module("mcp.tools.source"); L = importlib.import_module("mcp.tools.llm")
sent = []
async def doc(i, tr): return {"outcome": "resolved", "ref_resolved": {"document_id": i, "title": "notes.txt"}, "full_text": "t", "source": {}}
async def page(u, tr): return {"outcome": "resolved", "ref_resolved": {"url": u, "title": "A page"}, "full_text": "t", "source": {}}
async def ask(text, instruction, max_tokens=0): sent.append((instruction, text)); return {"summary": "- same"}
S._fetch_user_document, S._fetch_and_extract_web, L.llm_summarize = doc, page, ask
r = asyncio.run(S.source([{"document_id": "d1"}, {"url": "https://x.org"}, {"title": "T"}], mode="compare"))
assert [list(p)[0] for p in r["papers"]] == ["document_id", "url"] and r["comparison"] == "- same", r
assert r["failed"][0]["ref"] == {"title": "T"}
assert "Uploaded document: d1" in sent[-1][1] and "URL: https://x.org" in sent[-1][1] and "DOI" not in sent[-1][1]
assert "web pages or uploaded documents" in sent[-1][0]
print("ok")""", "none")
    assert out == "ok"


# -- no paper module

BLOCK = """
import sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name in {names!r}:
            raise ImportError(f"{{name}} must not be imported here")
sys.meta_path.insert(0, Block())
import importlib
for name in ("mcp", "mcp.tools.search_agent", "mcp.tools.source", "mcp.tools.query_expansion", "deep_research_agent",
             "deep_research_manager", "search_gather", "main"):
    importlib.import_module(name)
import asyncio, deep_research_agent
from agent_trace import AgentTrace
from mcp import execute_mcp_tool
from mcp._dispatch import verify_dispatch_registry
verify_dispatch_registry()
web, qe, S = (importlib.import_module(f"mcp.tools.{{n}}") for n in ("web", "query_expansion", "source"))
async def find(**kw): return {{"results": [{{"title": "T", "url": "https://x.org/1", "snippet": "s"}}]}}
async def same(q, n=5): return [q]
async def page(u, tr): return {{"outcome": "resolved", "ref_resolved": {{"url": u, "title": "P"}}, "full_text": "text", "source": {{}}}}
async def llm(*a, **kw): return {{"content": "Answer: 4"}}
web.web_search, qe.expand_queries, S._fetch_and_extract_web, S._vllm_answer = find, same, page, llm
r = asyncio.run(execute_mcp_tool("search", {{"query": "What is X?", "read": 1}}))
assert r["answers"][0]["ref"] == {{"url": "https://x.org/1", "title": "T"}}, r
r = asyncio.run(execute_mcp_tool("source", {{"refs": [{{"doi": "10.1/x"}}]}}))
assert r["outcome"] == "unresolved", r
node = {{"sub_question": "q", "notes": [], "status": "open", "id": "1", "evidence_refs": []}}
asyncio.run(deep_research_agent._resolve(node, "normal", 1, 5, AgentTrace("dr")))
assert node["evidence_refs"][0]["ref"]["url"] == "https://x.org/1", node
print("ok")
"""


def test_without_packs_no_paper_module_is_imported():
    every = set().union(*(p.modules for p in packs.PACKS.values()))
    assert _python(BLOCK.format(names=every), "none") == "ok"


def test_without_packs_web_hits_are_not_looked_up():
    """The answer checks still import bibref (slice E5); the web search does not need it."""
    assert _python("""
import asyncio, sys
from mcp.tools import web
sys.modules["bibref"] = None
hits = [{"url": "https://doi.org/10.1234/p1"}]
asyncio.run(web._attach_bibliographic(hits))
assert hits == [{"url": "https://doi.org/10.1234/p1", "metadata_available": False}], hits
print("ok")""", "none") == "ok"


@pytest.mark.parametrize("on,off", [("corpus", "science"), ("science", "corpus")])
def test_with_one_pack_the_other_is_not_imported(on, off):
    foreign = packs.PACKS[off].modules - packs.PACKS[on].modules
    assert foreign and _python(f"""
import sys, mcp, deep_research_agent
print(sorted(set({sorted(foreign)!r}) & set(sys.modules)), sorted(set({sorted(packs.PACKS[on].modules)!r}) - set(sys.modules) - {{"mcp.tools.read_paper"}}))""",
                                on) == "[] []"


def test_the_general_modules_name_no_paper_module():
    """Also not in a function, where the test above would only see what it runs."""
    paper = {m.rsplit(".", 1)[-1] for p in packs.PACKS.values() for m in p.modules} | {
        "bibref", "citecheck", "scihub", "tag_browse", "labkit_hints", "corpus_routes", "paper_routes"}
    for file in GENERAL:
        for node in ast.walk(ast.parse((APP / file).read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or "", *(a.name for a in node.names)]
            found = {n.rsplit(".", 1)[-1] for n in names} & paper
            assert not found, f"{file}:{node.lineno} imports {found}"


def test_the_modules_of_the_packs_exist():
    for pack in packs.PACKS.values():
        for name in pack.modules:
            assert (APP / (name.replace(".", "/") + ".py")).is_file(), name


# -- one more source is one more registration

TIER = """
import asyncio, importlib
from mcp.tools import evidence_parts as parts
SA, S, web, qe = (importlib.import_module(f"mcp.tools.{n}") for n in ("search_agent", "source", "web", "query_expansion"))
asked = []
def rows(name, out):
    async def f(*a, **kw): asked.append(name); return {"results": out}
    return f
async def same(q, n=5): return [q]
async def no(v, h): return False
async def read(doc_id, tr): asked.append(doc_id); return {"outcome": "withheld", "reason": "x", "ref_resolved": {}}
qe.expand_queries, SA._attach_relevance, S._fetch_user_document = same, no, read
def uploads(ask):
    parts.add_tier(parts.Tier(source_type="upload", name="uploads", trust=-1, first=True, quota=4, scholarly=False, ask=ask,
        normalise=lambda rows, ask: [{"source_type": "upload", **r} for r in rows], ref=lambda h: {"document_id": h["document_id"]}))
def search(**kw): return asyncio.run(SA.search("topic", depth="deep", **kw))
def ids(r): return [h.get("document_id") or h["title"] for h in r["ranked"]]
# Two files of the same name, two without one.
FILES = [{"title": t, "document_id": f"d{i}"} for i, t in enumerate(["report.pdf", "report.pdf", "", None, "x"])]
async def down(ask): raise RuntimeError("store down")
"""


def test_another_tier_needs_only_its_registration():
    """As the user's uploads would be (slice F5), which are not there yet."""
    assert _python(TIER + """
papers = importlib.import_module("mcp.tools.papers")
papers.paper_search = rows("corpus", [{"title": "C", "doi": "10.1/c"}])
papers.semantic_scholar_search = rows("s2", [{"title": "O", "doi": "10.1/o"}])
web.web_search = rows("web", [{"title": f"W{i}", "url": f"https://x.org/{i}"} for i in range(9)])
uploads(rows("uploads", FILES))
r = search(read=1)
assert asked == ["uploads", "corpus", "s2", "web", "d0"], asked
assert ids(r) == ["d0", "d1", "d2", "d3", "C", "O", "W0", "W1", "W2"], r["ranked"]
assert r["counts"] == {"corpus_paper": 1, "oa_paper": 1, "web": 9, "upload": 5}, r["counts"]
uploads(down)
assert ids(search()) == ["C", "O", "W0", "W1", "W2"]
async def broken(**kw): raise RuntimeError("corpus down")
papers.paper_search = broken
try: search()
except RuntimeError as e: assert str(e) == "corpus down"
else: raise AssertionError("an error of the corpus ends the search, as it always did")
print("ok")""", "corpus,science") == "ok"


def test_another_tier_beside_the_web_alone():
    """Without papers the web fills what the other tier leaves, also when that finds nothing."""
    assert _python(TIER + """
web.web_search = rows("web", [{"title": f"W{i}", "url": f"https://x.org/{i}"} for i in range(9)])
uploads(rows("uploads", FILES))
assert ids(search(top_k=10)) == ["d0", "d1", "d2", "d3", *(f"W{i}" for i in range(6))]
for nothing in (rows("uploads", []), down):
    uploads(nothing)
    assert ids(search(top_k=10)) == [f"W{i}" for i in range(9)]
print("ok")""", "none") == "ok"
