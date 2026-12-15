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
  attachments from `user_docs`, validates the case (one retry with the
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
