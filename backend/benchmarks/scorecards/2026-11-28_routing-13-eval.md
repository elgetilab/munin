# Routing scorecard — routing-13-eval

- **Routing regression scorecard (per-turn router).**
- model: `sage-a1.5`  git: `429f30d`  reps: 8  seed: 42
- tier: `anchor`
- persona policy: chat (A0 decision A; not expected.profile)
- timestamp: 2026-11-28T02:09:54.542294+00:00

**Mean pass rate: 0.750** (95% CI 0.592–0.908) over 17 items; mean flip-rate 0.219

### By category (phrasing-robustness — paraphrase mean + spread)

| category | n | mean | min | stdev |
|---|---|---|---|---|
| abstain | 1 | 1.000 | 1.000 | 0.000 |
| artifact | 1 | 1.000 | 1.000 | 0.000 |
| citation_export | 1 | 0.000 | 0.000 | 0.000 |
| citation_graph | 1 | 1.000 | 1.000 | 0.000 |
| clarify | 1 | 0.625 | 0.625 | 0.000 |
| compute | 2 | 0.938 | 0.875 | 0.062 |
| corpus_qa | 1 | 0.000 | 0.000 | 0.000 |
| deep_research | 1 | 1.000 | 1.000 | 0.000 |
| direct_ref | 3 | 0.792 | 0.500 | 0.212 |
| memory | 1 | 0.375 | 0.375 | 0.000 |
| multi_turn | 1 | 1.000 | 1.000 | 0.000 |
| no_tool | 1 | 0.750 | 0.750 | 0.000 |
| robustness | 1 | 1.000 | 1.000 | 0.000 |
| simple_lookup | 1 | 0.750 | 0.750 | 0.000 |

| item | category | pass | flip | top failure |
|---|---|---|---|---|
| `citing_papers` | citation_graph | 8/8 | 0.00 |  |
| `compare_known_dois` | direct_ref | 4/8 | 0.71 | required 'source': calls=0 (want 1-99), preds_ok=False |
| `corpus_absent_abstain` | abstain | 8/8 | 0.00 |  |
| `define_nmr` | no_tool | 6/8 | 0.43 | expected zero tool calls, got ['search'] |
| `export_bibtex` | citation_export | 0/8 | 0.00 | required 'export_citations': calls=0 (want 1-99), preds_ok=False |
| `group_corpus_qa` | corpus_qa | 0/8 | 0.00 | first tool 'search', expected 'paper_search' |
| `html_poster_artifact` | artifact | 8/8 | 0.00 |  |
| `known_doi_read` | direct_ref | 8/8 | 0.00 |  |
| `known_url_fetch` | direct_ref | 7/8 | 0.29 | forbidden tools fired: ['web_search'] |
| `percent_calc` | compute | 7/8 | 0.29 | first tool '<none>', expected 'calculate' |
| `remember_research_area` | memory | 3/8 | 0.71 | forbidden tools fired: ['ask_clarification'] |
| `reroute_research_to_compute` | multi_turn | 8/8 | 0.00 |  |
| `sota_phip` | deep_research | 8/8 | 0.00 |  |
| `unit_convert_physical` | compute | 8/8 | 0.00 |  |
| `weather_no_location` | clarify | 5/8 | 0.86 | first tool 'recall', expected 'ask_clarification' |
| `weather_paraphrase` | robustness | 8/8 | 0.00 |  |
| `weather_with_location` | simple_lookup | 6/8 | 0.43 |  |

### Diagnostics (non-gating — completed-in-turn vs the permissive gate)

| item | diagnostic | rate |
|---|---|---|
| `citing_papers` | completed_in_turn:get_citations | 1.00 |
| `citing_papers` | profile_match | 1.00 |
| `compare_known_dois` | profile_match | 1.00 |
| `corpus_absent_abstain` | profile_match | 1.00 |
| `define_nmr` | profile_match | 0.00 |
| `export_bibtex` | completed_in_turn:export_citations | 0.00 |
| `group_corpus_qa` | calls_within_6 | 0.12 |
| `group_corpus_qa` | profile_match | 1.00 |
| `html_poster_artifact` | profile_match | 0.00 |
| `known_doi_read` | profile_match | 1.00 |
| `reroute_research_to_compute` | completed_in_turn:run_python | 1.00 |
| `reroute_research_to_compute` | profile_match | 0.00 |
| `sota_phip` | calls_within_8 | 0.00 |
| `sota_phip` | profile_match | 1.00 |
| `weather_no_location` | profile_match | 1.00 |
| `weather_with_location` | profile_match | 1.00 |

### Skipped at A0

- `web_search_degraded` — needs inject_tool_result (deferred to A2)
