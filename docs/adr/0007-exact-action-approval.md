# 0007: Approval ends the turn; the server runs what was approved

- Status: **proposed**
- Date: 2026-12-27
- Slices: D3

## Context

The user should approve one exact action. Running turns live in memory and are cancelled
after a time without a listener, so a turn waiting for approval would be lost on a restart.
Today's plan approval asks the model to repeat its call, and a small model may repeat it
differently.

## Decision

- The tool supplies `preview(args)` with target, old value and new value. If the preview
  fails, the action is refused.
- The call is stored in `pending_actions` with a hash of user, conversation, tool and
  arguments. The turn ends, as it does for `ask_clarification`.
- On approval **the server** runs the stored arguments once, claimed atomically, after
  checking that the old value has not changed. A new turn then receives the result.
- Changed arguments are a new action. Pending actions expire. There is no "approve all".
- A write that times out is reported as "outcome unknown" and never retried, unless the
  tool declares that its target recognises repeats.

## Alternatives

- **Hold the stream open.** Lost on restart; hard for background turns.
- **Let the model repeat the call.** What runs may not be what was approved.

## Consequences

- Works for background turns: the card is there on reload.
- Tool authors have to write a preview.
- Two actions in one answer need two approvals.
