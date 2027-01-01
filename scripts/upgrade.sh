#!/usr/bin/env bash
# ==============================================================================
# Munin: upgrade a docker compose install to the version in this checkout
# ==============================================================================
# Get the new version first, then run this from anywhere:
#
#   git fetch --tags && git checkout v1.1.0
#   scripts/upgrade.sh
#
# It builds the images, stops the services that write, backs up the databases,
# moves data that older versions stored differently, and starts everything
# again. Running it twice is safe: the second run finds nothing to move.
#
# What it moves: up to v1.0.0, chats, uploads, API keys and usage were stored
# under each person's e-mail address. Since v1.1.0 they are stored under the
# account's number. Without this step people see an empty account.
#
# Split install: run it on the FRONTEND machine first. It writes
# munin-user-map.json (addresses and account numbers, so keep it private). Copy
# that file to the backend machine and run there:
#
#   scripts/upgrade.sh --user-map munin-user-map.json
#
# Embedded mode (docs/EMBEDDING.md): the same command. There is no login
# service then and nothing to move; the gateway's database, which holds the
# application's users, is backed up.
#
# Options:
#   --dry-run          show what would move; builds, stops and changes nothing
#   --user-map FILE    backend machine of a split install: the frontend's map
#   --skip-unmapped    backend machine: go on although data is stored under
#                      addresses and there is no map (it stays where it is)
#   --yes              do not ask before stopping services
#   -h, --help
# ==============================================================================
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
CONVERGE="$ROOT/backend/scripts/maintenance/converge_emails.py"
MAP_OUT="$ROOT/munin-user-map.json"
DRY=0 YES=0 USER_MAP="" SKIP_UNMAPPED=0

usage() { sed -n '3,34p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
die()   { echo "upgrade: $*" >&2; exit 1; }
say()   { echo; echo "==> $*"; }

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        --yes) YES=1 ;;
        --skip-unmapped) SKIP_UNMAPPED=1 ;;
        --user-map) [ $# -gt 1 ] || die "--user-map needs a file"; USER_MAP=$2; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown option $1 (see --help)" ;;
    esac
    shift
done

cd "$ROOT"
[ -f .env ] || die "no .env in $ROOT. This upgrades an install made with scripts/configure.sh; for a new one see INSTALL.md."
if [ -n "$USER_MAP" ]; then
    USER_MAP=$(realpath -e -- "$USER_MAP" 2>/dev/null) || die "the --user-map file does not exist"
fi

VERSION=$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' backend/retrieval/version.py)
export MUNIN_VERSION="$VERSION"   # images.yml needs it; ignored otherwise
SERVICES=$(docker compose config --services) || die "docker compose cannot read this configuration"
has() { grep -qx -- "$1" <<<"$SERVICES"; }
FRONT=0 BACK=0 EMBEDDED=0
if has munin-auth && has api-gateway; then FRONT=1; fi
# Embedded mode: the gateway without a login service (frontend/embedded.yml).
if has api-gateway && ! has munin-auth; then EMBEDDED=1; fi
if [ "$FRONT" = 1 ] && grep -Eiq "^MUNIN_EMBEDDED=[\"']?(1|true|yes|on)[\"']?[[:space:]]*$" .env; then
    die "MUNIN_EMBEDDED is set, but COMPOSE_FILE in .env lacks frontend/embedded.yml.
Add it at the end (:frontend/embedded.yml). Without it this would start Munin's own login and web server.
See docs/EMBEDDING.md."
fi
if has retrieval; then BACK=1; fi
[ "$FRONT$BACK$EMBEDDED" != 000 ] || die "neither the frontend nor the backend is part of this configuration (COMPOSE_FILE, COMPOSE_PROFILES in .env)"
[ "$FRONT" = 0 ] || [ -z "$USER_MAP" ] || die "--user-map is for a backend without the frontend; here the map comes from the login service"

# A throwaway container of a service, with its volumes and environment but not
# its server. The move script comes in by mount, so an old image can run it.
WORK=$(mktemp -d); MAP="$WORK/map.json"
in_service() {   # <service> <shell command>
    local svc=$1; shift
    local mounts=(-v "$CONVERGE:/upgrade/converge.py:ro")
    if [ -s "$MAP" ]; then mounts+=(-v "$MAP:/upgrade/map.json:ro"); fi
    docker compose run --rm --no-deps -T "${mounts[@]}" "$svc" sh -c "$*" </dev/null
}
AUTH_DB='${DB_PATH:-/data/db/sessions.db}'
GATEWAY_DB='${DB_PATH:-/data/gateway.db}'
CHATS_DB='${CHATS_DB_PATH:-/data/chats.db}'
DOCS_DIR='${USER_DOCS_DIR:-/data/user_docs}'
MOVE='python3 /upgrade/converge.py'

STOPPED=0
finish() {
    local rc=$?
    rm -rf "$WORK"
    if [ "$rc" != 0 ] && [ "$STOPPED" = 1 ]; then
        cat >&2 <<EOF

upgrade: FAILED, and the services are stopped. Nothing was deleted. Each
database was backed up next to itself (*.pre-upgrade-*, *.pre-converge-*).
Fix the error above and run scripts/upgrade.sh again: it continues where it
stopped.
EOF
    fi
    exit "$rc"
}
trap finish EXIT

say "Munin $VERSION: $([ $FRONT = 1 ] && echo -n 'frontend ')$([ $EMBEDDED = 1 ] && echo -n 'gateway (embedded mode) ')$([ $BACK = 1 ] && echo -n 'backend')"

# Images first: a failed build must not leave the services stopped.
if grep -Eq '^COMPOSE_FILE=.*images\.yml' .env; then
    # Ready-made images follow the checkout: .env keeps the version for later
    # plain `docker compose` commands.
    [[ "$VERSION" != *-dev ]] || die "there are no ready-made images for $VERSION. Check out a release tag, or take images.yml out of COMPOSE_FILE to build here."
    if [ "$DRY" = 0 ]; then
        say "Fetching images"
        docker compose pull --ignore-buildable
        sed -i -e '/^MUNIN_VERSION=/d' -e '$a\' .env   # $a\ ends the last line
        echo "MUNIN_VERSION=$VERSION" >> .env
    fi
fi
if [ "$DRY" = 0 ]; then
    say "Building images"
    docker compose build
fi
# The new gateway does not start with a setting it refuses, for example a path for
# Munin that an earlier configure.sh still took. Asked while the old one runs.
if [ "$DRY" = 0 ] && [ "$EMBEDDED" = 1 ]; then
    in_service api-gateway "python3 -c 'import os, host_login
try: host_login.load(os.environ)
except ValueError as e: raise SystemExit(e)'" || die "the new gateway would not start with the settings in .env, see above. Nothing was stopped.
Correct them and run scripts/upgrade.sh again. See docs/EMBEDDING.md, step 1."
fi

# ---- who is who ----------------------------------------------------------------
umask 077
# The map is mounted into containers that may not run as this user, so it is
# readable inside a folder that is not.
read_accounts() {
    rm -f "$MAP"
    in_service munin-auth "$MOVE plan \"$AUTH_DB\" --to-user-key" > "$WORK/map.new"
    python3 -c 'import json,sys; m=json.load(open(sys.argv[1])); assert isinstance(m, dict)' "$WORK/map.new" \
        || die "the login service did not return an account map"
    mv "$WORK/map.new" "$MAP"; chmod 644 "$MAP"
}
if [ "$FRONT" = 1 ]; then
    read_accounts
elif [ -n "$USER_MAP" ]; then
    cp -- "$USER_MAP" "$MAP"; chmod 644 "$MAP"
elif [ "$BACK" = 1 ]; then
    left=$(in_service retrieval "$MOVE pending \"$CHATS_DB\"")
    [[ "$left" =~ ^[0-9]+$ ]] || die "could not read the chat database"
    if [ "$left" -gt 0 ] && [ "$SKIP_UNMAPPED" = 0 ]; then
        die "$left user(s) still have data stored under an e-mail address.
Run scripts/upgrade.sh on the frontend machine first, copy its munin-user-map.json
here, and run: scripts/upgrade.sh --user-map munin-user-map.json
(Only scripts or benchmarks use this backend? Then --skip-unmapped.)"
    fi
fi

move_all() {   # <"" | --apply>
    [ -s "$MAP" ] || { echo "nothing to move"; return 0; }
    if [ "$FRONT" = 1 ]; then
        in_service api-gateway "$MOVE gateway \"$GATEWAY_DB\" --map /upgrade/map.json $1"
    fi
    if [ "$BACK" = 1 ]; then
        in_service retrieval "$MOVE chats \"$CHATS_DB\" --map /upgrade/map.json $1"
        in_service retrieval "$MOVE files \"$DOCS_DIR\" --map /upgrade/map.json $1"
        in_service retrieval "$MOVE qdrant --map /upgrade/map.json $1"
    fi
}

if [ "$DRY" = 1 ]; then
    say "Dry run: what would move (counts only)"
    move_all ""
    say "Nothing was changed."
    exit 0
fi

if [ "$YES" = 0 ]; then
    [ -t 0 ] || die "not a terminal: pass --yes to go on without asking"
    read -r -p "Stop the Munin services for a few minutes and upgrade? [y/N] " a
    [[ "$a" =~ ^[Yy] ]] || { echo "Nothing was changed."; exit 0; }
fi

# ---- stop the writers, back up, move -------------------------------------------
say "Stopping the services that write"
STOPPED=1
stop=()
for s in caddy api-gateway hook-service munin-auth retrieval; do if has "$s"; then stop+=("$s"); fi; done
docker compose stop "${stop[@]}"

backup_db() {   # <service> <database>
    in_service "$1" "python3 -c 'import sqlite3, sys, time
src = sqlite3.connect(sys.argv[1])
name = sys.argv[1] + time.strftime(\".pre-upgrade-%Y%m%dT%H%M%SZ\", time.gmtime())
dst = sqlite3.connect(name); src.backup(dst); dst.close(); print(name)' \"$2\""
}
if [ "$EMBEDDED" = 1 ]; then
    say "Backing up the gateway's database"
    backup_db api-gateway "$GATEWAY_DB"
fi
if [ "$FRONT" = 1 ]; then
    say "Backing up the login database"
    backup_db munin-auth "$AUTH_DB"
    read_accounts   # again, now that nobody can change it
    # The new columns have to exist before the move fills them.
    in_service api-gateway "python3 -c 'import main; main.init_db()'"
fi
if [ "$BACK" = 1 ] && has qdrant; then
    docker compose up -d --no-build qdrant
    in_service retrieval "python3 -c 'import os, time, urllib.request
url = \"http://%s:%s/readyz\" % (os.environ.get(\"QDRANT_HOST\", \"qdrant\"), os.environ.get(\"QDRANT_PORT\", \"6333\"))
for i in range(60):
    try:
        urllib.request.urlopen(url, timeout=5); break
    except OSError:
        time.sleep(2)
else:
    raise SystemExit(\"Qdrant did not become ready\")'"
fi
say "Moving data to account numbers"
move_all --apply

# ---- start ---------------------------------------------------------------------
say "Starting"
docker compose up -d
STOPPED=0

if [ "$FRONT" = 1 ] && [ "$BACK" = 0 ]; then
    cp "$MAP" "$MAP_OUT" && chmod 600 "$MAP_OUT"
    cat <<EOF

Frontend upgraded. Now the backend machine:
  1. Copy $MAP_OUT there. It lists addresses: keep it private and
     delete it on both machines afterwards.
  2. Check out the same version there and run
     scripts/upgrade.sh --user-map munin-user-map.json
Until then people can keep working; nothing they write is lost.
EOF
else
    say "Done. Munin $VERSION is starting; INSTALL.md section 6 shows how to check it."
fi
# An installation from before the gateway served the page has no profile for it.
if [ "$EMBEDDED" = 1 ] && ! has webui-build; then
    cat <<EOF

WARNING: nothing here builds Munin's page, so people would only read that it is
not ready yet. Add webui to COMPOSE_PROFILES in .env, then run
docker compose up -d --build webui-build
(Not needed if you put the build into frontend/static/chat yourself.)
EOF
fi
