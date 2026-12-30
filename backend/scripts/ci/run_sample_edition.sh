#!/usr/bin/env bash
# Build and boot the sample edition (tests/sample_edition) on this checkout, as a
# repo that builds on Munin would (docs/adr/0001-pinning-munin.md). It fails when
# a change here would break such an edition.
#
#   backend/scripts/ci/run_sample_edition.sh       # needs Docker, Python with httpx
#
# Works in a temporary copy with its own project name and ports, so it can run
# beside a live Munin. The images wheelhouse-* stay, for the build cache.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
WORK="$(mktemp -d)"
cleanup() {
    # The containers wrote there as root.
    docker run --rm --network none -v "$WORK:/work" python:3.11.14-slim rm -rf /work/.runtime || true
    rm -rf "$WORK"
}
trap cleanup EXIT

cp -r "$REPO/tests/sample_edition/." "$WORK/"
cp "$WORK/.env.example" "$WORK/.env"
# Tracked files only, as a submodule has them.
mkdir "$WORK/munin"
git -C "$REPO" ls-files -z | tar -C "$REPO" --null -T - -c | tar -C "$WORK/munin" -x
touch "$WORK/copied"

cd "$WORK"
# A variable of the caller would win over .env, for example MUNIN_ROOT.
clean=(env -i PATH="$PATH" HOME="$HOME")
"${clean[@]}" python3 "$REPO/backend/scripts/ci/check_sample_edition.py"
"${clean[@]}" ./check.sh

changed=$(find munin -newer copied)
[ -z "$changed" ] || { echo "the edition changed Munin's files: $changed"; exit 1; }
echo "sample edition ok"
