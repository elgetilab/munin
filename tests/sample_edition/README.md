# Sample edition

An edition is a repo of its own that builds on Munin without changing it. This one is
small and invented: "Wheelhouse", a bicycle workshop whose assistant can look up repair
prices. Copy it as a start. Munin's CI builds and boots it on every push, so a change in
Munin that breaks it is noticed there.

| File | What it is |
|---|---|
| `.env.example` | Settings. All of them are Munin's own, except `EDITION_BASE_IMAGE`. |
| `.env.example`, `MUNIN_PRODUCT_NAME` | What the assistant calls itself. Logo and colours: [PRODUCT-NAME.md](../../docs/PRODUCT-NAME.md). |
| `compose.yml` | What differs from Munin's compose file. |
| `Dockerfile` | Munin's retrieval image plus the extension. |
| `extensions/wheelhouse/` | One tool, `repair_price`. See [EXTENSIONS.md](../../docs/EXTENSIONS.md). |
| `cases/`, `checks.py` | One test case and one check for it. See "Your own cases" in the [benchmarks README](../../backend/benchmarks/README.md). |
| `check.sh`, `compose.stub.yml` | Builds, starts and tests all this without a language model. |

## Make your own

You need Docker Compose 2.24 or newer.

1. Copy this folder into a new repo and add Munin at a release tag, in the folder `munin`:

   ```bash
   git submodule add https://github.com/elgetilab/munin munin
   git -C munin checkout v1.1.0        # the first release with extensions
   cp .env.example .env
   ```

2. Replace `wheelhouse` everywhere with your name, and the extension, the case and the check
   with yours. The stub in `compose.stub.yml` calls the one tool it is told to, so name your
   tool there.
3. Test it: `pip install httpx`, then `./check.sh`. It uses the ports in `.env`, on 127.0.0.1
   only.
4. Run it with a real model: set `LLM_BASE_URL`, `LLM_MODEL_NAME` and `SEARXNG_SECRET` in
   `.env`. Then build Munin's image and start:

   ```bash
   docker build -t wheelhouse-base:local \
     --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu \
     --build-arg WITH_SCIHUB=0 munin/backend/retrieval
   docker compose up -d --build
   ```

   This is the backend only. The web page and the login are Munin's frontend, see
   [INSTALL.md](../../INSTALL.md).

With a published image ([IMAGES.md](../../docs/IMAGES.md)) set
`EDITION_BASE_IMAGE=ghcr.io/elgetilab/munin-retrieval:<version>` and leave the first build
out, also in `check.sh`. Use the version of the tag in `munin`.

**To move to the next release**, check out its tag in `munin`, read "For downstream editions"
in Munin's CHANGELOG, and run `./check.sh`.

## Worth knowing

- **Change nothing in `munin/`.** If something is missing there, it belongs into Munin.
- **`check.sh` proves the wiring, not the answers.** The tool is offered, runs, and its result
  comes back. How a real model answers is measured by the same cases against a real one.
- **Relative paths** in `.env` and the compose files start at `munin/backend/docker`.
