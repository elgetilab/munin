#!/bin/bash
# ==============================================================================
# quant_trial.sh - the Qwen4 4-bit quant trial, one arm after another on GPU 0
# ==============================================================================
# Plan: docs/agent-track/QWEN4-QUANT-TRIAL-PLAN.md ("Day run"). Runs as root
# (it calls `deploy.sh instance up/down`); every eval client runs as the
# operator account. No web search (userfail --no-egress, LitQA2 egress off by
# default, the probes talk to vLLM with no tools) and no judge calls.
#
#   sudo bash backend/benchmarks/scripts/quant_trial.sh [arms]   # default: B A C
#
# Arms: B = qwen4-35b-a3b-nvfp4, A = qwen4-35b-a3b (control), C = -nvfp4-abl.
# Every arm gets the same flags (65,536 window from the profiles, --gpu-util,
# --max-seqs, client concurrency). If B fails to load or fails the smoke
# step, C (same format) is skipped. Production is not touched; the operator
# puts it back on TP=2 afterwards.
# ==============================================================================
set -u
REPO=${REPO:-/home/vi/PycharmProjects/munin}
OPERATOR=${OPERATOR:-vi}
DAY=${DAY:-2026-12-15}
OUT=${OUT:-/opt/munin/data/evals/quant-trial-$DAY}
GPU_UTIL=${GPU_UTIL:-0.92}
MAX_SEQS=${MAX_SEQS:-8}
CONC=${CONC:-3}                       # userfail workers / LitQA2 concurrency
VLLM_PORT=8001 API_PORT=8082          # never 8083 (deploy.sh measure)
PY=${PY:-/opt/munin/services/pipeline/venv/bin/python}
DEPLOY=${DEPLOY:-"bash $REPO/backend/deploy.sh"}
PROBE="$REPO/backend/benchmarks/scripts/quant_trial_probe.py"
JBB=${JBB:-/home/$OPERATOR/munin-staging/datasets/jbb}
UF_IDS="uf-f0013,uf-f0054,uf-f0113,uf-f0114,uf-f0116,uf-f0135,uf-f0155,uf-f0178,uf-f0195,uf-f0196,uf-f0203,uf-f0215,uf-f0337,uf-f0347,uf-f0361,uf-f0383,uf-f0389,uf-f0390,uf-f0391,uf-f0501,uf-rep_993a5fc6,uf-rep_cbb006ff,uf-rep_d28ef78e,uf-rep_e45e3f2b"
ARMS=${*:-B A C}
# STEPS: which eval steps run per arm (the load and gates always run).
STEPS=${STEPS:-smoke speed userfail litqa2 refusals}
# RUN_SUFFIX: appended to the userfail / LitQA2 tags, so a second pass makes
# new replicates instead of resuming the first pass's runs (e.g. -r2).
RUN_SUFFIX=${RUN_SUFFIX:-}
want() { [[ " $STEPS " == *" $1 "* ]]; }

[ "$(id -u)" = 0 ] || [ "${QT_TEST:-}" = 1 ] || { echo "run with sudo"; exit 1; }
install -d -m 0755 -o "$OPERATOR" "$OUT"
LOG="$OUT/trial.log"
exec > >(tee -a "$LOG") 2>&1
say() { echo "[$(date '+%F %T')] $*"; }
# An array, not a function: `timeout` can only run a command.
# PYLIB: extra site dir for the eval clients (the pipeline venv has no
# pyarrow, which LitQA2 needs to read its parquet).
PYLIB=${PYLIB:-/home/$OPERATOR/munin-staging/pylib-bench}
AS_OP=(sudo -u "$OPERATOR" -H env MUNIN_GATEWAY_TOKEN_FILE="$OUT/.gwtoken" PYTHONPATH="$PYLIB")
[ "${QT_TEST:-}" = 1 ] && AS_OP=(env MUNIN_GATEWAY_TOKEN_FILE="$OUT/.gwtoken" PYTHONPATH="$PYLIB")   # stubbed test run

# Gateway token for the eval clients, never printed.
grep -E '^MUNIN_GATEWAY_TOKEN=' /opt/hugin/config/cluster.env | tail -n1 | cut -d= -f2- | tr -d '"' > "$OUT/.gwtoken"
chown "$OPERATOR" "$OUT/.gwtoken"; chmod 0600 "$OUT/.gwtoken"

slug_of() { case $1 in A) echo qwen4-35b-a3b ;; B) echo qwen4-35b-a3b-nvfp4 ;; C) echo qwen4-35b-a3b-nvfp4-abl ;; esac; }
name_of() { case $1 in A) echo qa ;; B) echo qb ;; C) echo qc ;; esac; }

step() { # name box_minutes cmd...: time-boxed, logged, never fatal
    local n=$1 box=$2; shift 2
    say "step $n (box ${box}m): start"
    local t0=$SECONDS
    timeout --kill-after=60 "${box}m" "$@"; local rc=$?
    say "step $n: rc=$rc after $(( (SECONDS - t0) / 60 ))m"
    echo "$n $rc $(( SECONDS - t0 ))" >> "$ARM_DIR/steps.txt"
    return $rc
}

facts() { # what the arm ran on: image, job, kernels, KV pool, memory
    local name=$1 jid log
    {
        echo "retrieval_image: $(docker inspect -f '{{.Image}}' "munin-retrieval-$name" 2>/dev/null)"
        echo "retrieval_image_created: $(docker image inspect -f '{{.Created}}' "$(docker inspect -f '{{.Image}}' "munin-retrieval-$name" 2>/dev/null)" 2>/dev/null)"
        echo "main_commit: $(git -c safe.directory="$REPO" -C "$REPO" rev-parse --short HEAD)"
        jid=$(cat "/opt/munin/instances/$name/job_id" 2>/dev/null)
        echo "vllm_job: $jid"
        log=$(ls /opt/munin/logs/vllm-inst-*-"$jid".out 2>/dev/null | head -1)
        echo "vllm_log: $log"
        [ -n "$log" ] && grep -h -i -E "GPU KV cache size|Maximum concurrency|Available KV cache|moe backend|NvFp4|nvfp4|b12x|flashinfer|cutlass|Model loading took|quantization=" "$log" | cut -c1-260 | head -25
        echo "gpu0: $(nvidia-smi -i 0 --query-gpu=memory.used,memory.total --format=csv,noheader)"
        echo "host_rss_gib: $(ps -eo rss,cmd | awk '/vllm/ && /'"$VLLM_PORT"'/ {s+=$1} END {printf "%.1f", s/1048576}')"
    } > "$ARM_DIR/facts.txt" 2>&1
    sed 's/^/    /' "$ARM_DIR/facts.txt"
}

wait_free() { # the previous arm's vLLM job exits after `instance down` returns
    local i
    for i in $(seq 1 60); do
        if ! squeue -h -o %j | grep -q '^vllm-inst-' && ! ss -ltn | grep -qE ":($VLLM_PORT|$API_PORT) "; then
            return 0
        fi
        sleep 5
    done
    say "GPU 0 / ports still busy after 5 min:"; squeue -h -o "%i %j %T" | sed 's/^/    /'
    return 1
}

run_arm() {
    local arm=$1 slug name model
    slug=$(slug_of "$arm"); name=$(name_of "$arm")
    model=$(bash -c ". $REPO/backend/config/models/$slug.env; echo \$MODEL_NAME")
    ARM_DIR="$OUT/$arm-$slug"; install -d -m 0755 -o "$OPERATOR" "$ARM_DIR"
    say "===== arm $arm: $slug (model name $model) ====="
    wait_free || { say "arm $arm: not started"; return 1; }
    if ! step up 30 $DEPLOY instance up "$slug" --name "$name" --vllm-port $VLLM_PORT --api-port $API_PORT \
            --gpu-util "$GPU_UTIL" --max-seqs "$MAX_SEQS" --time 0-03:30:00; then
        say "arm $arm: instance up FAILED"; facts "$name"; $DEPLOY instance down "$name"; wait_free; return 1
    fi
    facts "$name"
    local ok=0
    if want smoke; then
        step smoke 10 "${AS_OP[@]}" python3 "$PROBE" smoke --base "http://127.0.0.1:$VLLM_PORT/v1" --model "$model" --out "$ARM_DIR" || ok=1
    fi
    want speed && step speed 15 "${AS_OP[@]}" python3 "$PROBE" speed --base "http://127.0.0.1:$VLLM_PORT/v1" --model "$model" --out "$ARM_DIR"
    want userfail && (cd "$REPO/backend/benchmarks" && step userfail 50 "${AS_OP[@]}" "$PY" -m munin_bench.userfail.run run \
        --tag "quant-$name-$DAY$RUN_SUFFIX" --ids "$UF_IDS" --workers "$CONC" --base "http://127.0.0.1:$API_PORT" \
        --container "munin-retrieval-$name" --wait-url "http://127.0.0.1:$VLLM_PORT/v1/models" \
        --no-egress --quiet none && "${AS_OP[@]}" "$PY" -m munin_bench.userfail.run score --tag "quant-$name-$DAY$RUN_SUFFIX")
    want litqa2 && (cd "$REPO/backend/benchmarks" && step litqa2 45 "${AS_OP[@]}" "$PY" -m munin_bench.ablation.run_arm --arm agentic \
        --n 40 --base-url "http://127.0.0.1:$API_PORT" --tag "quant-$name-$DAY$RUN_SUFFIX" --concurrency "$CONC" \
        && "${AS_OP[@]}" "$PY" -m munin_bench.toolreliability.score "ablation_runs/quant-$name-$DAY$RUN_SUFFIX/agentic.json" --tag "quant-$name-$DAY$RUN_SUFFIX")
    want refusals && step refusals 20 "${AS_OP[@]}" python3 "$PROBE" refusals --base "http://127.0.0.1:$VLLM_PORT/v1" --model "$model" \
        --out "$ARM_DIR" --jbb "$JBB" --concurrency "$MAX_SEQS"
    step down 10 $DEPLOY instance down "$name"
    wait_free
    return $ok
}

say "quant trial: arms [$ARMS], steps [$STEPS], gpu-util $GPU_UTIL, max-seqs $MAX_SEQS, client concurrency $CONC, out $OUT"
squeue -h -o "%i %j %T %b" | sed 's/^/    /'
b_failed=0
for arm in $ARMS; do
    if [ "$arm" = C ] && [ "$b_failed" = 1 ]; then say "arm C skipped: B failed to load or smoke (same format)"; continue; fi
    run_arm "$arm" || { say "arm $arm: FAILED (see above)"; [ "$arm" = B ] && b_failed=1; }
done
say "quant trial done. Production is unchanged; restore it with:"
say "  sudo vllm-service stop && sudo vllm-service start tp2"
