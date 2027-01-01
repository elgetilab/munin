#!/bin/sh
# Munin Code installer for Linux.
# Munin Code is Qwen Code (Apache-2.0, https://github.com/QwenLM/qwen-code),
# unmodified, configured for {{$name := env "MUNIN_PRODUCT_NAME" | trim | default "Munin"}}{{$name}}.
#
# Usage (the command from {{$name}} > Settings > Munin Code):
#   curl -fsSL https://muninai.org/munin-code/install.sh | sh -s -- CODE
#
# Installs into ~/.munin-code and ~/.local/bin/munin-code. No sudo needed.
# Env for testing: MUNIN_CODE_BASE (default https://muninai.org),
# MUNIN_CODE_API (default: the api. host of MUNIN_CODE_BASE).

# Everything runs inside main so a cut-off download does nothing.
main() {
    MC_ROOT="$HOME/.munin-code"
    MC_BIN="$HOME/.local/bin/munin-code"
    umask 077

    say() { printf '%s\n' "$*"; }
    die() { printf '\nMunin Code install failed: %s\n' "$*" >&2; exit 1; }

    code=$(printf '%s' "${1:-}" | tr '[:lower:]' '[:upper:]' | tr -d ' \t\r\n')
    case "$code" in
        '') die "No install code given. Copy the full install command from {{$name}} > Settings > Munin Code." ;;
        *[!A-Z0-9-]*) die "The install code '$code' does not look right. Copy the full install command from {{$name}} > Settings > Munin Code." ;;
    esac

    [ -n "${HOME:-}" ] && [ -d "$HOME" ] || die "Your home folder (HOME) is not set."
    command -v curl >/dev/null 2>&1 || die "curl is not installed. Install it (for example 'sudo apt install curl') and run the command again."
    command -v tar >/dev/null 2>&1 || die "tar is not installed. Install it (for example 'sudo apt install tar') and run the command again."
    command -v gzip >/dev/null 2>&1 || die "gzip is not installed. Install it (for example 'sudo apt install gzip') and run the command again."
    if ! command -v sha256sum >/dev/null 2>&1 && ! command -v shasum >/dev/null 2>&1; then
        die "sha256sum is not installed (package coreutils), so the download cannot be checked."
    fi

    os=$(uname -s 2>/dev/null)
    arch=$(uname -m 2>/dev/null)
    case "$os" in
        Linux) ;;
        Darwin) die "macOS is not supported yet. Munin Code currently runs on Linux and Windows." ;;
        *) die "This system ($os) is not supported. Munin Code currently runs on Linux and Windows." ;;
    esac
    case "$arch" in
        x86_64|amd64) platform=linux-x64 ;;
        aarch64|arm64) platform=linux-arm64 ;;
        *) die "This processor type ($arch) is not supported. Munin Code runs on 64-bit Intel/AMD and ARM Linux." ;;
    esac

    base="${MUNIN_CODE_BASE:-https://muninai.org}"
    base="${base%/}"
    if [ -n "${MUNIN_CODE_API:-}" ]; then
        api="${MUNIN_CODE_API%/}"
    else
        proto="${base%%://*}"
        host="${base#*://}"
        host="${host%%/*}"
        api="$proto://api.$host"
    fi

    hostname=$(uname -n 2>/dev/null | tr -cd 'A-Za-z0-9._-' | cut -c1-40)
    [ -n "$hostname" ] || hostname=linux

    mkdir -p "$MC_ROOT/tmp" || die "Cannot create $MC_ROOT."
    chmod 700 "$MC_ROOT" 2>/dev/null
    tmp="$MC_ROOT/tmp/install.$$"
    rm -rf "$tmp"
    mkdir "$tmp" || die "Cannot write to $MC_ROOT."
    trap 'rm -rf "$tmp"' EXIT
    trap 'exit 130' INT TERM

    say "Connecting this computer ($hostname) to {{$name}}..."
    body=$(printf '{"code":"%s","hostname":"%s","platform":"%s"}' "$code" "$hostname" "$platform")
    status=$(curl -sS --connect-timeout 15 --max-time 60 -o "$tmp/redeem.json" -w '%{http_code}' \
        -X POST -H 'Content-Type: application/json' --data "$body" "$api/munin-code/redeem" 2>"$tmp/curl.err")
    rc=$?
    if [ "$rc" -ne 0 ]; then
        die "Could not reach $api. Check your internet connection (and proxy settings) and try again. ($(head -n 1 "$tmp/curl.err"))"
    fi
    flat=$(tr -d '\r\n' < "$tmp/redeem.json")
    rm -f "$tmp/redeem.json"
    field() { printf '%s' "$flat" | sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p"; }
    case "$status" in
        200) ;;
        400|404|410)
            if [ "$status" = 400 ] && [ "$(field code)" != "invalid_code" ] && [ -n "$(field message)" ]; then
                die "$(field message)"
            fi
            die "This install code is not valid any more. Codes work once and expire after 15 minutes. Get a new install command in {{$name}} > Settings > Munin Code." ;;
        429) die "Too many attempts from this network. Please wait 10 minutes and try again." ;;
        *) die "The {{$name}} server answered with an error (HTTP $status). Please try again in a few minutes." ;;
    esac

    key=$(field api_key)
    key_name=$(field key_name | tr -cd 'A-Za-z0-9 ()._-')
    flat=""
    case "$key" in
        sk-*) ;;
        *) die "The {{$name}} server sent an unexpected answer. Please try again in a few minutes." ;;
    esac
    case "$key" in
        *[!A-Za-z0-9_-]*) die "The {{$name}} server sent an unexpected answer. Please try again in a few minutes." ;;
    esac
    if ! { printf '%s\n' "$key" > "$MC_ROOT/key.tmp" && chmod 600 "$MC_ROOT/key.tmp" &&
        mv -f "$MC_ROOT/key.tmp" "$MC_ROOT/key"; }; then
        die "Cannot save the API key in $MC_ROOT."
    fi
    key=""
    [ -n "$key_name" ] || key_name="Munin Code ($hostname)"
    say "This computer has its own API key: $key_name"

    mkdir -p "${MC_BIN%/*}" || die "Cannot create ${MC_BIN%/*}."
    curl -fsSL --connect-timeout 15 --max-time 60 -o "$tmp/launcher" "$base/munin-code/munin-code.sh" ||
        die "Could not download the munin-code command from $base. Check your internet connection and try again."
    head -n 2 "$tmp/launcher" | grep -q '^# munin-code-launcher$' ||
        die "The munin-code command from $base looks wrong. Please try again later."
    if ! { chmod 755 "$tmp/launcher" && mv -f "$tmp/launcher" "$MC_BIN"; }; then
        die "Cannot write $MC_BIN."
    fi
    curl -fsSL --connect-timeout 15 --max-time 60 -o "$MC_ROOT/README.txt" "$base/munin-code/README.txt" 2>/dev/null ||
        rm -f "$MC_ROOT/README.txt"

    MUNIN_CODE_BASE="$base" sh "$MC_BIN" __install "$platform" "$key_name" ||
        die "See the message above. Your API key is saved: run '~/.local/bin/munin-code update' to finish the install."
    version=$(tr -d '\r\n' < "$MC_ROOT/state.json" | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')

    say ""
    say "Munin Code $version is installed."
    say ""
    case ":$PATH:" in
        *":$HOME/.local/bin:"*)
            say "To start, open a terminal in your project folder and run:"
            say ""
            say "    cd path/to/your/project"
            say "    munin-code"
            ;;
        *)
            say "One more step: the folder ~/.local/bin is not on your PATH yet. Run this once"
            say "and then open a new terminal:"
            say ""
            # shellcheck disable=SC2016
            say '    echo '\''export PATH="$HOME/.local/bin:$PATH"'\'' >> ~/.bashrc'
            say ""
            say "(zsh users: use ~/.zshrc instead of ~/.bashrc.) Then, in your project folder:"
            say ""
            say "    cd path/to/your/project"
            say "    munin-code"
            say ""
            say "Until then you can start it as ~/.local/bin/munin-code"
            ;;
    esac
    say ""
    say "Other commands: munin-code update, munin-code version, munin-code uninstall"
    say "Munin Code is Qwen Code (Apache-2.0), unmodified, configured for {{$name}}."
}

main "$@"
