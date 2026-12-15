# Automated chat review: a feedback loop for the harness

Status: PHASES 1, 1b, 2, 3 LIVE (phase 3 and the Review tab groups deployed 2026-12-15). Phase 4 (fix tasks) planned 2026-12-15, section 10e, Q12-Q18 open. Q1-Q4, Q6, Q8-Q11 defaults accepted, Q5 changed to $5, Q7 with a data-quality caveat.
Branch: `varghele/review-loop`.
Origin: the manual chat review of 2026-12, kept local in `docs/chat-review-2026-12/`. Four Claude agents found, among other things, the Qwen4 claimed-action pattern, the dead standby key and two red CI suites. That review took one afternoon of agent time; this plan makes it a weekly job that uses the running model.

## Decisions already made (2026-12-14)

| # | Question | Decision |
|---|---|---|
| D1 | Is a weekly automated analysis of stored chats acceptable? | Yes. Users know about it. |
| D2 | Which model judges? | Qwen4 (production model) first, Claude as a second judge. The operator replaces the Anthropic key. |
| D3 | Scope | Browser chats only. API traffic goes mostly to the base model and runs inside its callers' own harnesses. |
| D4 | Who reads, and how are decisions made? | The operator reads the report and decides by email or in the admin dashboard; decisions are then implemented. |

## 1. Goal and non-goals

**Goal.** Every week, find where Munin failed real browser users. Each failure is turned into an evidenced finding, and the operator decides what happens to it. Accepted findings become regression cases and fix tasks, and every fix is measured against the growing case set before anyone merges it.

**Non-goals.**
- The model never changes its own prompts, tools or code. A single model judging and fixing its own outputs optimises for what it already believes is fine. The claimed-action pattern is exactly what Qwen4 does not see as a failure.
- No automatic merge and no automatic deploy. Deploys need sudo on hugin, and that stays with the operator.
- No API-key traffic (D3), no temporary (ephemeral) chats (never stored), and no deleted conversations.

## 2. The loop

```
 chats.db ─▶ 1 COLLECT ─▶ 2 TRIAGE ─▶ 3 REPORT ─▶ 4 DECIDE ─▶ 5 ACT ─▶ eval set / branch
 (weekly)    scripts      Qwen4 +     file +      dashboard    eval case: mechanical
                          Claude      email       (+ email     fix task: agent plans,
                          2nd judge               link)        operator approves, agent
                                                               builds + measures,
                                                               operator merges + deploys
```

| Stage | Runs where | Model | Output |
|---|---|---|---|
| 1 Collect | hugin, systemd timer | none | `metrics.json`, `packets/*.json` |
| 2 Triage | hugin, same job | Qwen4, then Claude on a subset | `findings.json` |
| 3 Report | hugin, same job | none | `report.md`, email summary |
| 4 Decide | admin dashboard (VPS) and email | none | `decisions.jsonl` |
| 5 Act | hugin, decision worker | Claude (cases, fix tasks) | userfail cases, fix branches, results |

Everything lives under `/opt/munin/data/reviews/<YYYY-Www>/` on the cluster. Chat content never leaves the cluster, except for the pseudonymised excerpts sent to Claude (D2).

## 3. Stage 1: collect (no model)

These are the scripts behind this round's numbers, made into a package. The scratchpad scripts `review/01-failures`, `02-tools`, `03-user-spotted` and `04-usage` hold the logic; they move to `backend/benchmarks/munin_bench/review/collect.py`.

- **Window.** The previous ISO week (Mon to Sun, Europe/Berlin). Browser conversations only. Admin conversations are a separate stratum, and harness accounts are excluded, using the same rules as this round.
- **Metrics** (`metrics.json`), each with the same figure for last week and the 2026-12 baseline:
  - Activity: users, conversations, user turns.
  - Turn failures: error markers by kind (`stream_error`, `context_full`, empty or orphaned turns, Stop).
  - Latency: p50 and p90 per turn, turns over 5 minutes.
  - Tool calls: count and failure rate per tool, failures classified as in `02-tools`.
  - Audit hits: claimed-action (`claim_audit`), invented authors, phantom URLs, citecheck markers.
  - Language: stray CJK characters, replies in the wrong language.
  - Feedback: Report-button filings, complaint candidates from the regex shortlist.
  - Failover: requests routed to the standby, and auth blocks.
- **Packets.** One JSON file per conversation with at least one signal: a marker, an audit hit, a regex complaint candidate, a Report filing, or abandonment right after an assistant turn. The format is the existing staging packet (`/opt/munin/data/evals/user-failures/staging/packets/`, see `BRIEF.md`): conv, persona, created, title, reported, turns `{i, role, at, text, tools}`. Long texts are cut the same way. Users appear as pseudonyms: a stable `U<n>` from a map that stays on the cluster.

This stage alone is a useful weekly report, so it ships first.

## 4. Stage 2: triage (model)

**Qwen4 pass.** One request per packet, through `vllm_client` with `purpose="review"`, at most 2 in flight. The prompt is the `BRIEF.md` signal list, rewritten to return JSON.

Each finding uses the staging finding schema plus three fields:
- staging fields: `turn`, `question`, `answer_excerpt`, `user_reaction`, `signals`, `category`, `expected`, `grading_hint`, `severity`, `confidence`;
- `justified`: yes, no or partly, judged against the preceding assistant turn and its tool results;
- `evidence`: the turn indices and tool results that decide it;
- `status`: NEW, KNOWN or RECURRING, matched against the userfail case store and `docs/agent-track/TODO.md` by category and conversation.

**Claude second judge (D2).** Claude re-judges:
- every finding with `confidence` below 0.7;
- every finding with severity `high`;
- every finding where Qwen4 says "not a failure" but a mechanical signal fired (marker, audit hit, Report filing);
- a random 10% of the rest, to measure drift between the two judges.

Claude gets the same pseudonymised packet. It is called through its own key, `REVIEW_ANTHROPIC_API_KEY`, kept separate from the standby key so a spend limit or a revoked key affects only one of them. Where the two judges disagree, the report shows both verdicts; the operator decides.

**Calibration before go-live (phase 2 gate).** Run stage 2 once over 2026-10-16 to 2026-12-14 and score it against this round's hand labels:
- 52 coded complaint turns, with justified or not (`complaints.tsv`);
- 36 confirmed claimed-action turns;
- 6 conversations abandoned after a bad turn.

| Measure | Gate |
|---|---|
| Recall on justified complaints | Qwen4 + Claude ≥ 0.85 |
| Precision of "justified" | ≥ 0.80 |
| Claimed-action turns flagged | ≥ 0.90 (the mechanical audit already reaches 35/36) |

The Qwen4-alone numbers are reported too. They tell us how much the second judge is worth.

## 5. Stage 3: report

`report.md` holds:
- the week against last week and the baseline, with a short line per metric;
- findings grouped by category, ranked by severity times count;
- each finding with its conversation prefix, pseudonym, paraphrase, the evidence turn, both verdicts and its status;
- for RECURRING findings, the earlier case or TODO item it matches.

No verbatim user text appears in the report; packets keep the text on the cluster.

**Email.** A short summary goes to the operator through the existing auth SMTP settings: counts, the top 5 findings, regressions, and a link to the dashboard tab. Regressions are, for example, a doubled claimed-action rate or a tool failure rate up 5 points; these also go to `MUNIN_ALERT_WEBHOOK` when it is set.

## 6. Stage 4: decide (D4)

**Dashboard.** A new admin tab, "Review", lists the weeks. Per finding there are four actions:

| Action | Meaning |
|---|---|
| Make it a test case | Becomes a userfail case (stage 5a) |
| Fix it | Starts a fix task (stage 5b) |
| Known / won't fix | Recorded with a reason; matching findings are marked KNOWN in later weeks |
| Wrong finding | Recorded; feeds back into judge calibration |

Several findings can be bundled into one fix task.

**Email decisions.** Email carries the summary and the link. Decisions are made in the dashboard, because acting on an emailed reply would let anyone who can forge a From line start a code-writing agent. If deciding from the inbox matters, the email can carry one-time decision links (signed, expiring after 7 days, single use). These still require an admin login when opened: one click from the mail, with the dashboard's authentication. See Q4.

**Plumbing.**
- The dashboard calls new retrieval routes `/api/admin/review/*` (list weeks, get report, get finding, post decision) through the gateway and tunnel, the same way the Metrics tab reaches `/api/admin/metrics/*`. They are admin-only, behind the existing role check.
- Decisions are appended to `decisions.jsonl` in the week's directory.

## 7. Stage 5: act

**5a. Test case (mechanical, safe).**
1. The decision worker drafts a userfail case from the packet and finding, following `CURATE.md`. Claude writes the rubric and mechanical checks, as for the existing 111 cases.
2. It validates the case: replay files exist, and the checks parse.
3. It runs the case x3 with `--no-egress` against production to record a baseline.
4. The case lands in the store with `source: review-<week>`.

**5b. Fix task (agent, two operator gates).** This follows the plan-first rule the operator already works by.
1. **Plan.**
   - A headless Claude Code run (`claude -p`) on hugin, in a fresh worktree from `main`, on branch `review/<week>-<slug>`.
   - It gets the finding(s), the packets' pseudonymised excerpts, the repo's CLAUDE.md files, and an instruction to write a plan only.
   - The plan goes to the dashboard: files to change, tests to add, how success will be measured.
2. **Gate 1, the operator approves the plan.** They can comment and send it back, or reject it.
3. **Build.**
   - The agent implements on the branch.
   - It runs the hermetic test suite, plus the new cases and the related userfail cases x3 as an A/B against `main`.
   - Its commit rules are the operator's: single-line messages, no push.
4. **Gate 2, the operator reviews the result.** The dashboard shows the diff summary, test results and A/B numbers. Merging, pushing and deploying stay manual.

Limits for the agent:
- It works only in its worktree, so it cannot touch the main checkout.
- Its tools are restricted: no `sudo`, no `docker compose up/down`, no network calls except the Anthropic API and the local stack for evals.
- A budget cap of $5 applies per task (Q5).
- At most one fix task runs at a time, and eval replays keep the 2-in-flight limit.

## 8. Scheduling and load

- **Timing.** Stages 1 to 3 run Monday at 00:15 Europe/Berlin, over the ISO week just ended (vLLM is stopped 02:00 to 06:00; see Q1). Expected load at today's volume (10 to 15 conversations a week, about 70 user turns): about 20 to 40 packets, under an hour of model time.
- **Yielding to users.** Triage pauses while a real browser turn is streaming (stream registry count > 0) and resumes when the stack is idle. Review requests use `purpose="review"`, so they show up separately in `munin_vllm_tokens_total`.
- **Decision worker.** It polls `decisions.jsonl` every 5 minutes, but runs replays and fix-task builds only between 19:00 and 01:30 or at weekends. Sage-era data showed eval load roughly tripling real users' turn latency (22 s against 8 s median). The window is configurable.

## 9. Privacy (D1)

D1 settles consent. What remains is data handling:
- **Pseudonyms.** Pseudonyms everywhere outside the packets. The pseudonym map stays in `/opt/munin/data/reviews/pseudonyms.json`, readable by root only.
- **What goes off the cluster.** Only pseudonymised packet excerpts go to Claude: the triage judge and the case or fix drafting.
- **Retention.**
  - Packets are deleted after 90 days unless promoted to a userfail case.
  - Promoted cases follow the existing case store.
  - Reports, findings and decisions are kept; they hold no verbatim text.
- **Deletion.** A conversation the user deletes later is dropped from future collection. Its packet is removed on the next run, unless it was already promoted to a case (Q6).

## 10. Phases

| Phase | Content | Gate to the next |
|---|---|---|
| 1 | Stage 1 + 3 without a model: `collect.py`, `report.md`, email summary, systemd timer, tests on a fixture DB | Two weekly reports read by the operator |
| 2 | Stage 2: Qwen4 triage, Claude second judge, calibration against the 2026-12 hand labels | The gates in section 4 |
| 3 | Dashboard Review tab, `/api/admin/review/*`, `decisions.jsonl`, stage 5a (test cases) | Two weeks of decisions; cases replay cleanly |
| 4 | Stage 5b (fix tasks: plan, approve, build, measure) | The first three fix tasks, reviewed end to end |
| 5 | Regression alerts, trend charts in the Review tab | |

Each phase is its own branch and plan check-in. Phase 4 is the riskiest and gets its own short design note before building.

## 10b. Phase 1b: the Review tab (built 2026-12-14)

Operator decisions 2026-12-14: an admin dashboard tab (not a standalone page);
backfill every week since the gateway log starts; conversations as pointers
only; no images in the e-mail, only a link.

- `metrics.json` gains `conversations` (ranked pointers: prefix, pseudonym,
  signal counts, weight) and `window`.
- Retrieval serves `metrics.json` read-only at `/api/admin/review/weeks[/{week}]`
  (`review_routes.py`, the Metrics tab's admin check). Packets and the
  pseudonym map are never read by it.
- The webui's admin dashboard has a Review tab: week picker, regression box,
  stat tiles with the change against the previous week, four trend charts
  (activity, failure rates, turn time, quality signals), tool and failure-cause
  charts for the week, the ranked conversation list, and the admin stratum
  folded away.
- The e-mail's first line links to `https://chat.muninai.org/?admin=review&week=<week>`
  (`REVIEW_DASHBOARD_URL` overrides). The webui reads `?admin=` once, removes
  it from the address bar, and opens the dashboard only for an admin.
- Backfill: run the job once per past week with `--no-mail`, oldest first, so
  each week compares with the one before.
- Regression alarm tuned on the backfill (2026-12-14). Week-over-week fired in
  14 of 29 weeks (W22-W50), mostly small-sample swings. Now a week is compared
  with the median of the previous 4 weeks that had at least 20 replies, needs
  at least 50 replies itself, and each alarm needs an absolute floor as well as
  a jump:
  - tool failure rate at least 7 points over the median, and at least 15 failures;
  - error markers on at least 4% of replies, at least 5 of them, and at least twice the median rate;
  - p90 turn time at least 180 s and at least twice the median;
  - claimed-action notes at least 3, and at least twice the median;
  - stray CJK characters in at least 5 replies, and at least 3 times the median.

  Replayed on the same 29 weeks: 7 alarm, each a clearly bad week (W24, W28,
  W30, W31, W33, W35, W50).

## 10c. Phase 2: judging (built 2026-12-14)

- `munin_review/triage.py`. Qwen4 on the local vLLM (`REVIEW_VLLM_URL`,
  default `http://localhost:8000`) judges every real-user packet, with
  thinking on (budget 6000) and the verdict schema enforced by vLLM's
  structured output. Claude Opus 5.5 (`REVIEW_ANTHROPIC_API_KEY`, effort high,
  structured outputs, server-side `fallbacks: "default"`) judges again where
  Qwen4 failed, was unsure (confidence below 0.7), rated a failure high, or
  found nothing although a hard signal fired, plus a 10% sample seeded by the
  week. Admin packets are not judged (Q7).
- Categories are the userfail case store's twelve plus `claimed_action`,
  `wrong_language` and `other`. `status` is KNOWN when the case store already
  has that category, else NEW (category-level RECURRING was too coarse to be
  useful: every week would recur).
- Outputs: `findings.json` per week (both judges' findings), and
  `metrics.json` `triage` (counts plus merged failure rows: one row per failed
  turn, which judges found it, whether they agree). The report, the e-mail
  (the five worst) and the Review tab ("Judged failures") show the rows.
  Paraphrases only: the prompt forbids quotes, names and file contents.
- A failed judge never fails the week; no vLLM means the week is counted, not
  judged, and says so.
- The job runs in its own venv (`/opt/munin/services/review/venv`, anthropic
  pinned with llm-claude's constraints). A manual root run reads
  `/opt/hugin/config/cluster.env` itself (`--env-file`).
- Calibration: `python -m munin_review calibrate --from 2026-W42 --to
  2026-W50 --gold <file>` judges the stored packets and scores them against
  the 2026-12 hand labels (`calibrate.py`): complaint recall, justified
  precision, claim recall, for Qwen4 alone and with Claude. Results go to
  `reviews/calibration/`.

### Calibration result (2026-12-14, W42-W50)

| | Qwen4 alone | Qwen4 + Claude | Gate |
|---|---|---|---|
| Complaint recall | 0.806 | 0.935 | 0.85 |
| Justified precision | 0.925 | 0.906 | 0.80 |
| Claim recall | 0.833 | 1.000 | 0.90 |

Scored against the hand labels plus 11 real complaints they had missed, found by reading the 22 "justified, not in the labels" calls (first pass: precision 0.771). Claude cost about $11 for the eight weeks. Phase 2 goes live with Claude on.

## 10d. Phase 3: decisions and test cases (built 2026-12-15)

Phase 3 lets the operator decide on each judged failure in the Review tab. A "test case" decision turns the failure into a userfail case that replays cleanly. Fix tasks are phase 4: in phase 3, "fix it" is recorded and shown as queued, nothing more.

**1. Finding ids.** Each merged failure row gets `id = <conv8>:<turn>`, unique within a week. Old weeks get it on read.

**2. API** (retrieval, under the existing admin check).
- `POST /api/admin/review/weeks/{week}/decisions` with `{finding, action, reason?}`. `action` is one of `case`, `fix`, `known`, `wrong`. The route checks that the finding exists in the week's rows, then appends `{finding, action, reason, by: <admin user id>, at}` to `<week>/decisions.jsonl`. The last decision for a finding wins.
- `GET /weeks/{week}` adds `decisions` (latest per finding) and `actions` (the worker's results, from `<week>/actions.jsonl`). `GET /weeks` adds an undecided count per week.
- The routes still never read packets, cases or the pseudonym map. The retrieval container already mounts `/opt/munin/data` read-write.

**3. Review tab.**
- Each failure row gets four buttons: Test case, Fix, Known / won't fix, Wrong finding. An optional reason is required only for Known.
- Each row shows a status chip: undecided, decided, case drafting, case ready (baseline 2/3), validation failed (why), queued for fix (phase 4).
- An "undecided only" filter, plus "12 of 18 decided" in the header.
- For a drafted case the tab shows its category, checks and rubric (all model-written). The case's turns stay on the cluster, because they are condensed user text.

**4. Decision worker** (`python -m munin_review act`, host timer every 15 minutes, same venv and unit hardening).
1. It reads every week's `decisions.jsonl` and picks `case` decisions with no result yet.
2. **Draft.** Claude Opus 5.5, on the review key, gets `CURATE.md`, the packet and the finding, and writes one case JSON. A long conversation is condensed to 1-4 turns, as for the existing 111 cases. Attachments the case needs are copied from `user_docs` into `files/<id>/`; if one is gone, the case stops at "needs attachment". The id is `uf-r<YYYY>W<ww>_<n>`, and `source` records `{review_week, finding, conv, turn}`.
3. **Validate** with `munin_bench.userfail.cases.parse_case` against the store. If it fails, Claude gets one retry with the error; a second failure is recorded with the error.
4. **Stage.** The case is written to `staging/review/`, not `cases/`, so suite runs don't pick it up yet.
5. **Baseline.** Inside the replay window it runs `run --ids <id> --no-egress` three times, judges rubric cases, and records the pass counts. A case that replays without errors moves into `cases/`. Pass or fail doesn't matter, because a failing baseline is the point of a regression case.
6. Every step appends to `<week>/actions.jsonl` with the case id, step, outcome and cost.

**5. Deploy.** `deploy.sh review` also rsyncs `benchmarks/munin_bench` into the review service, so the worker runs a deployed runner, not the repo checkout. A second unit pair, `munin-review-act.service` and `munin-review-act.timer`, is installed and enabled. anthropic is already in the venv.

**6. Categories.** The userfail store gains `claimed_action`. The review's `wrong_language` maps to the store's `language`.

**7. Status from decisions** (replaces the case-store rule). Today every category already in the 111 cases is marked KNOWN, which says little. New rule, by category, with a link to the decision it matched:
- KNOWN: an earlier week has a Known / won't fix decision for this category;
- RECURRING: an earlier week turned this category into a review case or a fix;
- NEW: otherwise.

**8. Wrong-finding feedback.**
- `calibrate --decisions` scores the judges against the operator's own decisions: Wrong finding counts against a judge, Test case or Fix counts for it.
- The Review tab shows, per judge, the share of its decided findings the operator kept.

**9. Mail.** The Monday mail adds a line such as "5 failures from last week are still undecided".

**10. Tests.**
- Routes: validation, last decision wins, unknown finding rejected, admin-only contract.
- Worker: fake Claude, a temporary store, validation failure and retry, missing attachment, window gating.
- Frontend: buttons, chips, the filter.

**Gate to phase 4:** two weeks of decisions, and the review cases replay cleanly.

## 10e. Phase 4: fix tasks (plan, 2026-12-15)

Phase 4 turns a "Fix" decision into a proposed code change with a measured before and after. It refines section 7, 5b. Nothing merges, pushes or deploys without the operator.

**What before and after mean.** A fix is measured on userfail cases, never on the live week:
- **Before:** the cases replayed against production (`main` as deployed).
- **After:** the same cases replayed against a second stack instance that runs the fix branch.
- Both arms run in the same window, 3 replicates each, egress off, and are scored with the existing `munin_bench userfail compare` (run level, against the noise reference). Comparing against the baseline from the night the case was drafted would mix in a different day's load and model state.
- After the operator deploys a fix, the weekly review gives the field check: the category's failure count per week, and the next weeks' findings of that kind marked RECURRING with a link to the fix.

**1. Trigger and states.** A Fix decision on a finding, or on a group (one task, from the group's worst finding, as for test cases), creates a task in `<week>/fixes/<task>/`. Task id `fx-<YYYY>W<ww>_<n>`. States, appended to `actions.jsonl` like phase 3:

`queued` -> `planning` -> `plan_ready` (gate 1) -> `building` -> `measuring` -> `result_ready` (gate 2) -> `merged` | `dropped`

plus `revise` (back to planning or building with the operator's comment), `over_budget` and `failed` (with the reason).

**2. A case first.** A fix is measured on cases, so a Fix decision whose group has no case yet gets one drafted first (the phase 3 worker, same rules). The task waits until the case is promoted. If the drafter rejects the case, the task still gets a plan, but its result says "not measurable by replay".

**3. The fix agent.** Headless Claude Code (`claude -p --bare`), Opus 5.5, on the review API key (Q5).
- **Who.** It runs as an unprivileged system user `munin-fix`: no sudo, not in the docker group, no read access to `/opt/munin/data` or `cluster.env`. The worker (root) prepares its inputs and runs everything that needs privileges.
- **Where.** A clone of the GitHub repo at `/opt/munin/fix/repo`, updated to `origin/main` (the pushed state, Q17) before each task. Each task gets a worktree `/opt/munin/fix/wt/<task>` on branch `review/<task>`.
- **Inputs.** A task folder outside the worktree (read-only, `--add-dir`) with the finding(s) and paraphrases, the pseudonymised packet excerpt, the task's cases, and the operator's comments. The repo's CLAUDE.md files apply as usual.
- **Tools.** Read, Grep, Glob, Edit and Write inside the worktree. Bash only for `pytest` in a prepared test venv and `git status/diff/add/commit`. Claude Code's sandbox limits writes to the worktree and network to the Anthropic API.
- **Budget.** `--max-budget-usd` per run. The planning run gets $1.50 of the task's $5 and the build gets the rest minus the measuring judge (item 6). At the cap the run stops and the task shows `over_budget` with what it has.
- **Commit rules.** The operator's: single-line messages, authored as the operator, no Co-Authored-By, no push.

**4. Gate 1: the plan.** The planning run writes `plan.md`: the cause it found (with file and line), the change, the tests it will add, which cases should flip, and the risk to other behaviour. The Review tab shows the plan on the task's row, with Approve, Revise (comment box) and Drop. Revise reruns planning with the comment, on the same budget.

**5. Build.** The build run implements the approved plan on the branch, adds unit tests, runs the hermetic tests of the code it touched in the test venv, and commits. Then the worker checks the diff mechanically:
- only paths in scope (Q16);
- no new dependencies;
- no user text: no run of 8 or more words in the diff matches the packet. The repo stays free of verbatim chat text.

A failed check sends the task back to the build once with the reason, then fails it.

**6. Measure** (worker, root, inside the replay window, one task at a time).
1. Build an image `munin-retrieval:fix-<task>` from the branch, never `:latest` (peers rebuild that tag). Run the retrieval test suite inside it.
2. Start instance `fix` with `deploy.sh instance up fix --image munin-retrieval:fix-<task> --vllm-of prod`. The `--image` option is new; today instances differ from production only by `MUNIN_*` flags. The instance shares production's vLLM, mounts the branch's `config/skills`, and keeps the 2-in-flight replay limit.
3. Eval set, 3 replicates per arm, egress off:
   - the task's own cases (should flip);
   - up to 15 store cases of the same category (side effects in the area it touched);
   - a fixed sentinel set of 10 cases across categories (side effects elsewhere).
4. Judge the rubric cases (Opus 5.5 judge, counted in the task's budget) and `compare` production against the instance.
5. Tear the instance down. Keep the image until gate 2.

**7. Gate 2: the result.** The Review tab shows, per task:
- the diff summary (files, lines) and the test result;
- per case, before and after, for example "uf-r2026W50_1: 0 of 3 -> 3 of 3";
- the run-level verdict per set: improved, within noise, or worse; worse on the sentinel or side-effect set is flagged;
- the total cost.

Buttons: Ready to merge, Revise (comment, back to build), Drop. "Ready to merge" only records the decision and shows the commands: `git fetch /opt/munin/fix/repo review/<task>`, merge, deploy. The operator does those. After the deploy, they mark the task merged with the commit, which links the next weeks' findings of that kind to it.

**8. Limits.**
- $5 per task, everything included (planning, build, measuring judge); $20 per week across tasks (Q14). Spend is recorded per step.
- One task at a time. Builds and measuring only in the replay window (19:00-01:30, weekends). Planning can run at any time, since it does not touch the stack.
- Scope v1 (Q16): changes under `backend/retrieval/` and `backend/config/skills/`, which is what a replay measures. A finding whose cause is in the webui or on the VPS gets a plan only, marked "not measurable by replay".

**9. Sub-phases.**
- **4a: plans only.** Trigger, `munin-fix` user and clone, planning run, gate 1 in the tab. Cheap, and it tests whether the diagnoses are any good.
- **4b: build.** Build run, diff checks, branch.
- **4c: measure.** `deploy.sh instance up --image`, the A/B, gate 2.

Gate to phase 5: three tasks reviewed end to end, at least one of them with an "improved" verdict that holds after deploy.

**10. Tests.**
- Worker state machine: fake agent runs, budget stop, revise loop, case-first wait.
- Diff checks: scope, dependencies, user-text overlap.
- `deploy.sh instance up --image` in dry-run mode.
- Routes for gates 1 and 2 (admin-only, valid transitions).
- Review tab: plan view, gate buttons, before and after table.

## 11. Open questions (defaults in bold)

- **Q1.** Report day and time: accepted as Sunday 19:00; built as **Monday 00:15**. A Sunday run reviews the last complete week, which is the week before, so the report would lag a week. Monday 00:15 covers the week just ended, is there Monday morning, and leaves phase 2 time before vLLM's 02:00 stop with no users online.
- **Q2.** Second-judge model: **Opus 5.5**, the same as the userfail judge, so verdicts are comparable. Sonnet 5.5 is cheaper; Q2 can be revisited after the phase 2 calibration.
- **Q3.** What goes to Claude: **low confidence, high severity, Qwen4 "not a failure" with a mechanical signal, plus a 10% sample** (section 4). The alternative is everything, which is simpler and about 3x the calls.
- **Q4.** Email decision links: **phase 3 ships dashboard-only decisions and email summaries; one-time decision links come later if the operator wants them.**
- **Q5.** Fix-task budget: **$5 of API spend per task** (operator, 2026-12-14), and the agent stops and reports when it is reached. The fix agent runs on the review API key, not the operator's own login.
- **Q6.** A promoted case whose conversation the user deletes later: **keep the case, since it is already a pseudonymised test fixture.** The alternative is to drop it too.
- **Q7.** Admin chats in the review: **included as a separate stratum.** Operator caveat (2026-12-14): admin accounts run tests, so their data is messy and of unknown quality. The admin section is labelled as test traffic, stays out of the headline numbers and the week-over-week regression alerts, and admin packets are written only for hard signals (error markers, audit hits, Report filings), not for regex complaint candidates.
- **Q8.** Status matching (10d item 7): **by category, with the matched decision shown, so the operator can see why.** The alternative is to have the judge compare each new finding with the earlier decided ones, which is finer but costs a model call per finding.
- **Q9.** Where a drafted case goes: **into `staging/review/`, and into `cases/` only after a clean baseline replay.** The alternative is straight into `cases/`.
- **Q10.** When baseline replays run: **19:00 to 01:30 and at weekends** (section 8). Three single-case replays are small, so "immediately" is also defensible.
- **Q11.** Changing a decision after its case exists: **the case is moved to `staging/review/retired/`, never deleted.** The alternative is to keep the case and only record the new decision.
- **Q12.** Fix agent runtime: **headless Claude Code as the unprivileged user `munin-fix`**, sandboxed to its worktree. The alternative is our own tool loop on the Messages API, which is more code to own for the same result.
- **Q13.** Where the "after" runs: **a second stack instance with the branch's image, in the same window as the production arm.** The alternative is to measure only after the operator deploys, which is simpler but puts unmeasured code in production first.
- **Q14.** Budget: **$5 per task, everything included, and $20 per week across tasks.** The weekly cap is new; Q5 set only the per-task limit.
- **Q15.** A Fix decision without a case: **the worker drafts the case first and the task waits for it.** The alternative is to require a Test case decision before Fix is allowed.
- **Q16.** Scope v1: **`backend/retrieval/` and `backend/config/skills/` only.** Webui and VPS findings get a plan, not a build.
- **Q17.** What a fix branch starts from: **`origin/main` (pushed)**, so a branch never depends on unpushed work. The alternative is the local `main` checkout.
- **Q18.** How the operator gets a branch: **`git fetch` from the fix clone on hugin; nothing goes to GitHub.** The alternative is to push the branch and open a draft PR.
