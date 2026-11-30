# Routing scorecard — plan15-chat-eval-fast

- **Routing regression scorecard (per-turn router).**
- model: `sage-a1.5`  git: `838f3d6`  reps: 8  seed: 42
- tier: `planning`
- persona policy: chat (A0 decision A; not expected.profile)
- timestamp: 2026-11-30T14:06:12.457783+00:00

**Mean pass rate: 0.588** (95% CI 0.321–0.854) over 10 items; mean flip-rate 0.129

### By category (phrasing-robustness — paraphrase mean + spread)

| category | n | mean | min | stdev |
|---|---|---|---|---|
| planning | 10 | 0.588 | 0.000 | 0.430 |

| item | category | pass | flip | top failure |
|---|---|---|---|---|
| `noplan_define` | planning | 8/8 | 0.00 |  |
| `noplan_doi_title` | planning | 8/8 | 0.00 |  |
| `noplan_percent` | planning | 8/8 | 0.00 |  |
| `noplan_weather` | planning | 8/8 | 0.00 |  |
| `plan_cite_export` | planning | 0/8 | 0.00 | first tool 'paper_lookup', expected 'set_plan' |
| `plan_deer_review` | planning | 0/8 | 0.00 | first tool 'search', expected 'set_plan' |
| `plan_helium_price` | planning | 0/8 | 0.00 | first tool 'search', expected 'set_plan' |
| `plan_larmor_plot` | planning | 3/8 | 0.43 | first tool 'run_python', expected 'set_plan' |
| `plan_oscillator_plot` | planning | 7/8 | 0.14 | first tool 'run_python', expected 'set_plan' |
| `plan_poster_latex` | planning | 5/8 | 0.71 | first tool 'search', expected 'set_plan' |
