# 0016: The host proxies one path to the gateway

- Status: **proposed**; D6 is built (blocking a user, and the host's login), D7 on a branch
- Date: 2026-12-27, checked against the code and made concrete 2026-12-31 (see "D6 in detail")
  and 2027-01-01 ("D7 in detail")
- Slices: D6 to D8

## Context

A host application should show Munin in a tab and supply the login. Retrieval already
takes identity from headers. The gateway relies on its place behind Caddy. Quotas, usage
and keys live in the gateway. There is no "blocked" state for a user. The web UI assumes it
sits at `/`.

## Decision

- The host serves Munin under one path of its own address and proxies it to the
  **gateway**, never to retrieval. It removes any identity headers a client sends.
- The gateway requires a separate secret from the host. Embedded mode does not start
  without it and `MUNIN_GATEWAY_TOKEN`.
- Host users get ids in their own form, which cannot match Munin's numeric ones.
- The host **pushes** a block. The gateway keeps it, checks it for every kind of login, and
  stops the user's running turns, background turns and Deep Research. In embedded mode an
  undecided check refuses.
- The gateway answers `/auth/me`. Login, account, keys and user pages are hidden and also
  refused on the server.
- The host's context is a type and an id, sent by `postMessage` with an exact origin check.
  An extension resolves it with the **server's** user. The result is untrusted text and
  goes into the per-turn part (ADR 0009).
- `frame-ancestors` names the allowed hosts. It becomes `'self'` for Munin itself.

## Alternatives

- **Cross-site iframe with tokens.** Needs third-party cookies or tokens in the page.
- **Host talks to retrieval.** Loses quotas, usage, keys and failover.
- **Ask the host on each request.** Slower, and fails when the host does.

## Consequences

- The host must protect its own session against cross-site requests.
- No service worker in embedded mode; it would claim the host's whole address.
- Cluster jobs of a blocked user need a separate decision.

## D6 in detail (proposal, 2026-12-31)

D6 is the server side: a host may vouch for a user, and a user can be blocked. The page
under one path, `/auth/me` and hiding the account pages are D7.

**Built 2026-12-31: step 1, blocking a user.** The truth, the refusal and the delivery are in
`frontend/gateway/user_blocks.py`; the copy that stops running work in
`backend/retrieval/user_blocks.py` and `user_block_routes.py`; the copy that ends sessions in
`frontend/auth/main.py`; the button in the Users tab in `BlockAccessSection.tsx`. Routes:
[BACKEND-API.md](../../shared/docs/BACKEND-API.md), "Blocking a user" and 4.28. Deploy retrieval
(and the standby) and `munin-auth` first, then the gateway, then the chat page: until the
first two have the new routes, every block stays unconfirmed.

**Built 2026-12-31: step 2, the host's login.** `frontend/gateway/host_login.py` holds the
settings, the outermost layer that decides who a request is from, the directory, the role
answers and `/paper`. The key patterns and the admin check by key are in
`backend/retrieval/user_key.py`. For whoever builds a host: [EMBEDDING.md](../EMBEDDING.md);
routes: [BACKEND-API.md](../../shared/docs/BACKEND-API.md) 4.29. `tests/sample_host` is a small
host, and `backend/scripts/ci/run_sample_host.sh` uses it over HTTP in CI. Off unless
`MUNIN_EMBEDDED=1`. Decided while building:

- The gateway drops every `X-Munin-*` header and `Authorization`, not a list of known ones.
- A block by the host and one by an admin are one state. The last change wins.
- An address that two host users have finds neither of them.
- An unknown field in a directory entry is refused. The entry is replaced as a whole, so a
  misspelt field would silently take a right away.
- An address lifts no quota either: `overrides` in `quotas.yml` count by user key here.
- `frontend/embedded.yml` takes Munin's login, web server and paper uploads out of the
  configuration, so plain `docker compose up -d` and `scripts/upgrade.sh` are right without a
  list of services. `configure.sh --embedded` writes the settings.
- Retrieval must be able to reach the gateway. A split installation needs more than today's
  one-way tunnel for that.

### What the check against the code found

| Finding | Consequence |
|---|---|
| The gateway believes `X-Munin-User` from whoever reaches it. Only Caddy's place in front makes that safe. | The host's secret is needed, as decided above. In embedded mode no other browser login is accepted. |
| Retrieval and the gateway ask `munin-auth` who somebody is: admin rights, name, groups, readers of a collection, owners of keys. Without it, admin pages answer 503 and nobody can share. | Headers on each request are not enough. Something must answer these questions for host users. |
| Admin rights are looked up by **e-mail address**. A host may change an address or give it to another person. | Look them up by user key when there is one. |
| User keys are lowercased in retrieval but not in the gateway. | Host ids `Ab` and `ab` would share chats. Ids with capitals are refused. |
| Sharing accepts only `u12` and `g3`. | Extend both patterns in `accounts.py` to the host's form. |
| Caddy sends `/paper/*` straight to retrieval, past the gateway. | In embedded mode it goes through the gateway, or a blocked user could still read papers. |
| "Paused" in `api_access` stops API keys only. A browser session has no block. | A new state, checked for every login. |
| A turn, a Deep Research job, an approved action and the turn after it all run on without a request. Only a single stream or job can be stopped. | Retrieval needs "stop everything of this user" and must refuse new work itself. |

### The host's users: a small directory in the gateway

- The host calls the gateway with its secret:
  - `PUT /host/users/{id}` with name, address, admin yes/no, groups (id and name).
  - `PUT /host/users/{id}/block` and `DELETE` of the same.
- `{id}` is 1 to 64 characters of `a-z 0-9 . _ -`. Munin stores it as `h-{id}`, groups as
  `hg-{id}`. Neither can equal `u12`, `g3` or an address. An id is never reused.
- On a proxied request the host sends its secret and the user's id, nothing else. Name,
  groups and admin rights come from the directory, so a proxy mistake cannot grant them.
- An unknown id is refused. The host registers a user before the first request.
- The gateway answers the role question in the same form as `munin-auth`, protected by the
  same kind of token. Retrieval's `AUTH_CHECK_ROLE_URL` points there and its code barely changes.
- Changed names, groups and admin rights take up to 60 seconds to reach retrieval, as
  today. A block does not wait for that.

### The host's secret

- `MUNIN_HOST_TOKEN`, separate from `MUNIN_GATEWAY_TOKEN`. The gateway does not start in
  embedded mode if either is missing or both are equal.
- A second value may be set, so the secret can be changed without an interruption.
- A request that changes something must come from the host's own address
  (`MUNIN_HOST_ORIGIN`, compared with `Origin`). This backs up the host's own protection.
- API keys are refused in embedded mode.

### Blocking

1. The gateway stores the block. From then on it refuses every request of that user with
   403 `user_blocked`, whatever the login. If it cannot read the state, it answers 503.
2. It closes the user's open connections, including answers being streamed.
3. In Munin itself it tells `munin-auth`, which ends the user's sessions and refuses a new
   login. Caddy asks `munin-auth` for the pages that do not pass the gateway (papers, docs,
   uploads), and the user administration is there.
4. It tells retrieval, which stores its own copy, stops the user's turns, background turns
   and Deep Research, and lets no new one start. The copy is needed: a request that passed
   the gateway just before the block would otherwise start a turn just after it.
5. The answer says whether both confirmed. If not, the gateway is closed
   already, and it repeats steps 3 and 4 until it is confirmed, also after a restart and
   for a standby backend.

- An approved action that has started is not cut off: its effect outside Munin may already
  have happened. It finishes and is recorded, and no turn follows it.
- Questions and partial answers stay in the chat with the reason "access blocked".
- Unblocking restores access. It does not restart anything.
- Nothing is deleted.

### Decided by the owner, 2026-12-31

| # | Question | Answer |
|---|---|---|
| 1 | Does the host register users first, or are they created by their first request? | Registered first. Costs the host one call per user, but rights never come from a request |
| 2 | May Munin itself use the block, as a button in the Users tab? | Yes. Today an account can only be deleted. The state and the checks are the same |
| 3 | What happens to a blocked user's cluster jobs? | Running ones continue, new ones are refused, an admin can cancel them |
| 4 | Do documents the blocked user shared stay visible to readers? | Yes. The readers' work does not depend on the owner's access. An admin can end the sharing |
| 5 | May the host make somebody a Munin admin? | Yes, through the directory. Otherwise an embedded Munin has no admin |

### Steps and proof

1. **Block** (useful to Munin on its own): gateway state, stop and refusal in retrieval,
   button in the Users tab.
2. **Host login**: directory, secret, role answers, wider key patterns, admin lookup by
   key, `/paper/*` through the gateway.

Both are off, or change nothing visible, until used. Tests must show:

- A forged or missing secret, an unknown id, an id with capitals, a foreign `Origin` and an
  API key are each refused in embedded mode.
- In normal mode the host's headers and `/host/*` do nothing.
- A block during a streamed answer, a background turn, Deep Research and an approved action
  ends each as described. A block that lands between the gateway's check and the start of a
  turn leaves nothing running.
- With retrieval down, the block still refuses at once and is delivered later.
- Two host users share a document through a group, and `munin-auth` is not running.
- A small sample host, run in CI, does this over HTTP: login, sharing through a group, each
  refusal, a block during a streamed answer, during one that nobody watches, and while
  retrieval is down. Deep Research and approved actions are covered by retrieval's own tests.

### Not in D6

The page under one path and the sample tab (D7), context from the host (D8), uploads to the
shared paper library, the search and docs sites, and voice in embedded mode (D7 decides).

## D7 in detail (proposal, 2027-01-01)

D7 is the page: Munin's own chat page under the host's path, in a frame or on its own, without
Munin's login and account pages.

**Built 2027-01-01 on the branch `varghele/core-d7-page`, not merged and not live.** Addresses:
`frontend/webui/src/lib/base.ts`. What an installation has: `lib/installation.ts` beside it. The
gateway's part: `frontend/gateway/host_page.py`, and `/auth/me` and the list of users in
`host_login.py`. For whoever builds a host: [EMBEDDING.md](../EMBEDDING.md); routes:
[BACKEND-API.md](../../shared/docs/BACKEND-API.md) 4.29. `backend/scripts/ci/run_sample_host.sh`
uses Munin in a tab of `tests/sample_host` in a real browser, in CI too. What is different from
the proposal below, or was decided while building:

- The gateway writes the path into `index.html` when it reads the file, and reads it again when it
  has changed, not once at its start. The page is built by a container that may finish later. Until
  then there is a sentence with status 503.
- The policy for the page comes from `frontend/caddy/chat-csp.caddy`, the same file Caddy uses.
- The path must not begin with one of Munin's own addresses, such as `/api` or `/c`: stored
  addresses could not be told from ones that have the path already. Gateway and `configure.sh` refuse it.
- On a shared address "same origin" no longer means Munin. An image or a link in an answer that
  leads to another path of the host is treated like one of a foreign site.
- After the session has ended Munin takes 401 and 403 from the host and also a login page for it,
  because not every proxy can be taught. The guide asks for 401.
- "Reload" can show the host's login inside the frame. The sample host leads out of it with
  `target="_top"`.
- The whole browser suite runs at `/munin/`, but not a second time inside a frame: one test and
  the sample host do that.
- The sample host has no code sandbox, so the generated file it opens is a page the model wrote. Files
  that code made are covered by the gateway's tests of the headers.

### What the check against the code found

| Finding | Consequence |
|---|---|
| **One build can serve both `/` and `/munin/`.** Tried with a prototype: Vite loads the parts of the page relative to the script, and the server puts the path into `index.html`. The page then starts under `/munin/` and in a frame of another page. | No second build, and a ready-made image stays possible. |
| In the prototype, these left the path: all `/api` calls, `/shared` files (also fonts and logos named in the CSS), `/auth/me`, and the page's address, which jumped to `/`. | Everything goes through one small module that knows the path. About 130 lines use an address today; most go through a handful of constants. |
| Nobody would serve the page. Caddy does it today and does not run in embedded mode; the gateway serves no files. | The gateway serves the built page and `/shared`, only in embedded mode. |
| Stored answers contain `/api/artifacts/...`. | The path is put in front when they are shown, as ADR 0017 already says. Stored chats stay as they are. |
| The service worker sits at `/sw.js` and would answer for the host's whole site. | Not registered in embedded mode. No "install the app" hint either. |
| Files that Munin generates are sent as downloads, and previews run in a closed frame. Neither can run scripts on the host's address. | Kept, and tested in embedded mode. The gateway adds `Content-Security-Policy: sandbox` and `nosniff` to everything that is not the page itself, as a second lock. |
| The live page does not say who may show it in a frame. | `frame-ancestors 'self'` for Munin itself, as decided above. None of Munin's own pages puts the chat in a frame. |
| The theme choice is a cookie for the whole site, and a few notes (a running answer, reported chats, "temporary chat") are in the browser's storage without a user. | In embedded mode the cookie is limited to the path. When another person signs in on the same browser, the notes are deleted. The second also helps Munin itself. |
| The Users tab, the Groups tab, sign-in addresses, name, sign-out, and the support form call `munin-auth`. | Hidden, or answered by the gateway, see below. The server refuses them already. |

### How it works

- **The path** comes from `MUNIN_PUBLIC_URL`, which `configure.sh --embedded` writes already.
  The gateway writes it, and that the mode is on, into `index.html` once at its start. The page
  reads both from there, before it asks for anything. The host still removes the path before it
  passes a request on.
- **Opening the page** needs a registered, unblocked user like everything else. The built files,
  which are the same for everybody, need the host's secret only.
- **In a frame or not.** Both work. `frame-ancestors` is `'self'` plus `MUNIN_HOST_ORIGIN`. A chat's
  address, `/munin/c/<id>`, opens the page on its own.
- **Who am I:** the gateway answers `GET /auth/me` in `munin-auth`'s form, from the directory.
- **The session ends at the host.** The host answers 401 to Munin's calls, not with its login
  page. Munin then says that the session has ended and offers to reload, and keeps the unsent
  text. It does not know the host's login page and does not link to it.

### What people see

| Part | In embedded mode |
|---|---|
| Chat, projects, files, sharing, Deep Research, knowledge page, previews | as in Munin |
| Compute, voice | as in Munin, if the installation has them switched on |
| Links to Home, Search, Docs, Upload; sign-out; support form | gone |
| Settings: General, Personalization, Documents, Credit | stay. Name and address are shown and come from the host; nickname, picture and sign-in addresses are gone |
| Settings: API & tools | the API key and Munin Code parts are gone; the tab goes if nothing is left |
| Admin: Users | a list from the directory with name, groups, admin yes/no and blocked, and the block button. Nothing else can be changed there |
| Admin: Groups | gone, the host has the groups |
| Admin: the other tabs | as in Munin |

Hiding is for clarity. Every hidden thing is also refused on the server, and a test checks both.

### Decisions for the owner

The owner said on 2027-01-01 to go ahead with D7. It is built as proposed here.

| # | Question | Proposed |
|---|---|---|
| 1 | The page would run on the host's own address. A flaw in one could then reach into the other. Is that acceptable? | Yes, as decided before (same address). The guide says so plainly. An address of its own, such as `munin.lab.example.edu`, separates them better and can come later |
| 2 | May people open Munin on its own as well as in the tab? | Yes. Links to chats need it, and phones have little room for a frame |
| 3 | May people set a nickname or picture in Munin? | No. Both come from the host. What they tell Munin about themselves under Personalization stays |
| 4 | Should Munin's logo and top bar stay inside the host? | The logo stays, the links go. Name, logo and colours are D9 |
| 5 | Should light and dark follow the host? | Not in D7. People choose in Munin, and "match system" is the default. The host can say so in D8 |

### Steps and proof

1. **The path.** One module for addresses, the relative build, the helper for stored links, no
   service worker, notes deleted for another person. In normal mode nothing visible changes.
   This goes live in Munin with `frame-ancestors`.
2. **The page in embedded mode.** The gateway serves it, answers `/auth/me`, lists the
   directory for admins, sets the headers. Hidden parts. `configure.sh --embedded` also builds
   the page.

Tests must show:

- The browser tests run at `/` and at `/munin/`, the second time inside a frame as well. Any request
  outside the path fails the test, and so does any address in the bar outside it.
- A test refuses new addresses in the page's code that go around the module.
- The sample host shows Munin in a tab without a second login, in a real browser: ask, open a
  generated file, share, be blocked, lose the session.
- With another site as the frame, the browser refuses to show the page.
- The live page under `/` is the same as before, except for the new header. Checked by the existing
  browser tests and by comparing `index.html`.

### Not in D7

Context from the host and its theme (D8). Name, logo and colours (D9). The search, upload and docs
sites. An address of its own for embedded Munin.

**D8 needs a new plan.** It was to build on B5, which will not be built.
