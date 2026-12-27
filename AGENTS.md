# TrackMania Mac

`CLAUDE.md` is a symlink to this file, so Claude Code, Codex and other agents read the same rules.

Runtime (patched Wine + D9VK + DXVK d3d11/dxgi + MoltenVK + x87sidecar) and native Swift hub app for a collection of TrackMania games on Apple Silicon. `tmnf` (Nations Forever), `tmu` (United Forever), `tmn-eswc` (Nations ESWC), `tm-sunrise-extreme` (Sunrise eXtreme) and `tm-original` (TrackMania Original) and `tm-2020` (Trackmania 2020, through Ubisoft Connect) are the supported title ids, and the others are unsupported.

## Commands

- `make check` runs `check-scripts` (`check-lint`: shellcheck, ruff, mypy; `check-python`: pytest; `check-cli`: `tests/test-cli.sh`) and `check-swift` (swiftlint, swift test). Needs `shellcheck`, `uv`, `swiftlint`.
- CI runs each job only when its files change; `.github/scripts/ci-areas.sh` maps paths to jobs (tested by `tests/test_ci_areas.py`). A new file type that a job must check needs a rule there.
- Run the heavy checks (`make check-scripts`, `make check-swift`, `tests/test_runtime_patches.py` with `RUNTIME_PATCHES_REQUIRED=1`) one after another, never side by side or beside a build. The session tests have real deadlines, and a starved machine fails them. After such a failure rerun only the failed tests, on an idle machine.
- Always `uv run --frozen --group <test|lint|typecheck> ...`; the repo is not pip-installed. Single test: `uv run --frozen --group test pytest -q tests/test_titles.py -k NAME`.
- Swift: `swift test --package-path src/swift --filter HubUITests`; lint with `(cd src/swift && swiftlint lint --strict --quiet)`.
- Run Python modules as `PYTHONPATH=src/python python3 -m trackmania_mac.<pkg>.<module>`.
- Don't run unless asked: `make build`/`package` (hours, full Xcode), `make appbundle`/`zip`, and `make install`/`play`/`smoke`/`setup`/`diag` etc. (they touch the real prefix under `~/Library/TrackManiaMacOS`).
- Title commands (`install`, `play`, `uninstall` and so on) run from a checkout with the real home folder will migrate an existing install from an earlier release into `~/Library/TrackManiaMacOS`, unless `TRACKMANIA_MAC_ROOT`, `_PREFIX` or `_USERDATA` is set. Use a scratch `HOME` for experiments.

## Architecture rules

- Layers: Swift hub → `trackmania-mac hub snapshot|run|migrate|clean` → shell CLI (`src/shell/`) → Python (`src/python/trackmania_mac/`) → runtime. Each layer calls the one below and never duplicates its rules.
- The Swift hub is a pure UI adapter: it only calls `trackmania-mac hub snapshot` (read-only, never starts Wine), `trackmania-mac hub run TITLE ACTION [flags]` (flags in `docs/hub-app.md`, including `--openplanet on|off` for `install`), `trackmania-mac hub migrate` and `trackmania-mac hub clean downloads|runtimes|logs`. No install logic in Swift. Contract: `docs/hub-app.md`; changing it means updating `hub/{snapshot,run,__main__}.py`, Swift `HubModels.swift`/`HubStorage.swift`/`HubBackend.swift`, `tests/fixtures/hub/snapshot.json` (regenerate with `UPDATE_HUB_FIXTURE=1 uv run --frozen --group test pytest -q tests/test_hub_backend.py -k fixture`) and both test suites.
- `config/titles/*.json` is the only source of title facts: app names, bundle IDs, executables and installers (default paths derive from the title id; the `legacy_*` fields are read only by the migration). Swift sees it only via the snapshot. Set `TRACKMANIA_MAC_TITLE` before computing any title-dependent path.
- Shell: prefix-mutating commands go through `require_owned_prefix` + `guard_prefix_operation`; close `TRACKMANIA_MAC_OPERATION_FD` before exec'ing wine/wineserver so a detached wineserver doesn't hold the lock.
- Every default location is under `~/Library/TrackManiaMacOS` (`games/<id>/prefix`, `saves/<id>`, `runtime/<version>`, `launchers/`, `icons/`, `cache`, `logs`); `hub/paths.py` and `src/shell/lib/common.sh` compute them and must agree.
- Environment overrides (`TRACKMANIA_MAC_*`, including `TRACKMANIA_MAC_TITLES_DIR`) and anything a game writes inside its own Wine prefix are trusted local-user surfaces: whoever can set them or write the prefix already runs as the user. Env scrubbing in `hub/run.py` keeps the hub's own view consistent; it is not a security boundary against the local user.
- Python 3.12 or newer (ruff and mypy target 3.12).

## Invariants enforced by tests/CI

- `pyproject.toml` version == `trackmania-mac` version in `uv.lock` (run `uv lock` after bumping).
- `REVISION` in `tests/test_x87_patch.py` == x87sidecar revision in `config/sources.json`.
- MinGW flags in `.github/workflows/check.yml` must match `runtime_builder.SESSION_CFLAGS` and `monitor.GAME_STATE_CFLAGS` (`tests/test_mingw_flags.py`).
- `website/assets/titles/<id>.svg` is byte-identical to `assets/titles/<id>.svg`, and both issue forms list every supported title (`tests/test_title_assets.py`, `tests/test_issue_templates.py`).
- Every `curl` invocation in the shell and Python under `src/` must pass `-q` as its first argument (`tests/test_supply_chain.py`).
- Every title needs `assets/titles/<id>.svg`.
- `tests/test_naming.py` fails on a stray old name (`tmnf` package or CLI, `TMNF_*`, `.tmnf-*`, `local.tmnf.*`, `MacTMNF`) outside its labelled allow-list. Only the title id `tmnf` and what derives from it keep the name.
- Names of earlier releases are recognised only in `src/python/trackmania_mac/legacy.py`, `src/shell/lib/legacy.sh` and `src/swift/Sources/TrackManiaHub/HubLegacy.swift` (the current marker names are in `trackmania_mac/markers.py`); the allow-list also covers the registry's `legacy_*` fields and test fixtures.
- Runtime patches apply in sorted filename order from `patches/<component>/`, and CI proves it: the `patch-apply` job fetches each pinned source in `config/sources.json` and applies its patches (`PatchApplyTests` in `tests/test_runtime_patches.py`, gated on `RUNTIME_PATCHES_REQUIRED=1`; x87sidecar is covered by `tests/test_x87_patch.py` instead).
- `patches/dxvk-x32/0001-*.patch` and `patches/dxvk-x64/0001-*.patch` are byte-identical (the two components exist so each gets the right patch set in sorted order).
- The `connect-idle.c` MinGW flags in `.github/workflows/check.yml` must match `runtime_builder.CONNECT_IDLE_CFLAGS`.
- The Ubisoft Connect and Openplanet installers are the only downloads not pinned by hash (`install/unpinned.py`): https and a host allow-list for both, plus an Authenticode publisher check for Ubisoft Connect. Openplanet's installer is unsigned. Say so in `docs/download-links.md` and label the exception in `tests/test_supply_chain.py`. Pin everything else.
- Every Wine patch that changes behaviour for titles without the `wine_fast_paths` registry flag has an off-switch, set in `src/shell/lib/common.sh`. A patch is exempt only when its header states why older titles cannot take its new path (Wine 0014 and 0015, which only change what Ubisoft Connect does) or why the old behaviour is preserved (Wine 0005); `docs/runtime.md` records the exemption. A new global Wine patch needs a switch and a line there unless its header makes that case.
- `~/Documents` is read only while migrating a Trackmania2020-MacOS install, never at install, because the read triggers macOS's privacy prompt.

## Conventions

- Shell stays shellcheck-clean. Python files are formatted with `ruff format` when edited.
- Docs and UI text: sentence-case headings, plain wording, no decorative language.
- Branches: `type/short-desc` (`fix/`, `feat/`, `improve/`, `ci/`, `hub/`). Changes land via squash-merged PRs; only `Release X.Y.Z` bump commits go straight to main.
- Commit messages in the imperative mood that explain the why.
- Never commit game files, installers, Wine prefixes, or anything under `.build/`.
