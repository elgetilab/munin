#!/usr/bin/env bash
# Build the guard's GGUF from a pinned Hugging Face revision.
#
# Run as the normal user (it needs a Python with torch; the vLLM service venv
# has one). It writes into ~/munin-staging/models/, and `deploy.sh guard`
# installs from there, the same staging flow the backbone checkpoints use.
#
#   backend/scripts/guard/build_gguf.sh                  # 0.6B, q8_0
#   GUARD_HF_REPO=Qwen/Qwen3Guard-Gen-4B \
#   GUARD_HF_REVISION=6ec42827da0c1ff11e7a49dc269d2e810d27e108 \
#   GUARD_OUT=qwen3guard-gen-4b-q8.gguf backend/scripts/guard/build_gguf.sh
#
# Why a conversion and not a community GGUF: the guard is a safety boundary,
# so its weights should trace to a pinned upstream revision and a pinned
# converter, not to someone's upload. The sha256 is recorded beside the file.
set -euo pipefail

GUARD_HF_REPO=${GUARD_HF_REPO:-Qwen/Qwen3Guard-Gen-0.6B}
GUARD_HF_REVISION=${GUARD_HF_REVISION:-fada3b2f655b89601929198343c94cd2f64d93cc}
GUARD_OUTTYPE=${GUARD_OUTTYPE:-q8_0}
GUARD_OUT=${GUARD_OUT:-qwen3guard-gen-0.6b-q8.gguf}
# Pinned converter, the same commit the guard image builds llama-server from.
LLAMA_CPP_COMMIT=${LLAMA_CPP_COMMIT:-892e3c33380c67e5d2d1efd40eae4bab1b43e4dc}

STAGE=${STAGE:-$HOME/munin-staging/models}
WORK=${WORK:-$HOME/munin-staging/llama.cpp}
PY=${PY:-}

if [ -z "$PY" ]; then
    for candidate in /opt/munin/services/vllm-*/bin/python "$HOME"/*/bin/python; do
        [ -x "$candidate" ] || continue
        if "$candidate" -c "import torch, safetensors" >/dev/null 2>&1; then PY=$candidate; break; fi
    done
fi
if [ -z "$PY" ]; then
    echo "No Python with torch and safetensors found. Set PY=/path/to/python." >&2
    exit 1
fi
echo "[guard] converter python: $PY"

HF=${HF:-$(command -v hf || true)}
[ -n "$HF" ] || HF=$(dirname "$PY")/hf
[ -x "$HF" ] || { echo "No 'hf' CLI found. Set HF=/path/to/hf." >&2; exit 1; }

mkdir -p "$STAGE"
src=$STAGE/$(basename "$GUARD_HF_REPO" | tr '[:upper:]' '[:lower:]')
echo "[guard] Downloading $GUARD_HF_REPO@${GUARD_HF_REVISION:0:8} -> $src"
"$HF" download "$GUARD_HF_REPO" --revision "$GUARD_HF_REVISION" --local-dir "$src"

if [ ! -d "$WORK/.git" ]; then
    echo "[guard] Cloning llama.cpp -> $WORK"
    git clone --filter=blob:none https://github.com/ggml-org/llama.cpp.git "$WORK"
fi
git -C "$WORK" fetch --quiet origin "$LLAMA_CPP_COMMIT" 2>/dev/null || true
git -C "$WORK" checkout --quiet "$LLAMA_CPP_COMMIT"

echo "[guard] Converting to $GUARD_OUTTYPE"
PYTHONPATH="$WORK/gguf-py" "$PY" "$WORK/convert_hf_to_gguf.py" "$src" \
    --outtype "$GUARD_OUTTYPE" --outfile "$STAGE/$GUARD_OUT"

sha256sum "$STAGE/$GUARD_OUT" | tee "$STAGE/$GUARD_OUT.sha256"
cat > "$STAGE/$GUARD_OUT.provenance" <<EOF
repo=$GUARD_HF_REPO
revision=$GUARD_HF_REVISION
outtype=$GUARD_OUTTYPE
converter=llama.cpp@$LLAMA_CPP_COMMIT
converted_at=$(date -Is)
EOF
echo "[guard] Staged $STAGE/$GUARD_OUT"
echo "        Install it with: sudo ./deploy.sh guard"
