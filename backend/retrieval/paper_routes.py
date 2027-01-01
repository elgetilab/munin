"""Routes of the paper corpus: PDFs, the citation graph, authors, hybrid search.

Moved out of main.py as they were (core slice E2). main.py includes this router where
the routes stood, because the order decides which of two matching routes answers.
Without the corpus pack they answer 404 (packs.py).
"""

import logging

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

import packs
import database  # for the runtime-configurable PAPERS_COLLECTION / paper encoder
from database import get_neo4j, get_pdf_path, get_qdrant
from models import (
    AuthorNode, AuthorPapersResponse, CitationsResponse, CoAuthorNode, CoAuthorsResponse,
    EnrichedPaper, GraphStatsResponse, HybridSearchRequest, HybridSearchResponse, PaperNode,
    ReferencesResponse, RetrievedDocument, SimilarByAuthorsRequest, SimilarByAuthorsResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter()


# ==============================================================================
# Enrichment Helper Functions (used by API endpoints)
# ==============================================================================
# These helper functions are used by the hybrid search and enrichment endpoints
# get_citation_counts for DOIs is also in mcp/tools/papers.py for MCP tool use


# ==============================================================================
# Enrichment Helper Functions
# ==============================================================================
def get_citation_counts(dois: list[str]) -> dict[str, dict]:
    """
    Get citation and reference counts for a list of DOIs from Neo4j.

    Returns dict mapping DOI -> {citation_count, reference_count}
    """
    neo4j = get_neo4j()
    if not neo4j or not dois:
        return {}

    try:
        with neo4j.session() as session:
            # Match on the indexed doi_key so a case-variant node pair is
            # found by one lookup; counts are summed back onto the DOI the
            # caller asked for. See _doi_key.
            variants = [{"want": d, "key": _doi_key(d)} for d in dois if d]
            result = session.run("""
                UNWIND $variants AS v
                OPTIONAL MATCH (p:Paper {doi_key: v.key})
                OPTIONAL MATCH (citing:Paper)-[:CITES]->(p)
                OPTIONAL MATCH (p)-[:CITES]->(referenced:Paper)
                RETURN v.want AS doi,
                       count(DISTINCT citing) as citation_count,
                       count(DISTINCT referenced) as reference_count
            """, variants=variants)

            merged: dict[str, dict] = {}
            for r in result:
                cur = merged.setdefault(
                    r["doi"], {"citation_count": 0, "reference_count": 0}
                )
                cur["citation_count"] += r["citation_count"]
                cur["reference_count"] += r["reference_count"]
            return merged
    except Exception as e:
        logger.exception("Citation count lookup failed")
        return {}


def get_paper_ids_citation_counts(paper_ids: list[str]) -> dict[str, dict]:
    """
    Get citation and reference counts for a list of paper IDs from Neo4j.

    Returns dict mapping paper_id -> {citation_count, reference_count, doi}
    """
    neo4j = get_neo4j()
    if not neo4j or not paper_ids:
        return {}

    try:
        with neo4j.session() as session:
            result = session.run("""
                UNWIND $paper_ids AS pid
                OPTIONAL MATCH (p:Paper {paper_id: pid})
                OPTIONAL MATCH (citing:Paper)-[:CITES]->(p)
                OPTIONAL MATCH (p)-[:CITES]->(referenced:Paper)
                RETURN pid as paper_id,
                       p.doi as doi,
                       count(DISTINCT citing) as citation_count,
                       count(DISTINCT referenced) as reference_count
            """, paper_ids=paper_ids)

            return {
                r["paper_id"]: {
                    "doi": r["doi"],
                    "citation_count": r["citation_count"],
                    "reference_count": r["reference_count"]
                }
                for r in result
                if r["paper_id"]
            }
    except Exception as e:
        logger.exception("Paper ID citation count lookup failed")
        return {}


def compute_citation_score(citation_count: int, max_citations: int) -> float:
    """
    Compute normalized citation score (0-1).

    Uses log scaling to handle papers with very high citation counts.
    """
    import math
    if max_citations <= 0 or citation_count <= 0:
        return 0.0

    # Log-scaled normalization
    log_count = math.log1p(citation_count)
    log_max = math.log1p(max_citations)

    return min(1.0, log_count / log_max) if log_max > 0 else 0.0


def get_authors_other_papers(doi: str, limit: int = 20) -> list[dict]:
    """
    Get other papers by the same authors as a given paper.

    Returns list of paper dicts with citation info.
    """
    neo4j = get_neo4j()
    if not neo4j:
        return []

    try:
        with neo4j.session() as session:
            result = session.run("""
                // Find the source paper and its authors
                MATCH (source:Paper {doi: $doi})<-[:AUTHORED]-(author:Author)
                // Find other papers by these authors
                MATCH (author)-[:AUTHORED]->(other:Paper)
                WHERE other.doi <> $doi
                // Get citation counts
                OPTIONAL MATCH (citing:Paper)-[:CITES]->(other)
                WITH other, count(DISTINCT citing) as citation_count,
                     collect(DISTINCT author.name) as shared_authors
                RETURN other.paper_id as paper_id,
                       other.doi as doi,
                       other.title as title,
                       other.year as year,
                       other.journal as journal,
                       other.abstract as abstract,
                       citation_count,
                       shared_authors
                ORDER BY citation_count DESC, other.year DESC
                LIMIT $limit
            """, doi=doi, limit=limit)

            return [dict(r) for r in result]
    except Exception as e:
        logger.exception("Authors other papers lookup failed")
        return []


# ==============================================================================
# PDF File Helpers
# ==============================================================================
# get_pdf_path and its filename-candidate logic now live in database.py, so
# this module and the MCP paper tools share one resolver. The local copy here
# matched only the exact lowercase filename, so /paper/{doi}/pdf 404'd on PDFs
# that were present under the registrant's original case, while read_paper
# served them fine.
# See UPLOAD-INGEST-REPAIR-PLAN.md defect 3.


async def search_papers(query: str, top_k: int = 5) -> list[RetrievedDocument]:
    """Search papers collection using SPECTER embeddings."""
    if not packs.on("corpus"):   # /retrieve asks here too
        return []
    qdrant = get_qdrant()
    embedder = database.get_paper_encoder()

    if not qdrant or not embedder:
        return []

    try:
        # Check if collection exists
        collections = qdrant.get_collections().collections
        if not any(c.name == database.PAPERS_COLLECTION for c in collections):
            return []

        # Generate query embedding (BGE prepends PAPER_QUERY_PREFIX; "" for SPECTER)
        vector = embedder.encode(database.PAPER_QUERY_PREFIX + query).tolist()

        # Search (qdrant-client 1.7+ uses query_points instead of search)
        results = qdrant.query_points(
            collection_name=database.PAPERS_COLLECTION,
            query=vector,
            limit=top_k
        )

        documents = []
        for hit in results.points:
            content = f"**{hit.payload.get('title', 'Untitled')}**\n"
            if hit.payload.get('authors'):
                authors = hit.payload['authors']
                if isinstance(authors, list):
                    content += f"Authors: {', '.join(authors[:3])}"
                    if len(authors) > 3:
                        content += " et al."
                    content += "\n"
            if hit.payload.get('year'):
                content += f"Year: {hit.payload['year']}\n"
            if hit.payload.get('abstract'):
                content += f"\n{hit.payload['abstract'][:500]}..."

            documents.append(RetrievedDocument(
                source="papers",
                content=content,
                score=float(hit.score),
                metadata={
                    "title": hit.payload.get("title"),
                    "doi": hit.payload.get("doi"),
                    "year": hit.payload.get("year"),
                    "authors": hit.payload.get("authors", [])[:5]
                }
            ))

        return documents

    except Exception as e:
        logger.exception("Papers search failed")
        return []


# ==============================================================================
# Neo4j Citation Graph Endpoints
# ==============================================================================
# ==============================================================================
# Graph DOI lookup
# ==============================================================================
def _doi_key(doi: str) -> str:
    """Normalised graph key for a DOI: lowercased, trimmed.

    Every Paper node carries `doi_key = toLower(doi)` with its own index
    (backfilled 2026-08-25 across 733,419 nodes). Matching on it rather than
    on `doi` makes lookups symmetric: 13,053 papers exist as case-variant node
    pairs, and both halves share one doi_key, so a single query finds both and
    unions their relationships.

    The previous approach -- matching `doi IN [asked, asked.lower()]` -- only
    worked when the CALLER supplied the mixed-case form. From a lowercase DOI
    there is no way to derive an arbitrary original casing, and lowercase is
    exactly what Qdrant payloads hold, so the common path stayed broken.
    """
    return (doi or "").strip().lower()


@router.get("/citations/{doi:path}", response_model=CitationsResponse)
async def get_citations(doi: str, limit: int = 20):
    """
    Get papers that cite a given paper.

    Args:
        doi: The DOI of the paper to find citations for
        limit: Maximum number of citing papers to return (default: 20)

    Returns:
        List of papers that cite the given paper
    """
    neo4j = get_neo4j()
    if not neo4j:
        raise HTTPException(
            status_code=503,
            detail="Neo4j graph database not available"
        )

    try:
        with neo4j.session() as session:
            # First get the paper's title
            key = _doi_key(doi)
            paper_result = session.run("""
                MATCH (p:Paper) WHERE p.doi_key = $key AND p.title IS NOT NULL
                RETURN p.title as title LIMIT 1
            """, key=key).single()

            paper_title = paper_result["title"] if paper_result else None

            # Get citing papers
            result = session.run("""
                MATCH (citing:Paper)-[:CITES]->(p:Paper) WHERE p.doi_key = $key
                RETURN citing.paper_id as paper_id,
                       citing.doi as doi,
                       citing.title as title,
                       citing.year as year,
                       citing.journal as journal
                ORDER BY citing.year DESC
                LIMIT $limit
            """, key=key, limit=limit)

            citing_papers = [
                PaperNode(
                    paper_id=r["paper_id"],
                    doi=r["doi"],
                    title=r["title"],
                    year=r["year"],
                    journal=r["journal"]
                )
                for r in result
            ]

        return CitationsResponse(
            doi=doi,
            paper_title=paper_title,
            citation_count=len(citing_papers),
            citing_papers=citing_papers
        )

    except Exception as e:
        logger.exception("Citations query failed")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/references/{doi:path}", response_model=ReferencesResponse)
async def get_references(doi: str, limit: int = 50):
    """
    Get papers that a given paper cites (its references).

    Args:
        doi: The DOI of the paper
        limit: Maximum number of references to return (default: 50)

    Returns:
        List of papers cited by the given paper
    """
    neo4j = get_neo4j()
    if not neo4j:
        raise HTTPException(
            status_code=503,
            detail="Neo4j graph database not available"
        )

    try:
        with neo4j.session() as session:
            # First get the paper's title
            key = _doi_key(doi)
            paper_result = session.run("""
                MATCH (p:Paper) WHERE p.doi_key = $key AND p.title IS NOT NULL
                RETURN p.title as title LIMIT 1
            """, key=key).single()

            paper_title = paper_result["title"] if paper_result else None

            # Get referenced papers
            result = session.run("""
                MATCH (p:Paper)-[:CITES]->(ref:Paper) WHERE p.doi_key = $key
                RETURN ref.paper_id as paper_id,
                       ref.doi as doi,
                       ref.title as title,
                       ref.year as year,
                       ref.journal as journal
                ORDER BY ref.year DESC
                LIMIT $limit
            """, key=key, limit=limit)

            references = [
                PaperNode(
                    paper_id=r["paper_id"],
                    doi=r["doi"],
                    title=r["title"],
                    year=r["year"],
                    journal=r["journal"]
                )
                for r in result
            ]

        return ReferencesResponse(
            doi=doi,
            paper_title=paper_title,
            reference_count=len(references),
            references=references
        )

    except Exception as e:
        logger.exception("References query failed")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/author/{author_name}/papers", response_model=AuthorPapersResponse)
async def get_author_papers(author_name: str, limit: int = 50):
    """
    Get all papers by a given author.

    Args:
        author_name: The author's name (partial match supported)
        limit: Maximum number of papers to return (default: 50)

    Returns:
        List of papers authored by matching authors
    """
    neo4j = get_neo4j()
    if not neo4j:
        raise HTTPException(
            status_code=503,
            detail="Neo4j graph database not available"
        )

    try:
        with neo4j.session() as session:
            # Find matching authors and their papers, including all authors for each paper
            result = session.run("""
                MATCH (a:Author)-[:AUTHORED]->(p:Paper)
                WHERE toLower(a.name) CONTAINS toLower($name)
                WITH a, p
                ORDER BY p.year DESC
                WITH a, collect(DISTINCT p)[..$limit] as papers
                UNWIND papers as paper
                // Get all authors for each paper
                OPTIONAL MATCH (allAuthor:Author)-[:AUTHORED]->(paper)
                WITH a, paper, collect(DISTINCT allAuthor.name) as all_authors
                RETURN a.author_id as author_id,
                       a.name as matched_author,
                       paper.paper_id as paper_id,
                       paper.doi as doi,
                       paper.title as title,
                       paper.year as year,
                       paper.journal as journal,
                       all_authors
                ORDER BY paper.year DESC
            """, name=author_name, limit=limit)

            authors_found = {}
            all_papers = []
            seen_dois = set()

            for r in result:
                # Track unique matched authors
                author_id = r["author_id"]
                if author_id and author_id not in authors_found:
                    authors_found[author_id] = AuthorNode(
                        author_id=author_id,
                        name=r["matched_author"],
                        paper_count=0
                    )
                if author_id:
                    authors_found[author_id].paper_count += 1

                # Avoid duplicate papers
                paper_key = r["doi"] or r["paper_id"]
                if paper_key and paper_key in seen_dois:
                    continue
                if paper_key:
                    seen_dois.add(paper_key)

                # Format authors list
                authors_list = r["all_authors"] or []
                authors_str = ", ".join(authors_list[:5])
                if len(authors_list) > 5:
                    authors_str += " et al."

                paper = PaperNode(
                    paper_id=r["paper_id"],
                    doi=r["doi"],
                    title=r["title"],
                    year=r["year"],
                    journal=r["journal"],
                    author_name=authors_str  # All authors, not just matched
                )
                all_papers.append(paper)

            authors_found = list(authors_found.values())

        return AuthorPapersResponse(
            author_query=author_name,
            authors_found=authors_found,
            paper_count=len(all_papers),
            papers=all_papers[:limit]
        )

    except Exception as e:
        logger.exception("Author papers query failed")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/co-authors/{author_id}", response_model=CoAuthorsResponse)
async def get_co_authors(author_id: str, limit: int = 50):
    """
    Get the co-author network for an author.

    Args:
        author_id: The author's internal ID
        limit: Maximum number of co-authors to return (default: 50)

    Returns:
        List of co-authors with shared paper counts
    """
    neo4j = get_neo4j()
    if not neo4j:
        raise HTTPException(
            status_code=503,
            detail="Neo4j graph database not available"
        )

    try:
        with neo4j.session() as session:
            # Get author name
            author_result = session.run("""
                MATCH (a:Author {author_id: $author_id})
                RETURN a.name as name
            """, author_id=author_id).single()

            author_name = author_result["name"] if author_result else None

            if not author_name:
                raise HTTPException(
                    status_code=404,
                    detail=f"Author not found: {author_id}"
                )

            # Find co-authors (authors who share papers)
            result = session.run("""
                MATCH (a:Author {author_id: $author_id})-[:AUTHORED]->(p:Paper)<-[:AUTHORED]-(coauthor:Author)
                WHERE coauthor.author_id <> $author_id
                WITH coauthor, count(p) as shared_papers
                RETURN coauthor.author_id as author_id,
                       coauthor.name as name,
                       shared_papers
                ORDER BY shared_papers DESC
                LIMIT $limit
            """, author_id=author_id, limit=limit)

            co_authors = [
                CoAuthorNode(
                    author_id=r["author_id"],
                    name=r["name"],
                    shared_papers=r["shared_papers"]
                )
                for r in result
            ]

        return CoAuthorsResponse(
            author_id=author_id,
            author_name=author_name,
            co_author_count=len(co_authors),
            co_authors=co_authors
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Co-authors query failed")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/graph/stats", response_model=GraphStatsResponse)
async def get_graph_stats():
    """
    Get statistics about the citation graph.

    Returns:
        Counts of papers, authors, and citations in the graph
    """
    neo4j = get_neo4j()
    if not neo4j:
        raise HTTPException(
            status_code=503,
            detail="Neo4j graph database not available"
        )

    try:
        with neo4j.session() as session:
            result = session.run("""
                MATCH (p:Paper)
                WITH count(p) as total_papers,
                     count(p.doi) as papers_with_doi
                MATCH (a:Author)
                WITH total_papers, papers_with_doi, count(a) as total_authors
                MATCH ()-[c:CITES]->()
                RETURN total_papers, papers_with_doi, total_authors, count(c) as total_citations
            """).single()

            if result:
                return GraphStatsResponse(
                    total_papers=result["total_papers"],
                    total_authors=result["total_authors"],
                    total_citations=result["total_citations"],
                    papers_with_doi=result["papers_with_doi"]
                )
            else:
                return GraphStatsResponse(
                    total_papers=0,
                    total_authors=0,
                    total_citations=0,
                    papers_with_doi=0
                )

    except Exception as e:
        logger.exception("Graph stats query failed")
        raise HTTPException(status_code=500, detail=str(e))


# ==============================================================================
# Paper PDF Download
# ==============================================================================
@router.get("/paper/{doi:path}/pdf")
async def download_paper_pdf(doi: str):
    """
    Download the PDF file for a paper.

    Args:
        doi: The DOI of the paper (e.g., "10.1111/j.1745-7254.2008.00726.x")

    Returns:
        The PDF file as a download

    Raises:
        404: If the PDF file is not found
    """
    pdf_path = get_pdf_path(doi)

    if not pdf_path:
        raise HTTPException(
            status_code=404,
            detail=f"PDF not found for DOI: {doi}. The paper may not have been downloaded yet."
        )

    # Generate a friendly filename for download
    # Use last part of DOI for the filename
    doi_suffix = doi.split("/")[-1] if "/" in doi else doi
    download_filename = f"{doi_suffix}.pdf"

    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=download_filename
    )


@router.get("/paper/{doi:path}/pdf/exists")
async def check_paper_pdf_exists(doi: str):
    """
    Check if a PDF file exists for a paper.

    Args:
        doi: The DOI of the paper

    Returns:
        JSON with exists status and download URL if available
    """
    pdf_path = get_pdf_path(doi)
    exists = pdf_path is not None

    response = {
        "doi": doi,
        "pdf_available": exists,
    }

    if exists:
        response["download_url"] = f"/paper/{doi}/pdf"

    return response


# ==============================================================================
# Hybrid Search Endpoints
# ==============================================================================
@router.post("/search/hybrid", response_model=HybridSearchResponse)
async def hybrid_search(request: HybridSearchRequest):
    """
    Hybrid search combining vector similarity with citation graph signals.

    The combined score is computed as:
        score = vector_weight * vector_score + citation_weight * citation_score

    Citation score is log-normalized to handle papers with very high citation counts.

    Args:
        request: HybridSearchRequest with query and scoring weights

    Returns:
        List of papers with enriched metadata and combined scores
    """
    qdrant = get_qdrant()
    embedder = database.get_paper_encoder()

    if not qdrant or not embedder:
        raise HTTPException(
            status_code=503,
            detail="Vector database or embedder not available"
        )

    # Validate weights
    if request.vector_weight + request.citation_weight == 0:
        raise HTTPException(
            status_code=400,
            detail="At least one weight must be non-zero"
        )

    try:
        # Check if collection exists
        collections = qdrant.get_collections().collections
        if not any(c.name == database.PAPERS_COLLECTION for c in collections):
            return HybridSearchResponse(
                query=request.query,
                total_results=0,
                vector_weight=request.vector_weight,
                citation_weight=request.citation_weight,
                papers=[]
            )

        # Build Qdrant filter for year range
        query_filter = None
        if request.year_min or request.year_max:
            from qdrant_client.models import Filter, FieldCondition, Range
            conditions = []
            if request.year_min:
                conditions.append(
                    FieldCondition(key="year", range=Range(gte=request.year_min))
                )
            if request.year_max:
                conditions.append(
                    FieldCondition(key="year", range=Range(lte=request.year_max))
                )
            query_filter = Filter(must=conditions)

        # Generate query embedding and search (BGE prefix on query; "" for SPECTER)
        vector = embedder.encode(database.PAPER_QUERY_PREFIX + request.query).tolist()

        # Get more results than needed for re-ranking
        fetch_k = min(request.top_k * 3, 100)

        results = qdrant.query_points(
            collection_name=database.PAPERS_COLLECTION,
            query=vector,
            limit=fetch_k,
            query_filter=query_filter
        )

        if not results.points:
            return HybridSearchResponse(
                query=request.query,
                total_results=0,
                vector_weight=request.vector_weight,
                citation_weight=request.citation_weight,
                papers=[]
            )

        # Collect DOIs for enrichment
        dois = [hit.payload.get("doi") for hit in results.points if hit.payload.get("doi")]

        # Get citation counts from Neo4j
        citation_data = get_citation_counts(dois) if dois else {}

        # Find max citations for normalization
        max_citations = max(
            (d.get("citation_count", 0) for d in citation_data.values()),
            default=1
        )

        # Min-max normalise the VECTOR score within the fetched pool before
        # mixing it with the citation score.
        #
        # WHY (measured 2026-07-28, LitSearch, scorecard `2026-07-28_litsearch`):
        # compute_citation_score log-normalises to a full [0,1] range, but
        # cosine similarities inside a top-k pool are tightly clustered — with
        # BGE-large the spread is only ~0.087. Mixing the two raw meant the
        # citation term drove ~5x more ranking variance than relevance, so the
        # nominal 0.7/0.3 relevance-first split actually behaved as ~83/17
        # citation-first: the ranker sorted by popularity and used relevance as
        # a tiebreak. On LitSearch that cost -0.368 nDCG@10 vs dense alone
        # (0.117 vs 0.485, p~0). Normalising both terms to [0,1] makes the
        # weights mean what they say.
        #
        # A degenerate pool (all-identical scores) yields v_range == 0; every
        # paper then gets vector_norm 1.0, which correctly reduces the ranking
        # to the citation term rather than dividing by zero.
        _vec_scores = [float(h.score) for h in results.points]
        _v_min = min(_vec_scores) if _vec_scores else 0.0
        _v_max = max(_vec_scores) if _vec_scores else 0.0
        _v_range = _v_max - _v_min

        # Build enriched papers with combined scores
        enriched_papers = []
        for hit in results.points:
            doi = hit.payload.get("doi")
            citation_info = citation_data.get(doi, {})
            citation_count = citation_info.get("citation_count", 0)
            reference_count = citation_info.get("reference_count", 0)

            # Compute scores
            vector_score = float(hit.score)
            citation_score = compute_citation_score(citation_count, max_citations)

            # Normalize weights
            total_weight = request.vector_weight + request.citation_weight
            norm_vector_weight = request.vector_weight / total_weight
            norm_citation_weight = request.citation_weight / total_weight

            # Rank on the pool-normalised vector score; REPORT the raw one
            # below, so the API contract for `vector_score` is unchanged.
            vector_norm = (
                (vector_score - _v_min) / _v_range if _v_range > 0 else 1.0
            )
            combined_score = (
                norm_vector_weight * vector_norm +
                norm_citation_weight * citation_score
            )

            # Get authors
            authors = hit.payload.get("authors", [])
            if isinstance(authors, list):
                authors = [a if isinstance(a, str) else a.get("name", "") for a in authors]

            enriched_papers.append(EnrichedPaper(
                paper_id=hit.id if isinstance(hit.id, str) else str(hit.id),
                doi=doi,
                title=hit.payload.get("title", "Untitled"),
                authors=authors[:10],
                year=hit.payload.get("year"),
                journal=hit.payload.get("journal"),
                abstract=hit.payload.get("abstract"),
                pdf_path=hit.payload.get("pdf_path"),
                citation_count=citation_count,
                reference_count=reference_count,
                vector_score=round(vector_score, 4),
                citation_score=round(citation_score, 4),
                combined_score=round(combined_score, 4)
            ))

        # Sort by combined score
        enriched_papers.sort(key=lambda p: p.combined_score, reverse=True)

        # Limit to top_k
        enriched_papers = enriched_papers[:request.top_k]

        return HybridSearchResponse(
            query=request.query,
            total_results=len(enriched_papers),
            vector_weight=request.vector_weight,
            citation_weight=request.citation_weight,
            papers=enriched_papers
        )

    except Exception as e:
        logger.exception("Hybrid search failed")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/search/similar-by-authors", response_model=SimilarByAuthorsResponse)
async def similar_by_authors(request: SimilarByAuthorsRequest):
    """
    Find similar papers by the same authors as a given paper.

    This is useful for exploring an author's related work when you find
    an interesting paper.

    Args:
        request: SimilarByAuthorsRequest with source DOI

    Returns:
        List of papers by the same authors, ranked by citation count
    """
    neo4j = get_neo4j()
    if not neo4j:
        raise HTTPException(
            status_code=503,
            detail="Neo4j graph database not available"
        )

    try:
        # Get source paper info
        with neo4j.session() as session:
            source_result = session.run("""
                MATCH (p:Paper {doi: $doi})
                OPTIONAL MATCH (a:Author)-[:AUTHORED]->(p)
                RETURN p.title as title,
                       collect(DISTINCT a.name) as authors
            """, doi=request.doi).single()

            if not source_result or not source_result["title"]:
                raise HTTPException(
                    status_code=404,
                    detail=f"Paper not found: {request.doi}"
                )

            source_title = source_result["title"]
            source_authors = source_result["authors"] or []

        # Get other papers by same authors
        other_papers = get_authors_other_papers(request.doi, limit=request.top_k)

        # Find max citations for normalization
        max_citations = max(
            (p.get("citation_count", 0) for p in other_papers),
            default=1
        )

        # Build enriched papers
        similar_papers = []
        for paper in other_papers:
            citation_count = paper.get("citation_count", 0)
            citation_score = compute_citation_score(citation_count, max_citations)

            similar_papers.append(EnrichedPaper(
                paper_id=paper.get("paper_id"),
                doi=paper.get("doi"),
                title=paper.get("title") or "Untitled",
                authors=paper.get("shared_authors", []),
                year=paper.get("year"),
                journal=paper.get("journal"),
                abstract=paper.get("abstract"),
                citation_count=citation_count,
                reference_count=0,  # Not fetched for performance
                vector_score=0.0,  # Not applicable
                citation_score=round(citation_score, 4),
                combined_score=round(citation_score, 4)  # Just citation score
            ))

        return SimilarByAuthorsResponse(
            source_doi=request.doi,
            source_title=source_title,
            source_authors=source_authors,
            similar_papers=similar_papers
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Similar by authors search failed")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/paper/{doi:path}/enriched", response_model=EnrichedPaper)
async def get_enriched_paper(doi: str):
    """
    Get a single paper with enriched metadata from both Qdrant and Neo4j.

    Args:
        doi: The DOI of the paper

    Returns:
        Paper with full metadata including citation counts
    """
    qdrant = get_qdrant()

    if not qdrant:
        raise HTTPException(
            status_code=503,
            detail="Vector database not available"
        )

    try:
        from qdrant_client.models import Filter, FieldCondition, MatchValue

        # Get paper from Qdrant
        results = qdrant.scroll(
            collection_name=database.PAPERS_COLLECTION,
            scroll_filter=Filter(
                must=[FieldCondition(key="doi", match=MatchValue(value=doi))]
            ),
            limit=1,
            with_payload=True
        )

        if not results[0]:
            raise HTTPException(
                status_code=404,
                detail=f"Paper not found: {doi}"
            )

        paper_data = results[0][0].payload
        paper_id = results[0][0].id

        # Get citation counts
        citation_info = get_citation_counts([doi]).get(doi, {})

        # Get authors
        authors = paper_data.get("authors", [])
        if isinstance(authors, list):
            authors = [a if isinstance(a, str) else a.get("name", "") for a in authors]

        return EnrichedPaper(
            paper_id=str(paper_id),
            doi=doi,
            title=paper_data.get("title", "Untitled"),
            authors=authors,
            year=paper_data.get("year"),
            journal=paper_data.get("journal"),
            abstract=paper_data.get("abstract"),
            pdf_path=paper_data.get("pdf_path"),
            citation_count=citation_info.get("citation_count", 0),
            reference_count=citation_info.get("reference_count", 0),
            vector_score=0.0,
            citation_score=0.0,
            combined_score=0.0
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Get enriched paper failed")
        raise HTTPException(status_code=500, detail=str(e))
