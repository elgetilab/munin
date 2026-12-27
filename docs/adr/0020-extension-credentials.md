# 0020: The browser extension uses scoped, expiring keys

- Status: **proposed**
- Date: 2026-12-27
- Slices: G5, G6

## Context

API keys already reach the chat and upload routes. They have no scope and no expiry. No
endpoint searches documents; only the model's tool does. HTML pages are not a searchable
type.

## Decision

- Keys gain a scope and an expiry. The extension's key can chat, upload and search, and
  cannot delete or administer.
- It gets its key through the one-time connect code that Munin Code already uses. No key is
  built into the extension.
- A new document-search endpoint uses the same access check as the tool (ADR 0014).
- The extension turns a page into Markdown and sends its address along.
- Page text is untrusted and marked so.

## Alternatives

- **Use the browser's login cookie.** Gives the extension everything the user can do.
- **Unscoped keys.** A stolen one could read and delete everything.

## Consequences

- Existing keys keep their rights.
- Chat from the extension counts against the API quota, unlike browser chat.
