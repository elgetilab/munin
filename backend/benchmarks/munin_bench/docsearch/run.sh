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
# Env: IMAGE, NETWORK, MODELS (folder with bge-base), DOC_ENCODER, OUT, ARM_MODELS (folder
# with the other encoders, only for --encoder; README.md, "Arms").
#
# Your own files instead of the committed ones (layout in README.md):
#
#   FIXTURES=/path/to/folder OUT=/path/outside/this/checkout run.sh <tag> --allow-no-grobid
#
# The folder is mounted read-only. OUT is then required and must lie outside
# this checkout, because the scorecard describes your files.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd -P)
TAG=${1:?usage: run.sh <tag> [options]}; shift
fixtures=()
if [ -n "${FIXTURES:-}" ]; then
    FIXTURES=$(cd "$FIXTURES" && pwd) || { echo "FIXTURES: no such folder" >&2; exit 2; }
    [ -n "${OUT:-}" ] || { echo "with FIXTURES, set OUT to a folder outside this checkout" >&2; exit 2; }
    OUT=$(realpath -m "$OUT")
    case "$OUT/" in "$REPO"/*) echo "OUT is inside this checkout; with FIXTURES it must be outside" >&2; exit 2;; esac
    mkdir -p "$OUT"
    fixtures=(-v "$FIXTURES:/fixtures:ro")
    set -- "$@" --fixtures /fixtures
fi
# DOC_ENCODER=granite-107m tests that index as production runs it. MODELS then also has
# granite-107m, as backend/scripts/stage_doc_model.py leaves it.
MODELS=${MODELS:-/opt/munin/data/models}
index=()
[ -z "${DOC_ENCODER:-}" ] || index=(-e DOC_ENCODER="$DOC_ENCODER")
[ ! -d "$MODELS/granite-107m" ] || index+=(-v "$MODELS/granite-107m:/models/granite-107m:ro")
arm_models=()
[ -z "${ARM_MODELS:-}" ] || arm_models=(-v "$(cd "$ARM_MODELS" && pwd):/arm-models:ro")
OUT=${OUT:-$REPO/backend/benchmarks/scorecards}
sha=$(git -C "$REPO" rev-parse --short HEAD)
[ -z "$(git -C "$REPO" status --porcelain -- backend/retrieval backend/benchmarks/munin_bench/docsearch backend/benchmarks/fixtures/docsearch backend/benchmarks/fixtures/docsearch_en2)" ] || sha="$sha-dirty"
docker run --rm --network "${NETWORK:-munin-network}" --cpus 8 --memory 8g \
    -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 \
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/repo/backend/retrieval:/repo/backend/benchmarks \
    -e GROBID_URL="${GROBID_URL:-http://grobid:8070}" -e BGE_MODEL_PATH=/models/bge-base \
    -v "$REPO:/repo:ro" -v "$OUT:/out" "${fixtures[@]}" "${arm_models[@]}" "${index[@]}" -v "$MODELS/bge-base:/models/bge-base:ro" \
    -w /repo/backend/retrieval "${IMAGE:-munin-retrieval:latest}" \
    sh -c 'python3 -m munin_bench.docsearch.run "$@"; rc=$?; chown "$0" /out/*_"$2".json /out/*_"$2".md; exit $rc' \
    "$(id -u):$(id -g)" --tag "$TAG" --out /out --git-sha "$sha" "$@"
