# ==============================================================================
# MUNIN GUARD - safety classifier (Qwen3Guard-Gen-0.6B), CPU only
# ==============================================================================
# Stage 1 of the safeguards (docs/agent-track/SAFEGUARDS-PLAN.md): a trigger
# that runs on every user message and every chunk of a streamed reply, so it
# has to be cheap and must never touch the GPUs that serve the backbone.
#
# llama.cpp is built here from a pinned commit rather than pulled as a wheel or
# a prebuilt image, so the binary's provenance is this Dockerfile. No model
# files in the image: the GGUF is mounted read-only at /models from
# /opt/munin/data/models/guard (installed by `deploy.sh guard`).
FROM debian:12-slim AS build

# Pinned llama.cpp, by TAG and by the commit that tag pointed at. A bare commit
# on master is not a durable pin: the commit this first used (892e3c333, from a
# local clone) no longer exists upstream, the same history rewrite that bit the
# Parakeet pin in voice. Bump deliberately: a newer build can change tokenizer
# handling, and the guard's verdicts are a safety boundary.
ARG LLAMA_CPP_TAG=v1.2.0
ARG LLAMA_CPP_COMMIT=7b923e60af99239b876f33c192b736623ab573cf

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential cmake git ca-certificates libcurl4-openssl-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
RUN git clone --filter=blob:none --branch "$LLAMA_CPP_TAG" \
        https://github.com/ggml-org/llama.cpp.git . \
    && test "$(git rev-parse HEAD)" = "$LLAMA_CPP_COMMIT" \
    && git checkout "$LLAMA_CPP_COMMIT" \
    && cmake -B build -DGGML_NATIVE=OFF -DGGML_CUDA=OFF -DLLAMA_CURL=OFF \
        -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DCMAKE_BUILD_TYPE=Release \
    && cmake --build build --target llama-server -j "$(nproc)"

FROM debian:12-slim

# curl is here for the health check only: the slim image's /bin/sh is dash,
# which has no /dev/tcp, and the first deploy came up "unhealthy" with a server
# that was in fact serving (2026-12-17).
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgomp1 ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /src/build/bin/llama-server /usr/local/bin/llama-server
COPY --from=build /src/build/bin/*.so /usr/local/lib/
RUN ldconfig

RUN useradd --create-home --uid 1000 munin
USER munin

# GUARD_MODEL_FILE is the GGUF under /models. GUARD_THREADS is the CPU quota's
# worth of threads: measured 2026-12-17, 6 threads give p50 189 ms and about 12
# checks/s, 12 threads give p50 144 ms and about 21 checks/s. 6 is the default
# because voice holds 8 of hugin's 24 threads since it opened to all users.
# GUARD_CTX is the TOTAL window llama-server splits across GUARD_PARALLEL
# slots, not the window per slot: 8192 with 8 slots gave n_ctx_slot = 1024,
# too small for the 6,000 characters safeguard.py may send. 32768 gives each
# slot 4096.
ENV GUARD_MODEL_FILE=qwen3guard-gen-0.6b-q8.gguf \
    GUARD_THREADS=6 \
    GUARD_PARALLEL=8 \
    GUARD_CTX=32768

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD ["curl", "-fsS", "-o", "/dev/null", "http://127.0.0.1:8096/health"]

EXPOSE 8096
# --no-webui: this service answers only /health and /v1/*, from retrieval.
CMD exec llama-server \
      --model "/models/${GUARD_MODEL_FILE}" \
      --alias guard \
      --host 0.0.0.0 --port 8096 \
      --threads "${GUARD_THREADS}" --threads-batch "${GUARD_THREADS}" \
      --parallel "${GUARD_PARALLEL}" --ctx-size "${GUARD_CTX}" \
      --n-gpu-layers 0 --no-webui --log-prefix
