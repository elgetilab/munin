# 0017: Name set at run time, except in the chat bundle

- Status: **proposed**
- Date: 2026-12-27
- Slices: D9

## Context

The plan counts about 60 backend and 100 web UI lines. Most backend hits are comments.
Static pages, mails, the web manifest, logos and tool descriptions were not counted.

## Decision

- `MUNIN_PRODUCT_NAME`, logo, colours, contact and legal links in `site_config.py`.
- Run time for prompts, mails, login and static pages, through the placeholders that exist
  there. Build time for the chat bundle.
- Links to artifacts stay `/api/artifacts/...` in stored answers. A path prefix is added
  only when rendering, so stored chats need no migration.
- "Munin", its licence and the citation stay on an about page.
- Internal names stay (`MUNIN_*`, `X-Munin-*`).

## Alternatives

- **All at build time.** Prompts and mails would need their own builds.
- **All at run time.** The chat page would show the wrong name before settings load.

## Consequences

- CI builds with another name and searches the output for "Munin".
- Defaults render byte-identical prompts.
