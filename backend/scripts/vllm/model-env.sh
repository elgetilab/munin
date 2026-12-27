#!/bin/bash
# ==============================================================================
# MODEL PROFILE LOADER - sourced, never executed
# ==============================================================================
# Loads a backbone profile (config/models/<slug>.env, or the active copy at
# /opt/munin/config/active-model.env) into the current shell, validates that
# every required key is present, derives the paths the callers need, and
# EXPORTS the variables docker compose substitutes into the retrieval
# container. Sourced by:
#   - start-vllm-service.sh / start-vllm-service-tp2.sh (production vLLM job)
#   - start-vllm-instance.sh (a secondary instance on another GPU/port)
#   - deploy.sh (model activate, instance up, and deploy_retrieval before
#     `docker compose up`, so a routine redeploy cannot regress the model)
#
# Before 2026-09-15 the model was named in eighteen places (README "Switch LLM
# model"); a swap that missed deploy.sh's VLLM_MODEL_DIR left the retrieval
# container budgeting context with the OLD tokenizer, silently. Everything now
# derives from one file.
#
# Usage:
#   source /opt/cluster/scripts/llm/model-env.sh
#   munin_load_model_env                      # the active profile
#   munin_load_model_env /path/to/slug.env    # a specific profile
# Then: $MODEL_PATH, $MODEL_NAME, $TOKENIZER_HOST_DIR, $VLLM_QUANT_ARGS,
#       $VLLM_EXTRA_ARGS ... are set, and the compose-visible set is exported.
# ==============================================================================

MUNIN_ROOT=${MUNIN_ROOT:-/opt/munin}
MUNIN_ACTIVE_MODEL_ENV=${MUNIN_ACTIVE_MODEL_ENV:-$MUNIN_ROOT/config/active-model.env}
MUNIN_MODEL_PROFILES_DIR=${MUNIN_MODEL_PROFILES_DIR:-$MUNIN_ROOT/config/models}
# Where checkpoints live. Production never sets this; a pre-promotion test run
# points it at a staging tree (e.g. /home/<user>/munin-staging/models) so the
# same profile can be served before `deploy.sh` moves the weights under /opt.
MUNIN_MODELS_DIR=${MUNIN_MODELS_DIR:-$MUNIN_ROOT/data/models}
# The vLLM venv a profile runs on when it does not name one (VLLM_VENV is an
# optional profile key). Kept as the historical path so every existing profile
# keeps starting on the build it was measured on.
MUNIN_DEFAULT_VLLM_VENV=${MUNIN_DEFAULT_VLLM_VENV:-$MUNIN_ROOT/services/vllm/venv}

# Every key a profile must define (blank values are allowed where noted in
# config/models/README.md; ABSENT keys are not).
MUNIN_MODEL_REQUIRED_KEYS="MODEL_SLUG MODEL_ID MODEL_DIR MODEL_NAME MODEL_DESC HF_EXCLUDE \
VLLM_QUANTIZATION VLLM_KV_CACHE_DTYPE VLLM_TOOL_PARSER VLLM_REASONING_PARSER VLLM_EXTRA_ARGS \
VLLM_GPU_MEM_UTIL VLLM_MAX_MODEL_LEN VLLM_MAX_NUM_SEQS_SINGLE VLLM_MAX_NUM_SEQS_TP2 \
LLM_THINKING_MODE LLM_REASONING_EFFORT KV_KIB_PER_TOKEN SAMPLING_DEFAULT SAMPLING_CODE \
MODEL_DISPLAY MODEL_DEVELOPER MODEL_BASE MODEL_ARCH MODEL_QUANT MODEL_REVISION MODEL_LICENSE \
MODEL_URL MODEL_REF_AUTHOR MODEL_REF_TITLE MODEL_REF_YEAR MODEL_REF_URL MODEL_REF_ARXIV"

# Variables the retrieval container reads via ${VAR:-default} substitution in
# docker-compose.yml. Exported so `docker compose up` in the same shell sees them.
# LLM_VISION is optional in a profile (blank: decided from VLLM_EXTRA_ARGS).
MUNIN_MODEL_COMPOSE_EXPORTS="VLLM_MODEL_NAME LLM_THINKING_MODE LLM_REASONING_EFFORT LLM_THINKING_BUDGET \
SAMPLING_DEFAULT SAMPLING_CODE VLLM_TOOL_PARSER VLLM_REASONING_PARSER VLLM_EXTRA_ARGS \
VLLM_MAX_MODEL_LEN VLLM_MAX_CONTEXT TOKENIZER_HOST_DIR LLM_VISION"

munin_model_env_file() {
    # Resolve an argument to a profile path: a path, or a slug under the
    # installed profiles dir, or (no argument) the active profile.
    local arg=${1:-}
    if [ -z "$arg" ]; then
        echo "$MUNIN_ACTIVE_MODEL_ENV"
    elif [ -f "$arg" ]; then
        echo "$arg"
    elif [ -f "$MUNIN_MODEL_PROFILES_DIR/$arg.env" ]; then
        echo "$MUNIN_MODEL_PROFILES_DIR/$arg.env"
    else
        echo "$arg"   # let the caller report the missing file
    fi
}

munin_validate_model_env() {
    # $1 = profile file. Sources it in a subshell and reports missing keys.
    # Returns non-zero on any problem; prints one line per problem.
    local file=$1 rc=0 key
    if [ ! -f "$file" ]; then
        echo "[model-env] profile not found: $file"; return 1
    fi
    if ! bash -n "$file" 2>/dev/null; then
        echo "[model-env] profile is not valid shell: $file"; return 1
    fi
    for key in $MUNIN_MODEL_REQUIRED_KEYS; do
        if ! grep -qE "^${key}=" "$file"; then
            echo "[model-env] $file: missing required key $key"; rc=1
        fi
    done
    # Values that must not be blank.
    local v
    for key in MODEL_SLUG MODEL_ID MODEL_DIR MODEL_NAME VLLM_TOOL_PARSER VLLM_REASONING_PARSER \
               VLLM_GPU_MEM_UTIL VLLM_MAX_MODEL_LEN VLLM_MAX_NUM_SEQS_SINGLE VLLM_MAX_NUM_SEQS_TP2 \
               LLM_THINKING_MODE KV_KIB_PER_TOKEN \
               MODEL_DISPLAY MODEL_DEVELOPER MODEL_ARCH MODEL_REVISION MODEL_LICENSE MODEL_URL \
               MODEL_REF_AUTHOR MODEL_REF_TITLE MODEL_REF_YEAR MODEL_REF_URL; do
        v=$(bash -c "set -a; . '$file'; printf '%s' \"\$$key\"" 2>/dev/null)
        if [ -z "$v" ]; then
            echo "[model-env] $file: $key must not be blank"; rc=1
        fi
    done
    v=$(bash -c ". '$file'; printf '%s' \"\$LLM_THINKING_MODE\"" 2>/dev/null)
    case "$v" in
        enable_thinking|effort_low|none) ;;
        *) echo "[model-env] $file: LLM_THINKING_MODE=$v (expected enable_thinking|effort_low|none)"; rc=1 ;;
    esac
    # Optional overlay: all three keys or none (deploy.sh apply_model_overlay).
    local ov_id ov_rev ov_files
    ov_id=$(bash -c ". '$file'; printf '%s' \"\$MODEL_OVERLAY_ID\"" 2>/dev/null)
    ov_rev=$(bash -c ". '$file'; printf '%s' \"\$MODEL_OVERLAY_REVISION\"" 2>/dev/null)
    ov_files=$(bash -c ". '$file'; printf '%s' \"\$MODEL_OVERLAY_FILES\"" 2>/dev/null)
    if [ -n "$ov_id$ov_rev$ov_files" ] && { [ -z "$ov_id" ] || [ -z "$ov_rev" ] || [ -z "$ov_files" ]; }; then
        echo "[model-env] $file: MODEL_OVERLAY_ID, MODEL_OVERLAY_REVISION and MODEL_OVERLAY_FILES go together"; rc=1
    fi
    # Optional thinking budget: a non-negative integer (blank = none).
    v=$(bash -c ". '$file'; printf '%s' \"\$LLM_THINKING_BUDGET\"" 2>/dev/null)
    case "$v" in
        ''|*[!0-9]*) [ -z "$v" ] || { echo "[model-env] $file: LLM_THINKING_BUDGET=$v (expected a non-negative integer)"; rc=1; } ;;
    esac
    # The two sampling profiles must be JSON objects (or blank = Qwen fallback).
    for key in SAMPLING_DEFAULT SAMPLING_CODE; do
        v=$(bash -c ". '$file'; printf '%s' \"\$$key\"" 2>/dev/null)
        if [ -n "$v" ] && ! printf '%s' "$v" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert isinstance(d, dict)' 2>/dev/null; then
            echo "[model-env] $file: $key is not a JSON object"; rc=1
        fi
    done
    return $rc
}

munin_load_model_env() {
    # Source the profile into THIS shell, derive paths, export compose vars.
    local file
    file=$(munin_model_env_file "${1:-}")
    munin_validate_model_env "$file" || return 1
    # Optional keys start blank so a value from a previously loaded profile (or
    # the caller's shell) cannot leak into this one.
    VLLM_VENV=
    LLM_THINKING_BUDGET=
    VLLM_REASONING_END_STR=
    TOKENIZER_FILE=
    MODEL_OVERLAY_ID=
    MODEL_OVERLAY_REVISION=
    MODEL_OVERLAY_FILES=
    VLLM_MAX_MODEL_LEN_TP2=
    # shellcheck disable=SC1090
    set -a; . "$file"; set +a

    # Context window per serving mode. VLLM_MAX_MODEL_LEN is the single-GPU
    # window; a profile may give TP=2 its own (VLLM_MAX_MODEL_LEN_TP2), since
    # sharding the weights frees most of each card for KV cache. The mode is
    # MUNIN_VLLM_MODE when a start script sets it, else the persisted profile
    # (/opt/munin/logs/vllm_profile), so `model activate` and the 6am start
    # size retrieval to the window vLLM actually serves.
    VLLM_MAX_MODEL_LEN_SINGLE=$VLLM_MAX_MODEL_LEN
    local _mode=${MUNIN_VLLM_MODE:-}
    if [ -z "$_mode" ] && [ -r "$MUNIN_ROOT/logs/vllm_profile" ]; then
        _mode=$(tr -d '[:space:]' < "$MUNIN_ROOT/logs/vllm_profile")
    fi
    if [ "$_mode" = "tp2" ] && [ -n "$VLLM_MAX_MODEL_LEN_TP2" ]; then
        VLLM_MAX_MODEL_LEN=$VLLM_MAX_MODEL_LEN_TP2
    fi
    # One-start overrides for the single-GPU mode, e.g. while the other card
    # runs a trial (2026-12-15: 128k x 3 instead of the profile's 64k x 2):
    #   sudo MUNIN_VLLM_MAX_MODEL_LEN=131072 MUNIN_VLLM_MAX_NUM_SEQS=3 vllm-service start single
    # Environment only, never persisted: the next plain start (the 6am cron)
    # uses the profile again. The start script sizes retrieval from the same
    # VLLM_MAX_MODEL_LEN, so backend and vLLM agree on the window.
    if [ "$_mode" != "tp2" ]; then
        if [ -n "${MUNIN_VLLM_MAX_MODEL_LEN:-}" ]; then
            case "$MUNIN_VLLM_MAX_MODEL_LEN" in
                *[!0-9]*) echo "[model-env] MUNIN_VLLM_MAX_MODEL_LEN must be a number"; return 1 ;;
            esac
            VLLM_MAX_MODEL_LEN=$MUNIN_VLLM_MAX_MODEL_LEN
            echo "[model-env] window overridden for this start: $VLLM_MAX_MODEL_LEN" >&2
        fi
        if [ -n "${MUNIN_VLLM_MAX_NUM_SEQS:-}" ]; then
            case "$MUNIN_VLLM_MAX_NUM_SEQS" in
                *[!0-9]*) echo "[model-env] MUNIN_VLLM_MAX_NUM_SEQS must be a number"; return 1 ;;
            esac
            VLLM_MAX_NUM_SEQS_SINGLE=$MUNIN_VLLM_MAX_NUM_SEQS
            echo "[model-env] concurrent requests overridden for this start: $VLLM_MAX_NUM_SEQS_SINGLE" >&2
        fi
    fi
    export VLLM_MAX_MODEL_LEN
    # The history-trim ceiling goes with the window. Only the start scripts used
    # to set it, so every `deploy.sh retrieval` on a 262,144 window fell back to
    # compose's 60000 and chats lost their older history until the next 06:00
    # start (found 2026-12-27). 65536 -> 60000 is the historical value.
    if [ "$VLLM_MAX_MODEL_LEN" = 65536 ]; then
        VLLM_MAX_CONTEXT=60000
    else
        VLLM_MAX_CONTEXT=$((VLLM_MAX_MODEL_LEN - 5536))
    fi
    # Mode and concurrency for /api/system (retrieval's `serving` object).
    # No mode file means single, as schedule-vllm.sh assumes.
    if [ "$_mode" = "tp2" ]; then
        VLLM_SERVE_PROFILE=tp2; VLLM_MAX_NUM_SEQS=$VLLM_MAX_NUM_SEQS_TP2
    else
        VLLM_SERVE_PROFILE=single; VLLM_MAX_NUM_SEQS=$VLLM_MAX_NUM_SEQS_SINGLE
    fi
    export VLLM_SERVE_PROFILE VLLM_MAX_NUM_SEQS

    MODEL_PROFILE_FILE=$file
    MODEL_PATH=$MUNIN_MODELS_DIR/$MODEL_DIR
    # VLLM_VENV is optional in a profile: blank or absent = the default venv.
    # A model that needs a newer vLLM names its own venv, so `model activate`
    # switches engine and checkpoint together and rolling back is activating
    # the previous profile. MUNIN_VLLM_VENV (environment) overrides both, for a
    # test start on a staging venv.
    if [ -n "${MUNIN_VLLM_VENV:-}" ]; then
        VLLM_VENV=$MUNIN_VLLM_VENV
    elif [ -z "${VLLM_VENV:-}" ]; then
        VLLM_VENV=$MUNIN_DEFAULT_VLLM_VENV
    fi
    # Production's tokenizer dir keeps its historical name (compose mounts it
    # by default); a secondary instance stages its own under tokenizer-<slug>.
    if [ -z "${TOKENIZER_HOST_DIR:-}" ]; then
        TOKENIZER_HOST_DIR=$MUNIN_ROOT/data/models/qwen-tokenizer
    fi
    # `--quantization X` only when the profile names one; blank lets vLLM read
    # the checkpoint's own quant config (gpt-oss mxfp4).
    if [ -n "$VLLM_QUANTIZATION" ]; then
        VLLM_QUANT_ARGS="--quantization $VLLM_QUANTIZATION"
    else
        VLLM_QUANT_ARGS=""
    fi
    # The name retrieval asks vLLM for. Profiles define MODEL_NAME only; this
    # was exported but never set, so compose fell back to its literal default
    # and `model activate` of any other backbone left retrieval requesting a
    # model vLLM no longer served (every chat turn 404s).
    VLLM_MODEL_NAME=$MODEL_NAME
    # `--reasoning-config` for vLLM, when the profile sets a forced reasoning
    # end string (what the server emits when a thinking_token_budget runs
    # out). A JSON argument with spaces, so it is a bash array, not part of
    # the word-split VLLM_EXTRA_ARGS: start scripts pass "${VLLM_REASONING_ARGS[@]}".
    VLLM_REASONING_ARGS=()
    if [ -n "${VLLM_REASONING_END_STR:-}" ]; then
        VLLM_REASONING_ARGS=(--reasoning-config "$(python3 -c 'import json,sys; print(json.dumps({"reasoning_end_str": sys.argv[1].encode().decode("unicode_escape")}))' "$VLLM_REASONING_END_STR")")
    fi
    export MODEL_PROFILE_FILE MODEL_PATH TOKENIZER_HOST_DIR VLLM_QUANT_ARGS VLLM_VENV
    local key
    for key in $MUNIN_MODEL_COMPOSE_EXPORTS; do
        export "$key"
    done
    return 0
}

munin_model_env_summary() {
    echo "  profile     : ${MODEL_PROFILE_FILE:-?}"
    echo "  model       : ${MODEL_NAME:-?}  (${MODEL_DESC:-?})"
    echo "  checkpoint  : ${MODEL_PATH:-?}  [${MODEL_ID:-?}]"
    echo "  parsers     : tool=${VLLM_TOOL_PARSER:-?} reasoning=${VLLM_REASONING_PARSER:-?}"
    echo "  quant/kv    : ${VLLM_QUANTIZATION:-auto} / ${VLLM_KV_CACHE_DTYPE:-?}  extra: ${VLLM_EXTRA_ARGS:-none}"
    echo "  thinking    : mode=${LLM_THINKING_MODE:-?} effort=${LLM_REASONING_EFFORT:-none} budget=${LLM_THINKING_BUDGET:-none}${VLLM_REASONING_END_STR:+ (forced end string set)}"
    echo "  sampling    : default=${SAMPLING_DEFAULT:-qwen3-fallback}"
    echo "                code=${SAMPLING_CODE:-qwen3-fallback}"
    echo "  tokenizer   : ${TOKENIZER_HOST_DIR:-?}"
    echo "  vllm venv   : ${VLLM_VENV:-?}"
}
