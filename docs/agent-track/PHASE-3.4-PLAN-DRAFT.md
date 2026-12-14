### 3.4 Flash as orchestrator for chat: implementation and test plan (draft 2026-12-07, revised after review)

This plan puts the main chat loop's `orchestrator` role on Qwen3.8-Flash-Next (Basalt, served at 127.0.0.1:8202 as a SLURM test job). Workers stay on Sage-A1.5 (:8000). The switch is behind flags and set per routed profile.

- With every new flag unset, the Sage-only install sends the same requests as today. A test pins this: the request bodies and tool schemas built on the default mapping must equal today's. There are two named exceptions, each in its own commit. The first is the stream error-path fixes in 3.4a, which change no request body. The second is the stale tool-text fix before 3.4e, which is an intended change to the default schema.
- Every live step needs a "proceed" first. That covers the Basalt test job, sends to :8202 and the A/B runs.
- The Sage-only configuration stays the headline, as in 3.3.
- **This narrows the scope of the plan doc's 3.4, and the user decides whether that is acceptable.** The doc says `decides: harness` uses the 3.6 hand-offs. In this round arm A is today's harness, and the 3.6 hand-offs are not built (risk 5).

**What the code does today.** I opened each file below to check these.

- **Model choice is fixed per process.**
  - It is set once at import: `_ROLES = resolve_roles()` at backend/retrieval/llm_roles.py:154, read by `llm_for` (:157). Nothing varies by persona.
  - `resolve_roles` rejects any unknown `MUNIN_ROLE_*` variable unless it ends in `_API_KEY` (:129-133).
  - `Profile` (:55-66) already has `thinking_off()`, `effort()` and `budget()` (:72-83).
- **The main loop names the role in only four places:** chat_service.py:998 (forced clarification), :1092 (wrap-up retry), :1172 (forced required) and :1455 (the streaming call in `_stream_vllm_once`). No other module uses `"orchestrator"`, except chat_context.py:59 (`MAX_MODEL_LEN`).
- **`_openai_tools_schema` (chat_service.py:658-689) has four callers:**
  - :970 (forced clarification);
  - :1141 (forced required);
  - :1385 (the main stream);
  - :3089, which sizes the turn-start history budget for `assemble_context`.
- **The main loop sends the default backbone's settings, not the role's.**
  - Effort comes from `reasoning_effort_fields()` (chat_service.py:1429-1434, :1080).
  - The thinking budget comes from `thinking_budget_fields()` (:1452, :1089).
  - Sampling comes from `persona_module.sampling_params(persona)` (:2843), which reads `database.SAMPLING_PROFILE`. personas.py:450 already accepts a `profile=` argument.
  - `thinking_budget_fields` (database.py:234) only ever emits `thinking_token_budget`. Basalt ignores that key and takes `reasoning_budget_tokens` (Basalt serve/service.py:150-166). Nothing in backend emits that key today.
  - Without that key Basalt does not run unbounded. It applies its answer-room cap, `room = max_new - min(max(512, max_new//4), max_new//2)` (service.py:47-48, :170-186), so up to 12,288 thinking tokens at `max_tokens` 16384.
- **The forced helpers and the wrap-up retry are tight for a slower model.**
  - The forced helpers send sampling only, with no effort and no budget (chat_service.py:976-990, :1150-1166). Their timeout is 60 s (:996-997, :1170-1172), with caps of 2048 and 8000 tokens.
  - The wrap-up retry sends effort and budget, with a 120 s timeout and a 16,384-token cap (:1068-1092).
  - On Basalt with thinking on by default, the answer-room cap allows 1,536 thinking tokens at 2048 and 6,000 at 8000. At the bake-off decode rates of 56 tok/s on 2 streams and 33 on 4 (CLUSTER-RECONNECT-2026-11.md:396-397), that takes 27 to 182 s.
  - A ReadTimeout is an `httpx.RequestError`. `_post_json_once` retries it up to 5 times and then raises a transient error (vllm_client.py:161-255), so one slow helper can cost 5 x 60 s before it falls back.
- **Fallback is per call, never sticky.**
  - `_profiles` (vllm_client.py:74-77) tries the role's profile, then the default.
  - Each profile gets 5 foreground attempts (:53).
  - Streams fall back only before the first line (:278-290).
  - `_addressed` (:80-82) swaps only `model`, so a fallback would send Flash's fields to Sage.
  - The stream client has `timeout=None` (:301). An endpoint that accepts the connection and then queues never triggers the fallback.
  - A fallback leaves a log warning (:85-87) and a `munin_vllm_request_total{outcome="transport_error"}` count (:324, :353, :380). The counter has no role label.
- **The first-line peek commits on any line (vllm_client.py:335-356), and Basalt sends a line at once.**
  - Basalt yields a role-only chunk, `{"role": "assistant", "content": ""}`, before it calls `svc.run` (serve/api/openai.py:19-21).
  - While a request waits for a slot, Basalt writes `: keep-alive` comments (handler.py:179-181, service.py:1013-1019).
  - So the peek commits right away. `munin_vllm_request_duration_seconds`, observed at that line (vllm_client.py:364-366), would read close to zero for Flash, while for Sage it covers queue plus prefill.
- **Basalt reports a failure after the headers inside the stream.**
  - It sends a 200 stream line `data: {"error": ...}` followed by `[DONE]` (handler.py:234-249, :686-696).
  - `_stream_vllm_once` skips any chunk without `choices` (chat_service.py:1486-1502).
  - The turn then sees an empty accumulator and goes to the empty-response retry (:3220-3236) or "vLLM produced no output" (:3297). Nothing raises, and nothing falls back, because the peek already committed.
- **Basalt's context-overflow text is known, and the refit path misses it.**
  - Basalt's text is "request exceeds the context window: prompt (N tokens) + max tokens (M) exceeds the context (C) ..." or "... prompt (N tokens) leaves no room to answer ..." (serve/prompt.py:14-27).
  - `is_ctx_overflow` looks only for "maximum context length" (chat_context.py:701-703).
  - `_EXACT_PROMPT_TOKENS_RE` matches only "input length (N) exceeds" (:728).
  - So a Basalt overflow is a permanent 400 with no refit, and its raw text reaches the user (chat_service.py:1614-1615).
  - start-basalt.sh:153-167 does not enable Basalt's `fit-max-tokens`.
- **A transport drop mid-stream resends the request.** This is an existing bug; I found it by reading and did not run it.
  - A `ReadError` raised while chat_service iterates is thrown back into `_stream_once` at `yield _replay()` (vllm_client.py:367). It lands in `except httpx.RequestError` (:369), which emits `retrying`, POSTs again and yields a second time.
  - contextlib then raises "generator didn't stop after athrow()", and the user sees "vLLM streaming failed: ..." (chat_service.py:1617-1618).
- **Basalt queues rather than refusing.** It runs 4 slots (`parallel`, basalt.env) and queues the rest in an `AdmissionQueue`, where a later request that hits a cached prefix may overtake (serve/engine/slots.py:16-41). So overload never shows up as a 429 or 503.
- **Metrics have no role label.** They are labelled by purpose and outcome only (metrics.py:41-50). The main loop's purpose is the default `chat_turn` (chat_service.py:1369, called at :3237).
- **Usage cannot be split by model.**
  - The `done` event bills the turn to `primary_model(model_tally)` (chat_service.py:4216, usage_tracker.py:63-67), the model with the most calls. On a Flash-led turn, Sage's worker calls can outnumber Flash's.
  - `models` counts calls, not tokens (usage_tracker.py:55-60), and `usage_by_purpose` has no model split (:71-100).
  - `record_usage` already receives the model.
- **`decides` does not exist in code.** No tool description varies by model: `_openai_tools_schema` copies `spec["description"]` from `MCP_TOOLS` (mcp/schemas.py:66).
- **Which tools a profile sees.**
  - The visible set is `CORE_TOOLS` (schemas.py:30-64) plus the profile's `resident_tools` plus any tools unlocked during the turn (chat_service.py:673-675).
  - `web_fetch` is resident on chat and research (shared/personas/chat.json and research.json `params.resident_tools`), and not on code.
- **What `compute` does.** `compute` runs its generated code in the conversation's kernel. compute_agent.py calls `mcp.tools.sandbox.run_python` (:191, :215), whose docstring says "Run ``code`` in the conversation's kernel" (sandbox.py:271-272). It refuses ephemeral chats and shares the 120 s cap (sandbox.py:286-291). Its code is written by `compute_lead` from the spec alone.
- **The 3.6 hand-offs are not built.**
- **The window.**
  - `chat_context.MAX_MODEL_LEN` is one constant (chat_context.py:59).
  - Sage and Basalt both serve 65536 (sage-a1.5.env `VLLM_MAX_MODEL_LEN=65536`; basalt.env; docs/ops/CLUSTER-RECONNECT-2026-11.md:384).
  - `test_every_profile_serves_the_same_window` (tests/test_vllm_window_consistency.py:171) requires every `config/models/*.env` to agree, and its glob (:160-166) is not recursive.
- **Sage has 2 sequence slots** (`VLLM_MAX_NUM_SEQS_SINGLE=2`, sage-a1.5.env:47) and is shared with users.
- **Any `config/models/*.env` can be activated as the vLLM backbone.** `deploy.sh model activate` copies it to active-model.env (backend/deploy.sh:124-133). Basalt is not a vLLM model.

#### Slices, in build order

Each slice is one commit with its own hermetic tests. The full hermetic suite must pass after each one, in particular:
- tests/test_llm_roles.py
- tests/test_llm_fallback_status.py
- tests/test_tool_search.py
- tests/test_edit_python.py
- tests/test_chat_context_fit.py
- tests/test_vllm_window_consistency.py

**3.4a Stream error paths, for every backbone (no request body changes).**

- **No resend after commit.** In `_stream_once`, an exception thrown in at `yield _replay()` is re-raised: it is not retried and no `retrying` event is sent. chat_service's existing stream-error path then reports it.
- **In-band error chunks.**
  - In the vllm_client peek, a first data line that carries `error` raises a transient `VLLMRequestError`, so the retry and fallback run.
  - In the `_stream_vllm_once` parser (chat_service.py:1486), a chunk with `error` after commit raises `VLLMRequestError` with that message. It is not skipped.
- **Overflow matchers.**
  - `is_ctx_overflow` also matches "exceeds the context window".
  - `parse_exact_prompt_tokens` also reads "prompt (N tokens)". Basalt computes that figure from the tokenized prompt (prompt.py:14-27), so it is a measured value.
- **Tests:**
  - a mock stream that raises `ReadError` after commit gives one POST and one error, with no `retrying` event;
  - a canned Basalt error stream before any delta falls back; after a delta, it ends the turn with an error rather than an empty result;
  - both Basalt overflow texts are recognised, and the measured figure is parsed;
  - the vLLM texts behave as today.

**3.4b Role profiles that carry their own budget field.**

- **Profile.**
  - Add `budget_field: str = "thinking_token_budget"` to `Profile` (llm_roles.py:55-66).
  - `profile_from` (:106-121) reads `LLM_THINKING_BUDGET_FIELD` from the profile. It accepts only `thinking_token_budget` or `reasoning_budget_tokens`; anything else fails at import.
  - `Profile.budget` (:80-83) emits that key.
  - `database.thinking_budget_fields` (database.py:234) gains a `field=` argument whose default is today's key.
  - Add an optional `decode_tok_s: float = 0` (`LLM_DECODE_TOK_S`), the slowest decode rate to plan for. 3.4d uses it to scale timeouts; 0 means today's fixed timeouts.
- **Where role-only profiles live.**
  - New variable `MUNIN_ROLE_PROFILES_PATH`, defaulting to `<MUNIN_CONFIG_DIR>/roles` (model_facts.py:30).
  - `resolve_roles` (llm_roles.py:144) looks there first, then in `model_facts.PROFILES_DIR` (model_facts.py:67).
  - The reason for a separate directory: a profile under `config/models/` can be activated as the vLLM backbone by `deploy.sh model activate` (deploy.sh:124-133), and Basalt is not a vLLM model. It also stays out of the backbone listing (model_facts.py:308).
  - `model_facts.catalog()` (:299-321) also reads the roles directory, so the usage summary and cite text can describe Flash if it answered.
- **New file `backend/config/roles/qwen3.8-flash-next.env`:**
  - `MODEL_NAME=qwen3.8-flash-next`
  - `VLLM_MAX_MODEL_LEN=65536`
  - `LLM_THINKING_MODE=enable_thinking`
  - `LLM_REASONING_EFFORT=medium`
  - `LLM_THINKING_BUDGET=8192`
  - `LLM_THINKING_BUDGET_FIELD=reasoning_budget_tokens`
  - `LLM_DECODE_TOK_S=30`
  - `SAMPLING_DEFAULT` and `SAMPLING_CODE`: copy them from the model pack's own `general.sampling.*` defaults, which Basalt uses for any field a request leaves out (serve/config.py:386-400; serve/engine/modelfile.py). Read the metadata read-only before C1. If the pack has none, use the Flash-Next model card. Do not copy them from qwen3.8-27b.env without checking.
  - Display facts to match the other profiles.
- **Tests** (test_llm_roles.py):
  - the default profile still emits `thinking_token_budget`;
  - a profile with the new field emits only `reasoning_budget_tokens`, capped at half of `max_tokens`;
  - a bad field value fails at resolve;
  - the roles directory wins over the models directory;
  - the backbone listing leaves out `config/roles/` profiles, and `catalog()` includes them.

**3.4c Orchestrator chosen per routed profile, with bodies shaped by the turn's profile (one commit).**

If the holder shipped without shaping, a mapped Flash would get Sage's sampling and effort. So the holder and the shaping go in one commit.

- **New role settings.**
  - Generalise the stray-variable check (llm_roles.py:129-133). `_API_KEY` stays allowed on every role. `_PERSONAS`, `_DECIDES`, `_MAX_INFLIGHT`, `_QUEUE_S`, `_TTFT_S`, `_ATTEMPTS` and `_COOLDOWN_S` are allowed on `ORCHESTRATOR` only. Any other suffix, or one of these on another role (for example `MUNIN_ROLE_DR_LEAD_PERSONAS`), fails at import.
  - `MUNIN_ROLE_ORCHESTRATOR_PERSONAS`:
    - a comma list of routed profile ids (`chat`, `code`, `research`);
    - it scopes both the mapping and `_DECIDES`;
    - unset means every routed profile, which matches what `MUNIN_ROLE_ORCHESTRATOR` alone does since 3.0;
    - ids are checked against the loaded personas at startup, next to the role banner (main.py:4557), and an unknown id stops the boot.
  - `MUNIN_ROLE_ORCHESTRATOR_DECIDES`:
    - `harness` (default) or `model`;
    - it does not depend on the mapping, so "Sage plus model descriptions" is a valid control;
    - the capacity settings (3.4d) are inert while `MUNIN_ROLE_ORCHESTRATOR` is unset.
- **A per-turn holder.**
  - Add a `TurnModel` dataclass to llm_roles with these fields: profile, decides, calls, fallbacks, reason, downgraded.
  - Add a ContextVar `current_turn_model` next to it.
  - Add `orchestrator_for(persona_id) -> TurnModel`. It returns the mapped profile when the routed profile is in the set and the breaker (3.4d) is closed; otherwise the default.
  - With no holder bound (hermetic tests, background helpers, future callers), `_profiles("orchestrator")` returns exactly what it returns today: the process-wide mapping, then the default.
  - The holder is mutated in place, so a downgrade made inside `vllm_client` is seen by the rest of the turn's async generator.
- **Setting it.**
  - Set the holder in `stream_chat_completion` right after routing, at chat_service.py:2777 (`current_persona.set(persona_id)`), keyed on the routed `persona_id`.
  - The `routing` SSE event (:2781-2786) gains `orchestrator` (slug) and `decides`.
- **Reading it.**
  - `vllm_client._profiles` (vllm_client.py:74) reads the holder for `role == "orchestrator"` only.
  - Worker, `dr_lead`, `compute_lead` and `repair` calls made inside the same turn are unaffected.
- **A `shape` hook.**
  - `vllm_post_stream` and `vllm_post_json` (vllm_client.py:257, :161) take an optional `shape: Callable[[Profile], dict]`.
  - For each profile tried, the body is the base body with the shaped keys of every candidate profile removed, plus `shape(prof)`, plus `model`.
  - Removal and merge are nested for `chat_template_kwargs`: only the keys the shapes own (`enable_thinking`, `reasoning_effort` and the like) are removed, so a persona's passthrough keys survive.
  - Without `shape`, behaviour is byte-identical to today.
- **What the main loop passes.**
  - The main stream (`_stream_vllm_once`, chat_service.py:1399-1455) and the wrap-up retry (:1068-1092) pass `shape = sampling_params(persona, profile=prof.sampling)` plus `prof.effort()` plus `prof.budget(max_tokens)`. These replace the direct `reasoning_effort_fields()` and `thinking_budget_fields()` calls at :1429-1434, :1452, :1080-1085 and :1089.
  - The budget is still re-applied on every refit attempt (:1446-1452).
  - The forced helpers (:976-990, :1150-1166) send sampling only on the default profile, as today. On a mapped profile they send the profile's sampling plus `prof.thinking_off()`, because they only repair format and need no thinking trace.
  - `sampling` at turn start (:2843) takes the turn profile's sampling.
- **`decides` holds for the whole turn.**
  - All four `_openai_tools_schema` callers (:970, :1141, :1385 and :3089) pass the holder's `decides`. That includes :3089, so the turn-start history budget is sized with the schema the turn actually sends.
  - A downgrade does not change `decides`. A main-loop call that falls back to Sage therefore sees the `decides=model` texts. This is recorded in `done.orchestrator`, and it keeps the schema the history was sized for.
- **Sticky downgrade.** When a call falls back, `vllm_client` sets `downgraded`, `reason` and `fallbacks` on the holder and points it at the default profile. The rest of the turn then runs on Sage, so no turn alternates models.
- **Window.**
  - `chat_context.MAX_MODEL_LEN` (chat_context.py:59) becomes the minimum of the default window and the orchestrator role's window, so a mid-turn fallback always fits.
  - Today both are 65536, so the value does not change.
- **`/api/system`** (main.py:700) gains `roles` (slug and model only, no URLs) plus the orchestrator personas and decides setting. The eval runners stamp these.
- **Tests:**
  - routing:
    - a persona in the set gets the mapped profile, a persona outside it gets the default, and an unset set means all;
    - two concurrent turns keep separate holders;
    - no bound holder gives today's `_profiles` result;
  - configuration:
    - an unknown suffix, an orchestrator-only suffix on another role, or a bad decides value fails;
    - the routing event carries the new fields;
  - default bodies: on the default mapping, the bodies built by `_stream_vllm_once` and the three helpers (with a fake `vllm_post_stream` / `vllm_post_json`) equal, as dicts, the bodies built before this slice. Snapshot them for each of chat, code and research;
  - Flash bodies:
    - the Flash body has `reasoning_budget_tokens` and `chat_template_kwargs.reasoning_effort`, and no `thinking_token_budget`;
    - a persona passthrough key in `chat_template_kwargs` survives;
    - the forced helpers' Flash body has `enable_thinking: false`;
  - fallback: the fallback body to Sage has Sage's `thinking_token_budget` and no `reasoning_effort` (Sage's template has none, sage-a1.5.env:51-53). After one fallback, the next call of the turn goes straight to the default;
  - window: `MAX_MODEL_LEN` is the minimum when the windows differ.

**3.4d Overload guard, first-token deadline, timeouts and breaker.**

All settings apply only to a non-default orchestrator profile. The default path never touches the gate.

- **Admission gate.**
  - A process-wide `asyncio.Semaphore` per mapped endpoint URL, sized by `MUNIN_ROLE_ORCHESTRATOR_MAX_INFLIGHT` (default 4, Basalt's slot count).
  - It is held for the whole call, decode included.
  - If no slot frees within `MUNIN_ROLE_ORCHESTRATOR_QUEUE_S` (default 2), the call goes to the default backbone at once, with reason `busy`. This keeps requests out of Basalt's queue.
  - It counts only this process's calls.
- **First-token deadline.**
  - For a mapped profile, the peek in `_stream_once` (vllm_client.py:335-356) always waits for the first data chunk with a non-empty `content`, `reasoning_content` or `tool_calls` delta, or with `error`.
  - It skips comment lines, blank lines and role-only chunks, buffers them, and replays them after commit.
  - The wait is under `asyncio.wait_for(MUNIN_ROLE_ORCHESTRATOR_TTFT_S)` (default 60). When it expires, the stream is closed, which frees Basalt's queue entry. A transient `VLLMRequestError` is raised and the existing fallback runs, with reason `ttft`.
  - The default profile keeps today's first-line peek.
  - After commit there is still no read timeout and no fallback, because a fallback would double-emit.
- **Non-streaming calls on a mapped profile.**
  - The timeout is the larger of today's value and `30 + max_tokens / decode_tok_s`. For Flash at 30 tok/s that is about 98 s at 2048, 297 s at 8000 and 576 s at 16384.
  - A ReadTimeout is not retried. It falls back at once with reason `slow`.
- **Fewer retries.**
  - `MUNIN_ROLE_ORCHESTRATOR_ATTEMPTS` (default 2) replaces `MAX_ATTEMPTS_FOREGROUND` (5) for the mapped profile.
  - No `retrying` SSE events are sent for it (`_emit_retrying`, :124).
  - Reasons are `transport` or `status`.
- **Breaker.**
  - After a `ttft`, `transport` or `status` fallback, the mapped profile is marked down for `MUNIN_ROLE_ORCHESTRATOR_COOLDOWN_S` (default 60).
  - While it is down, `orchestrator_for` returns the default with reason `breaker`.
  - The first turn after the cooldown tries Flash again.
  - `busy` and `slow` do not open the breaker.
- **Counting.**
  - New counter `munin_llm_role_fallback_total{role,slug,reason}`. The reason is one of `busy`, `ttft`, `slow`, `transport`, `status`, `breaker` or `midstream`.
  - New gauge `munin_llm_role_inflight{slug}`.
  - New histogram `munin_llm_first_token_seconds{role,slug}`, observed in the `_stream_vllm_once` parser at the first non-empty delta for every stream, the default included. This is a metric only, and it does not change the body.
  - The `done` event (chat_service.py:4209-4229) gains `orchestrator: {slug, model, decides, calls, fallbacks, reason, downgraded}` and `usage_by_model`, a per-model token tally kept by `record_usage`.
  - A failure after commit, including a Basalt in-band error (3.4a), ends the turn with an error. chat_service's stream-error path counts it as `midstream`.
- **Tests** (httpx MockTransport, as in test_llm_roles.py `_Client`):
  - deadline:
    - a stream that sends a role chunk and keep-alives and then stalls falls back after the deadline;
    - the buffered role chunk is replayed when a delta does arrive;
  - gate: with the gate full, the mapped endpoint is never contacted; the default mapping never creates a gate;
  - retries and timeouts:
    - two 503s fall back with no `retrying` events;
    - a non-streaming ReadTimeout falls back once with `slow` and leaves the breaker closed;
  - breaker: an open breaker skips the mapped profile, and the profile is tried again after the cooldown;
  - counting:
    - the counter increments once per fallback with the right reason;
    - `usage_by_model` splits a mixed turn.

**3.4e `decides: model` tool descriptions.**

- **A separate commit before 3.4e, an intended change to the default schema, visible to Sage.**
  - Fix `tool_search`'s list of core tools (schemas.py:1213-1216). It should name `search`, `source`, `compute`, `web_search` and `run_python`. Today it names "paper/web search", but paper_search left core on 2026-08-27 (schemas.py:30-44).
  - Fix `llm_summarize`'s "Qwen3-30B" (schemas.py:162).
  - Run a mechanical userfail pass (24 cases, `--no-egress`) before deploying it. The 3.4c and 3.4e snapshots are taken after this commit. Both arms share the image, so the fix does not confound A versus B.
- **Mechanism.**
  - Add an optional `description_model` next to `description` for `source` (schemas.py:202), `search` (:236), `compute` (:277), `run_python` (:953), `web_search` (:67), `web_fetch` (:183) and `tool_search` (:1210).
  - `inputSchema` stays identical, so the import-time validation (mcp/executor.py:43-56) is untouched.
  - `_openai_tools_schema(persona, decides="harness")` (chat_service.py:658) uses `description_model` when `decides == "model"` and it is present.
- **Content.** Each text covers:
  - cost and latency;
  - that reads and the evidence judge run on the small worker model, so `read=0` plus a targeted `source(qa)` is an option;
  - the result shape and the abstain signal;
  - when not to use the tool: a known DOI or URL; an upload, which goes to `search_user_docs`; an exhaustive review, which belongs in Deep Research and stays user-started;
  - an explicit `compute` versus `run_python` rule:
    - `compute` hands code-writing to the small model, which sees only the spec;
    - it runs in the same conversation kernel with the same 120 s cap;
    - it carries provenance from `source(extract)`;
    - it is unavailable in ephemeral chats;
    - `run_python` is for code the orchestrator writes itself, interactively, with uploads and the kernel's existing state;
  - for `web_search` and `web_fetch`: a hit that is a paper goes to `source`, and `web_fetch`'s summary is made by the worker model, so it is lossy for exact values.
- **Schema size.**
  - The largest live schema today is 7,289 tokens (code), per the comment at chat_context.py:83-85. `DEFAULT_SCHEMA_TOKENS` is 7300.
  - Chat and research see all 7 tools (`web_fetch` is resident), and code sees 6.
  - Target 120 to 200 extra tokens per tool, so at most 1,400 per profile. A test bounds the growth to 1,500 tokens per profile.
  - Measure each profile's `decides=model` schema with `chat_context.tools_schema_tokens`. Arm B sets `VLLM_DEFAULT_SCHEMA_TOKENS` to the largest measured value.
- **Tests:**
  - with `decides="harness"`, the schema for each profile equals a snapshot taken after the text-fix commit, byte-identical once serialised;
  - with `decides="model"`, only descriptions differ (same names, order and parameters);
  - test_edit_python.py:330-335 still holds for the harness text, and a twin test holds for `description_model`;
  - test_tool_search.py stays green.

**3.4f Runner instrumentation (benchmarks only).**

- **userfail.**
  - `LabClient.turn` (benchmarks/munin_bench/labanalysis/client.py:63-109) records on the TurnRecord:
    - from `routing`: profile, method and orchestrator;
    - from `done`: `usage`, `usage_by_purpose`, `usage_by_model`, `models`, `terminal_reason` and `orchestrator`.
  - `stamps` (userfail/run.py:60-79) records the arm's container image through a new `--container` flag. Today `retrieval_image` (:51-57) always inspects `munin-retrieval`. It also records the `roles` block from `/api/system`.
  - `run` gains `--wait-url`, reusing `wait_backbone` from deep_research/ab.py:51.
  - `run` also gains a quiet window, default 01:30 to 06:00. No case starts inside it.
  - A case whose wall interval overlaps the 02:00 to 06:00 Sage stop is recorded as an infrastructure error. `INFRA_ERRORS` (run.py:40-48) covers only transport exceptions, so this needs an explicit flag. Resume then reruns the case, and it is left out of the rates.
- **LitQA2.**
  - `_agentic_one` (ablation/run_arm.py:138-210) captures `done` and `routing`. It fills `prompt_tokens` and `completion_tokens`, which are `None` today (:208), and records models, `usage_by_model` and the orchestrator block.
  - On the deadline it reads the stream id from the SSE `id:` field (`<stream_id>-<seq>`, main.py:1882) and calls `POST /api/chat/completions/{stream_id}/cancel` (main.py:1941). A turn closed without a cancel goes on running in the background (main.py:1837-1858, stream_registry.py:63-65). The runner counts cancels.
- **New `ablation/pair.py <tagA...> <tagB...>`.**
  - Primary: per-question mean accuracy across each arm's replicates, with a paired bootstrap over questions (`paired_bootstrap`, metrics/bootstrap.py:21). It reports the delta, its 95% CI and p.
  - It also reports McNemar (`mcnemar_p`, userfail/run.py:287) within each replicate pair (r1 against r1, r2 against r2), abstain rate, precision of attempted answers and deadline hits per arm.
  - Sensitivity: the same analysis with pairs dropped where either arm hit the deadline.
- **Tests:**
  - parse a canned SSE stream with `routing`, `done` and `id:` lines;
  - pair compare on toy tags;
  - the quiet window and the overlap flag on fixed clocks.

**3.4g Capacity load script.**

- New `backend/benchmarks/munin_bench/capacity/orch_load.py`. It sends main-loop-shaped streams straight to Basalt.
- It reads the key from the key file and never prints it, and it sends nothing to :8000.
- It times each stream to the first SSE line and to the first non-empty delta separately, and records `usage.prompt_tokens_details.cached_tokens` (serve/api/openai.py:52-55).
- The capacity section below gives the procedure. Test: the request builder on a dry run only.

#### Capacity check and overload behaviour

This runs after 3.4a to 3.4g are built, the Basalt test job is up and the user has said proceed.

**C1, synthetic, Basalt only (about 1 h).**

- **Requests.**
  - Prompts of 8k, 24k and 40k tokens. Each is synthetic filler plus the real `decides=model` tool schema, so together they bracket the 64k window less the 16k output reserve.
  - Each "turn" is 6 calls that grow a shared prefix by about 2k tokens per call. Prefix reuse is per slot, and a request that hits a cached prefix may overtake in the queue (slots.py:16-41), so cache hits are recorded, not assumed.
  - Streaming, thinking on, `reasoning_budget_tokens` 8192, `max_tokens` 16384.
- **Load steps.**
  - 1, 2, 3 and 4 turns, started 20 s apart so that prefills do not all coincide.
  - Then one new cold 40k turn joining 3 turns that are decoding.
  - Then 6 turns, to watch Basalt queue.
  - The engine is set to 4 slots.
- **Measure:**
  - time to the first SSE line and to the first non-empty delta, separately;
  - per-stream and total decode tokens/s;
  - cached tokens per call;
  - errors, in-band error chunks and engine restarts;
  - the job's peak RSS against its 80G cgroup (the bake-off peak was 77.3 GiB, CLUSTER-RECONNECT-2026-11.md:401);
  - whether `reasoning_budget_tokens` caps the trace;
  - one deliberately over-window prompt, to confirm the 3.4a matchers against Basalt's live text;
  - the prompt tokens Basalt reports against the local count.
- **Bake-off reference:**
  - decode 92 tokens/s on 1 stream, 56 each on 2, 33 each on 4;
  - prefill 4.0k tokens/s at 8k and 7.3k tokens/s at 32k (CLUSTER-RECONNECT-2026-11.md:394-398).
  - At 7.3k tok/s, four simultaneous cold 40k prefills would push the last start past 20 s, which is why the starts are staggered.

**C2, end to end on arm B (about 1.5 h).**

- 10 userfail cases (4 from T1, 4 from T2, 2 mechanical) with `--no-egress`, at `--workers` 1, then 2. Then 10 LitQA2 questions at concurrency 1.
- Sage carries only arm B's worker calls, never more than 2 eval chats at once.
- Read from the arm's `/metrics`:
  - `munin_llm_first_token_seconds{role="orchestrator"}`;
  - the fallback counter;
  - `done.orchestrator` per turn.
- One short run with `MAX_INFLIGHT=1` at workers 2 checks the gate live. Excess calls must show up as `busy` fallbacks, and those turns must finish on Sage. This puts a few main-loop calls on Sage, so keep it to 4 cases.

**Pass criteria. Proposed; the user decides.**

- **C1:**
  - with 4 staggered turns, first-delta p95 of 5 s or less on a warm prefix;
  - a cold 40k turn joining 3 decoding turns gets its first delta in 15 s or less;
  - per-stream decode at least 30 tokens/s at 4 turns;
  - zero 5xx, connection errors or in-band errors, and no engine restart;
  - peak RSS under 76 GiB. Otherwise set the engine to 3 slots and rerun.
- **C2 at the chosen worker count:**
  - zero `ttft`, `slow`, `transport` or `status` fallbacks;
  - per-call p90 first-delta time no more than 2 times the workers-1 value;
  - median case wall time no more than 2 times the Sage arm's 117 s;
  - no background 1800 s cap hit (stream_registry.py:64).
- **Gate run:** every excess call counted as `busy`, and no turn errors.
- **Settings.**
  - `MAX_INFLIGHT` is the largest C1 concurrency that passes.
  - `TTFT_S` is the larger of 30 s and 2 times the C1 p99 first-delta time at that concurrency.
  - The A/B runs 1 worker per arm (see Test design), so it never loads Flash past 2 concurrent main loops. C1 is what sizes Flash for production use.

**Overload fallback, summarised.**

- **Triggers:**
  - no free slot within `QUEUE_S` (`busy`);
  - no first delta within `TTFT_S` (`ttft`);
  - a non-streaming read past the scaled timeout (`slow`);
  - a connection error, a 429/5xx or an in-band error before the first delta, after `ATTEMPTS` (`transport` or `status`);
  - breaker open (`breaker`).
- **Scope.**
  - Decided per call before the first delta.
  - Sticky for the rest of the turn once it fires.
  - Sticky across turns for `COOLDOWN_S` after `ttft`, `transport` or `status`.
- **Counted in:**
  - `munin_llm_role_fallback_total{role,slug,reason}`;
  - `done.orchestrator.fallbacks` and `reason`;
  - the existing log warning.
- After commit there is no fallback. The turn errors, and the error is counted as `midstream`.

#### Test design

- **Setup.**
  - One test image, `munin-retrieval:o34-test`. Never retag `munin-retrieval:latest` or `munin-sandbox:latest`.
  - Two containers started by hand, on :8086 and :8087. Never `docker compose up` or `down` from the repo.
  - Arm B reaches Basalt through the forwarder 172.17.0.1:8001 to 127.0.0.1:8202, as in 3.3, because containers can only reach :8000 and :8001.
  - Compose passes neither `MUNIN_ROLE_ORCHESTRATOR_API_KEY` nor the profile path (backend/docker/docker-compose.yml:347-351), so the arm sets them and the new 3.4 flags itself.
  - The key goes in through a mode 0600 `--env-file` in the scratchpad, or as `-e MUNIN_ROLE_ORCHESTRATOR_API_KEY` with the value inherited from the environment. It never appears in the docker command line, which is the reason basalt-serve.py exists. `docker inspect` still shows it to docker-group accounts, which are root-equivalent.
  - The roles directory is mounted read-only.
  - Basalt runs on `gpu:batch` as a test job under the personal key, so the eval vLLM instance is down for the duration, as in 3.3.
  - start-basalt.sh:7 is now `--time=UNLIMITED`. Set `--time` explicitly at sbatch for each block (:36-52).
- **Arms.**
  - **A, Sage orchestrator:** default mapping, `decides=harness`.
  - **B, Flash orchestrator:**
    - `MUNIN_ROLE_ORCHESTRATOR=qwen3.8-flash-next@http://172.17.0.1:8001`
    - `MUNIN_ROLE_ORCHESTRATOR_PERSONAS` unset (every routed profile)
    - `MUNIN_ROLE_ORCHESTRATOR_DECIDES=model`
    - workers, `dr_lead`, `compute_lead` and `repair` on Sage
    - capacity settings from C1 and C2.
  - **C, optional:** Flash with `decides=harness`, on T1 and T2 only, and only if B differs from A. It separates the model from the descriptions.
  - Arm B covers every routed profile because userfail auto-routes (`LabClient(persona="munin")`, userfail/run.py:93). Results by routed profile are descriptive only.
- **Primary measures, pre-registered, with a Holm correction across the two:**
  1. Full-suite userfail pass count, run level, against `scorecards/userfail/noise_reference.json`. Use the default, not `--no-noise`, which drops the batch term (run.py:407-431).
  2. LitQA2 agentic accuracy, per-question mean over 2 replicates per arm, with a paired bootstrap (`ablation/pair.py`).

  The smaller p must be below 0.025 and the larger below 0.05 for both to count. Every other number is secondary or descriptive.
- **Userfail, full suite.**
  - 111 cases, 3 replicates per arm, `--no-egress`, workers 1 per arm. Both arms run at once and replicates run one after another.
  - Secondary measures at run level: mechanical, rubric and criteria.
  - Detectable effect at 3 against 3: about 8.4 passes of 111 and about 3 of 24 mechanical.
  - The reference contains only Sage runs at workers 2, so B's own replicate spread is reported as well.
  - Case lists are for reading only. Case-level p values are invalid.
- **Targeted subsets, descriptive only.** 3 replicates per arm, `--no-egress`, reported with own-replicate spread and labelled as having no batch term. The 2026-12-02 A/A showed identical code 4.3 passes apart, so no subset result decides anything.
  - **T1 code-38:** the 3.2 set. Under Flash, Flash writes the `run_python` code.
  - **T2 research-20:** `source` called 6 or more times in the 2026-12-02 A/A, and the case passed in some runs but not all.
  - **Mechanical-24:** read from the full-suite runs.
- **LitQA2 through the research persona.**
  - Command: `python -m munin_bench.ablation.run_arm --arm agentic --n 199 --base-url <arm> --tag <tag> --concurrency 1 --deadline 1800`.
  - It posts `persona: "research"`, a pin the router can still override (run_arm.py:140). Egress is off through the `X-Munin-Egress` default (:148).
  - The deadline is 1800 s in both arms, so that the slower arm is not scored down for a harness limit (run_arm.py:130-135, :160-162). Deadline hits are cancelled through the API and reported per arm, with a sensitivity analysis that drops pairs where either arm hit the deadline.
  - 2 replicates per arm.
  - Measures: accuracy, abstain rate, precision of attempted answers, and the paired delta with its CI.
  - Power: the encoder migration's +0.075 at p=0.028 on 199 questions implies an se of about 0.034, so the 95% CI is about plus or minus 6.7 points. The non-inferiority margin is therefore 7 points; a 3-point margin cannot be met at this n.
  - The 2026-11-13 agentic 0.749 is context only, not a control.
  - Never run at the same time as userfail.
- **Concurrency on shared Sage.**
  - At most 2 eval chats at once across all tracks: 1 per arm for userfail, and concurrency 1 per arm for LitQA2. That matches Sage's 2 sequence slots.
  - If users report slowness, drop to the 3.3 pattern: one chat at a time, with the arms alternating per case.
  - No DR jobs during the test.
  - The arms do not see the same Sage conditions. Arm A's main loop queues behind its own worker calls and arm B's, while arm B's main loop does not touch Sage. This is part of what is being compared, as it would be in production, and it is reported, not corrected.
  - Use `--wait-url` and the quiet window across the nightly 02:00 to 06:00 stop.
  - Check that the Basalt job is up before each replicate and resubmit it between blocks.
- **Wall time. These are estimates; C2 gives the Flash factor.**
  - C1 plus C2: about 2.5 h.
  - Full suite: A about 17 h for 3 replicates at 1 worker (8.5 h at 2 workers); B 1.3 to 2 times that (22 to 34 h). The arms run in parallel.
  - T1: A about 4.5 h per replicate at 1 worker; 3 replicates take 13 h for A and 18 to 27 h for B.
  - T2: 4 to 12 h.
  - LitQA2: A about 7.5 h for 2 replicates at concurrency 1; B 10 to 15 h.
  - Total about 6 to 8 calendar days with nightly gaps and job resubmits. If that is too long, drop T2 first, then cut T1 to 2 replicates.
  - Judge cost about $10 for the 6 full runs, and roughly $8 to $12 more for the subsets (extrapolated from the 2026-12-02 re-judge).
- **Guards, per arm and per case:**
  - orchestrator fallbacks by reason (`done.orchestrator`, the counter, the log);
  - any `claude` model in `done.models` (failover contamination);
  - tokens by model (`usage_by_model`) and by purpose;
  - turn wall time and per-call first-delta time;
  - `terminal_reason` counts (`max_turns`, `context_full`), background-cap hits and LitQA2 deadline cancels;
  - how often the forced-retry heuristics fire (forced clarification, forced required, wrap-up retry);
  - tool calls per case, and use of `search`, `source`, `compute`, `run_python` and `web_fetch`, which shows what `decides=model` changed;
  - routed-profile mix;
  - infra errors and quiet-window overlaps;
  - LitQA2 unparseable answers.
- **Analysis is intention to treat.**
  - Every case counts in its own arm, including B cases that fell back to Sage. They are B outcomes.
  - A case is rerun only for a verified infrastructure cause, such as the Basalt job gone, the forwarder down, or a quiet-window overlap. It is then rerun in both arms.
  - No case is excluded for falling back.
- **Decision rule (suggested).** Adopt Flash for a routed profile only if all of these hold:
  - at least one primary measure is significant after Holm, in B's favour;
  - neither primary measure reads worse: the full-suite pass is not "b worse", and the LitQA2 paired CI rules out a loss of more than 7 points;
  - mechanical is not "b worse";
  - in the full suite, fallbacks other than `busy` are under 1 % of B's main-loop calls (an operational bar, not an analysis exclusion).

  A tie, as in 3.3, means the default stays Sage.
- **Records.**
  - Userfail runs go to the private store as `runs/2026-12-xx_o34-{sage,flash}-r*`.
  - Any scorecard JSON added under `backend/benchmarks/scorecards/` is copied to `docs/paper-kit/scorecards/` in the same commit, with its README row.

#### Risks and open questions, each with a proposed default

1. **Key the orchestrator on the routed profile or the pin?** Default: the routed profile, because it already drives tools and sampling (chat_service.py:2687-2777). LitQA2's research pin can route away, and that is recorded in `routing`.
2. **What `decides=model` changes in 3.4.** Default: tool descriptions only. The forced-retry heuristics (chat_service.py:3316-3410) stay on in both arms, and how often they fire is a guard. Relaxing them is a follow-up if B wins.
3. **Persona prompt variant for `decides=model`** (research.json's "search first, 3-4 follow-ups"). Default: no change in this round.
4. **Deep Research as a model-callable tool.** Default: no. It stays started by the user.
5. **3.6 harness hand-offs.** Default: not built in 3.4, and arm A is today's harness. This narrows the plan doc's 3.4, and the user should confirm it. With egress off the web hand-off is barely exercised anyway.
6. **Thinking settings for Flash.** Default: on, effort medium, `reasoning_budget_tokens` 8192, checked in C1. If Basalt ignores the budget, use effort `low`. The forced helpers run with thinking off.
7. **Sampling values for Flash.** Default: the pack's own `general.sampling.*` defaults, read before C1. They are unverified until then.
8. **Tokenizer drift.** If the prompt tokens Basalt reports differ from the local count by more than 1 % in C1, raise `VLLM_CTX_MARGIN` on arm B and note it. Basalt's `fit-max-tokens` is a Hugin-side alternative; it is left off so that overflows stay visible.
9. **Window.** Default: equal 64k on both, with `MAX_MODEL_LEN` taking the minimum. A larger Flash window is a separate decision, because it would entangle the model with the window.
10. **Basalt RAM headroom** (77.3 GiB peak against an 80G cgroup). Default: watch RSS in C1. If it is above 76 GiB, drop to 3 slots and set `MAX_INFLIGHT=3`.
11. **Basalt job expiry mid-run.** If the job expires, arm B silently becomes Sage. Default: the breaker and the fallback guards catch it, the runner checks the endpoint before each replicate, and affected cases are rerun in both arms.
12. **Mid-stream Basalt failure.** It arrives as an in-band error chunk or a dropped connection. After 3.4a, both end the turn with an error counted as `midstream`. Default: the case counts as a B outcome, unless the job itself died, which is an infrastructure rerun in both arms.
13. **Usage attribution.** `primary_model` may bill a Flash-led turn to Sage. Default: `done.orchestrator` and `usage_by_model` carry the split. The gateway's `usage_log` changes only if Flash is adopted. Flash tokens count against the user quota the same way as Sage's.
14. **Vision.** Default: the global gate stays (vision.py:255, Sage is text-only), so Flash gets no images. Images would 400 on a fallback anyway.
15. **Slower long turns.** These may hit the 1800 s background cap or `max_turns`. Default: keep both limits and count hits as a guard.
16. **The admission gate is per process.** It does not see other clients of Basalt. Default: no other Basalt clients during the test, and DR stays Sage-led (3.3). Sharing the gate with `dr_lead` waits until that role is mapped.
17. **Where the Flash profile lives.** Default: `backend/config/roles/`, in the repo, with `MUNIN_ROLE_PROFILES_PATH` and `catalog()` reading it. `deploy.sh` copies it only if Flash is adopted (the deployability rule).
18. **Recent evidence-judge fix (4c24861).** It is in both arms' image. `noise_reference.json` predates it but supplies only variance, never a control. Default: no action.
19. **The noise reference was measured at workers 2, and this test runs at workers 1.** Default: use it as is, and report B's own spread next to it.

#### Review changes

Accepted after checking the evidence:

1. **First-token deadline (accepted).** Basalt yields a role-only chunk before `svc.run` (openai.py:19-21) and writes keep-alive comments while queued (handler.py:179-181). The peek commits on any line (vllm_client.py:338-340). The non-empty-delta peek is now unconditional for mapped profiles. The default keeps today's peek so its behaviour is unchanged. C2 uses a new first-token histogram that covers every stream.
2. **In-band errors (accepted).** handler.py:234-249 writes `data: {"error": ...}` once the stream is open, and chat_service.py:1500-1502 skips chunks without `choices`. Handled in the new slice 3.4a, both before and after commit.
3. **Overflow text (accepted).** The text is at prompt.py:14-27, and the matchers at chat_context.py:701-703 and :728 miss it. The matchers are extended in 3.4a, and C1 now confirms them rather than discovering the text.
4. **Forced helpers and wrap-up on Flash (accepted).** The helpers send sampling only (chat_service.py:976-990, :1150-1166) and use 60 s and 120 s timeouts. The answer-room cap is at service.py:170-186, with constants at :47-48. ReadTimeout retries 5 times in `_post_json_once`. Fixes: the helpers run with thinking off on a mapped profile, timeouts scale with `LLM_DECODE_TOK_S`, and a new `slow` reason does not open the breaker. The "no budget" claim is corrected.
5. **Sage load (accepted).** Sage has 2 slots (sage-a1.5.env:47). Now 1 worker per arm, LitQA2 at concurrency 1, C2 at workers 1 and 2 only. The "same Sage conditions" claim is removed.
6. **Statistics (accepted, all four parts).**
   - (a) Analysis is intention to treat, with reruns only for infrastructure causes and in both arms.
   - (b) There are two pre-registered primaries with Holm. Subsets are descriptive (run.py:407-413 confirms `--no-noise` has no batch term).
   - (c) The LitQA2 margin is now 7 points, and the replicate pairing is stated.
   - (d) The deadline is 1800 s for both arms, with deadline hits reported and a sensitivity analysis.
7. **LitQA2 abandoned turns (accepted).** Turns run in registry tasks (main.py:1837-1858), and the cancel endpoint is main.py:1941. The runner now cancels on the deadline, using the stream id from the SSE `id:` field.
8. **Missed schema caller :3089 (accepted).** Added. For the fallback `tools`, I chose to keep `decides` for the whole turn and record it, instead of reshaping `tools` per profile. Reason: the turn-start history budget was sized with that schema.
9. **Self-contradictions (accepted).**
   - (a) The text fix is now a named default change in its own commit, with a mechanical pass, and the snapshots are taken after it. The "paper/web search" text is fixed too (CORE_TOOLS at schemas.py:30-64).
   - (b) `_DECIDES` is independent of the mapping.
   - (c) Chat and research see 7 tools (resident `web_fetch` confirmed in the persona JSON). The texts are tightened to 120 to 200 tokens, which keeps them under the 1,500 bound.
10. **`compute` claim (accepted).** compute_agent.py:191 and :215 call `sandbox.run_python`, which runs "in the conversation's kernel" (sandbox.py:272). The description is rewritten.
11. **Tokens by model (accepted).** usage_tracker.py:55-60 counts calls and :92-100 has no model split. `usage_by_model` is added to `done`.
12. **Midstream duplicate POST (accepted, found by reading only, as the reviewer said).** The yield at vllm_client.py:367 sits inside the `except httpx.RequestError` scope at :369. Fixed in 3.4a with a test.
13. **C1 criteria (accepted).** Starts are staggered, the cold criterion is now "one turn joining three decoding", and `cached_tokens` is recorded (openai.py:52-55).
14. **Key on the command line (accepted).** It goes through an env-file or an inherited `-e NAME`. I noted that `docker inspect` still shows it to docker-group accounts.
15. **References (accepted).** The compose path is now backend/docker/docker-compose.yml:347-351. `--time=UNLIMITED` is at start-basalt.sh:7. Line numbers are fixed (peek :335-356, `_emit_retrying` :124, `thinking_budget_fields` database.py:234), and the transport_error counter is now mentioned.
    - Partly accepted on config/roles: I dropped the window-test rationale, since Flash serves 65536. I kept the separate directory for a different reason: `deploy.sh model activate` (deploy.sh:124-133) can make any `config/models` profile the vLLM backbone. `catalog()` now reads the roles directory, so Flash can be cited.
16. **Loose ends (accepted, all four).** The no-holder behaviour is defined. The new suffixes are allowed on ORCHESTRATOR only. Removal of `chat_template_kwargs` keys is nested. The holder and the shaping ship as one slice (3.4c).
17. **Nightly stop (accepted).** `wait_backbone` acts only between cases (ab.py:51-65), and `INFRA_ERRORS` covers transport exceptions only (run.py:40-48). Added a 01:30 quiet window and an overlap flag that marks such cases as infrastructure errors.
18. **Scope narrowing and sampling (accepted).** The narrowing is stated for the user's decision. The sampling values are no longer copied from qwen3.8-27b.env but taken from the pack's `general.sampling.*` defaults, which Basalt applies to omitted fields (config.py:386-400).

Rejected: none outright. The partial acceptances (the fallback `tools` handling in 8 and the config/roles rationale in 15) are explained above.