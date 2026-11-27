# SMALL-CONTEXT-HARNESS: a harness that works on the small model (plan)

Status: PLAN 2026-11-27, awaits "proceed". Nothing built.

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

## Phase 3: workers with their own context (the orchestrator)

For tasks that need many steps over bulky material, give the work to a
worker. A worker runs its own tool loop in a fresh context and returns a
compact result. The main model plans, delegates and synthesises.

What exists:
- **Fat tools:** `source`, `search` and `compute` are one-shot agents with
  their own model calls and no loop.
- **Deep Research** is a detached long-running agent.
- **The old `invoke_agent`** sub-loop was retired. No code remains.
- **Reusable parts:** `_stream_vllm_once`, `_run_tool_calls`,
  `_fit_prompt_for_call`, tool scoping through `only_tools`, usage records,
  `AgentTrace`, SSE progress and `plan_store`.

What to build:
1. **One worker loop, not N agent types.** `run_worker(task, tools, budget,
   returns)` runs the existing loop functions with its own message list. It
   has:
   - a short worker system prompt (no persona, no ambient blocks);
   - a tool subset;
   - a call cap and a token cap;
   - a typed return: an envelope like `source`'s, plus handles to artifacts
     and data.

   The worker's transcript never enters the main context. It is kept in the
   trace for inspection.
2. **A `delegate` tool for the main model**, with a few named task types.
   Each type is a worker prompt, a tool subset and a return schema. The first
   ones come from what the measurement and failures show:
   - **literature gather:** many searches and reads, which returns a ranked,
     deduplicated source list with ledger ids. This is the 105-entry
     citation list that exhausted a turn in reported chat 872eddba.
   - **document read:** answer questions over a long upload or paste, and
     return quotes with locations.
   - **compile and fix:** a LaTeX or code compile-repair loop, which returns
     the final artifact id and the remaining errors. compile_latex is the
     fifth-largest result producer and a large argument producer.
   - **data analysis:** a labkit analysis on an uploaded file, which
     returns the numbers, `results.json` and figures. It runs the lab work in
     a context free of chat history.
3. **When to delegate:** the main model decides, guided by the router's
   profile and a short rule in the persona. There is no LLM classifier,
   which keeps the small-model cost at zero. A harness guard delegates
   automatically when a turn crosses a threshold (default: 12 tool calls or
   40k tokens in the turn) and the work so far matches a task type.
4. **Escalate (optional).** Each task type can name a model. When
   `LLM_ESCALATE_URL` is set and a worker fails its check, the same task is
   rerun on the bigger model. This needs per-call model plumbing, since every
   call site reads the global `VLLM_MODEL_NAME` today. Without the setting,
   nothing changes.

## Validation

All measurement is on Sage-A1.5. A change ships only if the small model is
no worse.

| What | Check |
|---|---|
| Every phase | User-failure suite (111 x 3, rubric and mechanical), lab suite (S8 and the five new cases), the LitQA2 answer track |
| Phase 0 | The rebuild replay (fewer compactions); the `context_lost` slice |
| Phase 1 | Turn-start budget per persona, before and after; the regression suites above |
| Phase 2 | Share of turns over 45k and number of elided results, replayed on stored turns where possible |
| Phase 3 | A new long-task track: 20 to 30 cases built from the over-45k and call-cap turns in the user-failure store and reported chats, each scored on completion and grounding. Worker against no-worker, paired |
| Escalation (if built) | The same long-task track with escalation on, reported separately, never in the small-model headline |

## Open questions (defaults taken unless you say otherwise)

| # | Question | Default |
|---|---|---|
| Q1 | Order: Phase 0 then 1 then 2 then 3, or start the worker (Phase 3) early? | In order. 0 and 1 are cheap and grow every turn's room; workers are built on the leaner loop |
| Q2 | Tool-loop generation reserve (Phase 1.1) | 4096 in the loop, the full 16k for the answer step |
| Q3 | Should the persona diet move rules into hints and tool results? | Yes, one domain at a time, each measured |
| Q4 | Pasted-document threshold (Phase 2.3) | 8k tokens |
| Q5 | First worker task types | literature gather and document read first; compile-fix and data analysis second |
| Q6 | Auto-delegate guard thresholds | 12 tool calls or 40k turn tokens |
| Q7 | Build the escalate plumbing now or later? | Later: after Phase 3 shows which task types fail on the small model |
| Q8 | Where should a worker's transcript live? | Agent trace JSONL (existing), shown as a collapsible step in the UI later |
