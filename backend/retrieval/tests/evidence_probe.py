"""What `search`, `source` and Deep Research ask for and answer, over a made-up world.

Run by test_evidence_unchanged.py, one process per pack mode, and by hand to make the
stored expectations (see there):

    python evidence_probe.py <folder with main.py> <out.jsonl> [case ...]

With EVIDENCE_FULL=1 every call, trace and file is written out instead of hashed: run it for
two versions and compare the files when a case differs.

The folder may be an older version of the service, so nothing newer may be imported here.
Everything is replaced at the outer edge only: the HTTP transport, DNS, Qdrant, Neo4j, the
encoder, PDF parsing and the store of uploads. So the same file fits before and after a
refactoring. Each of them writes down what it was asked and when. The clock is the event
loop's own and jumps to the next timer, so times are exact and nothing really waits.
"""
import asyncio
import hashlib
import importlib
import json
import math
import os
import re
import shutil
import socket
import sys
import tempfile
import time
import types
import uuid
import zlib
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace as NS

APP, OUT, ONLY = os.path.abspath(sys.argv[1]), sys.argv[2], sys.argv[3:]
FULL = os.environ.get("EVIDENCE_FULL") == "1"
TMP = tempfile.mkdtemp(prefix="evidence-")
DIRS = {"PAPERS_PDF_DIR": "pdf", "PAPERS_CACHE_DIR": "cache", "AGENT_EXTRACT_DIR": "extract",
        "AGENT_TRACE_DIR": "traces", "DEEP_RESEARCH_DIR": "dr", "USER_DOCS_DIR": "docs",
        "USER_DOCS_PARSED_DIR": "parsed"}
for _var, _name in DIRS.items():
    os.environ[_var] = os.path.join(TMP, _name)
    os.makedirs(os.environ[_var], exist_ok=True)
os.environ.update(
    CHATS_DB_PATH=os.path.join(TMP, "chats.db"), SEARXNG_URL="http://searx.test", LLM_BASE_URL="http://llm.test",
    BRAVE_API_KEY="k", SEMANTIC_SCHOLAR_API_KEY="", OPENALEX_API_KEY="", UNPAYWALL_EMAIL="probe@example.org",
    PAPER_ENCODER="bge-large", PAPERS_COLLECTION="papers_bge", MUNIN_PUBLIC_URL="https://munin.test")
sys.path.insert(0, APP)

import httpx  # noqa: E402

LOG: list = []          # of the current case
WORLD: dict = {}        # what is broken or slow in the current case
CASES: dict = {}


def short(value):
    """Long texts as their start and a hash: enough to compare, small enough to keep."""
    if isinstance(value, str):
        value = value.replace(TMP, "<tmp>")
        if len(value) > 110:
            return f"{value[:50]}... [{len(value)} {hashlib.sha1(value.encode()).hexdigest()[:10]}]"
        return value
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {str(k): short(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [short(v) for v in value]
    return value if value is None or isinstance(value, (int, bool)) else short(str(value))


# -- the clock -----------------------------------------------------------------

class Loop(asyncio.SelectorEventLoop):
    def __init__(self):
        super().__init__()
        self.now = 1000.0
        select = self._selector.select

        def jump(timeout=None):
            if timeout is None:
                raise RuntimeError("everything waits and no timer is set")
            self.now += max(timeout, 0)
            return select(0)
        self._selector.select = jump

    def time(self):
        return self.now


class Inline(ThreadPoolExecutor):
    """Runs at once: work in threads takes no time and keeps its order."""
    def submit(self, fn, /, *a, **kw):
        f = Future()
        try:
            f.set_result(fn(*a, **kw))
        except BaseException as e:  # noqa: BLE001
            f.set_exception(e)
        return f


LOOP = Loop()
LOOP.set_default_executor(Inline())
time.time = lambda: 1_700_000_000 + LOOP.now
time.monotonic = lambda: LOOP.now
START = [0.0]
_ids = [0]


def _uuid4():
    _ids[0] += 1
    return uuid.UUID(int=(_ids[0] << 96) | _ids[0])


uuid.uuid4 = _uuid4


def note(what, **fields):
    LOG.append({"at": round(LOOP.now - START[0], 4), "call": what, **short(fields)})


# -- the world -----------------------------------------------------------------

def paper(n, title, abstract, **kw):
    return {"doi": f"10.1234/p{n}", "title": title, "abstract": abstract, "year": 2010 + n,
            "authors": [f"A{n} One", f"B{n} Two"], "journal": "J Test", **kw}


TAG = {"contributors": [{"username": "zoe", "display_name": "Zoe", "group_slug": "zeitler", "group_display_name": "Z Lab"}]}
LOCAL = [
    paper(1, "Kinase inhibitor partitioning in lipid membranes", "Kinase inhibitor membrane partitioning measured in lipid bilayers", **TAG),
    paper(2, "Membrane partitioning of kinase inhibitor drugs", "Partitioning of a kinase inhibitor between membrane and water"),
    paper(3, "Simulation of kinase inhibitor membrane binding", "A kinase inhibitor in a membrane, partitioning by simulation", **TAG),
    paper(4, "Kinase inhibitor and membrane cholesterol", "Cholesterol changes kinase inhibitor partitioning in the membrane", topic_slug="lipids", topic_label="Lipids"),
    paper(5, "Flavin photocycle of the iLOV protein", "The iLOV flavin protein and its extinction coefficient at 450 nm"),
    paper(6, "Polymer crystallization kinetics", "Crystallization of polymers under shear"),
    paper(7, "Scanned report on starch granules", "Starch granules in a scanned report"),
    paper(8, "Starch granules without abstract", ""),
]
S2 = [
    paper(21, "iLOV flavin protein engineering", "Engineering the iLOV flavin protein, extinction and brightness", oa="https://repo.example.org/p21.pdf", cites=40, tldr="They made iLOV brighter."),
    paper(22, "Extinction coefficient of flavin proteins", "Measured extinction coefficient values of iLOV and other flavin proteins", cites=300),
    paper(23, "A famous review of everything", "Broad overview", cites=90000),
    {**paper(5, "Flavin photocycle of the iLOV protein", "The iLOV flavin protein and its extinction coefficient at 450 nm"), "oa": "https://repo.example.org/p5.pdf", "cites": 12},
    {**paper(24, "Kinase inhibitor partitioning into membranes of cells", "Kinase inhibitor membrane partitioning in cells"), "oa": "https://publisher.example.org/p24.pdf", "cites": 5},
    {**paper(25, "Preprint on iLOV flavin lifetime", "Lifetime and extinction of the iLOV flavin protein"), "doi": "10.48550/arXiv.2401.00001", "cites": 1},
    {**paper(26, "iLOV flavin protein tags in bacteria", "iLOV flavin protein extinction in bacteria"), "doi": "", "cites": 2},
    paper(27, "iLOV flavin protein oxygen independence", "The iLOV flavin protein needs no oxygen, extinction unchanged", cites=7),
]
REGISTRY = [paper(31, "Only in the registry", "<jats:p>A registry abstract about buried surface area</jats:p>"), paper(32, "Registry without abstract", "")]
WEB = [
    ("https://example.org/ilov", "iLOV flavin protein facts", "iLOV flavin protein extinction coefficient explained"),
    ("https://example.org/ilov2", "iLOV flavin protein blog", "the extinction coefficient of the iLOV flavin protein"),
    ("https://example.org/ilov3", "iLOV flavin protein shop", "buy iLOV flavin protein extinction standards"),
    ("https://example.org/ilov4", "iLOV flavin protein list", "extinction list with iLOV flavin protein"),
    ("https://example.org/ilov5", "iLOV flavin protein wiki", "wiki on iLOV flavin protein extinction"),
    ("https://doi.org/10.1234/p21", "iLOV flavin protein engineering", "Engineering the iLOV flavin protein"),
    ("https://pubmed.ncbi.nlm.nih.gov/23274277/", "Flavin protein iLOV in cells", "iLOV flavin protein extinction in cells"),
    ("https://example.org/vertrag", "Drittmittelvertrag an der Universität", "Ein Drittmittelvertrag regelt die Forschung an der Universität"),
    ("https://example.org/antrag", "Antrag für Drittmittel", "Wie man einen Antrag auf Drittmittel an der Universität stellt"),
    ("https://example.org/shop", "Cheap shoes", "Shoes and boots"),
]
LONG = " ".join(f"Sentence {i} about the sample and its handling in the laboratory." for i in range(12))
ANSWER = "The extinction coefficient is 14,800 M-1 cm-1 in buffer."
PAGES = {
    "https://example.org/ilov": f"{ANSWER} {LONG}", "https://example.org/ilov2": f"Nothing measured here. {LONG}",
    "https://example.org/a": f"A page on membranes. The uptake was 37% in cells. {LONG}",
    "https://example.org/b": f"B page on membranes. The uptake was 12% in cells. {LONG}",
    "https://example.org/vertrag": f"Der Vertrag braucht eine Unterschrift. {LONG}",
    "https://example.org/short": "Too short.", "https://doi.org/10.1234/p21": f"Landing page. {LONG}",
}
PDFS = {"p1": f"The partition coefficient was 42% here. {LONG}", "p2": f"We saw 17% in the membrane. {LONG}", "p3": f"Nothing measured. {LONG}",
        "p4": f"Cholesterol lowers uptake by 12%. {LONG}", "p5": f"{ANSWER} {LONG}", "p6": "Long text. " * 14000, "p7": "", "p8": "x",
        "p21": f"{ANSWER} {LONG}", "p22u": f"We measured 12,500 M-1 cm-1. {LONG}", "p24": f"Cells took up 55%. {LONG}", "p9": f"cached {LONG}"}
for _n in (1, 2, 3, 4, 5, 6, 7, 8):
    with open(os.path.join(TMP, "pdf", f"doi_10.1234_p{_n}.pdf"), "wb") as _f:
        _f.write(b"%PDF-" + f"p{_n}".encode())
CHUNKS = [dict(chunk_text=PDFS[f"p{n}"][:300], doi=f"10.1234/p{n}", paper_id=f"id{n}", title=LOCAL[n - 1]["title"], authors=LOCAL[n - 1]["authors"],
               year=2010 + n, journal="J Test", chunk_index=i, total_chunks=3, **(TAG if n in (1, 3) else {})) for n in range(1, 6) for i in range(3)]
CHUNKS += [dict(chunk_text="No locator: extinction coefficient iLOV", doi=None, paper_id=None, title="?", chunk_index=0),
           dict(chunk_text="No index: extinction coefficient iLOV", doi="10.1234/p5x", paper_id="x", title="?")]


# -- encoder and index ---------------------------------------------------------

import numpy as np  # noqa: E402

COMMON = frozenset("represent this sentence for searching relevant passages the of a an in on and is what to by its from with how do does der die das".split())


def vector(text):
    v = np.zeros(8193, dtype="float64")
    for w in re.findall(r"\w+", text.lower()):
        if w not in COMMON:
            v[1 + zlib.crc32(w.encode()) % 8192] += 1
    n = np.linalg.norm(v)
    v = v / n * math.sqrt(0.5) if n else v
    # Two texts are never equally near, so the order does not hang on the last bit of a sum.
    v[0] = math.sqrt(0.5) * (1 - zlib.crc32(text.encode()) % 997 * 3e-5)
    return v


class Encoder:
    def encode(self, texts, **kw):
        if WORLD.get("encoder") == "broken":
            raise RuntimeError("encoder broken")
        note("encode", texts=texts if isinstance(texts, str) else " | ".join([str(len(texts)), *texts]), **kw)
        return vector(texts) if isinstance(texts, str) else np.array([vector(t) for t in texts])


def _values(payload, key):
    at = [payload]
    for part in key.split("."):
        name = part.removesuffix("[]")
        at = [d.get(name) for d in at if isinstance(d, dict) and d.get(name) is not None]
        at = [x for v in at for x in (v if isinstance(v, list) else [v])]
    return at


def _passes(payload, where):
    for c in (getattr(where, "must", None) or []):
        m = c.match
        wanted = m.any if hasattr(m, "any") else [m.value]
        if not set(wanted) & set(_values(payload, c.key)):
            return False
    return True


class Qdrant:
    def get_collection(self, name):
        note("qdrant collection", name=name)
        if WORLD.get("chunks") == "missing":
            raise RuntimeError("no such collection")
        return object()

    def query_points(self, collection_name, query, limit, query_filter=None, **kw):
        note("qdrant query", collection=collection_name, limit=limit, vector=hashlib.sha1(json.dumps([round(x, 5) for x in query]).encode()).hexdigest()[:10],
             filter=query_filter.model_dump(exclude_none=True) if query_filter is not None else None, **kw)
        if WORLD.get("qdrant") == "broken":
            raise RuntimeError("qdrant broken")
        rows = CHUNKS if collection_name == "papers_chunks" else LOCAL
        hits = [NS(score=float(np.dot(vector((r.get("chunk_text") or f"{r['title']} {r['abstract']}")), np.array(query))), payload=r)
                for r in rows if _passes(r, query_filter)]
        hits = [h for h in hits if h.score > (0.53 if rows is CHUNKS else 0.57)]
        return NS(points=sorted(hits, key=lambda h: -h.score)[:limit])

    def scroll(self, collection_name, scroll_filter=None, limit=10, **kw):
        note("qdrant scroll", collection=collection_name, filter=scroll_filter.model_dump(exclude_none=True))
        return [NS(payload=r) for r in LOCAL if _passes(r, scroll_filter)][:limit], None


# -- the model -----------------------------------------------------------------

def chat(body):
    """The kind of request, seconds and text of the reply. By the system prompt's own words."""
    system, user = body["messages"][0]["content"], body["messages"][-1]["content"]

    def line(start):
        return next((x[len(start):].strip() for x in user.splitlines() if x.startswith(start)), "")
    if system.startswith("You are a search query expansion"):
        base = line("Base query:")
        return "expand", 1.0, json.dumps([f"{base} measured", f"{base} review", f"properties of {base}", base.upper()])
    if system.startswith("You score passages"):
        n = len(re.findall(r"^\[\d+\]", user, re.M))
        texts = re.split(r"^\[\d+\] ", user, flags=re.M)[1:]
        return "judge", 2.0, "\n".join(f"{i + 1}: {9 if 'coefficient is' in texts[i] else 3} because" for i in range(n))
    if system.startswith("You decide whether"):
        return "triage", 0.5, "NO" if "Nothing measured" in user else "YES"
    found = re.search(r"[^.]*?\b\d[\d,]*(?:%| M-1)[^.]*\.", user.split("Question:")[0])
    fact = found.group(0).split("\n")[-1].strip() if found else ""
    if system.startswith("You extract the DISTINCT"):
        return "findings", 6.0, "<think>[x]</think>" + json.dumps([{"claim": f"Finding: {fact}", "quote": fact}, {"claim": "A second finding without number"}] if fact else [])
    if system.startswith("You extract structured"):
        return "extract", 4.0, "Here: " + json.dumps({"schema": ["what", "quote"], "rows": [{"what": i, "quote": fact} for i in range(7)]})
    if system.startswith("You are a research assistant"):
        return "answer", 5.0, f'Reasoning.\nAnswer: {fact}\nQuote: "{fact}"' if fact else "Answer: INSUFFICIENT\nQuote: NONE"
    if system.startswith("You are a concise summariser"):
        kind = "comparison" if "side by side" in user else "findings" if "bullet list" in user else "summary"
        return kind, 3.0, {"comparison": "## Methods\nBoth.", "findings": "- one finding\n2. second finding\nno bullet"}.get(kind, f"Summary of: {user[-60:]}")
    if system.startswith("You are a research planner"):
        return "plan", 2.0, json.dumps({"sub_questions": ["kinase inhibitor membrane partitioning", "iLOV flavin protein extinction coefficient",
                                                         "unicorn husbandry"]})
    if system.startswith("You screen candidate"):
        n = len(re.findall(r"^\[\d+\]", user, re.M))
        return "screen", 1.5, json.dumps([i for i in range(n) if i != 1])
    return "write", 2.5, f"Text for {hashlib.sha1((system + user).encode()).hexdigest()[:8]}"


# -- the network ---------------------------------------------------------------

def _overlap(q, text):
    return len(set(re.findall(r"\w+", q.lower())) & set(re.findall(r"\w+", text.lower())) - COMMON)


def _find(q, rows, text, limit, least=2):
    hits = [(-_overlap(q, text(r)), i, r) for i, r in enumerate(rows) if _overlap(q, text(r)) >= least]
    return [r for _, _, r in sorted(hits, key=lambda h: h[:2])][:limit]


def s2_row(p):
    return {"paperId": "s2" + p["title"][:6], "title": p["title"], "year": p["year"], "abstract": p["abstract"], "citationCount": p.get("cites", 0),
            "authors": [{"name": a} for a in p["authors"]], "externalIds": {"DOI": p["doi"]} if p["doi"] else {}, "journal": {"name": p["journal"]},
            "tldr": {"text": p["tldr"]} if p.get("tldr") else None, "openAccessPdf": {"url": p["oa"]} if p.get("oa") else None}


def answer(request):
    """(seconds, response) for one request."""
    host, path, q = request.url.host, request.url.path, dict(request.url.params)
    ok = lambda data, s=0.4: (s, httpx.Response(200, json=data))  # noqa: E731
    if host == "llm.test":
        kind, seconds, text = chat(json.loads(request.content))
        note_kind[0] = kind
        how = WORLD.get("llm", {}).get(kind, WORLD.get("llm", {}).get("all"))
        if how == 500:
            return 0.2, httpx.Response(500, text="model down")
        if how == "hang":
            return 1e9, None
        if how is not None:
            text = how
        return seconds, httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 7}, "model": "m"})
    if host == "searx.test":
        rows = _find(q["q"], WEB, lambda w: f"{w[1]} {w[2]}", 10)
        return ok({"results": [{"url": u, "title": t, "content": c, "engine": "e"} for u, t, c in rows], "unresponsive_engines": [["bing", "CAPTCHA"]]}, 1.2)
    if host == "api.search.brave.com":
        rows = _find(q["q"], WEB[::-1], lambda w: f"{w[1]} {w[2]}", 3)
        return ok({"web": {"results": [{"url": u, "title": t, "description": c} for u, t, c in rows]}}, 0.3)
    if host == "api.semanticscholar.org":
        if path.endswith("/paper/search"):
            return ok({"data": [s2_row(p) for p in _find(q["query"], S2, lambda p: f"{p['title']} {p['abstract']}", int(q["limit"]))]}, 0.9)
        doi = path.split("DOI:")[1]
        if doi.endswith("/references"):
            doi = doi.removesuffix("/references")
            return ok({"data": [{"citedPaper": s2_row(p)} for p in (S2[0], S2[1], LOCAL[3], S2[4], LOCAL[3])] if "p1" in doi or "p5" in doi else []}, 0.7)
        hit = next((p for p in S2 if p["doi"] and p["doi"].lower() == doi.lower()), None)
        return ok(s2_row(hit), 0.5) if hit else (0.5, httpx.Response(404))
    if host == "api.crossref.org":
        doi = path.removeprefix("/works/")
        hit = next((p for p in REGISTRY if p["doi"] == doi), None)
        return ok({"message": {"title": [hit["title"]], "author": [{"given": "C", "family": "Ref"}], "abstract": hit["abstract"], "issued": {"date-parts": [[2020]]}}}, 0.6) if hit else (0.6, httpx.Response(404))
    if host == "api.openalex.org":
        return ok({"results": [{"id": "W1", "doi": "https://doi.org/10.1234/p22", "title": S2[1]["title"], "publication_year": 2031, "cited_by_count": 3,
                                "authorships": [{"author": {"display_name": "O Alex"}}], "open_access": {"oa_url": None},
                                "abstract_inverted_index": {"iLOV": [0], "flavin": [1], "extinction": [2]}}]}, 0.8)
    if host == "api.unpaywall.org":
        where = {"10.1234/p22": [("publisher", "https://publisher.example.org/p22.pdf"), ("repository", "https://repo.example.org/p22u.pdf")],
                 "10.1234/p24": [("publisher", "https://publisher.example.org/p24.pdf"), ("repository", "https://intern.test/p24.pdf")]}
        locs = where.get(path.removeprefix("/v2/"))
        return ok({"oa_locations": [{"host_type": h, "url_for_pdf": u} for h, u in locs]}, 0.3) if locs else (0.3, httpx.Response(404))
    if host == "eutils.ncbi.nlm.nih.gov":
        return ok({"result": {"23274277": {"uid": "23274277", "title": "Flavin protein iLOV in cells", "authors": [{"name": "Pub M"}], "pubdate": "2013 Jan",
                                            "fulljournalname": "J Pub", "articleids": [{"idtype": "doi", "value": "10.1234/p27"}]}}}, 0.35)
    if host == "repo.example.org":
        name = path.strip("/").removesuffix(".pdf")
        return (2.0, httpx.Response(200, content=b"%PDF-" + name.encode())) if name in PDFS else (1.0, httpx.Response(404))
    if host == "publisher.example.org":
        return 1.0, httpx.Response(200, html="<html>are you human</html>")
    url = str(request.url)
    if url == "https://example.org/blocked":
        return 0.5, httpx.Response(403, headers={"Retry-After": "2"})
    if url == "https://example.org/moved":
        return 0.2, httpx.Response(302, headers={"Location": "https://intern.test/secret"})
    if url == "https://example.org/flaky":
        seen = sum(1 for e in LOG if e["call"].endswith("/flaky"))
        return (0.4, httpx.Response(503)) if seen < 2 else (0.4, httpx.Response(200, html=f"<title>Flaky</title><p>{PAGES['https://example.org/a']}</p>"))
    if url in PAGES:
        return 0.8, httpx.Response(200, html=f"<title>Page {path}</title><p>{PAGES[url]}</p>")
    return 0.4, httpx.Response(404)


note_kind = [""]
TIERS = {"api.semanticscholar.org": "s2", "searx.test": "web", "api.search.brave.com": "web", "api.openalex.org": "openalex",
         "example.org": "pages", "api.unpaywall.org": "unpaywall"}


async def transport(self, request):
    host = request.url.host
    seconds, response = answer(request)
    limits = request.extensions.get("timeout") or {}
    sent = json.loads(request.content) if host == "llm.test" else None
    note(f"{request.method} {host} {note_kind[0]}" if sent else f"{request.method} {request.url}", timeout=limits.get("read"),
         **({"sent": {**sent, "messages": [m["content"] for m in sent["messages"]]}} if sent else
            {"headers": {k: re.sub(r"\d[\d.]*", "N", v) for k, v in request.headers.items() if k in ("user-agent", "accept", "x-api-key")}}))
    how = WORLD.get(TIERS.get(host, ""))
    if how == "down":
        raise httpx.ConnectError("down", request=request)
    if how == "slow":
        seconds = 1e9
    if isinstance(how, int):
        response = httpx.Response(how)
    if limits.get("read") and seconds > limits["read"]:
        await asyncio.sleep(limits["read"])
        raise httpx.ReadTimeout("too slow", request=request)
    await asyncio.sleep(seconds)
    return response


async def _nothing(self, *a):
    return None

httpx.AsyncHTTPTransport.__init__ = lambda self, *a, **kw: None
httpx.AsyncHTTPTransport.__aenter__ = lambda self: asyncio.sleep(0, self)
httpx.AsyncHTTPTransport.__aexit__ = _nothing
httpx.AsyncHTTPTransport.aclose = _nothing
httpx.AsyncHTTPTransport.handle_async_request = transport


def _dns(host, port, *a, **kw):
    if host == "nowhere.test":
        raise socket.gaierror("unknown host")
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5" if host == "intern.test" else "93.184.216.34", port))]


socket.getaddrinfo = _dns
_pages = types.ModuleType("trafilatura")
_pages.extract = lambda html, **kw: note("extract page", **kw) or "\n".join(re.findall(r"<p>(.*?)</p>", html, re.S))
_pages.extract_metadata = lambda html: NS(title=(re.findall(r"<title>(.*?)</title>", html) or [None])[0])
sys.modules["trafilatura"] = _pages

# -- the service, with the rest replaced ---------------------------------------

import database  # noqa: E402

QDRANT, ENCODER = Qdrant(), Encoder()
database.get_qdrant = lambda: None if WORLD.get("qdrant") == "gone" else QDRANT
database.get_paper_encoder = lambda: None if WORLD.get("encoder") == "gone" else ENCODER
database.get_neo4j = lambda: note("neo4j")

import agent_trace  # noqa: E402
import bibref  # noqa: E402
import deep_research_agent  # noqa: E402
import document_access  # noqa: E402
import document_store  # noqa: E402
import docparse  # noqa: E402
import mcp.context as ctx  # noqa: E402
import own_model  # noqa: E402
from mcp import execute_mcp_tool, schemas  # noqa: E402

search_agent, source_mod, web = (sys.modules[f"mcp.tools.{n}"] for n in ("search_agent", "source", "web"))


async def _extract_pdf(data, *a, **kw):
    name = data[5:].decode()
    note("parse pdf", name=name)
    await asyncio.sleep(3.0)
    if WORLD.get("parser") == "broken":
        raise RuntimeError("parser broken")
    return PDFS[name]


async def _own_model():
    return False


async def _parsed(path):
    note("parse upload", path=path)
    with open(path) as f:
        return docparse.Parsed("ok", [docparse.Block(f.read())])

document_store._extract_pdf = _extract_pdf
document_store.parsed = _parsed
own_model.required = _own_model
DOCS = {"doc-txt": "notes.txt", "doc-sheet": "table.xlsx", "doc-empty": "empty.txt"}
for _id, _file in DOCS.items():
    os.makedirs(os.path.join(TMP, "docs", "u", _id), exist_ok=True)
    with open(os.path.join(TMP, "docs", "u", _id, _file), "w") as _f:
        _f.write("" if _id == "doc-empty" else f"My own notes. The yield was 61% today. {LONG}\n" * (1 if _id != "doc-txt" else 40))


async def _model_path(user, doc_id):
    note("upload", user=user, doc=doc_id)
    if doc_id == "doc-hidden":
        raise document_access.Withheld(doc_id, "secret.pdf")
    return os.path.join(TMP, "docs", "u", doc_id, DOCS[doc_id]) if doc_id in DOCS else None


async def _for_model(user, ids):
    note("uploads", user=user, docs=ids)
    return {i: NS(status="withheld" if i == "doc-hidden" else "ok" if i in DOCS else "missing", filename=DOCS.get(i, "secret.pdf"),
                  path=os.path.join(TMP, "docs", "u", i, DOCS[i]) if i in DOCS else None) for i in ids}

document_access.model_path = _model_path
document_access.for_model = _for_model


# -- the cases -----------------------------------------------------------------

def case(name, tool=None, args=None, *, run=None, **around):
    assert name not in CASES, name
    CASES[name] = (run or (lambda: execute_mcp_tool(tool, args)), around)


def search(name, query, around=None, **args):
    case(f"search: {name}", "search", {"query": query, **args}, **(around or {}))


def read(name, refs, around=None, **args):
    case(f"source: {name}", "source", {"refs": refs if isinstance(refs, list) else [refs], **args}, **(around or {}))


RICH, THIN, GERMAN = "kinase inhibitor membrane partitioning", "iLOV flavin protein extinction", "Drittmittelvertrag an der Universität"
ASK = "What is the extinction coefficient of the iLOV flavin protein?"
ZEITLER = [{"kind": "group", "value": "zeitler"}]

search("rich corpus", RICH)
search("rich corpus, deep", RICH, depth="deep")
search("thin corpus widens", THIN)
search("thin corpus, deep", THIN, depth="deep")
search("nothing local or scholarly leads to the web", GERMAN)
search("german, deep, language given", GERMAN, depth="deep", language="de")
search("nothing anywhere", "unicorn husbandry")
search("nothing anywhere, deep asks the web twice", "unicorn husbandry", depth="deep")
search("fewer hits than found", THIN, depth="deep", top_k=3)
search("more hits than found", THIN, depth="deep", top_k=30)
search("one hit", THIN, depth="deep", top_k=1)
search("year filter", THIN, filters={"year": "2020-2024"})
search("tags in the call", RICH, filters={"tags": ZEITLER})
search("tags in the call, no hit in scope", THIN, filters={"tags": ZEITLER})
search("tags in the call, no hit at all", GERMAN, filters={"tags": ZEITLER})
search("tags of the conversation", RICH, dict(tags=ZEITLER))
search("tags of the conversation, empty scope", THIN, dict(tags=[{"kind": "group", "value": "nobody"}]))
search("tags of the conversation switched off by the call", RICH, dict(tags=ZEITLER), filters={"tags": []})
search("topic and person tags", RICH, filters={"tags": [{"kind": "topic", "value": "lipids"}, {"kind": "contributor", "value": "zoe"}]})
for _egress in ("off", "oa_only"):
    search(f"egress {_egress}, thin", THIN, dict(egress=_egress), depth="deep")
    search(f"egress {_egress}, nothing", GERMAN, dict(egress=_egress))
search("question with an answer in a passage", ASK)
search("question, read not needed after a good passage", ASK, read=2)
search("question, passages not built, reads", ASK, dict(world={"chunks": "missing"}), read=2)
search("question, judge unreadable, reads", ASK, dict(world={"llm": {"judge": "no numbers"}}), read=3)
search("question, judge down", ASK, dict(world={"llm": {"judge": 500}}))
search("read stops at the first answer", RICH, read=3)
search("read goes on after an abstention", "Simulation of kinase inhibitor membrane binding", read=3)
search("read where the web is all there is", GERMAN, read=2)
search("read of scholarly hits with and without a pdf", THIN, dict(world={"qdrant": "broken"}), depth="deep", read=3)
search("read goes from papers with a file to pages", THIN, dict(world={"qdrant": "broken", "llm": {"answer": "Answer: INSUFFICIENT"}}), depth="deep", read=3)
search("read fails, the model is down", RICH, dict(world={"llm": {"answer": 500}}), read=2)
search("corpus down", THIN, dict(world={"qdrant": "broken"}))
search("corpus gone", THIN, dict(world={"qdrant": "gone"}), depth="deep")
search("encoder gone", THIN, dict(world={"encoder": "gone"}), depth="deep")
search("encoder broken", THIN, dict(world={"encoder": "broken"}), depth="deep")
search("semantic scholar limited, openalex stands in", THIN, dict(world={"s2": 429}), depth="deep")
search("semantic scholar and openalex down", THIN, dict(world={"s2": "down", "openalex": "down"}), depth="deep")
search("semantic scholar hangs", THIN, dict(world={"s2": "slow"}), depth="deep")
search("web down", THIN, dict(world={"web": "down"}), depth="deep")
search("web hangs", GERMAN, dict(world={"web": "slow"}))
search("all down", THIN, dict(world={"s2": "down", "openalex": "down", "web": "down", "qdrant": "broken"}), depth="deep")
search("no expansion", THIN, dict(world={"llm": {"expand": 500}}), depth="deep")
search("the tool runs out of time", RICH, dict(world={"llm": {"answer": "hang", "summary": "hang"}}), read=3)
search("empty", "  ")
search("long sentence for a keyword search", "How does the iLOV flavin protein compare to other proteins when it comes to extinction and why would that be so?")
case("search: several queries", "search", {"queries": [THIN, "second one", THIN]})
case("search: query and queries", "search", {"query": THIN, "queries": ["another", THIN]})
case("search: no query", "search", {})
case("search: spans", run=lambda: search_agent.search(THIN, depth="deep", spans=True))


def _tier_raises(module, name):
    async def run():
        mod = importlib.import_module(f"mcp.tools.{module}")
        real = getattr(mod, name)

        async def broken(*a, **kw):
            note(f"{name} raises", **kw)
            raise ValueError("broken inside")
        setattr(mod, name, broken)
        try:
            return await execute_mcp_tool("search", {"query": THIN, "depth": "deep"})
        finally:
            setattr(mod, name, real)
    return run


case("search: the corpus tier raises", run=_tier_raises("papers", "paper_search"))
case("search: the scholarly tier raises", run=_tier_raises("papers", "semantic_scholar_search"))
case("search: the web tier raises", run=_tier_raises("web", "web_search"))

P1, P21, P22, P31 = ({"doi": f"10.1234/p{n}"} for n in (1, 21, 22, 31))
read("doi, summary", P1)
read("doi, summary with focus", P1, focus="water")
read("doi, answer", {"doi": "10.1234/p5"}, mode="qa", question=ASK)
read("doi, no answer", {"doi": "10.1234/p3"}, mode="qa", question=ASK)
read("doi, empty answer", P1, dict(world={"llm": {"answer": ""}}), mode="qa", question=ASK)
read("doi, findings", P1, mode="findings", question=RICH)
read("doi, findings, sorted out before", {"doi": "10.1234/p3"}, mode="findings", question=RICH)
read("doi, extract", P1, mode="extract", question="percentages")
read("doi, extract with columns", P1, mode="extract", schema=["what", "quote"])
read("doi, extract unreadable", P1, dict(world={"llm": {"extract": "no json"}}), mode="extract")
read("doi, the model is down", P1, dict(world={"llm": {"all": 500}}), mode="qa", question=ASK)
read("doi, text over the limit", {"doi": "10.1234/p6"}, mode="qa", question=ASK)
read("doi, seen before", P1, dict(seen={"10.1234/P1"}))
read("doi, not seen before", P1, dict(seen={"10.1/other"}), mode="qa", question=ASK)
read("doi, scanned", {"doi": "10.1234/p7"})
read("doi, scanned and no abstract", {"doi": "10.1234/p8"})
read("doi, parser broken", P1, dict(world={"parser": "broken"}))
read("doi, open access by semantic scholar", P21, mode="qa", question=ASK)
read("doi, open access by unpaywall", P22, mode="qa", question=ASK)
read("doi, open access blocked everywhere", {"doi": "10.1234/p24"})
read("doi, unpaywall down", P22, dict(world={"unpaywall": "down"}))
read("doi, in the cache", {"doi": "10.1234/p23"}, dict(cached={"10.1234_p23.pdf": "p9"}))
read("doi, in the cache, curated only", {"doi": "10.1234/p23"}, dict(cached={"10.1234_p23.pdf": "p9"}, scope="curated_only"))
read("doi, in the cache, cache allowed", {"doi": "10.1234/p23"}, dict(cached={"10.1234_p23.pdf": "p9"}, scope="curated+oa_cache"))
read("doi, download out of scope", P21, dict(scope="curated_only"))
read("doi, only in the registry", P31)
read("doi, registry without abstract", {"doi": "10.1234/p32"})
read("doi, nowhere", {"doi": "10.9999/none"})
read("doi, egress off", P21, dict(egress="off"))
read("doi, egress oa_only", P21, dict(egress="oa_only"))
read("doi, upper case and blanks", {"doi": " 10.1234/P1 "})
read("bare doi", "10.1234/p1")
read("blank doi", {"doi": " "})
read("blank doi, title", {"doi": " ", "title": "Polymer crystallization kinetics"})
read("blank doi, address", {"doi": " ", "url": "https://example.org/a"})
read("blank document id, doi", {"document_id": " ", "doi": "10.1234/p1"})
case("source: bare strings", run=lambda: source_mod.source(["see https://doi.org/10.1234/p2"]))
case("source: bare address", run=lambda: source_mod.source(["https://example.org/a"]))
case("source: bare title", run=lambda: source_mod.source(["Polymer crystallization kinetics"]))
case("source: a number", run=lambda: source_mod.source([5]))
read("arxiv", {"arxiv": "2401.00001"})
read("id with doi", {"id": "10.1234/p2"})
read("id without doi", {"id": "abc"})
read("address with doi", {"url": "https://doi.org/10.1234/p21"}, mode="qa", question=ASK)
read("doi and address", {"doi": "10.9999/none", "url": "https://example.org/a"})
read("title, one match", {"title": "Polymer crystallization kinetics"})
read("title, clear match", {"title": "Flavin photocycle of the iLOV protein"}, dict(seen=set()))
read("title, several", {"title": RICH})
read("title, none", {"title": "unicorn husbandry"})
read("title and address", {"title": "Polymer", "url": "https://example.org/a"})
read("title, corpus down", {"title": RICH}, dict(world={"qdrant": "broken"}))
read("page, summary", {"url": "https://example.org/a"})
read("page, answer", {"url": "https://example.org/ilov"}, mode="qa", question=ASK)
read("page, findings", {"url": "https://example.org/a"}, mode="findings", question="uptake")
read("page, extract", {"url": "https://example.org/a"}, mode="extract")
read("page, blocked", {"url": "https://example.org/blocked"})
read("page, gone", {"url": "https://example.org/gone"})
read("page, third try", {"url": "https://example.org/flaky"})
read("page, short", {"url": "https://example.org/short"})
read("page, internal", {"url": "https://intern.test/x"})
read("page, redirect inside", {"url": "https://example.org/moved"})
read("page, no such host", {"url": "https://nowhere.test/x"})
read("page, network down", {"url": "https://example.org/a"}, dict(world={"pages": "down"}))
read("page, egress off", {"url": "https://example.org/a"}, dict(egress="off"))
read("page, unknown address", {"url": "https://example.org/a"}, dict(urls=set()))
read("page, known address", {"url": "https://example.org/a"}, dict(urls={"https://example.org/a"}))
read("upload", {"document_id": "doc-txt"}, dict(user="u@x"), mode="qa", question="yield?")
read("upload, no user", {"document_id": "doc-txt"})
read("upload, spreadsheet", {"document_id": "doc-sheet"}, dict(user="u@x"))
read("upload, withheld", {"document_id": "doc-hidden"}, dict(user="u@x"))
read("upload, missing", {"document_id": "doc-gone"}, dict(user="u@x"))
read("upload, empty", {"document_id": "doc-empty"}, dict(user="u@x"))
read("upload, text", {"document_id": "doc-txt", "start": 50}, dict(user="u@x"), mode="text")
read("upload, text withheld", {"document_id": "doc-hidden"}, dict(user="u@x"), mode="text")
read("text of a paper", P1, mode="text")
read("compare two", [P1, {"doi": "10.1234/p2"}], mode="compare")
read("compare with focus, one missing", [P1, {"doi": "10.9999/none"}, {"arxiv": "2401.00001"}], mode="compare", focus="uptake")
read("compare, one left", [P1, {"doi": "10.9999/none"}], mode="compare")
read("compare, none left", [{"doi": "10.9999/none"}, {"doi": "10.9999/none2"}], mode="compare")
read("compare, page and paper", [{"url": "https://example.org/a"}, P1, P21], mode="compare")
read("compare, pages only", [{"url": "https://example.org/a"}, {"url": "https://example.org/b"}], mode="compare")
read("compare, more than five", [{"doi": f"10.1234/p{n}"} for n in range(1, 8)], mode="compare")
read("compare, the model is down", [P1, P21], dict(world={"llm": {"comparison": 500}}), mode="compare")
read("several refs, the first is read", [P1, P21])
read("no refs", [])
read("empty ref", {})
read("qa without a question", P1, mode="qa")
read("unknown mode", P1, mode="read")
read("the tool runs out of time", P1, dict(world={"llm": {"answer": "hang"}}), mode="qa", question=ASK)
for _name, _args, _around in (
        ("", {}, {}), (" of named papers", {"refs": [{"doi": "10.1234/p5"}, {"title": "x"}]}, {}), (" in the scope of the conversation", {"question": "Which partition coefficient was there?"}, {"tags": ZEITLER}),
        (" of a paper in scope", {"refs": [P1], "question": "Which partition coefficient was there?"}, {"tags": ZEITLER}), (", index missing", {}, {"world": {"chunks": "missing"}}),
        (", nothing found", {"question": "unicorn husbandry"}, {}), (", judge in brackets", {}, {"world": {"llm": {"judge": "[1]: 2 x\n[2]: 8 y"}}}),
        (", index broken", {}, {"world": {"qdrant": "broken"}})):
    case(f"source: evidence{_name}", run=lambda a=_args: source_mod.source(**{"refs": [], "mode": "evidence", "question": ASK, **a}), **_around)


def _deep(question, **kw):
    async def run():
        events = []

        async def progress(event, data):
            events.append([round(LOOP.now - START[0], 4), event, data])
        out = await deep_research_agent.deep_research(question, progress=progress, **kw)
        saved = sorted(os.listdir(os.path.join(TMP, "dr")))
        return {**out, "events": events, "checkpoints": saved}
    return run


case("deep research", run=_deep("How do membranes and light matter?"), urls=set())
case("deep research, few reads, no references", run=_deep("How?", read_cap=2, snowball_reads=0, screen_keep=3))
case("deep research, egress off", run=_deep("How?"), egress="off")
case("deep research, no plan, scholars down", run=_deep("iLOV flavin protein extinction"), world={"llm": {"plan": "no list"}, "s2": "down", "openalex": "down"})


async def one(fn, around):
    for name, var in (("egress", ctx.current_egress), ("scope", ctx.current_corpus_scope), ("tags", ctx.current_query_tags),
                      ("seen", ctx.current_seen_dois), ("urls", ctx.current_search_urls), ("user", ctx.current_user_email)):
        if name in around:
            value = around[name]
            var.set(set(value) if isinstance(value, set) else value)
    try:
        result = await fn()
    except Exception as e:  # noqa: BLE001
        result = {"raised": f"{type(e).__name__}: {e}"}
    bucket = ctx.current_search_urls.get()
    return {"result": result, **({"addresses": sorted(bucket)} if bucket is not None else {})}


def run_case(name):
    fn, around = CASES[name]
    LOG.clear()
    WORLD.clear()
    WORLD.update(around.get("world", {}))
    for folder in ("cache", "traces", "extract", "dr"):
        shutil.rmtree(os.path.join(TMP, folder))
        os.makedirs(os.path.join(TMP, folder))
    for file, key in around.get("cached", {}).items():
        with open(os.path.join(TMP, "cache", file), "wb") as f:
            f.write(b"%PDF-" + key.encode())
    bibref.cache_clear()
    LOOP.now = START[0] = math.ceil(LOOP.now) + 10_000.0
    _ids[0] = 0
    out = LOOP.run_until_complete(one(fn, around))
    traces = [{k: v for k, v in t.items() if k not in ("ts", "timestamp")} for t in agent_trace.read_traces()]
    kept = {f: open(os.path.join(TMP, d, f), "rb").read().decode() for d in ("cache", "extract") for f in sorted(os.listdir(os.path.join(TMP, d)))}
    full = {"case": name, **short(out), "calls": list(LOG), "traces": short(traces), "files": short(kept)}
    if FULL:
        return full
    # Readable: the answer, and who was asked when and how often. The rest (the order within a
    # moment, what was sent, the traces, the files) is in the hash, without the similarities,
    # whose last digits depend on the CPU.
    calls: dict[str, dict] = {}
    for c in LOG:
        at, what = calls.setdefault(f"{c['at']:g}", {}), c["call"].split("?")[0]
        at[what] = at.get(what, 0) + 1
    answer = full["result"]
    if isinstance(answer, dict) and "events" in answer:     # Deep Research: long
        answer = {"document": answer["document"], "citations": answer["citations"],
                  "events": [f"{at:g} {what}" for at, what, _ in answer["events"]]}
    return {**full, "result": answer, "calls": {at: ", ".join(f"{n} x {w}" for w, n in c.items()) for at, c in calls.items()},
            "traces": len(traces), "files": len(kept), "ended": round(LOOP.now - START[0], 4), "all": _hash(full)}


def _hash(value):
    return hashlib.sha1(json.dumps(_exact(value)).encode()).hexdigest()


def _exact(value):
    if isinstance(value, dict):
        return {k: _exact(v) for k, v in value.items() if k != "relevance"}
    return [_exact(v) for v in value] if isinstance(value, list) else value


if __name__ == "__main__":
    asyncio.set_event_loop(LOOP)
    with open(OUT, "w", encoding="utf-8") as f:
        if FULL and not ONLY:
            f.write(json.dumps({"case": "tool schemas", **{n: schemas.MCP_TOOLS[n] for n in ("search", "source")}}, ensure_ascii=False) + "\n")
        for name in ONLY or CASES:
            f.write(json.dumps(run_case(name), ensure_ascii=False) + "\n")
    shutil.rmtree(TMP, ignore_errors=True)
