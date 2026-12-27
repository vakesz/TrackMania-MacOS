#!/bin/bash
# Native hub .app packager. No Homebrew, Wine build, or Rosetta is required.
# Signing: set TRACKMANIA_MAC_SIGN_IDENTITY="Developer ID Application: Name (TEAMID)"
# for distribution; otherwise ad-hoc signs. Notarization of the zip is opt-in
# via TRACKMANIA_MAC_NOTARIZE=1 with TRACKMANIA_MAC_NOTARY_PROFILE naming a notarytool keychain
# profile (xcrun notarytool store-credentials); no password is passed on argv.
#
# Commands:
#   build-unsigned  Build the unsigned .app (swift build, bundled Python, runtime
#                   pin). Needs no signing identity or credentials.
#   sign            Sign an already built .app, write the zip and its checksum,
#                   and notarize when TRACKMANIA_MAC_NOTARIZE=1. Builds nothing, so it can
#                   run in a separate process (or CI job) from build-unsigned.
#   appbundle       build-unsigned, then sign the app.
#   zip | all       build-unsigned, then sign (sign also writes the zip).
set -euo pipefail

PROJECT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"
# shellcheck source=src/shell/lib/version.sh
. "${PROJECT_DIR}/src/shell/lib/version.sh"
VERSION="$(trackmania_mac_project_version "$PROJECT_DIR")"
HUB_NAME="TrackMania Mac"
APP_DIR="${PROJECT_DIR}/.build/app/${HUB_NAME}.app"
DIST_DIR="${PROJECT_DIR}/.build/dist"
ZIP_NAME="TrackMania-Mac-${VERSION}.app.zip"
BUNDLE_ID="${TRACKMANIA_MAC_HUB_BUNDLE_ID:-local.trackmania-mac.hub}"
BUNDLED_PYTHON_VERSION="${TRACKMANIA_MAC_BUNDLED_PYTHON_VERSION:-3.12.14}"
HUB_ICON_SOURCE="${PROJECT_DIR}/assets/branding/AppIcon.icon"
HUB_MIN_MACOS=14.0

# shellcheck source=src/shell/lib/apps/payload.sh
. "${PROJECT_DIR}/src/shell/lib/apps/payload.sh"
# shellcheck source=src/shell/lib/plist.sh
. "${PROJECT_DIR}/src/shell/lib/plist.sh"

# Scratch directories this process created, removed on any exit including
# die(). Each subcommand starts with its own empty list: build-unsigned and
# sign may run in different processes, so nothing is shared between them
# except the .app directory on disk.
CLEANUP_DIRS=()
cleanup() {
  local dir
  for dir in ${CLEANUP_DIRS[@]+"${CLEANUP_DIRS[@]}"}; do rm -rf "$dir"; done
}
trap cleanup EXIT

TITLES_ART_DIR="${PROJECT_DIR}/assets/titles"
TITLE_ART_PX=512

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

bundled_python_root() {
  local python root
  if test -n "${TRACKMANIA_MAC_BUNDLED_PYTHON_ROOT:-}"; then
    root="${TRACKMANIA_MAC_BUNDLED_PYTHON_ROOT}"
  else
    command -v uv >/dev/null 2>&1 \
      || die "uv is required to bundle Python (or set TRACKMANIA_MAC_BUNDLED_PYTHON_ROOT)."
    uv python install --no-progress "$BUNDLED_PYTHON_VERSION" >&2
    python="$(uv python find --no-project --managed-python --resolve-links "$BUNDLED_PYTHON_VERSION")" \
      || die "Cannot find the managed Python $BUNDLED_PYTHON_VERSION installed by uv."
    root="$("$python" -c 'import sys; print(sys.base_prefix)')" \
      || die "Cannot resolve the managed Python runtime root."
  fi
  test -x "${root}/bin/python3" \
    || die "Bundled Python root must contain bin/python3: $root"
  "${root}/bin/python3" -c 'import hashlib, ssl, sys; assert sys.version_info >= (3, 12)' \
    || die "Bundled Python is not a usable Python 3.12+ runtime: $root"
  printf '%s\n' "$root"
}

stage_bundled_python() {
  local launcher root version
  launcher="$1"
  root="$(bundled_python_root)"
  version="$("${root}/bin/python3" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
  ditto "$root" "${launcher}/python"
  prune_bundled_python "${launcher}/python" "$version"
  compile_bundled_stdlib "${launcher}/python" "$version"
  test -x "${launcher}/python/bin/python3" \
    || die "Bundled Python was not staged into the hub."
  PYTHONDONTWRITEBYTECODE=1 "${launcher}/python/bin/python3" \
    -c 'import hashlib, ssl, sys, urllib.request, zipfile; assert sys.version_info >= (3, 12)' \
    || die "Bundled Python cannot run after staging."
}

prune_bundled_python() {
  # The native hub invokes only python3 and the standard library. Keep that
  # runtime intact, but do not ship Python's compiler headers, pip bootstrap,
  # Tk/IDLE, developer metadata, or the build machine's bytecode (see
  # compile_bundled_stdlib). The launcher sets PYTHONDONTWRITEBYTECODE, so a
  # hub action cannot later alter the app seal.
  local root="$1" version="$2" stdlib leftover
  stdlib="${root}/lib/python${version}"
  test -d "$stdlib" || die "Bundled Python standard library is missing: $stdlib"

  rm -rf "${root}/include" "${root}/share" "${root}/lib/pkgconfig" \
    "${stdlib}/config-${version}-darwin" "${stdlib}/ensurepip" \
    "${stdlib}/idlelib" "${stdlib}/lib2to3" "${stdlib}/pydoc_data" \
    "${stdlib}/site-packages" "${stdlib}/tkinter"
  # Tcl/Tk and its packages carry version numbers; glob so a Python bump
  # cannot silently ship them.
  (
    shopt -s nullglob
    rm -rf "${root}/lib/"{itcl,tcl,tdbc,thread,tk,Tix}* \
      "${root}/lib/"lib{tcl,tk}*.dylib "${stdlib}/lib-dynload/"_tkinter*.so
  )
  leftover="$(find "${root}/lib" -maxdepth 1 \( -iname '*tcl*' -o -iname '*tk*' \) ; \
    find "${stdlib}/lib-dynload" -iname '*tkinter*')"
  test -z "$leftover" || die "Tcl/Tk files survived pruning: $leftover"
  find "$root" -type d -name '__pycache__' -prune -exec rm -rf {} +
}

# Ship the standard library with bytecode. The sealed app never writes any, so
# without it every CLI call compiles the modules it imports again, which is most
# of a short command's CPU time. The files are never checked against their
# sources (unchecked-hash), because the seal covers both. The project's own
# modules get the same treatment (compile_payload_sources).
compile_bundled_stdlib() {
  local root="$1" version="$2"
  # A PYTHONPYCACHEPREFIX in the environment would send the files elsewhere.
  env -u PYTHONPYCACHEPREFIX "${root}/bin/python3" -m compileall -q \
    --invalidation-mode unchecked-hash -s "$root" -p python \
    "${root}/lib/python${version}" \
    || die "Cannot compile the bundled Python standard library."
}

build_hub_binary() {
  local bin_dir
  swift build --package-path "${PROJECT_DIR}/src/swift" -c release \
    --scratch-path "${PROJECT_DIR}/.build/swift" >&2
  bin_dir="$(swift build --package-path "${PROJECT_DIR}/src/swift" -c release \
    --scratch-path "${PROJECT_DIR}/.build/swift" --show-bin-path)"
  test -x "${bin_dir}/TrackManiaHub" \
    || die "Swift build did not produce TrackManiaHub: ${bin_dir}/TrackManiaHub"
  printf '%s\n' "${bin_dir}/TrackManiaHub"
}

svg_to_png() {
  local source="$1" side="$2" out="$3"
  sips -s format png -z "$side" "$side" "$source" --out "$out" >/dev/null \
    || die "Cannot rasterize $source"
}

# Compile the Icon Composer document into the bundle. actool writes Assets.car,
# which macOS 26 and later read for the layered icon and its dark, tinted and
# clear variants, and AppIcon.icns, the flat icon earlier systems show.
stage_hub_icon() {
  local resources="${1}/Resources" work
  test -f "${HUB_ICON_SOURCE}/icon.json" || die "Icon source is missing: $HUB_ICON_SOURCE"
  work="$(mktemp -d)" || die "Cannot stage the icon."
  CLEANUP_DIRS+=("$work")
  xcrun actool "$HUB_ICON_SOURCE" --compile "$resources" --app-icon AppIcon \
    --platform macosx --minimum-deployment-target "$HUB_MIN_MACOS" \
    --output-partial-info-plist "${work}/icon.plist" >"${work}/actool.log" 2>&1 \
    || { cat "${work}/actool.log" >&2; die "Cannot compile the hub icon; it needs Xcode 26 or later."; }
  # An actool that predates Icon Composer exits 0 without writing anything.
  test -s "${resources}/Assets.car" && test -s "${resources}/AppIcon.icns" \
    || { cat "${work}/actool.log" >&2; die "The hub icon was not compiled; it needs Xcode 26 or later."; }
}

# Rasterize assets/titles/<id>.svg into <launcher>/assets/titles/<id>.png.
# The SVG set must match config/titles/*.json exactly.
stage_title_art() {
  local launcher="$1" config svg id out
  out="${launcher}/assets/titles"
  mkdir -p "$out"
  for config in "${PROJECT_DIR}/config/titles/"*.json; do
    id="$(basename "$config" .json)"
    test -f "${TITLES_ART_DIR}/${id}.svg" \
      || die "Title '${id}' has no art: ${TITLES_ART_DIR}/${id}.svg"
  done
  for svg in "${TITLES_ART_DIR}/"*.svg; do
    test -f "$svg" || die "No title art found in ${TITLES_ART_DIR}"
    id="$(basename "$svg" .svg)"
    [[ "$id" =~ ^[a-z0-9_-]+$ ]] || die "Invalid title art name: $id"
    test -f "${PROJECT_DIR}/config/titles/${id}.json" \
      || die "Title art ${id}.svg has no config/titles/${id}.json"
    svg_to_png "$svg" "$TITLE_ART_PX" "${out}/${id}.png"
  done
}

# Write config/runtime-pin ("<version> <sha256>") into the staged launcher so
# the codesigned hub pins the runtime archive it will install. The hash comes
# from TRACKMANIA_MAC_RUNTIME_PIN_SHA256 (the digest CI verified for the release asset).
# Without it no pin is written; a release build must then fail (see
# TRACKMANIA_MAC_REQUIRE_RUNTIME_PIN).
write_runtime_pin() {
  local launcher="$1" hash="${TRACKMANIA_MAC_RUNTIME_PIN_SHA256:-}"
  if test -z "$hash"; then
    if test "${TRACKMANIA_MAC_REQUIRE_RUNTIME_PIN:-0}" = 1; then
      die "TRACKMANIA_MAC_RUNTIME_PIN_SHA256 is required for this build."
    fi
    say "Note: TRACKMANIA_MAC_RUNTIME_PIN_SHA256 is not set; this hub carries no runtime checksum pin."
    return 0
  fi
  [[ "$hash" =~ ^[0-9a-fA-F]{64}$ ]] \
    || die "TRACKMANIA_MAC_RUNTIME_PIN_SHA256 must be 64 hexadecimal characters."
  hash="$(printf '%s' "$hash" | tr 'A-F' 'a-f')"
  printf '%s %s\n' "$VERSION" "$hash" >"${launcher}/config/runtime-pin"
  say "Pinned runtime ${VERSION} to sha256:${hash}"
}

build_appbundle() {
  local contents launcher binary bundle_id name version
  contents="${APP_DIR}/Contents"
  rm -rf "$APP_DIR"
  rm -rf "${DIST_DIR}/${HUB_NAME}.app"
  mkdir -p "${contents}/MacOS" "${contents}/Resources"
  launcher="${contents}/Resources/launcher"
  stage_launcher_payload "$PROJECT_DIR" "$launcher"
  write_runtime_pin "$launcher"
  stage_bundled_python "$launcher"
  compile_payload_sources "$launcher" unchecked-hash \
    || die "Cannot compile the project's Python modules."
  stage_title_art "$launcher"
  stage_hub_icon "$contents"
  binary="$(build_hub_binary)"
  cp "$binary" "${contents}/MacOS/${HUB_NAME}"
  [[ "$BUNDLE_ID" =~ ^[A-Za-z0-9.-]+$ ]] || die "Invalid bundle identifier: $BUNDLE_ID"
  bundle_id="$(xml_escape "$BUNDLE_ID")"
  name="$(xml_escape "$HUB_NAME")"
  version="$(xml_escape "$VERSION")"
  cat >"${contents}/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleExecutable</key><string>${name}</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleIconName</key><string>AppIcon</string>
  <key>CFBundleIdentifier</key><string>${bundle_id}</string>
  <key>CFBundleName</key><string>${name}</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>${version}</string>
  <key>CFBundleVersion</key><string>${version}</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.games</string>
  <key>LSMinimumSystemVersion</key><string>${HUB_MIN_MACOS}</string>
</dict></plist>
EOF
  touch "$APP_DIR"
  say "Built ${APP_DIR}"
}

sign_one() {
  local target="$1"
  if test -z "${TRACKMANIA_MAC_SIGN_IDENTITY:-}"; then
    codesign --force --sign - "$target" || die "Ad-hoc signing failed: $target"
  else
    codesign --force --options runtime --timestamp --sign "$TRACKMANIA_MAC_SIGN_IDENTITY" "$target" \
      || die "Developer ID signing failed: $target"
  fi
  codesign --verify --strict "$target" || die "Signature verification failed: $target"
}

# Sign every nested Mach-O (deepest and libraries first) before the bundle;
# the bundled python3 needs no entitlements since all code shares our identity.
sign_bundled_machos() {
  local root="$1" path
  while IFS= read -r path; do
    grep -q 'Mach-O' <<<"$(file -b "$path")" && sign_one "$path"
  done < <(find "$root" -type f \( -name '*.so' -o -name '*.dylib' \) \
             | awk -F/ '{print NF, $0}' | sort -rn | cut -d' ' -f2-)
  while IFS= read -r path; do
    grep -q 'Mach-O' <<<"$(file -b "$path")" && sign_one "$path"
  done < <(find "$root" -type f -perm -u+x ! -name '*.so' ! -name '*.dylib')
  return 0
}

# `sign` may run in a fresh process (or CI job) on an app built elsewhere and
# carried as a tar. Refuse a missing or mangled bundle up front: lost exec bits
# would make sign_bundled_machos skip the bundled Python without any error.
check_staged_app() {
  test -d "$APP_DIR" || die "No app to sign at ${APP_DIR}; run build-unsigned first."
  test -f "${APP_DIR}/Contents/Info.plist" \
    || die "Staged app has no Info.plist: ${APP_DIR}"
  test -x "${APP_DIR}/Contents/MacOS/${HUB_NAME}" \
    || die "Staged app executable is missing or not executable: ${APP_DIR}/Contents/MacOS/${HUB_NAME}"
  test -x "${APP_DIR}/Contents/Resources/launcher/python/bin/python3" \
    || die "Staged app lost its bundled Python (missing or not executable)."
}

sign_appbundle() {
  local identity="${TRACKMANIA_MAC_SIGN_IDENTITY:-}"
  check_staged_app
  sign_bundled_machos "${APP_DIR}/Contents/Resources/launcher/python"
  sign_one "${APP_DIR}/Contents/MacOS/${HUB_NAME}"
  sign_one "$APP_DIR"
  if test -z "$identity"; then
    say "Ad-hoc signed ${APP_DIR} (no Developer ID; Gatekeeper will warn on download)."
  else
    say "Signed ${APP_DIR} with ${identity}"
  fi
  codesign --verify --deep --strict "$APP_DIR" || die "Signature verification failed."
}

build_zip() {
  local zip="${DIST_DIR}/${ZIP_NAME}"
  mkdir -p "$DIST_DIR"
  rm -f "$zip"
  test -d "$APP_DIR" || die "Build the app bundle first."
  # ditto preserves symlinks; --norsrc omits AppleDouble Finder metadata that
  # normal unzip(1) would materialize inside the sealed app and invalidate its
  # signature. --keepParent keeps the top-level .app folder inside the archive.
  ditto --norsrc -c -k --keepParent "$APP_DIR" "$zip" || die "App archive creation failed."
  say "Wrote $zip"
  if test "${TRACKMANIA_MAC_NOTARIZE:-0}" = 1; then
    local result
    test -n "${TRACKMANIA_MAC_NOTARY_PROFILE:-}" || die "Set TRACKMANIA_MAC_NOTARY_PROFILE for notarization."
    test -n "${TRACKMANIA_MAC_SIGN_IDENTITY:-}" || die "Notarization requires TRACKMANIA_MAC_SIGN_IDENTITY."
    result="$(xcrun notarytool submit "$zip" --keychain-profile "$TRACKMANIA_MAC_NOTARY_PROFILE" --wait 2>&1)" \
      || { printf '%s\n' "$result" >&2; die "Notarization failed."; }
    printf '%s\n' "$result"
    grep -q 'status: Accepted' <<<"$result" || die "Notarization was not accepted."
    # Stapling modifies the bundle, so re-archive after stapling.
    xcrun stapler staple "$APP_DIR" || die "Stapling failed."
    xcrun stapler validate "$APP_DIR" || die "Staple validation failed."
    codesign --verify --deep --strict "$APP_DIR" || die "Signature broken by stapling."
    ditto --norsrc -c -k --keepParent "$APP_DIR" "$zip" || die "App re-archive failed."
    say "Notarized, stapled and re-archived $zip"
  else
    say "Skipped notarization (TRACKMANIA_MAC_NOTARIZE=1 to enable)."
  fi
  (cd "$DIST_DIR" && shasum -a 256 "$ZIP_NAME" >"${ZIP_NAME}.sha256")
}

main() {
  local command="${1:-all}"
  case "$command" in
    build-unsigned) build_appbundle ;;
    sign) sign_appbundle; build_zip ;;
    appbundle) build_appbundle; sign_appbundle ;;
    zip) build_appbundle; sign_appbundle; build_zip ;;
    all) build_appbundle; sign_appbundle; build_zip ;;
    -h|--help) say 'Usage: package-app.sh [build-unsigned|sign|appbundle|zip|all]' ;;
    *) die "Unknown package-app command: $command" ;;
  esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
