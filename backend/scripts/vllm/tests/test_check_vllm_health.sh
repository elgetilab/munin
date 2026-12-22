#!/bin/bash
# Incident dedup + recovery for check-vllm-health.sh, with curl, scontrol,
# squeue, wall and hostname stubbed on PATH and every state path in a temp dir.
# Nothing here touches the network, /opt or the real cluster.env.
#
# Usage: bash backend/scripts/vllm/tests/test_check_vllm_health.sh
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
SCRIPT="$HERE/../check-vllm-health.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/state" "$T/log"

# curl: a POST records its body in posts.txt; anything else is the health
# probe, which succeeds iff $T/healthy exists. The probe prints models.json
# (vLLM) or system.json (/api/system) when the test wrote one.
cat > "$T/bin/curl" <<STUB
#!/bin/bash
post=0; body=""; url=""
while [ \$# -gt 0 ]; do
    case "\$1" in
        -X) [ "\$2" = POST ] && post=1; shift ;;
        -d) body="\$2"; shift ;;
        -H|--max-time) shift ;;
        -*) ;;
        *) url="\$1" ;;
    esac
    shift
done
if [ \$post = 1 ]; then
    [ -f "$T/post_fails" ] && exit 22
    printf '%s\n' "\$body" >> "$T/posts.txt"; exit 0
fi
[ -f "$T/healthy" ] || exit 7
case "\$url" in
    */v1/models) [ -f "$T/models.json" ] && cat "$T/models.json" ;;
    */api/system) [ -f "$T/system.json" ] && cat "$T/system.json" ;;
esac
exit 0
STUB
cat > "$T/bin/scontrol" <<STUB
#!/bin/bash
echo "NodeName=hugin State=\$(cat "$T/node_state")"
STUB
printf '#!/bin/bash\ncat "%s/jobs" 2>/dev/null\n' "$T" > "$T/bin/squeue"
printf '#!/bin/bash\ncat >/dev/null\n' > "$T/bin/wall"
printf '#!/bin/bash\necho testhost\n' > "$T/bin/hostname"
# schedule-vllm.sh: records the call. With $T/job_survives the submitted job
# shows up in squeue; without it the job "dies at once" (queue stays empty).
# With $T/start_fails it exits 1 with a reason line, like the env check.
cat > "$T/bin/schedule-vllm.sh" <<STUB
#!/bin/bash
echo "schedule \$*" >> "$T/schedule.txt"
if [ -f "$T/start_fails" ]; then
    echo "2026-12-22 06:00:00: ERROR: /x/cluster.env has a shell syntax error (line 178); the vLLM job would die on start. Not submitting."
    exit 1
fi
[ -f "$T/job_survives" ] && echo "124 PENDING" > "$T/jobs"
echo "2026-12-22 06:00:00: vLLM service started (Job ID: 124)"
STUB
chmod +x "$T/bin/"*
echo 'MUNIN_ALERT_WEBHOOK=https://discord.com/api/webhooks/0/test-token' > "$T/cluster.env"

FAIL=0
run() {
    PATH="$T/bin:$PATH" \
    VLLM_HEALTH_LOG_DIR="$T/log" VLLM_HEALTH_STATE_DIR="$T/state" \
    VLLM_HEALTH_CLUSTER_ENV="$T/cluster.env" \
    VLLM_HEALTH_SCHEDULE_VLLM="$T/bin/schedule-vllm.sh" \
    VLLM_HEALTH_RETRIEVAL_WINDOW_CMD="cat '$T/window'" \
    VLLM_HEALTH_HOUR=12 VLLM_HEALTH_SETTLE=0 MUNIN_ALERT_FORMAT="" \
        bash "$SCRIPT" "$@" >/dev/null 2>&1
}
posts() { [ -f "$T/posts.txt" ] && wc -l < "$T/posts.txt" || echo 0; }
check() {  # check NAME CONDITION...
    local name="$1"; shift
    if "$@"; then echo "ok   $name"; else echo "FAIL $name"; FAIL=1; fi
}
last_post_has() { tail -1 "$T/posts.txt" | grep -q "$1"; }

# 1. First failure (node DOWN, so no restart attempt) opens an incident and posts.
echo "DOWN+DRAIN" > "$T/node_state"
run
check "first failure posts once"          [ "$(posts)" -eq 1 ]
check "post is a Discord content payload" last_post_has '^{"content":"\[munin/testhost\] vLLM is down AND'
check "incident file opened"              grep -q ' node_down$' "$T/state/vllm-health.incident"

# 2. Same failure an hour later: logged, not posted.
run
check "repeat failure is silent"          [ "$(posts)" -eq 1 ]
check "repeat is still logged"            grep -q 'ALERT (repeat' "$T/log/vllm-health.log"

# 3. Dry run against the open incident: no POST, state untouched.
cp "$T/state/vllm-health.incident" "$T/inc.before"
touch "$T/healthy"
run --dry-run
check "dry-run recovery does not POST"    [ "$(posts)" -eq 1 ]
check "dry-run leaves the incident open"  cmp -s "$T/inc.before" "$T/state/vllm-health.incident"
check "dry-run logs the recovery"         grep -q '\[dry-run\] vLLM recovered after' "$T/log/vllm-health.log"

# 4. Recovery: one "recovered after N min" post, incident closed.
# Backdate the start so the duration is non-trivial.
echo "$(( $(date +%s) - 1500 )) node_down" > "$T/state/vllm-health.incident"
run
check "recovery posts once"               [ "$(posts)" -eq 2 ]
check "recovery names the duration"       last_post_has 'recovered after 25 min'
check "incident file closed"              [ ! -f "$T/state/vllm-health.incident" ]

# 5. Healthy again: quiet.
run
check "healthy after recovery is quiet"   [ "$(posts)" -eq 2 ]

# 6. A class change inside one incident posts again (new information):
# restart submitted, then a stuck job.
rm -f "$T/healthy"
echo "IDLE" > "$T/node_state"
touch "$T/job_survives"
run
rm -f "$T/job_survives"
check "restart path posts"                [ "$(posts)" -eq 3 ]
check "surviving job is restart_submitted" grep -q ' restart_submitted$' "$T/state/vllm-health.incident"
check "post names the surviving job"      last_post_has 'job 124 PENDING still there'
check "restart was submitted"             grep -q 'schedule start' "$T/schedule.txt"
echo "123 PENDING" > "$T/jobs"
run
check "class change posts again"          [ "$(posts)" -eq 4 ]
check "class change names the old class"  last_post_has 'was: restart_submitted'
run
check "same class after change is silent" [ "$(posts)" -eq 4 ]

# 7. A failed POST is not "already notified": the next run posts again.
rm -f "$T/state/vllm-health.incident" "$T/jobs"
echo "DOWN" > "$T/node_state"
touch "$T/post_fails"
run
check "failed POST records unsent"        grep -q ' unsent$' "$T/state/vllm-health.incident"
rm -f "$T/post_fails"
run
check "next run retries the alert"        [ "$(posts)" -eq 5 ]
check "retry does not claim a class"      bash -c "! tail -1 '$T/posts.txt' | grep -q 'was:'"
check "retry then records the class"      grep -q ' node_down$' "$T/state/vllm-health.incident"

# 8. Placeholder webhook: never POSTs.
rm -f "$T/state/vllm-health.incident" "$T/jobs"
echo 'MUNIN_ALERT_WEBHOOK=https://ntfy.sh/your-topic' > "$T/cluster.env"
echo "DOWN" > "$T/node_state"
run
check "placeholder webhook never POSTs"   [ "$(posts)" -eq 5 ]

# 8b. A restart job that dies at once: restart_died, posted once, and the
# cooldown runs that follow stay in that class (no alternating posts).
rm -f "$T/state/vllm-health.incident" "$T/state/vllm-health-restart.stamp" "$T/jobs"
echo 'MUNIN_ALERT_WEBHOOK=https://discord.com/api/webhooks/0/test-token' > "$T/cluster.env"
echo "IDLE" > "$T/node_state"
run
check "dead job: restart was attempted"   [ "$(grep -c 'schedule start' "$T/schedule.txt")" -eq 2 ]
check "dead job: incident restart_died"   grep -q ' restart_died$' "$T/state/vllm-health.incident"
check "dead job: posted once"             [ "$(posts)" -eq 6 ]
check "dead job: post says it died"       last_post_has 'gone from the queue 0s later'
run
check "dead job: cooldown stays silent"   [ "$(posts)" -eq 6 ]
check "dead job: class kept in cooldown"  grep -q ' restart_died$' "$T/state/vllm-health.incident"
check "dead job: no second submit"        [ "$(grep -c 'schedule start' "$T/schedule.txt")" -eq 2 ]

# 8c. schedule-vllm.sh refuses (cluster.env check): restart_failed with its reason.
rm -f "$T/state/vllm-health.incident" "$T/state/vllm-health-restart.stamp" "$T/jobs"
touch "$T/start_fails"
run
rm -f "$T/start_fails"
check "refused start: restart_failed"     grep -q ' restart_failed$' "$T/state/vllm-health.incident"
check "refused start: reason in the post" last_post_has 'Reason: ERROR: /x/cluster.env has a shell syntax error (line 178)'
check "refused start: no timestamp in it" bash -c "! tail -1 '$T/posts.txt' | grep -q 'Reason: 2026-'"
check "refused start: reason in the log"  grep -q 'shell syntax error (line 178)' "$T/log/vllm-health.log"
rm -f "$T/state/vllm-health.incident" "$T/state/vllm-health-restart.stamp"

# 9. Outside the serving window nothing is probed or posted.
VLLM_HEALTH_HOUR=3 run
check "outside window is a no-op"         [ "$(posts)" -eq 8 ]

# 10. Drift: /api/system and the retrieval window against vLLM. Warnings only.
rm -f "$T/state/vllm-health.incident"
touch "$T/healthy"
echo '{"data":[{"id":"m1","owned_by":"vllm","max_model_len":262144}]}' > "$T/models.json"
echo '{"backbone":{"served_name":"m1","context_window":262144},"serving":{"served_model":"m1"}}' > "$T/system.json"
echo 262144 > "$T/window"
: > "$T/log/vllm-health.log"
run; rc=$?
check "drift: matching facts log no warning"   bash -c "! grep -q 'drift' '$T/log/vllm-health.log'"
check "drift: healthy run still exits 0"      [ "$rc" -eq 0 ]
echo '{"backbone":{"served_name":"m0","context_window":65536}}' > "$T/system.json"
echo 65536 > "$T/window"
run; rc=$?
check "drift: stale window is warned"         grep -q 'WARNING: drift: /api/system context_window=65536' "$T/log/vllm-health.log"
check "drift: other model is warned"          grep -q 'WARNING: drift: active profile is m0' "$T/log/vllm-health.log"
check "drift: missing serving is warned"      grep -q 'WARNING: drift: /api/system has no serving' "$T/log/vllm-health.log"
check "drift: retrieval window is warned"     grep -q 'WARNING: drift: retrieval trims to VLLM_MAX_MODEL_LEN=65536' "$T/log/vllm-health.log"
check "drift: never fails the run"           [ "$rc" -eq 0 ]
check "drift: never posts an alert"           [ "$(posts)" -eq 8 ]
# Standby answering under the primary's id (no max_model_len): no verdict.
echo '{"data":[{"id":"m1","owned_by":"munin","root":"claude-haiku-5-5"}]}' > "$T/models.json"
: > "$T/log/vllm-health.log"
run
check "drift: failover answer is ignored"     bash -c "! grep -q 'drift' '$T/log/vllm-health.log'"
: > "$T/log/vllm-health.log"
VLLM_HEALTH_HOUR=3 run
check "drift: quiet in the nightly window"    bash -c "! grep -q 'drift' '$T/log/vllm-health.log'"

[ $FAIL = 0 ] && echo "PASS" || { echo "FAILED"; tail -30 "$T/log/vllm-health.log"; }
exit $FAIL
