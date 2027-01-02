"""What one mode of MUNIN_PACKS offers, as JSON. Run by test_packs.py, one process per mode."""
import asyncio
import importlib
import json
import os
import sys
import tempfile

os.environ["CHATS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "chats.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402
import neo4j  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import capabilities  # noqa: E402
import chat_service  # noqa: E402
import citecheck  # noqa: E402
import corpus_routes  # noqa: E402
import database  # noqa: E402
import deep_research_agent  # noqa: E402
import labkit_hints  # noqa: E402
import main  # noqa: E402
import packs  # noqa: E402
import paper_routes  # noqa: E402
import personas  # noqa: E402
import router  # noqa: E402
import skills  # noqa: E402
import source_ledger  # noqa: E402
from agent_trace import AgentTrace  # noqa: E402
from mcp import execute_mcp_tool, schemas  # noqa: E402
from mcp._dispatch import verify_dispatch_registry  # noqa: E402
from mcp.tools.tool_search import tool_search  # noqa: E402

# By name: mcp.tools exports the tools, and some are called like their module.
faq, papers, query_expansion, s2_citations, search_agent, source, web = (
    importlib.import_module(f"mcp.tools.{n}") for n in
    ("faq", "papers", "query_expansion", "s2_citations", "search_agent", "source", "web"))

run = asyncio.run
out: dict = {"active": packs.active()}
verify_dispatch_registry()
loaded = personas.load_personas()

# -- what the model reads
out["tools"] = list(schemas.MCP_TOOLS)
out["core_tools"] = sorted(schemas.CORE_TOOLS)
out["texts"] = {
    **{f"tool {n}": json.dumps(t, ensure_ascii=False) for n, t in schemas.MCP_TOOLS.items()},
    **{f"note {n}": t for n, t in schemas.MODEL_NOTES.items() if n in schemas.MCP_TOOLS},
    **{f"persona {a}": personas.compose_system_prompt(loaded["chat"], loaded[a]) for a in loaded},
    **{f"suggestions {a}": json.dumps(loaded[a].get("prompt_suggestions"), ensure_ascii=False) for a in loaded},
    "cite rule": source_ledger.CITE_RULE,
    "capabilities": capabilities.build_capabilities_block(),
    **{f"faq {k}": v["answer"] for k, v in faq._load_topics().items()},
    **{f"skill {k}": v.description + v.body for k, v in skills.load_skills().items()},
}
out["faq"] = sorted(faq._load_topics())
out["skills"] = sorted(skills.load_skills())
out["schema"] = {a: [t["function"]["name"] for t in chat_service._openai_tools_schema(loaded[a])] for a in loaded}
with open(router._EXAMPLES_PATH, encoding="utf-8") as f:
    out["profiles"] = sorted({e["profile"] for e in json.load(f)["examples"]})
out["personas"] = sorted(loaded)

# -- calling a tool by its name
every = sorted(set().union(*(p.tools for p in packs.PACKS.values())))
out["call"] = {n: str(run(execute_mcp_tool(n, {})).get("error")) for n in every}
out["found"] = {n: [m["name"] for m in run(tool_search(n)).get("matches", [])] for n in every}

# -- routes
client = TestClient(main.app, raise_server_exceptions=False)
if "corpus" not in out["active"]:
    out["routes"] = {}
    for module in (corpus_routes, paper_routes):
        for r in module.router.routes:
            method = sorted(r.methods)[0]
            answer = client.request(method, r.path.replace(":path", "").replace("{", "").replace("}", ""))
            out["routes"][f"{method} {r.path}"] = [answer.status_code, answer.json()]
out["mcp"] = client.get("/mcp/tools").json()
out["mcp_call"] = {n: client.post("/mcp/call", json={"name": n, "arguments": {}}).json() for n in every}
facts = client.get("/api/system")
out["system"] = facts.json().get("packs") if facts.status_code == 200 else facts.text[:300]
out["openapi"] = len(main.app.openapi()["paths"])

# -- the general tools, with every way out replaced by a recorder
asked: list = []


def answering(name, result):
    async def fake(*a, **kw):
        asked.append(name)
        return result
    return fake


WEB = [{"title": f"Page {i}", "url": f"https://example.org/{i}", "snippet": "text"} for i in range(5)]
real_web_search = web.web_search
papers.paper_search = answering("corpus", {"results": []})
papers.semantic_scholar_search = answering("s2", {"results": []})
web.web_search = answering("web", {"results": WEB})
s2_citations.s2_get_references = answering("references", {"references": []})
papers._paper_lookup_local = lambda doi: asked.append("local") or None
papers._paper_lookup_semantic_scholar = answering("s2", None)
papers._paper_lookup_crossref = answering("crossref", None)
source._fetch_and_extract_web = answering("page", {"outcome": "unresolved", "reason": "test"})
if "corpus" in out["active"]:
    sys.modules["mcp.tools.corpus_parts"]._mode_evidence = answering("evidence", {"evidence": []})


async def no_expand(q, n=5):
    return [q]


async def no_score(variants, hits):
    return False


query_expansion.expand_queries = no_expand
search_agent._attach_relevance = no_score


def record(name, coro):
    asked.clear()
    result = run(coro)
    if isinstance(result, dict):
        result.pop("trace", None)       # has a new id every time
    out["general"][name] = {"asked": list(asked), "result": result}


out["general"] = {}
record("search", search_agent.search("What is the yield of X?", filters={"tags": [{"kind": "group", "value": "x"}]}))
record("source doi", source.source([{"doi": "10.1/x"}]))
record("source doi url", source.source([{"url": "https://doi.org/10.1234/x"}]))
record("source title", source.source([{"title": "Some paper"}]))
record("source url", source.source([{"url": "https://example.org/a"}]))
record("source evidence", source.source([], mode="evidence", question="q"))
record("source compare", source.source([{"doi": "10.1/x"}], mode="compare"))
record("source compare pages", source.source([{"url": "https://example.org/a"}, {"url": "https://example.org/b"}], mode="compare"))
record("snowball", deep_research_agent._snowball(
    {"sub_question": "q", "notes": [], "status": "open", "id": "1", "evidence_refs": []}, [{"ref": {"doi": "10.1/x"}}], 1, 1,
    AgentTrace("dr"), None))


async def keep_all(question, candidates, keep, tr):
    return candidates


deep_research_agent._screen = keep_all
web.web_search = answering("web", {"results": [
    {"title": "A", "url": "https://doi.org/10.1234/x", "doi": "10.1234/x", "snippet": "text"}]})
node = {"sub_question": "q", "notes": [], "status": "open", "id": "1", "evidence_refs": []}
record("deep research web hit with doi", deep_research_agent._resolve(node, "normal", 1, 1, AgentTrace("dr")))

# web_search and web_fetch themselves, over a network that answers from here
HITS = [{"title": "A", "url": "https://doi.org/10.1234/x", "content": "s"},
        {"title": "B", "url": "https://pubmed.ncbi.nlm.nih.gov/23274277/", "content": "s"},
        {"title": "C", "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC2098716/", "content": "s"}]
search_down = False


def network(request):
    asked.append(request.url.host)
    if request.url.host == "127.0.0.1":
        if search_down:
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={"results": HITS, "unresponsive_engines": []})
    return httpx.Response(403)


class Client(httpx.AsyncClient):
    def __init__(self, **kw):
        super().__init__(transport=httpx.MockTransport(network))


httpx.AsyncClient = web.guarded_client = Client
web.unknown_address = lambda url: None
record("web_search", real_web_search(queries=["x"]))
record("web_fetch blocked", web.web_fetch_content("https://blocked.example/a"))
search_down = True
record("web_search down", real_web_search(queries=["x"]))

# -- hooks and connections
out["citecheck"] = citecheck.mode()
out["labkit"] = [labkit_hints.upload_hint("a.dsc", b"", ["inputs/a.dsc"]),
                 labkit_hints.HintState().hint_for("c", "from scipy.optimize import curve_fit\nvmax=1\ncurve_fit(f,x,y)")]
looked_up: list = []


async def lookup(doi, client):
    looked_up.append(doi)
    return "missing", None


citecheck.lookup = lookup
ledger = source_ledger.Ledger.__new__(source_ledger.Ledger)
ledger.entries = {"S1": type("E", (), {"record": {"doi": "10.1/x"}, "dirty": False})()}
if chat_service.science_checks:
    run(chat_service.science_checks.enrich(ledger, ["S1"]))
out["enriched"] = looked_up
database.NEO4J_PASSWORD = "x"
tried: list = []
neo4j.GraphDatabase = type("G", (), {"driver": staticmethod(lambda *a, **k: tried.append(1))})
database._neo4j = None
try:
    database.get_neo4j()
except Exception:
    pass
out["neo4j_tried"] = bool(tried)
json.dump(out, open(sys.argv[1], "w"), default=str)
