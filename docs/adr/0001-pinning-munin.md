# 0001: Editions pin a git tag and build locally

- Status: **proposed**
- Date: 2026-12-27
- Slices: A2, B8

## Context

A downstream edition must take a Munin release and move to the next one without merge
conflicts. RELEASE-PLAN.md decided that users build their own images and that nothing is
published to a registry or as a pip package. The compose files already take their build
folders from `MUNIN_*_SRC` variables.

## Decision

- An edition holds Munin as a git submodule at a release tag, plus its own override
  compose file, `.env`, personas, skills, cases and extension package.
- Extension code with dependencies goes into an image built `FROM` the locally built
  retrieval image. A mounted folder is for development.
- "Changing one version number" means moving the submodule to the next tag.
- CI builds a sample edition this way (B8).

## Alternatives

- **Publish a base image.** Easier to consume, but reverses a recorded decision and adds
  a registry, image scanning and licence duties. It can be added later without changing
  this layout.
- **Pip package.** Retrieval is a flat folder of modules, not a package. Large change,
  little gain.
- **Fork.** This is the merge-conflict problem itself.

## Consequences

- Editions need git and a local build.
- Compose service names, volumes and `MUNIN_*_SRC` become part of what must stay stable.
