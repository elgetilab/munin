# Munin jobs: app side

Status (2026-12-22): **live for every Munin user** (`JOBS_ENABLED=all`),
as the "Compute" page (`/compute`; the API stays `/api/jobs`). J1-J4 built
and merged (broker, API, page, admin tab). The broker runs on the real SLURM
backend and reaches the `munin-jobdir` helper on sleipnir through a
forced-command root key (`SshJobDirs`); its preflight checks the helper's
hash, SLURM enforcement, the quota and the pool users. Go-live on
2026-12-21/22 followed the Hugin runbook steps 1 to 12: isolation test 9/9,
the seven admin trials 7/7 (`backend/scripts/munin-jobs-trial.py`), job
mail through the VPS's SMTP account (`JOBS_SMTP_*` in hugin's
cluster.env). Each job gets a private scratch (`tmp/` in its directory,
mounted as `/tmp` and `$HOME`, deleted at reclaim), so Jupyter and
matplotlib do not fill the results. The cluster side (slurmdbd and accounts, partition and QOS, pool
uids, storage with project quotas, ufw rule, Apptainer and images, the
helper's install on sleipnir) is in the Hugin repo:
`docs/MUNIN-JOBS-CLUSTER.md` (design), `docs/MUNIN-JOBS-BUILD.md` (build
plan), `docs/MUNIN-JOBS-RUNBOOK.md` (the deploy order, step by step); read
those first. J5 (chat) and J6
(cluster monitoring) are not built. This doc covers what lives in this repo: the job broker, the API, the
Jobs page, the admin view, chat tools and notifications.

## The idea

Some work is too big for a user's own machine and too small to be worth a
cluster account. Any Munin user can drop it into Munin: a script or a
notebook plus input files, a choice of image and size, Submit. It runs on
sleipnir under a throwaway pool uid, with no network, in a curated
container. The user watches the log in Munin, gets an email when it ends,
and downloads the results, which are kept for 3 days. Munin's chat can do
the same on the user's behalf ("run this on the cluster").

## Decisions (2026-12-21)

All Munin users; a fresh pool uid per job; curated images only; per user 2
running jobs, 1 GPU, 4 h, 32 GB; no network, uploads only; 2 GB in, 10 GB
out; results kept 3 days; behind people's jobs, never preempted; shown in
Munin plus an email when a job ends. Details and reasons in the cluster doc.

## Architecture

```
browser ── gateway (VPS) ── tunnel ── retrieval /api/jobs/* ── broker (hugin host)
                                                                 ├─ sudo sbatch/scancel as munin-job-NNN
                                                                 ├─ /srv/munin-jobs/<id>/ (NFS from sleipnir)
                                                                 ├─ ssh (forced command) -> munin-jobdir as root on sleipnir
                                                                 └─ squeue / sacct poller, cleanup, email
```

### Broker (`backend/jobs/`, new)

- A small FastAPI service on the hugin **host** (not in Docker: it needs
  `sudo` for the pool uids), systemd unit `munin-jobs.service`, installed by
  `deploy.sh jobs`; its sudoers file goes through the existing
  `deploy.sh sudoers` mode. Listens on a unix socket that the retrieval
  container mounts; no TCP port.
- Owns the job table (SQLite, `/opt/munin/data/jobs/jobs.db`): job id,
  Munin user key, pool uid, image, entry, resources, SLURM job id, state,
  timestamps, exit code, sizes, origin (page or chat, with conversation id).
- **States:** `draft` (files uploading) -> `queued` -> `running` ->
  `done` / `failed` / `cancelled` / `timeout` / `oom` -> `expired` (files
  deleted after 3 days; the row stays as history).
- **Per-user limits**, checked at submit: running + queued <= 2 (a third is
  refused with a plain message), GPU jobs <= 1, time <= 4 h, memory <= 32
  GB, CPUs <= 8. Defaults in a config file; per-user overrides and a pause
  switch from the admin panel (same pattern as API access).
- **uid pool:** leases a free `munin-job-NNN` per job, returns it only after
  the cleanup checks in the cluster doc pass. If the pool is empty, the job
  waits in `queued` without a SLURM job.
- **Poller:** every 15 s asks SLURM (`squeue`, `sacct` once accounting is
  on) for the state of its jobs; on the end of a job it archives the
  directory (chown back, size check), records exit code and the SLURM reason
  (`TIMEOUT`, `OUT_OF_MEMORY`), sends the email, and fires the chat
  notification if the job came from chat.
- **Cleanup timer:** deletes job directories 3 days after the end, and any
  `draft` older than a day.
- **Email:** the existing SMTP settings (the `SMTP_*` names the review loop
  already falls back to). Subject "Your Munin job <name> finished" /
  "failed", body with state, runtime and a link to the job page. No output
  in the mail.

### API (retrieval, `/api/jobs/*`, forwarded to the broker)

| Route | What |
|---|---|
| `GET /api/jobs/options` | images, limits for this user, free capacity |
| `POST /api/jobs` | create a draft (name, image, entry, resources) |
| `PUT /api/jobs/{id}/files/{path}` | upload an input file (streamed, size-checked) |
| `POST /api/jobs/{id}/submit` | check limits, lease a uid, `sbatch` |
| `GET /api/jobs` | the user's jobs |
| `GET /api/jobs/{id}` | state, queue position, resources, timings |
| `GET /api/jobs/{id}/log?from=` | log tail, for live view |
| `GET /api/jobs/{id}/files` / `.../files/{path}` / `.../zip` | results |
| `POST /api/jobs/{id}/cancel` | `scancel` |
| `GET/PUT /api/admin/jobs...` | all jobs, cancel any, per-user limits and pause |

Every route is keyed by the user key; a user only ever sees their own jobs.
Browser sessions only at first (API keys and Munin Code later, see Open).
Large uploads: 2 GB through the gateway and tunnel needs to be resumable;
**step J2 decides** between streaming through the gateway in chunks and the
existing tusd upload service on the VPS, after checking how tusd's files
reach the cluster today.

### Jobs page (webui)

- Nav entry "Jobs" and a `#jobs` view.
- **New job:** name, image (with what is in it), entry (pick the uploaded
  file: `.py`, `.sh`, `.ipynb`), CPUs / memory / GPU / time with the user's
  limits shown, drag-and-drop inputs with progress, "Email me when it ends"
  (on by default). A short note: what jobs can and cannot do (no network,
  3-day retention, no personal or confidential data).
- **List:** state, runtime, queue position, size; filter by state.
- **Detail:** live log (polling), resources used (from `sacct`), results
  with download and a zip of everything, Cancel, "Run again with changes".
  Small text, CSV and image results open in the artifact viewer.

### Admin

A Jobs tab: all running and recent jobs (user, image, resources, state,
runtime), cancel any, per-user limits and pause, pool and capacity status
(free uids, QOS use, sleipnir load).

### Chat

- Tools `submit_job`, `job_status`, `job_output` for the model.
- `submit_job` never submits on its own: it shows a job card in the chat
  (files, image, resources) and the user clicks Submit.
- When a chat job ends, the broker's notification starts a background turn
  in that conversation: the model reads the log and the small outputs
  (truncated) and reports, with links to the files.
- Later: a "Run as a job" button on sandbox code that outgrew the sandbox.

### Monitoring

Users see their jobs in Munin. For admins, the Jobs tab covers Munin jobs;
the whole cluster (people's jobs too) gets Slurm-web or a Prometheus slurm
exporter once `slurmdbd` and `slurmrestd` run (cluster doc, later step).

## Steps

| Step | What | Depends on |
|---|---|---|
| J0 | Cluster prerequisites (Hugin repo, MUNIN-JOBS-BUILD.md) and the isolation test; app side: `SshJobDirs` + preflight (built, branch `varghele/jobs-remote`) | |
| J1 | Broker: job table, uid pool, sbatch, poller, cleanup, email; tests with a fake `sbatch` | J0 for live runs |
| J2 | API in retrieval + gateway pass-through; upload path decided | J1 |
| J3 | Jobs page | J2 |
| J4 | Admin Jobs tab, limits, pause | J2 |
| J5 | Chat tools, job card, background-turn report | J2 |
| J6 | Cluster monitoring for admins | accounting |

J1 to J4 can be built and tested against a fake SLURM before J0 is done; the
first real job waits for the isolation tests.

## Tests

- Broker: state machine, limits (third job refused, GPU limit, size
  limits), uid lease and release (never two live jobs on one uid, not
  released while files or processes remain), cleanup after 3 days, email
  sent once per job, user A cannot reach user B's job through any route.
- Webui: vitest for the form, list and detail; e2e for submit -> running ->
  done against a fake broker, and the contrast check on the new page.
- Live: the cluster doc's isolation tests, then one job of each image (CPU,
  GPU, notebook) end to end, including a timeout and an out-of-memory job.

## Decided later (2026-12-21)

- Jobs through API keys and Munin Code: later, after the page has run for a
  while.
- No monthly CPU/GPU-hours budget at first; admins can pause; revisit with
  real usage.
- Queue information: position only.
- Ceiling for all Munin jobs together 8 CPUs, 48 GB, 1 GPU (first proposed
  as 16/64 on a wrong premise: sleipnir has 16 job CPUs and about 108 GB);
  at most 8 CPUs per job.

## Open items (review of `varghele/jobs-remote-fix`, 2026-12-21)

- The SMTP password is now in two places (the VPS frontend `.env` for login
  mail, hugin's cluster.env as `JOBS_SMTP_*` for job mail): a change there
  must be copied here (Hugin runbook step 11 has the one-liner).

- Host key pin (review LOW 4): closed 2026-12-21. The pin is checked
  against `JOBS_SSH_HOSTKEY_FP` (sleipnir's ED25519 fingerprint) in hugin's
  cluster.env; a mismatch stops the deploy, and a key from `ssh-keyscan` is
  pinned only with it. `deploy.sh jobs-key` makes the broker key and the pin
  without touching the running broker (runbook step 5a).
- One semaphore for every ssh verb (review LOW 7): closed 2026-12-22. The
  long verbs (`reclaim`, `delete`, `du`) may hold at most 3 of the 4 slots,
  so a log read or a short verb always finds one; a helper call over 30 s
  is logged (`munin-jobdir <verb> took N s`), so real load shows whether
  more is needed. Context: the poller calls the helper one at a time, so
  only concurrent page requests (deleting large ended jobs) could fill the
  slots; retrieval gives log reads 10 s and JSON calls 15 s. A manual
  DELETE of a large job still waits for the helper inside the request: past
  15 s the page shows an error while the delete finishes (a retry is
  harmless).
- Hugin's `tests/test-munin-jobs-node.sh` compares the wrapper with
  `jobdir.py` `TIMEOUTS` (the sudo values); the ssh path now waits
  `REMOTE_TIMEOUTS` + kill grace + ConnectTimeout + margin
  (`SshJobDirs.timeout`), which that test could check instead.
