#!/bin/bash
# Decide which check.yml jobs a change needs. Reads changed paths, one per
# line, on stdin and prints `job=true|false` lines for $GITHUB_OUTPUT.
#
# Rules go from specific to general. A path no rule names runs the scripts
# check, so a new kind of file is never silently untested. Only files that
# nothing in CI reads (docs, the rest of the website, workflow-only files) run
# nothing.
set -euo pipefail

scripts=false package=false swift=false c_helpers=false x87=false patch_apply=false

every_job() {
  scripts=true package=true swift=true c_helpers=true x87=true patch_apply=true
}

while IFS= read -r path; do
  test -n "$path" || continue
  case "$path" in
    .github/workflows/check.yml | .github/scripts/*.sh)
      every_job ;;
    # Packaging the hub does not go through make.
    Makefile)
      scripts=true swift=true c_helpers=true x87=true patch_apply=true ;;
    # package adds building the app bundle to the check job.
    # Python tests read some Swift sources too.
    src/swift/Tests/*)
      scripts=true swift=true ;;
    src/swift/*)
      scripts=true package=true swift=true ;;
    # What else the hub bundle is built from. tests/test_payload.py runs the
    # staged launcher on every scripts check, so other launcher sources stay out.
    src/shell/tools/package-app.sh | src/shell/lib/apps/payload.sh \
      | src/shell/lib/plist.sh | src/shell/lib/version.sh | assets/* \
      | tests/test_hub_package.py)
      scripts=true package=true ;;
    # The project version in pyproject.toml ends up in the bundle.
    pyproject.toml)
      scripts=true package=true x87=true ;;
    # runtime_builder holds the fetch logic the patch-apply test mirrors.
    src/python/trackmania_mac/build/runtime_builder.py)
      scripts=true c_helpers=true patch_apply=true ;;
    # The MinGW flags in check.yml mirror these two files, and the Python
    # tests read src/c too. The c-helpers job also checks only the Nations
    # ESWC particle patch against the code it is built from.
    src/c/* | src/python/trackmania_mac/session/monitor.py \
      | src/python/trackmania_mac/build/sse_particles_builder.py | config/exe-patches/tmn-eswc/*)
      scripts=true c_helpers=true ;;
    # The Swift tests decode the snapshot fixture the Python tests emit.
    tests/fixtures/hub/*)
      scripts=true swift=true ;;
    # A pin bump in config/sources.json can break any component's patches.
    config/sources.json)
      scripts=true x87=true patch_apply=true ;;
    # What the native x87sidecar test reads or runs under.
    tests/test_x87_patch.py | patches/x87sidecar/* | uv.lock)
      scripts=true x87=true ;;
    # What the patch-apply test fetches and applies. x87sidecar stays out:
    # its own test and job cover it.
    patches/wine/* | patches/d9vk/* | patches/dxvk-x32/* | patches/dxvk-x64/* \
      | patches/moltenvk/* | tests/test_runtime_patches.py)
      scripts=true patch_apply=true ;;
    src/* | tests/* | config/* | patches/*)
      scripts=true ;;
    # Tests read the website title artwork and the issue forms.
    website/assets/titles/* | .github/ISSUE_TEMPLATE/*)
      scripts=true ;;
    website/* | docs/* | *.md | LICENSE | licenses/* | .claude/* | t3.json \
      | .github/workflows/pages.yml)
      ;;
    *)
      scripts=true ;;
  esac
done

printf 'scripts=%s\npackage=%s\nswift=%s\nc-helpers=%s\nx87=%s\npatch-apply=%s\n' \
  "$scripts" "$package" "$swift" "$c_helpers" "$x87" "$patch_apply"
