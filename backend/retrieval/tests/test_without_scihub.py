"""Sci-Hub code is one file per side, off unless SCIHUB_ENABLED is set, and everything works
when the file is not there (ADR 0015, slice E3): scihub.py in the retrieval image, which
WITH_SCIHUB=0 leaves out, and crawler_scihub.py beside the paper crawler."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
BACKEND = APP.parent
CRAWLER = BACKEND / "scripts" / "pipeline"
needs_repo = pytest.mark.skipif(not CRAWLER.is_dir(), reason="needs the repository")

SERVICE = """
import asyncio, importlib, json, main
from mcp.schemas import MCP_TOOLS
papers = importlib.import_module("mcp.tools.papers")
papers.get_pdf_path = lambda doi: None
run = asyncio.run
print(json.dumps({"tools": MCP_TOOLS, "paths": sorted(main.app.openapi()["paths"]),
                  "pdf": run(papers.get_paper_pdf("10.1/x")), "many": run(papers.check_papers_availability(["10.1/x"]))}))
"""


def service(folder: Path, flag: str) -> dict:
    env = {**os.environ, "PYTHONPATH": str(folder), "PYTHONDONTWRITEBYTECODE": "1", "SCIHUB_ENABLED": flag}
    p = subprocess.run([sys.executable, "-c", SERVICE], env=env, cwd=folder, capture_output=True, text=True, timeout=180)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.splitlines()[-1])


@pytest.fixture(scope="module")
def without(tmp_path_factory) -> Path:
    """The service as in an image built with WITH_SCIHUB=0."""
    folder = tmp_path_factory.mktemp("app")
    for entry in APP.iterdir():
        if entry.name != "scihub.py":
            (folder / entry.name).symlink_to(entry)
    return folder


def test_the_service_is_the_same_without_the_file(without):
    off = service(APP, "0")
    assert service(without, "0") == off
    assert service(without, "1") == off, "the setting does nothing without the file"
    assert "sci" not in json.dumps([off["pdf"], off["many"]]).lower().replace("scholar", "")
    assert off["tools"]["get_paper_pdf"]["description"].endswith("If not available, suggests where to look for it.")


def test_switched_on_it_is_as_before():
    on, off = service(APP, "1"), service(APP, "0")
    assert on["pdf"]["suggestions"] == {"sci_hub": "https://sci-hub.st/10.1/x", **off["pdf"]["suggestions"]}
    assert on["many"]["not_available"] == [{"doi": "10.1/x", "sci_hub": "https://sci-hub.st/10.1/x"}]
    assert [n for n in on["tools"] if on["tools"][n] != off["tools"][n]] == ["get_paper_pdf"]


@needs_repo
def test_nothing_else_has_the_addresses():
    found = {str(p.relative_to(BACKEND)) for p in BACKEND.rglob("*.py")
             if re.search(r"sci-hub\.[a-z]|wellesu|SCIHUB_ENABLED\"", p.read_text("utf-8")) and "/tests/" not in str(p)}
    assert found == {"retrieval/scihub.py", "scripts/pipeline/crawler_scihub.py"}


@needs_repo
def test_the_image_leaves_it_out_of_every_layer():
    stages = re.split(r"^FROM ", (APP / "Dockerfile").read_text(), flags=re.M)
    final = stages[-1]
    assert "COPY --from=modules /app/ ./" in final and "COPY *.py" not in final.replace("`COPY *.py`", "")
    assert "scihub" not in final.lower()
    modules = next(s for s in stages if s.startswith("python:3.11.14-slim AS modules"))
    assert "COPY *.py ./" in modules and "ARG WITH_SCIHUB=1" in modules and "0) rm scihub.py" in modules


# -- the crawler. Its run is a process of its own, because it reads its settings at import.

CRAWL = """
import json, sys, types
from html.parser import HTMLParser
from pathlib import Path

class Soup(HTMLParser):          # as much of BeautifulSoup as is needed; CI does not have it
    def __init__(self, text, _):
        super().__init__(); self.tags = []; self.feed(text)
    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
    def find(self, tag, want):
        return next((a for t, a in self.tags if t == tag and want.items() <= a.items()), None)
    def find_all(self, tag, href):
        return [a for t, a in self.tags if t == tag and "href" in a]
sys.modules["bs4"] = types.SimpleNamespace(BeautifulSoup=Soup)

import requests
import paper_crawler as pc
pages, asked, status = json.loads(sys.argv[1]), [], []

class Answer:
    def __init__(self, code, text=""):
        self.status_code, self.text = code, text
    def raise_for_status(self):
        if self.status_code >= 400: raise requests.exceptions.HTTPError(self.status_code)
    def iter_content(self, chunk_size):
        yield b"%PDF"

def get(url, **kw):
    asked.append([url, kw["headers"]["User-Agent"]])
    if url.endswith(".pdf"): return Answer(200)
    return Answer(404) if "arxiv.org" in url or not pages else Answer(200, pages.pop(0))
requests.get = get
pc.update_paper_status = lambda *a, **kw: status.append([*a, kw])
pc.PDF_DIR.mkdir(parents=True)
ok = pc.download_paper({"id": 7, "doi": "10.1/x", "arxiv_id": None})
print(json.dumps({"ok": ok, "asked": asked, "status": [s[1] for s in status],
                  "files": [p.name for p in pc.PDF_DIR.iterdir()]}))
"""


def crawl(tmp_path, flag=None, with_file=True, pages=()):
    code = tmp_path / "code"
    code.mkdir()
    (code / "paper_crawler.py").symlink_to(CRAWLER / "paper_crawler.py")
    if with_file:
        (code / "crawler_scihub.py").symlink_to(CRAWLER / "crawler_scihub.py")
    env = {k: v for k, v in os.environ.items() if k != "SCIHUB_ENABLED"}
    env.update(PYTHONPATH=str(code), PYTHONDONTWRITEBYTECODE="1", MUNIN_DATA_DIR=str(tmp_path / "data"),
               MUNIN_BOT_NAME="", ADMIN_EMAIL="me@lab.example", **({} if flag is None else {"SCIHUB_ENABLED": flag}))
    p = subprocess.run([sys.executable, "-c", CRAWL, json.dumps(list(pages))], env=env, capture_output=True, text=True,
                       timeout=60)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.splitlines()[-1])


@needs_repo
@pytest.mark.parametrize("flag,with_file", [(None, True), ("0", True), ("", True), ("1", False), (None, False)])
def test_the_crawler_asks_nobody_unless_switched_on(tmp_path, flag, with_file):
    assert crawl(tmp_path, flag, with_file) == {"ok": False, "asked": [], "status": ["failed"], "files": []}


@needs_repo
def test_the_crawler_switched_on(tmp_path):
    got = crawl(tmp_path, " True ", pages=["<p>nothing</p>", '<iframe id="pdf" src="/a/b.pdf"></iframe>'])
    agent = "MuninCrawler/1.0 (Research Cluster; mailto:me@lab.example)"
    assert got == {"ok": True, "status": ["downloaded"], "files": ["doi_10.1_x.pdf"], "asked": [
        ["https://www.wellesu.com/10.1/x", agent], ["https://sci-hub.st/10.1/x", agent],
        ["https://sci-hub.st/a/b.pdf", agent]]}


@needs_repo
def test_a_broken_file_is_not_taken_for_a_missing_one(tmp_path):
    (tmp_path / "paper_crawler.py").symlink_to(CRAWLER / "paper_crawler.py")
    (tmp_path / "crawler_scihub.py").write_text("import not_installed\n")
    p = subprocess.run([sys.executable, "-c", "import paper_crawler"], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"})
    assert "not_installed" in p.stderr


@needs_repo
def test_lite_and_no_corpus_ask_for_an_image_without_it():
    for name in ("lite.yml", "no-corpus.yml"):
        text = (BACKEND / "docker" / name).read_text()
        assert re.search(r'WITH_SCIHUB: "0"', text) and re.search(r"type: tmpfs\n\s+target: /app/pipeline", text), name
    assert "WITH_SCIHUB" not in (BACKEND / "docker" / "docker-compose.yml").read_text()
