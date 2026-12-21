# munin_jobs: the Munin jobs broker

Runs users' scripts and notebooks on sleipnir through SLURM, each under a
throwaway pool account (`munin-job-001`..`032`), with no network, in a
curated Apptainer image. Design: `docs/MUNIN-JOBS-PLAN.md` (app side),
`docs/MUNIN-JOBS-INTERFACES.md` (the contract this package follows) and the
Hugin repo's `docs/MUNIN-JOBS-CLUSTER.md` (cluster side).

A FastAPI service on the hugin host, listening only on a unix socket.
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
| `slurm.py` | `SlurmBackend` protocol, `SudoSlurm` (real), `CommandRunner` |
| `fake_slurm.py` | `FakeSlurm`: deterministic, clock-driven, for tests and laptops |
| `jobdir.py` | `LocalJobDirs` (fake mode), `SudoJobDirs` (the `munin-jobdir` helper) |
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
`SudoJobDirs`) is tested with a stubbed command runner that asserts the
exact argv.

## Deploy (not done yet)

`sudo ./deploy.sh jobs` then `sudo ./deploy.sh sudoers`. Before the first
real job: the cluster prerequisites (partition, QOS, pool accounts,
`/srv/munin-jobs`, Apptainer and images) and the isolation tests in the
cluster doc. `/srv/munin-jobs` is NFS with `root_squash` on hugin, so the
`munin-jobdir` helper has to run where the files and the job processes are
(sleipnir); its interface stays the same.
