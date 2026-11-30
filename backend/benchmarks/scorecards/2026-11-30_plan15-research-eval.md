# Routing scorecard — plan15-research-eval

- **Routing regression scorecard (per-turn router).**
- model: `sage-a1.5`  git: `05f8e79`  reps: 8  seed: 42
- tier: `planning`
- persona policy: research (test-config persona override)
- timestamp: 2026-11-30T14:50:32.496640+00:00

**Mean pass rate: 0.537** (95% CI 0.267–0.808) over 10 items; mean flip-rate 0.143

### By category (phrasing-robustness — paraphrase mean + spread)

| category | n | mean | min | stdev |
|---|---|---|---|---|
| planning | 10 | 0.537 | 0.000 | 0.437 |

| item | category | pass | flip | top failure |
|---|---|---|---|---|
| `noplan_define` | planning | 8/8 | 0.00 |  |
| `noplan_doi_title` | planning | 8/8 | 0.00 |  |
| `noplan_percent` | planning | 8/8 | 0.00 |  |
| `noplan_weather` | planning | 8/8 | 0.00 |  |
| `plan_cite_export` | planning | 0/8 | 0.00 | first tool 'paper_lookup', expected 'set_plan' |
| `plan_deer_review` | planning | 0/8 | 0.00 | first tool 'search', expected 'set_plan' |
| `plan_helium_price` | planning | 0/8 | 0.00 | first tool 'search', expected 'set_plan' |
| `plan_larmor_plot` | planning | 5/8 | 0.57 | first tool 'compute', expected 'set_plan' |
| `plan_oscillator_plot` | planning | 1/8 | 0.29 | first tool 'create_artifact', expected 'set_plan' |
| `plan_poster_latex` | planning | 5/8 | 0.57 | first tool 'plan', expected 'set_plan' |
