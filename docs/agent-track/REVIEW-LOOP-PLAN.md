# Automated chat review: a feedback loop for the harness

Status: PHASES 1, 1b, 2, 3 LIVE (phase 3 and the Review tab groups deployed 2026-12-15). Phase 4 planned and revised 2026-12-15 (section 10e: notes, measure tool, local fix branches; tests advise, never block); 4a in progress. Q1-Q4, Q6, Q8-Q11 defaults accepted, Q5 changed to $5, Q7 with a data-quality caveat.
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

## 10e. Phase 4: fix notes, fix branches, and measuring (plan, 2026-12-15, revised)

Operator decisions 2026-12-15:
- Claude investigates every Fix decision.
- A fix branch may be built automatically, but only on the cluster, kept local, never pushed.
- Merging and deploying stay with the operator.
- The test results advise and never block.
- The measuring step is a standalone tool for the operator's own feature branches, not only for review fixes.

### The four steps

**Step 1: the fix note (automatic).**
- **Fix includes a test case** (operator, 2026-12-15). A Fix decision also drafts or keeps the failure's test case, so every fix has a case to measure against later. Known and Wrong retire a case; deciding Test case or Fix again restores it.
- **Trigger.** A Fix decision, on one finding or on a group (one note per group, from its worst finding).
- **What Claude does.** The decision worker gives Claude the finding, the pseudonymised packet, the review cases already linked to that kind, and read-only access to a snapshot of the deployed source. Claude writes a note:
  - the cause, with file and line;
  - the proposed change;
  - the tests to add;
  - which cases should then pass;
  - the risk to other behaviour;
  - whether a replay can measure it;
  - its confidence.
- **Where it shows.** The note appears in the Review tab under the finding. Nothing is changed or deployed.
- **The source snapshot.** `deploy.sh review` copies the deployed tree's source (backend services and scripts, the webui source, the shared docs, the CLAUDE.md files) to `/opt/munin/services/review/src`, with the commit it came from. The note names that commit.
- **Claude's tools.** `list_dir`, `read_file` (line ranges) and `grep`, confined to the snapshot. No shell and no writes. It finishes by calling `submit_note`. This runs in the existing worker; a read-only loop needs no Claude Code install and no new user.
- **Budget.** $1.50 per note, stopped mid-way if reached, plus the weekly cap.

**Step 2: the fix branch (automatic, local).**
- **Who and where.**
  - Headless Claude Code (`claude -p --bare`, `--max-budget-usd`), run as an unprivileged user `munin-fix`: no sudo, no docker, no data access.
  - A clone at `/opt/munin/fix/repo` that starts from the deployed commit.
  - One worktree per task, on branch `review/<task>`.
- **What it does.** It implements the note: the change plus unit tests, run in a prepared test venv, committed with the operator's commit rules. It never pushes.
- **Checks afterwards.** The worker checks the diff:
  - only allowed paths are touched;
  - no new dependencies;
  - no run of 8 or more words copied from the packet.
- **Hands-off areas.** `backend/review/hands-off.txt` lists paths under redesign, kept by the operator. A note whose change lands there gets no branch.
- **Staleness.** A branch is marked stale when `main` has changed the same files since it was cut. A stale branch is redone or dropped, never merged over newer work.

**Step 3: measuring (a tool for every branch).**
- **The command.** `sudo bash backend/deploy.sh measure <branch or commit> [--cases <ids|category|all>]`. It answers "what does this change do to the known user failures?" for any branch: a review fix or the operator's own feature work.
  1. Build `munin-retrieval:measure-<short sha>` from the branch, never `:latest`, and run the retrieval tests inside it.
  2. Start a test copy, the existing `deploy.sh instance` with a new `--image` option. It shares production's vLLM and mounts the branch's `config/skills`.
  3. Replay the chosen cases on production and on the copy in the same window, 3 replicates each, egress off. Judge the rubric cases, then `munin_bench userfail compare` at run level against the noise reference.
  4. Remove the copy.
- **The result.** Per case before and after, the run-level verdict per set (better, within noise, worse), and the cost. It goes to the terminal and to the Review tab's new "Measurements" list.
- **Default case sets.** For a review fix: its own cases, up to 15 of the same kind, and a fixed sentinel set of 10. For a feature branch: the operator picks; `all` is the full store (111+ cases, a long evening run).
- **Automatic use.** Fix branches from step 2 are measured in the replay window (19:00-01:30, weekends), one at a time.

**Step 4: the operator decides.**
- **What the tab shows.** The note, the branch, the diff summary and the measurement.
- **Buttons.** Ready to merge, Revise (with a comment) or Drop.
- **Merging.** "Ready to merge" records the decision and shows the commands: `git fetch /opt/munin/fix/repo review/<task>`, merge, deploy. The operator runs them.
- **Field check.** The weekly review then shows whether that kind of failure drops.

### Keeping the tests out of the way of new features

1. **Advice, not a gate.** No result rejects, reverts or blocks anything. The case set is not a CI gate; feature work never has to pass it to merge.
2. **Outcomes, not methods.** A case checks what the user needed ("admits the edit failed", "the cited paper exists"), not how the harness got there. The drafter is told this, and drafted cases are checked mechanically: no tool names or step order in the pass criteria unless the failure was about that tool.
3. **Retiring outdated cases is normal.** When a feature makes cases fail, the measurement lists them as pass to fail, and the operator decides per case: the feature has a bug, or the case is outdated. An outdated case is retired with one click (moved aside, never deleted), so the set follows the product.
4. **Noise is labelled.** Only run-level changes beyond the noise reference are flagged. Smaller swings read "within noise".
5. **Fix branches stay small and fresh.** The hands-off list and the stale check above apply.

### Limits

- **Spend.** $1.50 per note; $5 per fix task including the branch and its measuring; $20 per week across all of it, notes included. Spend is recorded on every step.
- **Concurrency.** One branch build or measurement at a time, and only in the replay window. Notes may run at any time, at most 2 per worker pass.

### Build order

- **4a: fix notes.** The source snapshot in `deploy.sh review`, the read-only note loop in the worker, the note in the Review tab.
- **4b: measuring.** `deploy.sh measure` and `instance --image`. Useful on its own for feature branches, before any automatic fix exists.
- **4c: fix branches.** The `munin-fix` user and clone, Claude Code, diff checks, the hands-off list, staleness, gate buttons.

Gate to phase 5: three fix tasks reviewed end to end, at least one "better" verdict that holds after deploy, and `measure` used on at least one feature branch.

### Tests

- **4a:** fake Claude tool loop (tools confined to the snapshot, path escape refused), the budget stop, a missing note, re-decision redoes the note, and the tab's note view.
- **4b:** `measure` dry run, `instance --image` compose render, the result parsing.
- **4c:** the diff checks (scope, dependencies, user-text overlap), the stale check, hands-off.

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
- **Q12.** Note runtime (4a): **a read-only tool loop inside the review worker** (no shell, no writes, confined to the source snapshot). Branch runtime (4c): **headless Claude Code as `munin-fix`**.
- **Q13.** Where the "after" runs: **a test copy with the branch's image, in the same window as the production arm** (operator: fine on the cluster).
- **Q14.** Budget: **$1.50 per note, $5 per fix task, $20 per week overall.**
- **Q15.** Cases for a fix: **step 3 uses the cases that exist; a Fix decision does not draft one by itself.** The note says when no case covers the failure, and the operator can add a Test case decision.
- **Q16.** Branch scope (4c): **`backend/retrieval/` and `backend/config/skills/`**, minus the hands-off list. Notes may point anywhere.
- **Q17.** What notes and branches start from: **the deployed commit** (the source snapshot), so a diagnosis reads the code that produced the failure.
- **Q18.** Branch delivery: **local only, `git fetch` from the fix clone; nothing goes to GitHub** (operator, 2026-12-15).
