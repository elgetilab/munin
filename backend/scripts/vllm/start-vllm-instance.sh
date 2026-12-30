#!/bin/bash
#SBATCH --job-name=vllm-inst
#SBATCH --partition=gputraining
#SBATCH --gres=gpu:batch:1
#SBATCH --cpus-per-task=6
#SBATCH --mem=64G
#SBATCH --time=14-00:00:00
#SBATCH --output=/opt/munin/logs/vllm-inst-%x-%j.out
#SBATCH --error=/opt/munin/logs/vllm-inst-%x-%j.err
# --mem 64G (was 16G until 2026-12-07): Qwen4 keeps its 20.5B-parameter n-gram
# table in pinned host RAM (~19 GiB at FP8, engine RSS ~35 GiB); the cgroup
# limit counts it, so 16G OOM-kills the load. Other backbones use far less.

# ==============================================================================
# MUNIN vLLM SECONDARY INSTANCE - SLURM JOB SCRIPT
# ==============================================================================
# Serves ONE backbone profile on a port other than production's, for an
# evaluation (or a second model beside production). Submitted by
# `deploy.sh instance up <slug> ...`, never by the production scheduler:
#   - the job name is vllm-inst-<name>, which schedule-vllm.sh does not match,
#     so the 02:00 stop and 06:00 start leave it alone;
#   - it runs in gputraining (same node, same priority, no preemption, no
#     MaxTime): `standard` caps jobs at 2 days, and an eval instance died
#     mid-run on that limit (2026-11-18). Default 14 days; `instance up
#     --time` sets another, `instance extend` lengthens a running one;
#   - it claims GPU 0 (gpu:batch:1), the card production leaves free on the
#     single-GPU profile. It cannot coexist with the TP=2 profile;
#   - it writes NONE of the production status files (current_job.txt,
#     service_status.txt, vllm_profile) and does not touch docker compose;
#     the retrieval container that talks to it is created by deploy.sh.
#
# Parameters (environment, exported by `deploy.sh instance up` via sbatch
# --export; every one has a default so a hand `sbatch` works too):
#   MUNIN_MODEL_PROFILE   profile file or slug (required in practice)
#   INSTANCE_NAME         short name, becomes part of log names (default: eval)
#   INSTANCE_PORT         vLLM port (default: 8001)
#   INSTANCE_HOST         bind address (default: 0.0.0.0, which the instance's
#                         retrieval container needs; 127.0.0.1 for a bare
#                         engine test that only host-network clients reach)
#   INSTANCE_GPU_UTIL     --gpu-memory-utilization (default: the profile's)
#   INSTANCE_MAX_NUM_SEQS --max-num-seqs (default: the profile's single-GPU cap)
#   INSTANCE_TP           2 = tensor-parallel over two GPUs with the profile's
#                         TP=2 window and request cap, as production serves
#                         (default: 1). Ask SLURM for two GPUs with it.
#   INSTANCE_STATE_DIR    where health/state files go (default: /opt/munin/instances/<name>)
#   MUNIN_MODEL_ENV_SH, MUNIN_MODELS_DIR, MUNIN_VLLM_VENV
#                         staging overrides for a test start before promotion
#                         (config/models/README.md)
#
# Compared with start-vllm-service.sh this script is deliberately thin: no
# retrieval container management, no window assertion (deploy.sh runs the
# gates against the instance's own API port), no cron interplay.
# ==============================================================================

set -e

INSTANCE_NAME=${INSTANCE_NAME:-eval}
INSTANCE_PORT=${INSTANCE_PORT:-8001}
INSTANCE_HOST=${INSTANCE_HOST:-0.0.0.0}
_HEALTH_HOST=${INSTANCE_HOST/#0.0.0.0/127.0.0.1}
INSTANCE_TP=${INSTANCE_TP:-1}
case "$INSTANCE_TP" in 1) _MODE=single ;; 2) _MODE=tp2 ;; *) echo "[ERROR] INSTANCE_TP must be 1 or 2"; exit 1 ;; esac
INSTANCE_STATE_DIR=${INSTANCE_STATE_DIR:-/opt/munin/instances/$INSTANCE_NAME}

# ------------------------------------------------------------------------------
# Model profile (see start-vllm-service.sh for why the loader is looked up in
# the install location first: SLURM runs a spool copy of this file).
# ------------------------------------------------------------------------------
_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# MUNIN_MODEL_ENV_SH (optional) names a loader to use instead, so a repo
# checkout can be test-started before `deploy.sh vllm` installs it.
for _cand in ${MUNIN_MODEL_ENV_SH:-} /opt/cluster/scripts/llm/model-env.sh "$_SCRIPT_DIR/model-env.sh"; do
    if [ -f "$_cand" ]; then source "$_cand"; break; fi
done
if ! declare -F munin_load_model_env > /dev/null; then
    echo "[ERROR] model-env.sh not found; run: sudo ./deploy.sh vllm"; exit 1
fi
if [ -z "${MUNIN_MODEL_PROFILE:-}" ]; then
    echo "[ERROR] MUNIN_MODEL_PROFILE is required for an instance (a slug or profile path)"; exit 1
fi
# The instance never inherits production's tokenizer dir.
TOKENIZER_HOST_DIR=${TOKENIZER_HOST_DIR:-/opt/munin/data/models/tokenizer-$(basename "${MUNIN_MODEL_PROFILE%.env}")}
MUNIN_VLLM_MODE=$_MODE munin_load_model_env "$MUNIN_MODEL_PROFILE" || exit 1

if [ "$INSTANCE_TP" = 2 ]; then   # as start-vllm-service-tp2.sh
    INSTANCE_GPU_UTIL=${INSTANCE_GPU_UTIL:-0.85}
    INSTANCE_MAX_NUM_SEQS=${INSTANCE_MAX_NUM_SEQS:-$VLLM_MAX_NUM_SEQS_TP2}
    export NCCL_P2P_LEVEL=PXB
else
    INSTANCE_GPU_UTIL=${INSTANCE_GPU_UTIL:-$VLLM_GPU_MEM_UTIL}
    INSTANCE_MAX_NUM_SEQS=${INSTANCE_MAX_NUM_SEQS:-$VLLM_MAX_NUM_SEQS_SINGLE}
fi

# -r, not -f: cluster.env is root-only (mode 600) since the 2026-10 lockdown,
# and under `set -e` sourcing it from a non-root test job aborted the start.
if [ -r /opt/hugin/config/cluster.env ]; then
    source /opt/hugin/config/cluster.env
fi

echo "=============================================="
echo "MUNIN vLLM INSTANCE '$INSTANCE_NAME' starting"
echo "=============================================="
echo "Job ID:     $SLURM_JOB_ID"
echo "Node:       $SLURMD_NODENAME"
echo "Start Time: $(date)"
echo "GPU:        $CUDA_VISIBLE_DEVICES"
echo "Port:       $INSTANCE_HOST:$INSTANCE_PORT"
echo "=============================================="
munin_model_env_summary
echo "  gpu util    : $INSTANCE_GPU_UTIL"
echo "  max seqs    : $INSTANCE_MAX_NUM_SEQS"
echo "=============================================="

source /etc/profile.d/modules.sh
module load cuda/13.0.2
export CUDA_HOME=/opt/cuda/13.0.2
export CUDA_ROOT=/opt/cuda/13.0.2
export CUDA_PATH=/opt/cuda/13.0.2
export CUDACXX=/opt/cuda/13.0.2/bin/nvcc
export PATH=/opt/cuda/13.0.2/bin:$PATH
export LD_LIBRARY_PATH=/opt/cuda/13.0.2/lib64:$LD_LIBRARY_PATH

# The profile's vLLM build (VLLM_VENV, default /opt/munin/services/vllm/venv;
# see model-env.sh). A model that needs a newer vLLM names its own venv.
if [ ! -x "$VLLM_VENV/bin/vllm" ]; then
    echo "[ERROR] no vllm in $VLLM_VENV (profile $MODEL_PROFILE_FILE); install it first"
    exit 1
fi
source "$VLLM_VENV/bin/activate"
echo "vLLM: $VLLM_VENV ($(python -c 'import vllm; print(vllm.__version__)' 2>/dev/null || echo '?'))"

export CUDA_DEVICE_ORDER=PCI_BUS_ID
export NVIDIA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES}"
export VLLM_WORKER_MULTIPROC_METHOD=spawn
export VLLM_SKIP_P2P_CHECK=1
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

if [ ! -f "$MODEL_PATH/config.json" ]; then
    echo "[ERROR] checkpoint missing at $MODEL_PATH (deploy.sh instance up --download fetches it)"
    exit 1
fi

mkdir -p "$INSTANCE_STATE_DIR"
echo "$SLURM_JOB_ID" > "$INSTANCE_STATE_DIR/job_id"
echo "$INSTANCE_PORT" > "$INSTANCE_STATE_DIR/vllm_port"
echo "$MODEL_NAME" > "$INSTANCE_STATE_DIR/model_name"
echo "$MODEL_PROFILE_FILE" > "$INSTANCE_STATE_DIR/profile"
echo "starting" > "$INSTANCE_STATE_DIR/status"

echo ""
echo "Starting vLLM ($MODEL_NAME from $MODEL_PATH) on :$INSTANCE_PORT ..."
# shellcheck disable=SC2086  # VLLM_QUANT_ARGS / VLLM_EXTRA_ARGS are word lists
# 0.0.0.0 by default, not 127.0.0.1: the retrieval container reaches the host through
# host.docker.internal (the docker bridge gateway), which a loopback-only bind
# does not answer. Found on the first instance start (gates: served=False).
vllm serve "$MODEL_PATH" \
    --host "$INSTANCE_HOST" \
    --port "$INSTANCE_PORT" \
    --tensor-parallel-size "$INSTANCE_TP" \
    --gpu-memory-utilization "$INSTANCE_GPU_UTIL" \
    --max-model-len "$VLLM_MAX_MODEL_LEN" \
    --max-num-seqs "$INSTANCE_MAX_NUM_SEQS" \
    $VLLM_QUANT_ARGS \
    --kv-cache-dtype "$VLLM_KV_CACHE_DTYPE" \
    --served-model-name "$MODEL_NAME" \
    --enable-auto-tool-choice \
    --enable-prompt-tokens-details \
    --tool-call-parser "$VLLM_TOOL_PARSER" \
    --reasoning-parser "$VLLM_REASONING_PARSER" \
    "${VLLM_REASONING_ARGS[@]+"${VLLM_REASONING_ARGS[@]}"}" \
    $VLLM_EXTRA_ARGS &
VLLM_PID=$!
echo "vLLM PID: $VLLM_PID"

TIMEOUT_SECONDS=900
INTERVAL=5
ELAPSED=0
while [ $ELAPSED -lt $TIMEOUT_SECONDS ]; do
    if ! kill -0 $VLLM_PID 2>/dev/null; then
        echo "[ERROR] vLLM process exited unexpectedly"
        echo "failed" > "$INSTANCE_STATE_DIR/status"
        exit 1
    fi
    if curl -sf "http://$_HEALTH_HOST:$INSTANCE_PORT/health" > /dev/null 2>&1; then
        echo "[OK] $MODEL_NAME is ready on :$INSTANCE_PORT"
        break
    fi
    if [ $((ELAPSED % 30)) -eq 0 ] && [ $ELAPSED -gt 0 ]; then
        echo "  Still loading... (${ELAPSED}s elapsed)"
    fi
    sleep $INTERVAL
    ELAPSED=$((ELAPSED + INTERVAL))
done
if [ $ELAPSED -ge $TIMEOUT_SECONDS ]; then
    echo "[ERROR] model failed to start within ${TIMEOUT_SECONDS}s"
    echo "failed" > "$INSTANCE_STATE_DIR/status"
    kill $VLLM_PID 2>/dev/null
    exit 1
fi

echo "running" > "$INSTANCE_STATE_DIR/status"
date > "$INSTANCE_STATE_DIR/started_at"
echo ""
echo "Instance '$INSTANCE_NAME' LIVE: http://$_HEALTH_HOST:$INSTANCE_PORT/v1  ($MODEL_NAME)"

CLEANUP_DONE=0
cleanup() {
    [ "$CLEANUP_DONE" -eq 1 ] && return
    CLEANUP_DONE=1
    echo ""
    echo "Shutting down instance '$INSTANCE_NAME' ..."
    kill $VLLM_PID 2>/dev/null || true
    echo "offline" > "$INSTANCE_STATE_DIR/status"
    rm -f "$INSTANCE_STATE_DIR/job_id"
    echo "[OK] instance stopped."
}
trap cleanup EXIT SIGTERM SIGINT

while kill -0 $VLLM_PID 2>/dev/null; do
    sleep 30
done
echo "$(date): vLLM process exited"
