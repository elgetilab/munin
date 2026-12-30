#!/usr/bin/env bash
# Build this edition, start it against a stub LLM, and run its own cases.
# Needs Docker, and Python with httpx. Uses .env; the stub replaces the model.
#
# Removes the containers and networks at the end. Data, results and images stay.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

setting() { sed -n "s/^$1=//p" .env; }
export COMPOSE_FILE="$(setting COMPOSE_FILE):compose.stub.yml"
export LLM_BASE_URL=http://stub-llm:8000 LLM_MODEL_NAME=stub
export PYTHONPATH=munin/backend/benchmarks PYTHONDONTWRITEBYTECODE=1
PREFIX=$(setting MUNIN_PREFIX)
TAG=check-$(date +%s)
OWN=(--cases cases --id-prefix wheelhouse --checks checks.py)

echo "== cases are valid"
python3 -m munin_bench.userfail.run validate "${OWN[@]}"

echo "== build"
# With a published image as EDITION_BASE_IMAGE, leave this first build out.
docker build -t "$(setting EDITION_BASE_IMAGE)" \
    --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu munin/backend/retrieval
docker compose build retrieval

echo "== start"
trap 'docker compose down' EXIT
if ! docker compose up -d --wait --wait-timeout 180 retrieval; then
    docker compose logs --tail 40 retrieval
    exit 1
fi
docker compose logs retrieval | grep "Loaded extension"

echo "== run the cases"
python3 -m munin_bench.userfail.run run --tag "$TAG" "${OWN[@]}" --out results \
    --base "http://127.0.0.1:$(setting RETRIEVAL_HOST_PORT)" --container "$PREFIX-retrieval" --always-on
python3 -m munin_bench.userfail.run score --tag "$TAG" "${OWN[@]}" --out results
# `score` ends with 0 also when a case failed, so read the scorecard.
python3 - "results/scorecards/$TAG.json" <<'PY'
import json, sys
card = json.load(open(sys.argv[1]))
for case in card["cases"]:
    print(case["id"], "passed" if case["pass"] else f"FAILED {case['failed_checks']}")
sys.exit(not all(case["pass"] for case in card["cases"]))
PY
