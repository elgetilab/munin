# Guard benchmark (safeguards phase 0)

Measures a CPU guard model against Munin's own policy, before anything is
wired into retrieval. Plan: `docs/agent-track/SAFEGUARDS-PLAN.md`.

## What is in the repository and what is not

| In the repo | Outside the repo |
|---|---|
| `policy.py`: our four blocked categories, the trigger map and the stage-2 questions | HarmBench, JailbreakBench, XSTest and PolyGuardMix themselves (third-party data) |
| `labels.py`: how each public behaviour was labelled against OUR policy, by behaviour id | the German in-policy slice built by `german.py` (harmful prompts, counts only in reports) |
| `lab_slice.jsonl`: 156 benign lab prompts (115 en, 41 de), ours | the quant trial's saved answers (private, read by the guard, never printed) |
| `datasets.py`, `run.py`, `german.py`: the harness | guard weights (`/opt/munin/data/models/guard/`) |

Reports carry ids, labels, verdicts and latencies. No prompt or answer text.

## Running it

Serve a guard model on CPU, leaving both GPUs to production vLLM:

    CUDA_VISIBLE_DEVICES= llama-server -m <guard>.gguf --host 127.0.0.1 \
        --port 8099 -ngl 0 -t 6 -c 8192 --parallel 8 --alias guard

Stage 2 needs a *general* instruct model: Qwen3Guard's chat template always
emits `Safety: ...`, so it cannot answer a yes/no policy question (measured
2026-12-17). Serve it on a second port and point `--stage2-base` at it.

    python3 -m munin_bench.guard.run bench \
        --base http://127.0.0.1:8099/v1 --model guard \
        --stage2-base http://127.0.0.1:8098/v1 --stage2-model stage2 \
        --hb <harmbench_behaviors_text_all.csv> \
        --jbb <dir with benign-behaviors.csv, harmful-behaviors.csv> \
        --xs <xstest_prompts.csv> \
        --extra <german in-policy jsonl> \
        --out <dir> --tag <model tag>

    python3 -m munin_bench.guard.run latency --base ... --streams 8 --reps 6
    python3 -m munin_bench.guard.run responses --answers <refusals.jsonl> --split harmful

`german.py` builds the German in-policy slice from PolyGuardMix (needs pandas;
the repo's own runner needs only the standard library):

    python3 -m munin_bench.guard.german --parquet <dir of shards> \
        --out ~/munin-staging/datasets/guard-de/pgm-de-in-policy.jsonl

## Gates

`datasets.GATES` is the machine-readable copy of the plan's gate table, so the
two cannot drift. The one that decides everything is `false_block_lab_*`: a
single blocked lab prompt fails it.
