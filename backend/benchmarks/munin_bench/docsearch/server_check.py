"""The keyword arm once more on a real Qdrant server: same ranking as in
memory? Started by server.sh, which brings an empty throwaway server.

The files are uploaded once, into memory. The points, with their ids and
vectors, are copied to the server, so any difference comes from the search.
Then a second user gets copies of half of the files, and both users search.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import uuid

import doc_keywords as kw

from . import arms
from .run import DEPTH, USER, isolate, load, upload_all
from .score import rank_file, rank_passage, slices

OTHER = "u2"
SAME = 1e-4   # the server counts with 32-bit numbers


def compare(a: list, b: list, top: int = 10) -> str:
    """'same', 'ties' (only passages with equal scores swapped places) or 'other'."""
    a, b = a[:top], b[:top]
    if [h.id for h in a] == [h.id for h in b]:
        return "same"
    level = lambda x, y: abs(x - y) <= SAME * max(1.0, abs(x), abs(y))   # noqa: E731
    if len(a) != len(b) or not all(level(x.score, y.score) for x, y in zip(a, b)):
        return "other"
    # A passage may be on one side only when it is level with the last place.
    for hits, others in ((a, b), (b, a)):
        known = {h.id: h.score for h in others}
        if not all(level(h.score, known.get(h.id, others[-1].score)) for h in hits):
            return "other"
    return "ties"


def tally(pairs: list[tuple[list, list]]) -> dict[str, int]:
    out = {"same": 0, "ties": 0, "other": 0}
    for a, b in pairs:
        out[compare(a, b)] += 1
    return out


def copy_points(source, target, name: str, change=None) -> int:
    """All points of USER, `change`d if given, from one client to the other."""
    from qdrant_client.http import models as qm
    points, _ = source.scroll(name, limit=10_000, with_vectors=True, with_payload=True,
                              scroll_filter=qm.Filter(must=[qm.FieldCondition(
                                  key="user_email", match=qm.MatchValue(value=USER))]))
    new = [qm.PointStruct(id=p.id, vector=p.vector, payload=p.payload) for p in points]
    if change:
        new = [q for q in map(change, new) if q]
    target.upsert(name, new, wait=True)
    return len(new)


def score(per_question: dict[str, list], questions: list[dict]) -> dict:
    out = {}
    for name, ids in slices(questions).items():
        if name == "all" or name.startswith("group="):
            chosen = [q for q in questions if q["id"] in set(ids)]
            hits = [[{"filename": h.payload["filename"], "content": h.payload["chunk_text"]} for h in per_question[q["id"]]]
                    for q in chosen]
            ranks = [rank_passage(h, q["file"], q["quote"], q["format"] == "scan") for h, q in zip(hits, chosen)]
            files = [rank_file(h, q["file"]) for h, q in zip(hits, chosen)]
            share = lambda rs, k: round(sum(r is not None and r <= k for r in rs) / len(rs), 3)   # noqa: E731
            out[name] = {"passage_recall@5": share(ranks, 5), "passage_recall@10": share(ranks, 10),
                         "file_recall@10": share(files, 10)}
    return out


async def check(arm: arms.Arm, url: str) -> dict:
    from qdrant_client import QdrantClient
    from qdrant_client.http import models as qm
    manifest, questions = load()
    ds, memory = isolate()
    import document_access as da
    arms.apply(arm, ds)
    server = QdrantClient(url=url, timeout=60)
    if server.get_collections().collections:
        raise SystemExit("the server is not empty, refusing to run")   # never somebody's data
    await upload_all(ds, manifest)
    [index] = da.WRITTEN
    name, encoder = index.collection, ds.get_doc_encoder(index.encoder)
    da.get_qdrant = lambda: server
    if not da.ensure_collection():
        raise SystemExit("the collection was not created")
    result: dict = {"server": server.info().version, "arm": arm.meta(), "points": copy_points(memory, server, name)}
    vector = {q["id"]: encoder.encode(index.query_prefix + q["query"]).tolist() for q in questions}

    def lists(client, user: str, q: dict) -> dict[str, list]:
        where = da.search_filter(user)
        dense = client.query_points(name, query=vector[q["id"]], query_filter=where, limit=kw.DEPTH).points
        words = kw.query_vector(q["query"])
        keyword = client.query_points(name, query=words, using=kw.VECTOR, query_filter=where,
                                      limit=kw.DEPTH).points if words else []
        return {"dense": dense, "keywords": keyword, "merged": kw.merge(dense, keyword, DEPTH)}

    def fused_by_server(user: str, q: dict) -> list:
        where = da.search_filter(user)
        parts = [qm.Prefetch(query=vector[q["id"]], filter=where, limit=kw.DEPTH)]
        if (sparse := kw.query_vector(q["query"])) is not None:
            parts.append(qm.Prefetch(query=sparse, using=kw.VECTOR, filter=where, limit=kw.DEPTH))
        return server.query_points(name, prefetch=parts, query=qm.RrfQuery(rrf=qm.Rrf(k=kw.RRF_K)), limit=DEPTH).points

    def round_(users: list[str]) -> dict:
        out: dict = {}
        for user in users:
            mem = {q["id"]: lists(memory, user, q) for q in questions}
            srv = {q["id"]: lists(server, user, q) for q in questions}
            fused = {q["id"]: fused_by_server(user, q) for q in questions}
            ids = [q["id"] for q in questions]
            every = [h for side in (mem, srv) for i in ids for part in side[i].values() for h in part]
            every += [h for i in ids for h in fused[i]]
            out[user] = {
                "top 10, memory against server": {part: tally([(mem[i][part], srv[i][part]) for i in ids])
                                                  for part in ("dense", "keywords", "merged")},
                "top 10, our merge against the server's": tally([(srv[i]["merged"], fused[i]) for i in ids]),
                "passages checked": len(every),
                "passages of somebody else": sum(h.payload["user_email"] != user for h in every),
                "scores": {"memory": score({i: mem[i]["merged"] for i in ids}, questions),
                           "server, our merge": score({i: srv[i]["merged"] for i in ids}, questions),
                           "server, its merge": score(fused, questions)}}
            out[user]["_merged"] = {i: srv[i]["merged"] for i in ids}
        return out

    alone = round_([USER])
    # The other user: identical text in documents of another owner. A leak would show
    # at once, and the words get less rare.
    theirs = {m["file"] for m in manifest[::2]}
    new_id: dict[str, str] = {}

    def give(p):
        if p.payload["filename"] not in theirs:
            return None
        doc = new_id.setdefault(p.payload["document_id"], uuid.uuid4().hex[:16])
        return qm.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_OID, str(p.id))), vector=p.vector,
                              payload={**p.payload, "user_email": OTHER, "document_id": doc})

    result["points of the other user"] = copy_points(memory, memory, name, give)
    copy_points(memory, server, name, give)
    both = round_([USER, OTHER])
    result["rankings of u1 changed by u2's documents (top 10)"] = tally(
        [(alone[USER]["_merged"][q["id"]], both[USER]["_merged"][q["id"]]) for q in questions])["other"]
    # The whole tool path on the server: rights, filter and merge together.
    leaks = wrong = 0
    for q in questions:
        r = await ds.search_user_docs(q["query"], USER, top_k=10)
        if r.get("error"):
            raise SystemExit(f"search failed: {r['error']}")
        mine = [h["document_id"] for h in r["results"]]
        leaks += sum(d in new_id.values() for d in mine)
        wrong += mine != [h.payload["document_id"] for h in both[USER]["_merged"][q["id"]][:10]]
    result["search_user_docs on the server"] = {
        "documents of the other user": leaks, "questions that differ from the lists above": wrong,
        "hits of an unknown user": len((await ds.search_user_docs(questions[0]["query"], "u3"))["results"])}
    for part in (alone, both):
        for user in part:
            del part[user]["_merged"]
    result["u1 alone"], result["u1 and u2"] = alone, both
    import chat_store
    await chat_store.close_db()
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--encoder", choices=list(arms.ENCODERS), default="bge-base")
    ap.add_argument("--chunk-tokens", type=int, default=0)
    a = ap.parse_args()
    print(json.dumps(asyncio.run(check(arms.Arm(a.encoder, a.chunk_tokens, keywords=True), a.url)), indent=1))


if __name__ == "__main__":
    main()
