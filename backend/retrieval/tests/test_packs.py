"""MUNIN_PACKS (packs.py, pack_texts.py, ADR 0015): what is there and what is said in each
of the four modes. pack_probe.py collects it, one process per mode, because the packs are
read at import as in the real service."""
import json
import os
import re
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
APP = HERE.parent
sys.path.insert(0, str(APP))

import pack_texts  # noqa: E402
import packs  # noqa: E402
import tool_traits  # noqa: E402

MODES = {"corpus,science": {"corpus", "science"}, "corpus": {"corpus"}, "science": {"science"}, "": set()}
REDUCED = [m for m in MODES if m != "corpus,science"]
# What a text must not speak of without the pack, besides the names of its tools.
WORDS = {
    "corpus": r"#tag|#group|contributor|applied_tags|neo4j|corpus_paper|(?<!admin-)curated|consortium",
    "science": r"labkit|semantic scholar|\bS2\b|crossref|oa_paper|3D viewer",
}


def _env(**env) -> dict:
    base = {k: v for k, v in os.environ.items() if k not in ("MUNIN_PACKS", "MUNIN_CORPUS", "MUNIN_DISABLED_TOOLS")}
    return {**base, "PYTHONPATH": str(APP), "PYTHONDONTWRITEBYTECODE": "1", "MUNIN_SKILLS": "on",
            "MUNIN_SEARCH_GATHER": "on", **env}


@cache
def probe(mode: str | None, **_) -> dict:
    with tempfile.TemporaryDirectory() as d:
        env = _env(SEARXNG_URL="http://127.0.0.1:9") | ({} if mode is None else {"MUNIN_PACKS": mode})
        p = subprocess.run([sys.executable, str(HERE / "pack_probe.py"), f"{d}/out.json"], env=env, cwd=APP,
                           capture_output=True, text=True, timeout=300)
        assert p.returncode == 0, p.stderr[-4000:]
        return json.loads(Path(d, "out.json").read_text())


def _off(mode: str) -> set:
    return set().union(*(packs.PACKS[p].tools for p in set(packs.PACKS) - MODES[mode]))


# -- the setting

@pytest.mark.parametrize("env,want", [
    ({}, {"corpus", "science"}),
    ({"MUNIN_PACKS": ""}, set()),
    ({"MUNIN_PACKS": " "}, set()),
    ({"MUNIN_PACKS": "none"}, set()),
    ({"MUNIN_PACKS": "Science , corpus"}, {"corpus", "science"}),
    ({"MUNIN_PACKS": "corpus"}, {"corpus"}),
    ({"MUNIN_CORPUS": "0"}, {"science"}),
    ({"MUNIN_CORPUS": "0", "MUNIN_PACKS": "corpus"}, set()),
    ({"MUNIN_CORPUS": "1", "MUNIN_PACKS": "science"}, {"science"}),
])
def test_the_setting(env, want):
    assert packs.resolve(env) == want


@pytest.mark.parametrize("value", ["sience", "corpus,none", "corpus science"])
def test_an_unknown_pack_stops_the_start(value):
    with pytest.raises(packs.PackError, match="MUNIN_PACKS names .*corpus and science"):
        packs.resolve({"MUNIN_PACKS": value})
    p = subprocess.run([sys.executable, "-c", "import main"], env=_env(MUNIN_PACKS=value), cwd=APP,
                       capture_output=True, text=True, timeout=120)
    assert p.returncode and "MUNIN_PACKS names" in p.stderr


# -- the table

def test_every_tool_belongs_to_exactly_one_part():
    parts = [packs.CORE_TOOLS, *(p.tools for p in packs.PACKS.values())]
    ours = set(tool_traits._CORE)
    assert set().union(*parts) == ours, "put the new tool into packs.py: core, corpus or science"
    assert sum(map(len, parts)) == len(ours)


def test_every_router_of_the_table_is_included_behind_its_guard():
    main = (APP / "main.py").read_text()
    for pack in packs.PACKS.values():
        for module in pack.routes:
            assert f'dependencies=packs.guard("{module}")' in main


def test_every_startup_step_and_hook_of_the_table_is_asked_for():
    code = "".join(p.read_text() for p in (*APP.glob("*.py"), *APP.glob("mcp/**/*.py")) if p.name != "packs.py")
    for pack in packs.PACKS.values():
        for part in pack.startup | pack.hooks:
            assert f'packs.has("{part}")' in code, part


def test_asking_for_something_unknown_fails_loudly():
    with pytest.raises(packs.PackError):
        packs.on("science ")
    with pytest.raises(KeyError):
        packs.has("neo4")


# -- both packs on: nothing changes

def test_unset_and_both_named_are_the_same():
    assert probe(None) == probe("corpus,science")
    full = probe(None)
    assert full["active"] == full["system"] == ["corpus", "science"]
    assert set(full["tools"]) == set(tool_traits._CORE)
    assert full["citecheck"] != "off" and all(full["labkit"]) and full["neo4j_tried"] and full["enriched"]
    assert full["general"]["search"]["result"]["coverage_note"] is None


def test_with_both_packs_no_text_is_touched():
    assert pack_texts._active_swaps() == ()
    text = {"a": ["x"]}
    assert pack_texts.fit_all(text) is text


# -- a pack off

@pytest.mark.parametrize("mode", REDUCED)
def test_its_tools_are_gone_everywhere(mode):
    d, off = probe(mode), _off(mode)
    assert d["active"] == d["system"] == [p for p in packs.PACKS if p in MODES[mode]]
    assert set(d["tools"]) == set(tool_traits._CORE) - off
    assert not off & set(d["core_tools"])
    for names in d["schema"].values():
        assert names and not off & set(names)
    assert not off & {t["name"] for t in d["mcp"]["tools"]}
    for name in off:
        assert "Unknown tool" in d["call"][name], name
        assert name not in d["found"][name]
        assert "Unknown tool" in str(d["mcp_call"][name]), name
    for name in set(d["call"]) - off:
        assert "Unknown tool" not in d["call"][name], name


@pytest.mark.parametrize("mode", REDUCED)
def test_no_text_speaks_of_what_is_not_there(mode):
    d = probe(mode)
    names = "|".join(sorted(_off(mode)))
    words = [WORDS[p] for p in packs.PACKS if p not in MODES[mode]]
    pattern = re.compile("|".join([rf"(?<![A-Za-z0-9_])(?:{names})(?![A-Za-z0-9_])", *words]), re.I)
    found = []
    for where, text in d["texts"].items():
        if where == "capabilities":     # says in one line that they are missing
            text = re.sub(r"  - (?:The|There is no) shared paper corpus.*", "", text)
        if where == "cite rule":        # S2 is the id of a source there
            text = text.replace("S1, S2", "S1")
        found += [f"{where}: ...{text[max(0, m.start() - 60):m.end() + 40]!r}" for m in pattern.finditer(text)]
    assert not found, "\n".join(found) + "\n\nAdd the passage to pack_texts.py."


@pytest.mark.parametrize("column,mode", [(1, "science"), (2, "corpus"), (3, "")])
def test_every_replacement_still_finds_its_passage(column, mode):
    """A reworded prompt must not leave a dead entry behind. The entries run in order, so
    this replays them over the full texts and looks at what each one finds."""
    full = [text for where, text in probe(None)["texts"].items()]
    # JSON in the probe escapes quotes; the texts themselves have them plain.
    full += [t.replace('\\"', '"').replace("\\n", "\n") for t in full]
    dead = []
    for row in pack_texts.SWAPS:
        if row[column] is pack_texts.KEEP:
            continue
        pattern = pack_texts._pattern(row[0])
        if not any(pattern.search(t) for t in full):
            dead.append(getattr(row[0], "pattern", row[0]))
        full = [pattern.sub(lambda _m: row[column], t) for t in full]
    assert not dead, dead


@pytest.mark.parametrize("mode", REDUCED)
def test_topics_and_skills_go_with_their_pack(mode):
    full, d = probe(None), probe(mode)
    assert set(full["faq"]) - set(d["faq"]) == (set() if "corpus" in MODES[mode] else {"knowledge_scope"})
    assert set(full["skills"]) - set(d["skills"]) == (
        set() if "science" in MODES[mode] else {"citations", "epr", "labkit"})
    assert d["skills"]


@pytest.mark.parametrize("mode", REDUCED)
def test_the_router_leads_to_profiles_with_tools(mode):
    d = probe(mode)
    assert set(d["profiles"]) <= set(d["personas"])
    for profile in d["profiles"]:
        assert {"search", "source"} <= set(d["schema"][profile])


@pytest.mark.parametrize("mode", ["science", ""])
def test_routes_of_the_corpus_answer_404_with_a_code(mode):
    d = probe(mode)
    assert len(d["routes"]) == 14
    for route, (status, body) in d["routes"].items():
        assert status == 404, route
        assert body["detail"]["error"] == {"code": "pack_off", "pack": "corpus",
                                           "message": "This installation has no paper corpus."}, route
    assert d["openapi"] == probe(None)["openapi"]


@pytest.mark.parametrize("mode", REDUCED)
def test_hooks_and_connections_go_with_their_pack(mode):
    d, science = probe(mode), "science" in MODES[mode]
    assert (d["citecheck"] == "off") is not science
    assert bool(d["labkit"][0]) is bool(d["labkit"][1]) is science
    assert bool(d["enriched"]) is science
    assert d["neo4j_tried"] is ("corpus" in MODES[mode])


# -- the general tools

def test_search_asks_only_what_there_is():
    asked = {m: probe(m)["general"]["search"] for m in MODES}
    assert asked["corpus,science"]["asked"][0] == "corpus" and "evidence" in asked["corpus,science"]["asked"]
    # A scope tag keeps a search off the web only where there is a corpus to scope.
    assert asked["science"]["asked"] == ["s2", "web"]
    assert asked[""]["asked"] == ["web"]
    assert "s2" not in asked["corpus"]["asked"]
    assert len(asked["science"]["result"]["ranked"]) == 3
    assert len(asked[""]["result"]["ranked"]) == 5      # nothing else to keep places for
    assert asked["science"]["result"]["coverage_note"] == (
        "This installation has no paper corpus; that is not a gap in the evidence.")
    assert "no Semantic Scholar search" in asked["corpus"]["result"]["coverage_note"]
    assert "no paper corpus and no Semantic Scholar search" in asked[""]["result"]["coverage_note"]
    # Without any paper source the web is the evidence, and three pages are not thin.
    assert asked["science"]["result"]["thin_evidence"] and not asked[""]["result"]["thin_evidence"]


def test_source_reads_what_it_can_and_says_what_it_cannot():
    none, science, corpus = (probe(m)["general"] for m in ("", "science", "corpus"))
    for what in ("source doi", "source title"):
        assert none[what]["asked"] == [] and none[what]["result"]["outcome"] == "unresolved"
        assert "cannot look up papers" in none[what]["result"]["reason"]
    assert none["source doi url"]["asked"] == ["page"]
    assert "pages" not in none and none["source url"]["asked"] == ["page"]
    assert none["source compare"]["asked"] == []
    assert "cannot look" in none["source compare"]["result"]["failed"][0]["error"]
    # With the science pack compare takes papers only, as it always did.
    assert none["source compare pages"]["asked"] == corpus["source compare pages"]["asked"] == ["page", "page"]
    assert science["source compare pages"]["asked"] == []

    assert science["source doi"]["asked"] == ["s2", "crossref"]
    assert "no paper corpus" in science["source title"]["result"]["reason"]
    for g in (none, science):
        assert "does not have" in g["source evidence"]["result"]["error"].replace("\n", " ")

    assert corpus["source doi"]["asked"] == ["local"]
    assert "does not look papers up elsewhere" in corpus["source doi"]["result"]["reason"]
    assert corpus["source doi url"]["asked"] == ["local", "page"]
    assert corpus["source evidence"]["asked"] == ["evidence"]


def test_deep_research_follows_references_only_with_science():
    assert {m: probe(m)["general"]["snowball"]["asked"] for m in MODES} == {
        "corpus,science": ["references"], "science": ["references"], "corpus": [], "": []}


def test_deep_research_reads_a_web_page_that_carries_a_doi():
    asked = {m: probe(m)["general"]["deep research web hit with doi"]["asked"] for m in MODES}
    assert asked[""] == ["web", "page"]
    assert asked["corpus"][-2:] == ["local", "page"]
    assert "page" not in asked["science"] + asked["corpus,science"]


def test_web_search_asks_registries_about_its_hits_only_with_science():
    asked = {m: set(probe(m)["general"]["web_search"]["asked"]) for m in MODES}
    outside = {"s2", "crossref", "eutils.ncbi.nlm.nih.gov"}
    assert outside <= asked["science"] and "local" not in asked["science"]
    assert outside | {"local"} <= asked["corpus,science"]
    assert asked["corpus"] == {"127.0.0.1", "local"}
    assert asked[""] == {"127.0.0.1"}
    for mode in MODES:
        assert len(probe(mode)["general"]["web_search"]["result"]["results"]) == 3


def test_what_the_web_tools_answer_leads_to_something():
    for mode in MODES:
        g = probe(mode)["general"]
        blocked, down = g["web_fetch blocked"]["result"]["error"], g["web_search down"]["result"]["warning"]
        assert ("Unpaywall" in blocked and "by DOI" in blocked) is ("science" in MODES[mode])
        assert ("Look for another copy with `search`" in blocked) is ("science" not in MODES[mode])
        assert ("direct URL or DOI if they have one" in down) is bool(MODES[mode])
        assert "direct URL" in down


def test_compare_is_offered_everywhere():
    for mode in MODES:
        d = probe(mode)
        offer = json.loads(d["texts"]["tool source"])["inputSchema"]["properties"]["mode"]["enum"]
        assert {"compare", "summary"} <= set(offer)
    said = probe("")["texts"]
    assert "mode='compare'" in said["tool source"] and "compare_papers" not in said["tool source"]
    assert "compares several" in said["faq agents"] and 'mode="compare"' in said["persona research"]


# -- what stays

def test_a_saved_protein_still_opens_without_science():
    p = subprocess.run([sys.executable, str(HERE / "test_structure_route.py")], env=_env(MUNIN_PACKS="none"),
                       cwd=APP, capture_output=True, text=True, timeout=180)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]


def test_an_extension_tool_is_in_no_pack():
    code = ("import extension_loader as l; from mcp.schemas import MCP_TOOLS; "
            "print(l.load_all(), 'part_lookup' in MCP_TOOLS)")
    env = _env(MUNIN_PACKS="", MUNIN_EXTENSIONS="sample_ext")
    env["PYTHONPATH"] = os.pathsep.join([str(HERE / "sample_extension"), str(APP)])
    p = subprocess.run([sys.executable, "-c", code], env=env, cwd=APP, capture_output=True, text=True, timeout=120)
    assert p.stdout.strip() == "['sample_ext'] True", p.stderr[-2000:]


def test_lite_is_science_without_corpus():
    lite = (APP.parent / "docker" / "lite.yml")
    if not lite.is_file():
        lite = Path("/repo/backend/docker/lite.yml")
    if not lite.is_file():
        pytest.skip("needs the repository")
    text = lite.read_text()
    assert "MUNIN_CORPUS=0" in text and "MUNIN_PACKS=${MUNIN_PACKS-science}" in text
    assert "MUNIN_DISABLED_TOOLS=${MUNIN_DISABLED_TOOLS:-compile_latex}" in text
