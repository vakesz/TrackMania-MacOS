---
name: release
description: Bump the TrackMania Mac release version (pyproject.toml, uv.lock) and walk through the release order for runtime archives, tag and hub zip. Run as /release X.Y.Z.
disable-model-invocation: true
---

Target version: $ARGUMENTS. If it's empty, show the current `[project] version` in `pyproject.toml` and ask for the new one.

## Bump

1. Check the tree is clean and `main` is up to date with `origin/main`. A release builds from a pushed commit, so local-only work would end up in no published source. Then run `make check`, before the bump: afterwards `tests/test_hub_package.py` fails until the hash PR (Publish step 2) is merged.
2. Write the new version to `[project] version` in `pyproject.toml`, then run `uv lock`. `uv.lock` records the project version too, and `tests/test_project.py` fails if the two differ.
3. Run `uv run --frozen --group test pytest -q tests/test_project.py` (it checks the versions match).
4. Show the diff (only `pyproject.toml` and `uv.lock` should change). Ask before committing it as `Release X.Y.Z` on `main`, and ask again before pushing. Release bumps are the one kind of commit that goes straight to main, without a PR.

## Publish (manual, list these for the user; don't run them)

These take hours and use signing credentials, so hand them over as a checklist (source: `docs/building.md` "Release order", which is authoritative):

1. From the clean, pushed `Release X.Y.Z` commit: `make build && make package`. This produces `.build/dist/trackmania-mac-X.Y.Z-{runtime,source}.tar.xz` and their `.sha256` files.
2. Copy the two lines from the `.build/dist/*.sha256` files (runtime first, then source) into `config/release-assets.sha256` and merge it through a PR, for example on `release/X.Y.Z-hashes`. `tests/test_hub_package.py` fails until the file names the current version; the file is left out of the build inputs, so editing it doesn't invalidate the build.
3. Attach both `.tar.xz` archives to GitHub release `vX.Y.Z`.
4. Push tag `vX.Y.Z` from the merged commit. `.github/workflows/release-hub.yml` checks that the tag equals `v` plus the `pyproject.toml` version, checks both assets against `config/release-assets.sha256`, pins the runtime digest into the hub, signs it and attaches `TrackMania-Mac-*.app.zip`. Re-run it if it started before the archives were attached.

Attach the archives (step 3) and merge the hash PR (step 2) before pushing the tag. The hub downloads its runtime archive on first launch, so a hub published before its archive breaks every new install, and the workflow fails when the hash file does not match the assets.

`uv run` needs Python 3.12 or newer; `uv` finds or installs one.
