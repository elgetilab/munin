"""The arms of core slice C4: other encoders, chunks and keywords, switched on
inside the track only. Production has no such switch. An arm replaces the few
functions it differs in and leaves the rest of the upload and search code as it
is; without options nothing is replaced.
"""
from __future__ import annotations

import os
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from . import chunks as ch
from . import keywords as kw

BGE_INSTRUCTION = "Represent this sentence for searching relevant passages: "
QWEN_INSTRUCTION = ("Instruct: Given a web search query, retrieve relevant passages that answer the query\n"
                    "Query:")
SPARSE = "terms"   # name of the keyword vector beside the unnamed dense one


@dataclass(frozen=True)
class Encoder:
    repo: str
    revision: str
    licence: str
    dim: int
    max_tokens: int      # what the model card allows
    query: str = ""      # put before a question, as the card says
    passage: str = ""    # put before a passage
    # Pooling comes from each model's own sentence-transformers files.


ENCODERS = {
    "bge-base": Encoder("BAAI/bge-base-en-v1.5", "", "MIT", 768, 512),
    "e5-small": Encoder("intfloat/multilingual-e5-small", "614241f622f53c4eeff9890bdc4f31cfecc418b3",
                        "MIT", 384, 512, "query: ", "passage: "),
    "e5-base": Encoder("intfloat/multilingual-e5-base", "d128750597153bb5987e10b1c3493a34e5a4502a",
                       "MIT", 768, 512, "query: ", "passage: "),
    "granite-107m": Encoder("ibm-granite/granite-embedding-107m-multilingual",
                            "d6cffd338414d6a1c1f5decfad5fec62eebc90d5", "Apache-2.0", 384, 512),
    "granite-278m": Encoder("ibm-granite/granite-embedding-278m-multilingual",
                            "a9cb5338491faf32b73dd17b714a31821c021bbf", "Apache-2.0", 768, 512),
    "bge-m3": Encoder("BAAI/bge-m3", "5617a9f61b028005a4858fdac845db406aefb181", "MIT", 1024, 8192),
    "arctic-l": Encoder("Snowflake/snowflake-arctic-embed-l-v2.0", "ac6544c8a46e00af67e330e85a9028c66b8cfd9a",
                        "Apache-2.0", 1024, 8192, "query: "),
    "qwen3-0.6b": Encoder("Qwen/Qwen3-Embedding-0.6B", "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3",
                          "Apache-2.0", 1024, 8192, QWEN_INSTRUCTION),
}


@dataclass(frozen=True)
class Arm:
    encoder: str = "bge-base"
    chunk_tokens: int = 0        # 0: today's chunks of 2,048 characters
    keywords: bool = False
    instruction: bool = False    # BGE's query instruction; the others always get theirs

    @property
    def query_prefix(self) -> str:
        return BGE_INSTRUCTION if self.instruction else ENCODERS[self.encoder].query

    def meta(self) -> dict:
        e = ENCODERS[self.encoder]
        return {"encoder": self.encoder, "encoder_repo": e.repo, "encoder_revision": e.revision or None,
                "chunk_tokens": self.chunk_tokens or "today", "keywords": self.keywords,
                "query_prefix": self.query_prefix, "passage_prefix": e.passage}


class PrefixEncoder:
    """Puts the passage prefix in place. The upload code encodes lists, the
    search code one string, and it adds the query prefix itself."""

    def __init__(self, model, passage: str) -> None:
        self.model, self.passage = model, passage

    def encode(self, x, **kwargs):
        if isinstance(x, list):
            x = [self.passage + t for t in x]
        return self.model.encode(x, **kwargs)


def load(name: str, folder: str, dtype: str = "float32"):
    """The model from a local folder, without its own code (trust_remote_code
    is off by default) and without the network. Always in 32 bit: some models
    are published in 16 bit, which is fast on few CPUs and slow on the others,
    and the scores must not depend on the CPU."""
    from sentence_transformers import SentenceTransformer
    e = ENCODERS[name]
    path = Path(folder) / e.repo.rsplit("/", 1)[-1]
    if not (path / "config.json").is_file():
        raise SystemExit(f"{path}: no model there. README.md, \"Arms\", says how to fetch it")
    model = SentenceTransformer(str(path), device="cpu", model_kwargs={"dtype": dtype})
    model.max_seq_length = e.max_tokens
    return model


def store_32bit(name: str, folder: str, out: str) -> None:
    """Save the model once in 32 bit. A model published in 16 bit is converted
    into private memory at each start. From a 32-bit file the weights are mapped,
    so the kernel can drop and re-read them when memory is short."""
    load(name, folder).save(str(Path(out) / ENCODERS[name].repo.rsplit("/", 1)[-1]))


def apply(arm: Arm, ds, client) -> object:
    """Switch the arm on in this process. Returns the sentence-transformers model."""
    import database
    import document_access as da
    e = ENCODERS[arm.encoder]
    if arm.encoder == "bge-base":
        model = database.get_doc_encoder()
        if model is None:
            raise SystemExit("the encoder did not load")
    else:
        model = load(arm.encoder, os.environ.get("ARM_MODELS", "/arm-models"))
        wrapped = PrefixEncoder(model, e.passage)
        ds.get_doc_encoder = lambda: wrapped
        da.DOC_ENCODERS[arm.encoder] = {"dim": e.dim, "query_prefix": e.query}
        da.DOC_ENCODER = arm.encoder
    if arm.query_prefix:
        ds.DOC_QUERY_PREFIX = arm.query_prefix
    da.INDEX = {**da.INDEX, "encoder": arm.encoder, "query_prefix": arm.query_prefix}
    if arm.chunk_tokens:
        size = min(arm.chunk_tokens, e.max_tokens)
        limit = ch.room(model.tokenizer, size, e.passage)
        ds.chunk_text = lambda text: ch.chunk_tokens(text, model.tokenizer, limit)
    if arm.keywords:
        _add_keywords(ds, da, client, e.dim)
    return model


def create_collection(client, name: str, dim: int, metadata: dict) -> None:
    """The document collection with a keyword vector beside the dense one."""
    from qdrant_client.http import models as qm
    client.create_collection(
        name, vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE),
        sparse_vectors_config={SPARSE: qm.SparseVectorParams(modifier=qm.Modifier.IDF)}, metadata=metadata)


def keyword_points(client, name: str, query: str, where, limit: int) -> list:
    vector = kw.query_vector(query)
    if vector is None:
        return []
    return client.query_points(name, query=vector, using=SPARSE, query_filter=where,
                               limit=limit, with_payload=True).points


def _add_keywords(ds, da, client, dim: int) -> None:
    # Searches go through da.get_qdrant(), so server_check.py can put a server in its place.
    create_collection(client, da.USER_DOCS_COLLECTION, dim, da.INDEX)
    question: ContextVar[str] = ContextVar("question")
    search, add, dense = ds.search_user_docs, da.add_points, da.query_points

    async def search_user_docs(query, *args, **kwargs):
        question.set(query)   # query_points gets the vector only
        return await search(query, *args, **kwargs)

    async def add_points(user, doc_id, points):
        for p in points:
            p.vector = {"": p.vector, SPARSE: kw.passage_vector(p.payload["chunk_text"], p.payload["filename"])}
        return await add(user, doc_id, points)

    def query_points(vector, where, limit):
        depth = max(kw.DEPTH, limit)
        return kw.merge(dense(vector, where, depth),
                        keyword_points(da.get_qdrant(), da.USER_DOCS_COLLECTION, question.get(), where, depth), limit)

    ds.search_user_docs, da.add_points, da.query_points = search_user_docs, add_points, query_points
