# 0014: Rights live in SQL, with a copy in the search index

- Status: **proposed**
- Date: 2026-12-27
- Slices: C1, C5, D4, D5

## Context

A document has no record of its own. Ownership is a hash in the folder name plus a field
in Qdrant. Retrieval does not know a user's groups. Text from an opened document is copied
into chats on purpose.

## Decision

- A `documents` table is the truth for owner, collection and rights.
- One module builds the search filter and answers "may read" and "may manage". Every path
  uses it, and a test forbids going around it.
- Qdrant points carry a copy of the readers for filtering inside the query. Each hit is
  checked against SQL again, so a late update cannot leak. No readers means owner only.
- The unit of sharing is a **collection** with one audience: users, groups or everyone.
  Projects stay private; they carry chats and instructions.
- A right names a group by an id that is never reused, not by its slug, which can be
  deleted and created again.
- Readers search and open. Only the owner or an admin deletes or shares.
- Auth sends the full group list as a header. If it cannot be determined, the user has no
  groups. Rights are read again on each tool call, so long turns notice a change.
- Revoking stops new reads at once. Text already in a chat stays, and the UI says so.
  Collections marked restricted store a reference instead of the text, and those chats
  stay out of review and hosted fallback.

## Alternatives

- **Rights only in Qdrant.** Files without points have nowhere to keep them.
- **Share projects.** Much larger, and would expose chats.
- **Remove copied text on revocation.** It has spread to summaries, artifacts and
  memories; a promise to remove it all could not be kept.

## Consequences

- Auth, Caddy, gateway and retrieval change together in D4.
- C1 changes no behaviour, so it can land long before sharing does.
