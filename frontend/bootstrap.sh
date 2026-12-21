#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# Munin VPS bootstrap: prepares a fresh Ubuntu 24.04 VM for the frontend
# (INSTALL.md, section 5). Tested on Hetzner's image; written to work on others.
#
# Run as root (directly, or with sudo from the provider's default user):
#   bash bootstrap.sh --admin-user <you> \
#       [--tunnel-pubkey '<the backend tunnel key, as configure.sh prints it>'] \
#       [--admin-pubkey '<your SSH public key>'] \
#       [--volume-id HC_Volume_XXXXXXXX]      # Hetzner volume for /mnt/uploads
#
# What it does:
#   - Installs ufw, fail2ban and Docker; firewall allows 22, 80 and 443
#   - Creates the admin user (sudo) with your SSH key: --admin-pubkey, else the
#     keys of root and of the sudo user, option prefixes stripped. With no key
#     at all it stops before changing anything.
#   - Creates the `tunnel` user, which may only forward 127.0.0.1:18080
#   - Hardens SSH: no root login, no passwords, logins only for the admin user,
#     `tunnel`, and the account you ran it from
#   - Creates /mnt/uploads (mounting a Hetzner volume with --volume-id)
#
# What it leaves to you: DNS, getting the code (git clone), scripts/configure.sh
# --mode frontend, and docker compose up. Safe to re-run.
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

# ── Parse arguments ────────────────────────────────────────────────────────
ADMIN_USER=""
TUNNEL_PUBKEY=""
VOLUME_ID=""
ADMIN_PUBKEY=""

while [[ $# -gt 0 ]]; do
    case $1 in
        --admin-user)  ADMIN_USER="$2";   shift 2 ;;
        --tunnel-pubkey) TUNNEL_PUBKEY="$2"; shift 2 ;;
        --volume-id)   VOLUME_ID="$2";    shift 2 ;;
        --admin-pubkey) ADMIN_PUBKEY="$2"; shift 2 ;;
        *) echo "Unknown option: $1"; exit 1 ;;
    esac
done

if [[ -z "$ADMIN_USER" ]]; then
    echo "Error: --admin-user is required"
    echo "Usage: bash bootstrap.sh --admin-user <your-admin-user> --tunnel-pubkey 'ssh-ed25519 ...' --volume-id HC_Volume_XXXXXXXX"
    exit 1
fi

echo "=== Munin VPS Bootstrap ==="
echo "Admin user:  $ADMIN_USER"
echo "Tunnel key:  ${TUNNEL_PUBKEY:+(provided)}"
echo "Volume ID:   ${VOLUME_ID:-(skipped)}"
echo ""

# ── Must run as root ───────────────────────────────────────────────────────
if [[ $EUID -ne 0 ]]; then
    echo "Error: This script must be run as root"
    exit 1
fi

# ── Step 2: The admin's login key, settled BEFORE anything changes ────────
# Root's authorized_keys is not reliable on every provider: some put the key
# only on a default user (ubuntu, debian), and some prefix root's copy with a
# command that refuses the login ("Please login as the user ubuntu"). Copying
# that verbatim, then restricting sshd to the new user, locks you out. So:
# take --admin-pubkey if given, else the keys of root and of the sudo user
# who ran this, keep only the key itself (no option prefix), and stop here,
# before touching the system, if there is none.
extract_keys() {
    grep -oE '(ssh-(ed25519|rsa|dss)|ecdsa-sha2-nistp[0-9]+|sk-(ssh-ed25519|ecdsa-sha2-nistp256)@openssh\.com) [A-Za-z0-9+/=]+( [^"]*)?$' \
        2>/dev/null || true
}
ADMIN_KEYS=""
if [[ -n "$ADMIN_PUBKEY" ]]; then
    ADMIN_KEYS=$(printf '%s\n' "$ADMIN_PUBKEY" | extract_keys)
else
    for f in /root/.ssh/authorized_keys ${SUDO_USER:+/home/$SUDO_USER/.ssh/authorized_keys}; do
        [[ -r "$f" ]] && ADMIN_KEYS+=$(extract_keys < "$f")$'\n'
    done
    ADMIN_KEYS=$(printf '%s' "$ADMIN_KEYS" | sed '/^$/d' | sort -u)
fi
if [[ -z "$ADMIN_KEYS" ]]; then
    echo "Error: no SSH public key for $ADMIN_USER. Pass --admin-pubkey 'ssh-ed25519 AAAA...'."
    echo "       Nothing has been changed."
    exit 1
fi

# ── Step 3: System update + packages ──────────────────────────────────────
echo ">>> Installing system packages..."
apt update && apt upgrade -y
apt install -y ufw fail2ban curl git rsync htop

# ── Step 4: Create admin user ─────────────────────────────────────────────
echo ">>> Creating admin user: $ADMIN_USER"
if id "$ADMIN_USER" &>/dev/null; then
    echo "    User $ADMIN_USER already exists, skipping creation"
else
    adduser --disabled-password --gecos "" "$ADMIN_USER"
    usermod -aG sudo "$ADMIN_USER"
    # Allow passwordless sudo (optional, remove if you prefer password prompts)
    echo "$ADMIN_USER ALL=(ALL) NOPASSWD:ALL" > "/etc/sudoers.d/$ADMIN_USER"
    chmod 440 "/etc/sudoers.d/$ADMIN_USER"
fi

# The key(s) settled in step 2, without any option prefix.
mkdir -p "/home/$ADMIN_USER/.ssh"
# Added to, not replaced, so a re-run keeps keys added since.
touch "/home/$ADMIN_USER/.ssh/authorized_keys"
{ cat "/home/$ADMIN_USER/.ssh/authorized_keys"; printf '%s\n' "$ADMIN_KEYS"; } \
    | sed '/^$/d' | sort -u > "/home/$ADMIN_USER/.ssh/authorized_keys.new"
mv "/home/$ADMIN_USER/.ssh/authorized_keys.new" "/home/$ADMIN_USER/.ssh/authorized_keys"
chown -R "$ADMIN_USER:$ADMIN_USER" "/home/$ADMIN_USER/.ssh"
chmod 700 "/home/$ADMIN_USER/.ssh"
chmod 600 "/home/$ADMIN_USER/.ssh/authorized_keys"

# ── Step 5: Create tunnel user ────────────────────────────────────────────
if [[ -n "$TUNNEL_PUBKEY" ]]; then
    echo ">>> Creating tunnel user..."
    if id tunnel &>/dev/null; then
        echo "    User tunnel already exists, skipping creation"
    else
        adduser --system --shell /usr/sbin/nologin tunnel
        usermod -d /home/tunnel tunnel
    fi

    mkdir -p /home/tunnel/.ssh
    # Forwarding only, and only the one listen address the frontend expects
    # (BACKEND_URL=http://127.0.0.1:18080). Same line configure.sh prints.
    echo "restrict,port-forwarding,permitlisten=\"127.0.0.1:18080\",command=\"/bin/false\" $TUNNEL_PUBKEY" \
        > /home/tunnel/.ssh/authorized_keys
    chown -R tunnel:nogroup /home/tunnel/.ssh
    chmod 700 /home/tunnel/.ssh
    chmod 600 /home/tunnel/.ssh/authorized_keys
else
    echo ">>> Skipping tunnel user (no --tunnel-pubkey provided)"
fi

# ── Step 6: Harden SSH ────────────────────────────────────────────────────
echo ">>> Hardening SSH..."
ALLOWED_USERS="$ADMIN_USER"
# Keep the account you are logged in with (ubuntu, debian, ...) allowed too, so
# this cannot cut off the session you would use to fix a mistake.
if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != root && "$SUDO_USER" != "$ADMIN_USER" ]]; then
    ALLOWED_USERS="$ALLOWED_USERS $SUDO_USER"
fi
if [[ -n "$TUNNEL_PUBKEY" ]]; then
    ALLOWED_USERS="$ALLOWED_USERS tunnel"
fi

# SSH jump accounts (scripts/jump-users.sh) append `jump-*` to AllowUsers
# below; rerun that script after re-bootstrapping, or they lose access.
cat > /etc/ssh/sshd_config.d/99-munin-hardening.conf << EOF
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM yes
X11Forwarding no
MaxAuthTries 3
AllowUsers $ALLOWED_USERS
GatewayPorts no
EOF

systemctl restart ssh
echo "    SSH hardened. Root login disabled."

# ── Step 7: Configure UFW ─────────────────────────────────────────────────
echo ">>> Configuring firewall (UFW)..."
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
echo "y" | ufw enable

# ── Step 8: Configure fail2ban ────────────────────────────────────────────
echo ">>> Configuring fail2ban..."
cat > /etc/fail2ban/jail.local << 'EOF'
[DEFAULT]
bantime  = 1h
findtime = 10m
maxretry = 3

[sshd]
enabled = true
mode    = aggressive
EOF

systemctl enable fail2ban
systemctl restart fail2ban

# ── Step 9: Install Docker ────────────────────────────────────────────────
echo ">>> Installing Docker..."
if command -v docker &>/dev/null; then
    echo "    Docker already installed, skipping"
else
    curl -fsSL https://get.docker.com | sh
fi
usermod -aG docker "$ADMIN_USER"

# ── Step 10: Mount Hetzner Volume ─────────────────────────────────────────
if [[ -n "$VOLUME_ID" ]]; then
    echo ">>> Mounting Hetzner Volume ($VOLUME_ID)..."
    DEVICE="/dev/disk/by-id/scsi-0$VOLUME_ID"

    if [[ ! -e "$DEVICE" ]]; then
        echo "    Warning: Device $DEVICE not found. Is the volume attached?"
        echo "    Skipping mount. Run manually after attaching."
    else
        mkdir -p /mnt/uploads

        # Check if already mounted
        if mountpoint -q /mnt/uploads; then
            echo "    /mnt/uploads already mounted"
        else
            mount -o discard,defaults "$DEVICE" /mnt/uploads
        fi

        # Add to fstab if not already present
        if ! grep -q "$VOLUME_ID" /etc/fstab; then
            echo "$DEVICE /mnt/uploads ext4 discard,nofail,defaults 0 0" >> /etc/fstab
        fi

        mkdir -p /mnt/uploads/{staging,complete}
        chown -R 1000:1000 /mnt/uploads
        echo "    Volume mounted at /mnt/uploads"
        df -h /mnt/uploads
    fi
else
    echo ">>> Skipping volume mount (no --volume-id provided)"
    echo "    Using local disk for uploads at /mnt/uploads"
fi

# Always create upload directories (used by tusd + hook-service)
mkdir -p /mnt/uploads/{staging,complete}
chown -R 1000:1000 /mnt/uploads

# ── Create project directory ──────────────────────────────────────────────
echo ">>> Creating project directory..."
MUNIN_DIR="/home/$ADMIN_USER/munin"
mkdir -p "$MUNIN_DIR"
chown "$ADMIN_USER:$ADMIN_USER" "$MUNIN_DIR"

# ── Done ──────────────────────────────────────────────────────────────────
echo ""
echo "=== Bootstrap Complete ==="
echo ""
echo "BEFORE closing this session: open a second terminal and check that"
echo "    ssh $ADMIN_USER@<this host>"
echo "works. sshd now allows only: $ALLOWED_USERS"
echo ""
echo "Next steps (INSTALL.md, section 5):"
echo "  1. Log in as $ADMIN_USER (root login is now disabled):"
echo "     ssh $ADMIN_USER@$(hostname -I | awk '{print $1}')"
echo ""
echo "  2. DNS: A records for <domain> and auth. chat. search. docs."
echo "     upload. api.<domain>, all pointing at this machine."
echo ""
echo "  3. Get the code and write the frontend's .env (needs the backend's"
echo "     munin-peer.env for a split install):"
echo "     git clone https://github.com/elgetilab/munin.git ~/munin && cd ~/munin"
echo "     scripts/configure.sh --mode frontend --domain <domain> --admin-email <you> \\"
echo "         --smtp-host <smtp host> --peer-env ~/munin-peer.env --uploads-dir /mnt/uploads"
echo ""
echo "  4. docker compose up -d --build"
echo ""
if [[ -z "$TUNNEL_PUBKEY" ]]; then
echo "  No tunnel user was created (no --tunnel-pubkey). See docs/install/tunnel.md."
echo ""
fi
