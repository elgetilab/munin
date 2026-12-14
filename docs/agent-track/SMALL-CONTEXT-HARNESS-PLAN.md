# SMALL-CONTEXT-HARNESS: a harness that works on the small model (plan)

Status: PROCEED 2026-11-27 (defaults Q1-Q8). Phase 0 built, not deployed; see "Phase 0: what was built".

## Goal

Munin is meant to run at every research group, on the model a group can
host: today Sage-A1.5 with a 64k window. Anything the harness can get away
with on that model, it should. A bigger model (Basalt, Qwen3.8 Flash) is
optional. When one is deployed, an "escalate" path may pass a job to it, but
nothing may require it.

This plan uses a measurement of real use (below) to decide what to build. It
has four phases. Each phase can ship and be measured alone.

## What the measurement says (2026-11-27)

Source: every real-user turn in `chats.db` (743 conversations, 45 users,
2927 assistant turns; eval and test identities excluded, the developer
account reported separately). For each turn, the prompt was rebuilt with
`chat_context.prompt_composition` and the real Qwen tokenizer. Raw numbers
and scripts are in the session scratchpad (`ctx/`). The caveats are at the end
of this section.

**Where the window goes before the user types:**

| | chat | code | research |
|---|---|---|---|
| Persona text | 4.3k | 4.8k | 5.3k |
| Capabilities block | 1.4k | 1.4k | 1.4k |
| Tool schema (real list) | 6.5k | 8.5k | 7.4k |
| Fixed floor | 12.2k | 14.8k | 14.2k |
| Generation reserve + turn headroom | 28.4k | 28.4k | 28.4k |
| Left for history + question at turn start | 30.7k | 28.6k | 29.8k |

About 45% of the window is spoken for before anything happens.

**How often turns run out** (non-developer turns, n = 2213):

| Statistic | Value |
|---|---|
| Median peak prompt | 20.7k |
| p90 | 36.0k |
| p99 | 64.8k |
| Turns over 45k | 5.6% (123) |
| Turns over 45k, since 2026-10-28 | 7.4% |
| Turns that reach "context full" after elision | 7 |
| Turns that hit the 30-call cap | 30 |

The elision code mostly contains overflow. What it costs is content:
earlier tool results the model then no longer sees.

**What pushes a turn past 45k** (125 turns). For each consumer: how often it
is the largest bucket, and how often removing it alone gets the turn under
45k.

| # | Consumer | Largest | Enough alone | Notes |
|---|---|---|---|---|
| 1 | Tool results inside the turn | 67 | 95 | Median 16 calls in these turns. Mostly search_user_docs, web_search, search, semantic_scholar_search, compile_latex, tool_search |
| 2 | Bulk tool-call arguments | 42 | 69 | Code and documents the model writes into the call: run_python, create/update_artifact, compile_latex |
| 3 | Fixed overhead (12-15k) | 4 | 84 | The floor every heavy turn starts from |
| 4 | Pasted documents | 11 | 20 | Up to 441k tokens; the 15k inline cap only applies since 2026-11-21 |
| 5 | History and ambient blocks | 1 | 21 | Capped near 12k by compaction |

**Failures:**
- Failure turns are 2 to 3.5 times more likely than average turns to be over
  45k, to have had old results elided, or to hit the call cap.
- 29 of 561 failure findings have a strong context signal, and 4 of the 111
  user-failure cases.
- Most `context_lost` findings are not about the window. 9 of 23 happen on
  turn 1 or 2. 4 come from the compaction bug below. 2 reported chats lose
  history on a persona switch.

**Two bugs found on the way:**
- **B1, premature compaction.** `assemble_context` and `_maybe_precompact`
  count history with `_message_tokens` on the stored rows. That count
  includes the persisted tool-call arguments (code, artifact bodies), but only
  role/content is sent. At compacted turns the count was a median 92k against
  48k actually sent. History was summarised in 208 turns (40 conversations)
  where it would have fitted, and this caused 4 of the 7 compacted
  `context_lost` findings.
- **B2, the code schema is under-reserved.** The code tool schema is 8.5k,
  but `VLLM_DEFAULT_SCHEMA_TOKENS` is 7300, so the background precompact
  under-reserves code turns by about 1.2k.

**Caveats on the rebuild:**
- It uses today's persona text for all turns.
- Parallel tool batches and intermediate assistant text are not persisted.
- Older turns are scored against today's limits.

## Phase 0: bug fixes (small, ship first)

- **B1.** Count history as it is sent: role and content, plus the scripts
  block where it applies. The same count is used in `assemble_context`,
  `_maybe_precompact` and `drop_history_to_fit`. Hermetic test: a
  conversation whose stored tool arguments are large but whose sent history
  fits is not compacted.
- **B2.** Reserve the measured schema for the persona instead of the
  default: `tools_schema_tokens` on the persona's resident list, cached.
- **Persona switch keeps history.** The 2 reported chats (14ded1f1) lost
  history when the persona changed. Reproduce, then fix.
- **Measure.** Replay the rebuild on the fixed code: how many fewer
  compactions. The user-failure `context_lost` slice is the check, x3.

## Phase 0: what was built (2026-11-27)

- **B1.** `chat_context._sent_history_tokens` counts an earlier-turn message
  as `assemble_context` sends it: content with the attachment marker, answer
  tags stripped, images. The count is used in `assemble_context` (budget
  check and tail) and in `_maybe_precompact`. `drop_history_to_fit` already
  counted the sent copy.
- **B2.** `_maybe_precompact` takes the turn's measured `schema_tokens`, the
  same value `assemble_context` got, instead of the 7300 default.
- **Persona switch:** nothing to do. Both reports (14ded1f1) are from
  2026-06-09/10. The fix landed on 2026-06-10 (`94b8cf8`: per-message persona
  and the handoff note), and `test_persona_handoff.py` passes 9/9.
- **Tests:**
  - Two new tests in `tests/test_compaction.py`. Both fail on the old code
    and pass on the new.
  - Compaction 9/9; retrieval hermetic 123/123.
- **Replay** on the stored turns, with the decision counted as sent:

  | Turns | Compacted before | Compacted with the fix |
  |---|---|---|
  | Non-developer (2213) | 664 (30.0%), 66 conversations | 456 (20.6%), 43 conversations |
  | All real (2927) | 908 | 692 |

  The 208 removed turns are the premature compactions the measurement found.

## Phase 1.1 and 1.2: what was built (2026-11-27)

The plan's default for 1.1 (a 4096 tool-loop reserve) was dropped on data.
Sage-A1.5 thinks, and reasoning counts as output. On the eval vLLM (42,198
requests), 92.4% of generations are 2000 tokens or fewer, 97.7% are 5000 or
fewer and 99.6% are 10,000 or fewer. A 4096 reserve would cut 2 to 3% of steps
mid-thought, and nothing recovers a step cut that way.

Five policies were replayed over the stored real turns, with history counted
the Phase 0 way. Non-developer turns (2213):

| Policy | Reserve / headroom | Turn-start budget (chat) | Conversations compacted | Turns eliding old results | Calls with room < 8192 | Context full |
|---|---|---|---|---|---|---|
| P0 (before) | 16384 / 12000 | 30.7k | 43 | 94 | 0.11% | 7 |
| P1 | 8192 / 12000 | 38.9k | 22 | 108 | 0.11% | 7 |
| **P2 (taken)** | **16384 / 4000** | **38.7k** | **22** | **107** | **0.11%** | **7** |
| P3 | 8192 / 4000 | 46.9k | 17 | 121 | 0.26% | 7 |
| P4 | 16384 / 4000 chat, 12000 code and research | 38.7k | 37 | 98 | 0.11% | 7 |

- P1 and P2 are the same at turn start, because only the sum of reserve and
  headroom matters there.
- P2 keeps the 16384 output reserve consistent with the in-loop target,
  which still elides old results to leave 16384 of room for each call.
- The history kept at p90 grows from 12.0k to 15.7k.
- No call has less than 4096 of room under any policy, and context-full
  turns do not move.
- P3 gains 5 more conversations but doubles the low-room calls.
- The `VLLM_MAX_CONTEXT` cap never binds.

Change: the `VLLM_TURN_HEADROOM` default goes from 12000 to 4000, in
`chat_context.py` and `docker-compose.yml`. The env var still overrides it.
Tests: chat-context fit 39/39, compaction 9/9, compose check 27/27.

### Phase 0 + 1.2 A/B on the user-failure suite (2026-11-28)

Full 111 cases x 3, both arms at the same time: the deployed `eval`
instance (e5ff3a7, headroom 12000) against a test arm on 413de8e
(headroom 4000), production flags on both. Scorecards
`userfail/2026-11-27_full-{eval,ph1}-r{1,2,3}.json`.

| | eval | ph1 |
|---|---|---|
| Pass, mean of 3 | 22.0 / 111 | 22.0 / 111 |
| Mechanical | 9.33 / 24 | 9.33 / 24 |
| Rubric | 12.67 / 87 | 12.67 / 87 |
| Rubric criteria met | 177.3 / 349 | 175.0 / 349 (58 up, 73 down, sign p = 0.22) |
| Cases fixed / regressed | | 14 / 14 (McNemar p = 1.0) |
| Compaction log lines | 7 | 0 |
| context_full log lines | 30 | 30 |

No regression and no gain: these cases are mostly short chats, so they
seldom reach the compaction path the change acts on. The arm logs agree
with the replay: compaction gone, context_full unchanged. The change
ships on the replay evidence; this A/B is the safety check.

## Phase 1: a smaller fixed floor

Every heavy turn starts from 12-15k of fixed overhead plus a 28k reserve.
Each change below is measured alone.

1. **Generation reserve sized to the task.** 16,384 tokens are held back for
   output on every call. Most tool-loop steps write a tool call of a few
   hundred tokens; only the final answer needs room. Reserve less during the
   tool loop (default 4096, the existing `MIN_USEFUL_OUTPUT_TOKENS`). Keep the
   full reserve for the wrap-up and answer step, which the existing
   refit-on-400 ladder already handles.
2. **Turn headroom from the turn, not a constant.** 12,000 tokens are held
   for the turn's own tool results. Scale it with what the router predicts:
   less for a chat question, the current value for a code or research turn.
3. **Schema diet.** Measure each tool's schema tokens. Shorten descriptions
   that repeat the persona text, and move rarely used parameters behind
   `tool_search`. The schema is 6.5-8.5k now, so even 2k saved per turn is
   2k more history.
4. **Persona and capabilities diet.** The persona text (4.3-5.3k) and the
   capabilities block (1.4k) overlap. Move domain detail that applies only
   after a matching tool call (LAB DATA rules, citation rules) into the tool
   result or hint that needs it. This is the pattern labkit hints already
   use.

Target: the turn-start budget for history and question grows from about 29k
to 40k or more, with no loss on the regression suites.

## Phase 1.3: what was built (2026-11-28, 429f30d)

Measured on the stored chats first (2927 turns since 2026-08-28):

- `tool_search` returned 9.6 of its 10-match cap on average, each with the
  full schema, so a call cost a median 4.5k tokens raw (1.9k after the
  cutter, which cut 98% of them) and all ~10 tools joined every later step
  of the turn (median 6 steps). Of the matches the model went on to call,
  88% ranked in the top 5 and 74% in the top 3.
- The model already calls deferred tools by name without a schema (232
  calls, 3 unknown-tool errors), so a tool outside the cap is not lost.
- Resident tools almost never called: `recall` (chat, 10 calls in 1622
  turns), `sandbox_reset` (code, 0 in 290), `get_citations`,
  `get_references`, `export_citations` (research, 7 in 1015).

Built:

- `tool_search` returns at most 5 matches, each a card (name, first
  sentence, parameter names with `*` for required). The full schema joins
  the tools array on the next step. Replay of 122 stored queries: result
  4.5k -> 337 tokens median, unlocked schema per later step 4.6k -> 2.9k.
- The five tools above leave the resident lists (persona JSON). Schema per
  turn: chat 6461 -> 6278, code 8536 -> 8434, research 7375 -> 6800.
- `compute` stays resident (it is an agent; see "Future discussion").

Routing eval, anchor tier x 8, both arms at the same time (scorecards
`2026-11-28_routing-13-{eval,ts13}`): deployed eval 102/136 (0.750), test
arm 106/136 (0.779); 9 items up, 5 down, none significant. The largest drop,
`compare_known_dois` 4/8 -> 1/8, is a `source` argument check (`source` is
resident; p = 0.28). `known_doi_read` 8/8 -> 6/8: twice the model searched
for "Semantic Scholar by DOI" and called the forbidden
`semantic_scholar_search`. Watch these two in the next routing run.

Not done, needs its own measurement: `read_artifact` and `update_artifact`
are deferred but reached about 100 times each, mostly through `tool_search`;
making them resident costs 991 tokens per turn against a search round trip
in about 5% of turns.

## Phase 1.4 slice 1: what was built (2026-11-29/30)

Persona rules that repeat a tool's own description were shortened to
pointers in all three profiles: the LaTeX compile rule, the `run_python`
usage notes and package list, the `calculate` bullet. Net saving about 475
tokens per chat turn, 405 code, 540 research (heuristic count).

The clarification rule was cut too at first (e896e28) and had to be
restored verbatim:

| Run | eval | arm |
|---|---|---|
| Routing anchor x 8, first cut | 107/136 | 104/136; `weather_no_location` 7/8 -> 4/8, the model asked in prose |
| 17 clarify items x 4, firmer one-line pointer | 56/68 | 25/68 |
| 17 clarify items x 4, original rule restored | 48/68 | 47/68 |
| User-failure 111 x 3, first cut | 22.67 | 22.67 (criteria 179.0 vs 178.3, p = 0.79) |
| Routing anchor x 8, final personas (f044959) | 103/136 | 104/136; 5 items up, 4 down, none by more than 2 of 8 |

**Lesson for the rest of 1.4:** on Sage-A1.5 a rule in the persona is not
equivalent to the same rule in a tool description. The long clarification
rule is load-bearing even though `ask_clarification`'s description says the
same. Each further cut needs a targeted eval of the behaviour the text
guards, not only the broad suites, which did not see this.

`compare_known_dois` scored 1/8 on both test arms (Phase 1.3 and 1.4 first
cut) against 4-5/8 on `eval`, then 2/4 vs 3/4 in the last rerun. Both
instances share the production `chats.db` and differ only in name, port and
network alias; no cause found. Treat that item's arm results with care.

## Phase 1.4 slice 2: TASK PLANNING, rejected (2026-11-30)

The shared TASK PLANNING section was shortened from about 515 to 132 tokens
(the rule, the one-step exclusion and the approval stop kept, the worked
example dropped). A new `planning` routing tier guards it: 6 multi-step
requests that must open with `set_plan`, 4 one-step requests that must not
call it.

| Chat persona, x 8 | multi-step /48 | one-step /32 |
|---|---|---|
| Deployed text, full turns | 17 | 32 |
| Deployed text, fast runner, two repeats | 15, 10 | 32, 32 |
| Shortened text | 6 | 32 |
| Research persona: deployed vs shortened | 11 vs 6 | 32 vs 32 |

Pooled deployed 42/144 vs shortened 6/48, Fisher p = 0.02: rejected, the
section stays. Third load-bearing persona text in a row (clarification,
planning), so persona trimming stops here and Phase 2 starts. Real chats
since the Sage cutover call `set_plan` in only 5 of 61 multi-call turns
even with the full text; `requires_approval` has never been used.

**Noise.** Identical runs move single items from 7/8 to 1/8 and the
multi-step total from 17 to 10 of 48. An 8-rep difference on one item is
not evidence; compare totals, repeat runs, or use more reps.

**Runner.** `routing.run --early-stop --concurrency N` stops reading a
turn once its checks are settled and cancels it on the server (a plain
disconnect would leave it running as a background turn); the planning tier
took 5 minutes instead of about 55. Keep the sum of concurrency over
parallel runs within the vLLM's `--max-num-seqs` (4 on the eval vLLM).

## Phase 2.1: lean search envelopes, accepted (2026-11-30, 7b4a866)

Planned as top-k plus a `more(id)` store. The stored chats said otherwise:
the deepest search hit the model actually used was within the top 5 only
about half the time (web_search, search, search_user_docs), so dropping
hits would cost answers. Built instead (`tool_result.lean_result`):

- `web_search` and `search` keep every hit and full author lists; they drop
  engine bookkeeping, the `bibliographic` block (merged into the hit first),
  scores, the trace (a non-resolved outcome is kept), the executed queries
  and empty fields. Ledger `sid`s and evidence are untouched.
- Every tool message is compact JSON. `chat_context._SID_RE` now accepts
  both forms (it would have silently stopped keeping ids of elided results).
- The stored result (UI, ledger) is unchanged. `MUNIN_LEAN_RESULTS=off`
  turns it off.

Replay on stored calls: model-facing tokens 76% (web_search) and 80%
(search) of before, no hit lost.

| User-failure suite, 111 x 3 | Eval (deployed) | Lean (p21) |
|---|---|---|
| Pass, mean of 3 | 23.3 (28, 19, 23) | 23.0 (23, 27, 19) |
| Mechanical /24 | 9.67 | 9.33 |
| Rubric /87 | 13.67 | 13.67 |
| Criteria met /349 x 3 | 176 | 182 |

McNemar p = 0.62 overall, criteria sign test 80 up / 71 down (p = 0.52).
No infra errors. Flat, which is the bar for a token saving: accepted.
Scorecards `scorecards/userfail/2026-11-30_full-{eval,p21}-r{1,2,3}.json`.
2.2 note: compile_latex already takes `artifact_id` plus `edits`.

## Phase 2.2: code by reference, mostly already there (2026-12-01)

The planned mechanism exists: `compile_latex(artifact_id, edits)`,
`update_artifact(edits)` and `edit_python` (with an `edit_hint` on every
run_python result). Stored chats since the Sage cutover (2026-11-01):

- Tool arguments are 18% of in-turn tool tokens (210k vs 967k for results),
  so results remain the bigger lever.
- compile_latex: all 9 calls used an artifact id.
- run_python: 58 of 157 calls re-sent code at least 60% like the previous
  script (58k tokens, about a quarter of the characters changed).
- update_artifact: 6 of 9 calls re-sent the full body to change about 1.5%
  of it.

The resends are a model-behaviour question (the tools and the hint exist).
Built instead, 2.2a (42b746a): the 2.1 projection for code and artifact
results. It drops the conversation id, code and file hashes, `display_url`
next to `external_url`, row timestamps; compile_latex drops its duplicate
artifact list, `stdout_tail` next to `log_tail`, and both logs on a clean
build. Kept: artifact ids, versions, sizes, figure summaries, and
edit_python's `resulting_code` (the only full view of the source once the
run_python arguments are elided). Replay: 66% of code-tool result tokens
(compile_latex 31%), 84% since the cutover.

**Result: not shipped (off by default, `MUNIN_LEAN_CODE=on` enables).**
Userfail 111 x 3 (`2026-12-01_full-{eval,p22}-r{1,2,3}`): pass 22.7 vs
20.3 (26, 23, 19 vs 20, 19, 22; McNemar p = 0.36), criteria 178 vs 167
(63 up, 85 down, sign p = 0.08). The loss sits in the cases 2.2a touches:
code_error plus tool_failure passes 37 vs 25 (criteria 166 vs 146), where
the three other recent arms scored 36, 33, 37. Tool-usage counts swing as
much between identical arms, so the traces show no mechanism. The only
content 2.2a removes is the LaTeX log on a clean build (undefined-reference
and overfull warnings live there); if 2.2a is retried, keep the logs and
test the id-only drops alone. The saving was small anyway (about 3% of all
result tokens since the cutover).

Re-read at run level (2026-12-02, see the A/A below) the loss is within
noise (z = -0.6), so the verdict is "not shown", not "harmful". It stays
off: the saving does not justify another run.

**2.3 data.** Since the cutover 20 of 189 user messages are 8k tokens or
more (8 over 16k, 16 conversations), and all of them are attached
documents inlined by `_resolve_user_content_images`, not pastes. Today a
document is cut to `_inline_cap_tokens()` (half the turn-start budget,
about 15k) and stays in every later turn's history.

## Phase 2.3: long attachments outlined, built (2026-12-01, 9a525f9)

User chose option A: outline, except when the request needs the whole text.

- Above `MUNIN_DOC_OUTLINE_TOKENS` (8000; 0 disables) an attachment in a
  saved chat becomes its beginning (1500 chars) plus an outline: headings
  with their first line, or the first line of each tenth when the text has
  no recognisable headings (most extracted PDFs). The note names the reads:
  `source(refs=[{"document_id": ...}], mode=qa|summary|findings)`,
  `search_user_docs`, and the sandbox copy for code.
- A request whose answer is the document transformed (translate, proofread,
  rewrite, paraphrase, reformat, grammar, "whole document", German forms
  too, `doc_outline.whole_document_request`) is inlined as before, cap
  unchanged. Ephemeral chats are unchanged.
- `source` reads an upload by `document_id` in its own context (full text up
  to MAX_FULLTEXT_CHARS), so the main conversation keeps only the answer.

On the 32 large attachments since the cutover (already capped at about
15k): 9-23k tokens become 0.6-2.8k blocks; 1 of 32 typed requests asked for
the whole document. Test: userfail 111 x 3, deployed eval vs a 2.3 arm
(2.2a off; 17 cases carry PDFs), compared overall and on those cases.

**Result: shipped (2026-12-02, main 423d6a7, deployed).** Userfail 111 x 3
(`2026-12-01_full-{eval23,p23}-r{1,2,3}`): pass 28.3 vs 22.7, criteria
196 vs 183; run level that is z = -1.4, within noise (see the A/A below).
22 of the 23 regressed cases carry no attachment, so 2.3 cannot reach them.
On the 17 attachment cases 2.3 is ahead: passes 9 vs 11, criteria 50 vs 56
(3 cases fixed, 1 regressed). 78 outlines over the three runs, no errors.

## Measurement: the A/A run and run-level comparison (2026-12-02)

The 2.2a and 2.3 test arms both lost about 12 code_error plus tool_failure
passes, so the hand-started :8086 arm was suspect. A/A: the deployed image
(785d245c) on both arms, `2026-12-02_full-{evalaa,aa}-r{1,2,3}`. Result:
eval 20.3 vs aa 24.7, rubric criteria 177 vs 193 with a sign test of
p = 0.005, and code cases in the test arm's favour (code_error 5 vs 8). The
arm is not biased; the case-level tests are wrong. They treat every case and
run as independent, but runs launched together drift together.

Same-code runs (the eval image 785d245c four times, 85338ee2 twice) put the
noise in numbers (`noise_model`, variances in passes squared):

| Metric | Replicate | Batch |
|---|---|---|
| Pass (of 111) | 6.9 | 6.4 |
| Mechanical (of 24) | 2.8 | 0.2 |
| Rubric (of 87) | 3.2 | 7.6 |
| Criteria (of 349) | 66 | 51 |

The batch term lives in the judged rubric tier; mechanical passes barely
drift. For 3 vs 3 replicates the standard error of a difference is 4.2
passes (mechanical 1.5, rubric 4.2, criteria 12), so the full suite
resolves only effects of about 8 passes (2 se). Re-read at run level,
every full-suite A/B so far is within noise: ledgercut (2026-11-25,
criteria +14, z = 1.2; its "rubric +14, p = 0.016" was case-level),
Phase 1 (ph1, 11-27), 1.4, 2.1, 2.2a (z = -0.6), 2.3 (z = -1.4) and the A/A
(z = +1.0). The decisions stand on their mechanism and targeted evidence,
not on the full-suite totals.

What changed in the tooling: `compare` now prints `run_level`, per-run
totals per arm and the difference against the same-code noise in
`scorecards/userfail/noise_reference.json` (verdict "within noise" below
2 se). The case-level fixed/regressed lists stay, for finding cases to
read; their p values are labelled optimistic. Every new A/A or same-image
pair goes into the reference.

How to test from here:
- Targeted subsets with more replicates over full-suite totals: the cases a
  change can reach, run 5 to 10 times per arm.
- Lean on the mechanical tier, which has little batch noise.
- The drift is in the answers, not the judge. All six A/A runs re-judged
  from their stored records (`2026-12-02_rejudge-{evalaa,aa}-r{1,2,3}`,
  about $9): verdicts agree on 503 of 522 rubric cases (96%), criteria on
  2026 of 2094 (97%), per-run rubric passes move by at most 2, and the
  A/A gap survives (rubric 9.0 vs 13.7, criteria 176 vs 190). Judging each
  answer more than once would not help; more answers (replicates) would.

## Phase 2: keep bulk out of the main context

This addresses consumers 1, 2 and 4. The principle is from
`done/munin-agent-design-v2.md` ("handles, not payloads"), applied to what the
measurement shows.

1. **Search results as a store, not a transcript.** Search tools return the
   top hits in full and park the rest in a per-turn result store. A
   `more(id)` call reads further results back.
   - search_user_docs is cut in 79% of calls, tool_search in 98%,
     semantic_scholar_search in 44%.
   - The source ledger already numbers sources, so the store can reuse its
     ids.
2. **Code by reference.** `edit_python` already exists for code. Do the same
   for artifacts: `update_artifact` takes a patch, not the full body, and
   compile_latex compiles an artifact by id instead of taking the source as
   an argument. Old bulk arguments are then small without being elided.
3. **Pasted documents never enter the prompt above a size.** Above a
   threshold (default 8k tokens), a pasted document is stored like an upload.
   The prompt gets a short outline (headings and the first lines of each
   section). The model reads parts with search_user_docs or `source`.

## Phase 3: one harness, roles and models (plan 2026-12-04)

Replaces the 2026-12-03 proposal. Background: AGENT-SPECIALISATION-REVIEW.md.
The original Phase 3 section below is kept for its analysis; where they
differ, this section wins.

**Decisions (user, 2026-12-04):**
- **Models.** Qwen3.8 Flash (Basalt) runs continuously. Ideally it is the
  orchestrator for everything, with Sage as the doer. Deep Research comes
  first.
- **Cluster.** The second cluster joins hugin as one combined SLURM cluster.
  `compute` may run jobs there directly.
- **`compute` stays and grows into an agent for real computations.** It is
  not folded into the main loop, and `run_python` is not taken away.
- **Small research groups run the same harness on Sage alone.**

**Principles:**
- **Roles, not models, in the code.** Every LLM call names a role, and the
  deployment maps roles to models. Sage-only is the default mapping, so a
  small group's install is unchanged.
- **Who decides follows the model in the role.** With Sage as orchestrator
  the harness routes: thresholds, hints and fat tools with fixed contracts.
  With Flash as orchestrator, routing can move into the model, per role
  (`decides: harness | model`).
- **Two code paths, different in kind, so they do not compete.**
  - `run_python` is interactive: seconds, the conversation's kernel and
    uploads.
  - `compute` runs jobs: minutes to hours, cluster resources, in the
    background, delivering an artifact.
- **Workers return ids, quoted spans and artifacts, not summaries.**
- **The Sage-only configuration is the headline.** It must not regress.
  Configurations with Flash are measured and reported separately.

### 3.0 Role configuration

- Add `llm_roles.py`: `llm_for(role)` returns the endpoint, served model
  name, thinking fields, context window and a fallback.
- Roles to start with:
  - `orchestrator` (the main chat loop);
  - `dr_lead` (Deep Research decompose, screen and synthesis);
  - `compute_lead`;
  - `worker` (`search`, `source`, query expansion, extraction);
  - `repair`.
- Configuration is `MUNIN_ROLE_<ROLE>=<profile>` with profiles in one file.
  The default sends every role to Sage.
- Replace the 13 direct `VLLM_MODEL_NAME`/`VLLM_URL` call sites with
  `llm_for`.
- Budgets read the role's window, not a constant: the Phase 1 floor,
  compaction thresholds, `_fit_prompt_for_call` and the inline caps. Flash's
  window is not Sage's 64k.
- Fallback: when a profile's endpoint is down or overloaded, the role falls
  back to Sage and the trace says so. The `llm-failover` proxy stays for
  outages of the whole backend.
- Usage records and traces carry the role and model, so cost and quality
  can be split by role.
- **Test:** a no-op on the Sage-only mapping (hermetic suite, plus a
  mechanical userfail pass to check nothing moved). Then a smoke test of each
  role on Flash.

**Built 2026-12-04 (a8cf92c).**
- `llm_roles.py` (`llm_for`, `post_chat`). `vllm_client` takes `role=`
  and falls back once the role's retries are exhausted, for streams only
  before the first line.
- Call sites:
  - `orchestrator`: the chat loop.
  - `worker`: summaries, memory, citecheck, `source`, query expansion,
    equation, `llm_summarize`.
  - `dr_lead`: Deep Research.
  - `compute_lead`: `compute`'s first draft.
  - `repair`: `compute`'s repairs.
- `chat_context.MAX_MODEL_LEN` comes from the orchestrator role.
- Compose passes the `MUNIN_ROLE_*` variables, and the startup banner
  prints the mapping.
- Not yet per role: the main loop's sampling and effort stay those of the
  active backbone until 3.4. `main.py`'s raw `/v1` passthrough and health
  checks stay on the default backbone.
- Verified:
  - 124 hermetic test files pass.
  - Live on a test arm, the default mapping ran 3 userfail cases with no
    errors.
  - A mapped worker answered.
  - A `dr_lead` on a dead port fell back to Sage with a warning.

### 3.1 Shared inner loop

- `run_inner_loop(role, system, tools, max_steps, token_cap, stop)` is built
  from `_stream_vllm_once`, `_run_tool_calls` and `_fit_prompt_for_call`.
- It has its own short system prompt (no persona, no ambient blocks), its
  own message list, and a transcript kept for the trace only.
- It stops on the step cap, the token cap, a repeated error signature or the
  caller's `stop` check.
- It is internal. It is not a model-facing tool.

**Built 2026-12-04.**
- `inner_loop.py`: `run_inner_loop(role, system, task, tools, max_steps,
  token_cap, stop, ...)` with `InnerTool(name, description, parameters,
  fn)`.
- Results to the model are cut at 6000 characters; the agent keeps the
  full ones.
- It stops on answer, stop, max_steps, token_cap (default three quarters of
  the role's window), stuck (the same tool error twice) or error.
- It is built on `vllm_post_json` rather than the streaming chat parts: the
  loop is not user-facing, and non-streaming keeps it independent of
  `chat_service`.
- 8 hermetic tests pass.
- Live on Sage: a read, set, read-to-confirm job finished in 4 steps with
  correct tool calls.

### 3.2 Checks and repair inside the tools Sage already uses

- **`run_python`:**
  - Runs the static gate from `compute` (syntax; imports outside the image
    reported up front).
  - On an execution error, it runs an internal repair on the `repair` role:
    at most 2 rounds, stopping on a repeated signature.
  - It returns the working result plus the diff of what changed and why, or
    the final error. Failed attempts never reach the main context.
  - The repaired script is stored as the conversation's current script, so
    `edit_python` keeps working.
  - Flag: `MUNIN_RUN_REPAIR`.
- **`compile_latex(fix=true)`:** the same loop on LaTeX. Compile, read the
  log, patch by id, at most 3 rounds. It returns the artifact id and the
  remaining errors.
- **Test:**
  - lab suite S8 and the EasySpin set;
  - userfail code_error, tool_failure and the LaTeX cases;
  - 5 to 10 replicates per arm, read at run level;
  - plus error results reaching the main context, turn tokens, and repair
    success rate.

**Built 2026-12-05 (d48b0e3), measured 2026-12-05: mechanism works, outcome flat; stays off.**
- `code_repair.py`: `repair` for `run_python`, `repair_latex` for
  `compile_latex`.
- `run_python` and `compile_latex` split the sandbox call from the
  post-processing. A Python exception, or a build with no PDF, goes to the
  repair loop on the `repair` role:
  - for `run_python`: at most 2 runs, with the tools `run_script`,
    `list_files` and `head_file`;
  - for `compile_latex`: at most 3 builds, with search/replace edits and
    `view_source`.
- The payload is then the repaired run's, with `repaired` (the original
  error, the change, a diff) and `resulting_code`, or the original with
  `repair_tried`.
- `_base_source` and `edit_python` prefer `resulting_code`, so later edits
  patch the code that ran. `compute` opts out, because it has its own
  repair loop.
- Changes from the plan:
  - Automatic under `MUNIN_RUN_REPAIR=on` (default off), not a `fix=true`
    argument, because the model rarely picks an optional mode.
  - No separate static gate: the kernel reports a syntax error as an
    exception anyway.
- Live smoke on the two most failure-prone userfail cases: 4 repairs, 4
  fixed.
- A/B, same image on both arms (repair off on :8086, on on :8087):
  - userfail: the 38 cases with code-tool failures in at least 2 of the 12
    recent runs, 5 replicates;
  - lab S8, 3 replicates.

**Result.**
- Mechanism: 285 repairs fired (all `run_python`; no LaTeX build failed
  without a PDF). 174 fixed the script (61%): 131 on the first run, 43 on
  the second. Of the 111 that failed, 70 ended stuck on the same error.
- Code-tool results carrying an error in the main loop: 292 of 965 (30%)
  off, 162 of 957 (17%) on. Tool calls per case 18.9 vs 18.1, time per case
  unchanged (median 202 s vs 204 s): Sage did not finish sooner.
- Userfail (`2026-12-05_rep-{off,on}-r1..5`), run level on own replicates:
  pass 9.8 vs 7.8 (z = -1.3), mechanical 5.6 vs 5.2 (z = -0.4), rubric
  4.2 vs 2.6 (z = -1.8), criteria 50.8 vs 50.6. All within noise; the
  direction is down, mostly in cases with 1 to 4 repairs (27 vs 19 passes).
- Lab S8 (`2026-12-05_s8-rep{off,on}`): 73/78 vs 75/78, paired 4 fail->pass
  and 2 pass->fail, p = 0.69.
- What the repairs changed (118 `repaired` payloads readable in the
  records): on average 4.5 lines added and 9.5 removed; 20 cut 5 or more net
  lines, 8 only deleted lines, 6 brought in random or placeholder data, 10
  added try/except. A repair that makes a script run by dropping or faking
  part of it gives Sage a clean result for a different computation, which
  fits a rubric dip with fewer visible errors.
- Decision: `MUNIN_RUN_REPAIR` stays off. Next round (needs a go-ahead): a
  repair that removes the failing computation, adds random or placeholder
  data or swallows the error is rejected in code and reported as
  `repair_tried`; the prompt says to keep what the script computes and
  answer CANNOT FIX otherwise; rerun the same A/B.

**Round 2 (b27b857, measured 2026-12-06): vetting did not change the outcome; 3.2 is shelved.**
- `vet` rejects a candidate before it runs if it deletes computation, adds
  random or placeholder data, adds try/except, or prints or saves less; a
  rejection uses one of the 2 runs. The prompt asks for CANNOT FIX instead.
- Same design, both arms rerun together on `munin-retrieval:repair32b-test`,
  userfail with `--no-egress` (no paid Brave calls; 4 of the 38 cases had
  egress on in round 1).
- Mechanism: 271 repairs, 130 fixed (48%); a candidate was rejected in 29,
  of which 1 still ended fixed. Code-tool results with an error in the main
  loop 30% off, 20% on. Tool calls per case 17.5 vs 18.5.
- Userfail (`2026-12-05_rep2-{off,on}-r1..5`): pass 10.0 vs 8.2 (z = -1.1),
  mechanical 5.4 vs 5.2, rubric 4.6 vs 3.0 (z = -1.4), criteria 55.6 vs
  53.8. Pooled over both rounds (10 runs per arm): pass 9.9 vs 8.0
  (z = -1.8), rubric 4.4 vs 2.8 (z = -2.3).
- Lab S8 (`2026-12-06_s8-rep2{off,on}`): 71/78 vs 73/78, paired 3/1,
  p = 0.63. Over both rounds 7 fail->pass, 3 pass->fail.
- The userfail shortfall is not where repair acts: by case, over both
  rounds, cases with 10 or more repairs 31 vs 28 passes of 130, 1 to 9
  repairs 50 vs 37 of 190, never repaired 18 vs 15 of 60. So it does not
  follow the number of repairs, and the vetting (which removed the
  suspicious repairs) did not move it.
- Decision: `MUNIN_RUN_REPAIR` stays off and 3.2 is shelved; the code stays
  (off by default, tested). Repair does what it should mechanically, and
  S8 leans its way, but two rounds give no gain on userfail and lean
  against it on rubric. Not pursued further now: the cause of a dip that
  does not follow repair activity would need its own A/A-style run.

### 3.3 Deep Research with Flash as lead (first Flash application)

- `dr_lead` runs on Flash: decomposition, screening decisions, conflict
  resolution, section synthesis and the TL;DR.
- Reads and extraction (`source`, per candidate) stay on `worker` (Sage), in
  parallel within vLLM capacity.
- **Test:** the DR and LitQA2 tracks, Flash-led against Sage-led. The Sage-led
  result stays the small-group headline.

**Test design (agreed 2026-12-06).** LitQA2 goes through the research chat
persona, not Deep Research, so it moves to 3.4. The old DR gate (3 questions,
judged by the local model under test) cannot compare two lead models.
- Setup: Basalt (Qwen3.8-Flash-Next, Hugin `start-basalt.sh`) on `gpu:batch`
  as a test job under a personal key, the eval instance down for the
  duration; Sage is the main vLLM (:8000), shared with users, so one research
  job at a time across both arms. The runner waits out the nightly 02:00 to
  06:00 vLLM stop. Weekly reboot of 2026-12-07 skipped for the run.
- Arms: one image (`munin-retrieval:dr33-test`). Sage-led: every role on
  the default backbone. Flash-led: `MUNIN_ROLE_DR_LEAD` on a test-only
  profile (`qwen3.8-flash-next`, 64k, thinking off for the lead calls as
  today); reads and extraction (`source`) stay on Sage in both.
- Questions: 24 research questions written for the eval
  (`benchmarks/munin_bench/deep_research/questions_ab.json`), the
  best-covered 24 of 32 drafts by top-10 vector score. Egress off (no paid
  web search). 2 replicates per arm, the two arms alternating per question.
- Funnel sized for concurrency 1 (timed on a smoke job first).
- Primary measure: a blind pairwise Opus judge per question and replicate
  (grounding, coverage, accuracy, synthesis, usefulness, overall; X/Y order
  balanced by hash), sign test on the wins.
- Guards: sub-questions resolved, share of notes with a verbatim quote,
  full-text read share, citations per report, wall time, tokens by model,
  and fallbacks to Sage when Flash was unreachable.
- Runner: `python -m munin_bench.deep_research.ab run|judge|score`.

**Result (2026-12-06/07): no difference; DR stays Sage-led.** 96 jobs, 0
errors (one Sage job hit a dropped connection and passed on retry), 0 Brave
calls, 0 fallbacks from Flash to Sage. Funnel: 4 sub-questions, 3 reads each,
2 snowball reads at depth 1.

| Pairwise, Flash-led vs Sage-led (48 pairs) | Flash wins | Sage wins | ties | sign p |
|---|---|---|---|---|
| grounding | 16 | 12 | 20 | 0.57 |
| coverage | 21 | 24 | 3 | 0.77 |
| accuracy | 17 | 13 | 18 | 0.58 |
| synthesis | 24 | 16 | 8 | 0.27 |
| usefulness | 23 | 23 | 2 | 1.0 |
| overall | 23 | 24 | 1 | 1.0 |

- The replicates disagree: overall Flash 14-9 in replicate 1, Sage 15-9 in
  replicate 2; the same arm won both replicates on only 11 of 24 questions.
  The per-question winner is noise at this funnel.
- Guards (Sage-led / Flash-led): sub-questions resolved 0.93 / 0.88,
  quoted notes 1.0 / 1.0, full-text reads 0.87 / 0.85, citations 7.0 / 7.3,
  notes 36 / 34, report 18.6k / 18.3k characters, median wall time about
  4.5 min both (15 s polling), lead tokens 676k / 644k over 48 jobs (the
  job tally counts only the about 12 lead calls, not the Sage reads).
- Reading: the lead calls are a small share of the work; report quality is
  set by what the Sage reads extract. A stronger lead buys nothing here, so
  small groups lose nothing by running DR on Sage alone. The lever is the
  read and extraction side (see the evidence-judge bug below), not the lead.
- Found on the way, both arms equally: the source agent's evidence judge
  cannot parse Sage's `<1: 5>` score format and falls back to cosine order
  (about 100 warnings per arm over 48 jobs). Not fixed yet.
- Records: private store, `runs/2026-12-06_dr-{sage,flash}-r{1,2}`, judge
  rows in `runs/dr_judged/2026-12-06_dr-r{1,2}.jsonl`. No scorecard (the
  questions are eval-written, but the runner writes to the private store).

### 3.4 Flash as orchestrator for chat

- Map `orchestrator` to Flash per persona, behind a flag, with workers on
  Sage.
- With `decides: model`, the main loop sees the agent tools with richer
  descriptions and may choose delegation itself. With `decides: harness`
  (Sage), the 3.6 hand-offs apply.
- **Capacity check first:** the main-loop concurrency Flash can serve, with
  fallback to Sage on overload.
- **Test:** the full userfail suite at run level against the Sage
  orchestrator, plus the targeted subsets, reported separately.

**Build (2026-12-07, approved plan: `PHASE-3.4-PLAN-DRAFT.md`).** All seven
slices are committed, each with hermetic tests; the retrieval hermetic tier
passes 130/130 files and the benchmarks unit tests 294.
- 3.4a `5a6618b`: no resend after a stream is committed (a mid-stream drop
  POSTed twice and failed with "generator didn't stop after athrow()",
  reproduced by test on the old code), in-band stream errors raise, Basalt's
  overflow texts refit from its measured prompt size. Applies to every
  install.
- 3.4b `ae6d030`: profiles name their budget key and decode rate; role-only
  profiles live in `backend/config/roles/` (never a vLLM backbone, still
  cited); `qwen3.8-flash-next.env` with the pack's own sampling (temperature
  1.0, top_p 0.95, top_k 20, min_p 0, read from the pack 2026-12-07).
- 3.4c `3a4865e`: the main-loop model is chosen per routed profile; a turn
  on the default builds its requests exactly as before (no shape is passed);
  a mapped turn gets per-model sampling, effort and budget, and a fallback
  keeps the rest of the turn on the default.
- 3.4d `6333905`: overload guard (gate, first-token deadline past role chunks
  and keep-alives, 2 quiet attempts, timeouts scaled by decode rate,
  breaker), fallbacks counted by reason, first-token histogram, tokens by
  model in `done`.
- Text fix `14dee54` (default schema, seen by Sage): `tool_search` names
  today's core set, `llm_summarize` no longer names Qwen3-30B.
- 3.4e `d1c98c4`: with `decides=model` the agent tools carry delegation
  notes. Deviation from the draft: the notes live in a separate
  `MODEL_NOTES` map appended to the description, not a `description_model`
  key inside each tool entry, so the registry and its import-time
  validation are untouched. Cost about 620 tokens (host count, personas not
  loaded); measure per profile in C2 and set arm B's
  `VLLM_DEFAULT_SCHEMA_TOKENS` from it.
- 3.4f `be3b84b`: runners record routing and `done`, the arm's container and
  roles; userfail waits on the backbone and a 01:30 to 06:00 quiet window
  and reruns cases that overlap the stop; LitQA2 fills tokens and cancels at
  the deadline; `ablation.pair` for the paired LitQA2 compare.
- 3.4g `83a1c0b`: `munin_bench.capacity.orch_load`. Deviation: its default
  output cap is 4096 with a 2048 budget (the draft said 16384 and 8192) so C1
  stays near an hour; pass `--max-tokens 16384 --budget 8192` for the full
  shape.
- Found on the way: four 3.1/3.2 tests had never run under pytest in CI
  (`suite.txt` lacked the runner tag) and their expectations were stale;
  fixed in `49bdb8d`.
- C1 (2026-12-07, Basalt job 1116 at `--mem=88G`, par 4, ctx 65536):
  - A first try under 80G (job 1114) was stopped by the watchdog at 79.5
    GiB; the job's anonymous memory grows with each new concurrent stream
    and is not freed, so 80G leaves no room for 4 slots.
  - 204 calls, prompts 8k to 50k tokens, 1 to 4 streams, cold join: 0
    errors, 0 in-band errors, 78 to 84% of each prompt cached.
  - Decode per stream: about 100/70/43/33 tok/s at 1/2/3/4 streams (8k);
    32 tok/s at 40k x4. Passes the 30 tok/s criterion.
  - First delta p50 1.4 to 1.8 s everywhere. p95 stays under 5 s only at 8k
    and single streams; it reaches 23/30/40 s at 40k with 2/3/4 streams
    (queued prefill). Overall p99 29.7 s, max 43.8 s.
  - Memory: 77.1 GiB at start, peak 81.9 GiB, still rising slowly at the end
    (about 0.5 GiB per step), 6.1 GiB under the 88G limit.
  - Overflow probe: Basalt answers HTTP 400 "request exceeds the context
    window: prompt (65480 tokens) ..."; `is_ctx_overflow` matches it and
    `_EXACT_PROMPT_TOKENS_RE` reads 65480.
  - Proposed: `MAX_INFLIGHT=3`, `TTFT_S=60` (2x the overall p99); watch the
    job's `memory.peak` through C2 and the A/B.
- C2 (2026-12-07, arm B on `munin-retrieval:o34-test` :8087, Flash
  orchestrator `decides=model`, `MAX_INFLIGHT=3`, `TTFT_S=60`, workers on
  Sage :8000, egress off, not judged):
  - Fix found on the way: the strict role check rejected
    `MUNIN_ROLE_PROFILES_PATH`, so the container exited at startup
    (`2bc373f`).
  - 10 userfail cases at workers 1 and 2: 0 turn errors, 0 fallbacks, no
    turn at the 1800 s cap; mechanical 8/10 both times.
  - Case wall time: median 394 s at workers 1 against 126 s for Sage on the
    same cases in the 2026-12-02 A/A (3.1x; criterion 2x, FAIL). Long cases
    drive it (1270 s against 195 to 436 s); the median turn writes about
    18.7k completion tokens. Workers 2 roughly doubles the long cases.
  - Gate run (`MAX_INFLIGHT=1`, 4 cases, workers 2): 4 `busy` fallbacks,
    all turns finished on Sage, 0 errors. PASS.
  - LitQA2, 10 questions at concurrency 1: 8 correct, 1 abstain, 1
    incorrect, 876 s in all, 0 fallbacks, no deadline hit. First delta under
    5 s on 63 of 67 Flash calls, all under 10 s.
  - First-delta histograms for the userfail blocks were lost (the snapshot
    read `/metrics` from the host, which redirects); the turn records are
    complete.
  - Basalt peak rose from 82.0 to 84.6 GiB over C2 (88G limit).
- Before the A/B: cut Flash's thinking (effort `low` or a 2048 budget,
  checked on the slow cases), and handle the Basalt memory creep (resubmit
  between blocks or a higher `--mem`).
- Findings so far, in short:
  - Flash is a reliable orchestrator under the 3.4 harness: no errors, no
    fallbacks, the overload guard falls back as designed.
  - It is fast per call (first delta under 2 s at the median, 30+ tok/s at
    4 streams) but slow per case, because it thinks at length on long
    userfail turns. Short cases and LitQA2 are as fast as Sage or faster.
  - Basalt needs more than 80G for 4 slots, and its anonymous memory keeps
    growing under load (82.0 to 84.6 GiB over C2).
- Paused 2026-12-07 for a CUDA update: Basalt job 1116, the test container
  `munin-retrieval-o34b` and the forwarder `munin-flash-fwd` were stopped.
  To resume:
  - Basalt, from /opt/cluster/scripts/basalt as vi, keeper still on hold:
    `sbatch --mem=88G --time=3-00:00:00 -o ~/basalt-logs/basalt-%j.out
    -e ~/basalt-logs/basalt-%j.err --export=ALL,BASALT_KEY_FILE=$HOME/.config/munin-flash/api-key
    start-basalt.sh`.
  - Forwarder: `python /fwd.py 172.17.0.1 8001 8202` in a host-network
    python:3.12-alpine container.
  - Arm B: image `munin-retrieval:o34-test` (rebuild from
    `backend/retrieval` at 2bc373f or later), env = the production
    container's env with `MUNIN_INSTANCE=o34b`, `VLLM_URL` straight to Sage
    on :8000 (not `llm-failover`), and the orchestrator mapping, key and
    guard settings above; mounts as production plus the Sage tokenizer on
    `/models/qwen` and `backend/config/roles` on `/roles` (read-only).
  - LitQA2 runs under `/opt/munin/services/pipeline/venv/bin/python` with
    `PYTHONPATH=~/.cache/munin_bench_deps:.`; read the arm's `/metrics`
    through `docker exec` (the host gets a 307).
- Qwen4 A/B (2026-12-07/08). Production moved to Qwen4-35B-A3B on
  2026-12-07, so the doer is Qwen4, not Sage. Arm A = Qwen4 alone
  (`munin-retrieval-q4a` :8086, harness decides); arm B = Flash leads,
  Qwen4 does (`munin-retrieval-q4b` :8087, settings as C2). Same 10 cases at
  workers 1 and 2 plus 10 LitQA2 questions, egress off, not judged.
  - Fix found on the way (`242c648`): Qwen4 reads images, so a Flash-led
    turn sent `run_python` plots to Basalt, which answered 400 ("started
    without image input"). A profile now records `vision`; a turn led by a
    text-only model gets text notes. Arm B was rerun from the start on
    `munin-retrieval:o34v-test` (tags `2026-12-07_q4v-b-*`); arm A is
    unaffected.
  - Mechanical passes: A 10/10 and 5/10, B 8/10 and 8/10 (15/20 against
    16/20). A's workers-2 failures: two citation warnings (cited a URL or
    author no tool returned), one empty turn, one missing artifact, one
    unresolved DOI. B's: the f0127 regex (no integration code) three times,
    f0125 once (no plot), and f0013 over the time limit (1789 s).
  - Case wall time, median: workers 1 A 62 s, B 334 s (5.4x); workers 2
    A 123 s, B 663 s (5.4x). B is faster on only one case (f0062 at
    workers 1).
  - LitQA2: A 7 correct, 2 abstain, 1 incorrect, median 18 s per question;
    B 8 / 1 / 1, median 44 s. 0 fallbacks, 0 deadline hits in both.
  - Mean first token per orchestrator call: A 0.4 to 0.8 s; B 2.1 to 4.2 s.
  - 0 turn errors and 0 fallbacks in both arms. Basalt peak 86.2 GiB at the
    end (88G limit; it was 79.3 GiB at the start), so the creep continues.
  - Verdict: with Qwen4 as the doer, Flash as chat orchestrator costs about
    5x the wall time for a gain inside the noise (1 pass, 1 LitQA2
    question). 3.4 stays off; the Flash thinking test is not worth running
    for chat. Flash stays a candidate for Deep Research lead (3.3) only.

### 3.5 `compute` as a job agent on the combined cluster

**3.5a Decisions still open:**
- First job types. Default: Python in the sandbox image on CPU nodes, then
  GPU nodes. Domain codes (MD, DFT and the like) come later, one at a time,
  each with an image and a validator.
- Submission path. Default: a submit service in HuginSLURM (deployability
  rule: the cluster layer lives there). The retrieval container calls it;
  it never runs `sbatch` with user code itself.
- Per-user limits: wall time, CPU and GPU hours, concurrent jobs.

**3.5b Cluster side (HuginSLURM):**
- A submit, status, cancel and fetch API.
- Jobs run in the sandbox image with the network off and the kernel jail's
  uid pool. The 2026-09 firejail lesson applies: verify the isolation with
  live probes.
- Accounting per user. Outputs land in a staging directory that Munin picks
  up as artifacts.

**3.5c The agent:**
- **Brief in:**
  - a goal;
  - inputs as handles (uploads, artifacts, `source` extracts);
  - the resources needed;
  - acceptance checks.
- **Loop** (`compute_lead` writes; `repair` fixes, falling back to
  `compute_lead` after 2 failed repairs):
  - plan;
  - write the code with domain skills;
  - test on a reduced input in the interactive sandbox;
  - submit;
  - monitor as a background turn (the existing background-turn and DR job
    machinery);
  - collect the results;
  - check them against the acceptance checks and validators.
- **Out:** an artifact (code, inputs, outputs, figures), a short result, and
  `verify_level`:
  - `tested_small`: the reduced input ran;
  - `completed`: the job finished;
  - `checked`: the outputs passed the acceptance checks.

**3.5d Scope and routing:**
- `compute`'s description becomes jobs. `run_python`'s stays interactive.
- The harness points to `compute` when `run_python` hits its time limit,
  when a script asks for resources the kernel does not have, or when the
  request reads as a simulation or sweep.

**3.5e Small groups:** no cluster means the local sandbox with a longer
timeout, under the same contract.

**Test:** a new compute track of 10 to 20 cases with checkable outputs:
simulations, fits on large data, parameter sweeps, spectrum simulation. Run
it Sage-only and Flash-led, against a `run_python` main-loop baseline where
the job fits in the kernel.

### 3.6 Carried over from the 2026-12-03 proposal

- `search(mode="gather", target_n)` on the inner loop. It returns ledger ids
  and a handle.
- Skills: a store with a code-side selector and one `guide(name)` tool.
  labkit comes first, then LaTeX, citation export and EPR. `compute` loads
  them too.
- Harness hand-offs for `decides: harness`, for example a `web_search` then
  `web_fetch` on the same hit leads to a `source` hint.

**Built (2026-12-08, branch `varghele/coding-improvements`, not deployed,
not pushed).** Each item has its own flag, off by default; with the flag
off the model-visible tool catalog is byte-identical to before (tested).
Hermetic suite 133/133 files after the last commit.

- **Skills** (`MUNIN_SKILLS`, 5965862):
  - A skills store (labkit, LaTeX, citation export, EPR), a code-side
    selector and a deferred `guide(name)` tool.
  - The model gets a one-line index; a body is injected only on a clear
    winner: two kinds of signal (attachment, tool, keyword) and a lead of
    2 points over the next match.
  - Bodies count as used only when the turn ends done or max_turns;
    Retry and Edit clear the conversation's skills.
  - `guide` is left out of `tool_search`; it is reachable only when the
    harness unlocks it.
  - Flag-off identity: catalog probe against a stub `skills.py`, plus an
    AST test that every `skills.X` use sits under `if skills.enabled()`.
  - Tests: `test_skills.py`, 46 tests.
  - Open issues:
    - Ephemeral chats get a new conversation id each request, so a body
      can be injected again every turn.
    - `guide()` marks the skill used at once, not when the turn completes;
      a failed turn then leaves only the index line for later turns.
    - `compute` does not load skills yet.
    - The trigger lists in the four SKILL.md files need review.
    - No shipped skill has a detail file; `guide(name, file=...)` is tested
      only on a temporary store.
    - A lone .DSC/.DTA upload with no EPR wording gets the index line, not
      the EPR body (the labkit upload hint still fires).
    - The commit message is 165 characters; it could be shortened before
      pushing.
- **Gather** (`MUNIN_SEARCH_GATHER`, 0a38bc8):
  - `search(mode="gather", target_n)` runs a bounded inner loop with the
    `gather` role and returns verbatim spans, ledger sids and an `ex_`
    handle.
  - The result is fitted under the tool-result limit (aim 7,000 chars):
    quotes shortened first, then items dropped from the end; `found` and
    the handle count only the items shown.
  - Each item carries the key the ledger used (DOI, URL or `paper_id`).
  - The gather fails only if every search failed; the `gather` role shows
    in `/api/system` only with the flag on.
  - Tests: `test_search_gather.py`, 19 tests.
  - Open issues:
    - Cost not measured on the real model: worst case 6 gather-model calls
      plus 10 searches, each with its own query expansion.
    - No tool-level turn budget; bounds are the inner loop's token cap,
      MAX_STEPS=6, MAX_SEARCHES=10 and a 300 s deadline.
    - Sources beyond what fits are dropped from the result and the handle.
- **Hand-off hint** (`MUNIN_HANDOFF_HINTS`, 9143e14):
  - A `web_fetch` on a URL from that turn's `web_search` gets a hint
    pointing to `source(refs, mode=qa)`, once per URL per turn, on
    harness-decided turns with `source` available.
  - The hint goes after the ledger note, in the tool message only.
  - Tests: `test_handoff_hints.py`, 17 tests.
  - Open issues:
    - A `web_fetch` that errors gets no hint, and its URL can still get
      one on a later fetch.
    - Only `web_search` results count as the origin, not the web tier of
      `search` or other tools.
    - In a save round (only `run_python` and `edit_python` offered) the
      hint still names `source`.

A/B 2026-12-09 (image `munin-retrieval:o36-test` at 215b47e, one arm at a
time on Qwen4 :8000, same 10 userfail cases at workers 1 and 2 plus 10
LitQA2 questions, egress off, not judged):

| Arm | Mechanical w1 / w2 | Median case s w1 / w2 | LitQA2 correct / abstain / wrong |
|---|---|---|---|
| base (all off) | 8 / 8 | 74 / 91 | 7 / 2 / 1 |
| skills | 8 / 9 | 41 / 67 | 7 / 3 / 0 |
| gather | 10 / 7 | 89 / 83 | 7 / 2 / 1 |

- 0 turn errors, 0 fallbacks, no deadline hits in any arm.
- Skills fired: the index line 3 times (latex once, epr twice) and the
  model called `guide` 5 times; no body was injected (no case met the
  two-signal rule). The differences are inside run-to-run noise.
- Gather was never used: the schema carried `mode`/`target_n` (checked in
  the image) but the model made 0 gather calls in 85 `search` calls. These
  cases and LitQA2 are single questions, not reading lists, so this arm
  measured nothing about gather; its numbers are noise.
- uf-f0127 returned an empty answer in 3 of 6 runs across all arms, and
  the citation warning (a URL or author no tool returned) recurs on
  uf-f0044/uf-f0113. Both are Qwen4 behaviour, independent of the flags.
- Verdict: skills are safe to turn on (no regression, cheap); keep gather
  off until a reading-list track exists to test it; the hand-off hint
  needs egress-on cases.

Empty answers on uf-f0127 (2026-12-09): in every empty run the first call
spent the whole 16,384-token output on the <think> trace (finish "length",
no text, no tool call) and the wrap-up, with the same settings, did it again.
Fix: `LLM_THINKING_BUDGET=8192` in the Qwen4 profile (cec4d6d) and a
2048-token thinking cap on a wrap-up that follows such a call (38787fe).
Test arm `munin-retrieval:o37-test`, skills off, against the base arm above:

- uf-f0127 x8 (6 repeats + workers 1 and 2): 0 empty answers (was 4 of 7).
  5 of 8 pass; the other 3 answer but miss the integration-code regex, the
  same content miss Flash-led runs had. The wrap-up cap never fired; the
  8192 budget alone stopped the runaway.
- 10 cases: mechanical 9/10 and 10/10 (base 8 and 8); median 69 / 44 s
  (base 74 / 91).
- LitQA2: 8 correct, 2 abstain, 0 wrong (base 7 / 2 / 1), median 12 s.
- Verdict: ship both.

### Order

1. 3.0 role configuration, 3.1 inner loop.
2. 3.2 repair in `run_python` and `compile_latex`, which pays off on Sage
   alone.
3. 3.3 Deep Research with a Flash lead.
4. 3.5a decisions and the 3.5b cluster API (HuginSLURM), then the 3.5c
   agent.
5. 3.4 Flash orchestrator for chat, after its capacity check.
6. 3.6 items fitted in where they unblock the above. Skills come before
   `compute`'s domain work.

## Phase 3 (original, 2026-11): more of the work inside the existing agents

For tasks that need many steps over bulky material, the work runs in its own
context and only a compact result comes back. This phase extends what already
exists, rather than adding a parallel agent system.

**What exists, and what it already covers:**

| Agent | What it does | Closest task from the measurement |
|---|---|---|
| `search` (`mcp/tools/search_agent.py`) | Expands the query, searches the corpus, then OA/S2, then web; `depth` normal/deep; inline `source(qa)` reads | Literature gather |
| `source` (`mcp/tools/source.py`) | Full text in its own context (up to 140k chars). Modes: summary, qa, findings, extract (`ex_` handle), compare, evidence | Document read, for papers and URLs |
| `compute` (`mcp/tools/compute_agent.py`) | Generates code, runs it in the sandbox, up to 3 repairs; takes a `data_handle`; returns code, artifacts and `verify_level` | Data analysis, compile and fix |
| Deep Research (`deep_research_agent.py`) | Detached job: decompose, search, screen, read, synthesise; delivers an artifact | Exhaustive literature work |

These follow `done/munin-agent-design-v2.md`: fat tools with typed contracts,
"handles, not payloads", a trace per call (decision D2 in
`done/AGENT-IMPLEMENTATION-PLAN.md`). The reusable loop parts are
`_stream_vllm_once`, `_run_tool_calls`, `_fit_prompt_for_call`, scoping
through `only_tools`, usage records, `AgentTrace`, SSE progress and
`plan_store`.

**What was tried and retired:** the generic `invoke_agent` sub-loop with an
`agents.yml` registry (`shared/docs/DECISIONS.md`, 2026-10).
- The model almost never picked it.
- It overlapped `search`, `source` and `compute` in the tool catalog.
- Its registry block cost prefill on every turn.

A generic `delegate` tool chosen by the model would repeat all three
mistakes, so this plan does not build one.

**Two constraints:**
- vLLM runs with `max-num-seqs=2` (decision D4), so an agent's inner calls share the two
  slots with every chat. They run while their own turn waits, never in
  parallel with it.
- Each agent's internal calls are one-shot today: no tool loop, no history.
  That is what keeps them cheap, and it is also why they cannot handle a
  multi-step job.

**What to build:**
1. **Gaps in the existing agents first.** Each item comes from the
   measurement:
   - **Uploads and pastes in `source`.** `source` reads papers and URLs, but
     an upload or a large paste goes through `search_user_docs`, which is cut
     in 79% of calls. Let `source` take an uploaded document id, so a long
     upload gets the same isolated full-text read. This is the "document read"
     task, with no new agent.
   - **A gather mode in `search`.** Today `search` returns one ranked list per
     call. The 105-entry citation list in reported chat 872eddba took 19 calls
     in the main loop. Add `search(mode="gather", target_n=...)`: it loops
     queries internally and returns a deduplicated list of ledger ids, with a
     handle for the full records. This is the "literature gather" task.
   - **Artifacts and LaTeX in `compute`.** Today `compute` covers Python
     analysis. Add a compile-fix target for LaTeX artifacts by id: compile,
     read the log, patch, at most 3 rounds, then return the artifact id and
     the remaining errors. compile_latex output and arguments then stay out of
     the main context.
   - **labkit in `compute`.** Give its code-generation prompt the labkit guide
     topics and the hints, so data analysis can run there with a `data_handle`
     instead of in the main loop. Measure against the main-loop lab suite
     before steering lab turns there; the lab suite is at 12/15 and 61/63 in
     the main loop now.
2. **A bounded inner loop where one-shot is not enough.** `compute` repair,
   `search` gather and the LaTeX fix each need a few steps. Give them one
   shared helper, `run_inner_loop(prompt, tools, max_steps, token_cap)`,
   built from the loop parts above. It has a short system prompt (no persona,
   no ambient blocks) and its own message list. Its transcript goes to the
   trace only. It is internal to the agents, not a model-facing tool.
3. **Harness-side handoff, not model-side choice.** No new tool and no
   registry block. When a turn crosses a threshold (default: 12 tool calls or
   40k turn tokens), the harness:
   - names the existing agent that fits in the next tool result ("this is a
     gather: `search(mode='gather')` does it in one call"), the same pattern as
     the labkit hints;
   - where the match is unambiguous (several `search_user_docs` calls on one
     upload, a compile_latex retry loop), may make that call itself.
4. **Escalate (optional, later).** An agent call can name a model. When
   `LLM_ESCALATE_URL` is set and the agent's own check fails (`outcome`,
   `verify_level`), the same call is rerun on the bigger model. This needs
   per-call model plumbing, since every call site reads the global
   `VLLM_MODEL_NAME` today. The `llm-failover` proxy switches only when the
   backend is down, so it is not this path. Without the setting, nothing
   changes.

## Validation

All measurement is on Sage-A1.5. A change ships only if the small model is
no worse.

| What | Check |
|---|---|
| Every phase | User-failure suite (111 x 3, rubric and mechanical) read at run level against the same-code noise (resolves about 8 passes), plus a targeted subset with more replicates; lab suite (S8 and the five new cases), the LitQA2 answer track |
| Phase 0 | The rebuild replay (fewer compactions); the `context_lost` slice |
| Phase 1 | Turn-start budget per persona, before and after; the regression suites above |
| Phase 2 | Share of turns over 45k and number of elided results, replayed on stored turns where possible |
| Phase 3 | A new long-task track: 20 to 30 cases built from the over-45k and call-cap turns in the user-failure store and reported chats, each scored on completion and grounding. With the agent extensions and handoff against without, paired. Lab turns through `compute` against the main loop on the lab suite |
| Escalation (if built) | The same long-task track with escalation on, reported separately, never in the small-model headline |

## Open questions (defaults taken unless you say otherwise)

| # | Question | Default |
|---|---|---|
| Q1 | Order: Phase 0 then 1 then 2 then 3, or start the agent extensions (Phase 3) early? | In order. 0 and 1 are cheap and grow every turn's room; the extensions are built on the leaner loop |
| Q2 | Tool-loop generation reserve (Phase 1.1) | 4096 in the loop, the full 16k for the answer step |
| Q3 | Should the persona diet move rules into hints and tool results? | Yes, one domain at a time, each measured |
| Q4 | Pasted-document threshold (Phase 2.3) | 8k tokens |
| Q5 | Which agent extensions come first? | `source` on uploads, then `search` gather; the `compute` LaTeX and labkit targets second |
| Q6 | Handoff thresholds, and should the harness make the call itself or only name the agent? | 12 tool calls or 40k turn tokens; name the agent always, call it itself only for the two unambiguous patterns |
| Q7 | Build the escalate plumbing now or later? | Later: after Phase 3 shows which agent calls fail on the small model |
| Q8 | Where should an inner loop's transcript live? | Agent trace JSONL (existing), shown as a collapsible step in the UI later |

## Future discussion: tool or agent (raised 2026-11-28, before Phase 3)

Not decided; to be discussed with the user before Phase 3 is built.

- **Tool or agent.** When should a capability be a tool the main loop
  calls, and when an agent with its own context and loop? `compute` is
  an agent (code, run, up to 3 repairs) but is called 5 times in 2927
  turns, while the model does the same work itself with `run_python`.
- **More agents the model can hand work to?** Which special tasks
  would gain from their own context (LaTeX documents, lab analysis,
  long literature gathers, upload reading), and which are better left
  in the main loop.
- **How to design them.** Who decides the handoff (the model, the
  harness, or both); what an agent receives (a brief, handles, not the
  history) and returns (a short result plus ids); how its tools and
  turn budget are bounded; how it is traced and shown in the UI; how
  each is measured against the main loop. The retired `invoke_agent`
  (2026-10: rarely picked, overlapped the other tools, cost prefill)
  is the case any new design must avoid.
- **Phase 1.3 consequence.** `compute` stays in the main tool list
  until this is settled; only rarely used plain tools are deferred.
