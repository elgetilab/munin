"""Document-search baseline: upload the fixture files with the real code, ask
the questions with the real tool, score the answers.

Runs inside the retrieval image, see run.sh. Qdrant is in memory and uploads
go to a temporary folder, so no production data is read or written. GROBID is
the one service used, as in production; without it PDFs fall back to pypdf and
the scorecard says so.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .score import score_one, slices

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "docsearch"
USER = "u1"
DEPTH = 50   # passages ranked; far more than the model ever asks for


def load() -> tuple[list[dict], list[dict]]:
    manifest = json.loads((FIX / "manifest.json").read_text("utf-8"))
    for m in manifest:
        if hashlib.sha256((FIX / "files" / m["file"]).read_bytes()).hexdigest() != m["sha256"]:
            raise SystemExit(f"{m['file']} differs from manifest.json: rebuild or restore it")
    questions = [json.loads(line) for line in (FIX / "questions.jsonl").read_text("utf-8").splitlines()]
    return manifest, questions


def isolate():
    """Point the retrieval code at an empty in-memory index and a temporary
    folder, before it is used. Returns its document_store module."""
    from qdrant_client import QdrantClient
    tmp = tempfile.mkdtemp(prefix="docsearch-")
    os.environ["USER_DOCS_DIR"] = os.path.join(tmp, "user_docs")
    os.environ["USER_DOCS_OCR_CACHE_DIR"] = os.path.join(tmp, "ocr")
    os.environ["QDRANT_HOST"] = "disabled.invalid"
    import database
    import document_store as ds
    client = QdrantClient(":memory:")
    database._qdrant = client
    ds.get_qdrant = lambda: client
    if not ds.USER_DOCS_DIR.startswith(tmp) or database.get_qdrant() is not client:
        raise SystemExit("could not isolate the document store, refusing to run")
    return ds, client


async def grobid_alive(ds) -> bool:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            return (await c.get(f"{ds.GROBID_URL}/api/isalive")).status_code == 200
    except httpx.HTTPError:
        return False


async def upload_all(ds, manifest) -> list[dict]:
    out = []
    for m in manifest:
        r = await ds.upload_document(m["file"], (FIX / "files" / m["file"]).read_bytes(), USER)
        if r.get("ocr_pending"):   # the upload route does this in the background
            r["ocr"] = await ds.ocr_and_embed(r["document_id"], USER)
            r["chunks"] = r["ocr"].get("chunks", 0)
        out.append({"file": m["file"], "format": m["format"], "status": r["status"],
                    "reason": r.get("reason"), "chunks": r["chunks"]})
    return out


def indexed_chunks(ds, client) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    if not client.collection_exists(ds.USER_DOCS_COLLECTION):
        return out
    points, _ = client.scroll(ds.USER_DOCS_COLLECTION, limit=100_000, with_payload=True)
    for p in points:
        out.setdefault(p.payload["filename"], []).append(p.payload["chunk_text"])
    return out


async def run(ds, client, manifest, questions) -> dict:
    from mcp.context import current_user_email
    from mcp.tools.documents import search_user_docs
    from tool_result import lean_result, truncate_tool_result
    uploads = await upload_all(ds, manifest)
    chunks = indexed_chunks(ds, client)
    current_user_email.set(USER)
    per_query = {}
    for q in questions:
        ranked = await ds.search_user_docs(q["query"], USER, top_k=DEPTH)
        answer = await search_user_docs(query=q["query"])
        if ranked.get("error") or answer.get("error"):
            raise SystemExit(f"search failed: {ranked.get('error') or answer.get('error')}")
        per_query[q["id"]] = score_one(q, ranked["results"], truncate_tool_result(
                                           lean_result("search_user_docs", answer)),
                                       chunks.get(q["file"], []))
    return {"uploads": uploads, "per_query": per_query,
            "passages": sum(len(c) for c in chunks.values())}


def scorecard(result: dict, questions: list[dict], meta: dict) -> dict:
    from ..metrics.bootstrap import single_bootstrap   # needs scipy, a run does not
    pq = result["per_query"]
    metrics = list(next(iter(pq.values())))
    tasks = {}
    for name, ids in slices(questions).items():
        entry = {"n": len(ids), "metrics": {m: single_bootstrap([pq[i][m] for i in ids]) for m in metrics}}
        if name == "all":
            entry["per_query"] = pq
        tasks["docsearch" if name == "all" else f"docsearch {name}"] = {"search_user_docs": entry}
    by_format: dict = {}
    for u in result["uploads"]:
        f = by_format.setdefault(u["format"], {"files": 0, "searchable": 0})
        f["files"] += 1
        f["searchable"] += u["chunks"] > 0
    return {"meta": {**meta, "passages": result["passages"], "files": by_format}, "tasks": tasks}


def markdown(card: dict) -> str:
    m = card["meta"]
    cols = list(card["tasks"]["docsearch"]["search_user_docs"]["metrics"])
    out = [f"# Scorecard: {m['tag']}", "",
           f"- encoder `{m['encoder']}` | git `{m['git_sha']}` | GROBID {'yes' if m['grobid'] else 'NO (pypdf only)'}",
           f"- {m['questions']} questions, {m['passages']} passages | {m['generated_at']}",
           "- searchable files: " + ", ".join(f"{k} {v['searchable']}/{v['files']}" for k, v in m["files"].items()),
           "", "| slice | n | " + " | ".join(cols) + " |", "|---" * (len(cols) + 2) + "|"]
    for name, t in card["tasks"].items():
        e = t["search_user_docs"]
        out.append(f"| {name} | {e['n']} | " + " | ".join(f"{e['metrics'][c]['mean']:.3f}" for c in cols) + " |")
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--out", required=True, help="folder for <date>_<tag>.json and .md")
    ap.add_argument("--git-sha", default="unknown")
    ap.add_argument("--allow-no-grobid", action="store_true")
    a = ap.parse_args()
    manifest, questions = load()
    ds, client = isolate()
    grobid = asyncio.run(grobid_alive(ds))
    if not grobid and not a.allow_no_grobid:
        sys.exit("GROBID does not answer. Production uses it for PDFs; --allow-no-grobid runs without.")
    import database
    if database.get_bge() is None:
        sys.exit("the encoder did not load")
    result = asyncio.run(run(ds, client, manifest, questions))
    now = datetime.now(timezone.utc)
    card = scorecard(result, questions, {
        "tag": a.tag, "generated_at": now.isoformat(), "git_sha": a.git_sha, "track": "docsearch",
        "model": None, "encoder": "bge-base-en-v1.5", "grobid": grobid, "seed": 42,
        "questions": len(questions),
        "fixture_sha256": hashlib.sha256((FIX / "manifest.json").read_bytes()
                                         + (FIX / "questions.jsonl").read_bytes()).hexdigest()})
    base = Path(a.out) / f"{now:%Y-%m-%d}_{a.tag}"
    base.with_suffix(".json").write_text(json.dumps(card, indent=1) + "\n", "utf-8")
    base.with_suffix(".md").write_text(markdown(card), "utf-8")
    print(markdown(card))
    print("not searchable:", ", ".join(u["file"] for u in result["uploads"] if not u["chunks"]))


if __name__ == "__main__":
    main()
