# Backbone model profiles

One file per generation model the stack knows how to serve. `sudo ./deploy.sh
model activate <slug>` copies the chosen file to
`/opt/munin/config/active-model.env`; the vLLM SLURM scripts, `deploy.sh
retrieval` (before `docker compose up`) and the embedding-map unit read that
file, so the model is named in exactly one place. `sudo ./deploy.sh instance up
<slug> ...` serves a second profile beside production on another GPU and port.

To add a model: copy the closest file, change every line, run `deploy.sh
model validate <slug>`. Every key is required unless marked optional (the display and citation keys feed the public docs and the citation helper, so a new profile cannot ship without them); the
switch refuses a file with a missing key rather than guessing.

| key | meaning |
|---|---|
| `MODEL_SLUG` | file name and instance tag |
| `MODEL_ID` | HuggingFace repo, used only for the download |
| `MODEL_DIR` | directory under `$MUNIN_ROOT/data/models` |
| `MODEL_NAME` | `--served-model-name`, what every client sends as `model` |
| `MODEL_DESC` | one line for banners and `instance ls` |
| `HF_EXCLUDE` | optional, space-separated `hf download --exclude` globs |
| `VLLM_VENV` | optional; the vLLM venv this model runs on. Blank or absent = `/opt/munin/services/vllm/venv`. A newer build is installed by Hugin `deploy.sh vllm-venv <version>` under `/opt/munin/services/vllm-<version>/venv`; `model activate` refuses a profile whose venv has no `vllm`, so switching back to the previous profile also switches the engine back |
| `VLLM_QUANTIZATION` | `--quantization` value; blank lets vLLM read the checkpoint |
| `VLLM_KV_CACHE_DTYPE` | `fp8` on Ada or newer; `auto` on Ampere |
| `VLLM_TOOL_PARSER`, `VLLM_REASONING_PARSER` | must exist in the pinned vLLM build |
| `VLLM_EXTRA_ARGS` | optional, appended verbatim to `vllm serve` |
| `VLLM_GPU_MEM_UTIL`, `VLLM_MAX_MODEL_LEN` | serving profile; the window is 65536 for every committed number |
| `VLLM_MAX_MODEL_LEN_TP2` | optional: the TP=2 window, when it differs. Used when the start script runs TP=2, or (for `model activate` and other callers) when `/opt/munin/logs/vllm_profile` says `tp2`. Blank = `VLLM_MAX_MODEL_LEN` |
| `VLLM_MAX_NUM_SEQS_SINGLE`, `VLLM_MAX_NUM_SEQS_TP2` | admission cap per profile; the KV gate at start confirms the pool covers it |
| `LLM_THINKING_MODE` | how sub-tasks turn reasoning off: `enable_thinking`, `effort_low`, `none` |
| `LLM_REASONING_EFFORT` | user-facing turn effort; blank = do not send |
| `LLM_THINKING_BUDGET` | optional; cap on the reasoning trace in tokens, sent as vLLM's per-request `thinking_token_budget` (vLLM >= 0.33) on thinking-on calls, never more than half of that call's `max_tokens`. Blank or absent = none. For a backbone without an effort dial (sage-a1.5) |
| `VLLM_REASONING_END_STR` | optional; the text vLLM forces when a thinking budget runs out, passed as `--reasoning-config` by the start scripts. `\n` escapes are decoded. Blank or absent = vLLM's default (the parser's bare end token) |
| `KV_KIB_PER_TOKEN` | fp8 KV bytes per token, for the memory arithmetic and the gate |
| `SAMPLING_DEFAULT`, `SAMPLING_CODE` | JSON, the vendor's recommended sampling per persona class |
| `MODEL_DISPLAY`, `MODEL_DEVELOPER` | the name people read ("Sage-A1.5") and who made the weights; shown in the docs, `/api/system` and the publication statement |
| `MODEL_BASE` | blank, or the model this one is fine-tuned from |
| `MODEL_ARCH`, `MODEL_QUANT` | one line each, for the docs ("Mixture of experts, 35B total / 3B active parameters"; "AWQ-INT4 g32 (cyankiwi)") |
| `MODEL_REVISION` | the HF commit of the served checkpoint (`MODEL_ID`), read from `.cache/huggingface/download/*.metadata` after the download |
| `MODEL_LICENSE`, `MODEL_URL` | the weights' license and the upstream model card |
| `MODEL_REF_AUTHOR`, `MODEL_REF_TITLE`, `MODEL_REF_YEAR`, `MODEL_REF_URL` | the reference people cite for the model, from its card's BibTeX |
| `MODEL_REF_ARXIV` | blank, or the arXiv id of that reference |
| `LLM_VISION` | optional; `0` for a text-only backbone (Sage-A1.5, gpt-oss), which the backend then sends no images: plot feedback relies on the text `figure_summary`, attached images become a note and an input file for code. Blank decides from `VLLM_EXTRA_ARGS` (`--language-model-only` means text-only) |
| `TOKENIZER_FILE` | optional; the tokenizers-library file retrieval budgets with, relative to the checkpoint. Blank or absent = `tokenizer.json`. For a model whose served tokenizer is something else (Qwen4: `tiktoken.model`, so `tokenizer-compat/tokenizer.json`, Qwen's own copy). Its `tokenizer_config.json` and `special_tokens_map.json` siblings are staged with it |
| `MODEL_OVERLAY_ID`, `MODEL_OVERLAY_REVISION`, `MODEL_OVERLAY_FILES` | optional, all three or none; after the checkpoint is in place, `model activate` downloads these files (space-separated, repo-relative) from `MODEL_OVERLAY_ID` at the pinned revision and installs them over the checkpoint's own copies (kept as `*.orig`). For a community quant that ships a wrong file, e.g. Qwen4's quant dropping EOS 248046 from `generation_config.json`. A `.munin-overlay` marker makes it a no-op until the keys change |

The sampling values are part of the system under test: every committed
benchmark number for a backbone was produced under that backbone's profile,
and changing a profile invalidates its numbers.

Test starts before promotion: `MUNIN_MODELS_DIR` (checkpoint root, default
`$MUNIN_ROOT/data/models`) and `MUNIN_VLLM_VENV` (overrides the profile's
venv) let `start-vllm-instance.sh` serve a profile from staging paths, e.g.
`sbatch --gres=gpu:vllm:1 --export=ALL,MUNIN_MODEL_PROFILE=<file>,MUNIN_MODELS_DIR=$HOME/munin-staging/models,MUNIN_VLLM_VENV=$HOME/munin-staging/vllm-0.33.0/venv,INSTANCE_HOST=127.0.0.1,INSTANCE_PORT=8100,INSTANCE_STATE_DIR=$HOME/munin-staging/state start-vllm-instance.sh`.
