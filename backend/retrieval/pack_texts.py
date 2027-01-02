"""What prompts, tool descriptions and the FAQ say when a pack is off (ADR 0015).

The texts themselves describe a full Munin and stay free of conditions. With both packs
on, ``fit`` returns its argument and nothing here has any effect. Without one, the
passages below are replaced, so that the model is not sent to a tool it does not have.
They are replaced here and not by markers in the texts, because the persona files are
deployed apart from the service and an edition may bring its own.

tests/test_packs.py fails when a text still names a tool of a missing pack, and when an
entry here matches nothing any more: whoever rewords a prompt finds out there.
"""
from __future__ import annotations

import re
from functools import cache

import packs

KEEP = None


def line(start: str) -> re.Pattern:
    """The whole line that starts like this, with its line break."""
    return re.compile("^" + re.escape(start) + r".*\n?", re.M)


def block(first: str, last: str) -> re.Pattern:
    """From ``first`` up to and including ``last`` and the blank lines after it."""
    return re.compile(re.escape(first) + r".*?" + re.escape(last) + r"\n*", re.S)


# (passage, without corpus, without science, without both). KEEP: stays as it is. Words
# match over a line break too. In this order: a later entry sees what an earlier one left.
SWAPS = (
    # -- core_prompt.txt, also in the tool descriptions of set_plan and tool_search
    ("a single paper_lookup, ", KEEP, "", ""),
    ("citation-graph traversal, Semantic Scholar lookups, ", KEEP, "citation-graph traversal, ", ""),
    (", citation export, and more", KEEP, ", and more", ", and more"),
    ("do not fall back to web_search, paper_search, or a general",
     "do not fall back to web_search or a general", KEEP, "do not fall back to web_search or a general"),
    ("(for example get_citations, export_citations, or transcribe_equation)",
     "(for example s2_get_citations, export_citations, or transcribe_equation)",
     "(for example get_citations or transcribe_equation)", "(for example transcribe_equation)"),

    # -- shared/personas: chat
    ("fans out across the local corpus, open-access papers, and the web and returns ranked, tiered hits",
     "fans out across open-access papers and the web and returns ranked, tiered hits",
     "fans out across the local corpus and the web and returns ranked, tiered hits",
     "runs several wordings of the question on the web and returns ranked hits"),
    ("paper_search + semantic_scholar_search + web_search",
     "semantic_scholar_search + web_search", "paper_search + web_search", "web_search"),
    ("paper_lookup for a known DOI, ", KEEP, "", ""),
    ("do not paper_search, web_search, or `search` for data",
     "do not web_search or `search` for data", KEEP, "do not web_search or `search` for data"),
    (line("- For BibTeX or other formatted citations of DOIs"), KEEP, "", ""),
    (line("- When a paper search result includes a `download_url` field"), KEEP, KEEP, ""),
    (line("- If a paper result carries a `contributors` array"), "", KEEP, ""),
    (", one DOI): skip `search`", KEEP, KEEP, "): skip `search`"),

    # -- shared/personas: research
    ("resolve them first with `paper_lookup` (by DOI) or by fetching", KEEP,
     "resolve them first by fetching", "resolve them first by fetching"),
    ("across the local paper corpus, open-access papers (Semantic Scholar), and the web, deduplicates across those tiers,",
     "across open-access papers (Semantic Scholar) and the web, deduplicates across those tiers,",
     "across the local paper corpus and the web, deduplicates across those tiers,",
     "across several wordings of the question on the web, deduplicates the hits,"),
    (', `mode="compare"` to contrast several)', KEEP, KEEP, ")"),
    (line("- Did a particular paper look foundational?"), KEEP, KEEP, ""),
    ("`paper_lookup` and `get_citations` / `get_references`",
     "`paper_lookup` and `s2_get_citations` / `s2_get_references`",
     "`get_citations` / `get_references`", KEEP),
    (line("- Is a specific author central to the topic?"), "", KEEP, ""),
    ("on the DOIs of interest → get_citations → get_references",
     "on the DOIs of interest → s2_get_citations → s2_get_references", KEEP, "on the pages of interest"),
    (line("- search → get_author_papers on key authors"), "", KEEP, ""),
    (line("- search → semantic_scholar_search with a year filter"), KEEP, "", ""),
    ("Only the narrower tools (paper_search, semantic_scholar_search) take a",
     "Only the narrower tools (semantic_scholar_search, web_search) take a",
     "Only the narrower tools (paper_search, web_search) take a",
     "Only the narrower web_search takes a"),
    ("It already ranks the LOCAL corpus first and branches out to Semantic Scholar and the web itself when the "
     "local results are thin (the local corpus is deliberately curated and INCOMPLETE), so do not hand-chain "
     "`paper_search` and `semantic_scholar_search` for that.",
     "It already asks Semantic Scholar first and branches out to the web itself when that is thin, so do not "
     "hand-chain `semantic_scholar_search` and `web_search` for that.",
     "It already ranks the LOCAL corpus first and branches out to the web itself when the local results are thin "
     "(the local corpus is deliberately curated and INCOMPLETE), so do not hand-chain `paper_search` and "
     "`web_search` for that.",
     "It already asks the web in several wordings, so do not hand-chain `web_search` for that."),
    ("the answer lives in the LOCAL corpus, which `search` ranks first; if that comes back thin, `paper_search` is "
     "the narrower follow-up, not `semantic_scholar_search`.",
     "there is no paper corpus of the group here: look in the user's uploads (`search_user_docs`), then on the web, "
     "and say so.",
     "the answer lives in the LOCAL corpus, which `search` ranks first; if that comes back thin, `paper_search` is "
     "the narrower follow-up.",
     "there is no paper corpus of the group here: look in the user's uploads (`search_user_docs`), then on the web, "
     "and say so."),
    ("When you already have a specific DOI or paper identifier, read it directly with `source` instead of searching "
     "for a paper you already have the id for. Do NOT `semantic_scholar_search`, `web_search`, or otherwise branch "
     "out when the user handed you a specific DOI to read - `source` alone answers it; branching wastes the S2 "
     "quota and is the wrong move for a paper you can already identify.",
     KEEP,
     "When you already have a specific DOI or paper identifier, read it directly with `source` instead of searching "
     "for a paper you already have the id for. Only papers of the local corpus can be read that way; for another "
     "one ask for its URL or its file.",
     "A paper cannot be read by its DOI or title here: look for its page with `search`, or ask for its URL or file."),
    (", not `source` (which is for papers by DOI/id/title), and not a web search", KEEP, KEEP, ", not with a web search"),
    (line("- Search both the local paper corpus AND Semantic Scholar AND the web"),
     "- Search both Semantic Scholar AND the web when a topic spans multiple domains. `search` does this automatically.\n",
     "- Search both the local paper corpus AND the web when a topic spans multiple domains. `search` does this automatically.\n",
     ""),
    # Also in the chat persona and in the description of ask_clarification.
    ("`search`, `paper_search`, ", "`search`, ", KEEP, "`search`, "),
    ("`semantic_scholar_search`, `create_artifact`", KEEP, "`create_artifact`", "`create_artifact`"),
    ("burns through the user's S2 quota, ", KEEP, "", ""),
    (line("- Citation network exploration"), KEEP, KEEP, ""),
    ("whether each claim came from Semantic Scholar, the local paper corpus, the web, or a combination.",
     "whether each claim came from Semantic Scholar, the web, or both.",
     "whether each claim came from the local paper corpus, the web, or both.",
     "which page or document each claim came from."),
    ("(corpus_paper / oa_paper / web)", "(oa_paper / web)", "(corpus_paper / web)", "(web)"),
    (line("- If a paper result includes a `download_url` field"), KEEP, KEEP, ""),
    (line("- If a paper result includes a `contributors` field"), "", KEEP, ""),
    (line("- If a tool result includes an `applied_tags` field"), "", KEEP, ""),
    ("fetch with `paper_lookup` or `web_fetch` first", KEEP, "fetch with `web_fetch` first", "fetch with `web_fetch` first"),

    # The suggestion for a new chat that asks for a citation network.
    ("Explore citations", KEEP, KEEP, "Summarize a page"),
    ("for a specific paper", KEEP, KEEP, "from its address"),
    ("Look up the paper with DOI 10.1111/j.1745-7254.2008.00726.x and explore its citation network. What papers "
     "cite it and what does it build on?", KEEP, KEEP,
     "Read a web page for me and summarize what it says and what it bases that on. I will send the address next."),

    # -- shared/personas: code
    (line("- If a result includes a `download_url` field"), KEEP, KEEP, ""),
    (block("=== LAB DATA ===", "=== END LAB DATA ==="), KEEP, "", ""),

    # -- mcp/schemas.py
    ("wait or try a paper_search / semantic_scholar_search instead",
     "wait or try a semantic_scholar_search instead", "wait or try a paper_search instead", "wait first"),
    ("""{"doi":"..."}, {"arxiv":"..."}, {"url":"..."}, or {"title":"..."} (fuzzy; may return outcome='ambiguous' with candidates).""",
     """{"doi":"..."}, {"arxiv":"..."} or {"url":"..."}. A title alone cannot be looked up here: search for it first.""",
     """{"doi":"..."}, {"arxiv":"..."}, {"url":"..."}, or {"title":"..."} (fuzzy; may return outcome='ambiguous' with """
     """candidates). By DOI or title only papers of the local corpus are found.""",
     """{"url":"..."} for a web page or {"document_id":"..."} for an upload. Papers cannot be looked up by DOI or title here."""),
    ("""e.g. [{"doi": "10.1038/nature12373"}] or [{"title": "AlphaFold structure prediction"}], or a document""",
     """e.g. [{"doi": "10.1038/nature12373"}], or a document""", KEEP,
     """e.g. [{"url": "https://example.org/page"}], or a document"""),
    ("it supersedes read_paper (use mode='summary') and compare_papers (use mode='compare'), and adds two modes those "
     "lacked. mode='qa' answers", KEEP, KEEP, "mode='summary' gives an overview. mode='qa' answers"),
    (" Prefer this over read_paper/compare_papers.", KEEP, KEEP, ""),
    (" (like read_paper); qa =", KEEP, KEEP, "; qa ="),
    (" compare = side-by-side markdown over 2-5 refs;", KEEP, KEEP, ""),
    ("bias for summary/compare", KEEP, KEEP, "bias for summary"),
    (" Bare DOI strings are accepted too.", KEEP, KEEP, ""),
    ("Find and rank the evidence relevant to a topic across three tiers in one call: the local curated corpus "
     "(corpus_paper), external open-access papers via Semantic Scholar (oa_paper), and the web (web).",
     "Find and rank the evidence relevant to a topic across two tiers in one call: external open-access papers via "
     "Semantic Scholar (oa_paper) and the web (web).",
     "Find and rank the evidence relevant to a topic across two tiers in one call: the local curated corpus "
     "(corpus_paper) and the web (web).",
     "Find and rank the web pages relevant to a topic in one call."),
    ("the ranker prefers the corpus, then OA, and caps web", "the ranker prefers OA and caps web",
     "the ranker prefers the corpus and caps web", "only the few best pages come back"),
    ("If a sub-corpus scope is active (e.g. a #group tag), `coverage_note` reports 'X in scope, Y consortium-wide' so "
     "a scoping gap is not misread as a missing paper.",
     "`coverage_note` names what this installation cannot search.",
     KEEP, "`coverage_note` names what this installation cannot search."),
    ("few strong scholarly hits", KEEP, KEEP, "few strong hits"),
    (" Use depth='deep' to include the web tier.", KEEP, KEEP, ""),
    ("It already runs the corpus, Semantic Scholar and web tiers for you",
     "It already runs the Semantic Scholar and web tiers for you", "It already runs the corpus and web tiers for you",
     "It already runs the web search for you"),
    ("do NOT hand-chain paper_search, semantic_scholar_search or web_search after it",
     "do NOT hand-chain semantic_scholar_search or web_search after it",
     "do NOT hand-chain paper_search or web_search after it", "do NOT hand-chain web_search after it"),
    ("normal = start local (corpus, then Semantic Scholar) and escalate to the web only if those come up short;",
     "normal = start with Semantic Scholar and escalate to the web only if that comes up short;",
     "normal = start local (corpus) and escalate to the web only if that comes up short;",
     "normal = search the web;"),
    ("deep = include the web from the start. Default normal, which is usually right: the tool escalates on its own.",
     KEEP, KEEP, "deep = the same here."),
    ("Optional {year: '2020-2024'} applied to the scholarly tier, and {tags: [...]} to override the active sub-corpus scope.",
     "Optional {year: '2020-2024'} applied to the scholarly tier.",
     "Optional {tags: [...]} to override the active sub-corpus scope.", "Has no effect on this installation."),
    ("labkit fits, EPR, citation export", KEEP, "data files", "data files"),
    (block("labkit (", "`labkit.guide()` lists the API), "), KEEP, "", ""),
    ("search / paper_search / web_search / source", "search / web_search / source", KEEP, "search / web_search / source"),
    ("'find papers that cite a DOI', ", KEEP, KEEP, ""),
    ("so branch out to semantic_scholar_search when hits are thin", KEEP, "so branch out to web_search when hits are thin", KEEP),
    ("broader coverage than the local corpus but slower and it uses the S2 quota, so prefer paper_search first and "
     "branch here when local hits are thin or off-corpus", "it uses the S2 quota", KEEP, KEEP),
    ("Cascades through three sources in order: (1) local Qdrant papers corpus — fastest, carries citation-graph "
     "counts from Neo4j, (2) Semantic Scholar — richest metadata with TLDR summaries and open-access PDF links when "
     "available, (3) Crossref — most reliable for recent DOIs.",
     "Cascades through two sources in order: (1) Semantic Scholar - richest metadata with TLDR summaries and "
     "open-access PDF links when available, (2) Crossref - most reliable for recent DOIs.", KEEP, KEEP),
    ("Only fails if all three miss. Safe to call on any DOI; no need to restrict to papers in the local corpus.",
     "Only fails if both miss. Safe to call on any DOI.", KEEP, KEEP),
    (" If the user wants broader coverage across the whole Semantic Scholar graph (~200M papers), use "
     "`s2_get_citations` instead.", KEEP, "", KEEP),
    (" If the user wants broader coverage across the whole Semantic Scholar graph (~200M papers), use "
     "`s2_get_references` instead.", KEEP, "", KEEP),
    (" Broader than `get_citations` (which only sees our curated local corpus) but slower (two S2 API calls per invocation).",
     " Slow: two S2 API calls per invocation.", KEEP, KEEP),
    (" Any citation whose DOI is in our local corpus also gets a `download_url` + `local_pdf_available: True` so you can "
     "direct the user to the local PDF.", "", KEEP, KEEP),
    (" Broader than `get_references` (which only sees our curated local corpus).", "", KEEP, KEEP),
    (", and `download_url` + `local_pdf_available: True` for any reference that happens to be in the local corpus.",
     ".", KEEP, KEEP),
    # MODEL_NOTES
    ("Skip search when the user gave a DOI, arXiv id or URL", KEEP, KEEP, "Skip search when the user gave a URL"),
    ("A hit that is a scholarly paper is read with source (by DOI, arXiv id or URL), which quotes the full text. For a "
     "literature question, search, which ranks the corpus and Semantic Scholar above the web, is the better first call.",
     "A hit that is a scholarly paper is read with source (by DOI, arXiv id or URL), which quotes the full text. For a "
     "literature question, search, which ranks Semantic Scholar above the web, is the better first call.",
     "A hit that is a scholarly paper is read with source (by URL, or by DOI if it is in the corpus), which quotes the "
     "full text. For a literature question, search, which ranks the corpus above the web, is the better first call.",
     "A page is read with source (by URL), which quotes its text."),
    ("with its DOI or URL", KEEP, KEEP, "with its URL"),

    # -- source_ledger.py: nobody checks the records against the DOI registry
    ("the server fills in each checked reference", KEEP, "the server fills in each reference", "the server fills in each reference"),
    ("the full, checked reference", KEEP, "the full reference", "the full reference"),

    # -- config/faq.yml
    ("`source` reads a paper or page and answers grounded questions about it (or compares several)", KEEP, KEEP,
     "`source` reads a page or an uploaded document and answers grounded questions about it"),
    (", never by #tag", "", KEEP, ""),
    ("finds papers and web sources across the local corpus, Semantic Scholar and the web",
     "finds papers and web sources across Semantic Scholar and the web",
     "finds papers and web sources across the local corpus and the web", "finds sources on the web"),
)


def _pattern(passage) -> re.Pattern:
    if isinstance(passage, re.Pattern):
        return passage
    return re.compile(r"\s+".join(re.escape(word) for word in re.split(r"\s+", passage)))


@cache
def _active_swaps() -> tuple:
    corpus, science = packs.on("corpus"), packs.on("science")
    if corpus and science:
        return ()
    column = 3 if not (corpus or science) else 1 if science else 2
    return tuple((_pattern(row[0]), row[column]) for row in SWAPS if row[column] is not KEEP)


def fit(text: str) -> str:
    """``text`` as it is right for the active packs."""
    for pattern, new in _active_swaps():
        text = pattern.sub(lambda _m, new=new: new, text)
    return text


def fit_all(value):
    """``fit`` for every string inside dicts and lists, keys excepted."""
    if not _active_swaps():
        return value
    if isinstance(value, str):
        return fit(value)
    if isinstance(value, dict):
        return {k: fit_all(v) for k, v in value.items()}
    if isinstance(value, list):
        return [fit_all(v) for v in value]
    return value
