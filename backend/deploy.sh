#!/bin/bash
# ==============================================================================
# MUNIN BACKEND - DEPLOYMENT SCRIPT
# ==============================================================================
# The reference deployment's tooling (see docs/install/reference-deployment.md),
# not a general installer: syncs this repo into /opt/munin/, installs the
# systemd units and the SLURM vLLM scripts, rebuilds and restarts containers.
# Runs as root on the cluster head. A plain install uses scripts/configure.sh
# and docker compose instead (INSTALL.md).
#
# Usage:
#   sudo ./deploy.sh all            - everything (recommended first run)
#   sudo ./deploy.sh dirs           - create filesystem layout
#   sudo ./deploy.sh compose        - docker/docker-compose.yml
#   sudo ./deploy.sh personas       - persona JSON + logos (loaded when
#                                     retrieval starts: follow with `retrieval`)
#   sudo ./deploy.sh agents         - config/faq.yml + skills/ + munin.env.template
#   sudo ./deploy.sh models         - stage embedding models (bge-large etc.)
#   sudo ./deploy.sh vllm           - scripts/vllm/*.sh → /opt/cluster/scripts/llm/,
#                                     config/models/*.env → /opt/munin/config/models/
#   sudo ./deploy.sh model activate <slug>  - make config/models/<slug>.env the
#                                     production backbone: writes active-model.env,
#                                     stages its tokenizer, recreates retrieval.
#                                     vLLM itself restarts on the next
#                                     `vllm-service stop && vllm-service start`
#                                     (or pass --restart-vllm to do it now).
#   sudo ./deploy.sh model status   - active profile vs what vLLM / retrieval serve
#   sudo ./deploy.sh model validate <slug>  - check a profile file, change nothing
#   sudo ./deploy.sh instance up <slug> --name <n> [--vllm-port 8001] [--api-port 8082]
#                                     [--corpus shadow] [--vllm <other-instance>]
#                                     [--env MUNIN_FLAG=value ...] (instance-only feature flags)
#                                     [--gpu-util 0.90] [--max-seqs 4] [--download]
#                                     [--time 14-00:00:00] (SLURM limit, default 14 days)
#                                     [--vllm-url http://HOST:PORT] (a vLLM started
#                                     elsewhere, e.g. on the second node; no job here)
#                                     [--serve tp2] (that vLLM runs the profile's TP=2
#                                     window, as production does)
#                                   - a SECOND backbone beside production: its own
#                                     vLLM job on GPU 0 (or another instance's vLLM)
#                                     and its own retrieval container, gated, never
#                                     routed to users. Eval only.
#   sudo ./deploy.sh instance down <n> | ls | gates <n> | logs <n> [docker-logs args]
#   sudo ./deploy.sh instance extend <n> <time>  - lengthen a running instance's vLLM job
#   sudo ./deploy.sh sudoers        - passwordless deploy.sh / vllm-service /
#                                     munin-maintenance for MUNIN_OPERATOR
#                                     (default: the invoking sudo user), so the
#                                     benchmark driver can run unattended
#                                     (+ /etc/sudoers.d/munin-jobs once `jobs` has
#                                     made the munin-jobs user)
#   sudo ./deploy.sh maintenance    - maintenance-mode toggle → munin-maintenance
#   sudo ./deploy.sh guard          - guard service (safety classifier, CPU)
#   sudo ./deploy.sh tunnel         - munin-tunnel.service (+ daemon-reload + restart)
#   sudo ./deploy.sh jump-tunnel    - optional munin-jump-tunnel.service (JUMP_FORWARD in cluster.env)
#   sudo ./deploy.sh knowledge      - §15 embedding-map script + nightly timer
#   sudo ./deploy.sh nightly-tests  - nightly retrieval test runner + 02:30 timer
#   sudo ./deploy.sh review         - weekly chat review (report + e-mail), Mondays 00:15
#                                     (not in `all`; needs a `retrieval` deploy
#                                     first so the image ships tests/run_suite.py)
#   sudo ./deploy.sh jobs           - Munin jobs broker (docs/MUNIN-JOBS-PLAN.md): user
#                                     munin-jobs (uid/gid 61000), package + venv in
#                                     services/jobs, config/munin-jobs.yml, the
#                                     munin-jobs.service, a reference copy of munin-jobdir,
#                                     and (transport ssh, the default) the broker's key for
#                                     munin-jobdir on sleipnir plus sleipnir's pinned host
#                                     key; prints the MUNIN_JOBS_BROKER_PUBKEY line for
#                                     sleipnir's cluster.env. Not in `all`; follow with
#                                     `sudoers` for its sudo rules. Cluster order: Hugin
#                                     docs/MUNIN-JOBS-RUNBOOK.md.
#   sudo ./deploy.sh jobs-key       - Only the broker's key and sleipnir's pinned host key
#                                     (checked against JOBS_SSH_HOSTKEY_FP), plus the lines
#                                     for sleipnir's cluster.env; the broker is not touched,
#                                     so the preview stays on (runbook step 5a).
#   sudo ./deploy.sh munin-code     - Munin Code version gate + daily 10:30 timer: tests
#                                     the newest Qwen Code release against the Munin API,
#                                     writes data/munin-code/approved.json on a pass
#                                     (not in `all`; needs MUNIN_CODE_GATE_KEY in cluster.env)
#   sudo ./deploy.sh pipeline       - paper_pipeline.py → /opt/cluster/scripts/pipeline/ (§28)
#   sudo ./deploy.sh retrieval      - retrieval/ code, rebuild + restart container
#   sudo ./deploy.sh searxng        - searxng settings.yml + restart container
#   sudo ./deploy.sh sandbox        - run_python sandbox image + container
#   sudo ./deploy.sh voice          - munin-voice (speech to text + text to speech):
#                                     pinned models, image + container. Not in `all`.
#   sudo ./deploy.sh monitoring     - prometheus on the metrics endpoint
#   sudo ./deploy.sh fallback       - llm-claude + llm-failover containers (Claude
#                                     Haiku behind vLLM; docs/ops/HAIKU-FALLBACK.md).
#                                     Retrieval uses them once cluster.env has
#                                     LLM_BASE_URL=http://llm-failover:8000 and
#                                     `deploy.sh retrieval` has run.
#   sudo ./deploy.sh verify         - smoke-test /api/status, /api/personas,
#                                     the paper encoder/collection pairing and
#                                     the deep research router
#   sudo ./deploy.sh measure <git ref> --cases <ids|categories|review|all>
#                                   [--runs 3] [--port 8083] [--tests] [--drop-image]
#                                   - before and after for a branch: builds it into a
#                                     test copy of retrieval (own image tag, shares
#                                     production's vLLM), replays the cases on
#                                     production and the copy, removes the copy.
#                                     Results: /opt/munin/data/reviews/measure/.
#                                     Advisory only (REVIEW-LOOP-PLAN.md 10e).
#   sudo ./deploy.sh --dry-run <mode> - show what would change, do nothing
#
# NOTE: vLLM SLURM job changes only take effect on next submission. Use
#   vllm-service stop && vllm-service start (or schedule-vllm.sh) to cut over.
# ==============================================================================

set -e

DRY_RUN=0
if [ "$1" = "--dry-run" ]; then
    DRY_RUN=1
    shift
fi

MODE=${1:-}
if [ -z "$MODE" ]; then
    echo "Usage: sudo $0 [--dry-run] <mode>"
    echo "Modes: all dirs compose personas agents models vllm model instance measure sudoers maintenance tunnel jump-tunnel knowledge nightly-tests review jobs jobs-key munin-code pipeline retrieval sandbox voice guard searxng monitoring fallback verify"
    exit 1
fi
shift

# `model` takes a sub-command and its own flags; everything else takes none.
MODEL_ARGS=()
if [ "$MODE" = "model" ] || [ "$MODE" = "instance" ] || [ "$MODE" = "measure" ]; then
    MODEL_ARGS=("$@")
elif [ $# -gt 0 ]; then
    echo "[ERROR] Unknown argument: $1"
    exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARED_DIR="$(cd "$REPO_DIR/../shared" && pwd)"

MUNIN_ROOT=/opt/munin
MUNIN_CONFIG=$MUNIN_ROOT/config
MUNIN_PERSONAS=$MUNIN_ROOT/personas
MUNIN_DATA=$MUNIN_ROOT/data
MUNIN_USER_DOCS=$MUNIN_DATA/user_docs
MUNIN_LOGS=$MUNIN_ROOT/logs
MUNIN_DEEPRESEARCH=$MUNIN_ROOT/deepresearch
MUNIN_DOCKER=$MUNIN_ROOT/docker
MUNIN_RETRIEVAL=$MUNIN_ROOT/services/retrieval
MUNIN_SEARXNG=$MUNIN_ROOT/services/searxng
MUNIN_SANDBOX=$MUNIN_ROOT/services/sandbox
MUNIN_LLM_CLAUDE=$MUNIN_ROOT/services/llm-claude
MUNIN_LLM_FAILOVER=$MUNIN_ROOT/services/llm-failover
MUNIN_VOICE=$MUNIN_ROOT/services/voice
MUNIN_GUARD=$MUNIN_ROOT/services/guard

CLUSTER_SCRIPTS=/opt/cluster/scripts/llm
SYSTEMD_DIR=/etc/systemd/system
# The reference cluster's env file. Override for another layout:
#   sudo HUGIN_ENV=/etc/munin/cluster.env ./deploy.sh all
HUGIN_ENV=${HUGIN_ENV:-/opt/hugin/config/cluster.env}

# The historical vLLM venv: what a profile without VLLM_VENV runs on, and the
# home of the `hf` CLI every download here uses. A profile may name a newer
# venv (installed by Hugin `deploy.sh vllm-venv <version>`); loading that
# profile re-points VLLM_VENV, so downloads always go through DEFAULT_VLLM_VENV.
DEFAULT_VLLM_VENV=/opt/munin/services/vllm/venv
VLLM_VENV=$DEFAULT_VLLM_VENV

# The production backbone is named in exactly one place: the active model
# profile (/opt/munin/config/active-model.env, a copy of config/models/<slug>.env
# made by `deploy.sh model activate`). scripts/vllm/model-env.sh loads it and
# exports the variables docker compose substitutes into the retrieval
# container. Until 2026-09-15 this file carried its own VLLM_MODEL_DIR literal
# that had to be kept in step with the SLURM script by hand; missing it left
# the container budgeting context with the previous model's tokenizer.
MODEL_ENV_SH=$REPO_DIR/scripts/vllm/model-env.sh
MODEL_PROFILES_SRC=$REPO_DIR/config/models
MODEL_PROFILES_DST=$MUNIN_ROOT/config/models
INSTANCES_DIR=$MUNIN_ROOT/instances
INSTANCE_SCRIPT=$CLUSTER_SCRIPTS/start-vllm-instance.sh
GATES_PY=$CLUSTER_SCRIPTS/backbone_gates.py
ACTIVE_MODEL_ENV=$MUNIN_ROOT/config/active-model.env
# The profile a box with no active-model.env yet is assumed to run: the
# reference deployment. `model activate` replaces the assumption with a file.
DEFAULT_MODEL_SLUG=qwen3.8-27b

# Embedding models the retrieval container mounts read-only. bge-large is
# the live paper encoder since the 2026-07 cutover; specter/papers is the
# rollback pair. Keep these paths in sync with the retrieval volume mounts
# in docker/docker-compose.yml.
MODELS_DIR=$MUNIN_ROOT/data/models
BGE_LARGE_DIR=$MODELS_DIR/bge-large
BGE_LARGE_HF_ID="BAAI/bge-large-en-v1.5"
BGE_BASE_DIR=$MODELS_DIR/bge-base
SPECTER_DIR=$MODELS_DIR/specter

# Voice models, pinned to Hugging Face revisions; the voice container mounts
# this dir read-only at /models. Keep in step with backend/voice/app.py and
# docs/agent-track/VOICE-MODE-PLAN.md.
VOICE_MODELS_DIR=$MODELS_DIR/voice
GUARD_MODELS_DIR=$MODELS_DIR/guard
# The guard's GGUF, staged by backend/scripts/guard/build_gguf.sh from a
# pinned HF revision and a pinned converter (never a community upload: the
# guard is a safety boundary).
GUARD_GGUF=${GUARD_GGUF:-qwen3guard-gen-0.6b-q8.gguf}
# Where build_gguf.sh leaves it: the invoking operator's staging dir, the
# same place the backbone checkpoints are staged before install.
GUARD_STAGE=${GUARD_STAGE:-$(getent passwd "${MUNIN_OPERATOR:-${SUDO_USER:-root}}" | cut -d: -f6)/munin-staging/models}
VOICE_STT_REPO=istupakov/parakeet-tdt-0.6b-v3-onnx
VOICE_STT_REVISION=12905fe4f1766394867ef901b8ef4673a1f4fe2b
VOICE_STT_FILES="config.json vocab.txt nemo128.onnx encoder-model.int8.onnx decoder_joint-model.int8.onnx"
VOICE_TTS_REPO=rhasspy/piper-voices
VOICE_TTS_REVISION=614fc090ceb399b07c52e6c9e4c8cc6523a44b9f
# Paths inside the repo; installed flat as piper/<basename>(.json).
VOICE_TTS_VOICES="de/de_DE/kerstin/medium/de_DE-kerstin-medium en/en_GB/cori/high/en_GB-cori-high"

echo "=============================================="
echo "MUNIN BACKEND - Deployment"
echo "=============================================="
echo "Repo:    $REPO_DIR"
echo "Mode:    $MODE"
[ "$DRY_RUN" = "1" ] && echo "Dry run: YES (no changes will be made)"
echo ""

# ------------------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------------------
run() {
    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] $*"
    else
        eval "$@"
    fi
}

need_root() {
    # `verify` is read-only (curl only); dry-runs never mutate anything.
    if [ "$MODE" = "verify" ] || [ "$DRY_RUN" = "1" ]; then
        return 0
    fi
    if [ "$MODE" = "model" ] && [ "${MODEL_ARGS[0]:-}" != "activate" ]; then
        return 0   # status / validate only read
    fi
    if [ "$MODE" = "instance" ] && [ "${MODEL_ARGS[0]:-}" = "ls" ]; then
        return 0
    fi
    if [ "$EUID" -ne 0 ]; then
        echo "[ERROR] This script must be run as root (use sudo)"
        exit 1
    fi
}

need_file() {
    if [ ! -e "$1" ]; then
        echo "[ERROR] Required file missing: $1"
        exit 1
    fi
}

# ------------------------------------------------------------------------------
# dirs: create everything that retrieval and deep research expect
# ------------------------------------------------------------------------------
deploy_dirs() {
    echo "[dirs] Ensuring filesystem layout..."
    run "mkdir -p $MUNIN_CONFIG $MUNIN_PERSONAS/logos"
    run "mkdir -p $MUNIN_DATA $MUNIN_DATA/reported $MUNIN_USER_DOCS $MUNIN_LOGS"
    # Runtime dirs the retrieval container writes into via the /data mount.
    # The code mkdirs them on first use, so this is mostly so a fresh cluster
    # has the layout visible (and documented) before anything runs. See
    # docs/RUNTIME-CONFIG.md for what writes where and how each one grows.
    #   deep_research/  in-process Deep Research job checkpoints (dr_*.json)
    #   agent_traces/   per-turn agent traces (AGENT_TRACE_DIR)
    #   agent_extracts/ source-agent extractions (AGENT_EXTRACT_DIR)
    #   papers_cached/  read_paper full-text cache (grows; PAPERS_CACHE_WARN_GB)
    run "mkdir -p $MUNIN_DATA/deep_research $MUNIN_DATA/agent_traces"
    # Private regression set mined from real failed chats (user text; never in git).
    # Owned by the operator who runs the eval harness, readable by nobody else.
    run "install -d -m 700 -o ${SUDO_USER:-root} $MUNIN_DATA/evals/user-failures"
    run "mkdir -p $MUNIN_DATA/agent_extracts $MUNIN_DATA/papers_cached"
    # Retired research queue: nothing writes here now, kept so old reports resolve.
    run "mkdir -p $MUNIN_DEEPRESEARCH/queue $MUNIN_DEEPRESEARCH/jobs"
    run "mkdir -p $MUNIN_DOCKER $MUNIN_RETRIEVAL $MUNIN_SANDBOX"
    #   sandbox/scratch, sandbox/meta  the sandbox's persistent volumes (files
    #   user code writes; immutable artifact store, inputs and run code).
    #   Root-owned; the sandbox sets their modes itself at start.
    run "mkdir -p $MUNIN_DATA/sandbox/scratch $MUNIN_DATA/sandbox/meta"
    run "mkdir -p $CLUSTER_SCRIPTS"

    # Deep research queue needs docker group write access
    if getent group docker >/dev/null 2>&1; then
        run "chown -R root:docker $MUNIN_DEEPRESEARCH"
        run "chmod 775 $MUNIN_DEEPRESEARCH/queue"
        run "chmod 755 $MUNIN_DEEPRESEARCH/jobs"
    fi

    # Empty SLURM queue file (only if missing)
    if [ ! -f $MUNIN_DEEPRESEARCH/slurm_queue.json ]; then
        run "echo '{\"total_jobs\":0,\"deepresearch_jobs\":0,\"queue\":[],\"updated_at\":null}' > $MUNIN_DEEPRESEARCH/slurm_queue.json"
        run "chmod 644 $MUNIN_DEEPRESEARCH/slurm_queue.json"
    fi

    # Docker compose auto-loads ./.env from the compose dir - symlink to the
    # shared cluster env so NEO4J_PASSWORD, SEMANTIC_SCHOLAR_API_KEY, etc.
    # flow through to retrieval without duplication.
    if [ -f "$HUGIN_ENV" ] && [ ! -e $MUNIN_DOCKER/.env ]; then
        run "ln -sf $HUGIN_ENV $MUNIN_DOCKER/.env"
    fi

    echo "[OK] dirs"
}

# ------------------------------------------------------------------------------
# compose: copy docker-compose.yml + grobid.yaml (no restart)
# ------------------------------------------------------------------------------
# ------------------------------------------------------------------------------
# Compose project guard.
#
# docker-compose.yml now pins `name: ${MUNIN_PREFIX:-munin}`. Before that it had
# no `name:`, so Compose derived the project from the directory basename -
# `docker` for /opt/munin/docker, and ALSO `docker` for a clone's own
# backend/docker. Two unrelated checkouts looked like one stack: a `compose up`
# from a clone recreated the live containers against the clone's empty data
# dirs, and a `compose down` took production out (2026-08-14).
#
# Consequence for the cluster: containers deployed before the pin carry
# project=docker and will collide by container_name with the newly-named
# project. Catch it here with the exact remedy rather than letting `up` fail
# halfway through a deploy.
# ------------------------------------------------------------------------------
COMPOSE_PROJECT_EXPECTED=${MUNIN_PREFIX:-munin}

# Returns the compose project of the running stack, or empty if nothing runs.
running_compose_project() {
    docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' \
        "${COMPOSE_PROJECT_EXPECTED}-retrieval" 2>/dev/null || true
}

print_compose_migration() {
    local running="$1"
    echo ""
    echo "        One-time migration. ORDER MATTERS: the pinned name only takes"
    echo "        effect once the new compose file is installed, and the old"
    echo "        stack must be torn down by its OLD project name."
    echo ""
    echo "          # 1. install the compose file that pins the project name"
    echo "          sudo ./deploy.sh compose"
    echo ""
    echo "          # 2. tear down the OLD project. -p is required (the new file"
    echo "          #    now says '$COMPOSE_PROJECT_EXPECTED'), and the profile flags are"
    echo "          #    required or retrieval/sandbox/prometheus are left behind."
    echo "          cd $MUNIN_DOCKER"
    echo "          sudo docker compose -p $running --profile rag --profile monitoring down"
    echo ""
    echo "          # 3. bring it back up under the pinned name"
    echo "          sudo docker compose --profile rag --profile monitoring up -d"
    echo ""
    echo "        Application data is on bind mounts and is untouched. Prometheus"
    echo "        history is the one casualty: its volume is project-scoped, so"
    echo "        '${running}_prometheus_data' is orphaned (not deleted)."
    echo ""
}

# Load the active model profile into this shell (exports the compose-visible
# variables). Falls back to the repo's default profile with a warning on a box
# that has never run `model activate`, so a first deploy still works.
MODEL_ENV_LOADED=0
load_model_env() {
    [ "$MODEL_ENV_LOADED" = "1" ] && return 0
    need_file "$MODEL_ENV_SH"
    # shellcheck disable=SC1090
    source "$MODEL_ENV_SH"
    if [ -f "$ACTIVE_MODEL_ENV" ]; then
        munin_load_model_env "$ACTIVE_MODEL_ENV" || exit 1
    else
        echo "[model] no $ACTIVE_MODEL_ENV yet; assuming the $DEFAULT_MODEL_SLUG profile."
        echo "        Make it explicit with: sudo ./deploy.sh model activate $DEFAULT_MODEL_SLUG"
        munin_load_model_env "$MODEL_PROFILES_SRC/$DEFAULT_MODEL_SLUG.env" || exit 1
    fi
    MODEL_ENV_LOADED=1
}

# Blocks a mode that STARTS containers. Installing files is safe and must not
# be blocked -- `deploy.sh compose` is step 1 of the migration itself, so
# refusing it here would deadlock: the file that pins the name could never be
# installed. (It did, on 2026-08-18.)
check_compose_project() {
    local running
    running=$(running_compose_project)

    [ -z "$running" ] && return 0
    [ "$running" = "$COMPOSE_PROJECT_EXPECTED" ] && return 0

    echo ""
    echo "[ERROR] Compose project mismatch."
    echo "        Running containers belong to project '$running', but"
    echo "        docker-compose.yml pins project '$COMPOSE_PROJECT_EXPECTED'."
    echo "        Starting containers now would fail on name conflicts."
    print_compose_migration "$running"
    return 1
}

# Advisory version for `compose`, which only writes files.
warn_compose_project() {
    local running
    running=$(running_compose_project)

    [ -z "$running" ] && return 0
    [ "$running" = "$COMPOSE_PROJECT_EXPECTED" ] && return 0

    echo ""
    echo "[NOTE] The running stack is project '$running'; this file pins"
    echo "       '$COMPOSE_PROJECT_EXPECTED'. Installing it is safe and changes nothing"
    echo "       until you recreate the containers, but until you do, a plain"
    echo "       'docker compose up' here will try to create a SECOND stack and"
    echo "       fail on container-name conflicts."
    print_compose_migration "$running"
    return 0
}

deploy_compose() {
    echo "[compose] Installing docker-compose.yml..."
    warn_compose_project
    need_file "$REPO_DIR/docker/docker-compose.yml"
    run "install -d -m 0755 $MUNIN_DOCKER"
    run "install -m 0644 $REPO_DIR/docker/docker-compose.yml $MUNIN_DOCKER/docker-compose.yml"
    has_corpus || run "install -m 0644 $REPO_DIR/docker/no-corpus.yml $MUNIN_DOCKER/no-corpus.yml"

    # GROBID config override - sets consolidation.crossref.mailto so
    # the internal Crossref client uses the polite pool.
    need_file "$REPO_DIR/docker/grobid/grobid.yaml"
    run "install -d -m 0755 $MUNIN_DOCKER/grobid"
    run "install -m 0644 $REPO_DIR/docker/grobid/grobid.yaml $MUNIN_DOCKER/grobid/grobid.yaml"

    # Symlink cluster.env into the compose dir as .env so
    # `docker compose ...` from $MUNIN_DOCKER picks up all the
    # ${VAR} interpolations the compose file expects. Without this
    # every `${VAR:-default}` evaluates to its default - recently
    # caused CONTRIBUTORS_SYNC_TOKEN to be empty on the cluster
    # (P1 #11 deploy 2026-05-29). Idempotent: -f forces replacement
    # only if the symlink target changed or it isn't a symlink yet.
    if [ -f "$HUGIN_ENV" ]; then
        run "ln -snf $HUGIN_ENV $MUNIN_DOCKER/.env"
    else
        echo "  [warn] $HUGIN_ENV not found; skipping .env symlink - compose will use defaults"
    fi

    echo "[OK] compose - restart with: docker compose --profile rag up -d --force-recreate grobid"
}

# ------------------------------------------------------------------------------
# personas: sync persona JSON + logos (mounted read-only into retrieval)
# ------------------------------------------------------------------------------
deploy_personas() {
    echo "[personas] Syncing persona definitions..."
    need_file "$SHARED_DIR/personas"
    run "install -d -m 0755 $MUNIN_PERSONAS $MUNIN_PERSONAS/logos"
    run "install -m 0644 $SHARED_DIR/personas/*.json $MUNIN_PERSONAS/"
    if compgen -G "$SHARED_DIR/personas/logos/*" > /dev/null; then
        run "install -m 0644 $SHARED_DIR/personas/logos/* $MUNIN_PERSONAS/logos/"
    fi
    echo "[OK] personas"
}

# ------------------------------------------------------------------------------
# model history: $MUNIN_CONFIG/model-history.jsonl, one line per backbone
# activation ({"at", "slug", "display", "model_id", "revision", "vllm", ...}).
# Retrieval reads it (/app/config) to say which model served a date range, for
# /api/system and the publication-usage summary. merge_model_history adds the
# committed seed lines (config/model-history.jsonl) the installed file lacks;
# record_model_activation appends one line per `model activate`. Append-only:
# an entry ends where the next one starts.
# ------------------------------------------------------------------------------
MODEL_HISTORY_SRC=$REPO_DIR/config/model-history.jsonl
MODEL_HISTORY_DST=$MUNIN_CONFIG/model-history.jsonl

merge_model_history() {
    [ -f "$MODEL_HISTORY_SRC" ] || return 0
    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] merge $MODEL_HISTORY_SRC into $MODEL_HISTORY_DST"; return 0
    fi
    python3 - "$MODEL_HISTORY_SRC" "$MODEL_HISTORY_DST" <<'PY'
import json, os, sys
src, dst = sys.argv[1], sys.argv[2]
def rows(p):
    if not os.path.exists(p):
        return []
    return [json.loads(l) for l in open(p) if l.strip()]
have = {(r.get("slug"), r.get("at")) for r in rows(dst)}
new = [r for r in rows(src) if (r.get("slug"), r.get("at")) not in have]
merged = sorted(rows(dst) + new, key=lambda r: r.get("at") or "")
tmp = dst + ".tmp"
with open(tmp, "w") as f:
    for r in merged:
        f.write(json.dumps(r) + "\n")
os.chmod(tmp, 0o644)
os.replace(tmp, dst)
print(f"[model-history] {len(new)} seed line(s) added, {len(merged)} total")
PY
}

record_model_activation() {
    # $1 = ISO activation time; reads the loaded profile's variables.
    local at=$1 vllm_version
    vllm_version=$("$VLLM_VENV/bin/python" -c 'import vllm; print(vllm.__version__)' 2>/dev/null || echo "")
    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] append $MODEL_SLUG@$at to $MODEL_HISTORY_DST"; return 0
    fi
    merge_model_history
    AT="$at" VLLM_VERSION="$vllm_version" python3 - "$MODEL_HISTORY_DST" <<'PY'
import json, os, sys
row = {"at": os.environ["AT"], "slug": os.environ["MODEL_SLUG"],
       "display": os.environ.get("MODEL_DISPLAY") or os.environ["MODEL_NAME"],
       "model_id": os.environ["MODEL_ID"], "revision": os.environ.get("MODEL_REVISION") or None,
       "vllm": os.environ.get("VLLM_VERSION") or None, "approximate": False,
       "note": "deploy.sh model activate"}
with open(sys.argv[1], "a") as f:
    f.write(json.dumps(row) + "\n")
os.chmod(sys.argv[1], 0o644)
print(f"[model-history] recorded {row['slug']} at {row['at']}")
PY
}

# ------------------------------------------------------------------------------
# agents: copy faq.yml + munin.env.template into the mounted config dir.
# The target keeps its historical name; the agents.yml registry it used to
# install was retired with the invoke_agent tool.
# ------------------------------------------------------------------------------
deploy_agents() {
    echo "[agents] Installing FAQ + env template..."
    run "install -d -m 0755 $MUNIN_CONFIG"

    if [ -f "$REPO_DIR/config/munin.env.template" ]; then
        run "install -m 0644 $REPO_DIR/config/munin.env.template $MUNIN_CONFIG/munin.env.template"
    fi

    # §4: the faq tool reads /app/config/faq.yml inside the retrieval
    # container (mounted from $MUNIN_CONFIG), so `./deploy.sh agents`
    # picks up admin-curated how-to answers in one step.
    if [ -f "$REPO_DIR/config/faq.yml" ]; then
        run "install -m 0644 $REPO_DIR/config/faq.yml $MUNIN_CONFIG/faq.yml"
    fi

    # Skills store (retrieval skills.py, read only with MUNIN_SKILLS=on):
    # /app/config/skills/<name>/SKILL.md. --delete retires removed skills.
    if [ -d "$REPO_DIR/config/skills" ]; then
        run "install -d -m 0755 $MUNIN_CONFIG/skills"
        run "rsync -a --delete --chmod=D0755,F0644 $REPO_DIR/config/skills/ $MUNIN_CONFIG/skills/"
    fi

    # Which backbone served when (retrieval /api/system, publication usage).
    merge_model_history

    # §28 / P1 #11: contributor allowlist. Bootstrap copy goes into
    # /opt/munin/data/contributors.yml (= /data inside the retrieval
    # container) only when it doesn't already exist. After the first
    # successful pull from auth.<MUNIN_DOMAIN>/admin/contributors.yaml,
    # retrieval keeps the file fresh on a 5-minute timer; this
    # bootstrap is just so ingest works before the first sync lands.
    if [ -f "$SHARED_DIR/config/contributors.yml" ] && [ ! -f "$MUNIN_DATA/contributors.yml" ]; then
        run "install -m 0644 $SHARED_DIR/config/contributors.yml $MUNIN_DATA/contributors.yml"
    fi

    # Note: we do NOT touch $MUNIN_CONFIG/munin.env if it already exists.
    # Docker compose sources /opt/hugin/config/cluster.env via the .env symlink.
    # munin.env.template is kept in-tree as documentation / override reference.

    echo "[OK] agents"
}

# ------------------------------------------------------------------------------
# models: make sure the embedding models retrieval mounts actually exist
# ------------------------------------------------------------------------------
# The retrieval container mounts three model dirs read-only. If bge-large is
# missing, database.get_paper_encoder() silently falls back to pulling
# BAAI/bge-large-en-v1.5 from HuggingFace into the container's ephemeral
# layer: 1.3 GB re-downloaded on every rebuild, and a hard failure on a host
# with no outbound network. Staging it here makes the live encoder a
# deployed artifact like everything else.
#
# specter + bge-base are checked but never downloaded: specter is the
# rollback encoder and bge-base serves user docs, both provisioned during
# initial cluster setup (docs/install/reference-deployment.md).
hf_cli() {
    # The HF CLI was renamed huggingface-cli -> hf. Both spellings exist in
    # the wild depending on when the venv was built; prefer the new one.
    if [ -x "$DEFAULT_VLLM_VENV/bin/hf" ]; then
        echo "$DEFAULT_VLLM_VENV/bin/hf"
    elif [ -x "$DEFAULT_VLLM_VENV/bin/huggingface-cli" ]; then
        echo "$DEFAULT_VLLM_VENV/bin/huggingface-cli"
    fi
}

deploy_models() {
    echo "[models] Checking embedding models under $MODELS_DIR..."
    run "install -d -m 0755 $MODELS_DIR"

    for d in "$SPECTER_DIR:specter (rollback paper encoder)" \
             "$BGE_BASE_DIR:bge-base (user documents)"; do
        local path=${d%%:*}
        local what=${d#*:}
        if [ -d "$path" ]; then
            echo "  [OK] $what present"
        else
            echo "  [warn] $what MISSING at $path"
            echo "         retrieval falls back to a HuggingFace pull at runtime;"
            echo "         see docs/install/reference-deployment.md for the intended provisioning."
        fi
    done

    # The encoder of the newer document index is never fetched at run time.
    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] would stage the document encoder into $MODELS_DIR"
    elif ! "$REPO_DIR/scripts/stage_doc_model.py" "$MODELS_DIR"; then
        echo "  [warn] the document encoder is not staged. Needed only for DOC_ENCODER or"
        echo "         DOC_ENCODER_SECOND=granite-107m, see docs/ops/DOCUMENT-INDEX.md"
    fi

    if [ -f "$BGE_LARGE_DIR/config.json" ]; then
        echo "  [OK] bge-large (live paper encoder) present"
        echo "[OK] models"
        return 0
    fi

    echo "  bge-large not found at $BGE_LARGE_DIR"
    echo "  Model: $BGE_LARGE_HF_ID (~1.3 GB)"
    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] would download $BGE_LARGE_HF_ID → $BGE_LARGE_DIR"
        return 0
    fi

    local cli
    cli=$(hf_cli)
    if [ -z "$cli" ]; then
        echo "[WARN] no HuggingFace CLI in $DEFAULT_VLLM_VENV - download manually:"
        echo "       $DEFAULT_VLLM_VENV/bin/hf download $BGE_LARGE_HF_ID \\"
        echo "           --local-dir $BGE_LARGE_DIR"
        echo "       Until then the paper encoder is fetched from HF on every"
        echo "       container start."
        return 0
    fi

    run "install -d -m 0755 $BGE_LARGE_DIR"
    if "$cli" download "$BGE_LARGE_HF_ID" --local-dir "$BGE_LARGE_DIR"; then
        echo "[OK] models - bge-large staged to $BGE_LARGE_DIR"
    else
        echo "[WARN] bge-large download failed; retrieval will fetch it from HF"
        echo "       at runtime. Retry: sudo $REPO_DIR/deploy.sh models"
    fi
}

# ------------------------------------------------------------------------------
# vllm: copy SLURM job + cron wrapper into /opt/cluster/scripts/llm/
# ------------------------------------------------------------------------------
deploy_vllm() {
    echo "[vllm] Installing vLLM scripts..."
    need_file "$REPO_DIR/scripts/vllm/start-vllm-service.sh"
    need_file "$REPO_DIR/scripts/vllm/start-vllm-service-tp2.sh"
    need_file "$REPO_DIR/scripts/vllm/schedule-vllm.sh"
    need_file "$REPO_DIR/scripts/vllm/check-context-window.sh"
    need_file "$REPO_DIR/scripts/vllm/check-vllm-health.sh"
    need_file "$REPO_DIR/config/munin-vllm-health.service"
    need_file "$REPO_DIR/config/munin-vllm-health.timer"
    run "install -d -m 0755 $CLUSTER_SCRIPTS"
    run "install -m 0755 $REPO_DIR/scripts/vllm/start-vllm-service.sh $CLUSTER_SCRIPTS/start-vllm-service.sh"
    run "install -m 0755 $REPO_DIR/scripts/vllm/start-vllm-service-tp2.sh $CLUSTER_SCRIPTS/start-vllm-service-tp2.sh"
    run "install -m 0755 $REPO_DIR/scripts/vllm/schedule-vllm.sh $CLUSTER_SCRIPTS/schedule-vllm.sh"
    run "install -m 0755 $REPO_DIR/scripts/vllm/check-context-window.sh $CLUSTER_SCRIPTS/check-context-window.sh"
    run "install -m 0755 $REPO_DIR/scripts/vllm/check-vllm-health.sh $CLUSTER_SCRIPTS/check-vllm-health.sh"
    run "install -m 0755 $REPO_DIR/scripts/vllm/model-env.sh $CLUSTER_SCRIPTS/model-env.sh"
    run "install -m 0755 $REPO_DIR/scripts/vllm/start-vllm-instance.sh $CLUSTER_SCRIPTS/start-vllm-instance.sh"
    run "install -m 0755 $REPO_DIR/scripts/vllm/backbone_gates.py $CLUSTER_SCRIPTS/backbone_gates.py"
    run "ln -sf $CLUSTER_SCRIPTS/schedule-vllm.sh /usr/local/bin/vllm-service"
    # service-hours.env (24/7 or the nightly window) for /api/system, from the
    # current cron state; schedule-vllm.sh keeps it current after this.
    run "install -d -m 0755 $MUNIN_CONFIG"
    run "MUNIN_SERVICE_HOURS_FILE=$MUNIN_CONFIG/service-hours.env $CLUSTER_SCRIPTS/schedule-vllm.sh service-hours > /dev/null"
    echo "[OK] service hours -> $MUNIN_CONFIG/service-hours.env (rewritten by every vllm-service start/stop/24x7 change)"
    # Model profiles. The SLURM scripts source the ACTIVE one at job start.
    run "install -d -m 0755 $MODEL_PROFILES_DST"
    local _prof
    for _prof in "$MODEL_PROFILES_SRC"/*.env; do
        source "$MODEL_ENV_SH"
        munin_validate_model_env "$_prof" || { echo "[ERROR] bad profile $_prof"; exit 1; }
        run "install -m 0644 $_prof $MODEL_PROFILES_DST/$(basename "$_prof")"
    done
    run "install -m 0644 $MODEL_PROFILES_SRC/README.md $MODEL_PROFILES_DST/README.md"
    echo "[OK] model profiles -> $MODEL_PROFILES_DST ($(ls "$MODEL_PROFILES_SRC"/*.env | wc -l))"
    if [ ! -f "$ACTIVE_MODEL_ENV" ]; then
        echo "[NOTE] no active profile yet: the SLURM scripts will refuse to start until"
        echo "       sudo ./deploy.sh model activate $DEFAULT_MODEL_SLUG   (the reference deployment)"
    fi
    echo "[OK] vllm - scripts installed. Takes effect on the NEXT vLLM start."
    echo "     Profiles (the choice PERSISTS, so the nightly 6am start restores it):"
    echo "       single : 1 GPU,  profile window and seqs   sudo vllm-service start single"
    echo "       tp2    : 2 GPUs, profile *_TP2 window/seqs sudo vllm-service start tp2"
    echo "     Cut over with: sudo vllm-service stop && sudo vllm-service start"
    echo "     Do NOT sbatch the tp2 script directly: that leaves the profile"
    echo "     unset, so the 6am cron silently brings back the single-GPU one."
    echo "     Large-window variant (128k, drop --max-num-seqs to 4):"
    echo "       MAX_MODEL_LEN=131072 MAX_NUM_SEQS=4 sudo -E sbatch \\"
    echo "         $CLUSTER_SCRIPTS/start-vllm-service-tp2.sh"

    # Health check. A systemd TIMER rather than a /etc/cron.d entry because the
    # cron file is written by Hugin setup/07-scheduling-setup.sh, which
    # runs once per node and would never reach an already-provisioned cluster.
    echo "[vllm] Installing the health-check timer..."
    run "install -m 0644 $REPO_DIR/config/munin-vllm-health.service \
        $SYSTEMD_DIR/munin-vllm-health.service"
    run "install -m 0644 $REPO_DIR/config/munin-vllm-health.timer \
        $SYSTEMD_DIR/munin-vllm-health.timer"
    run "systemctl daemon-reload"
    run "systemctl enable --now munin-vllm-health.timer"
    echo "[OK] vllm-health - hourly at :15, skips the 02:00-06:00 downtime window."
    echo "     Alerts go to /var/log/cluster-admin/vllm-health.log and wall."
    echo "     For off-machine alerts set MUNIN_ALERT_WEBHOOK in"
    echo "     /opt/hugin/config/cluster.env (unset = log + wall only)."
    echo "     Pause it during planned maintenance:"
    echo "       touch /opt/munin/logs/vllm-health.hold"
    echo "     Dry run: sudo $CLUSTER_SCRIPTS/check-vllm-health.sh --dry-run"
}

# ------------------------------------------------------------------------------
# maintenance: install the maintenance-mode toggle into /opt/cluster/scripts/
# ------------------------------------------------------------------------------
MAINTENANCE_SCRIPTS=/opt/cluster/scripts/maintenance

deploy_maintenance() {
    echo "[maintenance] Installing maintenance-mode toggle..."
    need_file "$REPO_DIR/scripts/maintenance/maintenance.sh"
    run "install -d -m 0755 $MAINTENANCE_SCRIPTS"
    run "install -m 0755 $REPO_DIR/scripts/maintenance/maintenance.sh \
        $MAINTENANCE_SCRIPTS/maintenance.sh"
    run "ln -sf $MAINTENANCE_SCRIPTS/maintenance.sh /usr/local/bin/munin-maintenance"
    echo "[OK] maintenance - toggle with:"
    echo "     sudo munin-maintenance on [\"message\"] | off | status"
}

# ------------------------------------------------------------------------------
# knowledge: install the §15 embedding-map script + nightly timer
# ------------------------------------------------------------------------------
KNOWLEDGE_VENV=/opt/munin/services/knowledge/venv
PIPELINE_DIR=/opt/cluster/scripts/pipeline

# ------------------------------------------------------------------------------
# pipeline: sync paper_pipeline.py → /opt/cluster/scripts/pipeline/
# (mounted read-only into the retrieval container for /api/admin/ingest)
# ------------------------------------------------------------------------------
PIPELINE_VENV=/opt/munin/services/pipeline/venv

# Whether cluster.env keeps the corpus pack (MUNIN_PACKS, retrieval/packs.py). Not set: yes.
has_corpus() {
    grep -qs '^MUNIN_PACKS=' "$HUGIN_ENV" || return 0
    case ",$(clusterenv_get MUNIN_PACKS | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')," in
        *,corpus,*) return 0 ;;
    esac
    return 1
}

deploy_pipeline() {
    if ! has_corpus; then
        echo "[pipeline] MUNIN_PACKS in $HUGIN_ENV has no corpus: nothing to install."
        return 0
    fi
    echo "[pipeline] Syncing paper_pipeline.py + paper_cleanup.py..."
    need_file "$REPO_DIR/scripts/pipeline/paper_pipeline.py"
    need_file "$REPO_DIR/scripts/pipeline/paper_cleanup.py"
    need_file "$REPO_DIR/scripts/pipeline/requirements.txt"
    need_file "$REPO_DIR/config/munin-paper-pipeline.service"
    need_file "$REPO_DIR/config/munin-paper-reattribute.service"
    need_file "$REPO_DIR/config/munin-paper-reattribute.timer"
    need_file "$REPO_DIR/config/munin-paper-detect.service"

    run "install -d -m 0755 $PIPELINE_DIR"
    # Daily-schedule wrapper. The cluster drives these jobs with systemd
    # timers and does not need it, but it lives one level up at the scripts
    # root so the containerised equivalents (compose `pipeline` profile, which
    # mounts that root) work on any host without a second sync path.
    need_file "$REPO_DIR/scripts/run-daily.sh"
    run "install -m 0755 $REPO_DIR/scripts/run-daily.sh \
        $(dirname $PIPELINE_DIR)/run-daily.sh"
    run "install -m 0755 $REPO_DIR/scripts/pipeline/paper_pipeline.py \
        $PIPELINE_DIR/paper_pipeline.py"
    run "install -m 0755 $REPO_DIR/scripts/pipeline/paper_cleanup.py \
        $PIPELINE_DIR/paper_cleanup.py"
    # Phase C migration script: one-shot tool that moves entries from
    # legacy quarantine dirs (skipped/, pdf/skipped/, pdf/failed/)
    # into the new pdf/quarantine/ layout. Idempotent; defaults to
    # --dry-run. Run once after deploying Phase B; safe to leave on
    # disk afterwards (re-runs are no-ops).
    run "install -m 0755 $REPO_DIR/scripts/pipeline/migrate_quarantine_layout.py \
        $PIPELINE_DIR/migrate_quarantine_layout.py"
    # Author-name hygiene (Phase C, 2026-08). author_names.py is imported by
    # paper_pipeline.py at startup, so it MUST land alongside it or ingest
    # breaks. audit_authors.py is the read-only corpus report.
    need_file "$REPO_DIR/scripts/pipeline/author_names.py"
    need_file "$REPO_DIR/scripts/pipeline/audit_authors.py"
    need_file "$REPO_DIR/scripts/pipeline/repair_authors.py"
    run "install -m 0644 $REPO_DIR/scripts/pipeline/author_names.py \
        $PIPELINE_DIR/author_names.py"
    # doi_filename.py: imported by paper_pipeline.py (verified decode of
    # ambiguous doi_*.pdf names) and by audit_doi_filenames.py.
    need_file "$REPO_DIR/scripts/pipeline/doi_filename.py"
    run "install -m 0644 $REPO_DIR/scripts/pipeline/doi_filename.py \
        $PIPELINE_DIR/doi_filename.py"
    run "install -m 0755 $REPO_DIR/scripts/pipeline/audit_authors.py \
        $PIPELINE_DIR/audit_authors.py"
    # repair_authors.py is the one-way backfill (Qdrant payload writes).
    # Deployed but never run by any timer or service: it is operator-invoked,
    # dry-run by default, and needs --apply.
    run "install -m 0755 $REPO_DIR/scripts/pipeline/repair_authors.py \
        $PIPELINE_DIR/repair_authors.py"
    # DOI filename mangling (2026-10): the read-only audit and the dry-run-
    # by-default repair (Qdrant + chunks + Neo4j re-key). Report and plan in
    # docs/corpus-quality/DOI-FILENAME-AUDIT-2026-10-02.md.
    need_file "$REPO_DIR/scripts/pipeline/audit_doi_filenames.py"
    need_file "$REPO_DIR/scripts/pipeline/repair_doi_filenames.py"
    run "install -m 0755 $REPO_DIR/scripts/pipeline/audit_doi_filenames.py \
        $PIPELINE_DIR/audit_doi_filenames.py"
    run "install -m 0755 $REPO_DIR/scripts/pipeline/repair_doi_filenames.py \
        $PIPELINE_DIR/repair_doi_filenames.py"
    # repair_author_graph.py reconciles the Neo4j author graph with the
    # (already repaired) Qdrant payloads. Same rules: operator-invoked,
    # dry-run by default, and --apply refuses to run without --backup.
    need_file "$REPO_DIR/scripts/pipeline/repair_author_graph.py"
    run "install -m 0755 $REPO_DIR/scripts/pipeline/repair_author_graph.py \
        $PIPELINE_DIR/repair_author_graph.py"
    # seed_processed_markers.py and reattribute_unknown.py were
    # retired in the 2026-05-13 pipeline consolidation (see
    # docs/PIPELINE-CONSOLIDATION-PLAN.md). The first was a one-shot
    # backfill whose problem is long solved; the second is now the
    # `reattribute` subcommand of paper_cleanup.py.
    run "install -m 0644 $REPO_DIR/scripts/pipeline/requirements.txt \
        $PIPELINE_DIR/requirements.txt"

    # PDF drop + inbox + quarantine directories. The watcher daemon
    # scans /opt/munin/data/papers/pdf/*.pdf; /api/admin/ingest writes
    # to pdf/inbox/ and the pipeline's _dispose_post_pipeline moves
    # PDFs to pdf/doi_{hash}.pdf (live) or pdf/quarantine/ (failed).
    # Phase B+C of the 2026-05-13 consolidation merged the legacy
    # skipped/+failed/ trees into one quarantine/ - fresh deploys no
    # longer create the legacy dirs. Existing clusters keep them
    # until the operator rmdirs them post-migration.
    run "install -d -m 0755 $MUNIN_DATA/papers/pdf/inbox"
    run "install -d -m 0755 $MUNIN_DATA/papers/pdf/quarantine"
    run "install -d -m 0755 $MUNIN_DATA/papers/processed"
    run "install -d -m 0755 $(dirname $PIPELINE_VENV)"

    # Dedicated venv for the host-side watcher + cleanup daemons.
    # Debian 12+ enforces PEP 668 so system pip is off-limits;
    # mirrors the knowledge + vLLM patterns.
    if [ "$DRY_RUN" = "0" ]; then
        if [ ! -x "$PIPELINE_VENV/bin/python3" ]; then
            echo "[pipeline] Creating venv at $PIPELINE_VENV..."
            python3 -m venv "$PIPELINE_VENV"
        fi
        if "$PIPELINE_VENV/bin/python3" -m pip install --quiet --upgrade \
                -r "$REPO_DIR/scripts/pipeline/requirements.txt" \
                -c "$REPO_DIR/scripts/pipeline/constraints.txt"; then
            echo "[OK] pipeline - deps installed into $PIPELINE_VENV"
        else
            echo "[WARN] pipeline - pip install into venv failed; install manually:"
            echo "       $PIPELINE_VENV/bin/pip install -r $PIPELINE_DIR/requirements.txt"
        fi
    else
        echo "  [dry-run] would create venv at $PIPELINE_VENV and install requirements"
    fi

    # Systemd units. Three always-on services + one nightly timer:
    #   munin-paper-pipeline.service     (Type=simple) watcher loop
    #   munin-paper-detect.service       (Type=simple) continuous sweep
    #   munin-paper-reattribute.timer    (04:30 daily) attribution backfill
    # munin-paper-cleanup.{service,timer} were retired in Phase F
    # (2026-05-13): the always-on detect daemon now does what the
    # nightly cleanup batch used to do, in continuous trickle mode.
    run "install -m 0644 $REPO_DIR/config/munin-paper-pipeline.service \
        $SYSTEMD_DIR/munin-paper-pipeline.service"
    run "install -m 0644 $REPO_DIR/config/munin-paper-detect.service \
        $SYSTEMD_DIR/munin-paper-detect.service"
    run "install -m 0644 $REPO_DIR/config/munin-paper-reattribute.service \
        $SYSTEMD_DIR/munin-paper-reattribute.service"
    run "install -m 0644 $REPO_DIR/config/munin-paper-reattribute.timer \
        $SYSTEMD_DIR/munin-paper-reattribute.timer"
    run "systemctl daemon-reload"

    # Phase F migration: stop + disable the legacy nightly cleanup
    # timer. Best-effort (ignores failure if it's already gone or
    # was never installed).
    run "systemctl disable --now munin-paper-cleanup.timer 2>/dev/null || true"
    # Drop the leftover unit files so list-units stays tidy.
    run "rm -f $SYSTEMD_DIR/munin-paper-cleanup.service $SYSTEMD_DIR/munin-paper-cleanup.timer"
    run "systemctl daemon-reload"

    # Start everything. --now starts immediately; services run
    # continuously, the timer fires at its OnCalendar.
    run "systemctl enable munin-paper-pipeline.service"
    run "systemctl restart munin-paper-pipeline.service"
    # restart, not enable --now: the sweep is a long-running loop that only
    # reads paper_cleanup.py at start, so --now on a running unit kept the
    # old code in memory after every pipeline deploy.
    run "systemctl enable munin-paper-detect.service"
    run "systemctl restart munin-paper-detect.service"
    run "systemctl enable --now munin-paper-reattribute.timer"

    echo "[OK] pipeline - watcher + detect daemons running, reattribute timer armed"
    echo "      Logs:    journalctl -fu munin-paper-pipeline.service"
    echo "               journalctl -fu munin-paper-detect.service"
    echo "               journalctl -u munin-paper-reattribute.service --since today"
    echo "      Timers:  systemctl list-timers 'munin-paper-*'"
    echo "      Tunables (in /etc/systemd/system/munin-paper-detect.service):"
    echo "               DETECT_KINDS, DETECT_PER_CYCLE_LIMIT, DETECT_CYCLE_PACE_SECS"
}

deploy_knowledge() {
    echo "[knowledge] Installing build_embedding_map.py + timer..."
    need_file "$REPO_DIR/scripts/knowledge/build_embedding_map.py"
    need_file "$REPO_DIR/scripts/knowledge/requirements.txt"
    need_file "$REPO_DIR/config/munin-embedding-map.service"
    need_file "$REPO_DIR/config/munin-embedding-map.timer"

    run "install -d -m 0755 $CLUSTER_SCRIPTS/../knowledge"
    run "install -m 0755 $REPO_DIR/scripts/knowledge/build_embedding_map.py \
        /opt/cluster/scripts/knowledge/build_embedding_map.py"
    run "install -m 0644 $REPO_DIR/scripts/knowledge/requirements.txt \
        /opt/cluster/scripts/knowledge/requirements.txt"
    run "install -d -m 0755 $MUNIN_ROOT/knowledge"
    run "install -d -m 0755 $(dirname $KNOWLEDGE_VENV)"

    # Dedicated venv - Debian 12+ enforces PEP 668, so system pip is off-limits.
    # Mirrors the vLLM venv pattern. Idempotent: venv is created once, then
    # requirements are re-synced on every deploy.
    if [ "$DRY_RUN" = "0" ]; then
        if [ ! -x "$KNOWLEDGE_VENV/bin/python3" ]; then
            echo "[knowledge] Creating venv at $KNOWLEDGE_VENV..."
            python3 -m venv "$KNOWLEDGE_VENV"
        fi
        if "$KNOWLEDGE_VENV/bin/python3" -m pip install --quiet --upgrade \
                -r "$REPO_DIR/scripts/knowledge/requirements.txt" \
                -c "$REPO_DIR/scripts/knowledge/constraints.txt"; then
            echo "[OK] knowledge - deps installed into $KNOWLEDGE_VENV"
        else
            echo "[WARN] knowledge - pip install into venv failed; install manually:"
            echo "       $KNOWLEDGE_VENV/bin/pip install -r /opt/cluster/scripts/knowledge/requirements.txt"
        fi
    else
        echo "  [dry-run] would create venv at $KNOWLEDGE_VENV and install requirements"
    fi

    run "install -m 0644 $REPO_DIR/config/munin-embedding-map.service \
        $SYSTEMD_DIR/munin-embedding-map.service"
    run "install -m 0644 $REPO_DIR/config/munin-embedding-map.timer \
        $SYSTEMD_DIR/munin-embedding-map.timer"
    run "systemctl daemon-reload"

    run "systemctl enable munin-embedding-map.timer"
    run "systemctl restart munin-embedding-map.timer"
    echo "[OK] knowledge - nightly timer enabled (01:30 local, see munin-embedding-map.timer)"
    echo "      First run manually with:  systemctl start munin-embedding-map.service"
    echo "      Watch progress with:       journalctl -fu munin-embedding-map.service"
}

# ------------------------------------------------------------------------------
# nightly-tests: the live tier of backend/retrieval/tests, nightly at 02:30
# ------------------------------------------------------------------------------
# Not part of `all`: the runner tests the DEPLOYED image, which only ships
# tests/run_suite.py + suite.txt from the first `retrieval` deploy after they
# were added. Until then the script exits 2 on a precondition failure.
# review: weekly chat review job + timer (docs/agent-track/REVIEW-LOOP-PLAN.md)
deploy_review() {
    echo "[review] Installing the weekly chat review..."
    need_file "$REPO_DIR/review/munin_review/__main__.py"
    need_file "$REPO_DIR/config/munin-review.service"
    need_file "$REPO_DIR/config/munin-review.timer"
    need_file "$REPO_DIR/config/munin-review-act.service"
    need_file "$REPO_DIR/config/munin-review-act.timer"
    need_file "$REPO_DIR/benchmarks/munin_bench/userfail/run.py"
    run "install -d -m 0755 $MUNIN_ROOT/services/review"
    run "rsync -a --delete --exclude '__pycache__' \
        $REPO_DIR/review/munin_review/ $MUNIN_ROOT/services/review/munin_review/"
    # The decision worker drafts and replays userfail cases with the deployed
    # runner, not a repo checkout (munin_review/act.py bench()).
    run "install -d -m 0755 $MUNIN_ROOT/services/review/bench"
    run "rsync -a --delete --exclude '__pycache__' \
        $REPO_DIR/benchmarks/munin_bench/ $MUNIN_ROOT/services/review/bench/munin_bench/"
    # Fix notes read the deployed source, read-only (munin_review/fixnote.py,
    # REVIEW-LOOP-PLAN.md 10e). Source only: no benchmark data, no built
    # static files, no node_modules. COMMIT names what the notes looked at.
    local top src_dst sha
    top="$(cd "$REPO_DIR/.." && pwd)"
    src_dst=$MUNIN_ROOT/services/review/src
    run "install -d -m 0755 $src_dst"
    for rel in CLAUDE.md backend/CLAUDE.md backend/README.md backend/DESIGN.md backend/retrieval backend/config \
               backend/review backend/scripts backend/llm-failover backend/llm-claude backend/sandbox backend/docker \
               backend/benchmarks/munin_bench frontend/CLAUDE.md frontend/README.md frontend/webui/src \
               frontend/gateway frontend/auth frontend/upload frontend/caddy shared/docs shared/config; do
        [ -e "$top/$rel" ] || continue
        run "rsync -a --delete -R --exclude '__pycache__' --exclude '*.pyc' --exclude '.pytest_cache' \
            --exclude 'node_modules' $top/./$rel $src_dst/"
    done
    sha=$(git -c safe.directory='*' -C "$top" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)
    if [ -n "$(git -c safe.directory='*' -C "$top" status --porcelain -- backend frontend shared 2>/dev/null)" ]; then
        sha="$sha+uncommitted"
    fi
    run "echo $sha > $src_dst/COMMIT"
    # The Claude second judge needs the anthropic SDK; stage 1 needs nothing.
    if [ ! -x "$MUNIN_ROOT/services/review/venv/bin/python" ]; then
        run "/usr/bin/python3 -m venv $MUNIN_ROOT/services/review/venv"
    fi
    run "$MUNIN_ROOT/services/review/venv/bin/pip install -q --upgrade \
        -r $REPO_DIR/review/requirements.txt -c $REPO_DIR/llm-claude/constraints.txt"
    run "install -d -m 0700 $MUNIN_DATA/reviews"
    run "install -m 0644 $REPO_DIR/config/munin-review.service $SYSTEMD_DIR/munin-review.service"
    run "install -m 0644 $REPO_DIR/config/munin-review.timer $SYSTEMD_DIR/munin-review.timer"
    run "install -m 0644 $REPO_DIR/config/munin-review-act.service $SYSTEMD_DIR/munin-review-act.service"
    run "install -m 0644 $REPO_DIR/config/munin-review-act.timer $SYSTEMD_DIR/munin-review-act.timer"
    run "systemctl daemon-reload"
    run "systemctl enable munin-review.timer munin-review-act.timer"
    run "systemctl restart munin-review.timer munin-review-act.timer"
    echo "[OK] review - timer enabled (Mondays 00:15 Europe/Berlin, the ISO week just ended)"
    echo "     Decision worker: every 15 min (test cases and fix notes from the Review tab; replays 19:00-01:30 and weekends)"
    echo "     Fix notes read $MUNIN_ROOT/services/review/src (commit $(cat $MUNIN_ROOT/services/review/src/COMMIT 2>/dev/null))"
    echo "     Worker log: journalctl -u munin-review-act -n 50"
    echo "     Reports: $MUNIN_DATA/reviews/<YYYY-Www>/report.md (0700; packets hold chat text)"
    echo "     E-mail: set REVIEW_MAIL_TO (+ SMTP_* or REVIEW_SMTP_*) in $HUGIN_ENV"
    echo "     Run now: sudo systemctl start munin-review.service"
    echo "     One week, no mail: cd $MUNIN_ROOT/services/review && sudo venv/bin/python -m munin_review --week 2026-W50 --no-mail"
    echo "     Second judge: set REVIEW_ANTHROPIC_API_KEY in $HUGIN_ENV (unset = Qwen4 only)"
}

# jobs: the Munin jobs broker (docs/MUNIN-JOBS-PLAN.md, MUNIN-JOBS-INTERFACES.md)
# A host service, not a container: it needs sudo for the pool accounts. The
# socket directory is persistent (not a RuntimeDirectory) because retrieval
# bind-mounts it; a directory recreated under a mount would go stale.
#
# The cluster side (partition, accounting, pool users, /srv/munin-jobs,
# Apptainer, the helper on sleipnir) is the Hugin repo's: docs/MUNIN-JOBS-RUNBOOK.md
# there is the deploy order this mode is part of.
JOBS_USER=munin-jobs
JOBS_UID=61000                      # same uid/gid on hugin and sleipnir (files cross over NFS)
JOBS_SSH_HOST=10.77.77.2            # sleipnir on the cluster link; matches jobdir_ssh_target in munin-jobs.yml
JOBS_SSH_DIR=$MUNIN_DATA/jobs/ssh
JOBS_SSH_KEY=$JOBS_SSH_DIR/id_munin_jobdir
JOBS_SSH_COMMENT=munin-jobs-broker@hugin

# ssh (default): munin-jobdir runs on sleipnir behind a forced-command key;
# sudo: on this host (single-host admin trial). The broker reads the same
# variable from cluster.env (its unit's EnvironmentFile).
jobs_transport() {
    local t
    t=$(clusterenv_get MUNIN_JOBS_JOBDIR_TRANSPORT | tr -d "\"'")
    echo "${t:-ssh}"
}

# The broker user and group with uid = gid = 61000 (Hugin's reserved range
# 61000-61032; munin-jobdir on sleipnir chowns to munin-jobs there, so the
# numbers must agree). An older deploy made a --system user with another
# uid: renumber it and its files. On hugin this deploy owns the user: a new
# one gets home /nonexistent and nologin (the broker's key and known_hosts
# live in $MUNIN_DATA/jobs/ssh and ssh is given them explicitly, so no home
# is needed), a renumbered one keeps its home, shell and groups. Hugin's
# `deploy.sh munin-jobs-node` on hugin checks only uid and gid; on sleipnir
# it creates and fully checks its own munin-jobs (/nonexistent, nologin).
jobs_user() {
    local cur_uid cur_gid owner
    owner=$(getent passwd "$JOBS_UID" | cut -d: -f1 || true)
    if [ -n "$owner" ] && [ "$owner" != "$JOBS_USER" ]; then
        echo "[ERROR] uid $JOBS_UID belongs to '$owner', not $JOBS_USER; nothing changed"; exit 1
    fi
    owner=$(getent group "$JOBS_UID" | cut -d: -f1 || true)
    if [ -n "$owner" ] && [ "$owner" != "$JOBS_USER" ]; then
        echo "[ERROR] gid $JOBS_UID belongs to group '$owner', not $JOBS_USER; nothing changed"; exit 1
    fi
    if ! id "$JOBS_USER" > /dev/null 2>&1; then
        cur_gid=$(getent group "$JOBS_USER" | cut -d: -f3 || true)
        if [ -z "$cur_gid" ]; then
            run "groupadd -g $JOBS_UID $JOBS_USER"
        elif [ "$cur_gid" != "$JOBS_UID" ]; then
            run "groupmod -g $JOBS_UID $JOBS_USER"
        fi
        run "useradd --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin -u $JOBS_UID -g $JOBS_USER $JOBS_USER"
        return 0
    fi
    cur_uid=$(id -u "$JOBS_USER")
    cur_gid=$(getent group "$JOBS_USER" | cut -d: -f3)
    if [ "$cur_uid" = "$JOBS_UID" ] && [ "$cur_gid" = "$JOBS_UID" ]; then
        return 0
    fi
    echo "[jobs] $JOBS_USER is uid $cur_uid / gid $cur_gid: renumbering to $JOBS_UID/$JOBS_UID (stops the broker)"
    # Whatever fails from here on (set -e), the broker does not stay down:
    # the EXIT trap starts it again; deploy_jobs clears it after its restart.
    JOBS_STOPPED=1
    trap jobs_restart_if_stopped EXIT
    run "systemctl stop munin-jobs.service 2>/dev/null || true"
    [ "$cur_gid" = "$JOBS_UID" ] || run "groupmod -g $JOBS_UID $JOBS_USER"
    run "usermod -u $JOBS_UID -g $JOBS_UID $JOBS_USER"
    local d
    for d in "$MUNIN_DATA/jobs" "$MUNIN_ROOT/run/jobs"; do
        [ -e "$d" ] && run "chown -R --no-dereference $JOBS_USER:$JOBS_USER $d"
    done
    echo "[jobs] renumbered $JOBS_USER to $JOBS_UID (and chowned whichever of $MUNIN_DATA/jobs, $MUNIN_ROOT/run/jobs exist)"
}

# EXIT trap while jobs_user has the broker stopped for a renumbering: a
# deploy that fails after the stop starts it again (as it is: with the new
# uid if usermod got that far), so a broken step never leaves it down.
jobs_restart_if_stopped() {
    local rc=$?
    if [ "${JOBS_STOPPED:-0}" = "1" ] && [ "$rc" -ne 0 ]; then
        JOBS_STOPPED=0
        echo "[WARN] deploy jobs failed (exit $rc) after stopping munin-jobs.service: starting the broker again"
        run "systemctl start munin-jobs.service || true"
    fi
    return "$rc"
}

# The broker's key for munin-jobdir on sleipnir (generated once, never
# replaced) and sleipnir's host key, pinned. The key reaches only the forced
# command /usr/local/sbin/munin-jobs-node and only from 10.77.77.1 (the
# authorized_keys line Hugin's deploy.sh munin-jobs-node writes on sleipnir).
jobs_ssh() {
    run "install -d -m 0700 -o $JOBS_USER -g $JOBS_USER $JOBS_SSH_DIR"
    if [ ! -f "$JOBS_SSH_KEY" ]; then
        echo "[jobs] generating the broker key $JOBS_SSH_KEY"
        run "ssh-keygen -q -t ed25519 -N '' -C $JOBS_SSH_COMMENT -f $JOBS_SSH_KEY"
    fi
    run "chown $JOBS_USER:$JOBS_USER $JOBS_SSH_KEY $JOBS_SSH_KEY.pub"
    run "chmod 0600 $JOBS_SSH_KEY"
    run "chmod 0644 $JOBS_SSH_KEY.pub"

    local kh=$JOBS_SSH_DIR/known_hosts line tmp
    if [ -f "$kh" ] && grep -q "^$JOBS_SSH_HOST " "$kh"; then
        echo "[jobs] sleipnir's host key stays pinned in $kh (delete the file to pin again)"
    else
        # root's known_hosts has sleipnir since cluster-user first connected.
        line=$(jobs_known_host_line)
        if [ -z "$line" ] && [ "$DRY_RUN" = "1" ]; then
            echo "  [dry-run] no host key for sleipnir in /root/.ssh/known_hosts: would ssh-keyscan $JOBS_SSH_HOST and pin it"
            return 0
        elif [ -z "$line" ]; then
            echo "[WARN] no host key for sleipnir in /root/.ssh/known_hosts: asking $JOBS_SSH_HOST itself (ssh-keyscan)"
            line=$(ssh-keyscan -T 10 -t ed25519 "$JOBS_SSH_HOST" 2> /dev/null | grep -v '^#' | head -n1 || true)
            if [ -z "$line" ]; then
                echo "[ERROR] could not get sleipnir's host key from $JOBS_SSH_HOST; nothing pinned"; exit 1
            fi
            if [ -z "$(clusterenv_get JOBS_SSH_HOSTKEY_FP)" ]; then
                echo "[ERROR] a scanned host key is pinned only against JOBS_SSH_HOSTKEY_FP in cluster.env"
                echo "        (sleipnir's ED25519 fingerprint, SHA256:..., from 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub' there):"
                echo "$line" | ssh-keygen -lf - | sed 's/^/        scanned: /'
                exit 1
            fi
        fi
        jobs_check_host_fp "$line"
        if [ "$DRY_RUN" = "1" ]; then
            echo "  [dry-run] would pin '$line' in $kh"
        else
            tmp=$(mktemp)
            echo "$line" > "$tmp"
            install -m 0644 -o root -g root "$tmp" "$kh"
            rm -f "$tmp"
        fi
        echo "[jobs] pinned sleipnir's host key in $kh"
    fi
    if [ -f "$kh" ]; then
        run "chown root:root $kh"
        run "chmod 0644 $kh"
    fi
}

# "10.77.77.2 <type> <key>" from root's known_hosts entry for 10.77.77.2 or
# sleipnir (hashed or not), ed25519 preferred; empty when there is none.
# With JOBS_SSH_HOSTKEY_FP in cluster.env, the key about to be pinned must have
# that fingerprint (SHA256:...); a mismatch stops the deploy before anything is
# pinned. Without it, a key taken from root's known_hosts is pinned as is.
jobs_check_host_fp() {
    local want got
    want=$(clusterenv_get JOBS_SSH_HOSTKEY_FP)
    [ -n "$want" ] || return 0
    got=$(echo "$1" | ssh-keygen -lf - 2> /dev/null | awk '{print $2}')
    if [ "$got" != "$want" ]; then
        echo "[ERROR] sleipnir's host key has fingerprint ${got:-?}, JOBS_SSH_HOSTKEY_FP says $want: nothing pinned"
        exit 1
    fi
    echo "[jobs] sleipnir's host key matches JOBS_SSH_HOSTKEY_FP ($want)"
}

jobs_known_host_line() {
    local f=${JOBS_ROOT_KNOWN_HOSTS:-/root/.ssh/known_hosts} name entries pick
    [ -r "$f" ] || return 0
    for name in "$JOBS_SSH_HOST" sleipnir; do
        entries=$(ssh-keygen -F "$name" -f "$f" 2> /dev/null | grep -v '^[#@]' | awk 'NF >= 3 {print $2, $3}' || true)
        [ -n "$entries" ] || continue
        pick=$(printf '%s\n' "$entries" | grep '^ssh-ed25519 ' | head -n1 || true)
        [ -n "$pick" ] || pick=$(printf '%s\n' "$entries" | head -n1)
        echo "$JOBS_SSH_HOST $pick"
        return 0
    done
}

deploy_jobs() {
    echo "[jobs] Installing the Munin jobs broker..."
    local dst=$MUNIN_ROOT/services/jobs transport jobs_backend dropin=$SYSTEMD_DIR/munin-jobs.service.d
    # JOBS_BACKEND=fake (the preview, below) touches nothing of sleipnir's.
    jobs_backend=$(clusterenv_get JOBS_BACKEND | tr -d "\"'")
    transport=$(jobs_transport)
    case "$transport" in
        ssh|sudo) ;;
        *) echo "[ERROR] MUNIN_JOBS_JOBDIR_TRANSPORT in $HUGIN_ENV must be ssh or sudo, not '$transport'"; exit 1 ;;
    esac
    need_file "$REPO_DIR/jobs/munin_jobs/__main__.py"
    need_file "$REPO_DIR/jobs/requirements.txt"
    need_file "$REPO_DIR/config/munin-jobs.service"
    need_file "$REPO_DIR/config/munin-jobs.yml"
    need_file "$REPO_DIR/scripts/munin-jobdir"
    jobs_user
    run "install -d -m 0755 $dst"
    run "rsync -a --delete --exclude '__pycache__' $REPO_DIR/jobs/munin_jobs/ $dst/munin_jobs/"
    if [ ! -x "$dst/venv/bin/python" ]; then
        run "/usr/bin/python3 -m venv $dst/venv"
    fi
    run "$dst/venv/bin/pip install -q --upgrade -r $REPO_DIR/jobs/requirements.txt"
    run "install -d -m 0750 -o $JOBS_USER -g $JOBS_USER $MUNIN_DATA/jobs"
    run "install -d -m 0755 $MUNIN_ROOT/run"
    run "install -d -m 0750 -o $JOBS_USER -g $JOBS_USER $MUNIN_ROOT/run/jobs"
    run "install -m 0644 $REPO_DIR/config/munin-jobs.yml $MUNIN_CONFIG/munin-jobs.yml"
    # Reference copy: the preflight compares its sha256 with the helper=
    # line munin-jobdir prints on sleipnir, where Hugin's deploy installs it.
    run "install -m 0644 -o root -g root $REPO_DIR/scripts/munin-jobdir $dst/munin-jobdir"
    if [ "$jobs_backend" = "fake" ]; then
        # No broker key, no host key pin, and a munin-jobdir on this host stays.
        echo "[jobs] JOBS_BACKEND=fake: munin-jobdir over $transport is not set up (the preview uses local folders)"
    elif [ "$transport" = "ssh" ]; then
        if [ -e /usr/local/sbin/munin-jobdir ]; then
            echo "[jobs] transport ssh: removing the old /usr/local/sbin/munin-jobdir on this host (it runs on sleipnir now)"
            run "rm -f /usr/local/sbin/munin-jobdir"
        fi
        jobs_ssh
    else
        echo "[jobs] transport sudo: munin-jobdir on this host (single-host trial; not for the cluster)"
        run "install -m 0755 -o root -g root $REPO_DIR/scripts/munin-jobdir /usr/local/sbin/munin-jobdir"
    fi
    run "install -m 0644 $REPO_DIR/config/munin-jobs.service $SYSTEMD_DIR/munin-jobs.service"
    # Preview switch: JOBS_BACKEND=fake in cluster.env runs the broker against
    # FakeSlurm (no user code runs: job.sh calls a stub apptainer, results are
    # made up, mail is only logged) with its job folders under $MUNIN_DATA/jobs,
    # so the Jobs page can be tried before the cluster side exists. Anything
    # else (or unset) removes the drop-in: the real slurm backend.
    if [ "$jobs_backend" = "fake" ]; then
        echo "[jobs] JOBS_BACKEND=fake: preview mode (FakeSlurm, local folders, nothing real runs)"
        run "install -d -m 0750 -o $JOBS_USER -g $JOBS_USER $MUNIN_DATA/jobs/files"
        run "install -d -m 0755 $dropin"
        if [ "$DRY_RUN" = "1" ]; then
            echo "  [dry-run] would write $dropin/backend.conf (fake backend, root $MUNIN_DATA/jobs/files)"
        else
            printf '%s\n' "# Written by deploy.sh jobs because JOBS_BACKEND=fake in cluster.env." \
                "[Service]" \
                "Environment=\"MUNIN_JOBS_BACKEND=fake\"" \
                "Environment=\"MUNIN_JOBS_ROOT=$MUNIN_DATA/jobs/files\"" \
                "Environment=\"MUNIN_JOBS_SACCT=0\"" > "$dropin/backend.conf"
        fi
    elif [ -f "$dropin/backend.conf" ]; then
        echo "[jobs] JOBS_BACKEND is not fake: removing the preview drop-in (real slurm backend)"
        run "rm -f $dropin/backend.conf"
    fi
    run "systemctl daemon-reload"
    run "systemctl enable munin-jobs.service"
    run "systemctl restart munin-jobs.service"
    JOBS_STOPPED=0
    trap - EXIT
    if [ "$jobs_backend" = "fake" ]; then
        echo "[OK] jobs - broker on $MUNIN_ROOT/run/jobs/broker.sock (backend: fake preview, local folders; remove JOBS_BACKEND=fake from cluster.env for the real backend)"
    else
        echo "[OK] jobs - broker on $MUNIN_ROOT/run/jobs/broker.sock (backend: slurm, munin-jobdir over $transport)"
    fi
    if [ "$jobs_backend" != "fake" ] && [ "$transport" = "ssh" ] && [ -f "$JOBS_SSH_KEY.pub" ]; then
        echo "     For sleipnir's cluster.env (then Hugin: sudo ./deploy.sh munin-jobs-node on sleipnir):"
        echo "       MUNIN_JOBS_BROKER_PUBKEY=\"$(cut -d' ' -f1-3 "$JOBS_SSH_KEY.pub")\""
        echo "       MUNIN_JOBDIR_SRC=<munin checkout on sleipnir, same commit>/backend/scripts/munin-jobdir"
        echo "     Helper sha256 the broker expects: $(sha256sum "$REPO_DIR/scripts/munin-jobdir" | cut -d' ' -f1)"
    fi
    echo "     Sudo rules: sudo ./deploy.sh sudoers (renders /etc/sudoers.d/munin-jobs)"
    echo "     Deploy order and the isolation test: the Hugin repo's docs/MUNIN-JOBS-RUNBOOK.md"
    echo "     Log: journalctl -u munin-jobs -n 50 (exit 2 = the startup checks refused; the log says which)"
    echo "     Health: curl --unix-socket $MUNIN_ROOT/run/jobs/broker.sock http://broker/health"
}

# The broker's key for munin-jobdir on sleipnir, without touching the running
# broker: makes the key once, pins sleipnir's host key, prints the lines for
# sleipnir's cluster.env. For runbook step 5a, while the preview
# (JOBS_BACKEND=fake) stays on and deploy.sh jobs leaves sleipnir alone.
deploy_jobs_key() {
    echo "[jobs-key] The broker's key for munin-jobdir on sleipnir..."
    need_file "$REPO_DIR/scripts/munin-jobdir"
    if ! id "$JOBS_USER" > /dev/null 2>&1 || [ "$(id -u "$JOBS_USER")" != "$JOBS_UID" ]; then
        echo "[ERROR] run 'sudo ./deploy.sh jobs' first (user $JOBS_USER with uid $JOBS_UID)"; exit 1
    fi
    run "install -d -m 0750 -o $JOBS_USER -g $JOBS_USER $MUNIN_DATA/jobs"
    jobs_ssh
    if [ -f "$JOBS_SSH_KEY.pub" ]; then
        echo "[OK] jobs-key - for sleipnir's cluster.env (then Hugin: sudo ./deploy.sh munin-jobs-node on sleipnir):"
        echo "       MUNIN_JOBS_BROKER_PUBKEY=\"$(cut -d' ' -f1-3 "$JOBS_SSH_KEY.pub")\""
        echo "       MUNIN_JOBDIR_SRC=/opt/src/munin/backend/scripts/munin-jobdir"
        echo "     Helper sha256 the broker expects: $(sha256sum "$REPO_DIR/scripts/munin-jobdir" | cut -d' ' -f1)"
    fi
}

# The broker's sudo rules (config/sudoers.d/munin-jobs.template), rendered for
# the munin-jobs user and the 32 pool accounts, checked with visudo first.
# With the ssh transport (default) the munin-jobdir rule is dropped: the
# helper runs on sleipnir and the broker needs no root on this host.
deploy_sudoers_jobs() {
    if ! id "$JOBS_USER" > /dev/null 2>&1; then
        echo "[sudoers] no $JOBS_USER user yet: skipping /etc/sudoers.d/munin-jobs (run deploy.sh jobs first)"
        return 0
    fi
    need_file "$REPO_DIR/config/sudoers.d/munin-jobs.template"
    local tmp pool transport
    transport=$(jobs_transport)
    pool=$(seq -f 'munin-job-%03g' 1 32 | paste -sd, -)
    tmp=$(mktemp)
    jobs_render_sudoers "$transport" "$pool" < "$REPO_DIR/config/sudoers.d/munin-jobs.template" > "$tmp"
    echo "[sudoers] Rendered for the jobs broker '$JOBS_USER' (munin-jobdir over $transport):"
    grep -v '^#' "$tmp" | sed 's/^/    /'
    if ! visudo -cf "$tmp" > /dev/null; then
        echo "[ERROR] rendered munin-jobs sudoers file does not validate; nothing installed"; rm -f "$tmp"; exit 1
    fi
    run "install -m 0440 -o root -g root $tmp /etc/sudoers.d/munin-jobs"
    rm -f "$tmp"
    echo "[OK] sudoers -> /etc/sudoers.d/munin-jobs (remove with: sudo rm /etc/sudoers.d/munin-jobs)"
}

# stdin: the template; $1 transport (ssh drops the lines tagged @SUDO_ONLY@),
# $2 the pool users. Pure text, so the tests render it without root.
jobs_render_sudoers() {
    local transport=$1 pool=$2
    if [ "$transport" = "ssh" ]; then
        sed -e '/@SUDO_ONLY@/d'
    else
        sed -e 's/ *# *@SUDO_ONLY@$//'
    fi | sed -e "s#@BROKER@#$JOBS_USER#g" -e "s#@POOL_USERS@#$pool#g"
}

# munin-code: daily Qwen Code version gate (docs/agent-track/MUNIN-CODE-PLAN.md)
deploy_munin_code() {
    echo "[munin-code] Installing the Munin Code version gate..."
    local src=$REPO_DIR/munin_code dst=$MUNIN_ROOT/services/munin-code f
    for f in gate.py suite.py settings.template.json requirements.txt; do
        need_file "$src/$f"
    done
    need_file "$REPO_DIR/config/munin-code-gate.service"
    need_file "$REPO_DIR/config/munin-code-gate.timer"
    # The model's shell runs as this account, never as root.
    if ! id -u munin-code >/dev/null 2>&1; then
        run "useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin munin-code"
    fi
    run "install -d -m 0755 $dst"
    for f in gate.py suite.py settings.template.json; do
        run "install -m 0644 $src/$f $dst/$f"
    done
    if [ ! -x "$dst/venv/bin/python" ]; then
        run "/usr/bin/python3 -m venv $dst/venv"
    fi
    run "$dst/venv/bin/pip install -q --upgrade -r $src/requirements.txt"
    # approved.json is read by retrieval (/data/munin-code) and served as
    # GET /api/munin-code/approved; that route ships with a `retrieval` deploy.
    run "install -d -m 0755 $MUNIN_DATA/munin-code"
    run "install -d -m 0755 /var/log/cluster-admin"
    run "install -m 0644 $REPO_DIR/config/munin-code-gate.service $SYSTEMD_DIR/munin-code-gate.service"
    run "install -m 0644 $REPO_DIR/config/munin-code-gate.timer $SYSTEMD_DIR/munin-code-gate.timer"
    run "systemctl daemon-reload"
    run "systemctl enable munin-code-gate.timer"
    run "systemctl restart munin-code-gate.timer"
    echo "[OK] munin-code - gate timer enabled (daily 10:30 Europe/Berlin)"
    if [ -r "$HUGIN_ENV" ] && [ -z "$(clusterenv_get MUNIN_CODE_GATE_KEY)" ]; then
        echo "     [WARN] MUNIN_CODE_GATE_KEY is not in $HUGIN_ENV: every run is skipped until it is."
        echo "            Create a dedicated key (Settings > API keys, e.g. 'Munin Code gate') and add"
        echo "            MUNIN_CODE_GATE_KEY=sk-munin-... to $HUGIN_ENV"
    fi
    echo "     State: $MUNIN_DATA/munin-code/approved.json + gate-log.jsonl"
    echo "     Alerts: /var/log/cluster-admin/munin-code-gate.log, wall, MUNIN_ALERT_WEBHOOK"
    echo "     Run now: sudo systemctl start munin-code-gate.service; journalctl -u munin-code-gate -n 80"
    echo "     Dry run: sudo bash -c 'set -a; . $HUGIN_ENV; cd $dst && venv/bin/python gate.py --dry-run --force'"
}

deploy_nightly_tests() {
    echo "[nightly-tests] Installing nightly_live_tests.sh + timer..."
    need_file "$REPO_DIR/scripts/ci/nightly_live_tests.sh"
    need_file "$REPO_DIR/config/munin-nightly-tests.service"
    need_file "$REPO_DIR/config/munin-nightly-tests.timer"
    run "install -d -m 0755 $CLUSTER_SCRIPTS/../ci"
    run "install -m 0755 $REPO_DIR/scripts/ci/nightly_live_tests.sh \
        /opt/cluster/scripts/ci/nightly_live_tests.sh"
    run "install -d -m 0755 $MUNIN_DATA/nightly-tests"
    run "install -m 0644 $REPO_DIR/config/munin-nightly-tests.service \
        $SYSTEMD_DIR/munin-nightly-tests.service"
    run "install -m 0644 $REPO_DIR/config/munin-nightly-tests.timer \
        $SYSTEMD_DIR/munin-nightly-tests.timer"
    run "systemctl daemon-reload"
    run "systemctl enable munin-nightly-tests.timer"
    run "systemctl restart munin-nightly-tests.timer"
    echo "[OK] nightly-tests - timer enabled (02:30 local, done by 05:45)"
    echo "     Results: $MUNIN_DATA/nightly-tests/<date>/status (PASS|FAIL) + per-file logs"
    echo "     Dry run: sudo /opt/cluster/scripts/ci/nightly_live_tests.sh --force --dry-run"
}


# ------------------------------------------------------------------------------
# jump-tunnel: optional second autossh unit that forwards VPS
# 127.0.0.1:JUMP_LISTEN (default 2222) to JUMP_FORWARD (the login node's jump
# sshd, e.g. 10.77.77.2:2222). Separate from munin-tunnel so it can never
# take Munin's API forward down, and deploying it does not restart chat's
# tunnel. Without JUMP_FORWARD the unit is stopped and removed.
deploy_jump_tunnel() {
    echo "[jump-tunnel] munin-jump-tunnel.service"
    need_file "$REPO_DIR/config/munin-jump-tunnel.service"
    local vps_host fwd listen
    vps_host=$(clusterenv_get MUNIN_VPS_HOST)
    fwd=$(clusterenv_get JUMP_FORWARD)
    listen=$(clusterenv_get JUMP_LISTEN)
    listen=${listen:-2222}
    if [ "$DRY_RUN" = "1" ] && [ ! -r "$HUGIN_ENV" ]; then
        echo "  [warn] cannot read $HUGIN_ENV (not root?); values unchecked"
        vps_host=${vps_host:-<MUNIN_VPS_HOST>}; fwd=${fwd:-<JUMP_FORWARD>}
    fi
    if [ -z "$fwd" ]; then
        echo "[jump-tunnel] JUMP_FORWARD not set in $HUGIN_ENV: removing the unit if present"
        if [ -f "$SYSTEMD_DIR/munin-jump-tunnel.service" ]; then
            run "systemctl disable --now munin-jump-tunnel.service"
            run "rm -f $SYSTEMD_DIR/munin-jump-tunnel.service"
            run "systemctl daemon-reload"
        fi
        echo "        To enable: echo 'JUMP_FORWARD=10.77.77.2:2222' >> $HUGIN_ENV"
        return 0
    fi
    if [ -z "$vps_host" ]; then
        echo "[ERROR] MUNIN_VPS_HOST is not set in $HUGIN_ENV."; exit 1
    fi
    if [ "$fwd" != "<JUMP_FORWARD>" ] && { ! [[ "$fwd" =~ ^[A-Za-z0-9.-]+:[0-9]{1,5}$ ]] || ! [[ "$listen" =~ ^[0-9]{1,5}$ ]]; }; then
        echo "[ERROR] JUMP_FORWARD must be host:port and JUMP_LISTEN a port (got '$fwd', '$listen')"; exit 1
    fi
    echo "[jump-tunnel] VPS 127.0.0.1:$listen -> $fwd via $vps_host"
    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] would render and install the unit"
    else
        local rendered
        rendered=$(mktemp)
        sed -e "s#__MUNIN_VPS_HOST__#${vps_host}#g" -e "s#__JUMP_FORWARD__#${fwd}#g" \
            -e "s#__JUMP_LISTEN__#${listen}#g" \
            "$REPO_DIR/config/munin-jump-tunnel.service" > "$rendered"
        install -m 0644 "$rendered" "$SYSTEMD_DIR/munin-jump-tunnel.service"
        rm -f "$rendered"
    fi
    run "systemctl daemon-reload"
    run "systemctl enable munin-jump-tunnel.service"
    run "systemctl restart munin-jump-tunnel.service"
    echo "[OK] jump-tunnel - enabled + restarted (munin-tunnel untouched)"
}

# tunnel: install cleaned munin-tunnel.service and restart it
# ------------------------------------------------------------------------------
deploy_tunnel() {
    echo "[tunnel] Installing munin-tunnel.service..."
    need_file "$REPO_DIR/config/munin-tunnel.service"

    # The VPS host is deployment-specific and deliberately NOT in the repo
    # (it used to be a hardcoded public IP). It comes from MUNIN_VPS_HOST in
    # cluster.env; without it we would install a unit that tries to ssh to
    # the literal string __MUNIN_VPS_HOST__, so fail loudly instead.
    local vps_host
    vps_host=$(clusterenv_get MUNIN_VPS_HOST)
    # A dry run as a normal user cannot read the 0600 env file, which is not
    # the same as the key being absent: say so and show the rest of the plan
    # instead of stopping `--dry-run all` here.
    if [ -z "$vps_host" ] && [ "$DRY_RUN" = "1" ] && [ ! -r "$HUGIN_ENV" ]; then
        echo "  [warn] cannot read $HUGIN_ENV (not root?); MUNIN_VPS_HOST unchecked"
        vps_host="<MUNIN_VPS_HOST>"
    fi
    if [ -z "$vps_host" ]; then
        echo "[ERROR] MUNIN_VPS_HOST is not set in $HUGIN_ENV."
        echo "        Add it (the VPS hostname or IP the tunnel connects to):"
        echo "          echo 'MUNIN_VPS_HOST=vps.example.org' >> $HUGIN_ENV"
        exit 1
    fi
    echo "[tunnel] Target host: $vps_host"

    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] would render __MUNIN_VPS_HOST__ -> $vps_host and install the unit"
    else
        local rendered
        rendered=$(mktemp)
        sed "s#__MUNIN_VPS_HOST__#${vps_host}#g" \
            "$REPO_DIR/config/munin-tunnel.service" > "$rendered"
        install -m 0644 "$rendered" "$SYSTEMD_DIR/munin-tunnel.service"
        rm -f "$rendered"
    fi
    run "systemctl daemon-reload"
    # Always enable: the unit file was installed just above, so a
    # list-unit-files check could never take the enable branch, and a fresh
    # cluster's tunnel did not come back after a reboot. enable is a no-op
    # when already enabled; restart picks up the new unit either way.
    run "systemctl enable munin-tunnel.service"
    run "systemctl restart munin-tunnel.service"
    echo "[OK] tunnel - enabled + restarted"
}

# ------------------------------------------------------------------------------
# monitoring: install Prometheus config, bring it up. Dashboards live
# in webui (AdminPanel -> Metrics tab) and query Prometheus via a
# retrieval-side proxy. There is no Grafana service.
# ------------------------------------------------------------------------------
# Idempotent: re-running it copies the latest scrape config to
# /opt/munin/docker/prometheus/ and recreates the container under the
# `monitoring` profile. Bound to 127.0.0.1:9090 only.
deploy_monitoring() {
    echo "[monitoring] Installing Prometheus config..."
    need_file "$REPO_DIR/docker/prometheus/prometheus.yml"
    need_file "$REPO_DIR/docker/docker-compose.yml"

    # Refresh the compose file too. The prometheus service lives under
    # the `monitoring` profile; if /opt/munin/docker/docker-compose.yml
    # predates it, `docker compose up` will reject `prometheus` as an
    # unknown service.
    run "install -d -m 0755 $MUNIN_DOCKER"
    run "install -m 0644 $REPO_DIR/docker/docker-compose.yml \
        $MUNIN_DOCKER/docker-compose.yml"

    local MUNIN_PROM=$MUNIN_DOCKER/prometheus
    run "install -d -m 0755 $MUNIN_PROM"
    run "install -m 0644 $REPO_DIR/docker/prometheus/prometheus.yml \
        $MUNIN_PROM/prometheus.yml"

    if [ "$DRY_RUN" = "0" ]; then
        if docker info >/dev/null 2>&1; then
            # Tear down the legacy Grafana container if it's still
            # running from a pre-2026-06-02 deploy. Volume `grafana_data`
            # is preserved so a future re-introduction of Grafana could
            # reuse it; remove it manually if you want a clean wipe:
            #   docker volume rm frontend_grafana_data
            if docker ps --format '{{.Names}}' | grep -q '^munin-grafana$'; then
                echo "[monitoring] tearing down legacy munin-grafana container..."
                run "docker stop munin-grafana"
                run "docker rm munin-grafana"
            fi
            run "cd $MUNIN_DOCKER && docker compose --profile monitoring up -d prometheus"
            echo "[OK] monitoring - prometheus up on 127.0.0.1:9090"
            echo "      Dashboards: webui AdminPanel -> Metrics tab"
        else
            echo "[WARN] docker unreachable; bring up later with:"
            echo "       docker compose --profile monitoring up -d prometheus"
        fi
    else
        echo "  [dry-run] would docker compose up -d prometheus"
    fi
}


# ------------------------------------------------------------------------------
# searxng: install settings.yml and restart the container
# ------------------------------------------------------------------------------
deploy_searxng() {
    echo "[searxng] Installing settings.yml..."
    need_file "$REPO_DIR/docker/searxng/settings.yml"
    run "install -d -m 0755 $MUNIN_SEARXNG"
    run "install -m 0644 $REPO_DIR/docker/searxng/settings.yml $MUNIN_SEARXNG/settings.yml"

    if [ "$DRY_RUN" = "0" ]; then
        if docker info >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -q '^munin-searxng$'; then
            run "cd $MUNIN_DOCKER && docker compose --profile rag restart searxng"
            echo "[OK] searxng - config reloaded"
        else
            echo "[WARN] munin-searxng not running; bring it up with: docker compose --profile rag up -d searxng"
        fi
    else
        echo "  [dry-run] would docker compose restart searxng"
    fi
}


# ------------------------------------------------------------------------------
# sandbox: sync sandbox/, rebuild image, restart container
# ------------------------------------------------------------------------------
deploy_sandbox() {
    echo "[sandbox] Syncing code to $MUNIN_SANDBOX..."
    need_file "$REPO_DIR/sandbox"
    run "install -d -m 0755 $MUNIN_SANDBOX"

    run "rsync -a --delete \
        --exclude='__pycache__' \
        --exclude='*.pyc' \
        --exclude='.pytest_cache' \
        $REPO_DIR/sandbox/ $MUNIN_SANDBOX/"

    # Make sure the compose file is current too - sandbox is a new service
    # and the network/security_opt blocks must be in place before `up -d`.
    run "install -m 0644 $REPO_DIR/docker/docker-compose.yml $MUNIN_DOCKER/docker-compose.yml"

    echo "[sandbox] Rebuilding container..."
    run "cd $MUNIN_DOCKER && docker compose --profile rag build sandbox"
    echo "[sandbox] Restarting container..."
    run "cd $MUNIN_DOCKER && docker compose --profile rag up -d sandbox"

    if [ "$DRY_RUN" = "0" ]; then
        sleep 3
        if docker ps --format '{{.Names}}' | grep -q '^munin-sandbox$'; then
            echo "[OK] sandbox container is running"
        else
            echo "[WARN] sandbox container is not running - check logs:"
            echo "       docker logs --tail 200 munin-sandbox"
            return 1
        fi

        # Probe /healthz from the sandbox container's own loopback. We used
        # to probe from inside retrieval, but if retrieval was started with
        # an older compose file it isn't on sandbox-net yet and the DNS
        # lookup for `sandbox` fails. Loopback always works.
        local probe
        probe=$(docker exec munin-sandbox python -c \
            "import httpx;r=httpx.get('http://localhost:8090/healthz',timeout=5);print(r.status_code);print(r.text)" \
            2>&1 || true)
        if echo "$probe" | head -n1 | grep -q '^200$'; then
            echo "  [OK] /healthz: $(echo "$probe" | tail -n1)"
        else
            echo "[WARN] /healthz probe failed:"
            echo "$probe"
            return 1
        fi

        # If retrieval is already running, reconcile it too: the compose
        # file we just installed adds sandbox-net to retrieval's networks
        # list, but `up -d sandbox` alone does NOT touch the retrieval
        # container, so retrieval still can't reach sandbox by hostname
        # until it is recreated. `up -d retrieval` is a no-op if the
        # config hasn't changed and a clean recreate if it has.
        if docker ps --format '{{.Names}}' | grep -q '^munin-retrieval$'; then
            echo "[sandbox] Reconciling retrieval container so it joins sandbox-net..."
            run "cd $MUNIN_DOCKER && docker compose --profile rag up -d retrieval"
        else
            echo "[sandbox] Note: retrieval is not running. After you start it,"
            echo "          it will pick up the sandbox-net automatically."
        fi
    fi
}


# ------------------------------------------------------------------------------
# voice: pinned models, sync voice/, rebuild image, restart container
# ------------------------------------------------------------------------------
# Downloads into $VOICE_MODELS_DIR. A file already present is kept, unless the
# dir's .munin-revision marker names another revision, which re-downloads all.
voice_fetch() {
    local repo=$1 rev=$2 dir=$3; shift 3
    local marker=$dir/.munin-revision want="$repo@$rev" f missing=""
    run "install -d -m 0755 $dir"
    if [ -f "$marker" ] && [ "$(cat "$marker")" != "$want" ]; then
        echo "[voice] $dir is from $(cat "$marker"); re-downloading at ${rev:0:8}"
        missing="$*"
    else
        for f in "$@"; do [ -s "$dir/$f" ] || missing="$missing $f"; done
    fi
    if [ -z "$missing" ]; then
        echo "[voice] $repo@${rev:0:8}: all files present"
        return 0
    fi
    echo "[voice] Downloading from $repo@${rev:0:8}:$missing"
    # shellcheck disable=SC2086  # $missing is a word list
    run "$DEFAULT_VLLM_VENV/bin/hf download $repo $missing --revision $rev --local-dir $dir" || return 1
    run "echo '$want' > $marker"
}

deploy_voice() {
    check_compose_project || exit 1
    need_file "$REPO_DIR/voice"
    need_file "$DEFAULT_VLLM_VENV/bin/hf"

    echo "[voice] Models into $VOICE_MODELS_DIR..."
    voice_fetch "$VOICE_STT_REPO" "$VOICE_STT_REVISION" \
        "$VOICE_MODELS_DIR/parakeet-tdt-0.6b-v3" $VOICE_STT_FILES || return 1
    # Piper voices sit deep in their repo; fetch them into a stage dir with
    # the repo layout, then install them flat as piper/<name>.onnx(.json).
    local stage=$VOICE_MODELS_DIR/.piper-stage rel files=""
    for rel in $VOICE_TTS_VOICES; do files="$files $rel.onnx $rel.onnx.json"; done
    # shellcheck disable=SC2086  # $files is a word list
    voice_fetch "$VOICE_TTS_REPO" "$VOICE_TTS_REVISION" "$stage" $files || return 1
    run "install -d -m 0755 $VOICE_MODELS_DIR/piper"
    for rel in $VOICE_TTS_VOICES; do
        run "install -m 0644 $stage/$rel.onnx $stage/$rel.onnx.json $VOICE_MODELS_DIR/piper/"
    done

    echo "[voice] Syncing code to $MUNIN_VOICE..."
    run "install -d -m 0755 $MUNIN_VOICE"
    run "rsync -a --delete \
        --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' \
        --exclude='tests' \
        $REPO_DIR/voice/ $MUNIN_VOICE/"
    run "install -m 0644 $REPO_DIR/docker/docker-compose.yml $MUNIN_DOCKER/docker-compose.yml"

    echo "[voice] Building image..."
    run "cd $MUNIN_DOCKER && docker compose --profile voice build voice"
    echo "[voice] Starting voice (nothing else)..."
    run "cd $MUNIN_DOCKER && docker compose --profile voice up -d --no-deps voice"

    [ "$DRY_RUN" = "1" ] && return 0
    local i health=""
    for i in $(seq 1 60); do
        health=$(docker exec ${MUNIN_PREFIX:-munin}-voice python -c \
            "import urllib.request as u; print(u.urlopen('http://localhost:8095/health', timeout=3).read().decode())" \
            2>/dev/null) && break
        sleep 1
    done
    if [ -z "$health" ]; then
        echo "[WARN] voice did not answer /health: docker logs --tail 100 ${MUNIN_PREFIX:-munin}-voice"
        return 1
    fi
    echo "[OK] voice: $health"
    echo "     Retrieval reaches it at VOICE_URL once recreated: sudo ./deploy.sh retrieval"
}


# ------------------------------------------------------------------------------
# guard: safety classifier (stage 1 of the safeguards), CPU
# ------------------------------------------------------------------------------
deploy_guard() {
    check_compose_project || exit 1
    need_file "$REPO_DIR/guard"

    echo "[guard] Model into $GUARD_MODELS_DIR..."
    run "install -d -m 0755 $GUARD_MODELS_DIR"
    if [ -s "$GUARD_MODELS_DIR/$GUARD_GGUF" ]; then
        echo "  [OK] $GUARD_GGUF present"
    elif [ -s "$GUARD_STAGE/$GUARD_GGUF" ]; then
        echo "  Installing from $GUARD_STAGE/$GUARD_GGUF"
        run "install -m 0644 $GUARD_STAGE/$GUARD_GGUF $GUARD_MODELS_DIR/$GUARD_GGUF"
        for extra in "$GUARD_GGUF.sha256" "$GUARD_GGUF.provenance"; do
            [ -s "$GUARD_STAGE/$extra" ] && \
                run "install -m 0644 $GUARD_STAGE/$extra $GUARD_MODELS_DIR/$extra"
        done
    else
        echo "[ERROR] $GUARD_GGUF is neither installed nor staged."
        echo "        Build it first, as the normal user:"
        echo "          backend/scripts/guard/build_gguf.sh"
        echo "        It writes $GUARD_STAGE/$GUARD_GGUF plus a sha256 and a"
        echo "        provenance file, then re-run: sudo ./deploy.sh guard"
        return 1
    fi

    echo "[guard] Syncing code to $MUNIN_GUARD..."
    run "install -d -m 0755 $MUNIN_GUARD"
    run "rsync -a --delete \
        --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' \
        $REPO_DIR/guard/ $MUNIN_GUARD/"
    run "install -m 0644 $REPO_DIR/docker/docker-compose.yml $MUNIN_DOCKER/docker-compose.yml"

    echo "[guard] Building image (llama.cpp is compiled from a pinned commit; first build takes a few minutes)..."
    run "cd $MUNIN_DOCKER && docker compose --profile guard build guard"
    echo "[guard] Starting guard (nothing else)..."
    run "cd $MUNIN_DOCKER && docker compose --profile guard up -d --no-deps guard"

    [ "$DRY_RUN" = "1" ] && return 0
    local i ok=""
    for i in $(seq 1 90); do
        if docker exec ${MUNIN_PREFIX:-munin}-guard \
            curl -fsS -o /dev/null http://127.0.0.1:8096/health 2>/dev/null; then
            ok=1; break
        fi
        sleep 1
    done
    if [ -z "$ok" ]; then
        echo "[WARN] guard did not answer /health: docker logs --tail 100 ${MUNIN_PREFIX:-munin}-guard"
        return 1
    fi
    echo "[OK] guard is serving $GUARD_GGUF on 8096 (internal only)"
    echo "     Retrieval reaches it at GUARD_URL once recreated: sudo ./deploy.sh retrieval"
    echo "     SAFEGUARD_MODE defaults to 'log': every check runs, nothing is blocked."
}


# ------------------------------------------------------------------------------
# retrieval: sync code, rebuild container, restart
# ------------------------------------------------------------------------------
stage_tokenizer() {
    # Copy the served backbone's tokenizer files out of its checkpoint dir
    # ($MODEL_PATH from the loaded profile) into a small dedicated dir the
    # retrieval container mounts read-only ($TOKENIZER_HOST_DIR; P1 #8). The
    # container budgets context tokens with the real tokenizer instead of a
    # char heuristic. If the checkpoint has not been downloaded yet (first
    # deploy) this is a graceful no-op: chat_context falls back to the
    # heuristic and picks the tokenizer up on a later deploy. Prints the
    # sha256 so a stale copy is visible in the deploy log.
    load_model_env
    echo "[tokenizer] Staging $MODEL_NAME tokenizer for retrieval..."
    run "install -d -m 0755 $TOKENIZER_HOST_DIR"
    # TOKENIZER_FILE (optional profile key) is the tokenizers-library file
    # relative to the checkpoint, for a model whose served tokenizer is not a
    # root tokenizer.json (Qwen4: tiktoken.model, with Qwen's own
    # tokenizer-compat/tokenizer.json for counting). Its siblings travel with it.
    local tok_rel=${TOKENIZER_FILE:-tokenizer.json}
    local tok_src=$MODEL_PATH/$tok_rel
    local tok_dir; tok_dir=$(dirname "$tok_src")
    if [ -f "$tok_src" ]; then
        run "install -m 0644 $tok_src \
            $TOKENIZER_HOST_DIR/tokenizer.json"
        if [ -f "$tok_dir/tokenizer_config.json" ]; then
            run "install -m 0644 $tok_dir/tokenizer_config.json \
                $TOKENIZER_HOST_DIR/tokenizer_config.json"
        fi
        # Some checkpoints (gpt-oss) carry a special_tokens_map.json the
        # tokenizers library consults; harmless when absent.
        if [ -f "$tok_dir/special_tokens_map.json" ]; then
            run "install -m 0644 $tok_dir/special_tokens_map.json \
                $TOKENIZER_HOST_DIR/special_tokens_map.json"
        fi
        echo "[OK] tokenizer staged to $TOKENIZER_HOST_DIR" \
             "(sha256 $(sha256sum "$tok_src" | cut -c1-12) from $tok_src)"
    else
        echo "[WARN] $tok_src not found"
        echo "       (checkpoint not downloaded yet) - retrieval will use"
        echo "       the char-heuristic fallback until a later deploy."
    fi
}

# ------------------------------------------------------------------------------
# fallback: llm-claude (Claude API front) + llm-failover (vLLM first, Claude
# when vLLM is down). Starts only those two containers; retrieval is not
# touched. Retrieval switches to the proxy on its next deploy once cluster.env
# has LLM_BASE_URL=http://llm-failover:8000 (VLLM_URL stays on the real vLLM,
# which the proxy uses as its primary). See docs/ops/HAIKU-FALLBACK.md.
# ------------------------------------------------------------------------------
deploy_fallback() {
    check_compose_project || exit 1
    need_file "$REPO_DIR/llm-claude"
    need_file "$REPO_DIR/llm-failover"
    if [ -r "$HUGIN_ENV" ] && [ -z "$(clusterenv_get ANTHROPIC_API_KEY)" ]; then
        echo "[ERROR] ANTHROPIC_API_KEY is not set in $HUGIN_ENV."
        echo "        Use a key from a dedicated Console workspace with a spend limit."
        [ "$DRY_RUN" = "1" ] || exit 1
    fi
    # The proxy's primary model name must match retrieval's VLLM_MODEL_NAME.
    load_model_env

    local src dst
    for pair in "llm-claude:$MUNIN_LLM_CLAUDE" "llm-failover:$MUNIN_LLM_FAILOVER"; do
        src=${pair%%:*}; dst=${pair#*:}
        echo "[fallback] Syncing $src to $dst..."
        run "install -d -m 0755 $dst"
        run "rsync -a --delete \
            --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' \
            --exclude='tests' \
            $REPO_DIR/$src/ $dst/"
    done
    run "install -m 0644 $REPO_DIR/docker/docker-compose.yml $MUNIN_DOCKER/docker-compose.yml"
    run "install -d -m 0755 $MUNIN_DOCKER/prometheus"
    run "install -m 0644 $REPO_DIR/docker/prometheus/prometheus.yml $MUNIN_DOCKER/prometheus/prometheus.yml"

    local profiles="--profile llm-claude --profile llm-failover"
    echo "[fallback] Building images..."
    run "cd $MUNIN_DOCKER && docker compose $profiles build llm-claude llm-failover"
    echo "[fallback] Starting llm-claude and llm-failover (nothing else)..."
    run "cd $MUNIN_DOCKER && docker compose $profiles up -d --no-deps llm-claude llm-failover"

    [ "$DRY_RUN" = "1" ] && return 0
    local i status=""
    for i in $(seq 1 20); do
        status=$(docker exec ${MUNIN_PREFIX:-munin}-llm-failover python -c \
            "import json,urllib.request as u; s=json.load(u.urlopen('http://localhost:8000/status',timeout=3)); print(s['route'], 'primary_ok=%s' % s['primary']['ok'], 'secondary_ok=%s' % s['secondary']['ok'])" \
            2>/dev/null) && break
        sleep 1
    done
    if [ -z "$status" ]; then
        echo "[WARN] llm-failover did not answer /status: docker logs --tail 100 ${MUNIN_PREFIX:-munin}-llm-failover"
        return 1
    fi
    echo "[OK] llm-failover: $status"
    if [ "$(clusterenv_get LLM_BASE_URL)" != "http://llm-failover:8000" ]; then
        echo "     Retrieval is NOT using it yet. Add LLM_BASE_URL=http://llm-failover:8000"
        echo "     to $HUGIN_ENV, then: sudo ./deploy.sh retrieval"
    fi
    echo "     Prometheus scrapes it after: sudo ./deploy.sh monitoring"
}

deploy_retrieval() {
    echo "[retrieval] Syncing code to $MUNIN_RETRIEVAL..."
    # This mode ends in `compose up`, so refuse before doing any work if the
    # running stack predates the project-name pin.
    check_compose_project || exit 1
    need_file "$REPO_DIR/retrieval"
    # The service does not start without the model its settings name, so look before
    # the running one is replaced.
    case "$(clusterenv_get DOC_ENCODER) $(clusterenv_get DOC_ENCODER_SECOND)" in *granite-107m*)
        if ! "$REPO_DIR/scripts/stage_doc_model.py" "$MODELS_DIR" --check; then
            echo "[ERROR] cluster.env names a document index without its model. Run: sudo $REPO_DIR/deploy.sh models"
            exit 1
        fi ;;
    esac
    run "install -d -m 0755 $MUNIN_RETRIEVAL"

    # Load the active backbone profile (exports VLLM_MODEL_NAME, thinking mode,
    # sampling, ... for the compose substitution below) and stage its tokenizer.
    load_model_env
    stage_tokenizer

    # Remove stale mirror left from earlier deploys (see audit)
    if [ -d $MUNIN_DOCKER/retrieval ]; then
        echo "  removing stale $MUNIN_DOCKER/retrieval"
        run "rm -rf $MUNIN_DOCKER/retrieval"
    fi

    # rsync the retrieval tree. --delete keeps the build context in lockstep
    # with git. Excludes caches so we don't ship __pycache__ into the image.
    run "rsync -a --delete \
        --exclude='__pycache__' \
        --exclude='*.pyc' \
        --exclude='.pytest_cache' \
        $REPO_DIR/retrieval/ $MUNIN_RETRIEVAL/"

    # Make sure the compose file is current too (mounts, env vars).
    run "install -m 0644 $REPO_DIR/docker/docker-compose.yml $MUNIN_DOCKER/docker-compose.yml"
    has_corpus || run "install -m 0644 $REPO_DIR/docker/no-corpus.yml $MUNIN_DOCKER/no-corpus.yml"

    echo "[retrieval] Rebuilding container..."
    run "cd $MUNIN_DOCKER && docker compose --profile rag build retrieval"
    echo "[retrieval] Restarting container..."
    run "cd $MUNIN_DOCKER && docker compose --profile rag up -d retrieval"

    if [ "$DRY_RUN" = "0" ]; then
        sleep 3
        if docker ps --format '{{.Names}}' | grep -q '^munin-retrieval$'; then
            echo "[OK] retrieval container is running"
        else
            echo "[WARN] retrieval container is not running - check logs:"
            echo "       docker logs --tail 200 munin-retrieval"
            return 1
        fi
    fi

    # Always run smoke tests at the end of a retrieval deploy (dry-run aware).
    deploy_verify
}

# ------------------------------------------------------------------------------
# verify: smoke-test the key frontend endpoints after a deploy
# ------------------------------------------------------------------------------
RETRIEVAL_BASE=${RETRIEVAL_BASE:-http://127.0.0.1:8080}
VERIFY_EMAIL=${VERIFY_EMAIL:-deploy-check@munin.local}

# Read a single KEY=value from cluster.env without sourcing the whole
# secret file. Empty if the key is absent or the file isn't readable
# (e.g. standalone `verify` run without sudo - cluster.env is 0600 root).
clusterenv_get() {
    local key="$1"
    [ -r "$HUGIN_ENV" ] || return 0
    local v
    v=$(grep -E "^${key}=" "$HUGIN_ENV" 2>/dev/null | tail -n1 | cut -d= -f2-)
    # cluster.env is bash-sourced, so values may be quoted (KEY='value');
    # strip one matching pair of surrounding quotes, as bash would.
    if [[ ${#v} -ge 2 && ( ( $v == \'*\' ) || ( $v == \"*\" ) ) ]]; then
        v=${v:1:${#v}-2}
    fi
    printf '%s\n' "$v"
}

# first6/last4 fingerprint of a secret - matches the format the manual
# MONITORING.md cross-check prints, so a mismatch here can be diffed
# against that doc's commands. Never prints the full token.
kb_fingerprint() {
    local t="$1"
    [ -n "$t" ] || { printf 'unset'; return; }
    printf 'first6=%s last4=%s' \
        "$(printf %s "$t" | head -c 6)" "$(printf %s "$t" | tail -c 4)"
}

# KB_GATE_TOKEN is a shared secret with no auto-sync: the cluster holds
# it in cluster.env, the VPS in frontend/.env. If they drift, the admin
# Metrics tab silently breaks (proxy 502 / check-role 401 - exactly the
# 2026-06-23 incident). This compares fingerprints and WARNS on mismatch.
# Always returns 0 - a token drift must never fail a retrieval deploy.
#
# Cross-host comparison is opt-in: set METRICS_VPS_SSH (and optionally
# METRICS_VPS_SSH_KEY) in cluster.env to the VPS ssh target. Unset, or an
# unreachable VPS, downgrades to a skip note rather than a failure.
check_kb_token_sync() {
    local cluster_token cluster_fp
    cluster_token=$(clusterenv_get KB_GATE_TOKEN)
    cluster_fp=$(kb_fingerprint "$cluster_token")

    if [ ! -r "$HUGIN_ENV" ]; then
        echo "  [skip] KB_GATE_TOKEN sync - $HUGIN_ENV not readable (run via sudo to check)"
        return 0
    fi

    local vps_ssh vps_key
    vps_ssh=$(clusterenv_get METRICS_VPS_SSH)
    vps_key=$(clusterenv_get METRICS_VPS_SSH_KEY)
    if [ -z "$vps_ssh" ]; then
        echo "  [skip] KB_GATE_TOKEN VPS sync - set METRICS_VPS_SSH in cluster.env to enable (cluster fp: $cluster_fp)"
        return 0
    fi

    local ssh_opts="-o ConnectTimeout=8 -o BatchMode=yes"
    [ -n "$vps_key" ] && ssh_opts="$ssh_opts -i $vps_key"
    local vps_token vps_fp
    vps_token=$(ssh $ssh_opts "$vps_ssh" \
        'docker exec frontend-munin-auth-1 sh -c "printf %s \"\$KB_GATE_TOKEN\""' \
        2>/dev/null || true)
    if [ -z "$vps_token" ]; then
        echo "  [warn] KB_GATE_TOKEN sync - couldn't read the VPS token over ssh ($vps_ssh); skipped (cluster fp: $cluster_fp)"
        return 0
    fi
    vps_fp=$(kb_fingerprint "$vps_token")

    if [ "$cluster_token" = "$vps_token" ]; then
        echo "  [OK] KB_GATE_TOKEN matches VPS ($cluster_fp)"
    else
        echo "[WARN] KB_GATE_TOKEN MISMATCH - admin Metrics tab will be broken"
        echo "       cluster: $cluster_fp"
        echo "       vps:     $vps_fp"
        echo "       Fix: copy the VPS value into $HUGIN_ENV in place (do NOT"
        echo "       overwrite the /opt/munin/docker/.env symlink). See"
        echo "       shared/docs/MONITORING.md → 'Existing deploys: adding KB_GATE_TOKEN'."
    fi
    return 0
}

# The vLLM SLURM scripts live in the repo but run from $CLUSTER_SCRIPTS. When
# the deployed copy lags the repo, the drift is silent and only bites on the
# next restart: e.g. the launch script that boots misses the post-launch
# context-window assertion, or serves a different window than the code budgets
# against. This compares each repo script byte-for-byte against its deployed
# copy and WARNS on drift/absence. Always returns 0 - a stale script must never
# fail a retrieval deploy (vllm is a separate deploy target on its own cadence).
check_vllm_scripts_sync() {
    local drift=0 missing=0 checked=0 f
    for f in start-vllm-service.sh start-vllm-service-tp2.sh \
             schedule-vllm.sh check-context-window.sh; do
        local repo="$REPO_DIR/scripts/vllm/$f"
        local live="$CLUSTER_SCRIPTS/$f"
        [ -f "$repo" ] || continue
        checked=$((checked + 1))
        if [ ! -f "$live" ]; then
            missing=$((missing + 1))
            echo "[WARN] vLLM script not deployed: $live"
        elif ! cmp -s "$repo" "$live"; then
            drift=$((drift + 1))
            echo "[WARN] vLLM script drift: $live differs from repo"
        fi
    done
    if [ $drift -eq 0 ] && [ $missing -eq 0 ]; then
        echo "  [OK] vLLM scripts in sync ($checked matched against $CLUSTER_SCRIPTS)"
    else
        echo "       Redeploy to sync: sudo $REPO_DIR/deploy.sh vllm"
        echo "       (takes effect on the next: sudo vllm-service stop && start)"
    fi
    return 0
}

# Expected production pairing. Change these two together, and only when the
# live paper corpus really moves (an encoder migration), never to paper over
# a deploy that came up wrong.
EXPECTED_PAPER_ENCODER=${EXPECTED_PAPER_ENCODER:-bge-large}
EXPECTED_PAPERS_COLLECTION=${EXPECTED_PAPERS_COLLECTION:-papers_bge}

# Assert the running service embeds and searches in the same space, and that
# the space is the one production is supposed to be in. Reads the paper_space
# block /api/status now returns. Returns 1 on mismatch (fails the deploy).
check_paper_space() {
    local body="$1" fields
    fields=$(python3 - "$body" <<'PY' 2>/dev/null
import json, sys
sp = (json.loads(sys.argv[1]) or {}).get("paper_space")
# No block at all means the service predates the check: print nothing so the
# caller can tell "missing" apart from "present but wrong".
if sp:
    print("%s %s %s %s" % (sp.get("encoder", "?"), sp.get("collection", "?"),
                           sp.get("encoder_dim", "?"), sp.get("collection_dim", "?")))
PY
)
    if [ -z "$fields" ]; then
        echo "[WARN] /api/status has no paper_space block - retrieval predates"
        echo "       the encoder check; redeploy retrieval to enable it."
        return 0
    fi

    local enc coll enc_dim coll_dim
    read -r enc coll enc_dim coll_dim <<< "$fields"

    if [ "$enc_dim" = "None" ]; then
        echo "[FAIL] paper encoder $enc did not load - every paper search will"
        echo "       fail. Check: docker logs --tail 200 munin-retrieval"
        return 1
    fi

    if [ "$enc_dim" != "$coll_dim" ] && [ "$coll_dim" != "None" ]; then
        echo "[FAIL] paper space mismatch: encoder $enc emits ${enc_dim}d but"
        echo "       collection $coll stores ${coll_dim}d. PAPER_ENCODER and"
        echo "       PAPERS_COLLECTION must be set together in $HUGIN_ENV."
        return 1
    fi

    if [ "$enc" != "$EXPECTED_PAPER_ENCODER" ] || \
       [ "$coll" != "$EXPECTED_PAPERS_COLLECTION" ]; then
        echo "[FAIL] paper space is $enc/$coll, expected"
        echo "       $EXPECTED_PAPER_ENCODER/$EXPECTED_PAPERS_COLLECTION."
        echo "       If this is a deliberate rollback, re-run with:"
        echo "         EXPECTED_PAPER_ENCODER=$enc EXPECTED_PAPERS_COLLECTION=$coll \\"
        echo "           sudo $0 verify"
        return 1
    fi

    if [ "$coll_dim" = "None" ]; then
        echo "  [warn] paper space: $enc (${enc_dim}d), collection $coll not"
        echo "         readable yet (fresh cluster or Qdrant down)"
    else
        echo "  [OK] paper space - $enc (${enc_dim}d) / $coll (${coll_dim}d)"
    fi

    # The encoder should be a deployed artifact, not an HF pull at boot.
    if [ "$enc" = "bge-large" ] && [ ! -f "$BGE_LARGE_DIR/config.json" ]; then
        echo "[WARN] $BGE_LARGE_DIR is missing - the container is fetching"
        echo "       bge-large from HuggingFace on every start."
        echo "       Fix: sudo $0 models"
    fi
    return 0
}

# ------------------------------------------------------------------------------
# model: the production backbone, as one file
#   activate <slug> [--download] [--restart-vllm]
#   status
#   validate <slug>
# ------------------------------------------------------------------------------
model_profile_src() {
    # $1 = slug or path -> repo profile path, or fail loudly listing the slugs.
    local arg=$1
    if [ -f "$arg" ]; then echo "$arg"; return 0; fi
    if [ -f "$MODEL_PROFILES_SRC/$arg.env" ]; then echo "$MODEL_PROFILES_SRC/$arg.env"; return 0; fi
    echo "[ERROR] no profile '$arg'. Known: $(ls "$MODEL_PROFILES_SRC"/*.env | xargs -n1 basename | sed 's/\.env$//' | tr '\n' ' ')" >&2
    return 1
}

model_served_by() {
    # $1 = vLLM base URL -> served model id, or "offline".
    curl -sf --max-time 5 "$1/v1/models" 2>/dev/null \
        | python3 -c 'import json,sys; d=json.load(sys.stdin)["data"]; print(d[0]["id"] if d else "none")' 2>/dev/null \
        || echo "offline"
}

apply_model_overlay() {
    # Reads the loaded profile: MODEL_OVERLAY_ID / _REVISION / _FILES.
    [ -n "${MODEL_OVERLAY_ID:-}" ] || return 0
    local marker=$MODEL_PATH/.munin-overlay
    local want="$MODEL_OVERLAY_ID@$MODEL_OVERLAY_REVISION: $MODEL_OVERLAY_FILES"
    if [ -f "$marker" ] && [ "$(cat "$marker")" = "$want" ]; then
        echo "[model] overlay already applied ($MODEL_OVERLAY_ID@${MODEL_OVERLAY_REVISION:0:8})"
        return 0
    fi
    echo "[model] Overlaying from $MODEL_OVERLAY_ID@${MODEL_OVERLAY_REVISION:0:8}: $MODEL_OVERLAY_FILES"
    local stage=$MODEL_PATH/.overlay-stage f
    run "rm -rf $stage && install -d -m 0755 $stage"
    # shellcheck disable=SC2086  # MODEL_OVERLAY_FILES is a word list
    run "$DEFAULT_VLLM_VENV/bin/hf download $MODEL_OVERLAY_ID $MODEL_OVERLAY_FILES --revision $MODEL_OVERLAY_REVISION --local-dir $stage" || return 1
    for f in $MODEL_OVERLAY_FILES; do
        if [ "$DRY_RUN" != "1" ] && [ ! -f "$stage/$f" ]; then
            echo "[ERROR] overlay file $f missing from $MODEL_OVERLAY_ID@$MODEL_OVERLAY_REVISION"; return 1
        fi
        # Keep the checkpoint's own copy once, beside it, for the record.
        if [ -f "$MODEL_PATH/$f" ] && [ ! -f "$MODEL_PATH/$f.orig" ]; then
            run "cp -p $MODEL_PATH/$f $MODEL_PATH/$f.orig"
        fi
        run "install -m 0644 $stage/$f $MODEL_PATH/$f"
    done
    run "rm -rf $stage"
    if [ "$DRY_RUN" != "1" ]; then printf '%s' "$want" > "$marker"; fi
    echo "[OK] overlay applied"
}

deploy_model_activate() {
    local slug=$1; shift
    local do_download=0 do_restart=0 arg
    for arg in "$@"; do
        case "$arg" in
            --download) do_download=1 ;;
            --restart-vllm) do_restart=1 ;;
            *) echo "[ERROR] model activate: unknown flag $arg"; exit 1 ;;
        esac
    done
    local src; src=$(model_profile_src "$slug") || exit 1
    # shellcheck disable=SC1090
    source "$MODEL_ENV_SH"
    echo "[model] Validating $src ..."
    munin_validate_model_env "$src" || exit 1
    # Load the CANDIDATE (not the active file) to learn its paths.
    munin_load_model_env "$src" || exit 1
    echo "[model] Candidate:"; munin_model_env_summary

    # 1. Checkpoint present, or downloadable on request.
    if [ ! -f "$MODEL_PATH/config.json" ]; then
        local excl="" g
        for g in $HF_EXCLUDE; do excl="$excl --exclude $g"; done
        if [ "$do_download" = "1" ]; then
            echo "[model] Downloading $MODEL_ID -> $MODEL_PATH ..."
            run "$DEFAULT_VLLM_VENV/bin/hf download $MODEL_ID ${MODEL_REVISION:+--revision $MODEL_REVISION} --local-dir $MODEL_PATH $excl"
        else
            echo "[ERROR] checkpoint missing: $MODEL_PATH/config.json"
            echo "        Download it first (or re-run with --download):"
            echo "        sudo $DEFAULT_VLLM_VENV/bin/hf download $MODEL_ID ${MODEL_REVISION:+--revision $MODEL_REVISION} --local-dir $MODEL_PATH $excl"
            exit 1
        fi
    fi
    # 1b. Overlay files from another repo (optional profile keys), e.g. a
    #     community quant whose generation_config.json dropped an EOS id:
    #     replace those files with the upstream model's own. Re-applied while
    #     the marker does not name this exact overlay, so an edit to the keys
    #     takes effect on the next activate.
    apply_model_overlay || exit 1
    # The profile's vLLM build must be installed before the switch: activating
    # a profile whose venv is missing would leave the next vLLM start failing.
    if [ ! -x "$VLLM_VENV/bin/vllm" ]; then
        echo "[ERROR] the profile runs on $VLLM_VENV, which has no vllm."
        echo "        Install it first (Hugin): sudo ./deploy.sh vllm-venv <version>"
        exit 1
    fi
    echo "[model] vLLM build: $VLLM_VENV ($("$VLLM_VENV/bin/python" -c 'import vllm; print(vllm.__version__)' 2>/dev/null || echo '?'))"
    # Parsers must exist in the pinned vLLM build; a wrong name breaks every
    # tool-using turn while plain chat keeps working (README step 14).
    local site_dir
    site_dir=$(ls -d "$VLLM_VENV"/lib/python3*/site-packages 2>/dev/null | head -1)
    local tp_dir="$site_dir/vllm/tool_parsers"
    local rp_dir="$site_dir/vllm/reasoning"
    if [ -d "$tp_dir" ] && ! grep -rqs "\"$VLLM_TOOL_PARSER\"" "$tp_dir"; then
        echo "[WARN] tool parser '$VLLM_TOOL_PARSER' not found by name in $tp_dir (check the registry before starting vLLM)"
    fi
    if [ -d "$rp_dir" ] && ! grep -rqs "\"$VLLM_REASONING_PARSER\"" "$rp_dir"; then
        echo "[WARN] reasoning parser '$VLLM_REASONING_PARSER' not found by name in $rp_dir"
    fi

    # 2. Install the profile set (so the active file has siblings) and write
    #    the active copy with provenance lines appended.
    run "install -d -m 0755 $MODEL_PROFILES_DST"
    run "install -m 0644 $src $MODEL_PROFILES_DST/$(basename "$src")"
    local prev="none"
    if [ -f "$ACTIVE_MODEL_ENV" ]; then
        prev=$(bash -c ". '$ACTIVE_MODEL_ENV'; printf '%s' \"\$MODEL_SLUG\"")
    fi
    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] write $ACTIVE_MODEL_ENV from $src (previous: $prev)"
    else
        local activated_at; activated_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
        {
            cat "$src"
            echo ""
            echo "# --- written by deploy.sh model activate; do not edit, edit config/models/ ---"
            echo "ACTIVATED_AT=$activated_at"
            echo "PREVIOUS_SLUG=$prev"
            echo "ACTIVATED_FROM=$src"
        } > "$ACTIVE_MODEL_ENV.tmp" && mv "$ACTIVE_MODEL_ENV.tmp" "$ACTIVE_MODEL_ENV"
        chmod 0644 "$ACTIVE_MODEL_ENV"
        # Re-activating the same profile (e.g. after adding profile keys)
        # changes no model, so it is not a new history entry.
        if [ "$prev" != "$MODEL_SLUG" ]; then
            record_model_activation "$activated_at"
        else
            merge_model_history
        fi
    fi
    echo "[OK] active profile -> $ACTIVE_MODEL_ENV (was: $prev)"

    # 3. Tokenizer + retrieval container on the new profile.
    MODEL_ENV_LOADED=0; load_model_env
    stage_tokenizer
    check_compose_project || exit 1
    run "install -m 0644 $REPO_DIR/docker/docker-compose.yml $MUNIN_DOCKER/docker-compose.yml"
    echo "[model] Recreating the retrieval container with the new profile..."
    run "cd $MUNIN_DOCKER && docker compose --profile rag up -d --force-recreate --no-deps retrieval"
    local i
    for i in $(seq 1 90); do
        curl -sf --max-time 2 http://127.0.0.1:8080/health > /dev/null 2>&1 && break
        [ "$DRY_RUN" = "1" ] && break
        sleep 2
    done
    local api_model
    api_model=$(curl -sf --max-time 5 http://127.0.0.1:8080/api/models 2>/dev/null \
        | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"][0]["id"])' 2>/dev/null || echo "?")
    if [ "$api_model" = "$MODEL_NAME" ]; then
        echo "[OK] retrieval /api/models reports $api_model"
    elif [ "$DRY_RUN" != "1" ]; then
        echo "[FAIL] retrieval /api/models reports '$api_model', expected '$MODEL_NAME'"
        echo "       (old image without the route, or the container did not pick up the env)"
        exit 1
    fi

    # 3b. The failover router (llm-failover) health-checks the primary by
    #     MODEL NAME (FAILOVER_PRIMARY_MODEL, read at container start). Left on
    #     the old name it sees the new backbone as "failing" and keeps every
    #     turn on the Claude standby: on 2026-12-07 the switch to qwen4 left it
    #     on sage-a1.5. Recreate it with the new profile whenever it runs.
    if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx munin-llm-failover; then
        echo "[model] Recreating llm-failover with primary model $MODEL_NAME..."
        run "cd $MUNIN_DOCKER && docker compose --profile llm-failover up -d --force-recreate --no-deps llm-failover"
    fi

    # 4. vLLM: restart now, or say what still serves.
    local serving; serving=$(model_served_by http://127.0.0.1:8000)
    if [ "$do_restart" = "1" ]; then
        echo "[model] Restarting vLLM on the persisted profile ($(cat /opt/munin/logs/vllm_profile 2>/dev/null || echo single)) ..."
        run "vllm-service stop || true"
        # `start` refuses while the old job is still COMPLETING, and the dying
        # job keeps answering /health: wait for the queue to clear first.
        if [ "$DRY_RUN" != "1" ]; then
            for i in $(seq 1 60); do
                squeue -h -n vllm-service,vllm-service-tp2 -o %i | grep -q . || break; sleep 5
            done
        fi
        run "vllm-service start"
        echo "[model] Waiting for vLLM (up to 15 min: model load + JIT) ..."
        for i in $(seq 1 180); do
            [ "$DRY_RUN" = "1" ] && break
            serving=$(model_served_by http://127.0.0.1:8000)
            [ "$serving" = "$MODEL_NAME" ] && break
            sleep 5
        done
    fi
    if [ "$serving" = "$MODEL_NAME" ]; then
        echo "[OK] vLLM serves $serving"
        local job; job=$(cat /opt/munin/logs/current_job.txt 2>/dev/null || echo "")
        if [ -n "$job" ] && [ -f "/opt/munin/logs/vllm-service-$job.out" ]; then
            grep -h "GPU KV cache size\|Maximum concurrency\|Mxfp4 MoE backend" \
                "/opt/munin/logs/vllm-service-$job.out" | tail -3 | sed 's/^/       /'
        fi
        # check-context-window.sh waits for llm-failover to route back to
        # vLLM before probing (it used to hit the standby: 2026-12-08, -14).
        # A real ~40k-token completion against production: never in a dry run.
        if [ "$DRY_RUN" != "1" ] && [ -x "$CLUSTER_SCRIPTS/check-context-window.sh" ]; then
            "$CLUSTER_SCRIPTS/check-context-window.sh" "$VLLM_MAX_MODEL_LEN" || true
        fi
    elif [ "$serving" = "offline" ]; then
        echo "[NOTE] vLLM is offline; it starts on $MODEL_NAME at the next vllm-service start."
    else
        echo "[NOTE] vLLM still serves '$serving'. The retrieval container now expects"
        echo "       '$MODEL_NAME'; cut over with:  sudo vllm-service stop && sudo vllm-service start"
        echo "       (or re-run with --restart-vllm). Until then chat turns will 404 on the model name."
    fi
}

deploy_model_status() {
    # shellcheck disable=SC1090
    source "$MODEL_ENV_SH"
    echo "[model] Active profile:"
    if [ -f "$ACTIVE_MODEL_ENV" ]; then
        munin_load_model_env "$ACTIVE_MODEL_ENV" > /dev/null && munin_model_env_summary
        grep -E "^(ACTIVATED_AT|PREVIOUS_SLUG)=" "$ACTIVE_MODEL_ENV" | sed 's/^/  /'
    else
        echo "  (none) - assuming $DEFAULT_MODEL_SLUG; run: sudo ./deploy.sh model activate $DEFAULT_MODEL_SLUG"
        munin_load_model_env "$MODEL_PROFILES_SRC/$DEFAULT_MODEL_SLUG.env" > /dev/null
    fi
    echo "[model] Running:"
    echo "  vLLM :8000         serves $(model_served_by http://127.0.0.1:8000)   (profile file: $(cat /opt/munin/logs/vllm_profile 2>/dev/null || echo single), job $(cat /opt/munin/logs/current_job.txt 2>/dev/null || echo none))"
    local api; api=$(curl -sf --max-time 5 http://127.0.0.1:8080/api/models 2>/dev/null || echo "")
    if [ -n "$api" ]; then
        echo "  retrieval :8080    $(printf '%s' "$api" | python3 -c 'import json,sys; d=json.load(sys.stdin)["data"][0]; print(d["id"], "| served:", d.get("served"), "| thinking:", d.get("thinking_mode"), "| effort:", d.get("reasoning_effort"))' 2>/dev/null)"
    else
        echo "  retrieval :8080    no /api/models (container down or pre-2026-09-15 image)"
    fi
    if [ -f "$TOKENIZER_HOST_DIR/tokenizer.json" ] && [ -f "$MODEL_PATH/tokenizer.json" ]; then
        local a b
        a=$(sha256sum "$TOKENIZER_HOST_DIR/tokenizer.json" | cut -c1-12)
        b=$(sha256sum "$MODEL_PATH/tokenizer.json" | cut -c1-12)
        if [ "$a" = "$b" ]; then echo "  tokenizer          staged copy matches checkpoint ($a)"
        else echo "  tokenizer          MISMATCH: staged $a vs checkpoint $b  -> sudo ./deploy.sh model activate $MODEL_SLUG"; fi
    else
        echo "  tokenizer          not staged (or checkpoint missing)"
    fi
    echo "[model] Profiles: $(ls "$MODEL_PROFILES_SRC"/*.env | xargs -n1 basename | sed 's/\.env$//' | tr '\n' ' ')"
}

deploy_model() {
    local sub=${MODEL_ARGS[0]:-}
    case "$sub" in
        activate)
            [ -n "${MODEL_ARGS[1]:-}" ] || { echo "Usage: sudo $0 model activate <slug> [--download] [--restart-vllm]"; exit 1; }
            deploy_model_activate "${MODEL_ARGS[@]:1}" ;;
        status)   deploy_model_status ;;
        validate)
            [ -n "${MODEL_ARGS[1]:-}" ] || { echo "Usage: $0 model validate <slug>"; exit 1; }
            # shellcheck disable=SC1090
            source "$MODEL_ENV_SH"
            local f; f=$(model_profile_src "${MODEL_ARGS[1]}") || exit 1
            munin_validate_model_env "$f" && munin_load_model_env "$f" && munin_model_env_summary && echo "[OK] $f is valid" ;;
        *) echo "Usage: sudo $0 model {activate <slug> [--download] [--restart-vllm] | status | validate <slug>}"; exit 1 ;;
    esac
}

# ------------------------------------------------------------------------------
# instance: a second backbone beside production (eval only)
#
# State per instance under $INSTANCES_DIR/<name>/: profile, vllm_port, api_port,
# job_id (or vllm_of when it shares another instance's vLLM), compose.yml (the
# rendered override), gates.json. The container is munin-retrieval-<name>, an
# `extends` of the production retrieval service that differs in exactly: name,
# port, VLLM_URL, the model variables, the tokenizer mount and, with
# --corpus shadow, the two collection names. Verified by `instance gates`.
# ------------------------------------------------------------------------------
_yaml_sq() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/''/g")"; }

instance_render_compose() {
    # $1 name, $2 api_port, $3 vllm_port, $4 tokenizer_dir, $5 corpus (live|shadow), $6 out
    local name=$1 api_port=$2 vllm_port=$3 tok=$4 corpus=$5 out=$6
    local url="http://host.docker.internal:$vllm_port" dir; dir=$(dirname "$out")
    [ -s "$dir/vllm_url" ] && url=$(cat "$dir/vllm_url")
    {
        echo "# Rendered by deploy.sh instance up on $(date -u +%Y-%m-%dT%H:%M:%SZ). Do not edit; re-run instance up."
        echo "# extends the production retrieval service; only the keys below differ."
        echo "services:"
        echo "  retrieval-$name:"
        echo "    extends:"
        echo "      file: docker-compose.yml"
        echo "      service: retrieval"
        echo "    container_name: munin-retrieval-$name"
        echo "    build: !reset null"
        echo "    restart: \"no\""
        echo "    ports: !override"
        echo "      - \"127.0.0.1:$api_port:8080\""
        echo "    volumes:"
        echo "      - $tok:/models/qwen:ro"
        echo "    environment:"
        echo "      - VLLM_URL=$url"
        if [ -s "$dir/serve" ]; then
            # The window this vLLM serves. Without --serve an instance keeps
            # what compose resolves, as before.
            echo "      - VLLM_MAX_MODEL_LEN=$VLLM_MAX_MODEL_LEN"
            echo "      - VLLM_MAX_CONTEXT=$VLLM_MAX_CONTEXT"
            echo "      - VLLM_MAX_NUM_SEQS=$VLLM_MAX_NUM_SEQS"
            echo "      - VLLM_SERVE_PROFILE=$VLLM_SERVE_PROFILE"
        fi
        echo "      - $(_yaml_sq "VLLM_MODEL_NAME=$MODEL_NAME")"
        echo "      - $(_yaml_sq "LLM_THINKING_MODE=$LLM_THINKING_MODE")"
        echo "      - $(_yaml_sq "LLM_REASONING_EFFORT=$LLM_REASONING_EFFORT")"
        echo "      - $(_yaml_sq "LLM_THINKING_BUDGET=${LLM_THINKING_BUDGET:-}")"
        echo "      - $(_yaml_sq "SAMPLING_DEFAULT=$SAMPLING_DEFAULT")"
        echo "      - $(_yaml_sq "SAMPLING_CODE=$SAMPLING_CODE")"
        echo "      - MUNIN_INSTANCE=$name"
        local flags; flags="$(dirname "$out")/extra_env"
        if [ -s "$flags" ]; then
            local kv
            while IFS= read -r kv; do [ -n "$kv" ] && echo "      - $(_yaml_sq "$kv")"; done < "$flags"
        fi
        if [ "$corpus" = "shadow" ]; then
            echo "      - PAPERS_COLLECTION=papers_shadow"
            echo "      - CHUNKS_COLLECTION=papers_chunks_shadow"
        fi
        echo "    profiles:"
        echo "      - rag"
    } > "$out"
}

instance_compose() {
    # docker compose invocation for one instance's service, from the production
    # project dir so the .env symlink (cluster.env secrets) applies. Never touches
    # other services (--no-deps at the call sites).
    local name=$1; shift
    (cd "$MUNIN_DOCKER" && docker compose -p munin --profile rag \
        -f docker-compose.yml -f "$INSTANCES_DIR/$name/compose.yml" "$@")
}

valid_slurm_time() {
    [[ "$1" =~ ^([0-9]+-)?[0-9]+(:[0-9]{1,2}){0,2}$ ]] || [ "$1" = "UNLIMITED" ] || [ "$1" = "infinite" ]
}

# The instance's own vLLM job is gone (time limit, cancelled, crashed): say so
# instead of recreating a retrieval container that cannot reach a model.
instance_vllm_job_gone() {
    local state=$1
    [ -f "$state/job_id" ] || return 1
    ! squeue -h -j "$(cat "$state/job_id")" -o %T 2>/dev/null | grep -q .
}

deploy_instance_extend() {
    # Lengthen a running instance's vLLM job without restarting it. root may
    # set a limit beyond the partition's MaxTime.
    local name=$1 limit=$2
    local state="$INSTANCES_DIR/$name"
    [ -f "$state/job_id" ] || { echo "[ERROR] instance '$name' has no vLLM job of its own"; exit 1; }
    valid_slurm_time "$limit" || { echo "[ERROR] time: a SLURM time such as 14-00:00:00 or UNLIMITED"; exit 1; }
    instance_vllm_job_gone "$state" && { echo "[ERROR] job $(cat "$state/job_id") is not running; instance up again"; exit 1; }
    run "scontrol update JobId=$(cat "$state/job_id") TimeLimit=$limit"
    squeue -h -j "$(cat "$state/job_id")" -o "[OK] job %i: time limit %l, %L left" 2>/dev/null || true
}

deploy_instance_up() {
    local slug=$1; shift
    local name="" vllm_url="" serve="" vllm_port=8001 api_port=8082 corpus=live vllm_of="" gpu_util="" max_seqs="" do_download=0 time_limit=""
    local -a extra_env=()
    while [ $# -gt 0 ]; do
        case "$1" in
            --name) name=$2; shift 2 ;;
            --vllm-port) vllm_port=$2; shift 2 ;;
            --api-port) api_port=$2; shift 2 ;;
            --corpus) corpus=$2; shift 2 ;;
            --vllm) vllm_of=$2; shift 2 ;;
            --vllm-url) vllm_url=${2%/}; shift 2 ;;
            --serve) serve=$2; shift 2 ;;
            --gpu-util) gpu_util=$2; shift 2 ;;
            # vLLM --max-num-seqs for this instance (default: the profile's
            # single-GPU cap). An eval-only card can batch more than production.
            --max-seqs) max_seqs=$2; shift 2 ;;
            --download) do_download=1; shift ;;
            # SLURM time limit of the vLLM job (default: the script's 14 days).
            --time) time_limit=$2; shift 2 ;;
            # A feature flag for this instance only (repeatable), e.g.
            # --env MUNIN_SOURCE_LEDGER=on for an A/B arm. MUNIN_* keys only,
            # so the gates can still say exactly what differs from production.
            --env) extra_env+=("$2"); shift 2 ;;
            *) echo "[ERROR] instance up: unknown flag $1"; exit 1 ;;
        esac
    done
    [ -n "$name" ] || { echo "[ERROR] instance up needs --name <n>"; exit 1; }
    case "$name" in *[!a-z0-9-]*) echo "[ERROR] --name: lowercase letters, digits, dashes"; exit 1 ;; esac
    local kv
    for kv in "${extra_env[@]}"; do
        [[ "$kv" =~ ^MUNIN_[A-Z0-9_]+=[A-Za-z0-9._:/-]*$ ]] && [[ "$kv" != MUNIN_INSTANCE=* ]] \
            || { echo "[ERROR] --env: MUNIN_<NAME>=<value> (not MUNIN_INSTANCE), got: $kv"; exit 1; }
    done
    case "$corpus" in live|shadow) ;; *) echo "[ERROR] --corpus live|shadow"; exit 1 ;; esac
    case "$max_seqs" in ""|[1-9]|[1-9][0-9]) ;; *) echo "[ERROR] --max-seqs: 1-99"; exit 1 ;; esac
    if [ -n "$time_limit" ] && ! valid_slurm_time "$time_limit"; then
        echo "[ERROR] --time: a SLURM time such as 14-00:00:00, 7-0, 72:00:00 or UNLIMITED"; exit 1
    fi
    if [ "$name" = "prod" ] || [ "$api_port" = "8080" ] || [ "$vllm_port" = "8000" ]; then
        echo "[ERROR] :8080 / :8000 / 'prod' are production; an instance never takes them"; exit 1
    fi
    if [ -n "$vllm_url" ]; then
        [[ "$vllm_url" =~ ^http://[A-Za-z0-9.-]+:[0-9]+$ ]] || { echo "[ERROR] --vllm-url: http://HOST:PORT"; exit 1; }
        [ -z "$vllm_of" ] || { echo "[ERROR] --vllm and --vllm-url exclude each other"; exit 1; }
        vllm_port=${vllm_url##*:}
    fi
    case "$serve" in ""|tp2) ;; *) echo "[ERROR] --serve tp2 (or leave it out)"; exit 1 ;; esac
    [ -z "$serve" ] || [ -n "$vllm_url" ] || { echo "[ERROR] --serve goes with --vllm-url; a job started here uses one GPU"; exit 1; }
    local src; src=$(model_profile_src "$slug") || exit 1
    if [ "$DRY_RUN" != "1" ]; then
        need_file "$INSTANCE_SCRIPT"; need_file "$GATES_PY"   # installed by deploy.sh vllm
    fi
    # shellcheck disable=SC1090
    source "$MODEL_ENV_SH"
    munin_validate_model_env "$src" || exit 1
    # An instance's own job is always the one-GPU mode; without saying so the
    # loader takes production's current mode, and a 65,536 instance budgeted
    # for 262,144 whenever production ran TP=2.
    TOKENIZER_HOST_DIR=""; MUNIN_VLLM_MODE="${serve:-single}" munin_load_model_env "$src" || exit 1
    local tok_dir="$MUNIN_ROOT/data/models/tokenizer-$MODEL_SLUG"
    local state="$INSTANCES_DIR/$name"
    # A dry run renders into a scratch dir so nothing under /opt/munin is touched.
    [ "$DRY_RUN" = "1" ] && state=$(mktemp -d) && echo "  [dry-run] state dir -> $state"
    echo "[instance] '$name' <- $MODEL_SLUG ($MODEL_NAME) vllm=:$vllm_port api=:$api_port corpus=$corpus"
    munin_model_env_summary | sed 's/^/  /'

    # checkpoint
    if [ ! -f "$MODEL_PATH/config.json" ]; then
        local excl="" g; for g in $HF_EXCLUDE; do excl="$excl --exclude $g"; done
        if [ "$do_download" = "1" ]; then
            run "$DEFAULT_VLLM_VENV/bin/hf download $MODEL_ID ${MODEL_REVISION:+--revision $MODEL_REVISION} --local-dir $MODEL_PATH $excl"
        else
            echo "[ERROR] checkpoint missing: $MODEL_PATH (re-run with --download)"; exit 1
        fi
    fi
    # Same overlay as `model activate`: an instance used to serve the quant's
    # own tokenizer code, so trial arms could differ in more than weights.
    apply_model_overlay || exit 1
    if [ "$corpus" = "shadow" ]; then
        local n
        for c in papers_shadow papers_chunks_shadow; do
            n=$(curl -sf "http://127.0.0.1:6333/collections/$c" 2>/dev/null \
                | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["points_count"])' 2>/dev/null || echo "")
            if [ -z "$n" ] || [ "$n" = "0" ]; then
                echo "[ERROR] shadow corpus: collection $c missing or empty. Build both first"
                echo "        (snapshot-recover + removed_dois delete; RESULTS.md 2026-09-15 recipe)."
                exit 1
            fi
            echo "  shadow collection $c: $n points"
        done
    fi

    run "install -d -m 0755 $state $INSTANCES_DIR"
    run "install -d -m 0755 $tok_dir"
    # tokenizer for THIS model, never production's dir
    # TOKENIZER_FILE (profile key) names the tokenizers-library file, as for
    # `model activate`: Qwen4 checkpoints keep it in tokenizer-compat/, and an
    # instance without it budgeted tokens at len/4 (2026-12-15 quant trial).
    local tok_src="$MODEL_PATH/${TOKENIZER_FILE:-tokenizer.json}"
    [ -f "$tok_src" ] || { echo "[ERROR] tokenizer missing: $tok_src"; exit 1; }
    run "install -m 0644 $tok_src $tok_dir/tokenizer.json"
    for f in tokenizer_config.json special_tokens_map.json; do
        [ -f "$MODEL_PATH/$f" ] && run "install -m 0644 $MODEL_PATH/$f $tok_dir/$f"
    done
    echo "[OK] tokenizer -> $tok_dir ($(sha256sum "$tok_src" | cut -c1-12))"

    # vLLM: own job, another instance's, or one already running elsewhere
    local job_out=""
    # A name used before may carry another setup's leftovers.
    run "rm -f $state/vllm_url $state/serve $state/vllm_of"
    [ -z "$vllm_url" ] || echo "$vllm_url" > "$state/vllm_url"
    [ -z "$serve" ] || echo "$serve" > "$state/serve"
    if [ -n "$vllm_of" ]; then
        [ -f "$INSTANCES_DIR/$vllm_of/vllm_port" ] || { echo "[ERROR] no instance '$vllm_of' to share vLLM with"; exit 1; }
        vllm_port=$(cat "$INSTANCES_DIR/$vllm_of/vllm_port")
        [ "$(cat "$INSTANCES_DIR/$vllm_of/model_name" 2>/dev/null)" = "$MODEL_NAME" ] \
            || { echo "[ERROR] instance '$vllm_of' serves $(cat "$INSTANCES_DIR/$vllm_of/model_name"), not $MODEL_NAME"; exit 1; }
        run "echo $vllm_of > $state/vllm_of"
        echo "[instance] sharing vLLM of '$vllm_of' on :$vllm_port"
    elif [ -n "$vllm_url" ]; then
        run "install -m 0644 $src $MODEL_PROFILES_DST/$MODEL_SLUG.env"
        run "rm -f $state/job_id $state/job_out"
        if [ "$DRY_RUN" != "1" ]; then
            curl -sf --max-time 5 "$vllm_url/health" > /dev/null 2>&1 || { echo "[ERROR] no vLLM answers at $vllm_url"; exit 1; }
        fi
        echo "[instance] using the vLLM at $vllm_url"
    else
        if curl -sf --max-time 3 "http://127.0.0.1:$vllm_port/health" > /dev/null 2>&1; then
            echo "[ERROR] something already answers on :$vllm_port"; exit 1
        fi
        local jobname="vllm-inst-$name"
        if squeue -h -n "$jobname" -o %i | grep -q .; then
            echo "[ERROR] SLURM job $jobname already exists: $(squeue -h -n "$jobname" -o '%i %T')"; exit 1
        fi
        echo "[instance] sbatch $INSTANCE_SCRIPT as $jobname (gpu:batch:1) ..."
        local export_vars="ALL,MUNIN_MODEL_PROFILE=$MODEL_PROFILES_DST/$MODEL_SLUG.env,INSTANCE_NAME=$name,INSTANCE_PORT=$vllm_port,INSTANCE_STATE_DIR=$state,TOKENIZER_HOST_DIR=$tok_dir"
        [ -n "$gpu_util" ] && export_vars="$export_vars,INSTANCE_GPU_UTIL=$gpu_util"
        [ -n "$max_seqs" ] && export_vars="$export_vars,INSTANCE_MAX_NUM_SEQS=$max_seqs"
        local time_arg=()
        [ -n "$time_limit" ] && time_arg=(--time="$time_limit")
        run "install -m 0644 $src $MODEL_PROFILES_DST/$MODEL_SLUG.env"
        if [ "$DRY_RUN" = "1" ]; then
            echo "  [dry-run] sbatch --job-name=$jobname ${time_arg[*]} --export=$export_vars $INSTANCE_SCRIPT"
        else
            local jid
            jid=$(sbatch --parsable --job-name="$jobname" "${time_arg[@]}" --export="$export_vars" "$INSTANCE_SCRIPT") \
                || { echo "[ERROR] sbatch failed"; exit 1; }
            echo "$jid" > "$state/job_id"
            job_out="/opt/munin/logs/vllm-inst-$jobname-$jid.out"
            echo "[instance] job $jid submitted; log $job_out"
            echo "[instance] waiting for vLLM on :$vllm_port (up to 20 min) ..."
            local i
            for i in $(seq 1 240); do
                if curl -sf --max-time 3 "http://127.0.0.1:$vllm_port/health" > /dev/null 2>&1; then break; fi
                if ! squeue -h -j "$jid" -o %T | grep -q .; then
                    echo "[ERROR] job $jid left the queue before vLLM answered; see $job_out"
                    tail -30 "$job_out" 2>/dev/null; exit 1
                fi
                sleep 5
            done
            curl -sf --max-time 3 "http://127.0.0.1:$vllm_port/health" > /dev/null 2>&1 \
                || { echo "[ERROR] vLLM not healthy after 20 min; see $job_out"; exit 1; }
        fi
    fi
    echo "$vllm_port" > "$state/vllm_port"; echo "$api_port" > "$state/api_port"
    echo "$MODEL_NAME" > "$state/model_name"; echo "$MODEL_PROFILES_DST/$MODEL_SLUG.env" > "$state/profile"
    echo "$corpus" > "$state/corpus"; echo "$tok_dir" > "$state/tokenizer_dir"
    [ -n "$job_out" ] && echo "$job_out" > "$state/job_out"
    # Feature flags survive `instance refresh` (re-rendered from this file).
    if [ ${#extra_env[@]} -gt 0 ]; then printf '%s\n' "${extra_env[@]}" > "$state/extra_env"; else rm -f "$state/extra_env"; fi

    # retrieval container
    instance_render_compose "$name" "$api_port" "$vllm_port" "$tok_dir" "$corpus" "$state/compose.yml"
    check_compose_project || exit 1
    echo "[instance] docker compose up retrieval-$name (:$api_port) ..."
    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] compose up -d --no-deps retrieval-$name with $state/compose.yml"; cat "$state/compose.yml"
    else
        instance_compose "$name" up -d --no-deps "retrieval-$name" || exit 1
        local i
        for i in $(seq 1 90); do
            curl -sf --max-time 2 "http://127.0.0.1:$api_port/health" > /dev/null 2>&1 && break; sleep 2
        done
    fi
    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] would run: deploy.sh instance gates $name"; rm -rf "$state"; return 0
    fi
    deploy_instance_gates "$name"
}

deploy_instance_gates() {
    local name=$1
    local state="$INSTANCES_DIR/$name"   # two lines: `local a=$1 b="$a"` expands b before a is set
    [ -f "$state/profile" ] || { echo "[ERROR] no instance '$name'"; exit 1; }
    # shellcheck disable=SC1090
    source "$MODEL_ENV_SH"
    local serve; serve=$(cat "$state/serve" 2>/dev/null || true)
    TOKENIZER_HOST_DIR=$(cat "$state/tokenizer_dir"); MUNIN_VLLM_MODE="${serve:-single}" munin_load_model_env "$(cat "$state/profile")" || exit 1
    local vllm_port api_port vllm_url job_out=""
    vllm_port=$(cat "$state/vllm_port"); api_port=$(cat "$state/api_port")
    vllm_url=$(cat "$state/vllm_url" 2>/dev/null || echo "http://127.0.0.1:$vllm_port")
    [ -f "$state/job_out" ] && job_out=$(cat "$state/job_out")
    [ -z "$job_out" ] && [ -f "$state/vllm_of" ] && [ -f "$INSTANCES_DIR/$(cat "$state/vllm_of")/job_out" ] \
        && job_out=$(cat "$INSTANCES_DIR/$(cat "$state/vllm_of")/job_out")
    # compose diff: exactly the intended keys
    echo "[instance] compose diff vs production (env keys that differ):"
    local diffkeys
    diffkeys=$(instance_compose "$name" config 2>/dev/null | python3 -c '
import sys, yaml
name = sys.argv[1]
d = yaml.safe_load(sys.stdin)["services"]
def env(svc):
    e = d[svc].get("environment") or {}
    return e if isinstance(e, dict) else dict(kv.split("=", 1) for kv in e)
p, i = env("retrieval"), env("retrieval-" + name)
keys = sorted(k for k in set(p) | set(i) if p.get(k) != i.get(k))
print(" ".join(keys))
pv = {m["target"]: m["source"] for m in d["retrieval"].get("volumes", [])}
iv = {m["target"]: m["source"] for m in d["retrieval-" + name].get("volumes", [])}
print("MOUNTS:" + " ".join(sorted(t for t in set(pv) | set(iv) if pv.get(t) != iv.get(t))))
' "$name" 2>/dev/null) || diffkeys="(compose config failed)"
    echo "  $diffkeys"
    local allowed="VLLM_URL VLLM_MODEL_NAME LLM_THINKING_MODE LLM_REASONING_EFFORT LLM_THINKING_BUDGET SAMPLING_DEFAULT SAMPLING_CODE MUNIN_INSTANCE PAPERS_COLLECTION CHUNKS_COLLECTION"
    # the window of a --serve instance (may differ from what production has now)
    [ -s "$state/serve" ] && allowed="$allowed VLLM_MAX_MODEL_LEN VLLM_MAX_CONTEXT VLLM_MAX_NUM_SEQS VLLM_SERVE_PROFILE"
    # plus the instance's own feature flags (instance up --env)
    [ -s "$state/extra_env" ] && allowed="$allowed $(cut -d= -f1 "$state/extra_env" | tr '\n' ' ')"
    local k bad=""
    for k in $(printf '%s' "$diffkeys" | head -1); do
        case " $allowed " in *" $k "*) ;; *) bad="$bad $k" ;; esac
    done
    if [ -n "$bad" ]; then echo "[FAIL] unexpected env differences:$bad"; [ "$DRY_RUN" = "1" ] || exit 1; fi
    [ "$DRY_RUN" = "1" ] && return 0
    # The instance's retrieval extends production's, so it inherits the
    # MUNIN_GATEWAY_TOKEN guard; the tool_call gate sends an identity header
    # and needs the token. sudo drops the caller's env, so read it here
    # (environment only, never argv), as `verify` does.
    local gw_token
    gw_token=$(clusterenv_get MUNIN_GATEWAY_TOKEN | tr -d '"')
    MUNIN_GATEWAY_TOKEN="$gw_token" python3 "$GATES_PY" --vllm "$vllm_url" --api "http://127.0.0.1:$api_port" \
        --model "$MODEL_NAME" --thinking-mode "$LLM_THINKING_MODE" --reasoning-effort "$LLM_REASONING_EFFORT" \
        --max-num-seqs "${INSTANCE_MAX_NUM_SEQS:-$VLLM_MAX_NUM_SEQS}" --max-model-len "$VLLM_MAX_MODEL_LEN" \
        ${job_out:+--job-out "$job_out"} --tokenizer "$TOKENIZER_HOST_DIR/tokenizer.json" --checkpoint "$MODEL_PATH/${TOKENIZER_FILE:-tokenizer.json}" \
        --out "$state/gates.json" || { echo "[FAIL] gates failed for instance '$name' (see $state/gates.json)"; exit 1; }
    echo "[OK] instance '$name' is up and gated: vLLM $vllm_url, API :$api_port, $MODEL_NAME"
}

deploy_instance_refresh() {
    # Recreate an instance's retrieval container (new image or profile) without
    # touching its vLLM job, then re-run the gates.
    local name=$1
    local state="$INSTANCES_DIR/$name"
    [ -f "$state/profile" ] || { echo "[ERROR] no instance '$name'"; exit 1; }
    # shellcheck disable=SC1090
    source "$MODEL_ENV_SH"
    if instance_vllm_job_gone "$state"; then
        echo "[ERROR] the vLLM job of '$name' ($(cat "$state/job_id")) is no longer running (time limit,"
        echo "        cancelled or crashed; see $(cat "$state/job_out" 2>/dev/null || echo /opt/munin/logs))."
        echo "        Start it again: sudo $0 instance up $(basename "$(cat "$state/profile")" .env) --name $name"
        exit 1
    fi
    TOKENIZER_HOST_DIR=$(cat "$state/tokenizer_dir"); MUNIN_VLLM_MODE=$(cat "$state/serve" 2>/dev/null || echo single) \
        munin_load_model_env "$(cat "$state/profile")" || exit 1
    instance_render_compose "$name" "$(cat "$state/api_port")" "$(cat "$state/vllm_port")" \
        "$(cat "$state/tokenizer_dir")" "$(cat "$state/corpus")" "$state/compose.yml"
    check_compose_project || exit 1
    echo "[instance] recreating retrieval-$name on the current image ..."
    run "install -m 0644 $REPO_DIR/docker/docker-compose.yml $MUNIN_DOCKER/docker-compose.yml"
    instance_compose "$name" up -d --force-recreate --no-deps "retrieval-$name" || exit 1
    local i
    for i in $(seq 1 90); do
        curl -sf --max-time 2 "http://127.0.0.1:$(cat "$state/api_port")/health" > /dev/null 2>&1 && break; sleep 2
    done
    deploy_instance_gates "$name"
}

deploy_instance_down() {
    local name=$1
    local state="$INSTANCES_DIR/$name"   # two lines: `local a=$1 b="$a"` expands b before a is set
    [ -d "$state" ] || { echo "[ERROR] no instance '$name'"; exit 1; }
    echo "[instance] down '$name' ..."
    run "docker rm -f munin-retrieval-$name 2>/dev/null || true"
    if [ -f "$state/job_id" ]; then
        local jid; jid=$(cat "$state/job_id")
        # refuse if another instance still shares this vLLM
        local other
        for other in "$INSTANCES_DIR"/*/vllm_of; do
            [ -f "$other" ] && [ "$(cat "$other")" = "$name" ] && [ -f "$(dirname "$other")/api_port" ] \
                && docker ps --format '{{.Names}}' | grep -q "^munin-retrieval-$(basename "$(dirname "$other")")$" \
                && { echo "[ERROR] instance '$(basename "$(dirname "$other")")' still uses this vLLM; down it first"; exit 1; }
        done
        run "scancel $jid || true"
        run "rm -f $state/job_id"
    fi
    run "echo offline > $state/status"
    echo "[OK] instance '$name' down (state kept in $state; remove the dir to forget it)"
}

deploy_instance_ls() {
    [ -d "$INSTANCES_DIR" ] || { echo "(no instances)"; return 0; }
    printf "%-12s %-16s %-6s %-6s %-8s %-10s %-10s %s\n" NAME MODEL VLLM API CORPUS JOB CONTAINER STATUS
    local d name jid jstate cstate
    for d in "$INSTANCES_DIR"/*/; do
        [ -f "$d/profile" ] || continue
        name=$(basename "$d")
        jid=$(cat "$d/job_id" 2>/dev/null || cat "$d/vllm_of" 2>/dev/null | sed 's/^/via:/')
        jstate=""; [ -n "$jid" ] && [ "${jid#via:}" = "$jid" ] && jstate=$(squeue -h -j "$jid" -o '%T, %L left' 2>/dev/null)
        cstate=$(docker inspect -f '{{.State.Health.Status}}' "munin-retrieval-$name" 2>/dev/null || echo "absent")
        printf "%-12s %-16s %-6s %-6s %-8s %-10s %-10s %s\n" "$name" "$(cat "$d/model_name")" \
            "$(cat "$d/vllm_port")" "$(cat "$d/api_port")" "$(cat "$d/corpus" 2>/dev/null)" \
            "${jid:-none}${jstate:+ ($jstate)}" "$cstate" "$(cat "$d/status" 2>/dev/null || echo "")"
    done
}

deploy_instance() {
    local sub=${MODEL_ARGS[0]:-}
    case "$sub" in
        up)
            [ -n "${MODEL_ARGS[1]:-}" ] || { echo "Usage: sudo $0 instance up <slug> --name <n> [flags]"; exit 1; }
            deploy_instance_up "${MODEL_ARGS[@]:1}" ;;
        down)  [ -n "${MODEL_ARGS[1]:-}" ] || { echo "Usage: sudo $0 instance down <n>"; exit 1; }
               deploy_instance_down "${MODEL_ARGS[1]}" ;;
        gates) [ -n "${MODEL_ARGS[1]:-}" ] || { echo "Usage: sudo $0 instance gates <n>"; exit 1; }
               deploy_instance_gates "${MODEL_ARGS[1]}" ;;
        extend) [ -n "${MODEL_ARGS[2]:-}" ] || { echo "Usage: sudo $0 instance extend <n> <time, e.g. 14-00:00:00>"; exit 1; }
               deploy_instance_extend "${MODEL_ARGS[1]}" "${MODEL_ARGS[2]}" ;;
        refresh) [ -n "${MODEL_ARGS[1]:-}" ] || { echo "Usage: sudo $0 instance refresh <n>"; exit 1; }
               deploy_instance_refresh "${MODEL_ARGS[1]}" ;;
        logs)  [ -n "${MODEL_ARGS[1]:-}" ] || { echo "Usage: sudo $0 instance logs <n> [docker logs args]"; exit 1; }
               docker logs "${MODEL_ARGS[@]:2}" "munin-retrieval-${MODEL_ARGS[1]}" ;;
        ls)    deploy_instance_ls ;;
        *) echo "Usage: sudo $0 instance {up <slug> --name <n> [--vllm-port P] [--api-port P] [--corpus live|shadow] [--vllm <n> | --vllm-url URL [--serve tp2]] [--gpu-util U] [--max-seqs N] [--time T] [--download] | extend <n> <time> | refresh <n> | down <n> | gates <n> | logs <n> | ls}"; exit 1 ;;
    esac
}

# ------------------------------------------------------------------------------
# sudoers: let the operator account drive the backbone lifecycle unattended
# ------------------------------------------------------------------------------
deploy_sudoers() {
    local operator=${MUNIN_OPERATOR:-${SUDO_USER:-}}
    if [ -z "$operator" ] || [ "$operator" = "root" ]; then
        echo "[ERROR] set MUNIN_OPERATOR=<login> (the account that runs the benchmark driver)"
        exit 1
    fi
    id "$operator" > /dev/null 2>&1 || { echo "[ERROR] no such user: $operator"; exit 1; }
    need_file "$REPO_DIR/config/sudoers.d/munin-operator.template"
    local tmp; tmp=$(mktemp)
    sed -e "s#@REPO_DIR@#$REPO_DIR#g" -e "s#@OPERATOR@#$operator#g" \
        "$REPO_DIR/config/sudoers.d/munin-operator.template" > "$tmp"
    echo "[sudoers] Rendered for operator '$operator':"
    grep -v '^#' "$tmp" | sed 's/^/    /'
    if ! visudo -cf "$tmp" > /dev/null; then
        echo "[ERROR] rendered sudoers file does not validate; nothing installed"; rm -f "$tmp"; exit 1
    fi
    run "install -m 0440 -o root -g root $tmp /etc/sudoers.d/munin-operator"
    rm -f "$tmp"
    echo "[OK] sudoers -> /etc/sudoers.d/munin-operator (remove with: sudo rm /etc/sudoers.d/munin-operator)"
    echo "     Test as $operator:  sudo -n $REPO_DIR/deploy.sh model status"
    deploy_sudoers_jobs
}

deploy_verify() {
    echo "[verify] Smoke-testing retrieval endpoints..."

    if [ "$DRY_RUN" = "1" ]; then
        echo "  [dry-run] would poll $RETRIEVAL_BASE/health until 200, then curl /api/status + /api/personas"
        echo "  [dry-run] would assert paper_space == $EXPECTED_PAPER_ENCODER/$EXPECTED_PAPERS_COLLECTION with matching dims"
        echo "  [dry-run] would probe /api/research/jobs for the deep research router"
        echo "  [dry-run] would compare KB_GATE_TOKEN fingerprint against the VPS (METRICS_VPS_SSH)"
        echo "  [dry-run] would compare deployed vLLM scripts in $CLUSTER_SCRIPTS against the repo"
        return 0
    fi

    # 1. Wait for /health (up to ~30s) so we don't race container startup.
    local attempt=0
    local ready=0
    while [ $attempt -lt 30 ]; do
        if curl -fsS -o /dev/null -m 2 "$RETRIEVAL_BASE/health"; then
            ready=1
            break
        fi
        attempt=$((attempt + 1))
        sleep 1
    done
    if [ $ready -eq 0 ]; then
        echo "[FAIL] /health did not respond within 30s"
        echo "       docker logs --tail 200 munin-retrieval"
        return 1
    fi
    echo "  [OK] /health responding (after ${attempt}s)"

    # 2. /api/status - must return HTTP 200 and contain a 'vllm' key.
    local status_body
    status_body=$(curl -fsS -m 5 "$RETRIEVAL_BASE/api/status" 2>/dev/null || true)
    if [ -z "$status_body" ]; then
        echo "[FAIL] /api/status returned no body"
        return 1
    fi
    if ! python3 -c "import json,sys; d=json.loads(sys.argv[1]); assert 'vllm' in d and 'services' in d" "$status_body" 2>/dev/null; then
        echo "[FAIL] /api/status response missing vllm/services keys"
        echo "       body: $status_body"
        return 1
    fi
    local vllm_state
    vllm_state=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['vllm'].get('status','?'))" "$status_body")
    echo "  [OK] /api/status - vllm=$vllm_state"

    # 2b. Paper vector space. The encoder and the collection are a pair, and
    #     the pairing lives in cluster.env, not in git - so a host that lost
    #     (or never had) those keys used to come up quietly on the retired
    #     SPECTER stack. Retrieval refuses to boot on a dimension mismatch;
    #     this additionally FAILS the deploy when the live pairing is not the
    #     expected production one, so a rollback can never be silent.
    check_paper_space "$status_body" || return 1

    # 3. /api/personas - must return 200 with a non-empty personas array.
    local personas_body
    # With MUNIN_GATEWAY_TOKEN set, retrieval refuses identity headers that
    # do not carry it (gateway_token_guard.py), so verify sends it too.
    local gw_token gw_hdr=()
    gw_token=$(clusterenv_get MUNIN_GATEWAY_TOKEN | tr -d '"')
    [ -n "$gw_token" ] && gw_hdr=(-H "X-Munin-Gateway-Token: $gw_token")
    personas_body=$(curl -fsS -m 5 "${gw_hdr[@]}" -H "X-Munin-Email: $VERIFY_EMAIL" "$RETRIEVAL_BASE/api/personas" 2>/dev/null || true)
    if [ -z "$personas_body" ]; then
        echo "[FAIL] /api/personas returned no body"
        return 1
    fi
    local persona_count
    persona_count=$(python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(len(d.get('personas',[])))" "$personas_body" 2>/dev/null || echo 0)
    if [ "$persona_count" = "0" ]; then
        echo "[FAIL] /api/personas returned empty list - check /opt/munin/personas mount"
        return 1
    fi
    local persona_ids
    persona_ids=$(python3 -c "import json,sys; print(','.join(p['id'] for p in json.loads(sys.argv[1])['personas']))" "$personas_body")
    echo "  [OK] /api/personas - $persona_count loaded ($persona_ids)"

    # 4. /api/research/jobs - the in-process Deep Research router must be
    #    mounted. Cheap to break (it is included by one line in main.py) and
    #    invisible until a user starts a report, so probe it here.
    local research_code
    research_code=$(curl -s -o /dev/null -w '%{http_code}' -m 5 \
        "${gw_hdr[@]}" -H "X-Munin-Email: $VERIFY_EMAIL" "$RETRIEVAL_BASE/api/research/jobs" \
        2>/dev/null || true)
    if [ "$research_code" = "200" ]; then
        echo "  [OK] /api/research/jobs - deep research router mounted"
    else
        echo "[FAIL] /api/research/jobs returned $research_code (expected 200)"
        echo "       The in-chat Deep Research feature is down."
        return 1
    fi

    # 5. KB_GATE_TOKEN must match the VPS or the admin Metrics tab breaks.
    #    Warning-only: never fails the deploy.
    check_kb_token_sync

    # 6. Deployed vLLM scripts must match the repo, or restarts run stale
    #    launch scripts. Warning-only: never fails the deploy.
    check_vllm_scripts_sync

    echo "[OK] verify - all smoke tests passed"
}

# ------------------------------------------------------------------------------
# measure: before and after for any git ref (REVIEW-LOOP-PLAN.md 10e, step 3)
# ------------------------------------------------------------------------------
# Builds the ref's backend/retrieval into munin-retrieval:measure-<sha> (never
# :latest), starts it as munin-retrieval-measure next to production with the
# ref's config/skills mounted over production's, pointed at production's vLLM,
# replays the chosen userfail cases on both (munin_review measure), and removes
# the copy. Advisory: nothing is merged, deployed or blocked by the result.
deploy_measure() {
    local ref="" cases="" runs=3 port=8083 tests=0 drop=0
    ref=${MODEL_ARGS[0]:-}
    [ -n "$ref" ] && [ "${ref#--}" = "$ref" ] || { echo "Usage: sudo $0 measure <git ref> --cases <ids|categories|review|all> [--runs N] [--port P] [--tests] [--drop-image]"; exit 1; }
    local i=1
    while [ $i -lt ${#MODEL_ARGS[@]} ]; do
        case "${MODEL_ARGS[$i]}" in
            --cases) cases=${MODEL_ARGS[$((i+1))]}; i=$((i+2)) ;;
            --runs) runs=${MODEL_ARGS[$((i+1))]}; i=$((i+2)) ;;
            --port) port=${MODEL_ARGS[$((i+1))]}; i=$((i+2)) ;;
            --tests) tests=1; i=$((i+1)) ;;
            --drop-image) drop=1; i=$((i+1)) ;;
            *) echo "[ERROR] measure: unknown flag ${MODEL_ARGS[$i]}"; exit 1 ;;
        esac
    done
    [ -n "$cases" ] || { echo "[ERROR] measure needs --cases (ids, categories, review or all)"; exit 1; }
    [[ "$runs" =~ ^[1-9][0-9]?$ ]] || { echo "[ERROR] --runs: 1-99"; exit 1; }
    [[ "$port" =~ ^[0-9]+$ ]] && [ "$port" != 8080 ] || { echo "[ERROR] --port: a free port, not 8080"; exit 1; }
    local now_min
    now_min=$(( 10#$(date +%H) * 60 + 10#$(date +%M) ))
    if [ $now_min -ge 90 ] && [ $now_min -lt 360 ]; then
        echo "[ERROR] vLLM is stopped 01:30-06:00; measure outside that window."; exit 1
    fi

    local top sha name=measure work img
    top="$(cd "$REPO_DIR/.." && pwd)"
    sha=$(git -c safe.directory='*' -C "$top" rev-parse --short=12 "$ref^{commit}" 2>/dev/null) \
        || { echo "[ERROR] '$ref' is not a commit in $top"; exit 1; }
    img="${MUNIN_PREFIX:-munin}-retrieval:measure-$sha"
    work="$INSTANCES_DIR/$name"
    echo "[measure] $ref = $sha -> $img, copy on :$port, cases: $cases, $runs runs per arm"
    check_compose_project || exit 1
    if curl -sf --max-time 3 "http://127.0.0.1:$port/health" > /dev/null 2>&1; then
        echo "[ERROR] something already answers on :$port (a measure still running? docker rm -f munin-retrieval-$name)"; exit 1
    fi

    # the ref's source, exactly as committed
    run "rm -rf $work/src && install -d -m 0755 $work/src"
    run "git -c safe.directory='*' -C $top archive $sha backend/retrieval backend/config/skills | tar -x -C $work/src"
    if [ "$DRY_RUN" = "1" ] || ! docker image inspect "$img" > /dev/null 2>&1; then
        echo "[measure] building $img ..."
        run "docker build -q -t $img $work/src/backend/retrieval > /dev/null"
    else
        echo "[measure] $img already built"
    fi
    if [ "$tests" = "1" ]; then
        echo "[measure] retrieval tests inside $img (advisory) ..."
        run "timeout 1200 docker run --rm --network none --entrypoint python $img -m pytest -q -p no:cacheprovider tests/ 2>&1 | tail -5 || true"
    fi

    # the copy: production's retrieval service with only these keys changed.
    # Values compose substitutes from the shell (model profile, context window)
    # are taken from the running production container, so the copy matches it
    # even when production was started by the vLLM scripts with other values.
    load_model_env
    local kv k prod="${MUNIN_PREFIX:-munin}-retrieval"
    while IFS= read -r kv; do
        k=${kv%%=*}
        [ -n "$k" ] && grep -q "\${$k[:}]" "$MUNIN_DOCKER/docker-compose.yml" && export "$kv"
    done < <(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$prod" 2>/dev/null || true)
    local rendered
    rendered=$(mktemp)
    {
        echo "# Rendered by deploy.sh measure on $(date -u +%Y-%m-%dT%H:%M:%SZ) for $ref ($sha). Do not edit."
        echo "services:"
        echo "  retrieval-$name:"
        echo "    extends:"
        echo "      file: docker-compose.yml"
        echo "      service: retrieval"
        echo "    container_name: ${MUNIN_PREFIX:-munin}-retrieval-$name"
        echo "    image: $img"
        echo "    build: !reset null"
        echo "    restart: \"no\""
        echo "    ports: !override"
        echo "      - \"127.0.0.1:$port:8080\""
        echo "    volumes:"
        echo "      - $work/src/backend/config/skills:/app/config/skills:ro"
        echo "    environment:"
        echo "      - MUNIN_INSTANCE=$name"
        echo "    profiles:"
        echo "      - rag"
    } > "$rendered"
    if [ "$DRY_RUN" = "1" ]; then
        cat "$rendered"; rm -f "$rendered"
        echo "  [dry-run] compose up retrieval-$name, munin_review measure, compose rm"; return 0
    fi
    install -m 0644 "$rendered" "$work/compose.yml"; rm -f "$rendered"

    local cname="${MUNIN_PREFIX:-munin}-retrieval-$name" rc=0
    # always take the copy down again, also on Ctrl-C
    trap "instance_compose $name rm -sf retrieval-$name > /dev/null 2>&1 || true" EXIT
    instance_compose "$name" up -d --no-deps "retrieval-$name" || exit 1
    echo "[measure] waiting for the copy on :$port ..."
    for i in $(seq 1 60); do
        curl -sf --max-time 3 "http://127.0.0.1:$port/health" > /dev/null 2>&1 && break
        sleep 3
    done
    curl -sf --max-time 3 "http://127.0.0.1:$port/health" > /dev/null 2>&1 \
        || { echo "[ERROR] the copy did not come up"; docker logs --tail 30 "$cname"; exit 1; }
    # the copy must differ from production only by image, port and MUNIN_INSTANCE
    local envdiff
    envdiff=$(diff <(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "${MUNIN_PREFIX:-munin}-retrieval" | grep -v '^MUNIN_INSTANCE=' | sort) \
                   <(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$cname" | grep -v '^MUNIN_INSTANCE=' | sort) \
              | grep '^[<>]' | cut -d= -f1 | sort -u | tr '\n' ' ' || true)
    if [ -n "$envdiff" ]; then
        echo "[WARN] environment differs from production in: $envdiff"
        echo "       (an env change on the branch, or production was started with other settings)"
    fi

    (cd "$MUNIN_ROOT/services/review" && venv/bin/python -m munin_review measure \
        --b "http://127.0.0.1:$port" --b-container "$cname" --cases "$cases" --runs "$runs" \
        --label "$ref-$sha" --ref "$sha") || rc=$?
    instance_compose "$name" rm -sf "retrieval-$name" > /dev/null 2>&1 || true
    trap - EXIT
    [ "$drop" = "1" ] && docker image rm "$img" > /dev/null 2>&1 || true
    echo "[measure] copy removed$([ "$drop" = "1" ] && echo ", image dropped" || echo "; image $img kept (--drop-image to remove)")"
    return $rc
}

# ------------------------------------------------------------------------------
# Main
# ------------------------------------------------------------------------------
need_root

# Keys the compose file and units need from cluster.env. Compose refuses to
# start without MUNIN_DOMAIN, NEO4J_PASSWORD and SEARXNG_SECRET; this says so
# before anything is touched rather than halfway through. MUNIN_CLUSTER_NAME is
# required here (not in compose) because the system prompt names the cluster:
# leaving it unset on a running deployment would silently change the prompt.
REQUIRED_CLUSTER_KEYS="MUNIN_DOMAIN MUNIN_CLUSTER_NAME NEO4J_PASSWORD SEARXNG_SECRET"

preflight_cluster_env() {
    if [ ! -r "$HUGIN_ENV" ]; then
        echo "[WARN] cannot read $HUGIN_ENV (not root?); skipping the env preflight"
        return 0
    fi
    local k missing=""
    for k in $REQUIRED_CLUSTER_KEYS; do
        [ -n "$(clusterenv_get "$k")" ] || missing="$missing $k"
    done
    [ -z "$missing" ] && return 0
    echo "[ERROR] $HUGIN_ENV is missing:$missing"
    echo "        See backend/config/munin.env.template for what each one means."
    [ "$DRY_RUN" = "1" ] && { echo "        (dry run: continuing to show the plan)"; return 0; }
    exit 1
}

# Without the corpus pack, docker compose must read no-corpus.yml as well, or the
# Sci-Hub code gets into the image and the paper pipeline is mounted. The line is in
# cluster.env, so that a `docker compose` typed by hand in $MUNIN_DOCKER has it too.
preflight_no_corpus() {
    has_corpus && return 0
    case ":$(clusterenv_get COMPOSE_FILE):" in *:no-corpus.yml:*) return 0 ;; esac
    echo "[ERROR] MUNIN_PACKS in $HUGIN_ENV has no corpus. Then it also needs this line:"
    echo "        COMPOSE_FILE=docker-compose.yml:no-corpus.yml"
    [ "$DRY_RUN" = "1" ] && { echo "        (dry run: continuing to show the plan)"; return 0; }
    exit 1
}

case "$MODE" in
    all|compose|retrieval|searxng|sandbox|voice|monitoring|fallback|knowledge|pipeline|instance|measure)
        preflight_cluster_env
        preflight_no_corpus ;;
esac

case "$MODE" in
    dirs)         deploy_dirs ;;
    compose)      deploy_compose ;;
    personas)     deploy_personas ;;
    agents)       deploy_agents ;;
    models)       deploy_models ;;
    vllm)         deploy_vllm ;;
    maintenance)  deploy_maintenance ;;
    tunnel)       deploy_tunnel ;;
    jump-tunnel)  deploy_jump_tunnel ;;
    knowledge)    deploy_knowledge ;;
    nightly-tests) deploy_nightly_tests ;;
    review)       deploy_review ;;
    jobs)         deploy_jobs ;;
    jobs-key)     deploy_jobs_key ;;
    munin-code)   deploy_munin_code ;;
    measure)      deploy_measure ;;
    pipeline)     deploy_pipeline ;;
    searxng)      deploy_searxng ;;
    sandbox)      deploy_sandbox ;;
    voice)        deploy_voice ;;
    guard)        deploy_guard ;;
    monitoring)   deploy_monitoring ;;
    fallback)     deploy_fallback ;;
    retrieval)    deploy_retrieval ;;
    verify)       deploy_verify ;;
    model)        deploy_model ;;
    sudoers)      deploy_sudoers ;;
    instance)     deploy_instance ;;
    all)
        deploy_dirs
        deploy_compose
        deploy_personas
        deploy_agents
        deploy_models        # bge-large must exist before retrieval starts,
                             # else the container pulls it from HuggingFace
        deploy_vllm
        deploy_maintenance
        deploy_tunnel
        deploy_knowledge
        deploy_pipeline
        deploy_searxng
        deploy_sandbox       # must be up before retrieval starts since
                             # retrieval depends_on sandbox in the compose
        deploy_retrieval     # ends with deploy_verify
        ;;
    *)
        echo "[ERROR] Unknown mode: $MODE"
        echo "Modes: all dirs compose personas agents models vllm model instance measure sudoers maintenance tunnel knowledge nightly-tests review jobs jobs-key munin-code pipeline retrieval sandbox voice guard searxng monitoring fallback verify"
        exit 1
        ;;
esac

echo ""
echo "=============================================="
[ "$DRY_RUN" = "1" ] && echo "Dry run complete - no changes were made." || echo "Done."
echo "=============================================="
