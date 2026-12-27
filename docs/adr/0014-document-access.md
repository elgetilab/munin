# 0014: Rights live in SQL, with a copy in the search index

- Status: **proposed**
- Date: 2026-12-27
- Slices: C1, C5, D4, D5

## Context

A document has no record of its own. Ownership is a hash in the folder name plus a field
in Qdrant. Retrieval does not know a user's groups. Text from an opened document is copied
into chats on purpose. A host application can hold documents that a person may open and
find, but whose text must not go to any language model.

## Decision

- A `documents` table is the truth for owner, collection and rights.
- One module builds the search filter and answers "may read", "may manage" and "may be
  given to the model". Every path uses it, and a test forbids going around it.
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

### May be given to the model

- This is a right of its own. It covers text and images, and every model: the served one,
  helper calls and hosted fallback. The restricted mark is something else: it does not keep
  text from the served model.
- By default it equals "may read", so without a host nothing changes.
- An extension hook ([ADR 0005](0005-extension-loading.md)) can say no. It cannot say yes
  to a document the user may not read. If several hooks are registered, all must agree.
- The hook is asked on every call and its answer is not kept, because it can change at any
  time. It takes a list of documents, so one search asks once.
- If the hook fails, runs out of time or gives anything but a clear yes, the document is
  withheld.
- Every path that brings a document's text or images to the model asks: attaching, search,
  `source`, `view_attachment`, `transcribe_equation`, and the copy into the sandbox, since
  the output of `run_python` reaches the model.
- Before code runs, sandbox inputs whose right is gone are removed.
- Listing, opening and managing by the user do not ask.
- The model is told that a document is withheld, without any of its content, so it does not
  say that there is none.
- Withdrawing the right works like revoking: it stops the next call, and text already in
  the chat stays.

## Alternatives

- **Rights only in Qdrant.** Files without points have nowhere to keep them.
- **Share projects.** Much larger, and would expose chats.
- **Remove copied text on revocation.** It has spread to summaries, artifacts and
  memories; a promise to remove it all could not be kept.
- **Use the restricted mark to keep text from the model.** It answers another question, and
  it belongs to a collection, while a host decides per document and moment.
- **Add the model right later.** Every path would have to be changed a second time.

## Consequences

- Auth, Caddy, gateway and retrieval change together in D4.
- C1 changes no behaviour, so it can land long before sharing does.
- The model right is in C1's interface from the start. Its hook needs B1.
- A slow hook slows every document call, so it gets a short time limit.
