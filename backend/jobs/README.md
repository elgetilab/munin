# munin_jobs: the Munin jobs broker

Runs users' scripts and notebooks on sleipnir through SLURM, each under a
throwaway pool account (`munin-job-001`..`032`), with no network, in a
curated Apptainer image. Design: `docs/MUNIN-JOBS-PLAN.md` (app side),
`docs/MUNIN-JOBS-INTERFACES.md` (the contract this package follows) and the
Hugin repo's `docs/MUNIN-JOBS-CLUSTER.md` (cluster side).

Live for every user since 2026-12-22 (the "Compute" page). A FastAPI
service on the hugin host, listening only on a unix socket.
Retrieval forwards `/api/jobs/*` and `/api/admin/jobs*` to it with the
`/api` prefix removed and sets `X-Munin-User` / `X-Munin-Email` /
`X-Munin-Admin-Email`; the broker trusts the socket.

## Layout

| Module | What |
|---|---|
| `app.py` | the HTTP routes (`create_app(config, backend, jobdirs, mailer, clock)`) |
| `service.py` | shared core: wire models, capacity, queue positions, cancel, end-of-job handling |
| `poller.py` | `tick()`: poll SLURM, dispatch within the ceiling, clean up |
| `db.py` | SQLite (WAL); `transition()` is the only way to change a job's state |
| `states.py` | allowed transitions, SLURM state mapping |
| `limits.py` | per-user limits, admin overrides, pause, the global close |
| `pool.py` | uid lease, release after the cleanup checks, quarantine |
| `slurm.py` | `SlurmBackend` protocol, `SudoSlurm` (real; checks SLURM enforcement again before each sbatch), `CommandRunner` |
| `fake_slurm.py` | `FakeSlurm`: deterministic, clock-driven, for tests and laptops |
| `jobdir.py` | `LocalJobDirs` (fake mode), `SshJobDirs` (the `munin-jobdir` helper on sleipnir through a forced-command key), `SudoJobDirs` (the helper on this host, single-host trial) |
| `preflight.py` | startup checks of the real backend: job node, quota, helper hash, SLURM enforcement, pool users |
| `jobscript.py` | the generated `job.sh` / `job.json` |
| `paths.py` | path rules and symlink-proof file access |
| `mail.py` | `SmtpMailer` (JOBS_SMTP_* then SMTP_*), `RecordingMailer` |
| `config.py` | defaults, `backend/config/munin-jobs.yml`, environment |

Outside this directory: `backend/scripts/munin-jobdir` (root helper),
`backend/config/munin-jobs.{yml,service}`,
`backend/config/sudoers.d/munin-jobs.template`, and the `jobs` mode of
`backend/deploy.sh` (plus its `sudoers` mode for the sudo rules).

## Run it locally (fake SLURM)

```
cd backend/jobs
pip install -r requirements.txt
python -m munin_jobs serve --fake --socket /tmp/jobs/broker.sock --root /tmp/jobs/root --db /tmp/jobs/jobs.db
curl --unix-socket /tmp/jobs/broker.sock http://broker/health
```

`--fake` uses FakeSlurm with the real clock (`MUNIN_JOBS_FAKE_START_S`,
`MUNIN_JOBS_FAKE_RUN_S`), plain directories and a mailer that only logs. An
entry file whose name contains `fail`, `timeout`, `oom` or `hang` ends that
way, so the Jobs page can show every state.

## Test

```
pytest backend/jobs/tests -q
```

No network, no sudo, no SLURM. The real backend (`SudoSlurm`,
`SshJobDirs`, `SudoJobDirs`, the preflight) is tested with a stubbed command
runner that asserts the exact argv; `test_remote.py` also renders the
sudoers file, runs `deploy_jobs` in dry-run mode against scratch paths and
checks the helper's `whereami` hash line.

## Deploy

The cluster side comes first and is the Hugin repo's: its
`docs/MUNIN-JOBS-RUNBOOK.md` is the whole order (slurmdbd,
accounts and the people import, slurm.conf on both nodes, pool users,
storage and the helper on sleipnir, images, enforcement, then this broker).
This repo's part:

1. `sudo ./deploy.sh jobs` on hugin. Creates `munin-jobs` with uid = gid =
   61000 (renumbers an older `--system` user and its directories), installs
   the broker and a reference copy of `munin-jobdir` in
   `/opt/munin/services/jobs`, generates the broker's key
   (`/opt/munin/data/jobs/ssh/id_munin_jobdir`, never replaced), pins
   sleipnir's host key from root's `known_hosts` (or `ssh-keyscan`, with a
   fingerprint to compare), and prints:

   ```
   MUNIN_JOBS_BROKER_PUBKEY="ssh-ed25519 AAAA... munin-jobs-broker@hugin"
   MUNIN_JOBDIR_SRC=<munin checkout on sleipnir, same commit>/backend/scripts/munin-jobdir
   ```

   for sleipnir's cluster.env. Hugin's `sudo ./deploy.sh munin-jobs-node`
   on sleipnir then installs the helper and the forced-command wrapper and
   adds the key as
   `from="10.77.77.1",restrict,command="/usr/local/sbin/munin-jobs-node"`
   to root's `authorized_keys` (port 22; no sshd drop-in, nothing to do
   with the jump host on 2222).
2. `sudo ./deploy.sh sudoers`: sbatch/scancel as the pool users; no
   munin-jobdir rule with the ssh transport.
3. With `JOBS_BACKEND` unset in cluster.env (the preview switch,
   `JOBS_BACKEND=fake`, keeps FakeSlurm), the broker's preflight must pass:
   helper on sleipnir with a project quota, the same helper hash as the
   reference copy, `AccountingStorageEnforce=associations,limits,qos`, the
   32 pool users here. It exits 2 and says which check failed
   (`journalctl -u munin-jobs -n 50`). Pause new jobs in the admin Jobs tab,
   run Hugin's isolation test, then the admin trial.
   The enforcement check is repeated before every sbatch (a pass is
   trusted for `enforce_check_s`, default 120 s; a failure is asked again
   after 15 s): if enforcement is rolled back while the broker runs, it
   logs "not submitting to SLURM" with the fix (Hugin step 7) and queued
   jobs stay queued (`wait_reason: slurm`) until it is back. With
   `MUNIN_JOBS_REQUIRE_ENFORCE=0` it only logs an UNSAFE warning.

How the broker reaches the helper (`jobdir_transport` in
`munin-jobs.yml`, or `MUNIN_JOBS_JOBDIR_TRANSPORT` in cluster.env): `ssh`
(default, the cluster) or `sudo` (a single host where the broker and the
jobs share the machine; an admin trial only). After a change to
`backend/scripts/munin-jobdir`: `deploy.sh jobs` here and, at the same
commit, Hugin `deploy.sh munin-jobs-node` on sleipnir, or the broker
refuses to start (helper hash).

Job mail: `JOBS_SMTP_HOST`, `_PORT`, `_USERNAME`, `_PASSWORD`, `_SENDER` in
cluster.env (falling back to `SMTP_*`; unset means no mail, logged as
`mail skipped`), then `sudo systemctl restart munin-jobs`. `MUNIN_PRODUCT_NAME` there is the
name the mails use ([PRODUCT-NAME.md](../../docs/PRODUCT-NAME.md)).

Smoke test without a browser (the seven admin trials of Hugin's runbook
step 11, through the socket): `sudo python3
backend/scripts/munin-jobs-trial.py [--email <address>]`; 7/7 and a clean
pool at go-live.

Rollback to the preview: `JOBS_BACKEND=fake` in cluster.env and
`sudo ./deploy.sh jobs`. Pause without a rollback: the admin Compute tab.
