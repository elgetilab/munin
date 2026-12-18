# Munin Code: Qwen Code, branded and connected to the Munin API

Status: plan approved 2026-12-18, step 1 in progress.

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
   Existing Qwen Code settings are merged, with a backup, not overwritten.
5. **Docs.** Guide section: install, first session, update, uninstall,
   troubleshooting.

Windows needs one manual test run on a real Windows machine before announcing.
