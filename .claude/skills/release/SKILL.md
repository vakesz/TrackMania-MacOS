---
name: release
description: Bump the TrackMania Mac release version (pyproject.toml, uv.lock) and walk through the release order for runtime archives, tag and hub zip. Run as /release X.Y.Z.
disable-model-invocation: true
---

Target version: $ARGUMENTS. If it's empty, show the current `[project] version` in `pyproject.toml` and ask for the new one.

## Bump

1. Check the tree is clean and `main` is up to date with `origin/main`. A release builds from a pushed commit, so local-only work would end up in no published source. Then run `make check`, before the bump: afterwards `tests/test_hub_package.py` fails until the hash PR (step 3 of the release order) is merged.
2. Write the new version to `[project] version` in `pyproject.toml`, then run `uv lock`. `uv.lock` records the project version too, and `tests/test_project.py` fails if the two differ.
3. Run `uv run --frozen --group test pytest -q tests/test_project.py` (it checks the versions match).
4. Show the diff (only `pyproject.toml` and `uv.lock` should change). Ask before committing it as `Release X.Y.Z` on `main`, and ask again before pushing. Release bumps are the one kind of commit that goes straight to main, without a PR.

## Publish (manual, list these for the user; don't run them)

These take hours and use signing credentials. Read "Release order" in `docs/building.md` and hand over its steps after the bump as a checklist, from `make build` and `make package` to the tag, with X.Y.Z filled in. Build from the clean, pushed `Release X.Y.Z` commit.

`uv run` needs Python 3.12 or newer; `uv` finds or installs one.
