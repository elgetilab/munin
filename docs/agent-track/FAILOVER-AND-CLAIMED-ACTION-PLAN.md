# Failover 401, error text, branch sync, claimed actions, artifact tools

Source: chat review 2026-12 (local, `docs/chat-review-2026-12/00-overview.md`, fixes 1 to 5).
Branch: `varghele/failover-claims`, cut from `varghele/coding-improvements` (dca3251, the deployed code).
Status: BUILT 2026-12-14 (proceed given with all defaults). Fixes 1, 3, 5, 4 committed with tests; fix 2 done as a merge into `main` (the admin Users/Metrics frontend commits on `main` kept). Not deployed yet; not pushed.

Notes from the build:
- Q2 already existed: `artifact_store.build_artifact_summary_block` puts `=== ACTIVE ARTIFACTS ===` (id, title, version, word count) in every turn's system prompt. Nothing added.
- Step 3 of fix 5 already existed: a missed `old_str` names the edit and the closest lines (`text_edits.py`). Nothing added; the read_artifact `note` covers paging.
- Fix 4 replay (read-only, `chats.db`): of 36 known claim turns (the review's 32 plus 4 more the detector found and manual reading confirmed), 35 are caught; the miss called `run_python`, which counts as backing on purpose. Other hits: 0 of 497 real and admin assistant turns since 2026-10-16, and 1 of 2,876 older turns (a "read" note on a proposal check, borderline).

## Fix 1. Failover stops routing to a secondary that answers 401

**Evidence**
- 570 standby calls since 2026-12-07 got HTTP 401, and so did 1,043 `/v1` API calls since 12-05.
- At night (02:00 to 06:00) API callers get a 401 instead of a 503 with Retry-After.

**Cause** (`backend/llm-failover/main.py`)
- `probe_secondary` reads llm-claude `/health`. That endpoint answers locally (llm-claude `main.py:152`) and never touches the key, so the probe stays green.
- `attempt()` handles only 402 specially. A 401 or 403 is not in `RETRY_STATUSES`, so it is relayed to the caller.
- `ok_status = resp.status_code < 500` then records the 401 as a healthy observation.

**Change**
1. Credential failures block the secondary, the same way a 402 already does:
   - In `attempt()`, a secondary 401 or 403 calls `state.block_secondary(FAILOVER_AUTH_COOLDOWN_S, "auth")`. The default is 900 s, so the block lifts on its own once the key is fixed.
   - The call logs one ERROR, counts the metric outcome `auth`, and raises `AttemptFailed(passive=False)` with no response body. The caller never sees Anthropic's auth JSON.
   - A primary 401 is left alone. That one is our own `LLM_API_KEY`, and the caller should see it.
2. A real credential probe:
   - llm-claude gets `GET /health/upstream`. It calls `client.models.retrieve(model)` (free, authenticated) and caches the result for `CLAUDE_UPSTREAM_CHECK_S`, default 300 s.
   - It answers 200 or 503, with `{"upstream": "ok" | "auth" | "error"}`.
   - `probe_secondary` uses this endpoint. A 503 there marks the secondary unhealthy, and `plan()` already drops an unhealthy secondary.
   - `/health` stays as the cheap liveness check for docker.
3. When no upstream can answer, the 503 carries a `Retry-After` header:
   - At night, the time to the end of the nightly stop window. The window comes from env (`FAILOVER_NIGHT_WINDOW=02:00-06:00`, Europe/Berlin), where the deploy already sets the schedule.
   - Otherwise 60 s.
   - The body stays the OpenAI-style `upstream_unavailable` error.

**Tests** (`tests/test_proxy.py`, using the existing stub transport)
- A secondary 401 blocks the secondary and returns 503, not 401.
- A 401 is not counted as ok.
- A primary 401 is relayed unchanged.
- An `/health/upstream` 503 makes the secondary unusable.
- The 503 carries Retry-After, and the value at night points to the end of the window.
- llm-claude: `/health/upstream` caches its result, and maps `AuthenticationError` to `auth`.

## Fix 2. `main` catches up with the deployed branch

- `main` (d33de5d) is 50 commits behind `varghele/coding-improvements` and 0 ahead, so this is a fast-forward.
- After it lands: fast-forward `main` to this branch once fixes 1 and 3 are done. Do it locally only, and push only when asked.
- Until then, deploys come from this branch, not from `main`.

## Fix 3. Users see a plain message instead of upstream JSON

**Cause**
- `vllm_client.py:509-512` builds `f"vLLM returned {status}: {body[:300]}"`.
- `chat_service.py:1744` yields `str(e)` as the SSE `error` message, and `apply_stream_error_marker` persists that text into the saved answer.

**Change**
- `VLLMRequestError` gets a `status` attribute.
- A new `user_error_message(exc)` helper in `vllm_client.py` maps the error to a short message in plain words:

  | Case | Message, roughly |
  |---|---|
  | 401 or 403 | "The language model is not available right now. Please try again in a few minutes." |
  | 429, 503, or transient | "The model is busy or restarting. Please try again shortly." |
  | Anything else | "The model request failed. Please try again." |

- `chat_service.py:1744` sends the helper's text, plus a `reason` field so the frontend can style the message. The raw body is logged at WARNING, as context overflow already does at line 1738.
- `vLLM streaming failed: {e}` at line 1747 gets the same treatment.

**Tests**
- Unit tests for the mapping.
- The existing `test_stream_error_persistence` gets a 401 case: the persisted marker holds the plain message, and nothing from the JSON body.

## Fix 5. Artifact tools are visible when needed, and long artifacts can be read in full

Fix 5 goes before fix 4, because it removes the cause that fix 4 would otherwise only catch.

**Evidence**
- `update_artifact`, `read_artifact` and `list_artifacts` are not in `CORE_TOOLS` (`mcp/schemas.py:30`) or in any profile's `resident_tools`.
- `current_unlocked_tools` is reset each request (`chat_service.py:2924`).
- So on every follow-up turn the model cannot edit the side-panel document without a `tool_search` first. It did that 16 times in 15 turns, and in the 23 claimed-update replies it skipped it and just said "done".
- `read_artifact` returns the whole row. A 10 to 12.6k-character document is over the 8,000-character tool-result limit, so `_generic_wrap` previews only the start. Edit anchors from the unseen part then miss: 28.2% of `update_artifact` calls failed.

**Change**
1. After the conversation is resolved, if it has at least one artifact, add `read_artifact`, `update_artifact` and `list_artifacts` to `current_unlocked_tools`.
   - This costs about 600 schema tokens, and only in those conversations.
   - Ephemeral chats have no artifacts, so nothing changes there.
2. `read_artifact(artifact_id, version=None, offset=0, max_chars=6000)` returns:
   - `content` for the window;
   - `total_chars`, and `next_offset` while more remains;
   - and, when the result is partial, a note saying to read on or to anchor edits only on text already seen.
   - A call without the new arguments still works.
3. A failed `update_artifact` edit anchor names the failing `old_str` and adds a hint: read the region with `offset`, or send `content` for a full rewrite. This only applies if `artifact_store` doesn't already say this; I will check its message first.
4. Optional, open question Q2: put a short list of the conversation's artifacts (id, title, version, length) in the turn context. Then the model has ids without calling `list_artifacts`, which also covers the 3 calls that were missing an `artifact_id`.

**Tests**
- Schema contains the three tools when the conversation has artifacts, and not otherwise.
- `read_artifact` paging: windows, `next_offset`, and the last window.
- A 12k-character artifact read through paging lets an edit anchored past 8k succeed.

## Fix 4. Post-turn audit for claimed actions

**Evidence**
- 23 replies claimed a side-panel update ("done, now version N") with no artifact tool call, and `artifact_versions` confirms nothing was written.
- 7 replies claimed a paper was "read in full" or data "verified against your CSV" with no tool call.
- 19 complaints followed. The existing triggers catch future-tense promises (`_looks_like_prose_action_promise`, capped at 600 characters), phantom URLs and repeats, but not completion claims.

**Change**
1. A new pure detector, `claimed_actions(content, turn_tool_calls) -> list[str]`, in a new `claim_audit.py` next to `bibref.py`. It covers English and German and has two classes:
   - **artifact**: the reply claims the side-panel document was updated or created (version N, "updated in the side panel", German "in der Seitenleiste aktualisiert", "jetzt Version N"), and this turn made no `create_artifact` or `update_artifact` call.
   - **read or verify**: the reply claims a full read or a check against the user's data ("read the full paper", "verified against your CSV", "vollständig gelesen", "mit deinen Daten abgeglichen"), and this turn made no reading or compute call (`source`, `web_fetch`, `search_user_docs`, `view_attachment`, `run_python`, `compute`, `read_artifact`).
2. Hook it into the existing recovery block (`chat_service.py:3501`) as `claim_trigger`. It uses the same `_force_required_tool_retry`, the same one-recovery-per-turn limit, and a nudge naming the claim: "You said you updated the document, but no tool call did it this turn. Call update_artifact (or create_artifact) now."
   - Unlike `prose_trigger`, it has no length cap: a claim at the end of a long answer still counts.
   - It fires only when this pass made no tool calls; a claim with a matching call in an earlier pass of the same turn is real.
3. If the recovery fails, or the class is read or verify (see Q1), append a short `[backend note]` to the saved answer saying the action was claimed but not carried out, like the existing audits do. That way the transcript and the UI do not leave a false claim standing.
4. Add a Prometheus counter `munin_claimed_action_total{class,outcome}`, so the rate can be watched after deploy.

**Tests**
- Detector unit tests with synthetic phrasings in English and German. These are written fresh: no user text goes into the repo.
- Negatives:
  - a claim backed by a tool call in the same turn;
  - "I updated it in the previous turn", where the history shows it;
  - a future-tense promise, which is left to the existing trigger;
  - a quote of the user's own words.
- One chat_service test: a claimed update with no tool call leads to a forced retry that calls `update_artifact`.

**Validation after build**
- Replay the 30 claim turns found in the review through the detector (offline, from `chats.db`, read-only). The target is that it fires on at least 27, and on no more than 1 of a sample of 200 normal Qwen4 answers.
- Then add the review's claimed-action cases to the userfail store and run those cases x3 with `--no-egress`.

## Order and deploy

1. Fix 1 and fix 3, with tests. Deploy the backend: llm-failover, llm-claude and retrieval.
2. Fast-forward `main` (fix 2).
3. Fix 5, then fix 4, with tests and the replay check. Deploy retrieval outside serving hours (after 18:00 or before 08:00), as the review asks.
4. Commits are single-line, each with its tests. No push without being asked.

## Open questions (defaults in bold)

- **Q1.** Read or verify claims: forced retry, or annotate only? **Annotate only at first.** A forced tool call that the model makes up to satisfy the nudge is worse than a note. Revisit once the counter shows the rate.
- **Q2.** Put an artifact summary in the turn context? **Yes, ids, titles and lengths only, under 300 tokens.**
- **Q3.** Auth cooldown for the secondary: **900 s**, and the credential probe lifts it sooner once the key works.
- **Q4.** The Haiku standby key itself is still dead. Fix 1 makes that harmless, but the key still needs replacing by you. **Out of scope for code.**
