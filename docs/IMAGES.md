# Ready-made images

From v1.1.0 on, every release tag publishes these to `ghcr.io/elgetilab`, for
x86-64. They are built by `.github/workflows/release.yml` from the tagged source, after the
full CI has passed. Why: [ADR 0001](adr/0001-pinning-munin.md).

| Image | Used by |
|---|---|
| `munin-retrieval` | backend API, paper pipeline |
| `munin-sandbox` | Python sandbox |
| `munin-llm-claude` | optional adapter for the Claude API |
| `munin-auth`, `munin-gateway`, `munin-upload` | frontend services |

The web UI, voice, the safeguard model, the tunnel, the knowledge map and the failover
proxy are still built locally. The checkout stays necessary: compose files, personas and
scripts come from it.

## What is not in them

No papers, chats, uploads, accounts, settings, secrets or model weights. Those live in
volumes and `.env`. The paper crawler is not in an image either. `munin-retrieval` contains
`scihub.py`, which does nothing unless `SCIHUB_ENABLED=1`; build the image yourself with
`--build-arg WITH_SCIHUB=0` to have one without it.
`backend/scripts/ci/check_image.sh` checks this and stops a release that breaks it.

## Licences

Munin itself is Apache-2.0 (`LICENSE`, `NOTICE`). The images also contain other people's
software under its own licences. Each release run lists every package and its licence, and
keeps the list with the run. Licence texts are inside the images: Debian packages under
`/usr/share/doc/<package>/copyright`, Python packages in their `*.dist-info` folders.

Worth knowing:

- **Tesseract's language data** (Apache-2.0) for German and English is in `munin-retrieval`. For other
  languages see [ops/OCR.md](ops/OCR.md).
- **Ghostscript** (AGPL-3.0) is in `munin-retrieval`, unmodified from Debian, called by
  OCRmyPDF as a separate program. Source: the Debian package in the version the list names.
- **pingouin** (GPL-3.0) is in `munin-sandbox`, unmodified from PyPI, as Python source.
- **TeX Live** in `munin-sandbox` comes from Debian; its parts have many free licences.
- **PyTorch** is the CPU build. The one PyPI installs by default brings NVIDIA's
  proprietary libraries. The container has no GPU, so nothing is lost. A local build still
  uses the PyPI version unless `TORCH_INDEX_URL` is set.
