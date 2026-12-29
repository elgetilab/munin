"""Document-search baseline: upload the fixture files with the real code, ask
the questions with the real tool, score the answers.

Runs inside the retrieval image, see run.sh. Qdrant is in memory and uploads
go to a temporary folder, so no production data is read or written. GROBID is
the one service used, as in production; without it PDFs fall back to pypdf and
the scorecard says so.

`--fixtures DIR` runs another folder of files and questions with the same
layout instead of fixtures/docsearch (README.md, "Your own files"). Its path
and file names stay out of the scorecard, and the scorecard must not be
written into this checkout.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import arms, tools_check
from .chunks import cut_report
from .score import norm, score_one, slices

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "docsearch"
FIX2 = FIX.with_name("docsearch_en2")   # more English files and questions, for confirming a choice
REPO = Path(__file__).resolve().parents[4]
USER = "u1"
DEPTH = 50   # passages ranked; far more than the model ever asks for
MANIFEST_KEYS = ("file", "format", "sha256")
QUESTION_KEYS = ("id", "group", "type", "format", "query", "file", "quote")


def problems(manifest, questions, files: set[str], digest) -> list[str]:
    """Everything wrong with a folder, all at once. `files`: the names in
    files/; `digest(name)`: that file's sha256. Pure, so it is unit-tested."""
    out: list[str] = []
    if not isinstance(manifest, list) or not manifest:
        return ["manifest.json: must be a non-empty list of objects"]
    fmt: dict[str, str] = {}
    for i, m in enumerate(manifest, 1):
        where = f"manifest.json entry {i}"
        if not isinstance(m, dict):
            out.append(f"{where}: not an object")
            continue
        missing = [k for k in MANIFEST_KEYS if not isinstance(m.get(k), str) or not m[k].strip()]
        if missing:
            out.append(f"{where}: missing or empty {', '.join(missing)}")
            continue
        name = m["file"]
        if name != Path(name).name or name.startswith("."):
            out.append(f"{where}: file must be a plain name inside files/, got {name!r}")
        elif name in fmt:
            out.append(f"{where}: {name} is listed twice")
        elif name not in files:
            out.append(f"{where}: {name} is not in files/")
        elif digest(name) != m["sha256"]:
            out.append(f"{where}: {name} differs from its sha256: rebuild or restore it")
        fmt.setdefault(name, m["format"])
    for name in sorted(files - set(fmt)):
        out.append(f"files/{name}: not in manifest.json")
    ids: set[str] = set()
    for i, q in enumerate(questions, 1):
        where = f"questions.jsonl line {i}"
        if not isinstance(q, dict):
            out.append(f"{where}: not an object")
            continue
        missing = [k for k in QUESTION_KEYS if not isinstance(q.get(k), str) or not q[k].strip()]
        if missing:
            out.append(f"{where}: missing or empty {', '.join(missing)}")
            continue
        if q["id"] in ids:
            out.append(f"{where}: id {q['id']!r} is used twice")
        ids.add(q["id"])
        if q["file"] not in fmt:
            out.append(f"{where}: file {q['file']!r} is not in manifest.json")
        elif q["format"] != fmt[q["file"]]:
            out.append(f"{where}: format {q['format']!r}, but manifest.json says {fmt[q['file']]!r}")
        if not norm(q["quote"]):
            out.append(f"{where}: quote has no letters or digits, so it would match anything")
    if not questions:
        out.append("questions.jsonl: no questions")
    return out


def load(fix: Path = FIX) -> tuple[list[dict], list[dict]]:
    """Read and check a folder: files/, manifest.json, questions.jsonl."""
    for need in ("files", "manifest.json", "questions.jsonl"):
        if not (fix / need).exists():
            raise SystemExit(f"{fix}: {need} is missing (see the folder layout in README.md)")
    try:
        manifest = json.loads((fix / "manifest.json").read_text("utf-8"))
        questions = [json.loads(line) for line in (fix / "questions.jsonl").read_text("utf-8").split("\n")
                     if line.strip()]
    except ValueError as e:
        raise SystemExit(f"{fix}: manifest.json or questions.jsonl is not valid JSON: {e}") from None
    files = {p.name for p in (fix / "files").iterdir()}
    folders = sorted(name for name in files if not (fix / "files" / name).is_file())
    if folders:
        raise SystemExit("files/ must hold plain files only, not: " + ", ".join(folders))
    found = problems(manifest, questions, files,
                     lambda name: hashlib.sha256((fix / "files" / name).read_bytes()).hexdigest())
    if found:
        raise SystemExit("the folder is not usable:\n  " + "\n  ".join(found))
    return manifest, questions


def joined(into: Path) -> Path:
    """Both committed sets as one folder, so that all files compete in one
    index. The second set's questions get the group "en2": a choice made on the
    first set is confirmed on them alone."""
    (into / "files").mkdir()
    parts = [load(fix) for fix in (FIX, FIX2)]
    for fix, (manifest, _) in zip((FIX, FIX2), parts):
        for m in manifest:
            (into / "files" / m["file"]).symlink_to(fix / "files" / m["file"])
    (into / "manifest.json").write_text(json.dumps(parts[0][0] + parts[1][0]), "utf-8")
    questions = parts[0][1] + [{**q, "group": q["group"] + "2"} for q in parts[1][1]]
    (into / "questions.jsonl").write_text("".join(json.dumps(q) + "\n" for q in questions), "utf-8")
    return into


def fixture_sha256(fix: Path) -> str:
    """Identifies the files and questions: compare only runs where it matches.
    The files enter through their hashes in manifest.json."""
    return hashlib.sha256((fix / "manifest.json").read_bytes()
                          + (fix / "questions.jsonl").read_bytes()).hexdigest()


def encoder_name(path: str, hub_name: str) -> str:
    """The name the model folder gives itself, so arms with different encoders
    do not share one label. A sentence-transformers export keeps it in the
    README's model-index; a plain one may have _name_or_path. Without either
    the label is a hash of the config: the folder's own name says nothing,
    run.sh mounts every model at the same place."""
    folder = Path(path)
    if not any((folder / f).is_file() for f in ("modules.json", "config.json")):
        return hub_name.rsplit("/", 1)[-1]   # database.local_model_or_hub loads the hub model then
    readme = folder / "README.md"
    if readme.is_file():
        m = re.search(r"^model-index:\s*\n\s*-\s*name:\s*(\S+)", readme.read_text("utf-8", "replace"), re.M)
        if m:
            return m.group(1).strip("'\"")
    config = folder / "config.json"
    raw = config.read_bytes() if config.is_file() else (folder / "modules.json").read_bytes()
    try:
        name = json.loads(raw).get("_name_or_path") or ""
    except (ValueError, AttributeError):
        name = ""
    if name and not name.startswith("/"):
        return name.rsplit("/", 1)[-1]
    return f"unnamed-{hashlib.sha256(raw).hexdigest()[:8]}"


def inside_checkout(out: Path) -> bool:
    out = out.resolve()
    return out == REPO or REPO in out.parents


def isolate():
    """Point the retrieval code at an empty in-memory index and a temporary
    folder, before it is used. Returns its document_store module."""
    from qdrant_client import QdrantClient
    tmp = tempfile.mkdtemp(prefix="docsearch-")
    os.environ["USER_DOCS_DIR"] = os.path.join(tmp, "user_docs")
    os.environ["USER_DOCS_OCR_CACHE_DIR"] = os.path.join(tmp, "ocr")
    os.environ["CHATS_DB_PATH"] = os.path.join(tmp, "chats.db")   # document records
    os.environ["QDRANT_HOST"] = "disabled.invalid"
    import chat_store
    import database
    import document_access as da
    import document_store as ds
    client = QdrantClient(":memory:")
    database._qdrant = client
    da.get_qdrant = lambda: client
    if not (da.USER_DOCS_DIR.startswith(tmp) and chat_store.CHATS_DB_PATH.startswith(tmp)
            and database.get_qdrant() is client):
        raise SystemExit("could not isolate the document store, refusing to run")
    return ds, client


async def grobid_alive(ds) -> bool:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            return (await c.get(f"{ds.GROBID_URL}/api/isalive")).status_code == 200
    except httpx.HTTPError:
        return False


async def upload_all(ds, manifest, fix: Path = FIX) -> list[dict]:
    out = []
    for m in manifest:
        r = await ds.upload_document(m["file"], (fix / "files" / m["file"]).read_bytes(), USER)
        if r.get("ocr_pending"):   # the upload route does this in the background
            r["ocr"] = await ds.ocr_and_embed(r["document_id"], USER)
            r["chunks"] = r["ocr"].get("chunks") or r["chunks"]
        out.append({"file": m["file"], "format": m["format"], "status": r["status"],
                    "reason": r.get("reason"), "chunks": r["chunks"]})
    return out


def text_lost(model, arm: arms.Arm, chunks: dict[str, list[str]], manifest: list[dict]) -> dict:
    """How much indexed text lies behind the encoder's limit, by language and format."""
    e = arms.ENCODERS[arm.encoder]
    label = {m["file"]: {"lang": m.get("lang"), "format": m["format"]} for m in manifest}
    return cut_report(model.tokenizer, e.max_tokens, e.passage,
                      [{"text": c, **label[f]} for f, texts in chunks.items() for c in texts])


def indexed_chunks(client) -> dict[str, list[str]]:
    import document_access as da
    out: dict[str, list[str]] = {}
    if not client.collection_exists(da.WRITTEN[0].collection):
        return out
    for p in da.scroll_points():
        out.setdefault(p["filename"], []).append(p["chunk_text"])
    return out


async def run(ds, client, manifest, questions, fix: Path = FIX, tools: bool = False) -> dict:
    from mcp.context import current_user_email
    from mcp.tools.documents import search_user_docs
    from tool_result import lean_result, truncate_tool_result
    uploads = await upload_all(ds, manifest, fix)
    chunks = indexed_chunks(client)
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
    tools_per_query = await tools_check.measure(questions) if tools else None
    import chat_store
    await chat_store.close_db()   # its thread would keep the process alive
    return {"uploads": uploads, "per_query": per_query, "chunks": chunks, "tools": tools_per_query,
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
    ap.add_argument("--fixtures", type=Path, help="another folder with files/, manifest.json and "
                    "questions.jsonl (README.md); the scorecard then goes outside this checkout")
    ap.add_argument("--both-sets", action="store_true", help="the committed files and questions together "
                    "with the second English set (README.md)")
    ap.add_argument("--tools", action="store_true", help="also measure which-file, exact search and reading "
                    "in parts (tools_check.py)")
    g = ap.add_argument_group("arms", "for comparisons (README.md, \"Arms\"); without them the track tests "
                              "what production does with DOC_ENCODER")
    g.add_argument("--encoder", choices=list(arms.ENCODERS), default="bge-base")
    g.add_argument("--chunk-tokens", type=int, default=0, metavar="N", help="chunks of at most N tokens")
    g.add_argument("--keywords", action="store_true", help="merge with a keyword search")
    g.add_argument("--instruction", action="store_true", help="BGE's query instruction")
    a = ap.parse_args()
    if a.instruction and a.encoder != "bge-base":
        ap.error("--instruction is BGE's; the other encoders always get their own prefix")
    if a.chunk_tokens and a.chunk_tokens < 64:
        ap.error("--chunk-tokens: at least 64")
    arm = arms.Arm(a.encoder, a.chunk_tokens, a.keywords, a.instruction)
    if a.fixtures and a.both_sets:
        ap.error("--fixtures or --both-sets, not both")
    fix = joined(Path(tempfile.mkdtemp(prefix="docsearch-sets-"))) if a.both_sets else a.fixtures or FIX
    if a.fixtures and inside_checkout(Path(a.out)):
        sys.exit("with --fixtures, --out must be outside this checkout: the scorecard describes your files")
    manifest, questions = load(fix)
    ds, client = isolate()
    grobid = asyncio.run(grobid_alive(ds))
    if not grobid and not a.allow_no_grobid:
        sys.exit("GROBID does not answer. Production uses it for papers; --allow-no-grobid runs without.")
    import database
    import document_access as da
    production = arm == arms.Arm()
    if production:
        [index] = da.WRITTEN   # a second one would only cost time here
        model = database.get_doc_encoder(index.encoder)
        arm = arms.Arm(index.encoder, index.chunk_tokens, bool(index.keywords))
    else:
        model = arms.apply(arm, ds)
    if model is None:
        sys.exit("the encoder did not load")
    result = asyncio.run(run(ds, client, manifest, questions, fix, a.tools))
    now = datetime.now(timezone.utc)
    card = scorecard(result, questions, {
        "tag": a.tag, "generated_at": now.isoformat(), "git_sha": a.git_sha, "track": "docsearch",
        "model": None, "encoder": encoder_name(database.BGE_MODEL_PATH, "BAAI/bge-base-en-v1.5")
        if arm.encoder == "bge-base" else arms.ENCODERS[arm.encoder].repo.rsplit("/", 1)[-1],
        "arm": arm.meta(), "production": production, "text_lost": text_lost(model, arm, result["chunks"], manifest),
        "grobid": grobid, "seed": 42, "questions": len(questions),
        **({"fixtures": "outside"} if a.fixtures else {}),   # never the path: it can be private
        "fixture_sha256": fixture_sha256(fix)})
    if a.tools:
        card["document_tools"] = {"per_query": result["tools"]}
        print(tools_check.table(result["tools"], questions))
    base = f"{now:%Y-%m-%d}_{a.tag}"   # no with_suffix: it would cut a tag with a dot in it
    (Path(a.out) / f"{base}.json").write_text(json.dumps(card, indent=1) + "\n", "utf-8")
    (Path(a.out) / f"{base}.md").write_text(markdown(card), "utf-8")
    print(markdown(card))
    # File names go to the terminal only, never into the scorecard.
    print("not searchable:", ", ".join(u["file"] for u in result["uploads"] if not u["chunks"]))


if __name__ == "__main__":
    main()
