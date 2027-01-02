"""Answers that go through the checks after a turn, for answer_checks_probe.py.

Twenty-two are the ends of answers real models wrote, as the published scorecards in
docs/paper-kit/scorecards keep them (data/answer_checks_recorded.json says which). The
others are made up, and everything the tools and the registries say is made up too.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAPER = "https://search.lab.example/paper"


def _record(title, authors, year, journal="Journal of Molecular Biology", short="J Mol Biol", volume="220",
            page="779-788"):
    return {"title": [title], "author": [{"given": g, "family": f} for g, f in authors],
            "issued": {"date-parts": [[year]]}, "container-title": [journal], "short-container-title": [short],
            "volume": volume, "page": page}


FOLD = _record("Folding of a small protein followed by exchange", [("Andrej", "Sali"), ("Mark", "Bycroft")], 1991)
SPIN = _record("Spin labels <i>in</i> lipid bilayers &amp; membranes", [("Ute", "Kern"), ("Jan", "Ravn")], 2012,
               "Biophysical Journal", "Biophys J", "101", "100-110")
# What the registries answer: a record, 404 (no such DOI), "handle" (registered, not with
# Crossref), 500, "429" (too many requests, then the record of FOLD), "garbage".
REGISTRY = {
    "10.1000/fold.1": FOLD, "10.1000/spin.2": SPIN, "10.1000/code.5": FOLD,
    "10.1000/other.3": _record("Radicals and radical pairs in photosynthesis", [("A.", "Anger")], 1996),
    "10.1000/nope.9": 404, "10.5281/zenodo.77": "handle", "10.1000/down.4": 500, "10.1000/busy.6": "429",
    "10.1000/odd.7": "garbage", "10.1016/0022-2836(91)90127-x": FOLD,
    "10.1002/pi.6383": _record("Graphene and silicone rubber elastomers", [("Li", "Zhang")], 2022, "Polymer International",
                               "Polym Int", "71", "1-9"),
}

PAPERS = {"results": [
    {"title": "Folding of a small protein followed by exchange", "doi": "10.1000/fold.1", "year": 1990,
     "authors": ["Andrej Sali", "Mark Bycroft"], "url": "https://example.org/fold",
     "download_url": f"{PAPER}/10.1000%2Ffold.1/pdf"},
    {"title": "Spin labels in lipid bilayers and membranes", "doi": "10.1000/spin.2", "authors": ["Ute Kern"]},
    {"title": "Transient EPR of three-spin systems in glass", "doi": "10.1000/other.3", "authors": ["Omar Diaz"]},
    {"title": "A paper that no registry knows about", "doi": "10.1000/nope.9", "authors": ["Ida Brandt"]}]}
PAGES = {"results": [{"title": "A page about membranes", "url": "https://example.org/membranes",
                      "snippet": "Loura et al. looked at this."}]}
FIGURE = {"ok": True, "artifacts": [{"id": "art_0a1b2c3d", "filename": "fig 1.png", "content_type": "image/png",
                                     "external_url": "/api/artifacts/art_0a1b2c3d/fig%201.png"}]}
DOCUMENT = {"id": "art_9f8e7d6c", "title": "Report", "content_type": "text/markdown", "version": 2}

CASES: list[dict] = []


def case(name, answer, *tools, **more):
    """One answer after the given tool calls: (tool, arguments, result)."""
    steps = [{"text": more.pop("before", ""), "calls": list(tools)}] if tools else []
    CASES.append({"name": name, "turns": [{"user": more.pop("user", "What is known?"),
                                           "steps": [*steps, {"text": answer}]}], **more})


def turns(name, *steps_of_turns, **more):
    CASES.append({"name": name, "turns": [{"user": u, "steps": s} for u, s in steps_of_turns], **more})


find = ("semantic_scholar_search", {"query": "folding"}, PAPERS)
web = ("web_search", {"query": "membranes"}, PAGES)
plot = ("run_python", {"code": "plot()"}, FIGURE)
write = ("create_artifact", {"title": "Report", "content": "x"}, DOCUMENT)

for n, kept in enumerate(json.loads((HERE / "data" / "answer_checks_recorded.json").read_text("utf-8"))):
    # With and without a search, so that names and DOIs are found and not found.
    case(f"recorded {kept['from']}", kept["text"], *([find, web] if n % 2 else []),
         citecheck="off" if n % 7 == 3 else "warn")

# -- nothing to say
case("plain answer", "Water boils at 100 C at sea level.")
case("empty answer", "")
case("only spaces and a rule", "   \n\n---\n")
case("a grounded name", "Sali et al. followed the folding [S1].", find)

# -- links to files
case("invented file link", "Your figure: ![fig](/api/artifacts/art_ffff/plot.png)")
case("invented file link after a retry with a tool", "Your figure: /api/artifacts/art_ffff/plot.png",
     forced=[plot], after_forced="Here it is: [A1]")
case("real file link", "Your figure: ![fig](/api/artifacts/art_0a1b2c3d/fig%201.png)", plot)
case("a real and two invented file links", "See /api/artifacts/art_0a1b2c3d/fig%201.png, "
     "/api/artifacts/zz/b.csv and /api/artifacts/aa/a.csv.", plot)
turns("a file of an earlier turn", ("Plot it", [{"text": "", "calls": [plot]}, {"text": "Done: [A1]"}]),
      ("Again?", [{"text": "It is still /api/artifacts/art_0a1b2c3d/fig%201.png and [A1]."}]))

# -- links to papers
case("invented paper link", f"See [the paper]({PAPER}/10.1109%2Fhpcs.2005.55/pdf).")
case("real paper link", f"See [the paper]({PAPER}/10.1000%2Ffold.1/pdf).", find)
case("paper links, one of them real, twice", f"{PAPER}/10.1000%2Ffold.1/pdf {PAPER}/10.9%2Fb/pdf {PAPER}/10.9%2Fa/pdf "
     f"{PAPER}/10.9%2Fa/pdf", find)
case("paper link on another host", "https://search.other.example/paper/10.1%2Fx/pdf")
turns("a paper link of an earlier turn counts as invented",
      ("Find it", [{"text": "", "calls": [find]}, {"text": "Found it [S1]."}]),
      ("Link?", [{"text": f"{PAPER}/10.1000%2Ffold.1/pdf"}]))

# -- names
case("invented author", "Bazzi et al. introduced it.")
case("several invented authors, one twice", "Bazzi et al. and Gonzalez-Rodriguez et al.; Knight MJ et al., Le Guyader "
     "et al. and again Bazzi et al. said so, as did Munin et al.", web)
case("a name only the page's text has", "Loura et al. looked at this.", web)
case("a name the user wrote", "Wingler et al. is about bias.", user="What do Wingler et al. say?")
case("accents and umlauts", "Repáková et al. und Müller-Plathe et al. zeigten das; Ørsted et al. nicht.", web)
turns("a name of an earlier turn", ("Find it", [{"text": "", "calls": [find]}, {"text": "Kern et al. [S2]"}]),
      ("More", [{"text": "Kern et al. and Novak et al. agree."}]),
      ("More", [{"text": "Novak et al. wrote it."}]))

# -- DOIs, mode warn
case("unregistered DOI", "As shown (DOI 10.1000/nope.9).")
case("wrong year and pages", "1. Sali A, Bycroft M (1985). Folding of a small protein followed by exchange. *J Mol Biol* "
     "220:12-30. https://doi.org/10.1000/fold.1")
case("wrong journal", "Sali et al. (1991), *Nature* 220, 779-788, doi 10.1000/fold.1.")
case("wrong author", "Kovacs et al. (1991) showed it, 10.1000/fold.1.")
case("DOI of another paper", '- "Magnetic resonance of iron in blood plasma" (1996). https://doi.org/10.1000/other.3')
case("DOIs in a table", "| Paper | DOI |\n|---|---|\n| Sali A, (1970) | 10.1000/fold.1 |\n| None | 10.1000/nope.9 |\n\nDone.")
case("DOI in code", "```bibtex\n@article{a, doi={10.1000/nope.9}, year={1950}}\n```\nand 10.1000/code.5 is fine.")
case("unclosed code block", "```\n10.1000/nope.9\n")
case("two bad DOIs on a line", "10.1000/nope.9 and (1950) 10.1000/fold.1.")
case("registries that fail", "10.1000/down.4, 10.1000/busy.6, 10.1000/odd.7 and 10.5281/zenodo.77 (1999).")
case("old DOI with brackets in a link", "([text](https://doi.org/10.1016/0022-2836(91)90127-X))(see there) (1991).")
case("more DOIs than are looked up", "\n".join(f"- 10.1000/many.{n}" for n in range(45)))
case("carriage returns and a null", "Bazzi et al.\r\nDOI 10.1000/nope.9\r\n\x00 end")
case("everything wrong at once", f"Bazzi et al. (1950), 10.1000/nope.9, {PAPER}/10.9%2Fz/pdf, "
     "/api/artifacts/qq/q.png.\n\nDone. The updated report is now in the side panel. I read the full text.", forced=None)

# -- the ledger
case("ids become references", "Folding is slow [S1], labels move [S2; S3] and [S4]. The page [S5] agrees.", find, web)
case("a name only the registry has", "Ravn et al. wrote it [S2].", find)
case("unknown ids", "This [S9] and [S1, S42] and 【S2】.", find)
case("typed references and DOIs of known sources", "Shown before (10.1000/fold.1).\n\n"
     "1. Sali A, Bycroft M (1989). Folding of a small protein followed by exchange. J Mol Biol. https://doi.org/10.1000/fold.1\n"
     "2. Kern U, (2012). Spin labels in lipid bilayers and membranes. 10.1000/spin.2: why it matters for us here", find)
case("an id as a link and a DOI in an address", "[S1](https://wrong.example) and https://example.org/papers/10.1000/fold.1", find)
case("no ledger", "Folding [S1], 10.1000/fold.1 (1991), Sali et al.", find, ledger=False)
case("a DOI the user gave", "It is [S1]; also 10.1000/spin.2.", user="Read 10.1000/spin.2 please")
turns("sources over three turns", ("Find", [{"text": "", "calls": [find]}, {"text": "See [S1]."}]),
      ("Pages", [{"text": "", "calls": [web]}, {"text": "See [S5] and [S4]."}]),
      ("Again", [{"text": "Both [S1, S5], and Anger et al."}]))

# -- said but not done
case("claims a document", "Done. The updated report is now in the side panel (version 3).")
case("claims a document, retry works", "Done. The updated report is now in the side panel (version 3).",
     forced=[write], after_forced="The report is in the side panel now.")
case("claims a document that was written", "The report is now at version 2.", write)
case("claims to have read", "I read the full text and verified it against your data.")
case("claims to have read, in German", "Ich habe den Text vollständig gelesen. Die Daten passen.")
case("announces and does nothing", "I'll compile it now.")

# -- steps with text
case("text between tool calls", "Membranes are made of lipids, and the page that was found says how they are studied. " * 4, web,
     before=f"Let me look at {PAPER}/10.9%2Fz/pdf and /api/artifacts/qq/q.png, as Bazzi et al. said.")
case("text before a tool call and a thin answer", "Done.", web,
     before=f"Bazzi et al.: {PAPER}/10.9%2Fz/pdf and /api/artifacts/qq/q.png.")

# -- mode enforce
case("corrected", "As shown (DOI 10.1000/nope.9) by Bazzi et al. in water.", citecheck="enforce",
     revised="<answer>\nAs shown by others in clean cold water, many times.\n</answer>")
case("corrected in part", "Sali et al. (1950) 10.1000/fold.1. And 10.1000/nope.9 too, as is known.", citecheck="enforce",
     revised="Sali et al. (1991) 10.1000/fold.1. And 10.1000/nope.9 too, as is known.")
case("correction lost the file", "10.1000/nope.9 /api/artifacts/art_0a1b2c3d/fig%201.png", plot, citecheck="enforce",
     revised="10.1000/other /api/artifacts/nothing/here.png and more words")
case("correction failed", "10.1000/nope.9 is it.", citecheck="enforce", revised=None)
case("only a name to correct", "Bazzi et al. introduced it in the lab.", citecheck="enforce",
     revised="Others introduced it in the lab, as it seems.")
case("nothing to correct", "Sali et al. (1991), 10.1000/fold.1.", citecheck="enforce", revised="never asked")

# -- turns that end otherwise
case("no check of DOIs", "Bazzi et al. 10.1000/nope.9 (1950)", citecheck="off")
case("the model breaks off", f"Bazzi et al. 10.1000/nope.9 {PAPER}/10.9%2Fz/pdf and [S1]", find, breaks="engine gone")
case("not saved", f"Bazzi et al. 10.1000/nope.9 and {PAPER}/10.9%2Fz/pdf [S1]", find, ephemeral=True)
