"""The keyword half of the search in uploaded documents (ADR 0012): our code makes the
terms, Qdrant weighs them by rarity (IDF modifier), and the two lists are merged by rank.

All constants are the usual published defaults, fixed before the first measurement
(docs/DOCSEARCH-ARMS.md). The stored vectors depend on everything here except merge: after a
change old and new ones do not fit together, so it needs a new index (doc_index.py, keywords).
"""
from __future__ import annotations

import re
import unicodedata
from hashlib import blake2b

K1, B, AVG_TERMS = 1.2, 0.75, 256   # BM25, with a fixed average length as in Qdrant's own BM25 model
RRF_K = 60
TIE = 1e-5                          # scores this close are equal; the server counts in 32 bit
DEPTH = 50                          # candidates per list before merging
VECTOR = "terms"                    # the keyword vector beside the unnamed dense one

_UMLAUT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})
_WORD = re.compile(r"[^\W_]+(?:[-./,:+][^\W_]+)*")   # an underscore separates, as in file names
_PART = re.compile(r"[^\W_]+")
_PIECE = re.compile(r"\d+|[^\W\d_]+")
_CAMEL = re.compile(r"(?<=[^\W\d_A-ZÄÖÜ])(?=[A-ZÄÖÜ])")   # BerichtMai -> Bericht Mai

# Words that carry no topic. IDF alone does not remove them here: in a mixed
# collection half of the passages lack "der" and the other half lack "the".
STOP = frozenset("""
der die das den dem des ein eine einen einem einer eines und oder aber ist sind war waren wird werden
wurde wurden hat haben hatte kann koennen muss muessen soll sollen darf duerfen ich du er sie es wir ihr
man mir mich uns sich mein meine unser unsere in im an am auf aus bei beim mit nach von vom zu zum zur
fuer ueber unter vor durch um bis als wie was wer wo wann warum welche welcher welches welchen nicht
kein keine auch nur noch wenn dass ob so da
the a an and or but is are was were be been has have had can could must should may do does did i you he
she it we they my our your their me us in on at of to from by with for about into as how what who where
when why which not no also only if that this these those there than then
""".split())


def fold(s: str) -> str:
    """One spelling for ä and ae, ß and ss, é and e. NFC first: file names from
    a Mac come with the dots as a separate character."""
    s = unicodedata.normalize("NFKC", s).casefold().translate(_UMLAUT)
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def terms(text: str) -> list[str]:
    """LP-2201 -> lp2201, lp, 2201 and 2025-KW10 -> 2025kw10, 2025, kw10, kw, 10.
    The whole part number finds the exact one, the pieces find it when it was
    written in another way."""
    out: list[str] = []
    for m in _WORD.finditer(unicodedata.normalize("NFKC", text or "")):
        parts = _PART.findall(m.group())
        got = [fold("".join(parts))] if len(parts) > 1 else []
        for part in parts:
            pieces = [p for bit in _CAMEL.split(part) for p in _PIECE.findall(bit)]
            got += [fold(part), *(map(fold, pieces) if len(pieces) > 1 else ())]
        out += [t for t in got if t not in STOP]
    return out


def name_terms(filename: str) -> set[str]:
    """The file name is a field of its own: a word that is common in texts can
    be rare in names. The ending is cut off first, or LP-2201.pdf would only
    have the whole number lp2201pdf."""
    stem, dot, ending = filename.rpartition(".")
    return {"name:" + t for t in terms(f"{stem} {ending}" if dot else filename)}


def _sparse(weights: dict[str, float]):
    from qdrant_client.http.models import SparseVector
    by_id: dict[int, float] = {}
    for t, w in weights.items():   # Qdrant wants 32-bit numbers, not words
        i = int.from_bytes(blake2b(t.encode(), digest_size=4).digest(), "big")
        by_id[i] = by_id.get(i, 0.0) + w
    return SparseVector(indices=list(by_id), values=list(by_id.values()))


def passage_vector(text: str, filename: str):
    words = terms(text)
    count: dict[str, float] = {}
    for t in words:
        count[t] = count.get(t, 0) + 1
    norm = K1 * (1 - B + B * len(words) / AVG_TERMS)
    weights = {t: n * (K1 + 1) / (n + norm) for t, n in count.items()}
    weights.update(dict.fromkeys(name_terms(filename), 1.0))
    return _sparse(weights)


def query_vector(query: str):
    """None when the question has no usable word."""
    words = set(terms(query))
    return _sparse(dict.fromkeys(words | {"name:" + t for t in words}, 1.0)) if words else None


def merge(dense: list, keyword: list, limit: int) -> list:
    """Reciprocal rank fusion with Qdrant's formula, 1 / (k + position from 0).

    Unlike the server's own fusion, hits with equal scores share one position,
    and what is still level goes by dense position, file name and passage. Near
    copies (weekly minutes, orders) often have equal keyword scores. Without
    this the point ids decide, and those are different at every upload.
    """
    score: dict = {}
    point: dict = {}
    for hits in (dense, keyword):
        place = 0
        for pos, h in enumerate(hits):
            if pos and hits[pos - 1].score - h.score > TIE * max(1.0, abs(h.score)):
                place = pos
            score[h.id] = score.get(h.id, 0.0) + 1 / (RRF_K + place)
            point.setdefault(h.id, h)
    dense_place = {h.id: pos for pos, h in enumerate(dense)}
    best = sorted(score, key=lambda i: (-score[i], dense_place.get(i, len(dense)),
                                        point[i].payload["filename"], point[i].payload["chunk_index"]))
    return [point[i].model_copy(update={"score": score[i]}) for i in best[:limit]]
