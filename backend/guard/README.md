# munin-guard

Stage 1 of the safeguards: Qwen3Guard-Gen-0.6B on CPU, served by llama.cpp as
an OpenAI-compatible endpoint on port 8096, reachable only from retrieval on
the compose network. It classifies; it decides nothing. The policy, the
named-agent prefilter, the second stage and the verdict log all live in
`backend/retrieval/safeguard.py`.

- Plan and measurements: `docs/agent-track/SAFEGUARDS-PLAN.md`
- Benchmark harness: `backend/benchmarks/munin_bench/guard/`
- Weights: `/opt/munin/data/models/guard/*.gguf`, mounted read-only, installed
  by `deploy.sh guard` from a staged conversion (`backend/scripts/guard/build_gguf.sh`)
- GPUs: never. `--n-gpu-layers 0`, and the container gets no device access.

Measured on hugin (Ryzen 9 9900X), q8_0, 2026-12-17:

| threads | p50 | p95 | checks/s at 8 concurrent |
|---|---|---|---|
| 6 | 189 ms | 336 ms | ~12 |
| 12 | 144 ms | 277 ms | ~21 |
