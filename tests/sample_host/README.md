# Sample host

An invented application with its own login, with Munin inside. It shows what
[EMBEDDING.md](../../docs/EMBEDDING.md) asks of a host, and CI uses it to prove that
gateway, retrieval and host work together.

| File | What it is |
|---|---|
| `host.py` | The host. Python's standard library only. Copy from it. |
| `check.py` | Uses Munin through the host over HTTP, as its people and as an attacker. |
| `compose.yml` | What differs from Munin's compose files. |

Run it with `backend/scripts/ci/run_sample_host.sh` from the root of the repo. You need Docker
with Compose 2.24 or newer. A stub answers instead of a language model, `munin-auth` does not
run, no port is published, and everything is removed at the end. The first run builds the
retrieval image, which takes several minutes and 2.6 GB.

The people have their passwords in `host.py`. A real host has its own login, keeps sessions
in a database, and runs behind TLS.
