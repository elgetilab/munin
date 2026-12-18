# Munin Code: Qwen Code, branded and connected to the Munin API

Status: plan approved 2026-12-18, step 1 PASSED 2026-12-18.

## Goal

Any Munin user (every user has API access) installs a terminal coding agent with
one command on Windows or Linux and it works against the Munin API without
editing config files.

## Decisions (2026-12-18)

- Base: upstream Qwen Code (QwenLM/qwen-code, Apache-2.0), unmodified. No fork.
  Branding through its own white-label settings (`ui.customBannerTitle`,
  `ui.customBannerSubtitle`, `ui.customAsciiArt`, `ui.hideTips`).
- Name: "Munin Code", subtitle "powered by Qwen Code". Logo: the raven as
  terminal ASCII art.
- Platforms: Windows x64 and Linux (x64, arm64) first. Upstream ships standalone
  builds for both (no Node.js needed) with SHA256SUMS.
- Key: a dedicated, separately revocable key per install, named
  "Munin Code (<computer name>)".
- Versions: automatically promote a new upstream release as soon as our
  compatibility suite passes against the Munin API.
- Downloads: a copy of each promoted build hosted on our server (survives an
  upstream deletion), checked against upstream's SHA256SUMS.

## License and naming

Upstream binaries are used unmodified; we ship configuration only. The name
"Munin Code, powered by Qwen Code (Apache-2.0)" is a factual reference, not a
claim of endorsement. The hosted copies keep upstream's LICENSE and are
unaltered archives.

## Steps

1. **Compatibility check (gate).** Run the current upstream build headless
   against the Munin API in raw mode: file edit, shell command, several
   tool-call rounds, streaming, a long-context turn. Fix what breaks on our
   side. The checks become the version-gate suite.
2. **Version gate.** Daily cluster job: new upstream release -> download,
   verify SHA256, run the suite. Pass -> copy the build to the VPS and update
   `munin-code/latest.json` (version, URLs, sha256). Fail -> keep the previous
   version and alert.
3. **Connect code.** Chat Settings gets a "Munin Code" panel (Windows / Linux
   tabs) showing a one-line install command with a one-time code (15 min), never
   the API key. Gateway: create code (session auth), redeem code (public, rate
   limited) -> named key.
4. **Installers and launcher.** `install.ps1` and `install.sh` from our site, no
   admin rights: download the promoted build from our copy, verify sha256,
   write the settings (Munin provider with the window from /api/system,
   branding, usage statistics + models.dev refresh + auto-update off), add a
   `munin-code` command that checks `latest.json` on start and offers updates.
   Munin Code uses its own config folder (`QWEN_HOME`), so an existing Qwen
   Code setup is left untouched; nothing is merged.
5. **Docs.** Guide section: install, first session, update, uninstall,
   troubleshooting.

Windows needs one manual test run on a real Windows machine before announcing.

## Step 1 result (2026-12-18, upstream v0.30.6, linux-x64, public API with a user key)

Settings used (`$QWEN_HOME/settings.json`): `modelProviders.openai[0]` = id `munin`,
`baseUrl` `https://api.muninai.org/v1`, `envKey` `MUNIN_API_KEY`,
`generationConfig.contextWindowSize` 262144, `modalities.image` true;
`security.auth.selectedType` openai; `model.name` munin; usage statistics and
auto-update off; banner title "Munin Code", subtitle "powered by Qwen Code".

| Check | Result |
|---|---|
| Fix a bug, verify with a shell run (one-shot, JSON output) | pass, 4 requests, 3 tools (read, edit, shell), 6.7 s |
| Build a package with tests, iterate until pytest passes, run the CLI (stream-json) | pass, 11 tool rounds, 38 s; 10 tests pass when re-run independently |
| Long context: page through an 850 KB log with read_file, find one line | pass, 35 reads, ~400k prompt tokens over 7 requests, 0 errors, 68 s |
| Thinking | reasoning tokens reported, no parse errors |
| Branding | banner shows "Munin Code (v0.30.6)", "powered by Qwen Code", model name |

Findings:
- No server-side changes were needed.
- The gateway's `/v1/models` has no context window per model, so the window has
  to come from the settings file (the installer reads `/api/system`).
- Upstream's default interactive approval mode is "auto" (an LLM classifier,
  which runs on our model). Open: keep it or default to "ask before edits and
  commands" for less technical users.
- Not tested yet: the nightly window (Claude Haiku fallback through llm-failover
  in raw mode), the 429 quota message, image input, Windows.
- The version gate needs a long-lived service key on the cluster
  (cluster.env, added by the user).
