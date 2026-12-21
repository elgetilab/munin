#!/usr/bin/env bash
# SSH jump accounts on the VPS for the few people with a cluster account, so
# they reach sleipnir without the university VPN (design: Hugin repo,
# docs/MUNIN-JOBS-CLUSTER.md section 6).
#
#   sudo bash jump-users.sh [--dry-run] [--prune] <keys-dir>
#
# <keys-dir> holds one <name>.pub per person (one or more public keys each),
# where <name> is their sleipnir user: the same directory the Hugin repo's
# `deploy.sh jump` reads (config/access/jump-keys/), so one list feeds both
# ends. Each file becomes the VPS account jump-<name>: no password, no shell, group
# ssh-jump, and it may only forward to 127.0.0.1:2222, where hugin's Munin
# tunnel (-R 127.0.0.1:2222:10.77.77.2:2222) leads to sleipnir's sshd.
# Two layers: the key options in authorized_keys, and a Match Group block.
# The keys file and the home are root-owned, so a person cannot change them.
# --prune removes jump-* accounts whose key file is gone.
# Idempotent; checks the sshd config with `sshd -t` before reloading, and
# restores the old files if the check fails.
set -euo pipefail

DRY=0; PRUNE=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY=1; shift ;;
        --prune) PRUNE=1; shift ;;
        -h|--help) sed -n '2,21p' "$0"; exit 0 ;;
        *) break ;;
    esac
done
KEYS_DIR="${1:?usage: jump-users.sh [--dry-run] [--prune] <keys-dir>}"
[[ -d "$KEYS_DIR" ]] || { echo "no such directory: $KEYS_DIR" >&2; exit 1; }
[[ $EUID -eq 0 || $DRY -eq 1 ]] || { echo "run with sudo (or --dry-run)" >&2; exit 1; }

TARGET="127.0.0.1:2222"
GROUP="ssh-jump"
MATCH_CONF="/etc/ssh/sshd_config.d/50-munin-jump.conf"
HARDENING="/etc/ssh/sshd_config.d/99-munin-hardening.conf"
OPTS="restrict,port-forwarding,permitopen=\"$TARGET\""
KEY_RE='^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,3}( [^[:cntrl:]]*)?$'

run() { if [[ $DRY -eq 1 ]]; then echo "  would: $*"; else "$@"; fi; }

# ── keys ────────────────────────────────────────────────────────────────────
declare -A WANT=()
shopt -s nullglob
for f in "$KEYS_DIR"/*.pub; do
    name="$(basename "$f" .pub)"
    # Same rules as the Hugin repo's scripts/access/jump-port.sh (sleipnir's
    # end), so both ends accept exactly the same files. 27 characters at most,
    # because the VPS account adds "jump-" and Linux names stop at 32.
    if [[ ! "$name" =~ ^[a-z_][a-z0-9_-]{0,26}$ ]]; then
        echo "skip $f: '$name' is not a valid username (max 27 characters)" >&2; continue
    fi
    keys=""; bad=0
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
        if [[ "$line" =~ $KEY_RE ]]; then keys+="$line"$'\n'; else bad=1; fi
    done < "$f"
    if [[ $bad -eq 1 ]]; then echo "skip $f: a line is not a plain public key (no options allowed)" >&2; continue; fi
    keys="${keys%$'\n'}"
    if [[ -z "$keys" ]]; then echo "skip $f: no public key found" >&2; continue; fi
    WANT["jump-$name"]="$keys"
done
echo "accounts wanted: ${#WANT[@]}"

# ── group, accounts, keys ──────────────────────────────────────────────────
getent group "$GROUP" >/dev/null || run groupadd --system "$GROUP"
for user in "${!WANT[@]}"; do
    home="/home/$user"
    if ! id "$user" &>/dev/null; then
        echo "+ $user"
        run useradd --system -M -d "$home" -s /usr/sbin/nologin -g "$GROUP" "$user"
    fi
    run install -d -o root -g root -m 755 "$home" "$home/.ssh"
    content="$(while IFS= read -r k; do printf '%s %s\n' "$OPTS" "$k"; done <<< "${WANT[$user]}")"
    if [[ $DRY -eq 1 ]]; then
        echo "  would write $home/.ssh/authorized_keys ($(wc -l <<< "$content") key(s))"
    else
        printf '%s\n' "$content" > "$home/.ssh/authorized_keys.new"
        chown root:root "$home/.ssh/authorized_keys.new"; chmod 644 "$home/.ssh/authorized_keys.new"
        mv "$home/.ssh/authorized_keys.new" "$home/.ssh/authorized_keys"
    fi
done

if [[ $PRUNE -eq 1 ]]; then
    while IFS=: read -r user _; do
        [[ "$user" == jump-* && -z "${WANT[$user]+x}" ]] || continue
        echo "- $user"
        run pkill -u "$user" || true
        run userdel "$user"
        run rm -rf "/home/$user"
    done < <(getent passwd)
fi

# ── sshd ─────────────────────────────────────────────────────────────────────
MATCH_BODY="# Managed by frontend/scripts/jump-users.sh. Jump accounts may only
# forward to sleipnir through hugin's tunnel; no shell, no other forwarding.
Match Group $GROUP
    AllowTcpForwarding local
    PermitOpen $TARGET
    PermitTTY no
    X11Forwarding no
    AllowAgentForwarding no
    AllowStreamLocalForwarding no
    PermitTunnel no
    ForceCommand /usr/sbin/nologin"

backup="$(mktemp -d)"
cp -a "$HARDENING" "$backup/" 2>/dev/null || true
cp -a "$MATCH_CONF" "$backup/" 2>/dev/null || true

if [[ $DRY -eq 1 ]]; then
    echo "  would write $MATCH_CONF and add jump-* to AllowUsers in $HARDENING"
else
    printf '%s\n' "$MATCH_BODY" > "$MATCH_CONF"; chmod 644 "$MATCH_CONF"
    if [[ -f "$HARDENING" ]] && ! grep -Eq '^AllowUsers .*(^| )jump-\*( |$)' "$HARDENING"; then
        sed -i -E 's/^(AllowUsers .*)$/\1 jump-*/' "$HARDENING"
    fi
    if sshd -t; then
        systemctl reload ssh
        echo "sshd reloaded"
    else
        echo "sshd -t failed: restoring the previous files" >&2
        cp -a "$backup/$(basename "$HARDENING")" "$HARDENING" 2>/dev/null || true
        if [[ -f "$backup/$(basename "$MATCH_CONF")" ]]; then
            cp -a "$backup/$(basename "$MATCH_CONF")" "$MATCH_CONF"
        else
            rm -f "$MATCH_CONF"
        fi
        sshd -t && echo "previous config restored and valid" >&2
        exit 1
    fi
fi
rm -rf "$backup"
echo "done"
