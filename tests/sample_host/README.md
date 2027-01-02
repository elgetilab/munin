# Sample host

An invented application with its own login, with Munin inside. It shows what
[EMBEDDING.md](../../docs/EMBEDDING.md) asks of a host, and CI uses it to prove that
page, gateway, retrieval and host work together. It has neither the corpus nor the science
pack, so it also proves that Munin does its work without them.

| File | What it is |
|---|---|
| `host.py` | The host. Python's standard library only. Copy from it. |
| `check.py` | Uses Munin through the host over HTTP, as its people and as an attacker. |
| `browser.mjs` | Opens the host in a real browser and uses Munin in its tab. |
| `watch.py` | Notes what Munin asks outside, and modules of switched-off packs. |
| `encoder.py` | Makes a small encoder for uploaded documents. It compares spelling, not meaning. |
| `compose.yml` | What differs from Munin's compose files. |

Run it with `backend/scripts/ci/run_sample_host.sh` from the root of the repo. You need Docker
with Compose 2.24 or newer, and Node for the browser: `npm ci` and
`npx playwright install chromium` in `frontend/webui`, once. A stub answers instead of a language
model, and `munin-auth` does not run. Only the host gets a port, a free one on 127.0.0.1, and
everything is removed at the end. The first run builds the retrieval image, which takes several
minutes and 2.6 GB, and the sandbox, 2 GB. To look at it yourself, run it with `KEEP=1` and open the address it prints.

The people have their passwords in `host.py`. A real host has its own login, keeps sessions
in a database, and runs behind TLS.
