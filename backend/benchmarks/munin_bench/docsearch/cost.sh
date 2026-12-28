#!/usr/bin/env bash
# Memory and time of one encoder on 4 cores, without any network.
#
#   ARM_MODELS=/folder MEMORY=12g backend/benchmarks/munin_bench/docsearch/cost.sh --encoder e5-base --chunk-tokens 512
#
# MEMORY=3g is what Lite gives the retrieval service. If the kernel kills the
# run there, the encoder does not fit. Not killed is no proof: see "reread_mb" of
# --worst-moment, model pages the kernel dropped and had to read again.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd -P)
arm_models=()
[ -z "${ARM_MODELS:-}" ] || arm_models=(-v "$(cd "$ARM_MODELS" && pwd):/arm-models:ro")
MEMORY=${MEMORY:-12g}
rc=0
# cpuset and not --cpus: torch starts one thread per core it can see.
docker run --rm --network none --cpuset-cpus "${CPUSET:-0-3}" --memory "$MEMORY" --memory-swap "$MEMORY" \
    -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 -e PYTHONDONTWRITEBYTECODE=1 \
    -e PYTHONPATH=/repo/backend/retrieval:/repo/backend/benchmarks \
    -e MUNIN_CORPUS=0 -e BGE_MODEL_PATH=/tmp/models/bge-base -e QDRANT_HOST=disabled.invalid \
    -v "$REPO:/repo:ro" "${arm_models[@]}" -v "${MODELS:-/opt/munin/data/models}/bge-base:/models/bge-base:ro" \
    -w /repo/backend/retrieval "${IMAGE:-munin-retrieval:latest}" \
    python3 -m munin_bench.docsearch.cost "$@" || rc=$?
[ "$rc" != 137 ] || echo "KILLED: does not fit into $MEMORY"
exit "$rc"
