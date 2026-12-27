#!/bin/bash
# Same-code user-failure runs for the noise reference: two groups of three full
# runs against ONE test instance, web access off, then judged and scored.
#
#   backend/benchmarks/scripts/noise_reference.sh <api-port> <container> [workers]
#
# The groups alternate (g1-r1, g2-r1, g1-r2, ...), so a slow drift of the
# machine lands in both. Resumable: a second call continues where it stopped.
# It refuses to go on when the instance's image, model or window changed since
# the first run, because then the runs are not "same code" any more.
# Add the two groups to scorecards/userfail/noise_reference.json by hand.
#
# DAY=YYYY-MM-DD   first day of the runs (tags; set it when resuming later)
# JUDGE=0          replay only (the judge calls the paid Claude API)
# PY=python        interpreter with httpx and anthropic
set -euo pipefail
PORT=${1:?api port} CONTAINER=${2:?container} WORKERS=${3:-3}
DAY=${DAY:-$(date +%F)} PY=${PY:-python3}
[ "$PORT" != 8080 ] || { echo "[ERROR] 8080 is production"; exit 1; }
cd "$(dirname "${BASH_SOURCE[0]}")/.."
BASE=http://127.0.0.1:$PORT
STORE=${MUNIN_USERFAIL_DIR:-/opt/munin/data/evals/user-failures}
REF="$STORE/runs/noise-$DAY.setup"

# The cases this user can read. Drafts of the weekly review are root-only and
# not part of the 111 the earlier sets used; the list is fixed by the first run.
IDS="$STORE/runs/noise-$DAY.ids"
[ -s "$IDS" ] || find "$STORE/cases" -name 'uf-*.json' ! -name 'uf-r2*' -readable -printf '%f\n' | sed 's/\.json$//' | sort > "$IDS"
echo "[noise] $(wc -l < "$IDS") cases, $WORKERS workers, $BASE"

setup() {
    docker inspect -f '{{.Image}}' "$CONTAINER"
    docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$CONTAINER" | grep -E '^(VLLM_|LLM_[A-Z]*(MODE|EFFORT|BUDGET|TOGGLE|VISION)|SAMPLING_|MUNIN_(ROLE|SKILLS|RUN|SEARCH|SOURCE))' | sort
}
for r in 1 2 3; do
    for g in a4g1 a4g2; do
        tag="${DAY}_full-$g-r$r"
        if [ -f "$REF" ]; then
            diff <(setup) "$REF" || { echo "[ERROR] the instance changed since the first run"; exit 1; }
        else
            setup > "$REF"
        fi
        echo "[noise] $tag $(date +%T)"
        "$PY" -m munin_bench.userfail.run run --tag "$tag" --base "$BASE" --container "$CONTAINER" \
            --workers "$WORKERS" --no-egress --always-on --ids "$(paste -sd, "$IDS")"
        [ "${JUDGE:-1}" = 1 ] || continue
        "$PY" -m munin_bench.userfail.run judge --tag "$tag"
        "$PY" -m munin_bench.userfail.run score --tag "$tag"
    done
done
echo "[noise] done $(date +%T)"
