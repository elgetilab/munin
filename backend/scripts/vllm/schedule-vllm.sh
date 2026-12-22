#!/bin/bash
# ==============================================================================
# VLLM SERVICE SCHEDULER
# ==============================================================================
# Starts/stops the vLLM service as a SLURM job
# Called by cron:
#   - 6:00 AM: start
#   - 2:00 AM: stop (frees GPU for batch jobs)
#
# Usage: ./schedule-vllm.sh [start [single|tp2]|stop|status|enable-24x7|disable-24x7|service-hours]
#
# SERVICE HOURS. Every action except status rewrites
# /opt/munin/config/service-hours.env from the cron lines (ALWAYS_ON,
# WINDOW_STOP, WINDOW_START, TZ). Retrieval reads it for /api/system, so the
# docs say whether chat runs 24/7. `service-hours` only rewrites the file.
#
# PROFILES (added 2026-08-25). Two SBATCH scripts serve the same model:
#   single  start-vllm-service.sh      1 GPU,  window/seqs from the model profile
#   tp2     start-vllm-service-tp2.sh  2 GPUs, the profile's *_TP2 window/seqs
# `start tp2` PERSISTS the choice, so the 6am cron brings the same profile back
# up rather than silently reverting. Before this existed the scheduler matched
# only the job name "vllm-service" while the TP=2 script is named
# "vllm-service-tp2", so a hand-started TP=2 job was INVISIBLE to it: the 2am
# stop found nothing and left both GPUs held all night (blocking every batch
# job), and the 6am start then queued a single-GPU job behind it that took over
# at 64k/2 seqs whenever the TP=2 job finally hit its walltime.
# ==============================================================================

ACTION=${1:-status}
LOG_DIR="${VLLM_SCHEDULE_LOG_DIR:-/var/log/cluster-admin}"
LOG_FILE="$LOG_DIR/vllm-schedule.log"
TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')
# BOTH job names, or a TP=2 job is invisible to stop/status/start. squeue -n
# takes a comma-separated list.
VLLM_JOB_NAMES="vllm-service,vllm-service-tp2"
VLLM_USER="root"  # Or create dedicated llm-service user
SCRIPT_DIR="/opt/cluster/scripts/llm"
# Which profile the 6am cron should bring back. Survives reboots; defaults to
# `single` when absent so a cluster that never opted in behaves exactly as before.
PROFILE_FILE="${VLLM_PROFILE_FILE:-/opt/munin/logs/vllm_profile}"
CRON_FILE="${VLLM_CRON_FILE:-/etc/cron.d/hugin-cluster}"
SERVICE_HOURS_FILE="${MUNIN_SERVICE_HOURS_FILE:-/opt/munin/config/service-hours.env}"
# The vLLM job scripts source this file. A shell syntax error in it kills every
# job within a second, so `start` checks it first (see check_cluster_env).
CLUSTER_ENV="${VLLM_CLUSTER_ENV:-/opt/hugin/config/cluster.env}"

# Ensure log directory exists
mkdir -p "$LOG_DIR"

log() {
    echo "$TIMESTAMP: $1" | tee -a "$LOG_FILE"
}

get_vllm_job_id() {
    squeue -n "$VLLM_JOB_NAMES" -h -o "%i" 2>/dev/null | head -1
}

get_vllm_job_name() {
    squeue -n "$VLLM_JOB_NAMES" -h -o "%j" 2>/dev/null | head -1
}

get_profile() {
    local p
    p=$(cat "$PROFILE_FILE" 2>/dev/null | tr -d '[:space:]')
    case "$p" in
        tp2|single) echo "$p" ;;
        *)          echo "single" ;;
    esac
}

set_profile() {
    mkdir -p "$(dirname "$PROFILE_FILE")" 2>/dev/null
    echo "$1" > "$PROFILE_FILE"
}

script_for_profile() {
    case "$1" in
        tp2) echo "$SCRIPT_DIR/start-vllm-service-tp2.sh" ;;
        *)   echo "$SCRIPT_DIR/start-vllm-service.sh" ;;
    esac
}

is_24x7() {
    # 24x7 mode is active when the cron stop line is commented out
    grep -q '^#.*schedule-vllm\.sh stop' "$CRON_FILE" 2>/dev/null
}

# HH:MM of the cron line for $1 (start|stop), commented out or not.
cron_time() {
    [ -r "$CRON_FILE" ] || return 0
    sed -nE "s/^#?[[:space:]]*([0-9]{1,2})[[:space:]]+([0-9]{1,2})[[:space:]].*schedule-vllm\.sh $1([[:space:]].*)?$/\2 \1/p" \
        "$CRON_FILE" | head -1 | { read -r h m && printf '%02d:%02d' "$((10#$h))" "$((10#$m))"; }
}

host_tz() {
    [ -n "${MUNIN_SERVICE_TZ:-}" ] && { echo "$MUNIN_SERVICE_TZ"; return; }
    if [ -r /etc/timezone ]; then
        tr -d '[:space:]' < /etc/timezone
    else
        readlink -f /etc/localtime 2>/dev/null | sed -n 's|.*/zoneinfo/||p'
    fi
}

# service-hours.env for retrieval's /api/system. Unknown (no cron file) is
# ALWAYS_ON= so the docs say nothing rather than something wrong. Written to a
# temp file and moved, so a reader never sees half a file. Never fatal.
write_service_hours() {
    local always="" stop start tz dir tmp
    if [ -f "$CRON_FILE" ]; then
        if is_24x7; then always=1; else always=0; fi
    fi
    stop=$(cron_time stop); start=$(cron_time start)
    tz=$(host_tz)
    dir=$(dirname "$SERVICE_HOURS_FILE")
    [ -d "$dir" ] || return 0
    tmp=$(mktemp "$dir/.service-hours.XXXXXX" 2>/dev/null) || return 0
    {
        echo "# Written by schedule-vllm.sh $(date -Iseconds). Read by retrieval /api/system."
        echo "ALWAYS_ON=$always"
        echo "WINDOW_STOP=${stop:-02:00}"
        echo "WINDOW_START=${start:-06:00}"
        echo "TZ=$tz"
    } > "$tmp" && chmod 0644 "$tmp" && mv -f "$tmp" "$SERVICE_HOURS_FILE" || rm -f "$tmp"
}

# Refuse to submit when cluster.env would not parse. On 2026-12-22 a line with
# an unquoted value (`X=Name <addr>`, fine in a docker .env, a syntax error in
# bash) made every vLLM job exit within a second from 06:00 to 09:25, while
# this script kept logging "started". Only line numbers are logged: bash's own
# message can quote part of a value, and the file holds secrets. A file this
# user cannot read (a non-root run) is skipped with a note, not refused.
check_cluster_env() {
    [ -e "$CLUSTER_ENV" ] || return 0
    if [ ! -r "$CLUSTER_ENV" ]; then
        log "NOTE: cannot read $CLUSTER_ENV as $(id -un); syntax check skipped"
        return 0
    fi
    local lines
    if ! lines=$(bash -n "$CLUSTER_ENV" 2>&1); then
        lines=$(printf '%s\n' "$lines" | grep -oE 'line [0-9]+' | sort -u -t' ' -k2,2n | paste -sd, -)
        log "ERROR: $CLUSTER_ENV has a shell syntax error (${lines:-line unknown}); the vLLM job would die on start. Not submitting. Quote the value (KEY='value'), then check with: bash -n $CLUSTER_ENV"
        return 1
    fi
}

case "$ACTION" in
    start|stop|service-hours) write_service_hours ;;
esac

case "$ACTION" in
    service-hours)
        cat "$SERVICE_HOURS_FILE" 2>/dev/null
        ;;

    start)
        # `start tp2` / `start single` sets the profile AND persists it; a bare
        # `start` (what cron runs) reuses whatever was last chosen.
        case "${2:-}" in
            tp2|single) set_profile "$2" ;;
            "")         ;;
            *)          echo "Unknown profile '${2}'. Use: single | tp2"; exit 1 ;;
        esac
        PROFILE=$(get_profile)
        VLLM_SCRIPT=$(script_for_profile "$PROFILE")
        log "Starting vLLM service (profile: $PROFILE)..."

        # Check if already running (EITHER profile)
        JOB_ID=$(get_vllm_job_id)
        if [ -n "$JOB_ID" ]; then
            log "vLLM service already running (Job ID: $JOB_ID, $(get_vllm_job_name))"
            exit 0
        fi

        # Check if vLLM script exists
        if [ ! -f "$VLLM_SCRIPT" ]; then
            log "ERROR: vLLM script not found: $VLLM_SCRIPT"
            log "Phase 2 (Munin) may not be installed yet"
            exit 1
        fi

        check_cluster_env || exit 1

        # Submit job
        JOB_ID=$(sbatch --parsable "$VLLM_SCRIPT" 2>/dev/null)
        if [ -n "$JOB_ID" ]; then
            log "vLLM service started (Job ID: $JOB_ID)"
        else
            log "ERROR: Failed to start vLLM service"
            exit 1
        fi
        ;;

    stop)
        log "Stopping vLLM service..."

        JOB_ID=$(get_vllm_job_id)
        if [ -z "$JOB_ID" ]; then
            log "vLLM service is not running"
            exit 0
        fi

        # Cancel job
        scancel "$JOB_ID" 2>/dev/null
        # Wait for the job to leave the queue (COMPLETING lasts ~30 s while
        # vLLM frees the GPUs). Without this, `stop && start tp2` saw the old
        # job still listed and skipped the start (2026-12-08).
        for _ in $(seq 1 60); do
            squeue -h -j "$JOB_ID" 2>/dev/null | grep -q . || break
            sleep 2
        done
        if squeue -h -j "$JOB_ID" 2>/dev/null | grep -q .; then
            log "WARNING: job $JOB_ID still in the queue after 120 s"
        fi
        log "vLLM service stopped (Job ID: $JOB_ID)"
        ;;

    status)
        JOB_ID=$(get_vllm_job_id)
        if [ -n "$JOB_ID" ]; then
            echo "vLLM service is RUNNING (Job ID: $JOB_ID, job: $(get_vllm_job_name))"
            squeue -j "$JOB_ID" 2>/dev/null
        else
            echo "vLLM service is NOT RUNNING"
        fi
        echo "Profile on next start: $(get_profile)  (from $PROFILE_FILE)"
        if is_24x7; then
            echo "Mode: 24/7 (cron scheduling disabled)"
        else
            echo "Mode: scheduled (6am - 2am)"
        fi
        ;;

    enable-24x7)
        log "Enabling 24/7 mode..."

        if [ ! -f "$CRON_FILE" ]; then
            log "ERROR: Cron file not found: $CRON_FILE"
            exit 1
        fi

        # Comment out the vLLM start/stop cron lines
        sed -i 's|^\(0 6 .*schedule-vllm\.sh start\)|#\1|' "$CRON_FILE"
        sed -i 's|^\(0 2 .*schedule-vllm\.sh stop\)|#\1|' "$CRON_FILE"

        write_service_hours
        log "24/7 mode enabled - cron start/stop disabled"

        # Start if not already running
        JOB_ID=$(get_vllm_job_id)
        if [ -z "$JOB_ID" ]; then
            log "vLLM not running, starting now..."
            exec "$0" start
        else
            log "vLLM already running (Job ID: $JOB_ID)"
        fi
        ;;

    disable-24x7)
        log "Disabling 24/7 mode..."

        if [ ! -f "$CRON_FILE" ]; then
            log "ERROR: Cron file not found: $CRON_FILE"
            exit 1
        fi

        # Uncomment the vLLM start/stop cron lines
        sed -i 's|^#\(0 6 .*schedule-vllm\.sh start\)|\1|' "$CRON_FILE"
        sed -i 's|^#\(0 2 .*schedule-vllm\.sh stop\)|\1|' "$CRON_FILE"

        write_service_hours
        log "24/7 mode disabled - cron scheduling restored (6am - 2am)"
        ;;

    *)
        echo "Usage: $0 [start [single|tp2]|stop|status|enable-24x7|disable-24x7|service-hours]"
        exit 1
        ;;
esac
