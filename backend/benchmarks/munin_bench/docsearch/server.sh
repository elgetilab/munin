#!/usr/bin/env bash
# The keyword arm on a throwaway Qdrant server of production's version.
#
#   ARM_MODELS=/folder backend/benchmarks/munin_bench/docsearch/server.sh [--encoder NAME --chunk-tokens N]
#
# Starts its own server on its own network without a way out, and removes both.
# The production server is not on that network and cannot be reached.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd -P)
NAME=docsearch-check-$$
arm_models=()
[ -z "${ARM_MODELS:-}" ] || arm_models=(-v "$(cd "$ARM_MODELS" && pwd):/arm-models:ro")
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; docker network rm "$NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT
docker network create --internal "$NAME" >/dev/null
docker run -d --name "$NAME" --network "$NAME" --cpus 2 --memory 1g --tmpfs /qdrant/storage \
    -e QDRANT__TELEMETRY_DISABLED=true "${QDRANT_IMAGE:-qdrant/qdrant:v1.16.3}" >/dev/null
docker run --rm --network "$NAME" --cpus 6 --memory 8g \
    -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 -e PYTHONDONTWRITEBYTECODE=1 \
    -e PYTHONPATH=/repo/backend/retrieval:/repo/backend/benchmarks \
    -e GROBID_URL=http://disabled.invalid -e BGE_MODEL_PATH=/models/bge-base -e URL="http://$NAME:6333" \
    -v "$REPO:/repo:ro" "${arm_models[@]}" -v "${MODELS:-/opt/munin/data/models}/bge-base:/models/bge-base:ro" \
    -w /repo/backend/retrieval "${IMAGE:-munin-retrieval:latest}" \
    sh -c 'for i in $(seq 60); do python3 -c "import httpx,os; httpx.get(os.environ[\"URL\"]+\"/readyz\").raise_for_status()" 2>/dev/null && break; sleep 1; done
           exec python3 -m munin_bench.docsearch.server_check --url "$URL" "$@"' sh "$@"
