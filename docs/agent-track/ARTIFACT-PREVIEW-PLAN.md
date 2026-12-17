# Live HTML preview, fenced-block artifacts, and panel additions

Status: Phases 1 and 3 BUILT 2026-12-16 on `varghele/artifact-upgrade` (not
deployed); Phase 2 and 4 not started. Decisions Q1-Q8 answered 2026-12-16 (Q1
changed from the default: bundle Chart.js and Plotly now). Build notes at the end.

Prompted by a comparison with Open WebUI (`main` at f8e9e6c, 2026-12-08). Its
artifacts are a client-side preview of the `html`/`svg` fences in a reply: an
iframe with a CSP, sandbox permissions as user settings, SVG pan and zoom,
fullscreen, and a pane that opens once when a fence closes. It stores nothing:
"versions" are just the blocks in the chat. Munin is ahead on storage
(snapshots, user edits, search/replace `edits`, `base_version`), and behind on
rendering: a `text/html` artifact shows as plain text.

## What production looks like (chats.db, read-only, 2026-12-16)

- 45 model-written `text/html` + `image/svg+xml` artifacts (17 HTML, 28 SVG);
  2 of them ever reached v2.
- The 17 HTML ones are single-file pages: 13 Pong games, a football simulator,
  a blog template, a demo outline. None loads a script from a CDN.
- 21 sandbox-generated `text/html` files, mostly Django templates from one
  coding chat (`office_admin/.../templates/*.html`). Those are not pages and
  must not auto-render.
- Fenced HTML in replies is rare: 4 of 3,593 assistant replies contain
  ```` ```html ````, 2 of them complete pages; 0 contain ```` ```svg ````. The
  prompt already steers HTML into `create_artifact`, so the fenced path is a bet
  on reliability and on fewer tool calls for the small model, not on demand we
  can see today. Phase 2 is gated on an eval for that reason.

## Goals

1. An HTML artifact runs live in the side panel, sandboxed, with a Source view.
2. The model can make a page or a figure by writing one fenced block, with no
   tool call, and still get a stored, versioned artifact it can edit later.
3. Fullscreen, SVG pan and zoom, a Preview/Source toggle, and the panel opening
   by itself when a preview is ready.

Not in scope: diffs between versions, sharing artifacts across chats or
publishing them, network access from previews, React/JSX artifacts.

---

## Phase 1: Live HTML preview (frontend only)

### 1.1 The document the preview runs in

New `buildHtmlPreviewDocument(html)` in `frontend/webui/src/lib/widgetDocument.ts`,
next to `buildWidgetDocument`, same security model:

- Runs in the existing `WidgetFrame` pattern: `sandbox="allow-scripts"`, so an
  opaque origin with no cookies, no storage, no access to the app DOM.
- CSP as a `<meta>` placed as the **first** element of `<head>`, before any
  model text. For a full document (`<html`/`<head>` present) it is injected
  there; a fragment is wrapped in a skeleton. A `<meta>` CSP the model writes
  itself can only tighten the policy (policies intersect), never loosen it.
- Policy: `WIDGET_CSP` plus `font-src data:` and `media-src data: blob:`. So no
  `fetch`, no external `<img>`, no beacons, no CSS `url()` to the network,
  `base-uri 'none'`, `form-action 'none'`.
- A small runtime script (inline, before the model's scripts):
  - forwards `securitypolicyviolation` events to the parent, so the panel can
    say "This page tried to load cdn.example.org/x.js; previews have no
    network" instead of showing a blank frame;
  - forwards uncaught errors the same way (shown as a quiet "1 script error"
    line with the message on hover; also used by the Phase 4 eval);
  - intercepts link clicks and posts `{type: 'link', href}`; navigation inside
    the frame is blocked (see Q5 for what the parent does with it).
- White page background unless the page sets one, like Open WebUI: these are
  pages the model designed, not app chrome, so they do not follow the theme.

### 1.2 Where it shows

`ArtifactPanel.tsx`, `ArtifactContent`:

- `text/html`, model-written: Preview by default, Source as the other tab.
- `text/html`, sandbox-generated: Source by default, Preview on click. The
  bytes come from `external_url` (as PDFs do today). Reason: the production
  sandbox HTML is mostly server templates (`{% block %}`), which render as junk.
- Height: the panel's full content area (`h-full`, min 60vh).
- `InlineArtifacts.tsx`: an HTML artifact keeps its card (no inline frame in the
  transcript: a running game or animation in every old message costs CPU and
  battery). The card gets a "Preview" label and opens the panel.

### 1.3 Bundled libraries (Q1: Chart.js and Plotly, decided 2026-12-16)

- npm deps `chart.js` (UMD build) and `plotly.js-dist-min`, each pinned to one
  exact version; NOTICE gets both (MIT).
- `buildHtmlPreviewDocument` scans the page for `<script src>` tags naming one
  of them on a known CDN (jsdelivr, unpkg, cdnjs, `cdn.plot.ly`), replaces the
  tag with the bundled code inline, and leaves the CSP with no network. The
  code is a lazy `?raw` import, as `ProteinViewer` loads 3Dmol, so it is
  fetched (from our own origin, by the app) only when a page uses it:
  Chart.js about 210 KB, Plotly about 4.8 MB (`plotly.js-dist-min` 4.3.0).
- A page asking for a different major version gets ours, and the notice line
  says so ("Chart.js 3.9 requested, 4.x provided"); API breaks between majors
  are possible, which the Phase 4 render check will show.
- Sandbox HTML benefits too: Plotly's `write_html(include_plotlyjs='cdn')`
  output previews with no change in the sandbox.
- Prompt (2.4 and the `create_artifact` description): "Chart.js and Plotly are
  available: load them with their usual CDN `<script src>`; nothing else loads."
- Tests: each CDN URL form is rewritten; an unknown CDN stays blocked and is
  named in the notice; a Chart.js page and a Plotly page render in Playwright.

### 1.4 Tests

- `widgetDocument.test.ts`: CSP precedes every model byte for both full docs and
  fragments; a model `<meta>` CSP and a `<base href>` do not loosen anything;
  `</script>` inside model JS does not break out of the runtime script.
- `ArtifactPanel.test.tsx`: the Preview/Source default per source; sandbox HTML
  fetches bytes only on Preview.
- Playwright (`e2e/artifacts.spec.ts`): a Pong-style page renders and its
  script runs; a `fetch('https://example.org')` is blocked and the notice
  appears; clicking a link does not navigate the app or the frame.

---

## Phase 2: Fenced-block artifacts (backend + frontend)

### 2.1 Which fences count

New `backend/retrieval/fenced_artifacts.py`, a pure function over the final
reply text:

- Closed ```` ```html ````, ```` ```svg ````, and ```` ```xml ```` containing
  `<svg`. Fences inside `<details>`/thinking text are ignored, and so is an
  unclosed fence (a cut-off stream).
- **Registered as an artifact** only if it is a complete page: it has `<html`
  or `<body`, or it is an `<svg>` root element, or it has 30+ lines with a
  `<script>` or `<style>` (Q2). Short snippets ("how do I make a form") stay
  plain code blocks.
- Every `html`/`svg` code block, registered or not, gets a **Preview** button in
  `Markdown.tsx`'s `CodeBlock` that opens it in the panel, client-side only
  (the Open WebUI behaviour, covers ephemeral chats too).
- `css`/`js` fences directly after a registered `html` fence in the same reply
  are merged into it (`<style>` before `</head>`, `<script>` before `</body>`),
  as Open WebUI does, since models often split a page that way.

### 2.2 Registration and versions

Runs in `chat_service.py` after the reply is final and before the
phantom-URL/claim audits (around line 4290), not in ephemeral chats, and not on
a stream error or a cancel:

- Title: the page's `<title>`, else the first `<h1>`, else `HTML page` /
  `SVG figure`, truncated to `MAX_TITLE_CHARS`.
- If the conversation already has a model-written artifact with the same
  content type and title (whether `create_artifact` made it or an earlier
  fence did), the block becomes a **new version** of it (`created_by
  'assistant'`, `change_summary 'rewritten in reply'`). Otherwise a new
  artifact. (Q4.)
- Stored with `source = 'model_written'`, so `read_artifact`,
  `update_artifact` `edits` and the ACTIVE ARTIFACTS block work on it unchanged.
- An `artifact_created` / `artifact_updated` SSE event, the same payloads as the
  tool path, so the panel and the card update live.
- Behind `MUNIN_FENCED_ARTIFACTS` (default off until Phase 4 says on).

### 2.3 What the stored message holds (Q3)

The fence in the saved reply is replaced with a marker line,
`[[artifact:art_xxx v2]]`, and the client gets the saved text through the
existing `answer_revised` event:

- **Transcript:** `Markdown.tsx` renders the marker as the artifact card
  (title, version, Preview). Copy-message and `printPdf.ts` export expand it to
  the title and version, not the code.
- **History sent to the model** (`assemble_context`): the marker becomes
  `[HTML page "Pong" is artifact art_xxx, v2, shown to the user. To change it,
  call update_artifact with edits.]`. Without this, every earlier page is
  replayed in full each turn (a 9 KB Pong is about 2.5k tokens per turn), and
  the model's next change is another full rewrite instead of a small edit.
- **Claim audit:** `claim_audit.claimed_actions` treats a registered fence as
  backing an "artifact" claim, like a successful `create_artifact`, so "here is
  the page" is not annotated as unbacked.
- `turn_results.artifacts_of` and `InlineArtifacts` read the marker's artifact
  as a result of the turn, so a fenced page supersedes and is superseded like a
  tool-made one.

### 2.4 Prompt

- `build_artifact_summary_block`: one line, "For a web page, interactive demo or
  SVG figure you can also write it as one complete ```html or ```svg block in
  your reply: it is saved as an artifact and shown live. Keep CSS and JS inline;
  previews have no network."
- `create_artifact` description: `text/html` and `image/svg+xml` are shown live.
- No change to `edits` guidance: after the first version, edits go through
  `update_artifact` as today.

### 2.5 Tests

`tests/test_fenced_artifacts.py`: detection (thinking text, unclosed fence,
short snippet, `xml` with `<svg`, two pages in one reply), css/js merge, title
fallbacks, same-title becomes a version, ephemeral and stream-error skip, the
marker round trip (stored, history stub, export). `test_claim_audit.py`: a
fenced page backs the claim. Frontend: marker rendering, Preview button on
unregistered blocks.

---

## Phase 3: Panel additions

1. **Fullscreen** button in the panel header for HTML previews, SVG, images and
   widgets (`requestFullscreen` on the content container; Escape leaves).
2. **SVG pan and zoom**: wheel to zoom at the cursor, drag to pan, double-click
   to reset, buttons for keyboard users. Own component (about 100 lines of
   pointer and wheel handling on a CSS transform) rather than a dependency.
3. **Preview/Source toggle** for HTML, SVG and Markdown (Markdown today has no
   way to see its source). Remembers the last choice per content type.
4. **Auto-open**: the panel opens once per turn, when the first HTML/SVG
   artifact of the turn arrives (tool or fence), on xl screens only (the panel
   is modal below xl), never if the user closed the panel during this turn.
   A setting, "Open previews automatically", default on (Q7).
5. Keyboard and screen readers: the toggle is a tab list, the frame has the
   artifact title as its accessible name, the error/notice line is a live
   region; checked by the existing contrast and a11y e2e specs.
6. **Phones** (asked for 2026-12-16; applies below xl, where the panel is a
   modal that covers the chat, so it never opens by itself there):
   - **Ready notice instead of auto-open.** When the first HTML/SVG artifact of
     a turn arrives, a small bar above the composer says "Preview ready: Pong"
     with an Open button; it goes away after 8 s or on scroll, once per turn,
     and follows the same "Open previews automatically" setting.
   - **The card shows what it is.** An SVG card carries a real thumbnail (the
     SVG itself, already cheap via `svgDataUrl`). An HTML card shows a "Tap to
     run" poster with title, size and the bundled libraries it uses; nothing
     runs in the transcript (battery, as on desktop).
   - **Open goes straight to the preview, full screen.** iPhone Safari has no
     element fullscreen (`requestFullscreen` works on iPad, not iPhone), so on
     phones the preview opens as a fixed overlay covering the viewport
     (`100dvh`, safe-area padding) with a close button and a Source switch;
     where real fullscreen exists, the same button uses it. The overlay takes
     a history entry, so Back closes it (the existing overlay history
     pattern, c2b8a9e).
   - **Landscape** is allowed in the overlay (games and wide charts), and the
     frame resizes with it.
   - **Touch on SVG:** pinch to zoom, one-finger drag to pan, double-tap to
     reset; the page itself does not zoom underneath.
   - **Tests** (`e2e/responsive.spec.ts`, 390x844 and 844x390): the notice
     appears once and opens the overlay; Back closes it; the SVG card has a
     thumbnail and pinch/drag move it; an HTML card runs nothing until tapped;
     the composer is never covered by the notice.

---

## Phase 4: Measurement (decides the flag)

A bench track under `munin_bench` (no egress: `run --no-egress`), Sage as the
small model and Qwen4 as production, 3 replicates, compared at run level as the
userfail lesson requires:

- **Positive cases (about 20):** "make a page that...", "draw an SVG
  diagram of...", "a small simulation I can play with", each followed by a
  2-3 turn edit chain ("make the ball faster", "add a score").
- **Negative controls (about 10):** HTML/SVG how-to questions, a snippet in an
  explanation, a Django template. Nothing should register.
- **Metrics:** page renders without a script error or CSP block (headless
  Playwright loads the stored version and collects the runtime's messages);
  tool calls and output tokens per turn; edit-chain success (the requested
  change is present, checked mechanically where possible, judged otherwise);
  share of follow-up edits done with `edits` versus full rewrites;
  registration precision on the negatives.
- **Arms:** flag off (today: `create_artifact`) versus flag on.
- **Decision rule:** turn the flag on if render success and edit-chain success
  are not worse and tool calls or tokens are lower; otherwise keep the Preview
  button and drop registration.
- Server counters: `munin_fenced_artifact_total{kind, outcome}`
  (registered/versioned/skipped-snippet/skipped-ephemeral).

---

## Order and size

| Step | Touches | Size |
|---|---|---|
| 1. HTML preview | `widgetDocument.ts`, `ArtifactPanel.tsx`, `InlineArtifacts.tsx`, `package.json` (Chart.js, Plotly), NOTICE, tests | small to medium |
| 3. Panel additions + phones | `ArtifactPanel.tsx`, `InlineArtifacts.tsx`, new `SvgPanZoom.tsx`, new preview overlay and ready notice, `uiStore`, settings, `responsive.spec.ts` | medium |
| 2. Fenced artifacts | new `fenced_artifacts.py`, `chat_service.py`, `chat_context.py`, `claim_audit.py`, `turn_results.py`, `artifact_store.py`, `schemas.py`, `Markdown.tsx`, tests | medium |
| 4. Bench track + run | `munin_bench`, scorecard | medium |

Phases 1 and 3 ship first and stand alone (frontend deploy only). Phase 2 is
built behind the flag, deployed off (`deploy.sh retrieval` plus a frontend
deploy), and turned on only after Phase 4.

## Security notes

- The threat is HTML the model wrote, possibly steered by injected web or paper
  text. The frame has an opaque origin, so it cannot read cookies or the app.
  The CSP has no network sources, so it cannot exfiltrate by fetch, image,
  CSS or beacon. The sandbox blocks top navigation, popups and forms.
- The one channel left is a link the user clicks (Q5): its URL can carry data
  the page put there. With Q5's default the user sees the full URL before it
  opens.
- This is the same model as the protein and primer widgets, which are already
  live; the new piece is that the page's code is model text, not ours.

## Decisions (answered 2026-12-16; Q2-Q8 took the default)

- **Q1 Libraries in previews.** DECIDED: **bundle Chart.js and Plotly now**
  (1.3), still with no network.
- **Q2 Which fences register.** **Complete pages only** (rule in 2.1); every
  html/svg block gets a client-side Preview button. Alternative: register every
  html/svg block, as Open WebUI previews every one.
- **Q3 Stored reply.** **Marker replaces the fence** (smaller history, steers
  follow-ups to `edits`). Alternative: keep the fence in the message and add a
  `message.artifacts` column; simpler export, but the full page is replayed
  every turn.
- **Q4 Same title.** **New version of the existing artifact.** Alternative:
  always a new artifact (simpler, but the panel fills with "Pong Game" x5, as
  the production list already shows from `create_artifact`).
- **Q5 Links in previews.** **The parent shows the URL and opens http(s) links
  in a new tab after a click on a confirm chip**; other schemes are dropped.
  Alternative: block all links, as Open WebUI does.
- **Q6 Downloads from previews** (a page's own "export CSV" button).
  **Off** (no `allow-downloads`); the panel's Download button covers the
  page itself.
- **Q7 Auto-open.** **On, xl only, once per turn, with a setting.** Phones get
  their own behaviour instead (Phase 3 item 6, asked for 2026-12-16).
- **Q8 Flag default.** **Off until Phase 4**; Phases 1 and 3 have no flag.

## Build notes (Phases 1 and 3, 2026-12-16)

- **What a sandboxed page can still do.** The CSP stops every fetch, image,
  beacon and CSS load before it leaves the browser (the e2e test routes
  `example.org` and sees no request; Chromium reports the attempt as failed
  with `csp`). It cannot stop a page from navigating its own frame
  (`location.href = ...`): no CSP directive covers that. The host counts the
  frame's loads, puts the page back on a second one and says so, but the
  request for the new address has already gone. Same exposure as Open WebUI;
  the content is whatever the model wrote into the page.
- **Auto-open applies to every model-written document**, as the existing
  effect already did, not only to HTML/SVG: below xl it used to open the panel
  over the chat for any `create_artifact`, which is exactly what item 6 is
  about, so the bar replaces that for all of them.
- **The panel itself takes a history entry below xl**, not only the full-screen
  cover: on a phone the panel already covers the chat, and Back used to step
  the chat behind it.
- **Pan and zoom covers every image in the panel** (plots too), not only SVG.
- `plotly.js-dist-min` 4.x: a page asking for Plotly 2.x gets 4.3.0 and the
  version line says so; `newPlot` worked unchanged in the e2e test.
- The e2e fixture's `artifact_created` event carries no `source`, so the
  existing specs never exercised auto-open; the new spec sends
  `source: 'model_written'` like the backend.
