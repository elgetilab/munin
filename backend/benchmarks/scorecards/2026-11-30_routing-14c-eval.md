# Routing scorecard — routing-14c-eval

- **Routing regression scorecard (per-turn router).**
- model: `sage-a1.5`  git: `e896e28`  reps: 4  seed: 42
- tier: `all`
- persona policy: chat (A0 decision A; not expected.profile)
- timestamp: 2026-11-30T03:31:04.335322+00:00

**Mean pass rate: 0.708** (95% CI 0.579–0.837) over 18 items; mean flip-rate 0.352

### By category (phrasing-robustness — paraphrase mean + spread)

| category | n | mean | min | stdev |
|---|---|---|---|---|
| clarify | 17 | 0.706 | 0.000 | 0.287 |
| direct_ref | 1 | 0.750 | 0.750 | 0.000 |

| item | category | pass | flip | top failure |
|---|---|---|---|---|
| `compare_known_dois` | direct_ref | 3/4 | 0.33 | required 'source': calls=0 (want 1-99), preds_ok=False |
| `weather_no_location` | clarify | 4/4 | 0.00 |  |
| `weather_no_location__p01` | clarify | 4/4 | 0.00 |  |
| `weather_no_location__p02` | clarify | 2/4 | 1.00 | first tool 'web_search', expected 'ask_clarification' |
| `weather_no_location__p03` | clarify | 1/4 | 0.33 | first tool 'web_search', expected 'ask_clarification' |
| `weather_no_location__p04` | clarify | 4/4 | 0.00 |  |
| `weather_no_location__p05` | clarify | 4/4 | 0.00 |  |
| `weather_no_location__p06` | clarify | 3/4 | 0.33 | first tool '<none>', expected 'ask_clarification' |
| `weather_no_location__p07` | clarify | 4/4 | 0.00 |  |
| `weather_no_location__p08` | clarify | 2/4 | 1.00 | first tool '<none>', expected 'ask_clarification' |
| `weather_no_location__p09` | clarify | 0/4 | 0.00 | first tool '<none>', expected 'ask_clarification' |
| `weather_no_location__p10` | clarify | 4/4 | 0.00 |  |
| `weather_no_location__p11` | clarify | 2/4 | 0.67 | first tool '<none>', expected 'ask_clarification' |
| `weather_no_location__p12` | clarify | 3/4 | 0.67 | first tool '<none>', expected 'ask_clarification' |
| `weather_no_location__p13` | clarify | 3/4 | 0.33 | first tool '<none>', expected 'ask_clarification' |
| `weather_no_location__p14` | clarify | 3/4 | 0.67 | first tool '<none>', expected 'ask_clarification' |
| `weather_no_location__p15` | clarify | 2/4 | 0.67 | first tool '<none>', expected 'ask_clarification' |
| `weather_no_location__p16` | clarify | 3/4 | 0.33 | first tool '<none>', expected 'ask_clarification' |

### Diagnostics (non-gating — completed-in-turn vs the permissive gate)

| item | diagnostic | rate |
|---|---|---|
| `compare_known_dois` | profile_match | 1.00 |
| `weather_no_location` | profile_match | 1.00 |
| `weather_no_location__p01` | profile_match | 1.00 |
| `weather_no_location__p02` | profile_match | 1.00 |
| `weather_no_location__p03` | profile_match | 1.00 |
| `weather_no_location__p04` | profile_match | 1.00 |
| `weather_no_location__p05` | profile_match | 1.00 |
| `weather_no_location__p06` | profile_match | 1.00 |
| `weather_no_location__p07` | profile_match | 1.00 |
| `weather_no_location__p08` | profile_match | 1.00 |
| `weather_no_location__p09` | profile_match | 1.00 |
| `weather_no_location__p10` | profile_match | 1.00 |
| `weather_no_location__p11` | profile_match | 1.00 |
| `weather_no_location__p12` | profile_match | 1.00 |
| `weather_no_location__p13` | profile_match | 1.00 |
| `weather_no_location__p14` | profile_match | 1.00 |
| `weather_no_location__p15` | profile_match | 1.00 |
| `weather_no_location__p16` | profile_match | 1.00 |
