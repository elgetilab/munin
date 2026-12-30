"""What the other modes of the document tools give on the committed questions (core slice C7):
which file, where exactly, and reading on from there. The tools are called as the model
calls them, and only what is left after the cut to the result limit counts.

    backend/benchmarks/munin_bench/docsearch/run.sh <tag> --tools

``files``: is the right file in the answer of mode "files", and in the default answer?
``read``: does source, mode "text", show the quote when it starts at the best place of that file?
``exact``: for questions that name a code (LP-2212, FB-6/112): is its file in the answer of
mode "exact", and in the default answer to the same code? Whether the model picks the right
mode is not measured here: that needs a model (tool_cases.py).
"""
from __future__ import annotations

import json
import re

from .score import contains

# A word with a digit and a sign or a capital letter in it, as people copy it from a paper.
CODE = re.compile(r"(?<!\S)(?=\S*\d)(?=\S*[-/A-Z])[\w#][\w./-]{3,}\w(?!\S)")


def code_of(query: str) -> str | None:
    found = CODE.findall(query)
    return max(found, key=len) if found else None


def _names(answer: dict) -> list[str]:
    return [r["filename"] for r in answer.get("results") or []]


async def measure(questions: list[dict]) -> dict[str, dict]:
    """{question: {measure: 0 or 1}}. The user is set and the files are uploaded."""
    from mcp.executor import execute_mcp_tool
    from tool_result import lean_result, truncate_tool_result

    async def ask(tool: str, **arguments) -> dict:
        out = await execute_mcp_tool(tool, arguments)
        if out.get("error"):
            raise SystemExit(f"{tool} failed: {out['error']}")
        return json.loads(truncate_tool_result(lean_result(tool, out)))

    per_query = {}
    for q in questions:
        fuzzy = q["format"] == "scan"
        default = await ask("search_user_docs", query=q["query"])
        files = await ask("search_user_docs", query=q["query"], mode="files")
        hit = next((r for r in files["results"] if r["filename"] == q["file"]), None)
        got = {"default_has_file": q["file"] in _names(default), "files_has_file": hit is not None,
               "files_first": _names(files)[:1] == [q["file"]], "files_twice": len(set(_names(files))) < len(_names(files)),
               "default_shows_quote": any(r["filename"] == q["file"] and contains(r["content"], q["quote"], fuzzy=fuzzy)
                                          for r in default["results"]), "read_shows_quote": False}
        if hit:
            part = await ask("source", refs=[{"document_id": hit["document_id"], "start": hit.get("start", 0)}], mode="text")
            got["read_shows_quote"] = contains(re.sub(r"\[(page|sheet) .*\]\n", "", part.get("text", "")), q["quote"], fuzzy=fuzzy)
        if code := code_of(q["query"]):
            exact = await ask("search_user_docs", query=code, mode="exact")
            same = await ask("search_user_docs", query=code)
            got |= {"exact_has_file": q["file"] in _names(exact), "code_default_has_file": q["file"] in _names(same)}
        per_query[q["id"]] = {k: float(v) for k, v in got.items()}
    return per_query


def table(per_query: dict[str, dict], questions: list[dict]) -> str:
    groups = {g: [q["id"] for q in questions if g in ("all", q["group"])]
              for g in ["all", *sorted({q["group"] for q in questions})]}
    names = list(dict.fromkeys(k for v in per_query.values() for k in v))
    out = ["| | " + " | ".join(groups) + " |", "|---" * (len(groups) + 1) + "|"]
    for name in names:
        cells = []
        for ids in groups.values():
            got = [per_query[i][name] for i in ids if name in per_query[i]]
            cells.append(f"{int(sum(got))} of {len(got)}")
        out.append(f"| {name} | " + " | ".join(cells) + " |")
    return "\n".join(out)
