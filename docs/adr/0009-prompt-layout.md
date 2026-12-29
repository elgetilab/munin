# 0009: Changing context goes into the new user message

- Status: **proposed**
- Date: 2026-12-27
- Slices: B3 to B6

## Context

The clock, to the minute, and the sources, scripts and handoff blocks come before all
history, so most follow-up turns read the history again. CORE-PLAN moves changing blocks
behind the history. Several templates in use reject a system message there, and the hosted
fallback moves it back to the top. The current model can resume its cache only from saved
points, so the gain may be smaller than expected.

## Decision

- Measure cached tokens before moving anything (B3).
- Fixed text first: core rules, persona, capabilities, then project, profile and memory.
- Text that changes per turn goes inside the final user message, for the model only. It is
  not saved and not shown. The sources block stays last, which it needs.
- Date in the fixed part; exact time in the per-turn part.
- Tools the conversation has called stay in its tool list.

## Alternatives

- **Second system message.** Not valid on every supported model.
- **Leave it.** Keep this option if B3 shows little to gain after B4.
- **Tune the engine's cache points.** Can help as well, but the layout should not depend on
  one engine.

## Consequences

- `_build_full_system_prompt` and `assemble_context` both change, on the normal and the
  compacted path, and token budgets must count the new part.
- Text beside the user's words may be weighted differently. Hence one block per commit.

## Measured (2026-12-29, offline)

B3 and B4 are built. For B5 and B6, invented conversations were driven through the real
request code, rendered with the template and tokenizer of the current model and compared in
blocks of 2,112 tokens. B5 and B6 were simulated by rearranging the requests. Tokens read
again per turn, all calls together, with a context window of 262,144:

| Conversation | before | B4 | B4+B5 | B4+B6 |
|---|---|---|---|---|
| plain chat, 6 turns | 4,171 | 1,368 | 1,367 | 1,368 |
| tool turns (code, figures, document) | 14,733 | 14,398 | 10,534 | 14,584 |
| research with sources | 11,993 | 11,262 | 7,036 | 11,262 |
| research up to the call limit | 45,938 | 44,828 | 41,660 | 27,180 |
| project with files | 5,402 | 4,372 | 3,315 | 4,372 |
| profile changes every turn | 7,266 | 6,729 | 3,771 | 6,729 |
| pasted paper (30k tokens), then research | 36,258 | 29,063 | 15,968 | 29,063 |
| very long chat | 30,504 | 6,440 | 6,229 | 6,440 |

At about 60 microseconds per token, 10,000 tokens are 0.6 seconds. That speed was measured
with one request at a time. The simulation never loses a block to other users, so real
shares are lower. It counts prompts only, and the conversations are invented: the table
says what a change can save, not how often it does.

- **B5** saves 0 to 0.25 seconds per turn in ordinary chats, 0.8 with a pasted paper. Much of
  it needs no text beside the user's words. The blocks for project, profile, memory,
  artifacts and plan stand before the persona today. With all five placed after the persona,
  date and capabilities, in this order, the tool, research, project and profile rows come out
  the same within 10 tokens. Only the pasted paper needs the full move (27,796 against 15,968).
  Artifacts and plan have to move too, because they change between turns: with only the
  other three moved, tool turns read 13,702 and research with sources 9,150.
- **B6**, final round: it drops the tool list, and the template puts the tools first, so
  the whole prompt is read again. Keeping the list saves about 2 seconds, only on turns
  that used up their calls. Keeping called tools gained nothing, also where every turn used
  the same one; it costs the size of the kept schemas. If it is ever built, the kept tools
  must stay in registry order.
- Once a chat has passed the window, every further turn is summarised again, because the
  history is counted without regard to the summary. At 262,144 that is rare.
