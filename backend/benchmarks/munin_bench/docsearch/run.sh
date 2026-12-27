#!/usr/bin/env bash
# Run the document-search track against this checkout's code, on the CPU, with
# the packages of the retrieval image.
#
#   backend/benchmarks/munin_bench/docsearch/run.sh <tag> [run.py options]
#
# Writes backend/benchmarks/scorecards/<date>_<tag>.{json,md}. The checkout is
# mounted read-only except for that folder (the image keeps its packages in
# root's home, so the container runs as root and hands the files back). The network is joined for GROBID
# only; the index is in memory and uploads go to the container's /tmp.
#
# Env: IMAGE, NETWORK, MODELS (folder with bge-base), OUT.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)
TAG=${1:?usage: run.sh <tag> [options]}; shift
OUT=${OUT:-$REPO/backend/benchmarks/scorecards}
sha=$(git -C "$REPO" rev-parse --short HEAD)
[ -z "$(git -C "$REPO" status --porcelain -- backend/retrieval backend/benchmarks/munin_bench/docsearch backend/benchmarks/fixtures/docsearch)" ] || sha="$sha-dirty"
docker run --rm --network "${NETWORK:-munin-network}" --cpus 8 --memory 8g \
    -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 \
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/repo/backend/retrieval:/repo/backend/benchmarks \
    -e GROBID_URL="${GROBID_URL:-http://grobid:8070}" -e BGE_MODEL_PATH=/models/bge-base \
    -v "$REPO:/repo:ro" -v "$OUT:/out" -v "${MODELS:-/opt/munin/data/models}/bge-base:/models/bge-base:ro" \
    -w /repo/backend/retrieval "${IMAGE:-munin-retrieval:latest}" \
    sh -c 'python3 -m munin_bench.docsearch.run "$@"; rc=$?; chown "$0" /out/*_"$2".json /out/*_"$2".md; exit $rc' \
    "$(id -u):$(id -g)" --tag "$TAG" --out /out --git-sha "$sha" "$@"
