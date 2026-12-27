# 0016: The host proxies one path to the gateway

- Status: **proposed**
- Date: 2026-12-27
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
