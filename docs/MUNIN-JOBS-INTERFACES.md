# Munin jobs: interfaces for the J1-J4 build

Status: contract, 2026-12-21. Written so three builders (broker, API, webui)
can work at the same time from branch `varghele/jobs-base`. Read with
[MUNIN-JOBS-PLAN.md](MUNIN-JOBS-PLAN.md) (app side) and the Hugin repo's
`docs/MUNIN-JOBS-CLUSTER.md` (cluster side). Where this file and the plan
differ, this file wins for J1-J4.

Scope: J1 broker, J2 API (retrieval + gateway + BACKEND-API.md), J3 Jobs
page, J4 admin Jobs tab. Not in scope: J5 chat tools, J6 monitoring. The
`origin` and `conversation_id` fields exist so J5 can fill them later;
nothing in this build sets `origin` to `chat`.

Everything runs and is tested against the fake SLURM backend (section 3).
The real backend (`sudo -u munin-job-NNN sbatch` and friends, the
`munin-jobdir` helper) is written but only unit-tested with a stubbed
command runner. No builder deploys, pushes, uses sudo or writes to
`/opt/munin`, `/srv/munin-jobs`, the VPS or sleipnir.

Shared typed definitions, kept exactly in step with this file:

- `backend/jobs/munin_jobs/models.py` (pydantic v2, the broker's wire models)
- `frontend/webui/src/lib/jobsTypes.ts` (the same shapes for the webui)

Retrieval does not import `models.py` (its container is built from
`backend/retrieval` only); it forwards bodies unchanged.

## 0. Numbers and names

| What | Value | Where it is set |
|---|---|---|
| Per user: queued + running jobs | 2 | `limits.max_active` |
| Per user: GPU jobs (queued + running) | 1 | `limits.max_gpu_jobs` |
| Per job: CPUs | 1..8 | `limits.max_cpus` |
| Per job: memory | 1..32 GiB | `limits.max_mem_gb` |
| Per job: time | 1..240 min | `limits.max_time_min` |
| Per job: GPUs | 0 or 1 | fixed |
| Per job: inputs | 2 GiB (2147483648 bytes), at most 1000 files | `limits.max_input_bytes`, `limits.max_files` |
| Per job: results | 10 GiB (10737418240 bytes) | `limits.max_output_bytes` |
| Per user: drafts | 3 | `limits.max_drafts` |
| Per user: files kept (ended jobs' inputs and results, active jobs' inputs) | 30 GiB, checked at submit | `limits.max_retained_bytes` |
| Per running job: disk (in + work + out, log included) | 12 GiB project quota | `munin-jobdir lease` (broker refuses to start without a quota) |
| Log kept after the end | the last 100 MiB (1 MiB, at most half the results limit, after `output_too_large`) | config `log_keep_bytes` |
| Uploads | one at a time per job (409 `upload_busy`) | broker |
| Results kept | 3 days after the end | `limits.retention_days` |
| Drafts kept | 1 day after creation | config `draft_ttl_hours: 24` |
| All Munin jobs together | 8 CPUs, 48 GiB, 1 GPU | config `ceiling` (matches the SLURM QOS `GrpTRES`) |
| Weekly drain | Monday 04:00, about 2 h, Europe/Berlin | config `drain` |
| Pool | `munin-job-001`..`munin-job-032`, UIDs 61001-61032 | config `pool` |
| Images | `sci-python`, `pytorch-cuda` | config `images` |
| Poll interval | 15 s | config `poll_seconds` |

The ceiling is 8 CPUs / 48 GiB / 1 GPU (the plan's first 16/64 proposal is
superseded).

GiB everywhere: `mem_gb: 32` means SLURM `--mem=32G`, which SLURM reads as
GiB. Byte counts are integers. Times on the wire are ISO 8601 UTC with a
`Z` suffix and whole seconds, e.g. `2026-12-21T10:15:00Z`. Durations are
integer seconds unless the field name says `_min`.

Job ids: `j` + 12 lowercase hex characters (`j3f9a0c1b2d4e`), random
(`secrets.token_hex(6)`), used as the directory name under the jobs root.
User keys are the `X-Munin-User` value (`u<id>`), see section 5.

## 1. Broker (`backend/jobs/`)

A FastAPI service on the hugin host (not in Docker; it needs sudo for the
pool uids), run by systemd as the system user `munin-jobs`, listening only
on a unix socket. Same packaging pattern as `backend/review`: the package
directory is `munin_jobs`, tests import it after putting `backend/jobs` on
`sys.path`.

### 1.1 Package layout

```
backend/jobs/
  README.md                 how to run it (fake mode) and test it
  requirements.txt          fastapi, uvicorn, pydantic>=2, pyyaml (+ httpx, pytest for tests)
  munin_jobs/
    __init__.py
    __main__.py             `python -m munin_jobs serve [--fake] [--socket P] [--root D] [--db F] [--config Y]`
    models.py               wire models (shared contract, section 4)
    config.py               JobsConfig: env + YAML, defaults from section 0
    db.py                   SQLite store (section 2.3), one connection per call, WAL
    states.py               state machine: allowed transitions, SLURM state mapping (section 2)
    limits.py               per-user and ceiling checks (section 2.4)
    pool.py                 uid pool lease / release / quarantine (section 2.5)
    clock.py                Clock protocol, RealClock, FakeClock (section 3.3)
    slurm.py                SlurmBackend protocol, SlurmStatus, SudoSlurm, CommandRunner (section 3)
    fake_slurm.py           FakeSlurm (section 3.2)
    jobdir.py               JobDirs protocol, LocalJobDirs, SudoJobDirs (section 3.4)
    jobscript.py            job.sh and job.json generation (section 3.5)
    poller.py               dispatch + poll + end handling + cleanup, `tick()` (section 2.6)
    mail.py                 Mailer protocol, SmtpMailer, RecordingMailer (section 2.7)
    app.py                  create_app(config, backend, jobdirs, mailer, clock) -> FastAPI
  tests/
    conftest.py             app + FakeSlurm + FakeClock + LocalJobDirs(tmp_path) + RecordingMailer
    test_*.py
backend/scripts/munin-jobdir        root helper (bash), real mode only (section 3.4)
backend/config/munin-jobs.yml       defaults (section 0), images, pool, drain
backend/config/munin-jobs.service   systemd unit
backend/config/sudoers.d/munin-jobs.template
```

`deploy.sh jobs` creates the broker user `munin-jobs` (uid = gid = 61000,
the same on sleipnir), installs the package to `/opt/munin/services/jobs`
(venv there), the unit, the config to `/opt/munin/config/munin-jobs.yml`
and a reference copy of the helper to
`/opt/munin/services/jobs/munin-jobdir` (0644; the preflight hashes it).
With the ssh transport (default) it also makes the broker's key and pins
sleipnir's host key under `/opt/munin/data/jobs/ssh` and prints the
`MUNIN_JOBS_BROKER_PUBKEY` line for sleipnir's cluster.env; with the sudo
transport (single-host trial) it installs the helper to
`/usr/local/sbin/munin-jobdir` instead. `deploy.sh sudoers` also renders and
validates the munin-jobs sudoers file (no munin-jobdir rule with ssh).

### 1.2 Configuration

Environment (the unit sets these; `--fake` and flags override for dev):

| Variable | Default | Meaning |
|---|---|---|
| `MUNIN_JOBS_SOCKET` | `/opt/munin/run/jobs/broker.sock` | unix socket to listen on (mode 0660) |
| `MUNIN_JOBS_DB` | `/opt/munin/data/jobs/jobs.db` | SQLite file |
| `MUNIN_JOBS_ROOT` | `/srv/munin-jobs` | job directories root |
| `MUNIN_JOBS_CONFIG` | `/opt/munin/config/munin-jobs.yml` | YAML (section 0 values) |
| `MUNIN_JOBS_BACKEND` | `slurm` | `slurm` or `fake` |
| `MUNIN_JOBS_SACCT` | `1` | `0` when accounting is off: end state from `out/exit_code` |
| `MUNIN_JOBS_CHAT_URL` | `https://chat.${MUNIN_DOMAIN}` | base for links in mail: `<url>/compute/<id>` |
| `JOBS_SMTP_HOST` etc. | falls back to `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_SENDER` | mail; unset host means no mail, logged |
| `MUNIN_JOBS_FAKE_START_S` | `5` | fake: seconds from submit to start |
| `MUNIN_JOBS_FAKE_RUN_S` | `20` | fake: run length of a normal job |
| `MUNIN_JOBS_JOBDIR_TRANSPORT` | `ssh` | `ssh`: munin-jobdir on sleipnir through the forced-command key; `sudo`: on this host (single-host trial) |
| `MUNIN_JOBS_SSH_TARGET` | `root@10.77.77.2` | where the forced command lives |
| `MUNIN_JOBS_SSH_KEY` | `/opt/munin/data/jobs/ssh/id_munin_jobdir` | the broker's private key (0600, owned by `munin-jobs`) |
| `MUNIN_JOBS_SSH_KNOWN_HOSTS` | `/opt/munin/data/jobs/ssh/known_hosts` | sleipnir's pinned host key |
| `MUNIN_JOBS_REQUIRE_JOB_NODE`, `_QUOTA`, `_HELPER_MATCH`, `_ENFORCE` | `1` | startup checks (3.4); `0` turns one into a warning, admin-only trial |

YAML only: `jobdir_ssh_control_dir` (`/opt/munin/data/jobs/ssh`, the
ControlMaster socket), `jobdir_ssh_parallel` (`4` ssh calls in flight),
`jobdir_helper_copy` (`/opt/munin/services/jobs/munin-jobdir`),
`jobdir_helper` (`/usr/local/sbin/munin-jobdir`, sudo transport only).

The socket directory `/opt/munin/run/jobs/` is persistent (created by
deploy), not a systemd `RuntimeDirectory`: retrieval mounts the directory,
and a directory removed and recreated under a bind mount would leave the
container looking at the old one (the same trap as the Caddy single-file
mount).

### 1.3 Internal HTTP API (unix socket)

The broker's routes are the public routes with the `/api` prefix removed.
Retrieval maps `/api/jobs/...` to `/jobs/...` and `/api/admin/jobs...` to
`/admin/jobs...` and forwards method, query string, body and the headers
below. Request and response bodies are exactly the public ones in section
4; status codes and error codes too.

Headers retrieval sets (it never copies client headers through):

| Header | On | Meaning |
|---|---|---|
| `X-Munin-User` | every `/jobs` route | the caller's user key; required, else 401 `unauthorized` |
| `X-Munin-Email` | every `/jobs` route | the caller's primary address; the broker stores it as the job's mail address on create and refreshes it on submit |
| `X-Munin-Admin-Email` | every `/admin` route | the admin who called; recorded as `updated_by` / `cancelled_by_admin`. The broker trusts the socket: retrieval has done the admin check |
| `Content-Type`, `Content-Length` | uploads | passed through |

Extra broker-only route: `GET /health` -> `{"ok": true, "backend": "fake"|"slurm", "version": "<pkg version>"}`.

`GET /jobs/cluster` (public `GET /api/jobs/cluster`, the Compute page's
"Cluster load" card): every node's allocated CPUs, allocated memory and
GPUs, per-GPU memory where known, and the cluster's running and pending
job counts. Aggregates only, never job, user or pool names; the same answer
for every signed-in user (`X-Munin-User` required, as `/jobs/options`).
Sources: `scontrol show node --oneliner` (all nodes; memory is SLURM's
AllocMem, not in use), `squeue -a -h -o %T`, and `nvidia-smi` locally for
the broker's own host (hugin) and over the jobdir ssh transport for the
job node (forced-command verb `gpus`, no arguments, wrapper timeout 10 s,
`OPTIONAL_REMOTE_VERBS` in `jobdir.py`: a wrapper that does not know it
yet, or a failing nvidia-smi, gives `gpus: null` for that node and
nothing else changes). `load.py` caches the answer for 15 s with one
refresh in flight, and waits at most 8 s for the job node's GPUs (a slower
answer is used by the next refresh, if it is at most two cache lifetimes
old). `gpus_alloc` counts `gres/gpu` plus the GPUs that allocated
`gres/shard` fill (shards per GPU from CfgTRES, rounded up, capped at the
node's GPUs), a lower bound when shard jobs spread over several GPUs.
Rollout: the Hugin wrapper with the `gpus` verb goes first. Broker first
also works, but the older wrapper then logs a refusal ("unknown verb gpus")
on the job node about every 15 s while Compute pages are open. scontrol or
squeue failing: 503 `cluster_unavailable`. Shape in shared/docs/BACKEND-API.md 4.27.

Socket access is the trust boundary: only root and group `munin-jobs` can
connect. The retrieval container runs as root and mounts the directory.

## 2. Job record and state machine

### 2.1 States

| State | Meaning | Has files | Counts toward `max_active` |
|---|---|---|---|
| `draft` | created, inputs uploading, editable | `in/` | no (counts toward `max_drafts`) |
| `queued` | submitted; waiting in the broker (no SLURM id yet) or in SLURM (pending) | yes | yes |
| `running` | SLURM says RUNNING | yes | yes |
| `done` | ended, exit code 0 | yes, 3 days | no |
| `failed` | ended with a non-zero exit, or could not run (see `reason`) | yes, 3 days | no |
| `cancelled` | cancelled by the user or an admin before it ended | yes, 3 days | no |
| `timeout` | SLURM `TIMEOUT`: hit its time limit | yes, 3 days | no |
| `oom` | SLURM `OUT_OF_MEMORY`: hit its memory limit | yes, 3 days | no |
| `expired` | files deleted (3 days after the end, or the user deleted them); the row stays as history | no | no |

Ended states: `done`, `failed`, `cancelled`, `timeout`, `oom`. Active
states: `queued`, `running`.

### 2.2 Transitions

```
draft ──submit──> queued ──SLURM RUNNING──> running ──SLURM end──> done | failed | timeout | oom
  │                 │                          │
  │ DELETE          │ cancel                   │ cancel
  v                 v                          v
(row removed)    cancelled                  cancelled
                    │
                    └─ sbatch refused ─> failed (reason submit_error)

done | failed | cancelled | timeout | oom ──3 days or DELETE──> expired
draft older than 24 h ──cleanup──> (row and files removed)
```

Allowed transitions (`states.ALLOWED`), anything else is a bug and raises:

| From | To |
|---|---|
| `draft` | `queued` |
| `queued` | `running`, `cancelled`, `failed`, `done`, `timeout`, `oom` (a short job can start and end between two polls) |
| `running` | `done`, `failed`, `cancelled`, `timeout`, `oom` |
| `done`, `failed`, `cancelled`, `timeout`, `oom` | `expired` |

Draft deletion removes the row; it is not a state.

`reason` (string code, `null` when there is nothing to add):

| State | `reason` values |
|---|---|
| `queued` | `null` (see `wait_reason` instead) |
| `failed` | `exit_nonzero`, `submit_error`, `node_fail`, `output_too_large`, `lost` (SLURM has no record of it), `cancelled_externally` (SLURM CANCELLED without a broker cancel) |
| `cancelled` | `user`, `admin` |
| `timeout` | `time_limit` |
| `oom` | `memory_limit` |
| `done` | `null` |
| `expired` | `retention` or `deleted` |

`wait_reason`, only while `queued` (else `null`):

| Value | Meaning, as the page says it |
|---|---|
| `capacity` | Munin jobs together are at their ceiling (8 CPUs, 48 GiB, 1 GPU) |
| `pool` | no free pool account; waits for one to be cleaned |
| `slurm` | handed to SLURM, waiting for sleipnir (people's jobs go first) |
| `maintenance` | its time limit would cross the Monday 04:00 drain; starts after it |
| `paused` | an admin closed Munin jobs for now (global `accepting: false`) |

SLURM state mapping (`states.from_slurm`):

| SLURM | Job state / reason |
|---|---|
| `PENDING`, `CONFIGURING`, `REQUEUED` | `queued` (`wait_reason` `slurm`, or `maintenance` when the SLURM reason is `ReqNodeNotAvail`, `Reservation` or the node is draining) |
| `RUNNING`, `COMPLETING` | `running` |
| `COMPLETED` | `done` if exit code 0, else `failed`/`exit_nonzero` |
| `FAILED` | `failed`/`exit_nonzero` |
| `TIMEOUT` | `timeout`/`time_limit` |
| `OUT_OF_MEMORY` | `oom`/`memory_limit` |
| `CANCELLED` | `cancelled`/(`user` or `admin` if the broker sent it) else `failed`/`cancelled_externally` |
| `DEADLINE` for a job that never started | stays `queued` (`wait_reason` `maintenance`): SLURM dropped it because it could no longer end before the drain; the directory is reclaimed, the uid released through the checks, and dispatch submits it again after the drain. With a cancel request: `cancelled` |
| `NODE_FAIL`, `BOOT_FAIL`, `PREEMPTED`, `DEADLINE` (after a start) | `failed`/`node_fail` (jobs are submitted with `--no-requeue`, so SLURM never reruns one in its half-filled work dir) |
| gone from squeue and sacct | `failed`/`lost` |

### 2.3 Storage (SQLite)

```
jobs(
  id TEXT PRIMARY KEY, user_key TEXT NOT NULL, user_email TEXT NOT NULL,
  name TEXT NOT NULL, image TEXT NOT NULL, entry TEXT, args TEXT NOT NULL,   -- args: JSON list
  cpus INT, mem_gb INT, gpus INT, time_min INT, notify INT NOT NULL,
  origin TEXT NOT NULL DEFAULT 'page', conversation_id TEXT, rerun_of TEXT,
  state TEXT NOT NULL, reason TEXT, exit_code INT,
  slurm_job_id TEXT, pool_user TEXT, cancel_requested_by TEXT,             -- 'user' | 'admin' | NULL
  input_bytes INT NOT NULL DEFAULT 0, output_bytes INT,
  cpu_seconds INT, max_rss_mb INT, elapsed_s INT,
  created_at TEXT NOT NULL, submitted_at TEXT, started_at TEXT, ended_at TEXT,
  expires_at TEXT, notified_at TEXT, cancelled_by_admin TEXT)
job_inputs(job_id TEXT, path TEXT, size INT, PRIMARY KEY (job_id, path))  -- manifest of in/
job_events(id INTEGER PRIMARY KEY, job_id TEXT, at TEXT, from_state TEXT, to_state TEXT, detail TEXT)
pool(user TEXT PRIMARY KEY, uid INT UNIQUE, state TEXT,                    -- free | leased | quarantined
     job_id TEXT, since TEXT, note TEXT)
user_settings(user_key TEXT PRIMARY KEY, user_email TEXT, paused INT NOT NULL DEFAULT 0,
     max_active INT, max_gpu_jobs INT, max_cpus INT, max_mem_gb INT, max_time_min INT,
     note TEXT, updated_by TEXT, updated_at TEXT)                           -- NULL limit = default
settings(key TEXT PRIMARY KEY, value TEXT)                                 -- accepting, notice
```

Every state change goes through one function (`db.transition(job_id,
to_state, **fields)`) that checks `states.ALLOWED` and appends a
`job_events` row in the same transaction.

### 2.4 Limits (`limits.py`)

Effective per-user limits = config defaults, each overridden by a non-null
`user_settings` column. Admin overrides may not exceed the ceiling (CPUs 8,
memory 48 GiB, time 240 min; `max_gpu_jobs` 0 or 1; `max_active` 0..8).

Checked at create/patch (resource fields only, so the form gets early
feedback) and again at submit (all of them):

1. user paused -> 403 `jobs_paused`
2. global `accepting` false -> 503 `jobs_closed` (message = the notice if set)
3. each resource within the effective limit -> 400 `resources_exceed_limit` (`field`, `limit`)
4. `gpus: 1` on an image without GPU support -> 400 `image_no_gpu`
5. at submit: entry set and present in `in/` -> 400 `entry_missing`
6. at submit: queued + running of this user + 1 > `max_active` -> 409 `limit_active` (`limit`)
7. at submit, GPU job: GPU jobs queued + running + 1 > `max_gpu_jobs` -> 409 `limit_gpu` (`limit`)
8. at create: drafts + 1 > `max_drafts` -> 409 `limit_drafts` (`limit`)
9. at submit: what the user's jobs keep (ended jobs' `input_bytes` +
   `output_bytes`, active jobs' `input_bytes`) + this job's inputs >
   `max_retained_bytes` -> 409 `limit_storage` (`limit`, `used`); deleting
   an ended job's files frees the space

The ceiling is not checked at submit; it decides dispatch (2.6). A job is
never refused for being bigger than the free capacity, only for being
bigger than the user's limits.

### 2.5 uid pool (`pool.py`)

- `lease(job_id) -> pool_user | None`: the free entry with the lowest uid
  that has been free longest is marked `leased`. `None` when none is free:
  the job stays `queued` with `wait_reason: pool`.
- A uid is leased at dispatch (2.6), not at submit.
- `release(pool_user)` after the job ended and its directory was
  reclaimed, only when `JobDirs.uid_clean(uid)` passes (no process of the
  uid left after `pkill -u`, no file owned by it outside the job dir, the
  SLURM job gone from squeue). Otherwise `quarantined` with a `note`; the
  admin tab shows it and can retry (`POST /api/admin/jobs/pool/{user}/release`).
- Invariant tested: never two jobs in `queued`-with-SLURM-id or `running`
  on one pool user.

### 2.6 Poller (`poller.py`)

`async def tick() -> None` does one pass; the service loop calls it every
`poll_seconds`, tests call it directly after `FakeClock.advance()`.

0. **Reconcile**: a queued job with a uid but no SLURM id whose lease is
   older than 120 s (the broker died between sbatch and storing the id, or
   sbatch raised without saying whether it ran): `backend.find(job_id)`
   looks for the SLURM job named `munin-<id>` (squeue, then sacct); found
   -> adopted (its id stored, polled as usual); not found -> `failed`/
   `submit_error` (`cancelled` when a cancel came in), directory
   reclaimed, uid released through the checks; SLURM unreachable -> next
   tick.
1. **Poll**: `backend.poll(ids)` for every job with a SLURM id in
   `queued`/`running`; apply the mapping in 2.2. On an end state:
   `JobDirs.kill_uid` first (SIGKILL every process of the uid and wait; while
   any is left the job stays as it is and the next poll tries again, so
   nothing can write on after the size check), then `JobDirs.reclaim`
   (chown back); on COMPLETED or FAILED the program's status from
   `out/exit_code` wins over SLURM's; the log is cut to its last
   `log_keep_bytes`; measure `output_bytes` (`work/` + `out/`);
   over `max_output_bytes` -> state `failed`/`output_too_large`, `work/`
   is emptied and the log cut to its last 1 MiB (at most half the
   limit); fetch `backend.accounting()` into
   `cpu_seconds`, `max_rss_mb`, `elapsed_s`; set `ended_at`, `expires_at =
   ended_at + retention_days`; release the uid (2.5); send mail (2.7).
2. **Dispatch**: queued jobs without a SLURM id, oldest `submitted_at`
   first, first fit: a job is dispatched when (CPUs, memory, GPUs) of all
   jobs with a SLURM id in `queued`/`running` plus this job stay within the
   ceiling, the global `accepting` is true, its time limit does not cross
   the next drain (else `wait_reason: maintenance`, retried next tick), and
   a uid can be leased. Dispatch = `JobDirs.lease` (chown to the uid),
   write `job.sh` and `job.json`, `backend.submit()` with
   `deadline` = start of the next drain, so SLURM itself never starts a
   job (pending behind people's jobs) that would run into the drain. A refused sbatch ->
   `failed`/`submit_error`, uid released. Any other exception from
   `submit()`: `backend.find()` decides (adopt, or end as above).
3. **Cleanup**: ended jobs past `expires_at` -> `JobDirs.delete`, state
   `expired`/`retention`; drafts older than `draft_ttl_hours` -> row and
   directory removed.
4. **Queue positions** are computed on read, not stored: 1-based rank of
   the job among all `queued` Munin jobs (all users) by `submitted_at`.

Cancel (user or admin): a queued job without a SLURM id goes straight to
`cancelled`; otherwise `backend.cancel()` is sent, `cancel_requested_by`
is set, and the job ends at the next poll when SLURM reports CANCELLED.
The API returns the job as it is after the request (still `queued` or
`running` for the second case, with `cancel_requested: true`).

### 2.7 Mail (`mail.py`)

`Mailer.send(to: str, subject: str, body: str) -> bool`. `SmtpMailer`
follows `backend/review/munin_review/notify.py` (`JOBS_SMTP_*` falling back
to `SMTP_*`, STARTTLS, never raises). `RecordingMailer` keeps a list for
tests.

Sent once per job (`notified_at` set in the same transaction as the end
state), only when `notify` is true, for `done`, `failed`, `timeout`, `oom`,
and for `cancelled` with reason `admin`. Not for a user's own cancel, not
for `expired`.

- Subject: `Your Munin job "<name>" finished` (done), `... failed`
  (failed, timeout, oom), `... was cancelled by an admin`.
- Body: state in words, the reason in words, runtime, the link
  `<MUNIN_JOBS_CHAT_URL>/compute/<id>`, and when the files expire. No output,
  no log lines.

## 3. Backends

### 3.1 `SlurmBackend` (`slurm.py`)

```python
@dataclass(frozen=True)
class SubmitSpec:
    job_id: str
    pool_user: str            # "munin-job-007"
    job_dir: str              # "<root>/<job_id>"
    cpus: int
    mem_gb: int
    gpus: int                 # 0 or 1
    time_min: int
    entry: str                # path under in/
    image: str

@dataclass(frozen=True)
class SlurmStatus:
    slurm_id: str
    state: str                # SLURM state name, upper case, or "GONE"
    reason: str | None        # pending reason (squeue %r)
    exit_code: int | None
    start: datetime | None
    end: datetime | None

@dataclass(frozen=True)
class Accounting:
    elapsed_s: int
    cpu_seconds: int
    max_rss_mb: int | None

@dataclass(frozen=True)
class NodeInfo:
    name: str                 # "sleipnir"
    state: str                # "IDLE", "MIXED", "DRAIN", ...
    cpu_load: float | None
    cpus_alloc: int
    cpus_total: int

class SubmitError(Exception): ...

class SlurmBackend(Protocol):
    name: str                                                    # "fake" | "slurm"
    async def submit(self, spec: SubmitSpec) -> str: ...         # SLURM job id; raises SubmitError
    async def cancel(self, slurm_id: str, pool_user: str) -> None: ...
    async def poll(self, slurm_ids: list[str]) -> dict[str, SlurmStatus]: ...  # every id present; unknown -> state "GONE"
    async def accounting(self, slurm_id: str) -> Accounting | None: ...
    async def node_info(self) -> NodeInfo | None: ...
    async def find(self, job_id: str) -> str | None: ...        # SLURM id of munin-<job_id>; BackendError if SLURM cannot say
```

`SudoSlurm(runner: CommandRunner, *, sacct: bool)` is the real one.
`CommandRunner.run(argv: list[str], timeout: float) -> RunResult(returncode,
stdout, stderr)`; tests stub it and assert the exact argv:

```
sudo -n -u munin-job-007 /usr/bin/sbatch --parsable --partition=munin-jobs --account=munin-jobs \
    --chdir=<root>/<job_id>/work --no-requeue --job-name=munin-<job_id> --cpus-per-task=N --mem=<M>G --time=<min> \
    [--deadline=<next drain start, local time>] [--gres=gpu:batch:1] \
    --output=<root>/<job_id>/out/log.txt <root>/<job_id>/job.sh
sudo -n -u munin-job-007 /usr/bin/scancel <slurm_id>
/usr/bin/squeue --noheader --jobs=<id,id> --format=%i|%T|%r|%S          (no sudo)
/usr/bin/sacct --noheader --parsable2 --jobs=<id,id> --format=JobID,State,ExitCode,Start,End,ElapsedRaw,TotalCPU,MaxRSS
/usr/bin/scontrol show node sleipnir --oneliner
/usr/bin/squeue --noheader --name=munin-<job_id> --format=%i                                    (find)
/usr/bin/sacct --noheader --parsable2 --allusers --name=munin-<job_id> --starttime=now-7days --format=JobID
/usr/bin/scontrol show config                                         (preflight: AccountingStorageEnforce)
```

`--chdir` because pool users have no home: without it slurmd falls back to
`/tmp` and writes a warning into the job's log. `--no-requeue` because a
node failure (the Monday reboot) must not rerun a job from the start in a
half-filled work dir. `--deadline` (when the drain is enabled) makes SLURM
drop a job that pended so long it could no longer end before the drain
(state `DEADLINE`); the broker puts it back in its own queue.

With `sacct` off, an id missing from squeue is ended; the exit code comes
from `out/exit_code` (written by `job.sh`), `TIMEOUT`/`OUT_OF_MEMORY`
cannot be told apart and become `failed`/`exit_nonzero` (or `lost` with no
file).

### 3.2 `FakeSlurm` (`fake_slurm.py`)

For tests and for running the whole stack on a laptop. Deterministic: no
randomness, no wall-clock reads (time only from the injected `Clock`), and
it changes state only inside `poll()`.

```python
FakeSlurm(clock: Clock, jobdirs: JobDirs, *, start_after_s: int = 5, run_s: int = 20,
          ceiling: Ceiling = Ceiling(cpus=8, mem_gb=48, gpus=1))
fake.set_outcome(job_id, Outcome(kind, run_s=None, exit_code=None, start_after_s=None))
fake.fail_next_submit(message)     # next submit() raises SubmitError(message)
fake.forget(slurm_id)              # simulate a job SLURM lost: poll -> "GONE", sacct None
fake.hold(True|False)              # node draining: nothing starts while held
fake.jobs                          # dict slurm_id -> FakeJob, for assertions
```

- Ids: `"f1001"`, `"f1002"`, ... in submit order.
- `Outcome.kind`: `done` (COMPLETED, exit 0), `fail` (FAILED, exit 1),
  `timeout` (TIMEOUT at exactly `time_min * 60` s after start),
  `oom` (OUT_OF_MEMORY after `run_s / 2`), `hang` (RUNNING until cancel or
  its time limit, then TIMEOUT).
- Without `set_outcome`, the kind comes from the entry file name (so a
  person can drive it from the Jobs page): a name containing `fail`,
  `timeout`, `oom` or `hang` picks that kind; anything else is `done`.
- `poll()`: PENDING becomes RUNNING once `now >= submitted + start_after_s`,
  the fake node is not held, and the RUNNING fake jobs plus this one fit the
  ceiling; RUNNING ends at `start + run_s` with its kind. While RUNNING,
  each poll appends one line per elapsed whole second to `out/log.txt`
  (`[fake] t=<n>s`, at most 600 lines per poll); `done` also writes
  `work/result.txt` (`ok <job_id>\n`) and `work/table.csv` (`x,y\n1,2\n`).
- When a `done` or `fail` job ends and its `job.sh` exists, FakeSlurm runs
  that `job.sh` with a stub `apptainer` that exits with the program's code,
  and reports COMPLETED or FAILED by the script's own status (as SLURM
  does). A `job.sh` that swallowed the status would show up as COMPLETED.
- `find(job_id)`: the fake job submitted for that id, unless forgotten.
- `cancel()`: PENDING or RUNNING -> CANCELLED at the next poll.
- `accounting()`: `elapsed_s` = run length, `cpu_seconds = elapsed_s *
  cpus // 2`, `max_rss_mb = mem_gb * 1024 // 4` (`oom`: `mem_gb * 1024`).
- `node_info()`: `NodeInfo("sleipnir", "DRAIN" if held else "MIXED" if any
  running else "IDLE", None, cpus in use, 16)`.

In `--fake` mode the service uses `FakeSlurm` with the real clock and
`MUNIN_JOBS_FAKE_*` values, `LocalJobDirs` and `RecordingMailer` (mail
logged, not sent).

### 3.3 Clock (`clock.py`)

```python
class Clock(Protocol):
    def now(self) -> datetime: ...            # timezone-aware UTC
class RealClock: ...
class FakeClock:
    def __init__(self, start: datetime): ...
    def advance(self, seconds: float) -> None: ...
```

Every time-dependent decision in the broker (expiry, draft cleanup, drain
window, timestamps) reads the injected clock.

### 3.4 Job directories (`jobdir.py`)

```python
class JobDirs(Protocol):
    root: Path
    def path(self, job_id: str) -> Path: ...
    async def create(self, job_id: str) -> None: ...            # <root>/<id>/{in,work,out}, owned by the broker user
    async def lease(self, job_id: str, uid: int) -> None: ...   # chown -R to uid, mode 0700; fresh tmp/
    async def reclaim(self, job_id: str) -> None: ...           # delete tmp/, chown -R back to the broker user
    async def delete(self, job_id: str) -> None: ...
    async def read_log(self, job_id: str, offset: int, length: int) -> tuple[bytes, int]: ...  # (data, file size)
    async def usage_bytes(self, job_id: str, area: str) -> int: ...  # "in" | "work" | "out"
    async def uid_clean(self, uid: int) -> tuple[bool, str]: ...     # (clean, note)
    async def kill_uid(self, uid: int) -> tuple[bool, str]: ...      # (no process left, note)
    async def whereami(self) -> dict[str, str]: ...                  # {"node": ..., "quota": "xfs"|"ext4"|"none"}
```

At startup with `MUNIN_JOBS_BACKEND=slurm` the broker runs its preflight
(`preflight.py`) and refuses to start (exit 2, no restart) unless:

- `whereami` says the helper runs on the job node (`node`) and the job
  directories have project quotas (`quota`);
- `whereami`'s `helper=` (the sha256 of the helper file itself) equals the
  sha256 of `jobdir_helper_copy`, the copy `deploy.sh jobs` installed with
  this broker: the helper on sleipnir comes from a munin checkout there, so
  the two can drift; the message names the fix (pull that checkout, Hugin
  `deploy.sh munin-jobs-node` on sleipnir);
- `scontrol show config` shows `AccountingStorageEnforce` with
  `associations`, `limits` and `qos` (the sbatch sudo rule and the ceiling
  rely on it);
- the 32 pool users resolve on this host with uids 61001-61032 (no opt-out);
- with the ssh transport, the key file exists.

`MUNIN_JOBS_REQUIRE_JOB_NODE=0`, `MUNIN_JOBS_REQUIRE_QUOTA=0`,
`MUNIN_JOBS_REQUIRE_HELPER_MATCH=0`, `MUNIN_JOBS_REQUIRE_ENFORCE=0` turn a
check into a logged warning, for an admin-only trial only.

- `LocalJobDirs(root)`: plain filesystem; `lease`/`reclaim` only record the
  uid (no chown); `uid_clean` returns `(True, "")` unless a test set it
  otherwise. Used by tests and `--fake`.
- `SshJobDirs(root, runner, target=, key=, known_hosts=, control_dir=)`
  (the cluster, `jobdir_transport: ssh`): munin-jobdir runs on sleipnir as
  root behind the forced command `/usr/local/sbin/munin-jobs-node`, reached
  with

  ```
  ssh -F none -i /opt/munin/data/jobs/ssh/id_munin_jobdir \
      -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes \
      -o UserKnownHostsFile=/opt/munin/data/jobs/ssh/known_hosts \
      -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=10 \
      -o ServerAliveInterval=15 -o ServerAliveCountMax=2 -o LogLevel=ERROR \
      -o ControlMaster=auto -o ControlPersist=60 \
      -o ControlPath=/opt/munin/data/jobs/ssh/cm-%C \
      -T root@10.77.77.2 -- <verb> [args...]
  ```

  (argv, no shell). sleipnir's `authorized_keys` line is
  `from="10.77.77.1",restrict,command="/usr/local/sbin/munin-jobs-node"`;
  the wrapper (Hugin `scripts/munin-jobs/munin-jobs-node.sh`) allows only
  the verbs below with their argument counts and runs each under `timeout`
  a little shorter than the broker's own (create 60 s, lease/check/kill
  120 s, log/whereami 30 s, du 300 s, reclaim/delete 600 s). Output and exit
  codes are munin-jobdir's (2 refused, 3 helper missing); 255 is ssh's own
  failure: an `OSError` for the plain verbs (the poller retries next tick)
  and `(False, "ssh: ...")` for `check`/`kill` (the uid stays out of the
  pool). A semaphore (`jobdir_ssh_parallel`, 4) bounds the calls in flight
  so log polling cannot exhaust sshd's `MaxStartups`; the long verbs
  (`reclaim`, `delete`, `du`) may hold at most all but one of them, so log
  reads and short verbs always find a slot, and a call over 30 s is logged
  (`munin-jobdir <verb> took N s`). The ControlMaster
  socket lives in the broker's private `/opt/munin/data/jobs/ssh`, not in
  `/opt/munin/run/jobs`, which the retrieval container mounts.
- `SudoJobDirs(root, runner)` (single-host trial, `jobdir_transport: sudo`):
  `sudo -n /usr/local/sbin/munin-jobdir
  {create|lease|reclaim|delete|log|du|check|kill|whereami} <job_id> [uid|offset length]`.
  `SshJobDirs` subclasses it and changes only how a call reaches the helper
  (`_argv`), so the parsing is shared.
- `tmp/` is the job's scratch: `lease` makes a fresh empty one (the uid's,
  0700), `reclaim` deletes it. job.sh mounts it as `/tmp` and sets `HOME`,
  `TMPDIR` and `MPLCONFIGDIR` into it, so Jupyter, matplotlib and `tempfile`
  do not fall back to `/work` (found on sleipnir 2026-12-21: without it a
  notebook left three `tmp*` dirs and a matplotlib cache in the results).
  It counts against the job's 12 GiB project quota, never against the 10 GB
  of results, and never appears in a download.
- Either way the helper validates the job id (`^j[0-9a-f]{12}$`), the uid
  (61001-61032) and refuses symlinks; `log` reads `out/log.txt` while the
  job owns it; `whereami` prints `node=`, `quota=` and `helper=<sha256>`.
- Uploads (draft) and downloads (ended) are plain file access by the broker
  user: the directory is the broker's in those states. While a job is
  `queued` with a SLURM id or `running`, only the log is readable (through
  `read_log`); the file listing falls back to the `job_inputs` manifest.

J0 (resolved 2026-12-21): `/srv/munin-jobs` is NFS with `root_squash`
from sleipnir, so root on hugin cannot chown there, and `check`/`kill` only
mean something where the jobs run. So munin-jobdir runs on sleipnir behind
the forced-command key above (`SshJobDirs`), installed there by the Hugin
repo's `deploy.sh munin-jobs-node` from a munin checkout; the helper hash
in the preflight catches drift. Cluster side: Hugin
`docs/MUNIN-JOBS-BUILD.md`.

### 3.5 `job.sh` and `job.json` (`jobscript.py`)

`job.json`: `{"id", "image", "entry", "args", "resources", "created_at"}`
for reference. `job.sh` (generated, never user-written):

```
#!/bin/bash
apptainer exec --containall --cleanenv --no-home --no-mount tmp \
    --net --network none [--nv] \
    --env PYTHONUNBUFFERED=1,MPLBACKEND=Agg \
    --bind <dir>/in:/in:ro,<dir>/work:/work,<dir>/tmp:/tmp \
    --pwd /work <root>/images/<image>.sif \
    env HOME=/tmp TMPDIR=/tmp MPLCONFIGDIR=/tmp/matplotlib <command>
rc=$?
echo "$rc" > <dir>/out/exit_code
exit "$rc"
```

`HOME` goes through `env` inside the image because apptainer does not let
`--env` override it. The last line matters: SLURM records the script's own status, so without
it every failed program would end COMPLETED 0:0. The broker also reads
`out/exit_code` whenever SLURM reports COMPLETED or FAILED and prefers it
(squeue reports no exit code at all).

`<command>` by entry extension, arguments shell-quoted (`shlex.quote`):
`.py` -> `python /in/<entry> <args>`; `.sh` -> `bash /in/<entry> <args>`;
`.ipynb` -> `papermill /in/<entry> /work/<stem>.out.ipynb` (args ignored).
Tested as text, and executed with a stub `apptainer` (tests/test_exit_status.py);
FakeSlurm runs the real `job.sh` the same way, so the state it reports is
the one the script would give the real SLURM.

## 4. Public API (`/api/jobs/*`, `/api/admin/jobs*`)

These shapes go into `shared/docs/BACKEND-API.md` as section 4.27 (user)
and 4.27a (admin). Browser sessions only (section 6). Every route is keyed
by the caller's user key; another user's job answers 404 `job_not_found`,
never 403, so ids do not leak.

### 4.1 Errors

Broker errors (forwarded unchanged by retrieval and the gateway) are bare:

```json
{"error": {"code": "limit_active", "message": "You already have 2 jobs queued or running. Wait for one to end or cancel one.", "limit": 2}}
```

Errors retrieval raises itself (401, 403 `jobs_disabled`, 503
`jobs_unavailable`) come through `HTTPException` and so arrive as
`{"detail": {"error": {...}}}`. Clients read `body.error ?? body.detail.error`.
`message` is always a plain sentence a user can read.

| Status | `code` | Extra fields | When |
|---|---|---|---|
| 400 | `invalid_request` | `field` | a body or query field is malformed |
| 400 | `invalid_path` | | a file path breaks the rules in 4.6 |
| 400 | `unknown_image` | | image id not offered |
| 400 | `invalid_entry` | | entry extension not `.py`/`.sh`/`.ipynb` |
| 400 | `entry_missing` | | submit with no entry, or entry not uploaded |
| 400 | `resources_exceed_limit` | `field`, `limit` | CPUs, memory, time or GPUs over the user's limit |
| 400 | `image_no_gpu` | | `gpus: 1` on an image without GPU support |
| 401 | `unauthorized` | | no user key |
| 403 | `jobs_disabled` | | `JOBS_ENABLED` excludes this user (retrieval) |
| 403 | `jobs_browser_only` | | API key or Munin Code (gateway) |
| 403 | `jobs_paused` | | an admin paused this user's jobs |
| 404 | `job_not_found` | | unknown id or another user's job |
| 404 | `file_not_found` | | |
| 409 | `wrong_state` | `state` | action not allowed in the job's state |
| 409 | `limit_active` | `limit` | third queued/running job |
| 409 | `limit_gpu` | `limit` | second GPU job |
| 409 | `limit_drafts` | `limit` | fourth draft |
| 409 | `limit_storage` | `limit`, `used` | submit while the user's jobs keep more than 30 GiB of files |
| 409 | `offset_mismatch` | `size` | chunk offset is not the file's current size |
| 409 | `upload_busy` | | another upload to the same job is still running (one at a time per job) |
| 409 | `files_expired` | | rerun or download of an expired job |
| 413 | `input_too_large` | `limit`, `used` | inputs would pass 2 GiB |
| 413 | `too_many_files` | `limit` | more than 1000 input files |
| 503 | `jobs_closed` | | admin closed Munin jobs (`accepting: false`) |
| 503 | `jobs_unavailable` | | the broker is not reachable (retrieval) |
| 500 | `internal_error` | | anything else; logged with the job id |

### 4.2 Objects

**Resources**

```json
{"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60}
```

**Job** (what a user sees)

```json
{
  "id": "j3f9a0c1b2d4e",
  "name": "fit spectra",
  "image": "sci-python",
  "entry": "fit.py",
  "args": ["--n", "100"],
  "resources": {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60},
  "notify": true,
  "origin": "page",
  "conversation_id": null,
  "rerun_of": null,
  "state": "queued",
  "reason": null,
  "wait_reason": "slurm",
  "queue_position": 1,
  "cancel_requested": false,
  "exit_code": null,
  "input_bytes": 1048576,
  "output_bytes": null,
  "usage": null,
  "created_at": "2026-12-21T10:00:00Z",
  "submitted_at": "2026-12-21T10:05:00Z",
  "started_at": null,
  "ended_at": null,
  "expires_at": null
}
```

- `usage`: `null` until the job ended and accounting answered, then
  `{"elapsed_s": 754, "cpu_seconds": 1300, "max_rss_mb": 2048}` (`max_rss_mb` may be null).
- `expires_at`: for a draft, when it is removed (created + 24 h); for an
  ended job, when its files are deleted; `null` otherwise.
- `runtime` is not a field: the page computes it from `started_at` and
  `ended_at` (or now).

**AdminJob** = Job plus:

```json
{"user_key": "u12", "user_email": "person@example.org", "pool_user": "munin-job-007",
 "slurm_job_id": "f1001", "cancelled_by_admin": null}
```

**ImageInfo**

```json
{"id": "sci-python", "label": "Scientific Python",
 "description": "Python 3.12 with the usual scientific stack.",
 "packages": ["python 3.12", "numpy", "scipy", "pandas", "scikit-learn", "matplotlib", "h5py", "numba", "papermill"],
 "gpu": false}
```

**JobLimits** (effective for this user)

```json
{"max_active": 2, "max_gpu_jobs": 1, "max_cpus": 8, "max_mem_gb": 32, "max_time_min": 240,
 "max_input_bytes": 2147483648, "max_output_bytes": 10737418240, "max_files": 1000,
 "max_drafts": 3, "retention_days": 3, "max_retained_bytes": 32212254720}
```

**Capacity** (all Munin jobs together)

```json
{"cpus_total": 8, "cpus_used": 4, "mem_gb_total": 48, "mem_gb_used": 16,
 "gpus_total": 1, "gpus_used": 0, "queued": 3, "running": 2}
```

`*_used` counts jobs that hold a SLURM id (queued in SLURM or running).

### 4.3 `GET /api/jobs/options`

```json
{
  "images": [ImageInfo, ...],
  "limits": JobLimits,
  "defaults": {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60},
  "entry_extensions": [".py", ".sh", ".ipynb"],
  "usage": {"active": 1, "gpu_active": 0, "drafts": 0},
  "capacity": Capacity,
  "paused": false,
  "accepting": true,
  "notice": null,
  "next_drain": "2026-12-28T03:00:00Z"
}
```

`paused`: this user's jobs are paused by an admin. `accepting: false`: all
Munin jobs are closed; `notice` is the admin's message (may be set while
accepting, too). `next_drain`: start of the next weekly drain, so the form
can warn when the time limit would cross it. The webui calls this on load
to decide whether to show the Jobs nav entry (403 `jobs_disabled` hides it).

### 4.4 Drafts

`POST /api/jobs` creates a draft.

```json
{"name": "fit spectra", "image": "sci-python", "entry": null, "args": [],
 "resources": {"cpus": 2, "mem_gb": 8, "gpus": 0, "time_min": 60}, "notify": true}
```

All fields but `name` are optional (defaults from options; `image`
defaults to the first image). `name`: 1-80 characters after trimming, no
control characters. `args`: at most 32 strings of at most 256 characters,
no NUL. `entry`: a path under `in/` (no `in/` prefix), may be set before
the file is uploaded. -> **201** Job (`state: "draft"`).

`PATCH /api/jobs/{id}` edits a draft: any subset of the create fields
(`resources` may be partial). -> 200 Job. Not a draft -> 409 `wrong_state`.

`DELETE /api/jobs/{id}`: a draft is removed with its files (**204**); an
ended job's files are deleted now (200 Job, `state: "expired"`, `reason:
"deleted"`); queued/running -> 409 `wrong_state` (cancel first); expired
-> 200 Job unchanged.

### 4.5 Uploads

`PUT /api/jobs/{id}/files/in/{path}` with the raw bytes as the body
(`Content-Type: application/octet-stream`). Only `in/` is writable, only
while the job is a draft.

- `?offset=0` or no offset: create or replace the file with this body.
- `?offset=N` (N > 0): append this body; N must equal the file's current
  size, else 409 `offset_mismatch` with `size` (the client resumes there).
- Bytes are counted while streaming; passing `max_input_bytes` for the
  whole job aborts with 413 `input_too_large` and the partial chunk is
  discarded (the file keeps the size it had before this request).
- -> 200 `{"path": "in/data/a.csv", "size": 33554432, "input_bytes": 104857600}`.

The webui uploads in 32 MiB chunks (offset = bytes sent so far), so a
dropped connection costs one chunk and a page reload can resume from
`GET /files`. One PUT may carry a whole small file.

`DELETE /api/jobs/{id}/files/in/{path}` (draft only) -> 200 `{"path", "input_bytes"}`.

### 4.6 Files and results

Paths on the wire are relative to the job directory and start with an
area: `in/...` (inputs), `work/...` (what the job wrote under `/work`,
its working directory: the results), `out/log.txt` (the log) and
`out/exit_code`. Path rules: segments match
`^[A-Za-z0-9_][A-Za-z0-9._ -]{0,127}$` (so no `..`, no leading dot or
dash), at most 8 segments, at most 512 characters; symlinks are never
followed. That rule is for what a user names (uploads, the entry). A job
may write any name, so reading a file (`GET .../files/{path}`, the zip)
takes any segment that is not `.` or `..` and has no `/` or NUL, at most
255 bytes of UTF-8, at most 64 segments and 4096 characters (retrieval
URL-quotes each segment). Names that are not valid UTF-8 are left out of
the listing and the zip; a backslash in a zip entry name becomes `_`.

`GET /api/jobs/{id}/files`

```json
{"files": [{"path": "in/fit.py", "size": 2048, "mtime": "2026-12-21T10:01:00Z"},
           {"path": "work/result.csv", "size": 9000, "mtime": "2026-12-21T10:20:00Z"},
           {"path": "out/log.txt", "size": 5120, "mtime": "2026-12-21T10:20:00Z"}],
 "input_bytes": 2048, "output_bytes": 14120, "truncated": false, "complete": true}
```

At most 5000 entries (`truncated: true` past that), sorted by path.
`complete: false` while the job is queued with a SLURM id or running: then
only the inputs from the manifest are listed (`mtime: null`). Expired ->
`{"files": [], ...}`.

`GET /api/jobs/{id}/files/{path}`: the file, streamed. Draft or ended
(not expired) only, else 409 `wrong_state` / `files_expired`.
`Content-Disposition: attachment` unless `?inline=1`, which is honoured for
`text/plain`, `text/csv`, `image/png`, `image/jpeg` and `image/svg+xml`
only. Every file response carries `X-Content-Type-Options: nosniff` and
`Content-Security-Policy: sandbox`.

`GET /api/jobs/{id}/zip?area=results|inputs|all` (default `results` =
`work/` + `out/`): a streamed ZIP (stored, ZIP64, no `Content-Length`),
`Content-Disposition: attachment; filename="<name-slug>-<id>.zip"`. Ended
jobs only (and drafts for `inputs`).

### 4.7 Submit, list, detail, log, cancel, rerun

`POST /api/jobs/{id}/submit` (body `{}` or empty): runs the checks in 2.4;
-> 200 Job (`state: "queued"`). Not a draft -> 409 `wrong_state`.

`GET /api/jobs?state=all|active|ended|draft&limit=50&before=<job id>`
-> `{"jobs": [Job, ...], "next_before": "<job id>" | null}`, newest
`created_at` first, `limit` 1..200. `before` is the last id of the
previous page. `expired` jobs count as `ended` for the filter.

`GET /api/jobs/{id}` -> Job.

`GET /api/jobs/{id}/log?from=<byte offset>&max=<bytes>`

```json
{"from": 0, "next": 5120, "size": 5120, "text": "...", "eof": false}
```

- `max` 1..1048576, default 65536.
- No `from`: the last `max` bytes (the tail); `from` is then where that
  tail starts. The live view calls once without `from`, then with
  `from = next` every 3 s.
- `from` past `size` -> `from = size`, empty text.
- `text` is UTF-8 decoded with replacement; a cut multi-byte character at
  the end is held back (`next` stops before it).
- `eof`: the job has ended and `next == size`; the live view stops polling.
- Draft -> `{"from": 0, "next": 0, "size": 0, "text": "", "eof": false}`.
  Expired -> 409 `files_expired`.

`POST /api/jobs/{id}/cancel` -> 200 Job (see 2.6 for what state it is in).
Draft -> 409 `wrong_state` (use DELETE), ended -> 409 `wrong_state`.

`POST /api/jobs/{id}/rerun` -> **201** Job: a new draft with the same
name, image, entry, args, resources and notify, `rerun_of` set, and a copy
of the source's `in/` files. Source expired -> 409 `files_expired`; drafts
limit applies. The page then opens it as an editable draft ("Run again
with changes").

### 4.8 Admin (`/api/admin/jobs*`)

Admin only (retrieval's `_require_admin_email`); all users' jobs.

`GET /api/admin/jobs?state=all|active|ended|draft|<state>&user=<user key>&limit=100&before=<job id>`
-> `{"jobs": [AdminJob, ...], "next_before": ... }`.

`GET /api/admin/jobs/status`

```json
{
  "backend": "fake",
  "accepting": true,
  "notice": null,
  "capacity": Capacity,
  "pool": {"size": 32, "free": 30, "leased": 2,
           "quarantined": [{"user": "munin-job-009", "uid": 61009, "job_id": "j...", "since": "...", "note": "process left"}]},
  "node": {"name": "sleipnir", "state": "MIXED", "cpu_load": 3.2, "cpus_alloc": 4, "cpus_total": 16},
  "next_drain": "2026-12-28T03:00:00Z"
}
```

`node` is `null` when the backend cannot answer.

`POST /api/admin/jobs/{id}/cancel` -> AdminJob (reason `admin`, mail sent).

`GET /api/admin/jobs/settings` -> `{"accepting": true, "notice": null}`.
`PUT /api/admin/jobs/settings` body `{"accepting"?: bool, "notice"?: string | null}`
(notice at most 500 characters) -> the same shape. Closing does not touch
running jobs; queued jobs without a SLURM id wait (`wait_reason: paused`).

`GET /api/admin/jobs/users` -> `{"defaults": JobLimits, "users": [UserJobSettings, ...]}`:
every user with a settings row or any job in the last 30 days.

`GET /api/admin/jobs/users/{user_key}` -> UserJobSettings:

```json
{"user_key": "u12", "user_email": "person@example.org", "paused": false,
 "overrides": {"max_active": null, "max_gpu_jobs": null, "max_cpus": null, "max_mem_gb": 16, "max_time_min": null},
 "effective": JobLimits, "active": 1, "jobs_30d": 7, "note": null,
 "updated_by": "admin@example.org", "updated_at": "2026-12-21T09:00:00Z"}
```

`PUT /api/admin/jobs/users/{user_key}` body, any subset:

```json
{"paused": true, "overrides": {"max_mem_gb": 16, "max_cpus": null}, "note": "asked for less"}
```

`null` in `overrides` clears that override; a key left out is unchanged.
Above the ceiling -> 400 `resources_exceed_limit`. Pausing refuses new
drafts and submits for that user; it does not cancel anything. -> 200
UserJobSettings.

`POST /api/admin/jobs/pool/{pool_user}/release` re-runs the cleanup checks
on a quarantined uid -> 200 `{"user", "state"}` (`free` or still
`quarantined` with the new note).

## 5. Retrieval forwarding (`backend/retrieval`)

New files: `jobs_client.py` (the forwarding helper), `jobs_routes.py`
(`router = APIRouter(prefix="/api/jobs")`), `jobs_admin_routes.py`
(`router = APIRouter(prefix="/api/admin/jobs")`, included by `main.py`
with `dependencies=[Depends(_require_admin_email)]` like `review_routes`).
Two modules because the contract test (`tests/test_api_contract.py`) reads
one module-level `router` per file.

- Socket: `MUNIN_JOBS_SOCKET`, default `/run/munin-jobs/broker.sock`;
  compose mounts `${MUNIN_ROOT:-/opt/munin}/run/jobs:/run/munin-jobs` (the
  directory, not the socket file) into retrieval.
- Transport: `httpx.AsyncHTTPTransport(uds=<socket>)`, base URL
  `http://broker`; a module-level `_transport` tests replace with
  `httpx.MockTransport` (the `voice_routes` pattern).
- Who may use it: `JOBS_ENABLED` = `admin` (default) | `all` | `off`, read
  like `VOICE_ENABLED` (admin check through `metrics_proxy`; unknown value
  = off). Excluded -> 403 `jobs_disabled`. Admin routes need only the
  admin check.
- Identity: `request_user_key(request.headers)` -> `X-Munin-User`; missing
  -> 401 `unauthorized`. `X-Munin-Email` forwarded as is.
- Timeouts: JSON routes connect 2 s, read 15 s. Uploads: request body
  streamed with `request.stream()` as the httpx `content` (never read into
  memory), write 60 s, read 120 s. Downloads (`files/{path}`, `zip`):
  `client.send(stream=True)` and a `StreamingResponse` over `aiter_raw()`,
  read 60 s between chunks, passing `content-type`, `content-length`,
  `content-disposition`, `x-content-type-options`,
  `content-security-policy`. Log: read 10 s.
- Broker unreachable (connect error, missing socket) -> 503
  `jobs_unavailable` ("The job service is not reachable right now."); a
  broker 5xx is passed through.
- Responses: broker status and JSON body unchanged (`JSONResponse`), 204
  without a body.
- Not logged: file contents, log text, args.
- Tests: `tests/test_jobs_routes.py` (hermetic, MockTransport): header
  mapping, path mapping, user isolation is the broker's job but the test
  asserts retrieval always sends the caller's own key, streaming upload
  does not buffer, 503 on a dead socket, admin routes refuse non-admins,
  `JOBS_ENABLED`. One line in `tests/suite.txt` (`hermetic`).

## 6. Gateway pass-through (`frontend/gateway/main.py`)

Before the catch-all `proxy_api`, a handler for `/api/jobs` and
`/api/jobs/{path}` and `/api/admin/jobs` and `/api/admin/jobs/{path}`
(all methods). Caddy has no body-size limit on `/api/*`; nothing changes
there.

- Auth as the catch-all (`resolve_auth`); `source == "api_key"` -> 403
  `jobs_browser_only` ("Jobs are available in the browser only for now.").
- Always the cluster client (`http_client`), never the standby backend;
  unreachable -> 503 `jobs_unavailable`.
- Not counted against the token quota, not written to `usage_log`;
  `track_activity` as usual.
- Headers to the cluster: `X-Munin-User`, `X-Munin-Email`, `X-Munin-Name`
  (via `header_safe`), `Content-Type`, `Content-Length` when present.
- `PUT .../files/in/...`: body streamed (`request.stream()`), never
  buffered; `Content-Length` above 2 GiB -> 413 `input_too_large` before
  forwarding. Upstream timeouts: write 120 s, read 300 s.
- `GET .../files/{path}` and `GET .../zip`: streamed with the existing
  `stream_download` (extend `_DOWNLOAD_HEADERS` with
  `x-content-type-options` and `content-security-policy`).
- Everything else: buffered request and response, as the catch-all does.
- Tests: `frontend/gateway/tests/test_jobs_passthrough.py` (streaming
  upload is not buffered, API key refused, no usage_log row, downloads
  stream, 413 on a too large Content-Length).

## 7. Webui (`frontend/webui`)

### 7.1 Routes and nav

The Jobs page follows the Knowledge page pattern (full page with its own
header, a path, popstate handling), not an overlay:

- The page is called Compute (renamed from Jobs 2026-12-21). `/compute` the
  list with the New job form; `/compute/new` the form open; `/compute/<id>`
  a job's detail. The old `/jobs/*` paths and `/#jobs` (the plan's name) are
  accepted on load and replaced with their `/compute` form. The API stays
  `/api/jobs`.
- `uiStore`: `showJobsPage: string | true | false` (string = the sub-route
  after `/compute/`), `setShowJobsPage`, mirroring `showKnowledgePage`.
- Nav: a "Jobs" link in the Sidebar under Knowledge, and in the page
  header nav of both the Knowledge and Jobs pages. Shown only when
  `GET /api/jobs/options` answers 200 (403 `jobs_disabled` hides it,
  other errors show it so the page can say the service is down).
- Admin: a "Jobs" tab in `AdminPanel` (`AdminTab` gains `'jobs'`, after
  Review).

### 7.2 Components (new files)

```
src/lib/jobsTypes.ts            shared types (this build's base commit)
src/lib/jobsApi.ts              fetch functions (7.3)
src/lib/jobsFormat.ts           state labels, reason and wait-reason sentences, runtime, bytes
src/components/jobs/JobsPage.tsx        route switch: list + new / detail
src/components/jobs/JobList.tsx         table: name, state, runtime, queue position, size; state filter
src/components/jobs/NewJobForm.tsx      name, image (with packages), entry picker, resources with limits, args,
                                        drag-and-drop inputs with per-file progress, "Email me when it ends",
                                        the note on what jobs can and cannot do, drain warning
src/components/jobs/JobDetail.tsx       state, timings, resources and usage, Cancel, Run again with changes, Delete files
src/components/jobs/JobLog.tsx          live log (tail, then poll from=next every 3 s until eof)
src/components/jobs/JobFiles.tsx        file list, download, zip, inline preview (text up to 1 MiB, CSV first 200 rows, images)
src/components/admin/JobsTab.tsx        all jobs, cancel any, status (pool, capacity, node), accepting + notice,
                                        per-user limits and pause
src/components/jobs/*.test.tsx, src/components/admin/JobsTab.test.tsx, src/lib/jobsFormat.test.ts, src/lib/jobsApi.test.ts
src/test/jobsHandlers.ts        msw handlers + fixtures (7.4)
e2e/jobs.spec.ts                submit -> running -> done against route mocks, plus the contrast check on /jobs
e2e/fixtures/jobs.ts            a stateful fake broker for page.route (advance() moves jobs along)
```

Polling: list every 10 s while any job is active; detail every 3 s while
running, 10 s while queued; nothing for ended jobs. Stop when the page is
hidden (`document.visibilityState`).

### 7.3 `jobsApi.ts`

All through `apiFetch`; errors throw `JobsApiError extends Error` with
`status`, `code` (from `body.error ?? body.detail.error`) and the extra
fields; `message` from `errorMessage()`.

```ts
fetchJobOptions(): Promise<JobOptions>
fetchJobs(params?: { state?: JobListFilter; limit?: number; before?: string }): Promise<JobList>
fetchJob(id: string): Promise<Job>
createJob(body: CreateJobRequest): Promise<Job>
updateJob(id: string, patch: UpdateJobRequest): Promise<Job>
deleteJob(id: string): Promise<Job | null>                 // null for a removed draft (204)
uploadJobFile(id: string, path: string, file: Blob, opts?: {
  onProgress?: (sentBytes: number) => void; signal?: AbortSignal; startOffset?: number; chunkBytes?: number
}): Promise<UploadResult>                                    // XHR per chunk, default chunk 32 MiB
deleteJobFile(id: string, path: string): Promise<{ path: string; input_bytes: number }>
submitJob(id: string): Promise<Job>
cancelJob(id: string): Promise<Job>
rerunJob(id: string): Promise<Job>
fetchJobLog(id: string, from?: number, max?: number): Promise<LogChunk>
fetchJobFiles(id: string): Promise<JobFileList>
jobFileUrl(id: string, path: string, inline?: boolean): string
jobZipUrl(id: string, area?: ZipArea): string

fetchAdminJobs(params?: { state?: string; user?: string; limit?: number; before?: string }): Promise<AdminJobList>
fetchAdminJobsStatus(): Promise<AdminJobsStatus>
adminCancelJob(id: string): Promise<AdminJob>
fetchJobsSettings(): Promise<JobsSettings>
updateJobsSettings(patch: Partial<JobsSettings>): Promise<JobsSettings>
fetchJobUsers(): Promise<JobUserList>
fetchJobUser(userKey: string): Promise<UserJobSettings>
updateJobUser(userKey: string, patch: UpdateUserJobSettings): Promise<UserJobSettings>
releasePoolUser(poolUser: string): Promise<{ user: string; state: PoolState }>
```

Paths passed to `uploadJobFile` / `deleteJobFile` / `jobFileUrl` are full
wire paths (`in/data.csv`); each segment is `encodeURIComponent`-ed, the
slashes kept.

### 7.4 msw

`src/test/jobsHandlers.ts` exports `MOCK_JOB_OPTIONS`, `MOCK_JOBS`
(one each of draft, queued, running, done, failed), `mockJob(overrides)`,
`mockAdminJob(overrides)`, `MOCK_ADMIN_JOBS_STATUS`, `MOCK_JOB_USERS` and
`jobsHandlers` (one handler per route in section 4). `msw-handlers.ts`
spreads `...jobsHandlers` into `handlers`; that one line is the only edit
there. No real names or addresses: `person@example.org`, `u12`.

## 8. File ownership

Builders branch from `varghele/jobs-base`: `varghele/jobs-broker`,
`varghele/jobs-api`, `varghele/jobs-webui`. A file belongs to exactly one
builder; nobody edits another builder's files. If a builder needs a
contract change, they do not edit this document: they keep to it where
they can and list the deviation in their final report for the
coordinator.

**Broker builder (J1)**

- `backend/jobs/**` (everything, including `munin_jobs/models.py` after
  the base commit; changes must keep to section 4)
- `backend/scripts/munin-jobdir`
- `backend/config/munin-jobs.yml`, `backend/config/munin-jobs.service`,
  `backend/config/sudoers.d/munin-jobs.template`
- `backend/deploy.sh` (new `jobs` mode; `sudoers` mode also installs the
  munin-jobs file; mode lists in the usage text)
- `.github/workflows/ci.yml` (one step: `pytest backend/jobs/tests -q`
  with `backend/jobs/requirements.txt`)

**API builder (J2)**

- `backend/retrieval/jobs_client.py`, `backend/retrieval/jobs_routes.py`,
  `backend/retrieval/jobs_admin_routes.py`,
  `backend/retrieval/tests/test_jobs_routes.py`
- `backend/retrieval/main.py` (the two `include_router` lines only)
- `backend/retrieval/tests/suite.txt` (one line)
- `backend/docker/docker-compose.yml` (retrieval: the socket directory
  mount, `MUNIN_JOBS_SOCKET`, `JOBS_ENABLED`)
- `backend/config/munin.env.template` (`JOBS_ENABLED`)
- `frontend/gateway/main.py`, `frontend/gateway/tests/test_jobs_passthrough.py`
- `shared/docs/BACKEND-API.md` (sections 4.27 and 4.27a, copied from
  section 4 here)

**Webui builder (J3, J4)**

- `frontend/webui/src/lib/jobsTypes.ts` (after the base commit),
  `jobsApi.ts`, `jobsFormat.ts` and their tests
- `frontend/webui/src/components/jobs/**`
- `frontend/webui/src/components/admin/JobsTab.tsx` and its test
- `frontend/webui/src/test/jobsHandlers.ts`
- `frontend/webui/e2e/jobs.spec.ts`, `frontend/webui/e2e/fixtures/jobs.ts`
- Shared webui files, edits limited to wiring the Jobs page in:
  `src/App.tsx`, `src/stores/uiStore.ts`, `src/components/Sidebar.tsx`,
  `src/components/AdminPanel.tsx`, `src/lib/nav.ts` (if needed),
  `src/test/msw-handlers.ts` (the spread line),
  `e2e/contrast.spec.ts` (if the contrast check goes there instead of
  `jobs.spec.ts`)

**Nobody in this build** (coordinator only): this document,
`docs/MUNIN-JOBS-PLAN.md`, `shared/docs/BACKEND-FRONTEND-SYNC.md`,
`frontend/config/quotas.yml`, `frontend/caddy/*`, anything in the Hugin
repo.

The only cross-builder dependency is the contract itself: the webui works
against msw and Playwright route mocks, retrieval against
`httpx.MockTransport`, the broker against FakeSlurm. End-to-end through
all three (`python -m munin_jobs serve --fake` behind a local retrieval)
is the coordinator's integration step after the merge.

## 9. Integration notes (branch `varghele/munin-jobs`)

The three builder branches merged without conflicts. The end-to-end test
`backend/jobs/tests/test_e2e_retrieval.py` runs retrieval's `/api/jobs/*`
and `/api/admin/jobs*` routes in front of the real broker app (FakeSlurm,
FakeClock) on a temporary unix socket and checks every body against
`models.py`. It needed no change to either side. Deviations from this
document that were accepted as built:

- Broker: two extra columns (`wait_reason`, `submit_seq`), not on the wire.
  `job.sh` and `job.json` are written before `JobDirs.lease`, because the
  broker cannot write into a directory the pool uid owns. The helper's lease
  keeps the job directory and `out/` root-owned (0711) and pre-creates
  `out/log.txt` and `out/exit_code` for the uid. Rerun of a queued or running
  job answers 409 `wrong_state`. Unknown routes answer `invalid_request`
  with their 404 or 405. Admin list `limit` goes to 500 (default 100). Users
  filter only by `all`, `active`, `ended`, `draft`.
- Retrieval: JSON bodies capped at 1 MiB (400 `invalid_request`, `field`
  `body`). Path parameters are checked before forwarding (bad job id 404
  `job_not_found`, bad path 400 `invalid_path`).
- Gateway: `.` and `..` path segments refused with 400 `invalid_path`; its
  413 `input_too_large` carries `limit` only (it cannot know `used`).
  Uploads go through the gateway as chunked PUTs, not tusd (BACKEND-API.md
  4.27).
- Webui: the Sidebar "Jobs" row sits under "Search chats" (the Knowledge
  entry is in the account menu and hidden on large screens). A 200 from
  `/jobs/options` without an `images` array hides the entry.
  `e2e/fixtures/mock.ts` answers `/api/jobs/options` with 403 by default.
  Previews open in place under the file list, not in the artifact viewer.

Checked end to end: a broker refusing an upload before reading its body
(409 `offset_mismatch`, 409 `wrong_state`) reaches the client as that answer,
not as 503, for bodies up to 40 MiB (httpx reads the response when the write
breaks).
