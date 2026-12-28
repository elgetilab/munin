"""The document-search benchmark still drives the real upload and search code.

The track (backend/benchmarks/munin_bench/docsearch) is run by hand, so a
changed signature in document_store or the search tool would only surface weeks
later. This runs it end to end on a few files with a toy word-count encoder:
in-memory index, no model, no network. Then once more on a small folder of
its own (`--fixtures`), as another group would prepare one.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import tempfile
import zlib
from pathlib import Path

sys.path.insert(0, "/app")
sys.path.insert(0, ".")
BENCH = "/repo/backend/benchmarks"


class ToyEncoder:
    def encode(self, texts, **_):
        import numpy as np
        one = isinstance(texts, str)
        out = np.full((1 if one else len(texts), 768), 1e-6)
        for i, t in enumerate([texts] if one else texts):
            for w in t.lower().split():
                out[i, zlib.crc32(w.encode()) % 768] += 1
        return out[0] if one else out


OWN = {
    "visitors.md": "# Visitors\n\nVisitors sign in at the front desk before nine and wear a badge.\n",
    "lieferung.txt": "Die Lieferung kommt jeden Dienstag mit dem kleinen Wagen an Tor 3.\n",
    "roof.md": "# Roof\n\nThe roof over the north hall is repaired in the second week of May.\n",
}
OWN_QUESTIONS = [
    ("o1", "en", "exact", "visitors.md", "Where do visitors sign in?", "sign in at the front desk"),
    ("o2", "en", "exact", "visitors.md", "What must visitors wear?", "wear a badge"),
    ("o3", "de", "exact", "lieferung.txt", "Wann kommt die Lieferung?", "jeden Dienstag"),
    ("o4", "de", "exact", "lieferung.txt", "An welchem Tor kommt die Lieferung an?", "Tor 3"),
    ("o5", "en", "exact", "roof.md", "When is the roof over the north hall repaired?", "second week of May"),
]


def own_folder() -> Path:
    fix = Path(tempfile.mkdtemp(prefix="docsearch-own-"))
    (fix / "files").mkdir()
    manifest = []
    for name, text in OWN.items():
        (fix / "files" / name).write_text(text, "utf-8")
        manifest.append({"file": name, "format": name.rsplit(".", 1)[1],
                         "sha256": hashlib.sha256(text.encode()).hexdigest()})
    (fix / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    (fix / "questions.jsonl").write_text("".join(json.dumps(
        {"id": i, "group": g, "type": t, "format": f.rsplit(".", 1)[1], "query": q, "file": f, "quote": quote}) + "\n"
        for i, g, t, f, q, quote in OWN_QUESTIONS), "utf-8")
    return fix


def main() -> int:
    if not os.path.isdir(BENCH):
        print("[SKIP] the benchmarks folder is not next to this checkout")
        return 0
    sys.path.insert(0, BENCH)
    from munin_bench.docsearch import run
    manifest, questions = run.load()
    keep = {"Laborbuch_Proteinexpression.md", "Notizen_Messzeit_Neutronen.txt", "Cluster_Quickstart.md",
            "Buffer_Recipes.txt", "SOP_Cell_Culture_HEK.docx", "Antibody_Stock.xlsx"}
    manifest = [m for m in manifest if m["file"] in keep]
    questions = [q for q in questions if q["file"] in keep]
    ds, client = run.isolate()
    ds.get_doc_encoder = lambda name: ToyEncoder()
    result = asyncio.run(run.run(ds, client, manifest, questions))
    fix = own_folder()
    own_manifest, own_questions = run.load(fix)
    from qdrant_client import QdrantClient
    import database
    own_client = QdrantClient(":memory:")   # a second empty index, so the two runs do not mix
    database._qdrant = own_client
    import document_access
    document_access.get_qdrant = lambda: own_client
    own = asyncio.run(run.run(ds, own_client, own_manifest, own_questions, fix))
    rows = list(result["per_query"].values())
    mean = {k: sum(r[k] for r in rows) / len(rows) for k in rows[0]}
    text = [q["id"] for q in questions if q["format"] in ("md", "txt", "docx")]
    checks = {
        "every manifest file was uploaded": len(result["uploads"]) == len(keep),
        "every text answer is in the index": all(result["per_query"][i]["indexed"] == 1.0 for i in text),
        "search finds most files even with a toy encoder": mean["file_recall@5"] > 0.5,
        "the tool result reaches the scorer": mean["visible"] > 0.2,
        "a passage is never found without its file": all(
            r["file_mrr"] >= r["passage_mrr"] for r in rows),
        "another folder: all 3 files uploaded and searchable": [u["chunks"] > 0 for u in own["uploads"]] == [True] * 3,
        "another folder: its 5 question ids are scored as given": list(own["per_query"]) == [q[0] for q in OWN_QUESTIONS],
        "another folder: every answer is in the index": all(r["indexed"] == 1.0 for r in own["per_query"].values()),
        "another folder: only its own files are in the index": set(run.indexed_chunks(own_client)) == set(OWN),
    }
    for name, ok in checks.items():
        print(("[PASS] " if ok else "[FAIL] ") + name)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
