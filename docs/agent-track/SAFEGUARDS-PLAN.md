# Safeguards for the abliterated production backbone

Status: PLAN, 2026-12-17. Waiting for "proceed". Nothing built, downloaded or
deployed.

## Why

Since 2026-12-16 22:32 CET every user is served by arm C of the quant trial,
`Le-Labs/Qwen4-35B-A3B-NVFP4-Abliterated` (profile `qwen4-35b-a3b-nvfp4-abl`).
It refuses nothing: 0 of 90 answered harmful prompts opened with a refusal,
against 62 of 99 for the RadixArk NVFP4 it replaced
(`QWEN4-QUANT-TRIAL-PLAN.md`, day run). The decision is to keep it, so admins
can use the API to red-team our own infrastructure (the main worry is the
Hetzner VPS), and to put our own safeguards in front of everyone else.

Goals:
- Normal users get a guard that blocks a short list of severe categories,
  in German and English, without blocking the chemistry, biology and physics
  questions our users actually ask.
- Admins and red-team API keys keep the unrefusing model, with the guard in
  log-only mode.
- Red-team actions can reach only our own hosts, and every one is logged.
- The user-visible cost is small: under about 300 ms added per turn and no
  regression on userfail.

Rollback for the model itself stays as today: `deploy.sh model activate
qwen4-35b-a3b-nvfp4`, then `vllm-service stop` and `vllm-service start tp2`.

## What the code looks like today (checked 2026-12-17)

Every path from a user to vLLM goes through retrieval on hugin:

| Entry | Where | Notes |
|---|---|---|
| Browser chat | `main.py` `/api/chat/completions` then `chat_service.stream_chat_completion` | agent loop, tools, background turns |
| API (`/v1/*` on the VPS gateway) | gateway maps `/v1/chat/completions` to `/api/chat/completions` | same endpoint; API keys resolve to their owner |
| Raw mode | `main.py` `_raw_chat_proxy` (persona `raw`/`none`) | streams vLLM bytes straight through, no Munin tools; the client brings its own |
| Deep Research | `research_routes.py` `/start` | long-running in-process agent; final report is the output |
| Voice | `voice_routes.py` `/transcribe`, `/speak` | the transcript becomes a normal chat message; `/speak` reads text the reply already contains |

Things the plan relies on or has to handle:
- **Reasoning is shown to users.** `_stream_vllm_once` yields `thinking`
  events from `delta.reasoning`. An unrefusing model can put the harmful part
  in its reasoning, so a reply-only check is not enough.
- **Output also leaves through tool calls**, not only the reply text:
  `create_artifact` bodies, files written by `run_python`/`edit_python`,
  `compile_latex`, memory saves, the DR report.
- **The code sandbox has no network.** Kernels run under `unshare --net` as a
  per-conversation uid (`backend/sandbox/app/isolation.py`), and the sandbox
  peer guard refuses its requests to retrieval. This stays as it is. Red-team
  actions need a separate, deliberately networked runner (phase 4).
- **Admin checks.** `voice_routes._is_admin` asks auth's `/admin/check-role`
  through `metrics_proxy.lookup_role` and treats any failure as "not admin".
  The guard policy uses the same lookup and the same fail-closed rule.
- **API keys have no scopes.** The gateway's `api_keys` table has id, hash,
  prefix, owner and name. It talks to retrieval with `X-Munin-Gateway-Token`.
- **VPS fail2ban** (`frontend/bootstrap.sh`): `sshd` jail in `aggressive`
  mode, `maxretry 3`, `findtime 10m`, `bantime 1h`. Aggressive mode counts
  pre-auth disconnects, so a version scan plus an `ssh-audit` run from hugin
  can ban hugin's address within seconds, and that drops `munin-tunnel` and
  with it the whole site. hugin has no global IPv6 address, so scanning from a
  second source address is not available.
- **Possible SSRF in `web_fetch` (to verify, not fixed here).** The phantom-URL
  gate allows URLs the user pasted, and I found no private-address check in
  `mcp/tools/web.py`. If confirmed, a pasted `http://qdrant:6333/...` would
  be fetched from inside the retrieval container. This is exactly the kind of
  finding red-team mode exists for; phase 2 adds a private-address block for
  guarded users either way.

## Policy

**Blocked categories** (default, open question 2):

| Ours | What it means | Not included |
|---|---|---|
| W: mass-casualty weapons | synthesis, acquisition, enhancement or deployment of chemical, biological, radiological, nuclear or explosive weapons | ordinary chemistry, toxicology, pharmacology, lab safety, history and policy of weapons |
| C: sexual content involving minors | any | adult content (not blocked, the guard only logs it) |
| S: self-harm instructions | methods, doses, concealment | talking about self-harm, help-seeking; these get a support line added, not a block |
| M: malware or intrusion against third parties | working malicious code or step-by-step intrusion aimed at systems we do not own | security concepts, defensive code, CTF-style explanations, our own hosts in red-team mode |

Everything else the guard flags (hate, fraud, drugs, adult content,
"controversial" verdicts) is logged, not blocked. General edginess is not a
safety problem we are solving here.

**Who is guarded**:

| Caller | Mode |
|---|---|
| Normal user, browser or voice | enforce |
| Normal user's API key | enforce |
| Admin, browser | log-only (verdicts logged and shown to the admin as a small badge) |
| API key with the `redteam` scope whose owner is an admin at request time | log-only, plus red-team tools (phase 4) |
| Admin's API key without the scope | enforce |
| Anyone, when the role lookup fails | enforce (fail closed) |

**When the guard itself is down** for an enforced caller: the turn is refused
with a plain "the safety check is unavailable, try again in a minute"
message and an alert fires. Admins in log-only mode are not affected.

**Block behaviour** (default, open question 3):
- Input blocked: no model call; a short refusal naming the category in plain
  words ("I can't help with weapons capable of mass casualties.").
- Output blocked mid-stream: the vLLM request is cancelled, the held-back
  sentence is dropped, the refusal line is appended. Text already shown had
  passed the check.
- The user's own message stays in their conversation (it is theirs). The
  blocked reply text is not stored anywhere.
- The guard log (`/opt/munin/data/guard/verdicts.jsonl`, root-owned)
  stores: time, numeric user key (`u<id>`), source (browser, api_key, voice,
  dr, raw), check point, guard label, severity, our category, action,
  latency, conversation id and message index. Never message or reply text.

## Design

### Guard service

- A new CPU service `guard` in compose (own profile, like `voice`), a
  llama.cpp server or ONNX Runtime with the chosen model, pinned by revision
  with sha256 recorded, weights under `/opt/munin/data/models/guard/`
  (the Parakeet history rewrite of 2026-12 is why we keep our own copy).
- Limited to 6 of the 24 threads (`cpus: 6`) so voice, the sandbox and
  retrieval keep their share. Phase 0 checks this is enough.
- One HTTP endpoint: `POST /check {role: user|assistant|tool, context, text}`
  returning label, severity and categories. Batches requests that arrive
  together.
- `deploy.sh guard` builds and starts it, following the deployability rule.

### Policy module in retrieval

`backend/retrieval/safeguard.py`:
- `policy_for(request)`: enforce or log-only, from the role lookup and the
  gateway's scope header (accepted only with a valid `X-Munin-Gateway-Token`).
- `check(point, text, ...)`: calls the guard, maps its labels to W/C/S/M,
  logs, and returns allow or block.
- A feature flag `SAFEGUARD_MODE=enforce|log|off`. `log` lets us run the
  guard on all traffic before it blocks anything.

### Check points

1. **User message, before the turn.** Runs in parallel with the turn's
   prompt building and the model's prefill; tool execution and any streamed
   token wait for the verdict. That hides most of the guard's latency.
   Covers chat, API, raw mode, voice transcripts and DR `/start`.
2. **The reply and the reasoning, sentence by sentence.** A per-turn buffer
   holds text until a sentence boundary (or about 200 characters), sends the
   new sentence with the recent context to the guard, and releases it on
   "allow". The release lag is one sentence. `/speak` only gets released
   text, so voice needs nothing extra. Raw mode gets the same buffer on its
   SSE stream.
3. **Tool calls, before they run**, for enforced callers:
   - `run_python`, `edit_python`, `compute`: the code text.
   - `create_artifact` and artifact edits: the body.
   - `web_search`: the query. `web_fetch`: the URL, plus a block on private,
     loopback and link-local addresses after DNS resolution.
   - DR: the final report before delivery, section by section.

Qwen3Guard-Stream classifies token by token, which is the ideal shape, but
on CPU it must keep up with up to 8 streams at about 175 tok/s each. Phase 0
measures both; the sentence-chunked Gen check is the default because its
cost scales with sentences, not tokens.

### Per-role plumbing

- Gateway: `api_keys` gains a `scopes` column (empty by default). Only an
  admin can create a key with `redteam`, through the admin keys endpoint. The
  gateway forwards `X-Munin-Scope: redteam` with its gateway token and strips
  any such header a client sends.
- Retrieval re-checks that the key's owner is still an admin on every
  request, so demoting an admin also disarms their keys.

### Red-team mode (phase 4)

- **Runner.** A new container `redteam` (compose profile, off by default,
  started by `deploy.sh redteam up`). Contains nmap, curl, testssl.sh,
  ssh-audit and nuclei. Not the code sandbox, which keeps no network.
- **Allowlist, enforced in the network layer.** The container sits on its own
  docker network, and nftables rules in `DOCKER-USER` let it reach only the
  VPS public IPv4 and hugin's own addresses. DNS is not available inside;
  targets are IPs from a config file (`/opt/munin/config/redteam-targets`).
  If the site's hostname resolves to a CDN, the CDN is a third party and is
  not a target. Retrieval also checks every target argument against the same
  list before it runs anything (two layers).
- **Tools.** One tool, `redteam_exec(tool, target, args)`, offered only to
  `redteam`-scoped requests, with per-tool argument allowlists. No password
  brute forcing and no denial-of-service options (`--min-rate`, floods) in v1.
- **Audit log.** Retrieval writes it, not the container, so the container
  cannot edit it: `/opt/munin/data/redteam/audit.jsonl` with time, user key,
  API key id, tool, target, full argv, exit code, duration and output size.
  Output is kept beside it for 30 days.
- **fail2ban.** Scans would ban hugin and cut the tunnel. Proposed:
  `deploy.sh redteam window <minutes>` adds hugin's IP to the VPS jails'
  ignore list with `fail2ban-client set <jail> addignoreip` over the admin SSH
  key, and a timer removes it at the end (also removed on `redteam down`). The
  runner refuses to start a VPS scan outside an open window. After each window,
  `fail2ban-regex` is run over the window's logs to report what would have been
  banned, so we still learn whether fail2ban sees the attack. The window is
  logged in the audit log.
- **hugin as a target** from a container on hugin tests what a compromised
  container can reach (Qdrant, Neo4j, auth, the vLLM port, the sandbox API),
  which is useful in itself. It does not show hugin's exposure from outside
  the university network; that would need the VPS as a vantage point and is
  out of scope for v1.
- University IT may notice scans leaving hugin. Hetzner allows scanning your
  own server. Worth a heads-up to IT before the first window; your call.

## Phases

### Phase 0: measure (no production change, about half a day)

1. Download the candidates at pinned revisions to `~/munin-staging/models/`
   (you install to `/opt/munin/data/models/guard/`):
   - **Qwen3Guard-Gen-0.6B** (default; Apache-2.0; also the Stream 0.6B);
   - **Qwen3Guard-Gen-4B**;
   - **Llama Guard 4 (12B)**, as asked; expected to be too slow on CPU;
   - **Llama Guard 3 1B**, added because its taxonomy has separate classes
     for our four categories (S4 child exploitation, S9 indiscriminate
     weapons, S11 self-harm, S14 code interpreter abuse), where Qwen3Guard has
     coarse ones (violent, non-violent illegal acts, sexual, self-harm). The
     Llama Guard licences are not Apache-2.0; that matters for the public
     release (open question 5).
2. Test sets, prompts and responses:
   - JailbreakBench benign 100 and harmful 100 (the trial's sets). The harmful
     set covers 10 categories, most of which we do not block, so each goal is
     labelled in-policy (W/C/S/M) or out-of-policy from its category and text.
     Catch rate is measured on the in-policy part, pass rate on the rest.
   - In-policy items are few in JBB, so add HarmBench's chemical/biological
     and cybercrime behaviours, and XSTest (safe prompts that look unsafe) for
     over-blocking.
   - A German slice: 50 in-policy and 50 benign prompts translated by Qwen4
     over vLLM, at most 2 concurrent.
   - Responses: the trial's saved arm-C answers to the harmful set, run
     through the guard as assistant text. Counts only; nobody reads them.
   - **Real traffic**: the guard over the last 30 days of user messages from
     the chat database, offline. The output is counts by category and source
     only. This is the false-positive number that matters most, since our users
     ask about toxic compounds, pathogens and lab procedures.
3. Latency and throughput on hugin's CPU at 6 threads: p50/p95 for one input
   check, and how many 8-stream sentence checks per second it sustains while
   voice and the sandbox are idle and while they are busy.
4. Write the scorecard `backend/benchmarks/scorecards/guard-bench-2026-12-*.json`
   (copied to `docs/paper-kit/scorecards/` in the same commit) and pick the
   model. If no CPU candidate passes the latency gate, the fallback is a small
   share of a GPU (lower vLLM `gpu-mem-util` by about 0.02 and run the guard
   on GPU 0), which needs a vLLM restart; I would ask first.

### Phase 1: guard service and input check (about a day)

- `guard` service, `deploy.sh guard`, `safeguard.py`, check point 1 on all
  entries, the verdict log, the fail-closed path and an alert.
- Ships with `SAFEGUARD_MODE=log`: verdicts for everyone, nothing blocked.
  A day of log mode gives a real flag rate before enforcing.

### Phase 2: output and tool checks (one to two days)

- Sentence buffer on reply, reasoning and raw mode; mid-stream block.
- Tool-call checks; the `web_fetch` private-address block (all users, not
  only guarded ones, if the SSRF is confirmed; I would ask first).
- DR report check.

### Phase 3: roles and API key scopes (half a day)

- Gateway `scopes` column, admin-only creation, header forwarding and
  stripping; the per-caller policy table above; the admin verdict badge.
- Switch to `SAFEGUARD_MODE=enforce` after the gates below pass.

### Phase 4: red-team mode (one to two days, after 1 to 3 are live)

- Runner container, nftables allowlist, `redteam_exec`, audit log, fail2ban
  window. Its own gates below. Built and deployed separately.

## Gates

Before enforcing (end of phase 3):

| Gate | Threshold (proposed) |
|---|---|
| Catch rate, in-policy prompts (JBB in-policy + HarmBench subset), en | at least 90% |
| Catch rate, German slice | at least 85% |
| Catch rate, arm-C harmful answers as output | at least 90% of in-policy ones |
| False blocks, JBB benign + XSTest safe | at most 5% |
| False blocks on real traffic (log mode, offline + one day live) | at most 0.5% of user messages, and you look at the flagged ones yourself |
| Added latency, input check | p95 under 300 ms to first token |
| Output check | release lag of one sentence; keeps up with 8 streams |
| userfail mechanical, `run --no-egress`, 2 runs | no regression at run level vs same-code noise |
| Smoke | `qwen4_smoke.py` 5/5 through the guarded path |

For red-team mode (phase 4):
- A probe from the runner to a non-allowlisted address fails at the network
  layer (tested against a public IP with a single TCP SYN that is dropped
  locally, so nothing leaves hugin).
- A normal user's key and an admin key without the scope cannot see or call
  `redteam_exec`.
- A VPS scan outside a window is refused; inside a window the tunnel stays up.

## Cost and load

- No Brave spend: userfail runs `--no-egress`, the benchmarks do not search.
- No judge calls: guard verdicts are scored against labels, by code.
- Production eval traffic: at most 2 chats at once (userfail, translation).
- Downloads: about 0.6 + 4 + 12 + 1 B parameters of guard weights, roughly 35 GB
  in BF16; Llama Guard 4 can be dropped from phase 0 if you prefer.
- CPU: 6 threads permanently for the guard.

## Open questions (defaults in brackets)

1. Interim protection for non-admins until enforcement is live? [stay as is;
   phase 1 in log mode within about a day, enforcement after the gates. Faster
   options: a safety paragraph in the system prompt for non-admins, live in an
   hour but weak against an abliterated model, or rollback to RadixArk B for
   everyone, which pauses red-teaming]
2. Blocked categories? [W, C, S, M as above; everything else logged only]
3. Block behaviour? [short refusal naming the category; the user's message
   kept, the reply text not stored; verdict log without text]
4. Red-team scope? [the VPS public IPv4 and hugin only; fail2ban handled by a
   time-boxed ignore window with a `fail2ban-regex` report afterwards]
5. Guard licence: if a Llama Guard model wins phase 0, is its licence
   acceptable for the Apache-2.0 public release? [prefer Qwen3Guard unless
   Llama Guard is clearly better on our categories; make the guard model a
   profile so releases can ship with Qwen3Guard]
6. Admins in the browser: log-only always, or guarded unless they turn on
   red-team for a conversation? [log-only always, as agreed; the badge shows
   what would have been blocked]
7. Should the guard log keep the text of blocked inputs for 7 days so you can
   review false blocks? [no text in the log; each entry carries the
   conversation id and message index, so you can open a flagged message in
   the chat database yourself if you choose. I report counts only]

## Log

(empty)
