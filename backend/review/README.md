# munin_review: the weekly chat review

Plan and rationale: `docs/agent-track/REVIEW-LOOP-PLAN.md`.

Every Monday at 00:15 Europe/Berlin it reviews the ISO week that just
ended. Stage 1 counts; stage 2 (phase 2) has Qwen4 judge every flagged
real-user conversation and Claude judge again where needed:

- `metrics.json`: real users and admin (test traffic) apart, against last
  week and the 2026-12 baseline;
- `report.md`: regressions, tools, conversations to look at (pseudonyms and
  conversation prefixes only, no user text);
- `packets/<conv>.json`: the conversations with signals, in the userfail
  staging packet format, verbatim (the week directory is 0700);
- an e-mail summary (`REVIEW_MAIL_TO` plus `SMTP_*` or `REVIEW_SMTP_*` in
  cluster.env) and, on a regression, `MUNIN_ALERT_WEBHOOK`.

Browser chats only. Runs on the host, in its own venv (the anthropic SDK
and httpx; stage 1 alone is standard library):

```
sudo ./deploy.sh review                                   # install + enable both timers
sudo systemctl start munin-review.service                 # run now
cd /opt/munin/services/review && sudo venv/bin/python -m munin_review --week 2026-W50 --no-mail
pytest backend/review/tests -q
```

## Decisions and the decision worker (phase 3)

The admin Review tab takes a decision per judged failure: test case, fix,
known / won't fix (with a reason), wrong finding. Retrieval appends them to
`<week>/decisions.jsonl`; the last one per finding wins.

`munin_review act` (timer `munin-review-act`, every 15 minutes) acts on them:

- **test case**: Claude drafts a userfail case from the packet and the
  finding (the store's `staging/CURATE.md` brief), the worker copies needed
  attachments from `user_docs` (only those the service, asked as the chat's
  owner, lists without the withheld mark; otherwise the case waits as
  `needs_attachment`), validates the case (one retry with the
  error), and stages it in `<store>/staging/review/`. Inside the replay
  window (19:00 to 01:30, weekends all day) it replays the case three times
  with egress off and judges rubric cases; a clean replay moves the case into
  `<store>/cases/`.
- a decision changed away from test case retires the case into
  `staging/review/retired/` (never deleted).
- The packets keep only the head and tail of a long message. For drafting, the
  worker reads shortened user turns back in full from `chats.db` (read-only).
  A case rejected on a shortened packet before this existed gets one retry.
- **fix** is a test case (as above) plus a fix note (`fixnote.py`, plan 10e step 1; notes go to `<week>/notes.jsonl`). Claude reads the
  finding, the packet, the linked cases and the deployed source snapshot
  (`/opt/munin/services/review/src`, copied by `deploy.sh review` with its
  `COMMIT`), through read-only `list_dir` / `read_file` / `grep`. It writes
  the cause with file and line, the proposed change, tests, the cases that
  should then pass, the risk, and whether a replay can measure it. Nothing
  is changed. $1.50 per note, at most 2 notes per pass. A group gets one note.
  Deciding Fix again redoes it. `hands-off.txt` lists the paths under
  redesign, which notes flag.
- Worker spend (drafts, notes, judging) is capped at $20 over 7 days
  (`--weekly-budget`). Over the cap, drafts and notes wait.

Each step goes to `<week>/actions.jsonl`, which the tab shows. Statuses in
later weeks come from these decisions: KNOWN after known / won't fix,
RECURRING after a test case or fix, by category.

```
cd /opt/munin/services/review && sudo venv/bin/python -m munin_review act --now-window   # a pass now
journalctl -u munin-review-act -n 50
sudo venv/bin/python -m munin_review calibrate --from 2026-W51 --to 2027-W04 --decisions
```

## Measuring a branch (plan 10e, step 3)

```
sudo bash backend/deploy.sh measure <branch or commit> --cases <ids|categories|review|all> [--runs 3] [--tests]
```

- **Arms.** Builds the ref's `backend/retrieval` into `munin-retrieval:measure-<sha>` and starts it as `munin-retrieval-measure` on `127.0.0.1:8083`. The copy has the ref's `config/skills` and production's environment, and shares production's vLLM.
- **Replays.** Each case runs on production (before) and the copy (after) at the same moment, `--runs` times, egress off. Rubric cases are judged.
- **Verdict.** Per case: before and after passes. Overall: better, within noise or worse, from an exact permutation test within cases.
- **Results.** Printed, and saved to `/opt/munin/data/reviews/measure/`. The copy is removed afterwards; the image is kept unless `--drop-image` is given.
- **Advisory.** Nothing is merged, deployed or blocked by a result. Works for any branch, including feature work: "what does this do to the known user failures?"
- **Timing.** Not between 01:30 and 06:00 (vLLM is stopped). Evenings are kindest to users.

## Fixing a test case

- `munin_review relabel <case>=<kind> ... --why "..."`: the case fails on something other than its kind says.
- `munin_review revise <case> [--json file] [--drop-check <type>] --why "..."`: replace its rubric, reference facts or checks. Use it when a case tests a method ("must call view_attachment") instead of an outcome. The case parser must accept the result; the old values stay in the case under `revisions`.

Run both from `/opt/munin/services/review` with `sudo venv/bin/python -m munin_review ...`. A revised case in `cases/` needs a new baseline.

The judge sees the images a case's user attached (scaled to 1568 px; decided 2026-12-15), so a rubric can say what a correct answer about a photo contains.

The judge also sees, per turn, each tool call's outcome (ok, error, timed out), the end of each code run's error or output and the files created (2026-12-20). Claims about what happened in the run (tested, ran, created) are graded against these, so a case's reference facts may describe the original chat without failing a replay that really ran.

