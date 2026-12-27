"""The document-search benchmark still drives the real upload and search code.

The track (backend/benchmarks/munin_bench/docsearch) is run by hand, so a
changed signature in document_store or the search tool would only surface weeks
later. This runs it end to end on a few files with a toy word-count encoder:
in-memory index, no model, no network.
"""
from __future__ import annotations

import asyncio
import os
import sys
import zlib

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
    ds.get_bge = lambda: ToyEncoder()
    result = asyncio.run(run.run(ds, client, manifest, questions))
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
    }
    for name, ok in checks.items():
        print(("[PASS] " if ok else "[FAIL] ") + name)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
