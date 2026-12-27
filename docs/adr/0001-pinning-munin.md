# 0001: Editions pin a release tag; images are published and can be built locally

- Status: **accepted** 2026-12-27
- Date: 2026-12-27
- Slices: A2, B8

## Context

A downstream edition must take a Munin release and move to the next one without merge
conflicts. RELEASE-PLAN.md decided that users build their own images and that nothing is
published to a registry or as a pip package. On 2026-12-27 the owner decided to publish
images from v1.1.0 on. The paper corpus and all user data live in volumes, not in images. The compose files already take their build
folders from `MUNIN_*_SRC` variables.

## Decision

- An edition holds Munin as a git submodule at a release tag, plus its own override
  compose file, `.env`, personas, skills, cases and extension package.
- From v1.1.0, CI publishes the images of each release tag. They are never built from
  a working copy. Building locally keeps working and stays documented.
- Extension code with dependencies goes into an image built `FROM` the retrieval image of
  the same release. A mounted folder is for development.
- Python packages are still not published.
- "Changing one version number" means moving the submodule to the next tag; the image tag
  follows from it.
- CI builds a sample edition this way (B8).

## Alternatives

- **Local builds only** (the 2026-10-02 decision). Less upkeep, but every edition rebuilds
  everything, and two builds of one tag can differ.
- **Pip package.** Retrieval is a flat folder of modules, not a package. Large change,
  little gain.
- **Fork.** This is the merge-conflict problem itself.

## Consequences

- A release job, image scanning and rebuilds for security fixes become regular work.
- Before the first publish: list the licences of bundled software (Ghostscript is AGPL),
  and check that no image contains secrets, seed files with names, or model weights whose
  licence forbids it. The Sci-Hub code reaches containers by mount, not by image, and
  that has to stay so.
- Compose service names, volumes and `MUNIN_*_SRC` become part of what must stay stable.
