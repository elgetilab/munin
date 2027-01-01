# 0017: Name set at run time

- Status: **proposed**
- Date: 2026-12-27
- Slices: D9

## Context

The plan counts about 60 backend and 100 web UI lines. Most backend hits are comments.
Static pages, mails, the web manifest, logos and tool descriptions were not counted.

## Decision

Changed on 2027-01-02, when it was built: there is no build per name. The first version had
the name put into the chat bundle at build time. Since D7 one bundle serves every path, read from
tags in `index.html`, and the name can go the same way.

- `MUNIN_PRODUCT_NAME`, logo, colours, contact and legal links are settings with the same names
  in every service. One small module, `product.py`, reads and checks them. It is copied into the
  five services that show any of it, because they share no package; a test compares the copies.
- Run time for everything: prompts, mails, sign-in and static pages through the placeholders that
  exist there. In the chat page the name, logo and links are `<meta>` tags and the colours CSS
  variables in `index.html`, written when the page is published (`frontend/webui/publish.sh`) and
  in embedded mode by the gateway. The script reads them before anything is drawn.
- A value that cannot be used stops the service. Caddy cannot check values like that: its pages
  escape them and show only links that begin like one, and the logo's file name is compared for each
  request instead of being put into the Caddyfile.
- The name has few characters (letters, digits, space, `.`, `+`, `-`), because it also goes into
  mail headers and into the installers of Munin Code.
- The name in User-Agent (`MuninBot`) is a setting of its own: other sites know it.
- Links to artifacts stay `/api/artifacts/...` in stored answers. A path prefix is added
  only when rendering, so stored chats need no migration.
- "Munin", its licence, its source and the citation stay in Settings, Credit, under every name
  and also without one. Munin Code keeps its name.
- Internal names stay (`MUNIN_*`, `X-Munin-*`).

## Alternatives

- **All at build time.** Prompts and mails would need their own builds.
- **Settings over the network.** The chat page would show the wrong name before they load.
- **The name at build time for the chat page.** Every installation would have to build it, and
  ready-made images would not help.

## Consequences

- CI renders prompts, tool descriptions, mails and pages with another name and searches them for
  "Munin", and searches the source for it. Exceptions are in a list with a reason each.
- Without settings prompts, sign-in pages, mails and static pages are byte-identical to before.
  `index.html` has five more tags, and Settings, Credit says where Munin comes from.
- A chat page that is copied without `publish.sh` has no own name.
