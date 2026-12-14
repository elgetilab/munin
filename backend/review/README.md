# munin_review: the weekly chat review

Plan and rationale: `docs/agent-track/REVIEW-LOOP-PLAN.md`.

Phase 1 (this code) counts, it does not judge. Every Monday at 00:15
Europe/Berlin it reviews the ISO week that just ended:

- `metrics.json`: real users and admin (test traffic) apart, against last
  week and the 2026-12 baseline;
- `report.md`: regressions, tools, conversations to look at (pseudonyms and
  conversation prefixes only, no user text);
- `packets/<conv>.json`: the conversations with signals, in the userfail
  staging packet format, verbatim (the week directory is 0700);
- an e-mail summary (`REVIEW_MAIL_TO` plus `SMTP_*` or `REVIEW_SMTP_*` in
  cluster.env) and, on a regression, `MUNIN_ALERT_WEBHOOK`.

Browser chats only. Standard library only, runs on the host:

```
sudo ./deploy.sh review                                   # install + enable the timer
sudo systemctl start munin-review.service                 # run now
cd /opt/munin/services/review && sudo python3 -m munin_review --week 2026-W50 --no-mail
pytest backend/review/tests -q
```
