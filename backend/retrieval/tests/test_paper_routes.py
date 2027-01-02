"""The routes that moved out of main.py (core slice E2): same addresses, same order,
same answers' shape, and standing where they stood between the others."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import corpus_routes  # noqa: E402
import main  # noqa: E402
import paper_routes  # noqa: E402

CORPUS = [
    ("GET", "/api/embedding_map", None),
    ("GET", "/api/tags/{kind}/{slug}/papers", None),
    ("GET", "/api/tags", None),
    ("POST", "/api/admin/ingest", None),
]
PAPERS = [
    ("GET", "/citations/{doi:path}", "CitationsResponse"),
    ("GET", "/references/{doi:path}", "ReferencesResponse"),
    ("GET", "/author/{author_name}/papers", "AuthorPapersResponse"),
    ("GET", "/co-authors/{author_id}", "CoAuthorsResponse"),
    ("GET", "/graph/stats", "GraphStatsResponse"),
    ("GET", "/paper/{doi:path}/pdf", None),
    ("GET", "/paper/{doi:path}/pdf/exists", None),
    ("POST", "/search/hybrid", "HybridSearchResponse"),
    ("POST", "/search/similar-by-authors", "SimilarByAuthorsResponse"),
    ("GET", "/paper/{doi:path}/enriched", "EnrichedPaper"),
]


def _shape(router):
    return [(*sorted(r.methods), r.path, r.response_model.__name__ if r.response_model else None)
            for r in router.routes]


def test_the_routes_themselves():
    assert _shape(corpus_routes.router) == CORPUS
    assert _shape(paper_routes.router) == PAPERS


def test_they_stand_where_they_stood():
    """The order decides which of two matching routes answers."""
    paths = list(main.app.openapi()["paths"])
    for block, before, after in (
        (CORPUS, "/api/chat/completions/{stream_id}/cancel", "/api/profile"),
        (PAPERS, "/retrieve", "/deepresearch/status/{request_id}"),
    ):
        want = [before, *(p.replace(":path", "") for _, p, _ in block), after]
        i = paths.index(before)
        assert paths[i:i + len(want)] == want
