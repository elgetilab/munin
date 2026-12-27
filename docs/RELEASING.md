# Making a release

1. Pick the version. A change to anything listed as stable (BACKEND-API.md section 1a)
   that can break an edition needs a new major version ([ADR 0002](adr/0002-public-contract.md)).
2. In one commit on `main`: `VERSION` in `backend/retrieval/version.py`, `version` and
   `date-released` in `CITATION.cff`, "Unreleased" in `CHANGELOG.md` becomes
   `[X.Y.Z] - date` with a link at the bottom, and "For downstream editions" is complete.
3. `python3 scripts/check_version.py --tag vX.Y.Z` says ok.
4. If a store changed, its schema version went up and `scripts/tests/test_upgrade.py`
   starts from the previous release ([ADR 0003](adr/0003-migrations.md)).
5. Tag that commit and push the tag. CI runs in full, then the images are published.
   A new package on ghcr.io starts private: make it public once, in its settings.
6. Next commit: `VERSION = "X.Y+1.0-dev"` and a new "Unreleased" section.

A published version never changes. A mistake is fixed by the next one.
