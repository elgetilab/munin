"""What an encoder costs on the CPU: memory beside the service, time for an
upload and for a question. Started by cost.sh inside the retrieval image."""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import doc_chunks
import docparse

from . import arms
from .run import FIX, isolate, load


def memory() -> dict[str, int]:
    """MB of this process: now and at its highest."""
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    return {k: int(status[v].split()[0]) // 1024 for k, v in (("now", "VmRSS"), ("peak", "VmHWM"))}


# A parser child at its limit: the same limit on its data, filled until it is refused.
FULL_PARSER = """
import resource, sys, time
limit = int(sys.argv[1])
open("/proc/self/oom_score_adj", "w").write("1000")   # as the real one: it goes first, not the service
resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))
kept = []
try:
    while True:
        kept.append(b"x" * (4 << 20))
except MemoryError:
    pass
print("full", flush=True)
time.sleep(3600)
"""


def container() -> dict[str, int]:
    """What the kernel counts for this container: memory it cannot drop, how
    often the limit was reached, and file pages it dropped and had to read again."""
    root = Path("/sys/fs/cgroup")
    pairs = lambda name: dict(line.split() for line in (root / name).read_text().splitlines())   # noqa: E731
    stat = pairs("memory.stat")
    return {"anon_mb": int(stat["anon"]) >> 20, "limit_hits": int(pairs("memory.events")["max"]),
            "reread_mb": int(stat["workingset_refault_file"]) * 4096 >> 20}


def worst_moment(model, bge, passages: list[str], questions: list[str], bge_questions: list[str]) -> dict:
    """Two parsers at their limit while passages are embedded and people ask.
    Parsers that fill up push model pages out, so the first round is counted too."""
    from docparse.child import MEMORY
    before = container()
    parsers = [subprocess.Popen([sys.executable, "-c", FULL_PARSER, str(MEMORY)], stdout=subprocess.PIPE)
               for _ in range(2)]
    try:
        for p in parsers:
            p.stdout.readline()   # full, or killed because the container has no room
        embed, ask = [], {"question_ms": [], "bge_question_ms": []}
        for i in range(30):
            start = time.perf_counter()
            model.encode(passages, show_progress_bar=False)
            embed.append(time.perf_counter() - start)
            for name, m, q in (("question_ms", model, questions[i]), ("bge_question_ms", bge, bge_questions[i])):
                start = time.perf_counter()
                m.encode(q)
                ask[name].append(1000 * (time.perf_counter() - start))
        after = container()
        alive = all(p.poll() is None for p in parsers)
    finally:
        for p in parsers:
            p.kill()
            p.wait()
    return {"anon_mb": after["anon_mb"], "limit_hits": after["limit_hits"] - before["limit_hits"],
            "reread_mb": after["reread_mb"] - before["reread_mb"], "parsers_alive": alive,
            "batch_s": {"median": round(statistics.median(embed), 2), "slowest": round(max(embed), 2)},
            **{k: {"median": round(statistics.median(v)), "slowest": round(max(v))} for k, v in ask.items()}}


def text_of(size: int) -> str:
    """German and English text of about this many characters."""
    parts = [(FIX / "source" / f"{lang}.txt").read_text("utf-8") for lang in ("de", "en")]
    blocks = [b for pair in zip(*(p.split("\n\n") for p in parts)) for b in pair]
    text = "\n\n".join(blocks)
    return ("\n\n".join([text] * (size // len(text) + 1)))[:size]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--encoder", choices=list(arms.ENCODERS), default="bge-base")
    ap.add_argument("--chunk-tokens", type=int, default=0)
    ap.add_argument("--dtype", default="float32", help="auto: as the model is published, 16 bit for some")
    ap.add_argument("--stored-32bit", action="store_true", help="save the encoder in 32 bit first, then load that")
    ap.add_argument("--worst-moment", action="store_true", help="also with two parsers at their memory limit")
    a = ap.parse_args()
    # Own copies: the pages of a mounted model may be counted to another container.
    folder = "/tmp/models"
    shutil.copytree("/models/bge-base", f"{folder}/bge-base")   # BGE_MODEL_PATH in cost.sh
    if a.encoder != "bge-base":
        name = arms.ENCODERS[a.encoder].repo.rsplit("/", 1)[-1]
        shutil.copytree(f"/arm-models/{name}", f"{folder}/{name}")
    if a.stored_32bit:   # in another process, or its memory would be counted here
        subprocess.run([sys.executable, "-c", "import sys; from munin_bench.docsearch import arms; "
                        "arms.store_32bit(*sys.argv[1:])", a.encoder, folder, "/tmp/models32"], check=True)
        folder = "/tmp/models32"
    ds, _ = isolate()   # an empty store of its own, as in run.py
    import database
    import main as service  # noqa: F401  the whole service, for its memory
    out: dict = {"encoder": a.encoder, "chunk_tokens": a.chunk_tokens or "today", "service_mb": memory()["now"]}
    bge = model = database.get_bge()   # stays: the router and web ranking use it
    model.encode("warm up")
    out["with_bge_base_mb"] = memory()["now"]
    e = arms.ENCODERS[a.encoder]
    if a.encoder != "bge-base":
        start = time.perf_counter()
        model = arms.PrefixEncoder(arms.load(a.encoder, folder, a.dtype), e.passage)
        out["load_s"] = round(time.perf_counter() - start, 1)
        out["stored_32bit"] = a.stored_32bit
        out["dtype"] = str(next(model.model.parameters()).dtype)
    tokenizer = getattr(model, "model", model).tokenizer
    split = ds.chunk_text
    if a.chunk_tokens:
        limit = arms.room_left(arms.Arm(a.encoder, a.chunk_tokens), tokenizer)
        split = lambda text: [p.text for p in doc_chunks.split(   # noqa: E731
            docparse.Parsed("ok", [docparse.Block(text)]), tokenizer, limit)]
    model.encode("warm up")
    out["with_encoder_mb"] = memory()["now"]
    questions = [e.query + q["query"] for q in load()[1][:60]]
    times = []
    for q in questions:
        start = time.perf_counter()
        model.encode(q)
        times.append(1000 * (time.perf_counter() - start))
    out["question_ms"] = {"median": round(statistics.median(times)), "slowest": round(max(times))}
    for name, size in (("typical", 30_000), ("large", 300_000)):   # about 10 and 100 pages
        start = time.perf_counter()
        passages = split(text_of(size))
        cut_s = time.perf_counter() - start
        batches = []
        for i in range(0, len(passages), ds.EMBED_BATCH_SIZE):   # as the upload does
            t = time.perf_counter()
            model.encode(passages[i:i + ds.EMBED_BATCH_SIZE], show_progress_bar=False)
            batches.append(time.perf_counter() - t)
        out[name] = {"characters": size, "passages": len(passages), "seconds": round(cut_s + sum(batches), 1),
                     "slowest_batch_s": round(max(batches), 2)}
    out["peak_mb"] = memory()["peak"]
    if a.worst_moment:
        plain = [q["query"] for q in load()[1][:60]]
        out["quiet_anon_mb"] = container()["anon_mb"]
        out["worst_moment"] = worst_moment(model, bge, split(text_of(30_000))[:ds.EMBED_BATCH_SIZE], questions, plain)
    print("COST " + json.dumps(out))


if __name__ == "__main__":
    main()
