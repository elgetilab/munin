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
    --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu --build-arg WITH_SCIHUB=0 \
    munin/backend/retrieval
docker compose build retrieval

echo "== start"
trap 'docker compose down' EXIT
if ! docker compose up -d --wait --wait-timeout 180 retrieval; then
    docker compose logs --tail 40 retrieval
    exit 1
fi
docker compose logs retrieval | grep "Loaded extension"
# Without the corpus neither the image nor a mount has the paper crawler or Sci-Hub code.
docker compose exec -T retrieval sh -c 'test -z "$(ls -A /app/pipeline)" && ! find / -xdev \
    \( -path /proc -o -path /sys \) -prune -o \( -name scihub.py -o -name crawler_scihub.py -o -name paper_crawler.py \) -print | grep .' \
    || { echo "paper pipeline or Sci-Hub code in an edition without papers"; exit 1; }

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

echo "== it says which packs are on, for a page to go by"
docker compose exec -T retrieval python -c '
import json, urllib.request
with urllib.request.urlopen("http://127.0.0.1:8080/api/system") as r:
    packs = json.load(r)["packs"]
assert packs == [], packs'

echo "== the assistant has this edition's name"
# In what people are shown, and in every prompt and tool description the model got.
docker compose exec -T retrieval python - "$(setting MUNIN_PRODUCT_NAME)" <<'PY'
import json, re, sys, urllib.request
name = sys.argv[1]
for url in ("http://127.0.0.1:8080/api/personas", "http://stub-llm:8000/requests"):
    with urllib.request.urlopen(url) as r:
        text = json.dumps(json.load(r))
    other = re.findall(r".{0,60}\bMunin\b.{0,60}", text)
    if name not in text or other:
        sys.exit(f"{url} does not say {name} alone: {other[:5]}")
    print(url, text.count(name), "times", name)
PY
