# 0014: Rights live in SQL, with a copy in the search index

- Status: **accepted** 2026-12-28, amended 2026-12-31 (three points, see "Sharing"). C1, C5, D4
  and D5 are built.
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
- Qdrant points carry the document's collection for filtering inside the query. Each hit is
  checked against SQL again, so a late update cannot leak. No collection means owner only.
- The unit of sharing is a **collection** with one audience: users, groups or everyone.
  Projects stay private; they carry chats and instructions.
- A right names a group by an id that is never reused, not by its slug, which can be
  deleted and created again.
- Readers search and open. Only the owner or an admin deletes or shares.
- Retrieval asks auth for the user's groups. If there is no answer, the user has no
  groups. Rights are read again on each tool call, so long turns notice a change.
- Revoking stops new reads at once. Text already in a chat stays, and the UI says so.
  Collections marked restricted store a reference instead of the text, and those chats
  stay out of review and hosted fallback.

### Records and documents without one (C1)

- A document with a record is judged by the record. One without is judged as before the
  table existed: it belongs to the key whose folder holds it or whose key is on its index
  points. This second rule stays for good, so nothing depends on the backfill being
  finished, and files added by an older version or by an operator keep working.
- The backfill runs beside the service at every start. It takes the owner only from the
  folder and the key on the points, which the server wrote. Attachments, chat ids and file
  names come from a client and are never a reason. If folder and points name different
  users, or an owner is unknown, there is no record and the second rule goes on.
- A deleted document keeps its row, without file name, chat and project. So nothing that
  still runs, such as the backfill, OCR or embedding, can bring it back. The mark is set
  first; content that could not be removed is removed at the next start.
- Older code ignores the table, so going back works. The next start of the newer version
  adds what is missing.
- If `chats.db` cannot be read, the check raises. A guess could show a deleted document.

### Sharing (D4)

- Three points were changed when this was built:
  - **Retrieval asks auth instead of trusting a header.** API keys, background turns, Deep
    Research and approved actions have no header of the browser. It is the lookup that the admin
    check uses. The answer is kept for 60 seconds, so a changed membership takes up to a minute.
    Auth is asked only if a collection is shared with a group.
  - **Points carry the collection, not its readers.** Changing readers then changes no point.
  - **Every shared document stays with our own model.** The decision above names restricted
    collections, which would store a reference instead of the text. Now it holds for all shared
    text, and the text is stored as usual ("Only our own model").
- A document is in at most one collection, and only in one of its owner's. The readers are
  accounts (`u12`), groups (`g3`) or `everyone`. A collection without readers is private.
- A group's number comes from a table in auth that never gives one twice.
- Members share with single people and with groups they are in; only an admin with everyone.
  Taking a reader away needs no answer from auth, so it works while auth is down. An owner who
  leaves a group does not end what is shared with it.
- An admin can change, end or delete what is shared, without being able to read it. A private
  document or collection of somebody else does not exist for an admin either.
- Search includes shared documents and says whose they are. A search inside a chat or project
  does not, because both ids come from the client that uploaded.
- A document without a record is never shared.
- Copies that code made of a shared document are removed from the sandbox before the next run
  once the right has ended, as for a withdrawn model right.
- If the index does not take a change, nothing leaks. A new reader may not find the document
  by search until the next start corrects the points.

### In the interface (D5)

- Settings has a tab for documents: one's own files, collections with their readers, and what
  others share. An admin also sees what others share, to end it.
- Only a signed-in browser changes sharing, not an API key, as for approving an action
  ([ADR 0007](0007-exact-action-approval.md)). A program that holds a key also reads text of
  others, and that text must not be able to share files. No tool of the model shares either.
- A person is found by the exact address they sign in with. There is no list of people to browse,
  and the number of tries is limited.
- A file always opens as a download, with headers that keep it from running as a page here.
- Changing readers names whom to add and whom to take away, not the whole list. An old page
  therefore cannot bring back a reader who was removed.
- Looking after documents is outside the token quota, so sharing can be ended with none left.

### Only our own model (D4)

- People share with colleagues, not with a company that hosts a model. The chat model can fall
  back to one: behind `llm-failover` a call goes to Claude while the local model is down.
- A chat is marked before the first text or image of a shared document is handed to it. If the
  mark cannot be written, nothing is handed out. Marks are only added. They outlast the right,
  because the text stays in the chat.
- Calls for a marked chat go to the own model's address, past the proxy, and never to a role
  model with an API key. If the own model is down, the person is told why and can try later.
- What `LLM_BASE_URL` names counts as the own model, except `llm-claude`, or with `LLM_HOSTED=1`.
  An `LLM_API_KEY` alone does not change that; the start logs a warning. A role model follows its
  key and the `LLM_HOSTED` of its profile file.
  With that there is no own model, and shared documents are withheld.
- The mark follows the text: to a chat that finds a marked one in the past-chat search, to
  Deep Research from a marked chat, and to a file saved from one. No memory is proposed from a
  marked chat, because memories go into every later chat.
- A temporary chat is not stored, so the user is marked instead. Later temporary chats of that
  user with earlier answers in them use the own model only.
- Marked chats stay out of the weekly review, which goes to Claude and to admins.
- **Not covered:** what a person moves by hand, such as pasting an answer into another chat or
  uploading a downloaded file, and what an API client sends to `/v1`. For those a client can ask
  for the same itself: `X-Munin-Own-Model-Only` (BACKEND-API.md, section 2).

### May be given to the model

- This is a right of its own. It covers text and images, and every model: the served one,
  helper calls and hosted fallback. The restricted mark is something else: it does not keep
  text from the served model.
- By default it equals "may read", so without a host nothing changes.
- An extension hook ([ADR 0005](0005-extension-loading.md)) can say no. It cannot say yes
  to a document the user may not read. If several hooks are registered, all must agree.
- The hook is asked on every call and its answer is not kept, because it can change at any
  time. It takes a list of documents, so one search asks once.
- If the hook fails, runs out of time (3 seconds for all hooks together) or gives anything
  but a clear yes, the document is withheld. The same holds if Munin cannot look up the chat
  and project of a document without a record: the hook could not tell that from "none".
- Every path that brings a document's text or images to the model asks: attaching, search,
  `source`, `view_attachment`, `transcribe_equation`, and the copy into the sandbox, since
  the output of `run_python` reaches the model.
- Before code runs, sandbox inputs whose right is gone are removed and the kernel is
  restarted, because variables read from them are still loaded. That includes a file that
  another one of the same name has replaced. An input whose document is not known is removed
  too. If this cannot be checked, the code does not run.
- The weekly review job copies a document into a test case only if the service, asked as the
  owner of the chat, lists it without the withheld mark. Without an answer the case waits.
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

- D4 changes auth and retrieval, not Caddy or the gateway. Auth first: an older auth names no
  groups, and then nobody has any.
- C1 changes no behaviour, so it can land long before sharing does.
- The model right is in C1's interface from the start. Its hook needs B1.
- What earlier code wrote into other sandbox files stays, like text in the chat. So do the
  rows that `compute` was given (`data.csv`). Within a
  turn, text and images already sent are sent again until the turn ends.
- Search names withheld documents that matched, without passage or score.
- A slow hook slows every document call, so it gets a short time limit.
