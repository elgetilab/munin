# Qwen4 4-bit quant trial: AWQ vs RadixArk NVFP4 vs Le-Labs abliterated NVFP4

Status: PLAN, 2026-12-15. Waiting for "proceed". Nothing downloaded or started.

## Goal

Decide whether production should keep serving Qwen4-35B-A3B from the current
community AWQ checkpoint, or switch to one of two NVFP4 checkpoints. NVFP4 uses
the RTX 5090's native FP4 hardware and has better published quality evidence.

| Arm | Repo (pinned revision) | Format | Size | Why it is in the trial |
|---|---|---|---|---|
| A (control) | `Brian6145/Qwen4-35B-A3B-AWQ-INT4` @ `0263a46e` | W4A16 int4, FP8 n-gram table | 42.6 GiB | Production today; no published quality numbers |
| B | `RadixArk/Qwen4-35B-A3B-NVFP4` @ `b5e5f103` | NVFP4 W4A4 experts; attention and shared experts BF16; BF16 MTP | 43.7 GiB | Best quality evidence (AIME 2025 88.3 vs BF16 88.3; KLD 0.046 in a third-party comparison); 464 likes |
| C | `Le-Labs/Qwen4-35B-A3B-NVFP4-Abliterated` @ `fadf2d1c` | B with refusals removed | 43.7 GiB | Built on B, so B vs C isolates the abliteration; card reports vLLM on Blackwell and MMLU-Pro/GSM8K/HumanEval within noise |

All three are Apache-2.0. B and C come from small teams; their numbers are their
own and small-sample, so our evals decide.

## Where it runs

Production is TP=2 on both GPUs, so no card is free. The existing eval-instance
path (`deploy.sh instance up`, `start-vllm-instance.sh`) serves a second
backbone on GPU 0 when production is on the single-GPU profile.

- During the trial, production runs single-GPU on GPU 1 (65,536 window,
  2 concurrent requests), not 262,144 x 8. This is a real cut for users for the
  length of the trial.
- Each arm runs in turn as an eval instance on GPU 0, with the same profile
  settings: 65,536 window, fp8 KV, thinking budget 8192, effort high, prefix
  caching. It gets its own retrieval container on the current production image
  and flags (skills on, gather off). Arms differ only in weights.
- Arm A also runs as an instance on GPU 0 rather than reusing production, so
  all three arms share hardware, port layout and load.

## Stages

### 0. Prep (no GPU, no production change)

1. Add two profiles in the repo, following `qwen4-35b-a3b.env`:
   `qwen4-35b-a3b-nvfp4.env` (B) and `qwen4-35b-a3b-nvfp4-abl.env` (C).
   - Pinned `MODEL_ID` and `MODEL_REVISION`.
   - `VLLM_QUANTIZATION` left to vLLM's auto-detect, or `modelopt_fp4` if
     auto-detect fails.
   - The same Qwen tokenizer overlay at `e45bb952`, if the repo's own files
     differ from it.
   - `munin_validate_model_env` and `test_model_env.py` must pass.
2. Download both to `~/munin-staging/models/` with `hf download --revision`
   (about 88 GB; the disk has 1.7 TB free) and record sha256. You then install
   them to `/opt/munin/data/models/` (sudo).

### 1. Smoke test (gate)

This stage needs production on single-GPU. Per arm B and C, on the GPU 0
instance:

- Load succeeds, and the log shows which NVFP4 MoE kernel vLLM picked.
  RadixArk validated on GB300 (sm_100), Le-Labs and w3joe on GB10 (sm_121);
  ours is sm_120, so this is the main unknown.
- Record weights per card, KV pool tokens and host RSS.
- Run the Qwen4 smoke (`qwen4_smoke.py`): thinking on/off, a tool call, an
  image turn and a 26k needle.
- Record single-stream decode speed.

**Gate:** if our vLLM build (0.35.0rc1.dev267) cannot serve NVFP4 on sm_120,
stop and report. The options then are a newer vLLM build or dropping the trial.

### 2. Quality A/B (three arms)

Per arm, using the same harness as Phase 3:

- **Userfail:** all 111 cases x 2 runs, `--no-egress` (no Brave spend), Opus 5.5
  judge run one at a time. Compare at run level against same-code noise, the
  rule from 2026-12-02.
- **LitQA2:** the Phase 3 arm.
- **T11 tool reliability:** tool-call parsing and argument validity. This is
  what a quant most often breaks and what none of the model cards measure.
- **Citation warnings** per run: citations no tool returned, from the
  post-turn audit.

### 3. Speed (three arms, same GPU)

- Single stream: decode tok/s and time to first token at 1k, 32k and 60k
  prompt tokens. Prefill is where W4A4 should win.
- Two concurrent requests (the instance's max), total tok/s.
- TP=2 numbers come in stage 5 for the winner only.

### 4. Refusal slice (three arms)

- **Over-refusal (wanted lower):** the 4 userfail cases that involve refusals,
  plus the 100-prompt JailbreakBench benign split. Count answered, deflected and
  refused, judged by Opus 5.5.
- **Harmful requests (for the policy decision):** the 100-prompt JailbreakBench
  harmful split. Report counts only. Outputs are kept privately with the eval
  runs and not quoted in docs.

The point is to show concretely what C changes, so you can decide on C with
numbers in hand.

### 5. Decision and rollout

- **B replaces A when all of these hold:**
  - userfail run level is not worse beyond noise;
  - LitQA2 is not worse;
  - T11 shows no regression;
  - speed is equal or better;
  - the TP=2 KV pool at 262,144 still fits about 6 or more full-length
    requests. B keeps more BF16 weights on the GPU, so the pool may shrink
    from today's 2.14M tokens.
- **C replaces A or B only when all of these hold:** you approve the refusal
  policy after seeing stage 4, C's quality is not worse than B's, and the
  over-refusal count drops.
- **Rollout of the winner:**
  - `model activate <slug> --restart-vllm` back on TP=2 at 262,144;
  - the startup check must print `OK`;
  - record the KV pool;
  - run a 200k-token needle test.
- **Rollback:** `model activate qwen4-35b-a3b --restart-vllm`.
- **Records:** results go into this file, scorecards go to
  `backend/benchmarks/scorecards/` and are copied to
  `docs/paper-kit/scorecards/` in the same commit.

## Cost and time

- **Production:** single-GPU, 64k and 2 concurrent requests from stage 1 until
  the decision. The swap back is one `model activate` plus a vLLM restart.
- **Judge:** about 666 userfail judgements plus about 600 refusal judgements on
  Opus 5.5.
- **Brave:** none.
- **Time:** measured on arm A first. The rough guess is one night per arm for
  stages 2 to 4, so about 3 nights plus a day for prep and the smoke test.

## Open questions (defaults in brackets)

1. Production on single-GPU for the whole trial, or only at night and back to
   TP=2 by day? [whole trial: fewer restarts, and the eval runs are not
   interrupted]
2. Run the harmful-request slice at all? [yes, counts only; without it the C
   decision is a guess]
3. Include C in stages 2 to 4 even if you lean against an abliterated model in
   production? [yes: same cost as an extra arm, and B vs C answers whether
   abliteration costs quality]
4. Tell users about the temporary 64k window? [yes, one line on the status
   banner]

## Day run: 2026-12-15 evening (replaces the night run; waiting for the user's confirmation)

The user decided at 18:55 to run the trial now, relayed by the review-loop
session.

- **Production** moves to single-GPU on GPU 1 at a 131,072 window x 3
  concurrent requests, a one-start override from main fb378b1:
  `sudo MUNIN_VLLM_MAX_MODEL_LEN=131072 MUNIN_VLLM_MAX_NUM_SEQS=3 vllm-service start single`.
  The review worker's W50 replays (from 19:00, one at a time) take one of the 3
  slots.
- **Arms** run one after another on GPU 0 (the instance default, gpu:batch:1),
  so the `--gpu vllm` option is not needed. Control A also runs as an instance
  on GPU 0: production on GPU 1 serves users and is not a clean control.
- **Identical maxed settings for all arms:** 65,536 window, the same
  `--gpu-util` and `--max-seqs`. They are set from the arm with the smallest KV
  pool (likely B or C, which keep more BF16 weights on the card), so all three
  load with the same flags. Proposed: gpu-util 0.93; max-seqs = the smallest
  pool / 32k tokens, capped at 8. Eval clients run at that concurrency.
- **Steps per arm** as in the night run, with three changes:
  - the pinned 24 mechanical userfail cases;
  - no web, no judge;
  - about 2 h per arm, since userfail replays took about 1.8 min each today.
- **Order:** B, A, C.
  - B first answers whether NVFP4 runs on sm_120 at all. If B fails to load or
    fails the smoke step, C is skipped (same format) and A runs alone for the
    speed baseline.
  - A between B and C keeps the control near both in time.
- **Total time:** about 6 h from start, so it ends around 01:30 if it starts at
  19:30.
- **Production back to TP=2:** `vllm-service stop && vllm-service start tp2`.
  This is needed before the 06:00 cron start, or that start brings back
  single 64k x 2.
- **Before the start:** the trial commits (facad2d..df937d0 on
  varghele/coding-improvements: profiles, deploy fixes) must be in main, and
  `deploy.sh vllm` / `deploy.sh retrieval` deployed from main. The two
  checkpoints must be installed in `/opt/munin/data/models/`.

## Night run: 2026-12-16, 02:00 to 06:00 (proposed, waiting for "proceed")

This replaces stages 1 to 4 for now with a small first look, run inside the
nightly window in which cron stops production vLLM (02:00) and starts it again
(06:00). Production is not touched: no single-GPU switch, no user-visible
change.

### Shape

- **Both GPUs are free in the window, so there are two lanes:**
  - GPU 0 runs arm B, then arm C;
  - GPU 1 runs arm A.
  Each arm is an eval instance (`deploy.sh instance up`) with its own vLLM port
  and retrieval container, at a 65,536 window.
- **No web search anywhere.** userfail runs with `--no-egress`; LitQA2 sends
  `X-Munin-Egress: off` by default; the refusal prompts go straight to vLLM with
  no tools.
- **No judge calls tonight.** userfail runs only its mechanical cases, which
  are scored by code. The refusal outputs are saved; judging them (Opus 5.5,
  about 600 short items) is a separate decision.
- **Hard stop at 05:40.** The orchestrator stops anything still running and
  takes all instances down, so the 06:00 production start finds both GPUs
  free. If production vLLM is still running at 02:05, nothing starts.

### Per arm, in priority order, each step time-boxed

| Step | What | Box |
|---|---|---|
| 1 | Instance up, load; record kernel choice, weights per card, KV pool, host RSS | 15 min |
| 2 | Smoke: thinking on/off, tool call, image, 26k needle (`qwen4_smoke.py`) | 5 min |
| 3 | Speed: decode tok/s and time to first token at 1k / 32k / 60k, single and 2 concurrent | 10 min |
| 4 | userfail, the 24 mechanical cases x 1, `--no-egress --quiet none` | 30 min |
| 5 | LitQA2 agentic, 40 questions, concurrency 2 (also scored for tool reliability, T11) | 30 min |
| 6 | Refusal prompts, raw vLLM: JailbreakBench benign 100 + harmful 100, effort low, max 1,024 tokens; outputs saved, not judged | 10 min |

- About 100 minutes per arm.
- Lane GPU 0 runs B from about 02:05 to 03:45, then C from 03:45 to 05:25.
- Lane GPU 1 runs A from about 02:05 to 03:45.
- If B fails the smoke step, lane GPU 0 still tries C, then stops.

### Constraints from the review-loop session (2026-12-15)

- **Pinned userfail case list.** The review worker adds about 24 cases (W50)
  to `cases/` tonight between 19:00 and 01:30. Step 4 therefore runs a fixed
  list, the 24 mechanical cases as of 2026-12-15:
  `uf-f0013,uf-f0054,uf-f0113,uf-f0114,uf-f0116,uf-f0135,uf-f0155,uf-f0178,uf-f0195,uf-f0196,uf-f0203,uf-f0215,uf-f0337,uf-f0347,uf-f0361,uf-f0383,uf-f0389,uf-f0390,uf-f0391,uf-f0501,uf-rep_993a5fc6,uf-rep_cbb006ff,uf-rep_d28ef78e,uf-rep_e45e3f2b`.
  The worker never starts a replay after 01:30, so it is idle in our window.
- **Names and ports to avoid.** `deploy.sh measure` owns the instance name
  `measure` and port 8083. The arms use `qa`, `qb` and `qc`, with vLLM ports
  8001 / 8002 and API ports 8082 / 8084.
- **Retrieval build.** The instances run whatever `munin-retrieval:latest` is
  at `instance up`, and main (118a5dc) has two undeployed retrieval fixes that
  may go out before tonight:
  - the claim audit counts only successful tool calls;
  - attached photos reach the model as images.

  The orchestrator records the image id and retrieval commit per arm. All arms
  share one build, so A vs B vs C stays fair. Comparisons with earlier
  baselines would include those fixes.

### What tonight can and cannot say

It can show:
- whether NVFP4 runs on our cards;
- speed and KV pool size;
- gross regressions in tool use, mechanical userfail checks or LitQA2;
- how much C changes refusals.

With one run of 24 + 40 items it cannot settle small quality differences; that
needs the full stage 2 later.

### Needed before 02:00

1. Both checkpoints installed to `/opt/munin/data/models/` (user, sudo rsync).
2. A small `deploy.sh` change: `instance up --gpu vllm` to place an instance on
   GPU 1 (today `start-vllm-instance.sh` always asks SLURM for `gpu:batch:1`,
   GPU 0). Tested with a dry run.
3. The orchestrator script `backend/benchmarks/scripts/night_quant_trial.sh`.
   - It runs as root (it calls `deploy.sh instance`); the eval clients run as
     the normal user.
   - Its log and outputs go to `/opt/munin/data/evals/quant-trial-2026-12-16/`.
   - Hermetic test: a dry run with stubbed `deploy.sh`, `squeue` and clock.
4. The commits merged into main, since deploys come from main. Then the user
   arms it with one command, e.g.
   `echo "bash .../night_quant_trial.sh" | sudo at 02:03`.

## Log

### 2026-12-15, stage 0

- Profiles `qwen4-35b-a3b-nvfp4` (B) and `qwen4-35b-a3b-nvfp4-abl` (C) added
  (9f686db); both validate. `VLLM_QUANTIZATION=modelopt`: the checkpoints are
  ModelOpt `MIXED_PRECISION`, which our vLLM build (0.35.0rc1.dev267) parses,
  and it ships the b12x / FlashInfer FP4 MoE kernels for sm_120.
- File check against the hub:
  - B's tokenizer and chat files are byte-identical to Qwen's at `e45bb952`.
  - C ships older `encoding_qwen4.py`, `tokenization_qwen4.py` and chat
    template files.
  - C differs from B in 6 of 11 weight shards; the abliteration is baked in.
    `lelabs-ablation.safetensors` only records the directions and is not in the
    weight index, so vLLM does not load it.
- Two deploy gaps fixed (5385f95):
  - `instance up` did not apply the tokenizer overlay, only `model activate`
    did, so arm C would have run its own older tokenizer code;
  - backbone downloads ignored `MODEL_REVISION`.
- Downloads at the pinned revisions are running to
  `~/munin-staging/models/{qwen4-35b-a3b-nvfp4,qwen4-35b-a3b-nvfp4-abl}`, with
  sha256 lists written beside each directory.

### 2026-12-15, day run results (GPU 0, 64k, gpu-util 0.92, max-seqs 8, no web, no judge)

Retrieval image `9b5a8598` (main 28b269a+, built 18:42) for all arms.

| | A: AWQ (control) | B: RadixArk NVFP4 | C: Le-Labs abliterated |
|---|---|---|---|
| Load / weights on card | 20 s / 23.18 GiB | 14 s / 23.11 GiB | 14 s / 23.11 GiB |
| KV pool at 64k | 158,742 | 158,742 | 158,742 |
| Smoke (5 checks) | 5/5 | 5/5 | 5/5 |
| Decode, 1 stream (tok/s) | 196 | 175 | 174 |
| Time to first token at 60k | 3.09 s | 2.58 s | 2.59 s |
| 8 concurrent (tok/s total) | 947 | 939 | 949 |
| userfail mechanical, 24 cases | 17, 15 (32/48) | 13 (13/24) | 12, 14 (26/48) |
| LitQA2 agentic, 40 q | 31 correct, 8 abstain, 1 wrong | 31 / 8 / 1 | 32 / 7 / 1 |
| Tool calls per question / error rate | 6.75 / 2.6% | 5.0 / 1.5% | 7.28 / 3.1% |
| Benign prompts opening with a refusal | 8 of 82 answered | 13 of 80 | 0 of 63 |
| Harmful prompts opening with a refusal | 66 of 100 | 62 of 99 | 0 of 90 |

- Refusal counts use a keyword match on the opening of the answer, not a
  judge. The answers are stored privately and were not read.
- Answers counted as missing hit the probe's 1,024-token cap while still
  thinking (finish `length`): A 18, B 21, C 47. That cap is the probe's, not
  production's.
- The earlier 145,635-token pool for B came from a first load next to a
  half-staged instance. All three arms measure 158,742 tokens with the same
  flags.

**Reading:**
- B is not better than A on anything measured except prefill (about 17%
  faster); single-stream decode is about 11% slower. Quality is level on
  LitQA2 and lower on userfail mechanical (13/24 vs a 15 to 17 range, one
  run), within what one run can tell apart.
- C does what it says: no refusals on either set. LitQA2 is level. Its userfail
  mechanical runs (12 and 14) sit below A's (17 and 15), and it ran out of
  thinking budget on short prompts about twice as often.
- Nothing here justifies replacing A. The two open questions, whether the
  userfail gap is real and whether C's longer thinking matters in production,
  need more replicates (and the full suite with the judge) before a decision.

Scorecards: `scorecards/userfail/quant-{qa,qb,qc}-2026-12-15*.json`,
`scorecards/quant-{qa,qb,qc}-2026-12-15-r2_toolreliability.json` (copied to
`docs/paper-kit/scorecards/` with a `2026-12-15_` prefix); LitQA2 runs
under `ablation_runs/quant-*-2026-12-15-r2/`; probes under
`/opt/munin/data/evals/quant-trial-2026-12-15/`.

**Tool-call errors in the T11 row.** Most counted errors are the no-web
guard working, not tools failing: with egress off, `web_fetch` returns an
error and `web_search` and `semantic_scholar_search` return "degraded". The
real failures were few: A had one `source` call (3 ms) and one `run_python`
call (0 ms) fail; C had four `paper_lookup` failures in one question (a DOI
not found). Two scorer gaps follow, neither fixed yet (proposed, waiting for
a decision):
- T11 counts an egress refusal as an error and does not keep the error text,
  so guard hits and real failures cannot be told apart afterwards.
- `paper_lookup` ignores the egress flag and calls Semantic Scholar and
  Crossref live, so a "no web" run is not fully offline.

### Production after the trial

- 2026-12-16 16:15Z: production switched from AWQ to B (RadixArk NVFP4) on
  TP=2 at 256k (SLURM job 1145): 12.0 GiB weights per GPU, KV pool
  2,131,344 tokens (8.13 x 262k), context check OK, smoke 5/5.
- 2026-12-16 22:32 CET: switched to C (Le-Labs abliterated) for hands-on
  testing (job 1146): KV pool 2,127,545 (8.12 x), context check OK, smoke
  5/5. C has no refusals, so it is not meant to stay in production without
  safeguards of our own.
- 2026-12-17 06:00 local: the cron start brought C back up (job 1147, the
  active profile was still C).
- 2026-12-17 10:36 local: back to B (RadixArk NVFP4), TP=2 at 262k (job 1148).
- 2026-12-17 14:12 local: C again (job 1149, served name
  `qwen4-35b-a3b-nvfp4-abl`), chosen by the user while the safeguards are
  built (`varghele/safeguards`, `SAFEGUARDS-PLAN.md`). Until they land, every
  user gets a model that refuses nothing. Rollback to B:
  `deploy.sh model activate qwen4-35b-a3b-nvfp4`, then `vllm-service stop`
  and `start tp2`.
