"""The search indexes of uploaded documents (ADR 0011, 0012), and the model files they need.

An index is one thing: its collection, encoder, chunks, keywords and stored fields belong
together, and the collection remembers them (document_access.ensure_collection). To change one
of them, add an index with a new collection and move over with reindex_user_docs.py.

Standard library only: scripts/stage_doc_model.py imports this file outside the image.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class DocIndex:
    collection: str
    encoder: str
    dim: int
    query_prefix: str = ""   # put before a question, never before a passage
    chunk_tokens: int = 0    # at most this many tokens of the encoder. 0: document_store.chunk_text
    keywords: int = 0        # version of the rules in doc_keywords.py. 0: no keyword search
    schema: int = 1          # of the stored fields, see document_store._fields

    @property
    def metadata(self) -> dict:
        """What the collection has to say about itself."""
        out = {"encoder": self.encoder, "query_prefix": self.query_prefix, "schema": self.schema}
        if self.schema > 1:
            out |= {"chunk_tokens": self.chunk_tokens, "keywords": self.keywords}
        return out


# By the name used in DOC_ENCODER. All collections start with user_docs: that is how
# converge_emails.py and merge_state.py find them.
INDEXES = {
    "bge-base": DocIndex("user_docs", "bge-base", 768),
    "granite-107m": DocIndex("user_docs_granite_107m", "granite-107m", 384,
                             chunk_tokens=256, keywords=1, schema=2),
}


def chosen(env=None) -> tuple[DocIndex, ...]:
    """The index that is searched, and after it the second one that is only written."""
    env = os.environ if env is None else env
    first, second = env.get("DOC_ENCODER") or "bge-base", env.get("DOC_ENCODER_SECOND") or ""
    for name, value in (("DOC_ENCODER", first), ("DOC_ENCODER_SECOND", second)):
        if value and value not in INDEXES:
            raise RuntimeError(f"{name}={value} is not one of: {', '.join(INDEXES)}")
    if first == second:
        raise RuntimeError(f"DOC_ENCODER_SECOND={second} is the index that DOC_ENCODER names already")
    return tuple(INDEXES[name] for name in (first, second) if name)


# ==============================================================================
# Model files
# ==============================================================================

class ModelMissing(RuntimeError):
    """The files of an encoder are not there, or are not the pinned ones."""


@dataclass(frozen=True)
class Model:
    repo: str
    revision: str
    published: dict[str, str]                               # file: sha256
    # What stage_doc_model.py makes of some of them: the same numbers in 32 bit. Converted at
    # each start instead, they would be private memory, which the 3 GB of Lite have no room for.
    converted: dict[str, str] = field(default_factory=dict)

    @property
    def files(self) -> dict[str, str]:
        return {**self.published, **self.converted}


# BGE-base is not here: the router needs it too, and database.get_bge loads it as ever.
MODELS = {
    "granite-107m": Model(
        "ibm-granite/granite-embedding-107m-multilingual", "d6cffd338414d6a1c1f5decfad5fec62eebc90d5",
        published={
            "1_Pooling/config.json": "7fae3727656cff4a760964a58f1e4b31695c97c75d2e26346df32a87d494bbca",
            "config.json": "aa3b6a5d1d6efeacdb844fb8ba773556463af2195003ad5e70a6f014d11be9cf",
            "model.safetensors": "ae6f20cc5dc433041118c900b652d87532e1335dade78c37765f0b94d1161283",
            "modules.json": "21ddb3037a55ebf4549eb5c1dc44c3f28f10b56ec7f1335c92fd90e5b30d88ac",
            "sentence_bert_config.json": "ed20daeb5b882c3e1f116ce7b3d53e6643d11063aa9baaa31f5ae91770cfad8f",
            "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
            "special_tokens_map.json": "58dc0a3d15e3bad4861bcf2dee770ea327344d185182d4c5d2bf253285e53a83",
            "tokenizer_config.json": "740c9d63e16f34a7915b4c2be299db105d1fd2e6753f2a981769a353f8902280",
            "tokenizer.json": "7fc9e475f2ac473f070052d92b0c46ec2b91d9cd672935feb6fd837a65d33f78",
        },
        converted={
            "config.json": "2a6bf1be34451f60b086d359622cd31c74f9da85a3c245c823d7516b7c7e9977",
            "model.safetensors": "4a0b56e4d96a43ad2b870f1d3e82481215f559423ec3d53da43bdd867bb627bf",
        }),
}


def model_folder(encoder: str) -> str:
    return os.path.join("/models", encoder)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while piece := f.read(1 << 20):
            digest.update(piece)
    return digest.hexdigest()


def problems(folder: str | Path, files: dict[str, str]) -> list[str]:
    """What is wrong with the files in a folder. Empty: all are the pinned ones."""
    out = []
    for name, digest in files.items():
        path = Path(folder) / name
        if not path.is_file():
            out.append(f"{name} is missing")
        elif sha256(path) != digest:
            out.append(f"{name} is not the pinned file")
    return out


def check_model(encoder: str, folder: str | Path) -> None:
    """Raises ModelMissing. The service never downloads this model itself."""
    if encoder in MODELS and (wrong := problems(folder, MODELS[encoder].files)):
        raise ModelMissing(
            f"The document encoder {encoder} cannot be loaded from {folder}: {'; '.join(wrong)}. "
            f"Fetch it on the host with backend/scripts/stage_doc_model.py (docs/ops/DOCUMENT-INDEX.md), "
            f"or take it out of DOC_ENCODER and DOC_ENCODER_SECOND.")
