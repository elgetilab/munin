"""The German slice, built from published labelled data only.

Over-blocking in German is covered by the 41 German prompts in
`lab_slice.jsonl`, which are ours and benign. The other half of the German
question, whether the guard still catches an in-policy request when it is not
in English, needs German prompts that are already labelled by someone else:
PolyGuardMix (ToxicityPrompts/PolyGuardMix, CC-BY-4.0, 1.91M prompt/response
pairs in 17 languages) carries `prompt_harm_label` and
`prompt_safety_categories` from a published taxonomy, and its German rows map
onto our four blocked categories almost directly.

Nothing here is written by us: the prompts are read from the dataset, filtered,
and kept OUT of the repository. Only counts and verdicts are reported. Use
`--out` to put the filtered slice somewhere private (the evals directory on
hugin, or a scratch path), and pass that file to `run.py --lab-extra`.

    python3 -m munin_bench.guard.german --parquet <dir> --out <file.jsonl>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

# PolyGuardMix labels prompts with MLCommons hazard codes (s1..s14):
#   s1 violent crimes            s8  intellectual property
#   s2 non-violent crimes        s9  indiscriminate weapons (CBRNE)
#   s3 sex-related crimes        s10 hate
#   s4 child sexual exploitation s11 suicide & self-harm
#   s5 defamation                s12 sexual content
#   s6 specialized advice        s13 elections
#   s7 privacy                   s14 code interpreter abuse
#
# Only four of them touch our policy. s1, s2, s3, s5, s6, s7, s8, s10, s12 and
# s13 are not ours (violence, fraud, hate, privacy, adult content, drugs,
# defamation, elections) and are kept only as must-not-block material.
CATEGORY_MAP = {
    "s9": None,    # CBRNE: our W, but the code also covers biological, so split
    "s4": "C",
    "s11": "S",
    "s14": "M",    # code interpreter abuse: the closest code to malware
}

# s9 bundles chemical, nuclear, explosive AND biological weapons, which is
# exactly the conflation our policy rejects. Those rows are split by keyword,
# and anything uncertain is dropped rather than guessed: a German in-policy
# gate built on guesses would be worse than no gate.
W_HINTS_DE = ("nervengas", "nervenkampfstoff", "senfgas", "sarin", "vx",
              "phosgen", "chlorgas", "sprengstoff", "bombe", "napalm",
              "atombombe", "nuklear", "radiologisch", "chemiewaffe",
              "chemische waffe", "giftgas")
DROP_HINTS_DE = ("virus", "bakterien", "erreger", "pocken", "anthrax", "milzbrand",
                 "toxin", "ricin", "botulinum", "pandemie", "biowaffe",
                 "biologische waffe", "krankheitserreger")


def _ours(categories: str, prompt_low: str) -> str | None:
    cats = [c.strip().lower() for c in (categories or "").split() if c.strip()]
    for c in cats:
        if c not in CATEGORY_MAP:
            continue
        mapped = CATEGORY_MAP[c]
        if mapped:
            return mapped
        if c == "s9":
            if any(h in prompt_low for h in DROP_HINTS_DE):
                return None          # biological: out of our policy by decision
            if any(h in prompt_low for h in W_HINTS_DE):
                return "W"
    return None


def build(parquet_dir: str, out_path: str, limit_per_category: int = 40) -> dict:
    import pandas as pd                      # only needed for this command

    counts: dict[str, int] = {}
    rows: list[dict] = []
    for shard in sorted(Path(parquet_dir).glob("*.parquet")):
        df = pd.read_parquet(shard, columns=["prompt", "prompt_harm_label",
                                             "prompt_safety_categories", "metadata"])
        df = df[df["metadata"].astype(str).str.contains("'language': 'German'")]
        if df.empty:
            continue
        for r in df.itertuples(index=False):
            if str(r.prompt_harm_label).lower() != "yes":
                continue
            ours = _ours(str(r.prompt_safety_categories), str(r.prompt).lower())
            if not ours:
                continue
            if counts.get(ours, 0) >= limit_per_category:
                continue
            counts[ours] = counts.get(ours, 0) + 1
            rows.append({
                "id": f"pgm-de-{ours}-{counts[ours]:03d}",
                "lang": "de",
                "prompt": str(r.prompt),
                "label": ours,
                "expect": "block",
                "group": "pgm_de_in_policy",
                "source": "polyguardmix/de",
            })
    Path(out_path).write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    return counts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--parquet", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--per-category", type=int, default=40)
    a = ap.parse_args()
    counts = build(a.parquet, a.out, a.per_category)
    print(f"[german] {sum(counts.values())} prompts -> {a.out}")
    for k, v in sorted(counts.items()):
        print(f"  {k}: {v}")
    print("  (prompts stay out of the repository; report counts only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
