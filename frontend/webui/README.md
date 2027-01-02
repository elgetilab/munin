# Munin chat UI

React + TypeScript + Vite. The chat, the knowledge browser, settings and the
admin panel, served by Caddy as static files from `frontend/static/chat/`.

```bash
npm ci
npm run dev        # http://localhost:5173; /api goes to 127.0.0.1:18080 (vite.config.ts)
npm test           # vitest unit tests
npm run e2e        # Playwright against a production build, backend mocked (e2e/)
npm run build      # writes ../static/chat/ (emptied first)
```

Deployments do not need Node on the server: the `webui` compose profile builds
the same bundle in a container (`Dockerfile`).

**Site URLs.** `src/lib/urls.ts` derives the auth service and the sibling sites
at runtime from the host the UI is served on: on `chat.lab.example.edu` it
calls `auth.lab.example.edu`. Nothing is baked in, so one build works on any
domain that follows the subdomain layout. Layouts that do not (the single-host
`http://localhost` setup) set `VITE_*` overrides; see `.env.example`.

**Under a path.** The same build also runs under a path of another site, for a host
application that shows Munin in a tab (`docs/adr/0016-embedded-mode.md`). The server
writes the path into two `<meta>` tags of `index.html`, and `src/lib/base.ts` reads
it. Write app addresses (`/c/<id>`, `/api/...`) and hand them to that module:
`appUrl`, `storedUrl`, `pushUrl`, `replaceUrl`, `appLocation`.
`src/addresses.test.ts` fails on code that goes around it, and the browser tests
run at `/` and at `/munin/`.

There, parts of the page are missing: the login, the accounts and the site around it
are the host's. `src/lib/installation.ts` says what there is; a component asks `HAS`
for the thing it shows. `e2e/host.spec.ts` opens every panel, and a request that the
gateway refuses in this mode fails any browser test.

An installation may also lack a pack, for example the paper corpus
([ADR 0015](../../docs/adr/0015-packs.md)). The server says so after the page has loaded, so a
component asks `usePacks()` from the same file, and a request to an address of a pack waits for
`knownPacks()`. `installMocks(page, { packs: [] })` gives a browser test such a server.

The API itself is same-origin (`/api`, `/paper`) and needs no configuration.
The backend contract it follows is
[`shared/docs/BACKEND-API.md`](../../shared/docs/BACKEND-API.md).
