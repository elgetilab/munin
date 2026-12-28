"""Second English document-search set (fixtures/docsearch_en2): the committed
files, questions and source belong together, and every question has one answer
in this set and the first one together, because both are indexed together."""
import collections
import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest

from munin_bench.docsearch import build, run
from munin_bench.docsearch.score import norm

FIX = build.FIXTURES / "docsearch_en2"


@pytest.fixture(scope="module")
def new():
    return run.load(FIX)   # checks every hash and that files/ and the manifest agree


@pytest.fixture(scope="module")
def old():
    return run.load(build.FIXTURES / "docsearch")


@pytest.fixture(scope="module")
def docs():
    return build.sources("docsearch_en2")


def text(doc) -> str:
    return norm(" ".join(" ".join(v) if kind == "row" else str(v or "") for kind, v in doc["body"]))


def built_text(path: Path) -> str | None:
    """Text of a finished file. None for a scan and, without pypdf, for a PDF."""
    data = path.read_bytes()
    if path.suffix == ".eml":
        import email
        import email.policy
        m = email.message_from_bytes(data, policy=email.policy.default)
        return norm(m["Subject"] + m.get_content())
    if path.suffix == ".pdf":
        try:
            import pypdf
        except ImportError:
            return None
        return norm(" ".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(data)).pages)) or None
    if path.suffix in (".md", ".txt"):
        return norm(data.decode())
    if path.suffix == ".xlsx":   # by hand, so that openpyxl is not needed
        z = zipfile.ZipFile(io.BytesIO(data))
        cells = lambda n: ElementTree.fromstring(z.read(n))   # noqa: E731
        table = "xl/sharedStrings.xml"   # some openpyxl versions write the text into the cells instead
        shared = ["".join(si.itertext()) for si in cells(table)] if table in z.namelist() else []
        out = []
        for n in sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet")):
            for c in cells(n).iter():
                if c.tag.endswith("}c"):
                    v = "".join(c.itertext())
                    out.append(shared[int(v)] if c.get("t") == "s" else v)
        return norm(" ".join(out))
    z = zipfile.ZipFile(io.BytesIO(data))
    parts = [n for n in z.namelist() if n == "word/document.xml" or re.match(r"ppt/slides/slide\d+\.xml", n)]
    return norm(" ".join(" ".join(ElementTree.fromstring(z.read(n)).itertext()) for n in parts))


def test_counts_and_shares(new):
    manifest, questions = new
    per_file = collections.Counter(q["file"] for q in questions)
    assert len(questions) >= 290 and 80 <= len(manifest) <= 100
    assert max(per_file.values()) <= 6 and sum(n > 1 for n in per_file.values()) >= 58
    kind = collections.Counter(q["type"] for q in questions)
    for name, share in {"paraphrase": .36, "exact": .25, "table": .20, "filename": .19}.items():
        assert abs(kind[name] / len(questions) - share) < .03, kind
    assert sum(kind.values()) == sum(kind[k] for k in ("paraphrase", "exact", "table", "filename"))
    assert {q["group"] for q in questions} == {q["query_lang"] for q in questions} == {"en"}
    for q in questions:
        assert (q["page"] is None) == (q["format"] in ("docx", "md", "txt", "eml"))


def test_nothing_clashes_with_the_first_set(new, old):
    manifest, questions = (a + b for a, b in zip(new, old))
    for values in ([m["file"].lower() for m in manifest], [q["id"] for q in questions],
                   [norm(q["query"]) for q in questions]):
        assert [v for v, n in collections.Counter(values).items() if n > 1] == []
    assert all(q["id"].startswith("en2-") for q in new[1])


def test_source_and_files_belong_together(new, docs):
    manifest, questions = new
    assert [d["file"] for d in docs] == [m["file"] for m in manifest], "run build.py docsearch_en2 again"
    want = [(d["file"], q["type"], q["query"], q["quote"]) for d in docs for q in d["questions"]]
    assert want == [(q["file"], q["type"], q["query"], q["quote"]) for q in questions], "run build.py docsearch_en2 again"
    for d in docs:
        found = built_text(FIX / "files" / d["file"])
        if found is None:
            continue
        for kind, v in d["body"]:   # every paragraph, row and heading; a sheet's name is not a cell
            if v and kind != "page" and not (kind == "h" and d["file"].endswith(".xlsx")):
                assert norm(" ".join(v) if kind == "row" else v) in found, (d["file"], v)


def test_each_quote_is_in_its_file_and_in_no_other(new, docs):
    texts = {d["file"]: text(d) for d in docs + build.sources("docsearch")}
    for q in new[1]:
        assert [f for f, t in texts.items() if norm(q["quote"]) in t] == [q["file"]], q["id"]


def test_plain_punctuation():
    for p in (FIX / "source").iterdir():
        assert not set("\u2013\u2014") & set(p.read_text("utf-8")), p.name
