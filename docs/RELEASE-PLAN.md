# Public release: assessment and plan

Status: **Phases 1-5 DONE (2026-10-02 to 10-05); release-readiness pass done 2026-10-06; Phase 6 open.** Written 2026-10-02 for the
publication release. Decisions taken are in §2; the §5 questions were resolved
with their defaults, except the version (§5 Q6).

Goal: another research group can install Munin as **frontend only, backend
only, or both**, on their own hardware, with their own domain and model, by
editing one `.env` file and running `docker compose`.

This builds on [SINGLE-HOST-PLAN.md](archive/SINGLE-HOST-PLAN.md), which already made
the compose files path-parameterised, added `LLM_BASE_URL`, containerised the
pipeline, added dev-OTP login and the local Caddyfile, and put a single-host
smoke test in CI. That plan delivered "try it on one machine". This one
delivers "run it for your group".

---

## 1. Assessment

### 1.1 What already works

- One `.env` at the repo root plus `docker compose up` brings up all 19
  services on one host (`COMPOSE_FILE` + `COMPOSE_PROFILES`).
- Any OpenAI-compatible endpoint serves the model; `gpu` profile for a local
  vLLM container.
- The `single-host-smoke` CI job builds the retrieval image from a clean
  checkout and completes an LLM round-trip.

### 1.2 What stands in the way

**Personal data is tracked.** 239 distinct email addresses appear in the tree
(not counting `example.*`, `noreply` and `muninai.org`). The obvious ones:

- `frontend/auth/whitelist.csv`: ~146 real users with names and roles, in 5
  commits of history.
- `shared/config/contributors.yml`: real contributor emails.
- `backend/docs/corpus-quality/*.json|csv`: audit outputs carrying uploader
  emails.
- Test fixtures and several docs (`backend/docs/archive/*`,
  `frontend/scripts/BACKFILL-README.md`, `shared/docs/DECISIONS.md`,
  `shared/docs/CONTRIBUTOR-INGEST.md`) quoting real addresses and names.

The rest still needs classifying (some are paper authors inside audit outputs,
some are ours). The repo is private with no forks (checked 2026-10-02), so a
history rewrite before it goes public is a complete scrub, unlike the 2026-08-04
rewrite of an already-pushed history.

**No license, no citable release.** No `LICENSE`, `CITATION.cff`, `CHANGELOG`
or tag.

**The production domain is hardcoded.** `muninai.org` in the Caddyfile (11
occurrences), the auth CORS list and `COOKIE_DOMAIN` default
(`frontend/auth/main.py:80`, `:98-103`), compose defaults
(`MUNIN_PUBLIC_URL`, `CONTRIBUTORS_SYNC_URL`, `AUTH_CHECK_ROLE_URL`,
`UNPAYWALL_EMAIL`), sender/support addresses, the gateway's `ADMIN_EMAILS`
default, the web-tool User-Agent, and ~100 links in `frontend/static/*.html`.

**Defaults are the production values.** Deliberate until now (DECISIONS.md
2026-08, "defaults must be production"), and `check_compose.py` enforces it.
For a public release it means a stranger who forgets a variable silently talks
to `auth.muninai.org`.

**The group-deployment path is our cluster.** SLURM, Environment Modules,
systemd, root, and `backend/deploy.sh` (1,983 lines, `/opt/hugin/config/cluster.env`
hardcoded). Fine as our tooling, not as someone else's install path.

**Frontend-only and backend-only are not general.** They exist only as the
VPS + cluster split joined by the autossh tunnel.

**The backend trusts its caller.** The retrieval API takes identity from the
`X-Munin-Email` / `X-Munin-Role` headers the gateway sets. That is safe today
only because retrieval binds `127.0.0.1` and the gateway reaches it through
the tunnel. Exposing retrieval on a network interface would let anyone
impersonate any user. Any split install must keep that link private.

**Stale setup docs.** SETUP-PREREQUISITES still lists SPECTER2 and
MiroThinker; SETUP-CLUSTER says the model lives in three files (it is now a
profile under `backend/config/models/`); SETUP-VERIFY checks a
`deepresearch-daemon` SLURM unit (Deep Research is in-process now);
`bootstrap.sh` documents `--admin-user varghele`.

**Branding in prompts.** All three personas say "an AI assistant on the Hugin
research cluster".

**Unpinned images.** `qdrant:latest`, `searxng:latest`, `tusd:latest`,
`vllm-openai:latest`.

**Unverified paths** carried over from SINGLE-HOST-PLAN: containerised ingest
end to end, the frontend compose on a fresh host, the `seed` and `webui`
profiles booting.

---

## 2. Decisions taken (2026-10-02)

| Question | Decision |
|---|---|
| Distribution format | **Docker Compose**, the existing two files. No Helm, Ansible or pip packaging. |
| License | **Apache-2.0.** |
| Personal data in history | **Rewrite history** with `git-filter-repo` before the repo goes public. |
| Compose defaults | **Neutral defaults.** The reference deployment's values move into its own `cluster.env` and VPS `.env`. Reverses the DECISIONS.md 2026-08 rule; record the reversal there. |
| `backend/deploy.sh` | **Stays in the repo** as the reference deployment's tooling, referenced from the docs as an example, not documented as the install path. |
| Images | **Users build their own** (`docker compose build`). No registry publishing. Changed 2026-12-27: images are published from v1.1.0 on, see [ADR 0001](adr/0001-pinning-munin.md). |
| First release | **`v1.0.0`** (changed 2026-10-06; planned as `v0.9.0`). |
| §5 questions | **Defaults accepted** for Q1 to Q5. |

Consequence of building locally: the web UI's `VITE_*` URLs can stay
build-time. Compose passes them as build args derived from `MUNIN_DOMAIN`, so
no runtime-config rewrite of the shipped UI is needed.

---

## 3. Target shape

### 3.1 Three install modes, one set of compose files

| Mode | Runs | Typical host |
|---|---|---|
| `all` | both halves | one GPU workstation or server (exists today) |
| `backend` | retrieval, Qdrant, Neo4j, GROBID, SearXNG, sandbox, pipeline, optional vLLM | GPU server or a cluster login node |
| `frontend` | Caddy, auth, gateway, tusd, hook-service, web UI | small public VPS |

Each mode is a `COMPOSE_FILE` + `COMPOSE_PROFILES` preset. In a split install
the frontend reaches the backend at `BACKEND_URL` (today `CLUSTER_TUNNEL`,
kept as an alias). Because of §1.2's header trust, that link is always private:
retrieval keeps binding loopback, and the transport is one of

- the autossh reverse tunnel (what we run, now a documented recipe),
- WireGuard or another VPN, with retrieval bound to the VPN address only,
- the same private LAN, with a firewall rule.

Plus defence in depth (§5 Q2): a shared secret the gateway sends and retrieval
requires, so a misconfigured bind is not an impersonation hole.

SLURM becomes an optional extra: its only job is serving vLLM, and
`LLM_BASE_URL` already decouples that. The vLLM SLURM scripts ship under an
"if your GPUs are behind SLURM" page.

### 3.2 Configuration: two layers, nothing else to edit

- **`.env`**: secrets and host facts. New keys:
  - `MUNIN_DOMAIN` drives the Caddyfile (`{$MUNIN_DOMAIN}`), `COOKIE_DOMAIN`,
    the auth CORS origins, `MUNIN_PUBLIC_URL`, the cluster's callback URLs, the
    webui build args, sender and support addresses.
  - `MODEL_PROFILE` names `backend/config/models/<slug>.env`, the single source
    for the model (replaces the "three files" step).
  - `BACKEND_URL` in frontend mode.
- **Mounted files** for group content, each shipped as `*.example` with the
  real file gitignored: personas, `contributors.yml`, `whitelist.csv`
  (first-boot seed). (`agents.yml` was dropped when `invoke_agent` was
  retired in 2026-10.)
- **`scripts/configure.sh`** asks mode, domain, LLM endpoint, admin email;
  generates every `openssl rand` token; writes `.env`. In a split install it
  prints the tokens that must be copied to the other side, which removes the
  "three tokens must match" failure class.

---

## 4. Phases

Each phase is independently verifiable. The reference deployment must be
unchanged after every phase; §4.7 says how that is checked.

### Phase 1: personal data and legal hygiene

1. **Inventory.** List every email address and personal name in the tree and
   in history (`git log -p --all`), classified as user, contributor, paper
   author in an audit output, or ours. Output: a private replacement map,
   never committed.
2. **Tip of tree.**
   - `whitelist.csv` and `contributors.yml` become `*.example` with synthetic
     entries; the real files are gitignored and stay on the hosts (both are
     already seed-only or deploy-synced, so production does not read them from
     git at runtime; confirm per file before moving).
   - `backend/docs/corpus-quality/` outputs move out of the repo to
     `/opt/munin/data/audits/`; the scripts that produce them stay.
   - Test fixtures and docs switch to `@example.org` addresses.
3. **History.** Back up the full repo as a tarball (2026-08-04 precedent),
   then `git-filter-repo` with `--invert-paths` for the removed files and
   `--replace-text` from the map. Verify zero matches across `git log -p
   --all`. You force-push; every clone must be re-cloned afterwards
   (includes `/opt/src` checkouts on hugin and the VPS rsync source).
4. **Legal.** `LICENSE` (Apache-2.0), `NOTICE`, `CITATION.cff`, `CHANGELOG.md`.
   Check third-party terms we pull at build time (GROBID Apache-2.0, Neo4j
   Community GPLv3 used as an unmodified image, TeX Live, BGE MIT, model
   weights under their own licenses) and list them in NOTICE.
5. **Neutral branding.** Personas say "your group's research cluster" (or an
   `INSTANCE_NAME` placeholder); `bootstrap.sh` requires `--admin-user` with no
   default; personal and internal-host names leave the docs.
6. **Doc pruning.** Decide what ships (§5 Q4).

**Verify:** the inventory script reports zero personal addresses in tree and
history; the auth and retrieval suites pass with synthetic fixtures.

> **Phase 1 DONE 2026-10-02/03.** The inventory found 281 distinct email
> addresses and 144 named people across the tree and 722 commits, a Neo4j
> password and a NIC MAC in history, and LitQA2 content in the answer
> scorecards, the C2 question set and one figure's data. The tree was cleaned
> by ordinary commits (seed files to `.example`, fixtures anonymised, per-record
> audit outputs and handoff notes removed, LitQA2 text stripped and the dataset
> revision pinned, LICENSE/NOTICE/CITATION/CHANGELOG added); history was then
> rewritten with git-filter-repo (48 paths removed, about 350 replacement
> rules, every author and committer set to the maintainer's GitHub identity)
> and force-pushed 2026-10-03. A scan of every blob and commit message in the
> rewritten history found none of the inventoried items. Open: GitHub Support
> removing the pre-rewrite pull-request refs before the repository goes public.

### Phase 2: neutral defaults and `MUNIN_DOMAIN`

1. **Pin the reference values first.** Before changing any default, write
   every production value the reference deployment currently gets from a
   default into `/opt/hugin/config/cluster.env` and the VPS `.env`. Capture
   `docker compose config` for both sides as the baseline.
2. Flip compose and code defaults to neutral (`example.org`, empty, or fail
   fast at boot for anything security-relevant like `COOKIE_DOMAIN`).
3. `MUNIN_DOMAIN` through Caddyfile, auth CORS and cookie, compose URLs,
   gateway, User-Agent, webui build args.
4. Static pages: replace absolute `muninai.org` links with relative links
   where the target is same-host, and Caddy's `templates` directive for the
   rest (§5 Q3).
5. `MODEL_PROFILE` as the single model source on the single-host path (the
   cluster already uses `deploy.sh model activate`).
6. `HUGIN_ENV` in `deploy.sh` becomes overridable, default unchanged.
7. `check_compose.py`: the "cluster defaults stay production" invariant
   becomes "defaults contain no reference-deployment value", plus "the
   reference env reproduces the baseline".
8. DECISIONS.md entry recording the reversal and why.

**Verify:** `docker compose config` with the reference env is identical to the
step-1 baseline on both sides; all `deploy.sh --dry-run` modes unchanged;
`git grep muninai.org` outside docs and the reference env templates returns
nothing; a frontend deploy, then login and the admin panel, work in production.

**Phase 2 design decisions (2026-10-04):**

- `MUNIN_DOMAIN` is **required**: compose fails with a message naming it, and
  `deploy.sh` refuses to deploy without it. No silent `example.org` fallback,
  because a cookie on the wrong domain is a broken login that is hard to see.
- **Personas are templated** (`{{MUNIN_PUBLIC_URL}}`, `{{MUNIN_CLUSTER_NAME}}`),
  rendered at load. With the reference env the rendered prompt is
  byte-identical to the measured one, pinned by a test.
- **The web UI derives its URLs at runtime** from its own hostname when no
  `VITE_*` is set, so the production build needs no configuration. `VITE_*`
  still override (the single-host layout uses them).
- Found while inventorying: the citation audit's phantom-link regex was the
  literal `search.muninai.org`, a silent no-op on any other domain. It now
  follows `MUNIN_PUBLIC_URL`.

> **Phase 2 code DONE 2026-10-04** (ec3c6ad, b2ac1f3, 6c7f457). Verified
> without deploying: the reference env reproduces production's resolved
> compose config (backend: identical plus three new variables; frontend:
> identical plus the derived ones, every value equal to the literal it
> replaces), all `deploy.sh --dry-run` modes unchanged, the adapted
> production Caddyfile differs only by the added `templates` handlers, all
> nine templated static pages render byte-identical under the reference
> values, and the personas render the measured prompts byte for byte.
> Retrieval suite: no new failures against the pre-change baseline.
>
> **Deployed 2026-10-04.** Env lines added on both hosts. Frontend: all eight
> sites serve, the templated pages are byte-identical live, cookie domain and
> CORS unchanged. Backend: `deploy.sh personas && deploy.sh retrieval`,
> `deploy.sh pipeline`, `verify` green; inside the running container the three
> persona prompts hash to the measured ones, every derived URL and User-Agent
> equals the old literal, the contributor sync pulled from the new auth, and an
> LLM round-trip completed. A real login and chat were confirmed on the live
> site on 2026-10-04 (the admin panel was not separately checked).

### Phase 3: install modes

1. Mode presets and `scripts/configure.sh`.
2. `BACKEND_URL` (alias `CLUSTER_TUNNEL`) so the frontend file runs alone.
3. Backend-alone: the frontend URLs it calls back to (`AUTH_CHECK_ROLE_URL`,
   `CONTRIBUTORS_SYNC_URL`) derived from `MUNIN_DOMAIN`; retrieval bind address
   configurable but loopback by default.
4. Gateway-to-retrieval shared secret (§5 Q2).
5. Tunnel as a recipe: the autossh unit plus a containerised autossh option
   for hosts without systemd access.

**Verify:** `check_compose.py` resolves all three modes; the strict-stub CI
job runs per mode; a split install on two VMs completes a login and a chat
turn over the tunnel.

**Phase 3 design (2026-10-04).** Item 3 landed in Phase 2.

- `BACKEND_URL` is the one address the frontend uses for the backend: the
  gateway, the upload hook's ingest call and Caddy's `/paper/*` proxy.
  `CLUSTER_TUNNEL` stays as an alias. Default `http://127.0.0.1:18080`, the
  tunnel's VPS end, so the reference VPS needs nothing.
- `MUNIN_GATEWAY_TOKEN` is the shared secret. When set, retrieval answers 401
  to any request that carries a forwarded identity header (`X-Munin-Email`,
  `-Role`, `-Group`, `-Name`) without the matching `X-Munin-Gateway-Token`; the
  gateway and Caddy send it. Unset means today's behaviour, so the reference
  deployment is unchanged until both sides are given one, and the cluster-side
  scripts that call retrieval directly with an identity header keep working.
  `configure.sh` generates it for every new install. It protects against a
  misconfigured bind; the transport must still be private.
- Modes are written by `scripts/configure.sh`: `COMPOSE_FILE`,
  `COMPOSE_PROFILES` and absolute source paths for the chosen mode, every
  secret generated, the admin address put into the whitelist seed, and for a
  split install the tokens the other side needs printed as one block (and read
  back with `--peer-env`).
- The tunnel gets a `tunnel` compose profile: a small autossh container that
  dials the VPS and forwards its `127.0.0.1:18080` to `retrieval:8080`, for
  hosts where installing a systemd unit is not an option. The reference
  deployment keeps its systemd unit.

> **Phase 3 DONE 2026-10-04** (336847c, 2e0ec3f, 8ea7a6b, 1bb0841), not
> deployed (nothing in it changes the reference deployment: `BACKEND_URL` and
> `MUNIN_GATEWAY_TOKEN` default to today's behaviour, verified against
> production with `deploy.sh verify` and the adapted Caddyfile). The tunnel
> profile was tested end to end against a throwaway sshd with a
> forwarding-only key; `configure.sh` for all four mode shapes resolves from a
> fresh copy of the tree in CI (25/25) and a split pair shares its tokens.
> Owed to Phase 6: booting a real split install on two clean machines (on
> hugin it would collide with production's project and ports).

### Phase 4: build reproducibility

1. Pin every third-party image to a version (and record the digest in a
   comment).
2. Pin Python dependencies where they float (`frontend/upload` has none at
   all, per CI's "best-effort - no pinned deps").
3. One documented build command per mode; measured build time and disk
   footprint in the docs.

**Verify:** two builds a week apart from the same tag produce the same
dependency versions.

> **Phase 4 DONE 2026-10-04** (b15fb3f). Pinned to what production runs, so
> pinning reproduces the measured system rather than moving it: exact image
> tags (vLLM, which production serves from a 0.20.2rc1 venv, gets the nearest
> release image v0.20.2), and a `constraints.txt` per Python environment frozen
> from its running image or venv. Verified by building all six images under
> throwaway tags: each image's `pip freeze` equals its constraints file. The
> webui swap from `deck.gl` to `@deck.gl/core` + `@deck.gl/layers` moved one
> unused transitive package (`@mapbox/tiny-sdf` 2.1.0 to 2.2.0). Measured
> sizes for Phase 5: retrieval 10.1 GB, sandbox 2.84 GB, knowledge 916 MB,
> auth/gateway/upload about 230 MB each. Not deployed; nothing changes until
> the next rebuild, which now reproduces today's versions instead of floating.

### Phase 5: docs

1. Replace SETUP-PREREQUISITES/CLUSTER/VPS/VERIFY with one `INSTALL.md`
   (three modes, one checklist each, verification at the end) plus
   `docs/install/` pages: split-install transport, SLURM-served vLLM, SMTP,
   upgrading. Old files: archive + stub per the repo's convention.
2. README "Running it" points at INSTALL.md; reference deployment and
   `deploy.sh` described as one worked example.
3. Remove stale content (SPECTER2, MiroThinker, `deepresearch-daemon`, "three
   files").

> **Phase 5 DONE 2026-10-04** (9862b46 and after). `INSTALL.md` plus
> `docs/install/tunnel.md` and `docs/install/reference-deployment.md`; the
> SETUP files and the old tunnel runbook archived with stubs; READMEs, the
> cluster template, bootstrap's closing steps and the webui notes corrected
> against the code. Writing the guide turned up three gaps, fixed: upload
> directories root-owned on a fresh install (tusd needs uid 1000), no
> configurable retrieval bind address for the VPN option
> (`RETRIEVAL_BIND_ADDR`), and bootstrap's tunnel key allowed any listen port.

### Release-readiness pass (2026-10-05)

A read-only audit of every document (install path, release and paper docs,
internal docs; reports kept outside the repo) found the install path's prose
accurate but the path itself broken on one machine, the API contract and the
reproduce instructions stale, and two release blockers. Decisions taken:

| Question | Decision |
|---|---|
| Sci-Hub (paper tools offer sci-hub links; the crawler uses it as a fallback) | **Keep, off by default**, behind a flag, documented neutrally. |
| `docs/architecture/HARNESS-AUDIT-2026-05.md` (built on material that is not ours to publish) | **Remove**, rephrase the code comments that cite it, drop the PAPER.md link, and **scrub it from history** before the repo goes public. |
| CITATION.cff author | The lab as an entity: **Elgeti Lab, Leipzig University Medical Faculty**; paper as preferred-citation once it has a DOI. |
| DOI repair (921 mis-keyed papers) | Internal: not mentioned in the release. Checked 2026-10-05: no mis-keyed DOI ships (only as test fixtures of the bug). One LitQA2/C2 paper (tenascin review, C2 qid b8ec372b) has a duplicate under its mangled key that stayed in the C2 shadow; only the Qwen3.6 09-17 pair answered it in the absent arm. **Left as is.** |
| Per-query data behind the paired tests | **Publish verdict tables** (qid, arm, verdict, letter; no question or answer text) for Track D, C2b and faithfulness, so the "every paired test can be regenerated" claim is true. |
| Reference-deployment names (hugin, SLURM partitions, Hetzner, the lab corpus tag) | **Keep** as the documented example; **remove links to private repos** (Hugin, munin-vps), describing that layer in a sentence instead. |

Defaults taken without a separate question: SINGLE-HOST-PLAN.md archived with
a stub; CHANGELOG 0.9.0 written as the first public release with a short
"for existing self-hosters" list of breaking changes (MUNIN_DOMAIN required,
router on by default, identity defaults removed); em-dashes fixed in current
docs and printed messages only, historical documents left as written.

Work, in order:

1. **Install-breaking code.** GROBID/gateway port clash on 8070 in
   `--mode all`; encoders treat an empty mount directory as a model and never
   fetch from Hugging Face (check for the model files, add an HF cache
   volume); GROBID's Crossref mailto from the env, not a personal address in
   `grobid.yaml`; `LLM_API_KEY` for hosted endpoints; `configure.sh --help`,
   local-mode URLs and upload page, `ACME_EMAIL`; a `bootstrap.sh` that cannot
   lock out non-Hetzner VMs; Sci-Hub behind a flag. A CI job that boots
   `--mode all` with the frontend and runs a paper search.
2. **Install docs** against step 1 and the 28 install-path defects.
3. **API contract and current references:** BACKEND-API.md (18 defects,
   including the missing `/api/research/*` and `/api/personas`), and
   CONTRIBUTOR-INGEST, RUNTIME-CONFIG, MONITORING and the pipeline docs.
4. **Paper and release docs:** the reproduce commands (retired shadow compose,
   `risk_coverage` overwriting a committed file, nonexistent download
   scripts), the per-query verdict tables, `00-INDEX` and the scorecards
   README, CHANGELOG, NOTICE, CITATION, the routing scorecards' label, the
   harness-audit removal.
5. **History hygiene:** historical banners on about 25 plans that read as
   current, archive the 3 obsolete docs and index the archive folders, fix the
   broken links, the remaining personal details, the private-repo links.

> **Pass DONE 2026-10-06.** Steps 1-3 pushed 2026-10-05 (CI smoke green on
> Ubuntu 24.04 and 26.04). Step 4: reproduce commands that run as written,
> paper-kit consistency, per-question verdict tables (32/32 aggregates
> reproduce), routing scorecard labels, CHANGELOG/NOTICE/CITATION. Step 5:
> the last personal details and private-repo links out of the tree, three
> obsolete docs archived, every archive folder indexed, broken links fixed,
> status banners on the plans that read as current, no em-dashes in the
> current reference docs. Still owed before going public: the history
> rewrite that removes the harness audit (and the personal details step 5
> removed from the tree), and GitHub Support removing the old pull-request refs.

### Phase 6: verification and release

1. Clean VM per mode, following only INSTALL.md, ideally by someone outside
   the project. Covers the SINGLE-HOST-PLAN gaps: containerised ingest end to
   end, frontend compose on a fresh host, `seed` and `webui` profiles.
2. Tag `v1.0.0` (the planned `v0.9.0` was skipped), GitHub release notes from
   CHANGELOG, Zenodo archive for the first DOI through Zenodo's GitHub
   integration (no token in the repo). The repo was recreated on 2026-10-06
   (deleted and pushed again, which dropped the pre-rewrite pull-request refs)
   and made public the same day.

### 4.7 Protecting the reference deployment

Phases 1 to 3 touch code production runs. The rule throughout: production
values are written into the reference env files **before** any default changes,
and each phase is verified by diffing resolved compose config and deploy
dry-runs against a baseline, then deploying. No phase changes production
behaviour.

---

## 5. Open questions (default in brackets)

1. **Real `whitelist.csv` / `contributors.yml` after untracking:** where do the
   canonical copies live? [On the hosts only. The auth DB is already the
   source of truth for users, and contributors already sync from auth, so the
   files are seeds.]
2. **Shared secret between gateway and retrieval?** [Yes. Small change, and it
   turns a misconfigured bind from an impersonation hole into a 401.]
3. **Static-page links:** Caddy `templates` substitution, or relative links
   plus a build-time `sed`? [Caddy `templates`, no build step.]
4. **Which docs ship?** [Keep `docs/paper-track`, `docs/agent-track`,
   `docs/paper-kit`, `docs/architecture` (the paper's evidence). Drop
   `docs/handoffs/`, corpus-quality outputs, and the dated audit and repair
   JSONs. Keep `docs/archive/` but scrub it.]
5. **Benchmarks data:** `backend/benchmarks/` holds 255 files. Do any carry
   corpus text or third-party dataset content we may not redistribute (LitQA2,
   SciFact, LitSearch items)? [Audit in Phase 1; keep scorecards and code,
   fetch datasets at run time.]
6. **Version number:** **`v0.9.0`** (decided 2026-10-02; changed to `v1.0.0` on 2026-10-06). `v1.0.0` follows after the
   hardening work still in progress.
