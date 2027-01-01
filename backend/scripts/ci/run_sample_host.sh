#!/usr/bin/env bash
# Build and boot Munin inside another application (docs/EMBEDDING.md) and use it
# over HTTP and in a browser: the real gateway, retrieval and page, a stub instead
# of a language model, and the small host application in tests/sample_host.
# munin-auth does not run.
#
#   (cd frontend/webui && npm ci && npx playwright install chromium)    # once
#   backend/scripts/ci/run_sample_host.sh      # needs Docker with Compose 2.24
#
# Each run has its own project, network and temporary folder, and only the sample
# host has a port, a free one on 127.0.0.1 (or SAMPLE_PORT), so it can run beside a
# live Munin. The images munin-sample-host-* stay, for the build cache. KEEP=1
# leaves everything running to look at. Pictures of a failed browser check go to
# SAMPLE_SHOTS if it is set.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
HOST="$REPO/tests/sample_host"
WORK="$(mktemp -d)"
PROJECT="munin-sample-host-$$"
[ -d "$REPO/frontend/webui/node_modules/@playwright/test" ] \
    || { echo "The browser checks need: cd frontend/webui && npm ci && npx playwright install chromium" >&2; exit 1; }
PORT="${SAMPLE_PORT:-$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')}"
# localhost, because a browser gives microphone and clipboard only to a page it trusts.
ORIGIN="http://localhost:$PORT"

# Every setting, so that nothing falls back to a default under /opt/munin. The
# secrets are made for this run.
secret() { head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
cat > "$WORK/settings.env" <<END
MUNIN_PREFIX=$PROJECT
SAMPLE_REPO=$REPO
SAMPLE_SRC=$HOST
SAMPLE_WORK=$WORK
SAMPLE_PORT=$PORT

# Embedded mode, as docs/EMBEDDING.md lists it.
MUNIN_EMBEDDED=1
MUNIN_HOST_TOKEN=$(secret)
MUNIN_HOST_TOKEN_NEXT=$(secret)
MUNIN_GATEWAY_TOKEN=$(secret)
KB_GATE_TOKEN=$(secret)
MUNIN_HOST_ORIGIN=$ORIGIN
AUTH_CHECK_ROLE_URL=http://api-gateway:8070/host/check-role
CONTRIBUTORS_SYNC_URL=
BACKEND_URL=http://retrieval:8080
# Has to do nothing in embedded mode.
ADMIN_EMAILS=nikos@example.org

MUNIN_DOMAIN=localhost
MUNIN_PUBLIC_URL=$ORIGIN/munin
AUTH_SECRET_KEY=unused
LLM_BASE_URL=http://stub-llm:8000
LLM_MODEL_NAME=stub
MUNIN_DISABLED_TOOLS=paper_search,get_citations,get_references,get_author_papers,get_paper_pdf,check_papers_availability,browse_tag_papers
# Compose asks for these although neither service runs.
NEO4J_PASSWORD=unused
SEARXNG_SECRET=unused

MUNIN_ROOT=$WORK/munin
MUNIN_UPLOADS_DIR=$WORK/uploads
MUNIN_RETRIEVAL_SRC=$REPO/backend/retrieval
MUNIN_PIPELINE_SRC=$REPO/backend/scripts/pipeline
MUNIN_PERSONAS_SRC=$REPO/shared/personas
MUNIN_AGENT_CONFIG=$REPO/backend/config
MUNIN_FRONTEND_SRC=$REPO/frontend
MUNIN_SHARED_SRC=$REPO/shared
END
mkdir "$WORK/gateway" "$WORK/chat"
cp "$REPO/frontend/config/quotas.yml.example" "$WORK/gateway/quotas.yml"

# env -i: a variable of the caller would win over the file, for example MUNIN_ROOT.
compose() {
    env -i PATH="$PATH" HOME="$HOME" docker compose --project-name "$PROJECT" --env-file "$WORK/settings.env" \
        -f "$REPO/backend/docker/docker-compose.yml" -f "$REPO/frontend/docker-compose.yml" \
        -f "$REPO/frontend/embedded.yml" -f "$HOST/compose.yml" \
        --profile rag "$@"
}
check() { echo "== $1"; compose --profile check run --rm --no-deps -T -e PAPER_LINK="${PAPER_LINK:-}" check "$1"; }

cleanup() {
    status=$?
    if [ "$status" != 0 ]; then
        for s in sample-host api-gateway retrieval; do echo "--- $s"; compose logs --tail 60 "$s" || true; done
    fi
    if [ -n "${KEEP:-}" ]; then
        echo "left running: $ORIGIN, project $PROJECT, settings in $WORK/settings.env"
        return
    fi
    compose down -v --remove-orphans || true
    # The containers wrote there as root.
    docker run --rm --network none -v "$WORK:/work" python:3.11.14-slim rm -rf /work/munin /work/gateway /work/chat || true
    rm -rf "$WORK"
}
trap cleanup EXIT

echo "== plain \`docker compose up\` and upgrade.sh leave Munin's own login alone"
if compose config --services | grep -Ex 'caddy|munin-auth|tusd|hook-service'; then exit 1; fi

echo "== build"
compose build retrieval api-gateway webui-build

echo "== start"
compose up -d --wait --wait-timeout 180 qdrant stub-llm retrieval api-gateway sample-host
running=$(compose ps --services | sort | xargs)
[ "$running" = "api-gateway qdrant retrieval sample-host stub-llm" ] || { echo "unexpected services: $running"; exit 1; }

# What retrieval puts in front of its paper links, as it understood the setting.
PAPER_LINK=$(compose exec -T retrieval python -c 'import site_config; print(site_config.PUBLIC_URL + "/paper/10.1000%2Fsample(1)/pdf/exists")')

check before-the-page
echo "== the page is built while the gateway runs"
compose run --rm --no-deps -T webui-build
check page
check use
check refuse
check hidden
check block

echo "== in a browser"
node "$HOST/browser.mjs" "$ORIGIN"

echo "== the backend is down while somebody is blocked"
compose stop retrieval
check block-while-down
# The gateway starts again too: users and blocks are in its database.
compose restart api-gateway
compose up -d --wait --wait-timeout 180 --no-deps retrieval
check after-restart

echo "sample host ok"
