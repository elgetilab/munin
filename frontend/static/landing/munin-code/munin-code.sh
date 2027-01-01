#!/bin/sh
# munin-code-launcher
# Munin Code launcher for Linux. Munin Code is Qwen Code (Apache-2.0,
# https://github.com/QwenLM/qwen-code), unmodified, configured for {{$name := env "MUNIN_PRODUCT_NAME" | trim | default "Munin"}}{{$name}}.
# Installed by install.sh as ~/.local/bin/munin-code.
#
#   munin-code [qwen args]   start Munin Code (all args go to qwen)
#   munin-code update        install the newest approved version now
#   munin-code version       show the installed version
#   munin-code uninstall     remove Munin Code from this computer
#
# Env: MUNIN_CODE_BASE (default: the address it was installed from),
# MUNIN_CODE_NO_UPDATE_CHECK=1 skips the daily update check.

LAUNCHER_VERSION=1
MC_ROOT="$HOME/.munin-code"
MC_BIN="$HOME/.local/bin/munin-code"
MC_STATE="$MC_ROOT/state.json"
MC_TMP=""

say() { printf '%s\n' "$*"; }
err() { printf 'munin-code: %s\n' "$*" >&2; }
die() { err "$*"; exit 1; }

cleanup() { if [ -n "$MC_TMP" ]; then rm -rf "$MC_TMP"; fi; }
trap cleanup EXIT
trap 'exit 130' INT TERM

make_tmp() {
    if [ -z "$MC_TMP" ]; then
        mkdir -p "$MC_ROOT/tmp" || die "Cannot write to $MC_ROOT."
        MC_TMP="$MC_ROOT/tmp/run.$$"
        rm -rf "$MC_TMP"
        mkdir -m 700 "$MC_TMP" || die "Cannot write to $MC_ROOT."
    fi
}

# Read a "key": "string" value from a small flat JSON file we wrote.
json_str() {
    tr -d '\r\n' < "$2" | sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p"
}

json_num() {
    tr -d '\r\n' < "$2" | sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p"
}

# Same, but from a string instead of a file.
str_field() {
    printf '%s' "$2" | sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p"
}

# The object for one platform inside latest.json, e.g. {"url":...,"sha256":...}.
asset_block() {
    tr -d '\r\n' < "$2" | sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*{\([^}]*\)}.*/\1/p"
}

# True when version $1 is newer than $2 (numeric, dot separated).
version_gt() {
    awk -v a="$1" -v b="$2" 'BEGIN {
        n = split(a, x, /[.+-]/); m = split(b, y, /[.+-]/); k = (n > m) ? n : m
        for (i = 1; i <= k; i++) { p = x[i] + 0; q = y[i] + 0
            if (p > q) exit 0; if (p < q) exit 1 }
        exit 1 }'
}

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        die "Neither sha256sum nor shasum is installed, so the download cannot be checked."
    fi
}

state_get() { [ -f "$MC_STATE" ] && json_str "$1" "$MC_STATE"; }

# write_state VERSION PLATFORM BASE KEY_NAME LAST_CHECK
write_state() {
    mkdir -p "$MC_ROOT" || return 1
    printf '{\n  "version": "%s",\n  "platform": "%s",\n  "base": "%s",\n  "key_name": "%s",\n  "last_check": %s,\n  "launcher": %s\n}\n' \
        "$1" "$2" "$3" "$4" "${5:-0}" "$LAUNCHER_VERSION" > "$MC_STATE.tmp.$$" &&
        mv -f "$MC_STATE.tmp.$$" "$MC_STATE"
}

load_state() {
    ST_VERSION=$(state_get version)
    ST_PLATFORM=$(state_get platform)
    ST_BASE=$(state_get base)
    ST_KEY_NAME=$(state_get key_name)
    ST_LAST=$(json_num last_check "$MC_STATE" 2>/dev/null)
    [ -n "$ST_LAST" ] || ST_LAST=0
    BASE="${MUNIN_CODE_BASE:-${ST_BASE:-https://muninai.org}}"
    BASE="${BASE%/}"
}

# fetch URL FILE: quiet download with a timeout. Returns curl's status.
fetch() {
    curl -fsSL --connect-timeout 15 --max-time 120 -o "$2" "$1"
}

# Merge the canonical settings into the user's settings.json (ours win,
# their other choices such as the theme stay). Uses the bundled node.
merge_settings() {
    node="$1"; canon="$2"; target="$MC_ROOT/home/settings.json"
    mkdir -p "$MC_ROOT/home" || return 1
    if [ -f "$target" ]; then cp -f "$target" "$target.bak" 2>/dev/null; fi
    "$node" -e '
const fs = require("fs");
const [cur, canon, out] = process.argv.slice(1);
const c = JSON.parse(fs.readFileSync(canon, "utf8"));
if (!c || typeof c !== "object" || !c.modelProviders) throw new Error("bad settings");
let u = {};
try { u = JSON.parse(fs.readFileSync(cur, "utf8")); } catch (e) { u = {}; }
const isObj = (v) => v && typeof v === "object" && !Array.isArray(v);
const merge = (a, b) => {
  if (!isObj(a) || !isObj(b)) return b;
  const r = { ...a };
  for (const k of Object.keys(b)) r[k] = merge(a[k], b[k]);
  return r;
};
fs.writeFileSync(out, JSON.stringify(merge(u, c), null, 2) + "\n");
' "$target" "$canon" "$target.tmp.$$" && mv -f "$target.tmp.$$" "$target"
}

refresh_settings() {
    make_tmp
    if ! fetch "$BASE/munin-code/settings.json" "$MC_TMP/settings.json"; then
        err "Could not download the {{$name}} settings from $BASE."
        return 1
    fi
    if ! merge_settings "$1" "$MC_TMP/settings.json" 2>/dev/null; then
        err "The {{$name}} settings could not be applied."
        return 1
    fi
}

refresh_launcher() {
    make_tmp
    fetch "$BASE/munin-code/munin-code.sh" "$MC_TMP/launcher" 2>/dev/null || return 0
    if head -n 2 "$MC_TMP/launcher" | grep -q '^# munin-code-launcher$'; then
        mkdir -p "${MC_BIN%/*}" &&
            cp "$MC_TMP/launcher" "$MC_BIN.new.$$" &&
            chmod 755 "$MC_BIN.new.$$" &&
            mv -f "$MC_BIN.new.$$" "$MC_BIN"
    fi
}

# Install the version named in latest.json (if not installed yet), then
# refresh settings. $1 = "force" to reinstall the same version.
install_latest() {
    make_tmp
    platform="$ST_PLATFORM"
    [ -n "$platform" ] || die "Unknown platform. Re-run the install command from {{$name}} Settings."
    say "Checking for the newest Munin Code version..."
    status=$(curl -sSL --connect-timeout 15 --max-time 60 -o "$MC_TMP/latest.json" \
        -w '%{http_code}' "$BASE/munin-code/latest.json" 2>/dev/null) ||
        die "Could not reach $BASE. Check your internet connection and try again."
    case "$status" in
        200) ;;
        404) die "No Munin Code version is available yet. Please try again later." ;;
        *) die "The {{$name}} server answered with an error (HTTP $status). Please try again in a few minutes." ;;
    esac
    new_ver=$(json_str version "$MC_TMP/latest.json")
    block=$(asset_block "$platform" "$MC_TMP/latest.json")
    url=$(str_field url "$block")
    sha=$(str_field sha256 "$block")
    case "$new_ver" in
        ''|*[!0-9A-Za-z.+-]*) die "The version information from $BASE is not valid." ;;
    esac
    case "$url" in
        https://*|http://*) ;;
        *) die "No Munin Code download is available for $platform yet." ;;
    esac
    case "$sha" in
        *[!0-9a-fA-F]*|'') die "The version information from $BASE is not valid." ;;
    esac
    [ "${#sha}" -eq 64 ] || die "The version information from $BASE is not valid."

    app="$MC_ROOT/app/$new_ver"
    if [ "$1" != "force" ] && [ -x "$app/qwen-code/bin/qwen" ]; then
        if [ "$new_ver" = "$ST_VERSION" ]; then
            say "Munin Code $new_ver is up to date."
        fi
    else
        say "Downloading Munin Code $new_ver..."
        if [ -t 2 ]; then progress="--progress-bar"; else progress="-sS"; fi
        # shellcheck disable=SC2086
        curl -fL $progress --retry 2 --connect-timeout 15 -o "$MC_TMP/asset" "$url" ||
            die "The download failed. Check your internet connection and try again."
        got=$(sha256_of "$MC_TMP/asset")
        if [ "$got" != "$(printf '%s' "$sha" | tr 'A-F' 'a-f')" ]; then
            die "The download is damaged (checksum mismatch). Nothing was changed. Please try again; if this keeps happening, tell your {{$name}} admin."
        fi
        say "Checksum OK. Unpacking..."
        if ! { mkdir -p "$MC_TMP/x" && tar -xzf "$MC_TMP/asset" -C "$MC_TMP/x"; }; then
            die "Could not unpack the download (is the disk full?)."
        fi
        rm -f "$MC_TMP/asset"
        [ -x "$MC_TMP/x/qwen-code/bin/qwen" ] ||
            die "The download does not contain Qwen Code as expected."
        if ! "$MC_TMP/x/qwen-code/node/bin/node" --version >/dev/null 2>&1; then
            die "Qwen Code cannot run on this Linux system (it needs a glibc based distribution such as Ubuntu, Debian or Fedora)."
        fi
        mkdir -p "$MC_ROOT/app" || die "Cannot write to $MC_ROOT."
        rm -rf "$app"
        mv "$MC_TMP/x" "$app" || die "Cannot write to $MC_ROOT."
    fi

    node="$app/qwen-code/node/bin/node"
    if [ -f "$MC_ROOT/home/settings.json" ]; then
        refresh_settings "$node" || err "Keeping your previous settings."
    else
        refresh_settings "$node" || die "Munin Code needs its settings to work. Please run the install command again."
    fi

    write_state "$new_ver" "$platform" "$BASE" "$ST_KEY_NAME" "$(date +%s)" ||
        die "Cannot write to $MC_ROOT."
    prev="$ST_VERSION"
    ST_VERSION="$new_ver"

    # Keep only the active version.
    for d in "$MC_ROOT"/app/*; do
        [ -d "$d" ] || continue
        [ "$d" = "$app" ] || rm -rf "$d"
    done
    if [ -n "$prev" ] && [ "$prev" != "$new_ver" ]; then
        say "Munin Code updated from $prev to $new_ver."
    fi
    return 0
}

maybe_check_update() {
    [ -t 0 ] && [ -t 1 ] || return 0
    [ -z "${MUNIN_CODE_NO_UPDATE_CHECK:-}" ] || return 0
    now=$(date +%s 2>/dev/null) || return 0
    [ $((now - ST_LAST)) -ge 86400 ] || return 0
    write_state "$ST_VERSION" "$ST_PLATFORM" "$ST_BASE" "$ST_KEY_NAME" "$now" 2>/dev/null
    ST_LAST="$now"
    make_tmp
    curl -fsS --max-time 2 -o "$MC_TMP/check.json" "$BASE/munin-code/latest.json" 2>/dev/null || return 0
    newest=$(json_str version "$MC_TMP/check.json")
    [ -n "$newest" ] || return 0
    version_gt "$newest" "$ST_VERSION" || return 0
    printf 'Update Munin Code to %s now? [Y/n] ' "$newest"
    read -r answer || answer=n
    case "$answer" in
        n|N|no|No|NO) say "Skipped. Run 'munin-code update' any time."; return 0 ;;
    esac
    if (install_latest && refresh_launcher); then
        load_state
    else
        err "The update did not finish. Starting the installed version."
    fi
}

cmd_run() {
    [ -f "$MC_STATE" ] ||
        die "Munin Code is not installed. Get the install command in {{$name}} > Settings > Munin Code."
    load_state
    maybe_check_update
    qwen="$MC_ROOT/app/$ST_VERSION/qwen-code/bin/qwen"
    [ -x "$qwen" ] ||
        die "Munin Code is not installed correctly. Run 'munin-code update' or the install command from {{$name}} Settings again."
    [ -s "$MC_ROOT/key" ] ||
        die "No {{$name}} API key found. Get a new install command in {{$name}} > Settings > Munin Code and run it."
    MUNIN_API_KEY=$(tr -d ' \t\r\n' < "$MC_ROOT/key")
    QWEN_HOME="$MC_ROOT/home"
    export MUNIN_API_KEY QWEN_HOME
    cleanup
    trap - EXIT
    exec "$qwen" "$@"
}

cmd_update() {
    [ -f "$MC_STATE" ] ||
        die "Munin Code is not installed. Get the install command in {{$name}} > Settings > Munin Code."
    load_state
    force=""
    [ "${1:-}" = "--force" ] && force=force
    install_latest "$force"
    refresh_launcher
}

cmd_version() {
    [ -f "$MC_STATE" ] || die "Munin Code is not installed."
    load_state
    say "Munin Code $ST_VERSION ($ST_PLATFORM)"
    say "This is Qwen Code $ST_VERSION, unmodified (Apache-2.0, https://github.com/QwenLM/qwen-code)."
    say "Server: $BASE"
    say "Folder: $MC_ROOT"
}

cmd_uninstall() {
    key_name=""
    [ -f "$MC_STATE" ] && key_name=$(state_get key_name)
    if [ "${1:-}" != "--yes" ] && [ "${1:-}" != "-y" ]; then
        if [ -t 0 ]; then
            printf 'Remove Munin Code and its settings from this computer? [y/N] '
            read -r answer || answer=n
            case "$answer" in
                y|Y|yes|Yes|YES) ;;
                *) say "Nothing was removed."; return 0 ;;
            esac
        else
            die "Run 'munin-code uninstall --yes' to remove Munin Code without a question."
        fi
    fi
    MC_TMP=""
    rm -rf "$MC_ROOT"
    rm -f "$MC_BIN"
    say "Munin Code was removed from this computer."
    if [ -n "$key_name" ]; then
        say "Its API key \"$key_name\" still works until you revoke it in {{$name}} > Settings > API & tools > Your keys."
    else
        say "Its API key still works until you revoke it in {{$name}} > Settings > API & tools > Your keys."
    fi
}

# Used by install.sh: __install PLATFORM KEY_NAME
cmd_internal_install() {
    load_state
    ST_PLATFORM="$1"
    [ -n "$2" ] && ST_KEY_NAME="$2"
    ST_BASE="$BASE"
    write_state "$ST_VERSION" "$ST_PLATFORM" "$ST_BASE" "$ST_KEY_NAME" "$ST_LAST" ||
        die "Cannot write to $MC_ROOT."
    install_latest ""
}

case "${1:-}" in
    update) shift; cmd_update "$@" ;;
    version) cmd_version ;;
    uninstall) shift; cmd_uninstall "$@" ;;
    __install) shift; cmd_internal_install "${1:-}" "${2:-}" ;;
    *) cmd_run "$@" ;;
esac
