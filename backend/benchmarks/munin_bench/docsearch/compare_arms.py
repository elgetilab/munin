"""Compare arms of the document-search track with today, question by question.

  python -m munin_bench.docsearch.compare_arms --today T.json [--before B.json] ARM.json ... > table.md

Pure arithmetic on finished scorecards. The set is small and the arm is chosen
on it, so the usual intervals flatter the winner. `split_halves` therefore
chooses on one half and measures on the other.
"""
from __future__ import annotations

import argparse
import collections
import json
import tempfile
from pathlib import Path

import numpy as np

from ..metrics.bootstrap import paired_bootstrap
from .run import FIX, joined, load
from .score import slices

MAIN = "passage_recall@10"   # C5's Recall@10, for the passage that holds the answer
RESAMPLES = 10_000
EN_FLOOR = -0.05             # C5: English may lose less than 5 points


def read(path: str) -> dict:
    card = json.loads(Path(path).read_text("utf-8"))
    return {"tag": card["meta"]["tag"], "meta": card["meta"],
            "pq": card["tasks"]["docsearch"]["search_user_docs"]["per_query"]}


def diff(arm: dict, ref: dict, ids: list[str], metric: str = MAIN) -> dict:
    return paired_bootstrap([arm["pq"][i][metric] for i in ids], [ref["pq"][i][metric] for i in ids],
                            n_resamples=RESAMPLES)


def won_lost(arm: dict, ref: dict, ids: list[str]) -> tuple[int, int]:
    d = [arm["pq"][i][MAIN] - ref["pq"][i][MAIN] for i in ids]
    return sum(x > 0 for x in d), sum(x < 0 for x in d)


def exact_low(n: int, won: float, lost: float) -> float:
    """The lower bound of the paired bootstrap without drawing: Recall@10 is 0
    or 1, so each question adds +1, 0 or -1 and the sum has a known
    distribution. A drawn bound can jump by a whole question with the seed."""
    step = np.zeros(2 * n + 1)
    step[[0, 1, 2]] = lost / n, 1 - (won + lost) / n, won / n
    total = np.fft.irfft(np.fft.rfft(step) ** n, 2 * n + 1)   # index = sum + n
    return (int(np.searchsorted(np.cumsum(total), 0.025)) - n) / n


def by_file_low(arm: dict, ref: dict, questions: list[dict], draws: int = 20_000, seed: int = 42) -> float:
    """The lower bound when whole files are drawn instead of single questions:
    questions about one file are not independent of each other."""
    groups: dict[str, list[float]] = {}
    for q in questions:
        groups.setdefault(q["file"], []).append(arm["pq"][q["id"]][MAIN] - ref["pq"][q["id"]][MAIN])
    total, size = (np.array([f(v) for v in groups.values()]) for f in (sum, len))
    pick = np.random.default_rng(seed).integers(0, len(size), (draws, len(size)))
    return float(np.percentile(total[pick].sum(1) / size[pick].sum(1), 2.5))


def meets_c5(arm: dict, ref: dict, by: dict[str, list[str]]) -> bool:
    low = lambda g: exact_low(len(by[g]), *won_lost(arm, ref, by[g]))   # noqa: E731
    return low("group=de") > 0 and low("group=en") > EN_FLOOR


def pass_chance(n: int, won: float, lost: float) -> float:
    """How often C5's English test passes with n questions, if an arm truly wins
    and loses these shares of them."""
    logf = np.concatenate([[0.0], np.cumsum(np.log(np.arange(1, n + 1)))])
    chance = 0.0
    for w in range(n + 1):
        p_w = np.exp(logf[n] - logf[w] - logf[n - w] + w * np.log(won) + (n - w) * np.log(1 - won))
        if p_w < 1e-7:
            continue
        lo, hi = -1, n - w   # the most losses that still pass; -1: none does
        while lo < hi:
            mid = (lo + hi + 1) // 2
            lo, hi = (mid, hi) if exact_low(n, w, mid) > EN_FLOOR else (lo, mid - 1)
        k, q = np.arange(lo + 1), lost / (1 - won)   # losses among the questions not won
        chance += p_w * np.exp(logf[n - w] - logf[k] - logf[n - w - k] + k * np.log(q)
                               + (n - w - k) * np.log(1 - q)).sum()
    return float(chance)


def places(arm: dict, ids: list[str]) -> dict[str, int]:
    """Where the first passage with the answer stands. Reranking can only move
    up what is in the list, so "6-10" and "11-50" are what it could win."""
    out = dict.fromkeys(("1-5", "6-10", "11-50", "lower", "not indexed", "file in 10, passage not"), 0)
    for i in ids:
        r = arm["pq"][i]
        rank = round(1 / r["passage_mrr"]) if r["passage_mrr"] else None
        if rank:
            out["1-5" if rank <= 5 else "6-10" if rank <= 10 else "11-50"] += 1
        else:
            out["lower" if r["indexed"] else "not indexed"] += 1
        out["file in 10, passage not"] += bool(r["indexed"] and r["file_recall@10"] and not r["passage_recall@10"])
    return out


def split_halves(arms: list[dict], ref: dict, by: dict[str, list[str]], repeats: int = 2000, seed: int = 42) -> dict:
    """Choose the arm with the best Recall@10 on one random half (equal: the
    better reciprocal rank), then measure it against today on the other half.
    Halves are drawn inside each language group. The spread is over splits of
    this one set and is not a confidence interval for new questions."""
    groups = {g: by[g] for g in by if g.startswith("group=")}
    ids = [i for g in groups.values() for i in g]
    at = {i: n for n, i in enumerate(ids)}
    everyone = [ref, *arms]
    score = {m: np.array([[a["pq"][i][m] for i in ids] for a in everyone]) for m in (MAIN, "passage_mrr", "visible")}
    rng = np.random.default_rng(seed)
    chosen: collections.Counter = collections.Counter()
    gains = collections.defaultdict(list)
    for _ in range(repeats):
        first: list[int] = []
        second: dict[str, list[int]] = {}
        for g, members in groups.items():
            mixed = rng.permutation([at[i] for i in members])
            first += list(mixed[:len(mixed) // 2])
            second[g] = list(mixed[len(mixed) // 2:])
        best = max(range(len(everyone)),
                   key=lambda a: (score[MAIN][a, first].mean(), score["passage_mrr"][a, first].mean()))
        chosen[everyone[best]["tag"]] += 1
        second["all"] = [i for part in second.values() for i in part]
        for g, part in second.items():
            for m in (MAIN, "visible"):
                gains[g, m].append(score[m][best, part].mean() - score[m][0, part].mean())
    return {"repeats": repeats, "chosen": dict(chosen.most_common()),
            "gain": {f"{g} {m}": {"mean": float(np.mean(v)), "p5": float(np.percentile(v, 5)),
                                  "p95": float(np.percentile(v, 95)), "above_zero": float(np.mean(np.array(v) > 0))}
                     for (g, m), v in gains.items()}}


def effect(arms: list[dict], key: str, on, off, ids: list[str], metric: str = MAIN) -> tuple[int, dict] | None:
    """What one switch does, averaged over all arms that come in both forms.
    Steadier than one arm, and nothing is chosen for it."""
    form = lambda a: tuple(sorted((k, str(v)) for k, v in a["meta"]["arm"].items() if k != key))   # noqa: E731
    value = lambda a: a["meta"]["arm"][key]   # noqa: E731
    offs = {form(a): a for a in arms if value(a) == off}
    pairs = [(a, offs[form(a)]) for a in arms if value(a) == on and form(a) in offs]
    if not pairs:
        return None
    side = lambda n: [float(np.mean([p[n]["pq"][i][metric] for p in pairs])) for i in ids]   # noqa: E731
    return len(pairs), paired_bootstrap(side(0), side(1), n_resamples=RESAMPLES)


def lost_since(before: dict, now: dict, questions: list[dict]) -> list[str]:
    """Questions with the answer among the first ten before, and now in a worse
    place or outside the cut tool result."""
    return [q["id"] for q in questions if before["pq"][q["id"]][MAIN] and any(
        now["pq"][q["id"]][m] < before["pq"][q["id"]][m] - 1e-9 for m in ("passage_mrr", "visible"))]


def _pts(d: dict) -> str:
    return f"{100 * d['mean_diff']:+.1f} [{100 * d['ci_low']:+.1f}, {100 * d['ci_high']:+.1f}]"


def _moved(a: dict, ref: dict, ids: list[str]) -> str:
    return "{}, {}".format(*won_lost(a, ref, ids))


def _table(head: list[str], rows: list[list]) -> str:
    return "\n".join(["| " + " | ".join(head) + " |", "|---" * len(head) + "|",
                      *("| " + " | ".join(map(str, r)) + " |" for r in rows)]) + "\n"


def report(today: dict, arms: list[dict], questions: list[dict], before: dict | None = None) -> str:
    by = slices(questions)
    groups = [g for g in by if g.startswith("group=")]
    mean = lambda a, ids, m: f"{100 * np.mean([a['pq'][i][m] for i in ids]):.1f}"   # noqa: E731
    out = ["### Scores, percent", "",
           _table(["arm", "passages", "indexed", "R@5", "R@10", *(f"R@10 {g[6:]}" for g in groups), "file R@10", "visible"],
                  [[a["tag"], a["meta"]["passages"], mean(a, by["all"], "indexed"), mean(a, by["all"], "passage_recall@5"),
                    mean(a, by["all"], MAIN), *(mean(a, by[g], MAIN) for g in groups),
                    mean(a, by["all"], "file_recall@10"), mean(a, by["all"], "visible")] for a in [today, *arms]]),
           f"### Difference to {today['tag']}, points, 95 percent interval", "",
           _table(["arm", "R@10 all", *(f"R@10 {g[6:]}" for g in groups), "en: won, lost", "R@5 all", "visible all", "C5"],
                  [[a["tag"], _pts(diff(a, today, by["all"])), *(_pts(diff(a, today, by[g])) for g in groups),
                    _moved(a, today, by.get("group=en", [])), _pts(diff(a, today, by["all"], "passage_recall@5")), _pts(diff(a, today, by["all"], "visible")),
                    "yes" if {"group=de", "group=en"} <= set(by) and meets_c5(a, today, by) else "no"] for a in arms])]
    if {"group=de", "group=en"} <= set(by):
        rows = []
        for a in arms:
            cells = []
            for g in ("group=de", "group=en"):
                for ids in (by[g], [i for i in by[g] if today["pq"][i]["indexed"] or a["pq"][i]["indexed"]]):
                    cells.append(f"{100 * exact_low(len(ids), *won_lost(a, today, ids)):+.1f} (n={len(ids)})")
            rows.append([a["tag"], *cells])
        out += ["### Lower bounds of C5 in R@10, points, exact", "",
                "A question whose file is not indexed is 0 in every arm. It cannot be lost and pulls the bound to zero.", "",
                _table(["arm", "de, all", "de, indexed only", "en, all", "en, indexed only"], rows)]
    if "group=en2" in by:
        rows = []
        for a in arms:
            new = [q for q in questions if q["group"] == "en2"]
            read_now = [q for q in new if today["pq"][q["id"]]["indexed"] or a["pq"][q["id"]]["indexed"]]
            for name, part in (("all", new), ("indexed only", read_now)):
                ids = [q["id"] for q in part]
                low = exact_low(len(ids), *won_lost(a, today, ids))
                rows.append([a["tag"], name, len(ids), _moved(a, today, ids), _pts(diff(a, today, ids)),
                             f"{100 * low:+.1f}", f"{100 * by_file_low(a, today, part):+.1f}",
                             "yes" if low > EN_FLOOR else "no"])
        out += ["### The second English set alone, difference in R@10, points", "",
                _table(["arm", "questions", "n", "won, lost", "95 percent interval", "lower bound, exact",
                        "lower bound, whole files drawn", "above -5"], rows)]
    more = (("passage_recall@5", "R@5"), ("passage_mrr", "MRR"), ("visible", "visible"))
    out += [f"### The first places and what the model sees, by language, difference to {today['tag']}", "",
            _table(["arm", *(f"{short} {g[6:]}" for _, short in more for g in groups if g != "group=cross")],
                   [[a["tag"], *(_pts(diff(a, today, by[g], m)) for m, _ in more for g in groups if g != "group=cross")]
                    for a in arms])]
    for key in ("type=", "format="):
        names = [n for n in by if n.startswith(key)]
        out += [f"### R@10 by {key[:-1]}, difference to {today['tag']}", "",
                _table(["arm", *(f"{n[len(key):]} (n={len(by[n])})" for n in names)],
                       [[a["tag"], *(_pts(diff(a, today, by[n])) for n in names)] for a in arms])]
    rows = []
    for name, key, on, off in (("keywords, against none", "keywords", True, False),
                               ("256 tokens, against 512", "chunk_tokens", 256, 512)):
        cells = [effect([today, *arms], key, on, off, by[g], m) for g, m in
                 [("all", MAIN), *((g, MAIN) for g in groups), ("all", "visible")]]
        if all(cells):
            rows.append([name, cells[0][0], *(_pts(c[1]) for c in cells)])
    if rows:
        out += ["### One switch, averaged over the arms that have both forms", "",
                _table(["switch", "pairs", "R@10 all", *(f"R@10 {g[6:]}" for g in groups), "visible all"], rows)]
    where = list(places(today, []))
    out += ["### Place of the answer, number of questions", "",
            _table(["arm", *where], [[a["tag"], *places(a, by["all"]).values()] for a in [today, *arms]])]
    if before:
        lost = lost_since(before, today, questions)
        fmt = {q["id"]: q["format"] for q in questions}
        count = collections.Counter(fmt[i] for i in lost)
        names = sorted(count)
        rows = []
        for a in arms:
            back = collections.Counter(fmt[i] for i in lost if all(
                a["pq"][i][m] >= before["pq"][i][m] - 1e-9 for m in ("passage_mrr", "visible")))
            rows.append([a["tag"], *(f"{back[n]} of {count[n]}" for n in names),
                         len(lost_since(before, a, questions))])
        out += [f"### Questions that {today['tag']} answers worse than {before['tag']}, and how many each arm wins back", "",
                _table(["arm", *names, "all that are worse than before"], rows)]
    s = split_halves(arms, today, by)
    out += [f"### Choose on one half, measure on the other ({s['repeats']} splits)", "",
            "Chosen: " + ", ".join(f"{t} {100 * n / s['repeats']:.0f}%" for t, n in s["chosen"].items()), "",
            _table(["on the other half", "mean gain", "5 to 95 percent of splits", "splits above 0"],
                   [[k, f"{100 * v['mean']:+.1f}", f"{100 * v['p5']:+.1f} to {100 * v['p95']:+.1f}",
                     f"{100 * v['above_zero']:.0f}%"] for k, v in s["gain"].items()])]
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--today")
    ap.add_argument("--power", nargs=3, type=int, metavar=("N", "WON", "LOST"),
                    help="only print how often C5's English test passes with more questions, if of N "
                    "questions WON are truly won and LOST are lost")
    ap.add_argument("--before", help="an older scorecard, to see what was lost since and what comes back")
    ap.add_argument("--fixtures", type=Path, default=FIX)
    ap.add_argument("--both-sets", action="store_true", help="for scorecards of run.py --both-sets")
    ap.add_argument("arms", nargs="*")
    a = ap.parse_args()
    if a.power:
        n, won, lost = a.power
        sizes = (n, 200, 260, 400, 540, 700, 900)
        print(_table(["English questions", "chance to pass"],
                     [[m, f"{100 * pass_chance(m, won / n, lost / n):.0f}%"] for m in sizes]))
        return
    if not a.today or not a.arms:
        ap.error("give --today and at least one arm")
    today, arms = read(a.today), [read(p) for p in a.arms]
    before = read(a.before) if a.before else None
    for c in [*arms, *([before] if before else [])]:
        if c["meta"]["fixture_sha256"] != today["meta"]["fixture_sha256"]:
            raise SystemExit(f"{c['tag']}: other files or questions than {today['tag']}")
    with tempfile.TemporaryDirectory() as tmp:
        questions = load(joined(Path(tmp)) if a.both_sets else a.fixtures)[1]
    print(report(today, arms, questions, before))


if __name__ == "__main__":
    main()
