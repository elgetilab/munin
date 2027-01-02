#!/usr/bin/env bash
# Refuse to publish an image that contains what must not leave this repo's
# machines, and write the licences of everything in it.
#
#   backend/scripts/ci/check_image.sh <image> <report file>
#
# Refused: secrets and private keys, seed files with people's names, model
# weights, the paper crawler, proprietary packages. Runs without a network.
set -euo pipefail
IMAGE=$1 REPORT=$2
in_image() { docker run --rm -i --network none --user 0 --entrypoint "$1" "$IMAGE" "${@:2}"; }

in_image sh -s > "$REPORT" <<'SH'
echo "# Python packages"
command -v python3 >/dev/null && python3 - <<'PY'
import importlib.metadata as m
for d in sorted(m.distributions(), key=lambda d: (d.metadata["Name"] or "").lower()):
    md = d.metadata
    lic = md.get("License-Expression") or "; ".join(
        c.split(" :: ")[-1] for c in (md.get_all("Classifier") or []) if c.startswith("License")) \
        or (md.get("License") or "").split("\n")[0][:80] or "not stated"
    print(f"{md['Name']} {md['Version']} | {lic}")
PY
echo; echo "# Debian packages (licence texts: /usr/share/doc/<package>/copyright in the image)"
command -v dpkg-query >/dev/null && dpkg-query -W -f '${Package} ${Version} | source ${source:Package} ${source:Version}\n'
true
SH

bad=$(in_image sh -s <<'SH'
find / -xdev \( -path /proc -o -path /sys -o -path /usr/share/doc \) -prune -o -type f \( \
    -name '.env' -o -name '*.env' -o -name 'id_rsa*' -o -name 'id_ed25519*' -o -name 'credentials.json' \
    -o -name 'whitelist.csv' -o -name 'contributors.yml' -o -name 'quotas.yml' -o -name 'munin-*map.json' \
    -o -name '*.safetensors' -o -name '*.gguf' -o -name 'pytorch_model*.bin' \
    -o -name 'paper_crawler.py' -o -name 'crawler_scihub.py' \
    -o -name 'chats.db*' -o -name 'gateway.db*' -o -name 'sessions.db*' \) -print 2>/dev/null
grep -rlE -e '-----BEGIN ([A-Z]+ )?PRIVATE KEY-----' /app /root /home /opt 2>/dev/null | grep -v -e '/tests/' -e 'site-packages'
true
SH
)
bad+=$'\n'$(grep -iE '^nvidia-|\| .*(proprietary)' "$REPORT" | sed 's/^/proprietary: /' || true)
if [ -n "${bad//[$'\n ']/}" ]; then
    printf '%s must not be published:\n%s\n' "$IMAGE" "$bad" >&2
    exit 1
fi
echo "$IMAGE: ok, $(grep -c ' | ' "$REPORT") packages listed in $REPORT"
