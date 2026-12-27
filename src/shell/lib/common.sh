#!/bin/bash
# shellcheck disable=SC2034

if test "${_TRACKMANIA_MAC_COMMON_SOURCED:-0}" = 1; then return 0; fi
_TRACKMANIA_MAC_COMMON_SOURCED=1

set -u

# The hub and its installed launchers execute Python directly from signed app
# resources. Writing __pycache__ files there after codesign would invalidate
# the bundle seal, so all project entry points run Python without bytecode.
export PYTHONDONTWRITEBYTECODE=1

TRACKMANIA_MAC_PROJECT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"
# shellcheck source=src/shell/lib/legacy.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/legacy.sh"
# Before anything reads a setting: earlier releases' names become this release's.
adopt_legacy_settings
# Installed launchers carry their paths with them; a checkout has no such file.
if test -f "${TRACKMANIA_MAC_PROJECT_DIR}/config/installation.sh"; then
  # shellcheck source=/dev/null
  . "${TRACKMANIA_MAC_PROJECT_DIR}/config/installation.sh"
fi

# Every default location lives in this one folder. src/python/trackmania_mac/hub/paths.py
# computes the same defaults for the hub.
readonly TRACKMANIA_MAC_DATA_DIR="${HOME}/Library/TrackManiaMacOS"
readonly TRACKMANIA_MAC_LOG_DIR="${TRACKMANIA_MAC_DATA_DIR}/logs"
# title_log_name TITLE ACTION — the session log's file name: tmnf keeps
# play.log and configure.log, other titles get their own so a second title's
# app neither waits on the first's log lock nor mixes output with it.
# src/python/trackmania_mac/hub/paths.py computes the same names.
title_log_name() {
  if test "$1" = tmnf; then
    printf '%s.log\n' "$2"
  else
    printf '%s-%s.log\n' "$1" "$2"
  fi
}
# Marker files in a Wine prefix (src/python/trackmania_mac/markers.py names them
# all; an earlier release's names, in legacy.sh, are read as well).
readonly PREFIX_MARKER_NAME=.trackmania-mac-prefix
readonly INITIALIZING_MARKER_NAME=.trackmania-mac-initializing
readonly PROFILE_BASELINE_NAME=.trackmania-mac-profile-baseline
# In a launcher folder install_app writes (src/shell/lib/apps/wrappers.sh).
readonly LAUNCHER_MARKER=.trackmania-mac-launcher
# This release's Python package and CLI, as an installed launcher carries them.
readonly TRACKMANIA_MAC_PYTHON_PACKAGE=trackmania_mac
readonly TRACKMANIA_MAC_CLI_NAME=trackmania-mac
# A title location given explicitly, by the environment or an installed
# launcher's config, is the user's choice: the CLI then never moves files from
# the folders of earlier releases (see migrate_legacy_install). A custom
# TRACKMANIA_MAC_SUPPORT or TRACKMANIA_MAC_CACHE does not count: the move leaves those folders alone
# but still has to move the title's prefix and saves before anything uses them.
readonly TRACKMANIA_MAC_LOCATION_SETTINGS=(TRACKMANIA_MAC_ROOT TRACKMANIA_MAC_PREFIX TRACKMANIA_MAC_USERDATA)
TRACKMANIA_MAC_EXPLICIT_PATHS=""
for _trackmania_mac_name in "${TRACKMANIA_MAC_LOCATION_SETTINGS[@]}"; do
  if test -n "${!_trackmania_mac_name+x}"; then TRACKMANIA_MAC_EXPLICIT_PATHS=1; fi
done
unset _trackmania_mac_name
readonly TRACKMANIA_MAC_EXPLICIT_PATHS
# The Game app path given the same way. It turns off the title's app-name file
# (trackmania_mac.app.names) and so renaming the app (rename-apps).
TRACKMANIA_MAC_EXPLICIT_APPS=""
if test -n "${TRACKMANIA_MAC_APP+x}"; then
  TRACKMANIA_MAC_EXPLICIT_APPS=1
fi
readonly TRACKMANIA_MAC_EXPLICIT_APPS
# Launch options an installed launcher records (install_app). One given by the
# environment (or this launcher's own config) is the user's choice; for the others
# install_app keeps what the launcher it replaces recorded, so reinstalling the
# apps never resets the game defaults chosen in the hub.
readonly TRACKMANIA_MAC_LAUNCH_SETTINGS=(TRACKMANIA_MAC_WINDOW_SIZE TRACKMANIA_MAC_AUDIO TRACKMANIA_MAC_X87 TRACKMANIA_MAC_RENDERER
  TRACKMANIA_MAC_RESOLUTION TRACKMANIA_MAC_FRAME_RATE)
TRACKMANIA_MAC_EXPLICIT_LAUNCH_OPTIONS=" "
for _trackmania_mac_name in "${TRACKMANIA_MAC_LAUNCH_SETTINGS[@]}"; do
  if test -n "${!_trackmania_mac_name:-}"; then
    TRACKMANIA_MAC_EXPLICIT_LAUNCH_OPTIONS="${TRACKMANIA_MAC_EXPLICIT_LAUNCH_OPTIONS}${_trackmania_mac_name} "
  fi
done
unset _trackmania_mac_name
readonly TRACKMANIA_MAC_EXPLICIT_LAUNCH_OPTIONS
# A custom TRACKMANIA_MAC_ROOT keeps its saves beside the prefix, as it always has.
if test -n "${TRACKMANIA_MAC_ROOT+x}"; then _trackmania_mac_userdata_default=root; else _trackmania_mac_userdata_default=data; fi

say() {
  printf '%s\n' "$*"
}

warn() {
  printf 'warning: %s\n' "$*" >&2
}

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

# swap_dir NEW TARGET ASIDE MESSAGE — put NEW in place of TARGET. The old folder
# moves aside first, into a sibling ASIDE.XXXXXX, and is restored if NEW cannot
# be moved in (die MESSAGE), so a failure never loses it.
swap_dir() {
  local new="$1" target="$2" aside="$3" message="$4" parent old=""
  parent="$(dirname "$target")"
  sweep_stale "$parent" "${aside}.*"
  if test -e "$target"; then
    old="$(mktemp -d "${parent}/${aside}.XXXXXX")" || die "$message"
    mv "$target" "$old/previous" || die "$message"
  fi
  if ! mv "$new" "$target"; then
    test -z "$old" || { mv "$old/previous" "$target" && rm -rf -- "$old"; }
    die "$message"
  fi
  test -z "$old" || rm -rf -- "$old"
}

# Remove abandoned staging leftovers: direct children of DIR named GLOB, of TYPE
# (d by default, f for files), owned by this user, not symlinks, and idle for
# more than MINUTES (an hour by default). Never fails the caller.
sweep_stale() {
  local dir="$1" glob="$2" type="${3:-d}" minutes="${4:-60}" entry
  test -d "$dir" || return 0
  while IFS= read -r entry; do
    test -n "$entry" || continue
    rm -rf -- "$entry" || warn "Cannot remove stale $entry"
  done < <(find "$dir" -mindepth 1 -maxdepth 1 -type "$type" -name "$glob" \
    -user "$(id -u)" -mmin "+${minutes}" 2>/dev/null || true)
  return 0
}

have() {
  command -v "$1" >/dev/null 2>&1
}

# Run the trackmania_mac Python package. The package root travels with the project
# (checkout or installed launcher), so one helper serves every caller.
# Exec sites inline PYTHONPATH directly to preserve process replacement.
readonly TRACKMANIA_MAC_PYTHONPATH="${TRACKMANIA_MAC_PROJECT_DIR}/src/python${PYTHONPATH:+:$PYTHONPATH}"
readonly TRACKMANIA_MAC_PYTHON_MINIMUM="3.12"

# python_meets_minimum PYTHON — PYTHON is an interpreter of 3.12 or newer.
python_meets_minimum() {
  "$1" -c 'import sys; sys.exit(sys.version_info < (3, 12))' >/dev/null 2>&1
}

# search_python — print the first interpreter of 3.12 or newer, looking in this
# order: python3.12, 3.13 and 3.14 on PATH (the name vouches for the version),
# a uv-managed 3.12, then python3 (which is run to check its version).
search_python() {
  local name candidate
  for name in python3.12 python3.13 python3.14; do
    if candidate="$(command -v "$name" 2>/dev/null)" && test -n "$candidate"; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  if have uv && candidate="$(uv python find --no-project --managed-python 3.12 2>/dev/null)" \
    && test -x "$candidate" && python_meets_minimum "$candidate"; then
    printf '%s\n' "$candidate"
    return 0
  fi
  if candidate="$(command -v python3 2>/dev/null)" && test -n "$candidate" && python_meets_minimum "$candidate"; then
    printf '%s\n' "$candidate"
    return 0
  fi
  return 1
}

# The interpreter, by priority: TRACKMANIA_MAC_PYTHON, an installed launcher's
# bundled Python, then search_python. When nothing qualifies the value stays
# empty and the first use dies with the install advice; sourcing this file
# (help, titles) never fails over a missing or old Python.
if test -z "${TRACKMANIA_MAC_PYTHON:-}"; then
  if test -x "${TRACKMANIA_MAC_PROJECT_DIR}/python/bin/python3"; then
    TRACKMANIA_MAC_PYTHON="${TRACKMANIA_MAC_PROJECT_DIR}/python/bin/python3"
  else
    TRACKMANIA_MAC_PYTHON="$(search_python || true)"
  fi
fi
readonly TRACKMANIA_MAC_PYTHON

# python_is_usable — an interpreter was found (an explicit one is only checked
# for existing; trackmania_mac_python also checks its version).
python_is_usable() {
  test -n "$TRACKMANIA_MAC_PYTHON" || return 1
  { [[ "$TRACKMANIA_MAC_PYTHON" = */* ]] && test -x "$TRACKMANIA_MAC_PYTHON"; } \
    || { [[ "$TRACKMANIA_MAC_PYTHON" != */* ]] && have "$TRACKMANIA_MAC_PYTHON"; }
}

python_required_message() {
  printf 'Python %s or newer is required. Install it (for example brew install python@3.12 or uv python install 3.12) or set TRACKMANIA_MAC_PYTHON.' \
    "$TRACKMANIA_MAC_PYTHON_MINIMUM"
}

# check_python — die unless the interpreter exists and is 3.12 or newer. The
# bundled Python of a launcher is built to the minimum and not run to check.
_TRACKMANIA_MAC_PYTHON_CHECKED=0
check_python() {
  test "$_TRACKMANIA_MAC_PYTHON_CHECKED" = 1 && return 0
  if test -z "$TRACKMANIA_MAC_PYTHON"; then
    die "$(python_required_message)"
  fi
  if [[ "$TRACKMANIA_MAC_PYTHON" = */* ]]; then
    test -x "$TRACKMANIA_MAC_PYTHON" || die "Python is missing or not executable: $TRACKMANIA_MAC_PYTHON"
  else
    have "$TRACKMANIA_MAC_PYTHON" || die "Python is required (missing command: $TRACKMANIA_MAC_PYTHON). $(python_required_message)"
  fi
  if test "$TRACKMANIA_MAC_PYTHON" != "${TRACKMANIA_MAC_PROJECT_DIR}/python/bin/python3"; then
    python_meets_minimum "$TRACKMANIA_MAC_PYTHON" || die "$TRACKMANIA_MAC_PYTHON is older than Python $TRACKMANIA_MAC_PYTHON_MINIMUM. $(python_required_message)"
  fi
  _TRACKMANIA_MAC_PYTHON_CHECKED=1
}

trackmania_mac_python() {
  check_python
  PYTHONPATH="$TRACKMANIA_MAC_PYTHONPATH" "$TRACKMANIA_MAC_PYTHON" "$@"
}

: "${TRACKMANIA_MAC_TITLE:=tmnf}"
# shellcheck source=src/shell/lib/titles.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/titles.sh"

# Per-title paths and names live in config/titles/*.json and the release pins in
# config/pins.json; one Python start (trackmania_mac_load_title) defines all of them.
case "${1:-}" in
  help|-h|--help|hub|titles)
    # Help must print without a usable Python. The Python hub backend contains
    # broken registry files per title and computes its paths from the registry
    # itself; a strict shell-side gate here would break that containment. So no
    # Python is started here, and the title and pin fields are only defined
    # (empty) to keep the guarded defaults below from tripping `set -u`.
    TRACKMANIA_MAC_TITLE_LEGACY_PREFIX_SUBDIR=""
    TRACKMANIA_MAC_TITLE_GAME_DIR_NAME=""
    TRACKMANIA_MAC_TITLE_GAME_EXE=""
    TRACKMANIA_MAC_TITLE_LAUNCHER_EXE=""
    TRACKMANIA_MAC_TITLE_USER_SUBDIR=""
    TRACKMANIA_MAC_TITLE_APP_NAME=""
    DIRECTX_VERSION="" DIRECTX_URL="" DIRECTX_SHA256=""
    TMLOADER_URL="" TMLOADER_BUNDLE_VERSION="" TMLOADER_SHA256="" TMLOADER_EXE_SHA256=""
    TMCOMP_VERSION="" TMCOMP_URL="" TMCOMP_SHA256="" TMCOMP_DLL_SHA256=""
    COREMOD_VERSION="" COREMOD_URL="" COREMOD_SHA256="" COREMOD_DLL_SHA256=""
    TMFOREVER_VERSION="" TMFOREVER_URL="" TMFOREVER_SHA256="" TMFOREVER_EXE_SHA256=""
    TMLOADER_PRODUCTS="" TMCOMP_ARCHIVE_NAME="" TMCOMP_DIR_REL=""
    COREMOD_ARCHIVE_NAME="" COREMOD_DIR_REL="" TMFOREVER_ARCHIVE_NAME="" TMFOREVER_DIR_REL=""
    TMLOADER_PREFIX_DIR="" TMLOADER_EXE_REL="" TMCOMP_DLL_REL="" TMLOADER_GAME_EXE_REL=""
    TMLOADER_COREMOD_DLL_REL="" TMLOADER_SETTINGS_REL="" TMLOADER_PROFILE_REL=""
    OPENAL_SOFT_VERSION="" OPENAL_SOFT_URL="" OPENAL_SOFT_SHA256="" OPENAL_SOFT_DLL_SHA256=""
    ;;
  *)
    trackmania_mac_title_is_known "$TRACKMANIA_MAC_TITLE" \
      || die "Unknown TRACKMANIA_MAC_TITLE: $TRACKMANIA_MAC_TITLE (see ${TRACKMANIA_MAC_TITLES_DIR}/*.json)"
    check_python
    trackmania_mac_load_title "$TRACKMANIA_MAC_TITLE" \
      || die "Invalid title registry entry: ${TRACKMANIA_MAC_TITLES_DIR}/${TRACKMANIA_MAC_TITLE}.json"
    : "${TRACKMANIA_MAC_ROOT:=${TRACKMANIA_MAC_DATA_DIR}/games/${TRACKMANIA_MAC_TITLE}}"
    # The runtime's Wine fast paths (patches/wine 0013, 0016-0018) are tuned for
    # titles with the wine-fast-paths component; every other title runs with them
    # switched off. A value already in the environment wins.
    if ! title_has wine-fast-paths; then
      export WINEVULKAN_NO_BATCH="${WINEVULKAN_NO_BATCH-1}" WINE_QPC_NO_TSC="${WINE_QPC_NO_TSC-1}" \
        WINE_MSGWAIT_ASK_SERVER="${WINE_MSGWAIT_ASK_SERVER-1}" WINE_WOW64_FAR_JMP="${WINE_WOW64_FAR_JMP-1}"
    fi
    ;;
esac

# Wine-owned Direct3D 9 shader compilers that installation restores over the
# native DXSETUP copies and Play forces to builtin. tests/test_installation.py
# checks that runtime_manifest.py lists the same names.
readonly RUNTIME_D3DX9_DLLS=(d3dx9_30 d3dx9_31 d3dx9_43)
# shellcheck source=src/shell/lib/version.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/version.sh"
TRACKMANIA_MAC_VERSION="$(trackmania_mac_project_version "$TRACKMANIA_MAC_PROJECT_DIR")" \
  || die "Cannot read the release version from ${TRACKMANIA_MAC_PROJECT_DIR}/pyproject.toml"
RUNTIME_VERSION="$TRACKMANIA_MAC_VERSION"
RUNTIME_RELEASE_URL="https://github.com/vakesz/TrackMania-MacOS/releases/download/v${RUNTIME_VERSION}"
RUNTIME_REPOSITORY_URL="https://github.com/vakesz/TrackMania-MacOS.git"
RELEASE_NAME="trackmania-mac"
RUNTIME_ARCHIVE_NAME="${RELEASE_NAME}-${RUNTIME_VERSION}-runtime.tar.xz"

: "${TRACKMANIA_MAC_CACHE:=${TRACKMANIA_MAC_DATA_DIR}/cache}"
: "${TRACKMANIA_MAC_SUPPORT:=${TRACKMANIA_MAC_DATA_DIR}}"
: "${TRACKMANIA_MAC_RUNTIME:=${TRACKMANIA_MAC_SUPPORT}/runtime/${RUNTIME_VERSION}}"
if test -w /Applications; then
  : "${TRACKMANIA_MAC_APPS_DIR:=/Applications}"
else
  : "${TRACKMANIA_MAC_APPS_DIR:=${HOME}/Applications}"
fi
# The title's app-name file in its root renames the Game app; only Python reads it,
# and only when it exists and no app path was given (src/python/trackmania_mac/app/names.py,
# which hub/paths.py uses as well).
_trackmania_mac_app_file=""
if test -z "$TRACKMANIA_MAC_EXPLICIT_APPS" && test -n "$TRACKMANIA_MAC_TITLE_APP_NAME" \
  && { test -e "${TRACKMANIA_MAC_ROOT}/app-name" || test -L "${TRACKMANIA_MAC_ROOT}/app-name"; }; then
  _trackmania_mac_app_names="$(TRACKMANIA_MAC_TITLE="$TRACKMANIA_MAC_TITLE" TRACKMANIA_MAC_TITLES_DIR="$TRACKMANIA_MAC_TITLES_DIR" \
    trackmania_mac_python -m trackmania_mac.app.names export "$TRACKMANIA_MAC_ROOT")" \
    || die "Cannot read the app names in ${TRACKMANIA_MAC_ROOT}/app-name"
  eval "$_trackmania_mac_app_names"
  unset _trackmania_mac_app_names
fi
: "${TRACKMANIA_MAC_APP:=${TRACKMANIA_MAC_APPS_DIR}/${_trackmania_mac_app_file:-$TRACKMANIA_MAC_TITLE_APP_NAME}}"
unset _trackmania_mac_app_file
: "${TRACKMANIA_MAC_LAUNCHER:=${TRACKMANIA_MAC_SUPPORT}/launchers/${TRACKMANIA_MAC_TITLE}}"
# "fullscreen" (the default) launches the game directly so it uses its own
# display mode, set in TrackMania Settings. A WxH value instead runs it inside
# an explorer virtual desktop of that size, whose title bar shrinks the drawable
# and clips the game's fixed-size menu, so use it only when a fixed window is
# wanted.
: "${TRACKMANIA_MAC_WINDOW_SIZE:=fullscreen}"
# The display presets (issue #33), applied by play_target. "game" leaves the
# game's own full-screen size, the Mac driver's Retina mode and the D9VK frame
# pacing as they are. With fullscreen, "native" and "retina" set the game's
# full-screen size to the main display's, in points or (with Wine's Retina mode)
# pixels: trackmania_mac.install.display_config. The frame rate overrides the
# game's VSync and can cap it with D9VK: trackmania_mac.session.dxvk_config.
: "${TRACKMANIA_MAC_RESOLUTION:=game}"
: "${TRACKMANIA_MAC_FRAME_RATE:=game}"
: "${TRACKMANIA_MAC_AUDIO:=on}"
# Session diagnostics for make diag: game state, frame rate and CPU in the play log
: "${TRACKMANIA_MAC_DIAG:=off}"
: "${TRACKMANIA_MAC_X87:=on}"
# x87sidecar hooks Rosetta builds from macOS 15.4 on. Wine starts it in
# cooperative mode, which runs the game unhooked on any other Rosetta.
TRACKMANIA_MAC_X87_UNSUPPORTED_HINT="x87sidecar does not support this Rosetta, so the game runs on stock Rosetta and is slower. x87 acceleration needs macOS 15.4 or later; set TRACKMANIA_MAC_X87=off to skip it."
# Title-agnostic fallback: the hub commands never consume TRACKMANIA_MAC_ROOT themselves,
# and title-aware commands set their own per-title default above.
: "${TRACKMANIA_MAC_ROOT:=${TRACKMANIA_MAC_DATA_DIR}/games/${TRACKMANIA_MAC_TITLE}}"
: "${TRACKMANIA_MAC_PREFIX:=${TRACKMANIA_MAC_ROOT}/prefix}"
# Game's OpenAL implementation, applied by make install: soft or creative. The
# last applied choice stays until TRACKMANIA_MAC_OPENAL selects another one.
readonly OPENAL_MARKER="${TRACKMANIA_MAC_PREFIX}/.trackmania-mac-openal"
readonly LEGACY_OPENAL_MARKER="${TRACKMANIA_MAC_PREFIX}/${LEGACY_OPENAL_MARKER_NAME}"
if test -z "${TRACKMANIA_MAC_OPENAL:-}"; then
  for _trackmania_mac_marker in "$OPENAL_MARKER" "$LEGACY_OPENAL_MARKER"; do
    if test -f "$_trackmania_mac_marker"; then
      TRACKMANIA_MAC_OPENAL="$(tr -d '\r\n' <"$_trackmania_mac_marker")"
      break
    fi
  done
  unset _trackmania_mac_marker
fi
: "${TRACKMANIA_MAC_OPENAL:=soft}"
if test "$_trackmania_mac_userdata_default" = root; then
  : "${TRACKMANIA_MAC_USERDATA:=${TRACKMANIA_MAC_ROOT}/UserData}"
else
  : "${TRACKMANIA_MAC_USERDATA:=${TRACKMANIA_MAC_DATA_DIR}/saves/${TRACKMANIA_MAC_TITLE}}"
fi
unset _trackmania_mac_userdata_default
# Direct3D 9 renderer: d9vk (DXVK on MoltenVK/Metal), wined3d-vulkan, wined3d-gl
: "${TRACKMANIA_MAC_RENDERER:=d9vk}"
if test -x "${TRACKMANIA_MAC_RUNTIME}/bin/wine"; then
  runtime_dir="$TRACKMANIA_MAC_RUNTIME"
else
  runtime_dir="${TRACKMANIA_MAC_PROJECT_DIR}/.build/release/runtime"
fi
: "${TRACKMANIA_MAC_D9VK_DLL:=${runtime_dir}/lib/d9vk/d3d9.dll}"
: "${TRACKMANIA_MAC_SIDECAR:=${runtime_dir}/bin/x87sidecar}"

readonly GAME_DIR="${TRACKMANIA_MAC_PREFIX}/drive_c/Program Files (x86)/${TRACKMANIA_MAC_TITLE_GAME_DIR_NAME}"
readonly GAME_EXE="${GAME_DIR}/${TRACKMANIA_MAC_TITLE_GAME_EXE}"
readonly LAUNCHER_EXE="${GAME_DIR}/${TRACKMANIA_MAC_TITLE_LAUNCHER_EXE}"
readonly DIRECTX_ARCHIVE="${TRACKMANIA_MAC_CACHE}/directx_Jun2010_redist.exe"
readonly DIRECTX_MARKER="${TRACKMANIA_MAC_PREFIX}/.trackmania-mac-directx-jun2010"
readonly LEGACY_DIRECTX_MARKER="${TRACKMANIA_MAC_PREFIX}/${LEGACY_DIRECTX_MARKER_NAME}"
readonly TMLOADER_ARCHIVE="${TRACKMANIA_MAC_CACHE}/TMLoader-${TMLOADER_BUNDLE_VERSION}.zip"
# The ModLoader layout comes from trackmania_mac.install.modloader through the registry
# export; only the prefix-specific base is joined here.
readonly TMLOADER_DIR="${TRACKMANIA_MAC_PREFIX}/${TMLOADER_PREFIX_DIR}"
readonly TMLOADER_EXE="${TMLOADER_DIR}/${TMLOADER_EXE_REL}"
readonly TMCOMP_DLL="${TMLOADER_DIR}/${TMCOMP_DLL_REL}"
readonly TMLOADER_GAME_EXE="${TMLOADER_DIR}/${TMLOADER_GAME_EXE_REL}"
readonly PREFIX_D9VK_DLL="${TRACKMANIA_MAC_PREFIX}/drive_c/windows/syswow64/d3d9.dll"
readonly DXVK_CONF="${TRACKMANIA_MAC_PROJECT_DIR}/config/dxvk.conf"
readonly TMLOADER_COREMOD_DLL="${TMLOADER_DIR}/${TMLOADER_COREMOD_DLL_REL}"
readonly TMLOADER_SETTINGS="${TMLOADER_DIR}/${TMLOADER_SETTINGS_REL}"
readonly TMLOADER_PROFILE_FILE="${TMLOADER_DIR}/${TMLOADER_PROFILE_REL}"
readonly OPENAL_SOFT_ARCHIVE="${TRACKMANIA_MAC_CACHE}/openal-soft-${OPENAL_SOFT_VERSION}-bin.zip"
readonly GAME_OPENAL="${GAME_DIR}/OpenAL32.dll"
readonly GAME_OPENAL_CREATIVE="${GAME_DIR}/OpenAL32.creative.dll"
readonly GAME_OPENAL_COPYING="${GAME_DIR}/OpenAL32.COPYING.txt"

# Lowercase hex digest only. hashlib streams several times faster than shasum
# on large archives; shasum remains the fallback when no Python is usable here.
# -I is not an option: it would drop the PYTHONPATH that locates the package.
sha256_file() {
  local digest
  if python_is_usable; then
    if digest="$(PYTHONPATH="$TRACKMANIA_MAC_PYTHONPATH" "$TRACKMANIA_MAC_PYTHON" -m trackmania_mac.install.hashing sha256 "$1" 2>/dev/null)" \
      && [[ "$digest" =~ ^[0-9a-f]{64}$ ]]; then
      printf '%s\n' "$digest"
      return 0
    fi
  fi
  shasum -a 256 "$1" | awk '{print $1}'
}

# One lowercase digest per line for each PATH, from a single Python start. If that
# fails for any reason, every path gets the shasum fallback; a path shasum cannot
# read yields an empty line, which matches no expected digest.
sha256_files() {
  local digests digest path count
  if python_is_usable; then
    if digests="$(PYTHONPATH="$TRACKMANIA_MAC_PYTHONPATH" "$TRACKMANIA_MAC_PYTHON" -m trackmania_mac.install.hashing sha256 "$@" 2>/dev/null)"; then
      count=0
      while IFS= read -r digest; do
        [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || { count=-1; break; }
        count=$((count + 1))
      done <<<"$digests"
      if test "$count" -eq "$#"; then
        printf '%s\n' "$digests"
        return 0
      fi
    fi
  fi
  for path in "$@"; do
    printf '%s\n' "$(shasum -a 256 "$path" 2>/dev/null | awk '{print $1}')"
  done
}

verify_file() {
  local path="$1"
  local expected="$2"
  local actual

  test -f "$path" || return 1
  actual="$(sha256_file "$path")"
  test "$actual" = "$expected"
}

# Arguments are PATH EXPECTED_SHA256 pairs. Any missing file means no match; the
# rest are hashed together, so a mismatch no longer skips the later files.
verify_files() {
  local -a paths=() wanted=()
  local digests digest index=0
  while test "$#" -ge 2; do
    test -f "$1" || return 1
    paths+=("$1")
    wanted+=("$2")
    shift 2
  done
  test "${#paths[@]}" -gt 0 || return 0
  digests="$(sha256_files "${paths[@]}")"
  while IFS= read -r digest; do
    test "$digest" = "${wanted[index]}" || return 1
    index=$((index + 1))
  done <<<"$digests"
  test "$index" -eq "${#paths[@]}"
}

competition_patch_is_current() {
  verify_files \
    "$TMLOADER_EXE" "$TMLOADER_EXE_SHA256" \
    "$TMCOMP_DLL" "$TMCOMP_DLL_SHA256" \
    "$TMLOADER_GAME_EXE" "$TMFOREVER_EXE_SHA256" \
    "$TMLOADER_COREMOD_DLL" "$COREMOD_DLL_SHA256"
}

directx_is_current() {
  local marker
  for marker in "$DIRECTX_MARKER" "$LEGACY_DIRECTX_MARKER"; do
    if test -f "$marker"; then
      test "$(tr -d '\r\n' <"$marker")" = "$DIRECTX_SHA256"
      return
    fi
  done
  return 1
}

# prefix_marker_present NAME_VARIABLE — the prefix carries that marker under
# this release's name or (for the matching LEGACY_ name) an earlier one's.
prefix_marker_present() {
  local legacy
  case "$1" in
    PREFIX_MARKER_NAME) legacy="$LEGACY_PREFIX_MARKER" ;;
    INITIALIZING_MARKER_NAME) legacy="$LEGACY_INITIALIZING_MARKER" ;;
    *) die "Unknown prefix marker: $1" ;;
  esac
  test -f "${TRACKMANIA_MAC_PREFIX}/${!1}" || test -f "${TRACKMANIA_MAC_PREFIX}/${legacy}"
}

# has_marker DIR MARKER LEGACY — DIR carries MARKER or an earlier release's
# LEGACY name as a plain file; a symlink under either name means not ours.
has_marker() {
  test ! -L "$1/$2" && test ! -L "$1/$3" && { test -f "$1/$2" || test -f "$1/$3"; }
}

# managed_launcher_present — the title has a launcher folder install_app wrote.
managed_launcher_present() {
  test -d "$TRACKMANIA_MAC_LAUNCHER" && test ! -L "$TRACKMANIA_MAC_LAUNCHER" \
    && has_marker "$TRACKMANIA_MAC_LAUNCHER" "$LAUNCHER_MARKER" "$LEGACY_LAUNCHER_MARKER"
}

d9vk_is_installed() {
  test -f "$TRACKMANIA_MAC_D9VK_DLL" || return 1
  test -f "$PREFIX_D9VK_DLL" || return 1
  cmp -s "$TRACKMANIA_MAC_D9VK_DLL" "$PREFIX_D9VK_DLL"
}

# version_newer A B — succeeds when release version A (X.Y.Z) is newer than B.
version_newer() {
  local left right index
  IFS=. read -r -a left <<<"$1"
  IFS=. read -r -a right <<<"$2"
  for index in 0 1 2; do
    test "$((10#${left[index]:-0}))" -eq "$((10#${right[index]:-0}))" && continue
    test "$((10#${left[index]:-0}))" -gt "$((10#${right[index]:-0}))"
    return
  done
  return 1
}

# d9vk_prefix_runtime — the version of another installed runtime whose D9VK
# d3d9.dll the prefix holds, as when a newer hub set up the prefix again while
# these apps still use an earlier runtime. Fails when none matches.
d9vk_prefix_runtime() {
  local dll version
  test -f "$PREFIX_D9VK_DLL" || return 1
  for dll in "${TRACKMANIA_MAC_SUPPORT}"/runtime/*/lib/d9vk/d3d9.dll; do
    version="${dll%/lib/d9vk/d3d9.dll}"
    version="${version##*/}"
    [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || continue
    test "$version" != "$RUNTIME_VERSION" || continue
    if test -f "$dll" && cmp -s "$dll" "$PREFIX_D9VK_DLL"; then
      printf '%s\n' "$version"
      return 0
    fi
  done
  return 1
}

# d9vk_mismatch_message VERSION — why D9VK does not match when the prefix holds
# runtime VERSION's copy (d9vk_prefix_runtime), and which hub step fixes it.
d9vk_mismatch_message() {
  local fix
  if version_newer "$1" "$RUNTIME_VERSION"; then
    fix="Open the TrackMania Mac hub and repair the Game app."
  else
    fix="Open the TrackMania Mac hub and set up the shared platform again."
  fi
  printf 'This app uses runtime %s, but the Wine prefix was set up for runtime %s. %s\n' \
    "$RUNTIME_VERSION" "$1" "$fix"
}

# The openal component: a title whose release ships Creative's OpenAL router
# pins that DLL in the registry (creative_openal_sha256). OpenAL Soft's official
# Windows binaries (config/pins.json) replace it, because the router's software
# mixer costs much more CPU under Wine on macOS 27. Other titles keep theirs.
openal_soft_is_installed() {
  verify_file "$GAME_OPENAL" "$OPENAL_SOFT_DLL_SHA256"
}

# soft, creative, other or missing: the OpenAL32.dll the game loads from its directory.
game_openal() {
  if test ! -f "$GAME_OPENAL"; then
    printf 'missing\n'
  elif openal_soft_is_installed; then
    printf 'soft\n'
  elif verify_file "$GAME_OPENAL" "$TRACKMANIA_MAC_TITLE_CREATIVE_OPENAL_SHA256"; then
    printf 'creative\n'
  else
    printf 'other\n'
  fi
}

# make install applied TRACKMANIA_MAC_OPENAL. It leaves a missing or unrecognised DLL alone.
openal_is_current() {
  title_has openal || return 0
  case "$(game_openal)" in
    "$TRACKMANIA_MAC_OPENAL"|other|missing) return 0 ;;
    *) return 1 ;;
  esac
}

competition_patch_is_ready() {
  competition_patch_is_current \
    && test -s "$TMLOADER_SETTINGS" \
    && test -s "$TMLOADER_PROFILE_FILE"
}

# game_exe_finish_pending — true when the installed game executable is the pinned
# build up to the NX_COMPAT flag or the executable patch, so running the steps after
# the overlay is all that is left (trackmania_mac.install.exe_patch stage).
game_exe_finish_pending() {
  local stage
  title_has nx-compat || title_has game-exe-patch || return 1
  test -f "$GAME_EXE" || return 1
  stage="$(TRACKMANIA_MAC_TITLE="$TRACKMANIA_MAC_TITLE" TRACKMANIA_MAC_TITLES_DIR="$TRACKMANIA_MAC_TITLES_DIR" \
    trackmania_mac_python -m trackmania_mac.install.exe_patch stage "$GAME_DIR")" || return 1
  test "$stage" = nx || test "$stage" = patch
}

# game_save_links link|check — the game-saves component: the save folders a
# title writes inside its game folder (registry game_save_dirs) live in the
# saves folder, and the game folder links to them. trackmania_mac.install.game_saves
# owns every rule and prints a warning for each folder it leaves as it is.
# `link` moves files, so its callers hold the prefix operation lock.
game_save_links() {
  TRACKMANIA_MAC_TITLE="$TRACKMANIA_MAC_TITLE" TRACKMANIA_MAC_TITLES_DIR="$TRACKMANIA_MAC_TITLES_DIR" \
    trackmania_mac_python -m trackmania_mac.install.game_saves "$1" "$GAME_DIR" "$TRACKMANIA_MAC_USERDATA"
}

# sync_game_save_links — link the title's game-folder saves before anything
# uses them. Returns non-zero after the warnings when a folder stays as it was.
sync_game_save_links() {
  title_has game-saves || return 0
  test -d "$GAME_DIR" || return 0
  game_save_links link
}

# launch_option_valid NAME VALUE — VALUE is one NAME accepts, for the launch
# options an installed launcher records (TRACKMANIA_MAC_LAUNCH_SETTINGS).
# src/python/trackmania_mac/app/launcher_config.py repeats this for the hub's view.
launch_option_valid() {
  case "$1" in
    TRACKMANIA_MAC_AUDIO|TRACKMANIA_MAC_X87) case "$2" in on|off) return 0 ;; esac ;;
    TRACKMANIA_MAC_RENDERER) case "$2" in d9vk|wined3d-vulkan|wined3d-gl) return 0 ;; esac ;;
    TRACKMANIA_MAC_RESOLUTION) case "$2" in game|native|retina) return 0 ;; esac ;;
    TRACKMANIA_MAC_FRAME_RATE) case "$2" in game|display|60|unlimited) return 0 ;; esac ;;
    TRACKMANIA_MAC_WINDOW_SIZE)
      test "$2" = fullscreen && return 0
      [[ "$2" =~ ^[1-9][0-9]{0,4}x[1-9][0-9]{0,4}$ ]] && test "${2%x*}" -le 65535 && test "${2#*x}" -le 65535 && return 0
      ;;
  esac
  return 1
}

validate_launch_options() {
  trackmania_mac_title_is_known "$TRACKMANIA_MAC_TITLE" \
    || die "Unknown TRACKMANIA_MAC_TITLE: $TRACKMANIA_MAC_TITLE (see ${TRACKMANIA_MAC_TITLES_DIR}/*.json)"
  launch_option_valid TRACKMANIA_MAC_AUDIO "$TRACKMANIA_MAC_AUDIO" || die "Unknown TRACKMANIA_MAC_AUDIO: $TRACKMANIA_MAC_AUDIO (use on or off)"
  launch_option_valid TRACKMANIA_MAC_X87 "$TRACKMANIA_MAC_X87" || die "Unknown TRACKMANIA_MAC_X87: $TRACKMANIA_MAC_X87 (use on or off)"
  case "$TRACKMANIA_MAC_OPENAL" in soft|creative) ;; *) die "Unknown TRACKMANIA_MAC_OPENAL: $TRACKMANIA_MAC_OPENAL (use soft or creative)" ;; esac
  case "$TRACKMANIA_MAC_DIAG" in on|off) ;; *) die "Unknown TRACKMANIA_MAC_DIAG: $TRACKMANIA_MAC_DIAG (use on or off)" ;; esac
  launch_option_valid TRACKMANIA_MAC_RENDERER "$TRACKMANIA_MAC_RENDERER" \
    || die "Unknown TRACKMANIA_MAC_RENDERER: $TRACKMANIA_MAC_RENDERER (use d9vk, wined3d-vulkan or wined3d-gl)"
  launch_option_valid TRACKMANIA_MAC_WINDOW_SIZE "$TRACKMANIA_MAC_WINDOW_SIZE" \
    || die "Invalid TRACKMANIA_MAC_WINDOW_SIZE: use fullscreen or WIDTHxHEIGHT, with dimensions 1..65535."
  launch_option_valid TRACKMANIA_MAC_RESOLUTION "$TRACKMANIA_MAC_RESOLUTION" \
    || die "Unknown TRACKMANIA_MAC_RESOLUTION: $TRACKMANIA_MAC_RESOLUTION (use game, native or retina)"
  launch_option_valid TRACKMANIA_MAC_FRAME_RATE "$TRACKMANIA_MAC_FRAME_RATE" \
    || die "Unknown TRACKMANIA_MAC_FRAME_RATE: $TRACKMANIA_MAC_FRAME_RATE (use game, display, 60 or unlimited)"
}

# claim_partial PATH — take the resume file PATH for this shell, creating it when
# missing: a plain file of this user's, locked on descriptor 9 until the shell and
# the curl it started have gone. Fails when another download has it, or when it
# cannot be locked for any reason (a link, no Python); use a private file then.
claim_partial() {
  python_is_usable || return 1
  if test ! -e "$1" && test ! -L "$1"; then
    (umask 077; set -C; : >"$1") 2>/dev/null || return 1
  fi
  test -f "$1" && test ! -L "$1" && test -O "$1" && test -r "$1" && test -w "$1" || return 1
  { exec 9<"$1"; } 2>/dev/null || return 1
  # The last holder may have published or removed the file since it was opened.
  # The touch keeps an old part from the sweep that follows.
  if "$TRACKMANIA_MAC_PYTHON" -I -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' >/dev/null 2>&1 \
    && test "$(stat -f '%d:%i' "$1" 2>/dev/null)" = "$(stat -f '%d:%i' <&9)" \
    && touch -c "$1" 2>/dev/null; then
    return 0
  fi
  exec 9<&-
  return 1
}

# download_verified URL DEST SHA256 [MAX_BYTES] — download a pinned file to DEST.
# A dropped connection or an interrupted run resumes from DEST.partial.<first six
# digits of SHA256>: a changed pin never resumes the old file, and the name is one
# that sweep_stale, `clean downloads` and uninstall know as a partial download.
download_verified() (
  local url="$1"
  local destination="$2"
  local expected="$3"
  local max_bytes="${4:-}"
  local partial cleanup before size status http limit=()
  local failures=0 resumed=false restarted=false

  [[ "$expected" =~ ^[0-9a-fA-F]{64}$ ]] || die "Invalid download SHA-256."
  expected="$(printf '%s' "$expected" | tr 'A-F' 'a-f')"
  mkdir -p "$(dirname "$destination")"
  if verify_file "$destination" "$expected"; then
    say "Using cached $(basename "$destination")"
    return 0
  fi
  if test -n "$max_bytes"; then
    [[ "$max_bytes" =~ ^[1-9][0-9]{0,15}$ ]] || die "Invalid download size limit: $max_bytes"
  fi

  say "Downloading $(basename "$destination")"
  partial="${destination}.partial.${expected:0:6}"
  if claim_partial "$partial"; then
    printf -v cleanup 'test -s %q || rm -f -- %q' "$partial" "$partial"
  else
    partial="$(mktemp "${destination}.partial.XXXXXX")" || die "Cannot stage download."
    printf -v cleanup 'rm -f -- %q' "$partial"
  fi
  # shellcheck disable=SC2064
  trap "$cleanup" EXIT
  trap 'exit 1' HUP INT TERM
  sweep_stale "$(dirname "$destination")" "$(basename "$destination").partial.*" f
  # The part of another file may still be resumed. Give that a week.
  sweep_stale "$(dirname "$destination")" '*.partial.*' f 10080

  # curl's own --retry starts over from the first byte. Resume instead, and give
  # up after four failures in a row that brought less than 1 MiB each.
  while :; do
    before="$(stat -f %z "$partial")" || die "Cannot stage download."
    test "$before" = 0 || resumed=true
    status=0
    if test -z "$max_bytes" || test "$before" -lt "$max_bytes"; then
      # curl counts only the bytes of this request against the limit.
      test -z "$max_bytes" || limit=(--max-filesize "$((max_bytes - before))")
      http="$(curl -q --fail --location --continue-at - --connect-timeout 20 --speed-limit 1024 --speed-time 60 \
        ${limit[@]+"${limit[@]}"} --progress-bar --write-out '%{http_code}' --output "$partial" "$url")" || status=$?
      # Nothing left to send: curl before 8.7 calls that an error.
      if test "$status:$http" = 22:416; then status=0; fi
    fi
    if test "$status" = 0; then
      if verify_file "$partial" "$expected"; then break; fi
      # The part kept from before may be damaged: start over, once.
      : >"$partial"
      if ! "$resumed" || "$restarted"; then die "SHA-256 verification failed for $url"; fi
      restarted=true resumed=false
      continue
    fi
    case "$status" in
      # The disk is full: free the space.
      23) : >"$partial"; die "Download failed: $url" ;;
      # The server cannot resume and sends the whole file. curl before 8.14 may
      # call that too large (63), as the limit is what is left of the file.
      33|63)
        : >"$partial"
        if test "$status:$before" = 63:0; then die "Download failed: $url"; fi
        if ! "$restarted"; then restarted=true; continue; fi
        ;;
    esac
    size="$(stat -f %z "$partial")" || die "Cannot stage download."
    # After a restart progress no longer counts, or a server that always drops
    # the connection and cannot resume would be asked forever.
    if ! "$restarted" && test "$((size - before))" -ge 1048576; then failures=1; else failures=$((failures + 1)); fi
    test "$failures" -le 3 || die "Download failed: $url"
    warn "The download stopped (curl: $status). Trying again."
    sleep "$((1 << (failures - 1)))"
  done
  # Concurrent callers download the same pinned artifact to independent files.
  # Rename replaces a cache file, never its contents through a symlink.
  test ! -d "$destination" || die "Download destination is a directory: $destination"
  mv -f "$partial" "$destination" || die "Cannot replace $destination with the download."
  # The name is free now: a file there belongs to another download.
  trap - EXIT
)

wine_binary() {
  if test -n "${TRACKMANIA_MAC_WINE:-}"; then
    printf '%s\n' "$TRACKMANIA_MAC_WINE"
  elif test -x "${TRACKMANIA_MAC_RUNTIME}/bin/wine"; then
    printf '%s\n' "${TRACKMANIA_MAC_RUNTIME}/bin/wine"
  elif test -x "${TRACKMANIA_MAC_PROJECT_DIR}/.build/release/runtime/bin/wine"; then
    printf '%s\n' "${TRACKMANIA_MAC_PROJECT_DIR}/.build/release/runtime/bin/wine"
  else
    return 1
  fi
}

# dock_bundles_dir — where prepare_dock_bundles builds the Dock-name bundles.
# Inside the prefix, so it belongs to the title and uninstall removes it with it.
dock_bundles_dir() {
  printf '%s\n' "${TRACKMANIA_MAC_PREFIX}/.trackmania-mac-dock"
}

# prepare_dock_bundles WINE_BIN — rebuild the folder the patched Wine reads
# (WINE_APP_BUNDLES) to show the title's names in the Dock instead of "wine", and
# export it: the game shows the Game app's name, the game's own launcher
# "<that name> Launcher" (trackmania_mac.session.dock_bundles). Only cosmetic:
# any failure unsets it and warns. Call it with the prefix owned and the layout
# checked (the folder is written inside the prefix).
prepare_dock_bundles() {
  local wine_bin="$1" loader dir game
  local loader_exe=()
  unset WINE_APP_BUNDLES
  loader="$(dirname "$(dirname "$wine_bin")")/lib/wine/x86_64-unix/wine"
  test -f "$loader" || return 0
  dir="$(dock_bundles_dir)"
  game="$(basename "$TRACKMANIA_MAC_APP" .app)"
  if title_has competition-patch; then
    loader_exe=(--loader-exe "${TMLOADER_EXE_REL##*/}")
  fi
  if TRACKMANIA_MAC_TITLES_DIR="$TRACKMANIA_MAC_TITLES_DIR" trackmania_mac_python -m trackmania_mac.session.dock_bundles build \
    "$TRACKMANIA_MAC_TITLE" "$dir" "$loader" "$game" ${loader_exe[@]+"${loader_exe[@]}"}; then
    export WINE_APP_BUNDLES="$dir"
  else
    warn "Could not set up the Dock names; the Dock shows wine."
  fi
}

session_helper() {
  local wine_bin="$1" helper
  helper="$(dirname "$(dirname "$wine_bin")")/libexec/trackmania-mac-session.exe"
  test -f "$helper" || die "The runtime has no session supervisor. Build and install the current runtime."
  test -x "$(dirname "$wine_bin")/wineserver" || die "The runtime is missing wineserver."
  printf '%s\n' "$helper"
}

configure_translation() {
  case "$TRACKMANIA_MAC_X87" in
    on)
      export ROSETTA_X87_PATH="${ROSETTA_X87_PATH:-$TRACKMANIA_MAC_SIDECAR}"
      test -x "$ROSETTA_X87_PATH" || die "Patched x87sidecar is missing. Run make install."
      export X87_ENABLE_FMA_CONTRACT=0 X87_FAST_ROUND=0
      ;;
    off) unset ROSETTA_X87_PATH ;;
    *) die "Unknown TRACKMANIA_MAC_X87: $TRACKMANIA_MAC_X87 (use on or off)" ;;
  esac
}

wineserver_binary() {
  local wine_bin="$1"
  local sibling
  sibling="$(dirname "$wine_bin")/wineserver"

  if test -x "$sibling"; then
    printf '%s\n' "$sibling"
  elif test -x "$(CDPATH='' cd -- "$(dirname -- "$wine_bin")/.." && pwd)/server/wineserver"; then
    printf '%s\n' "$(CDPATH='' cd -- "$(dirname -- "$wine_bin")/.." && pwd)/server/wineserver"
  else
    return 1
  fi
}

wineboot_binary() {
  local wine_bin="$1"
  local sibling
  sibling="$(dirname "$wine_bin")/wineboot"

  if test -x "$sibling"; then
    printf '%s\n' "$sibling"
  else
    return 1
  fi
}

# title_game_dir — the game folder: where Ubisoft Connect installed the game for
# a Connect title (install/connect.py game-dir, which the hub reads too; fails
# with its message when that is outside the prefix), else GAME_DIR.
title_game_dir() {
  if title_has ubisoft-connect; then
    trackmania_mac_python -m trackmania_mac.install.connect game-dir "$TRACKMANIA_MAC_PREFIX" \
      "$TRACKMANIA_MAC_TITLE_UBISOFT_GAME_ID" "$TRACKMANIA_MAC_TITLE_GAME_DIR_NAME"
  else
    printf '%s\n' "$GAME_DIR"
  fi
}

run_wine() {
  local wine_bin
  wine_bin="$(wine_binary)" || die "Wine is not installed. Run src/shell/cli/install.sh first."
  without_operation_lock env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG="${WINEDEBUG:--all}" "$wine_bin" "$@"
}

configure_wine_audio() {
  local wine_bin="$1"
  local driver

  case "$TRACKMANIA_MAC_AUDIO" in
    off) driver="" ;;
    on) driver="coreaudio" ;;
    *) die "Unknown TRACKMANIA_MAC_AUDIO: $TRACKMANIA_MAC_AUDIO (use off or on)" ;;
  esac

  # Current mmdevapi loads the Unix audio library directly, bypassing DLL
  # overrides. An empty driver list is Wine's supported no-audio setting.
  without_operation_lock env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all "$wine_bin" reg add \
    'HKCU\Software\Wine\Drivers' /v Audio /t REG_SZ /d "$driver" /f >/dev/null
}

require_macos() {
  test "$(uname -s)" = "Darwin" || die "TrackMania Mac supports macOS only."
  test "$(uname -m)" = "arm64" || die "This installer currently supports Apple Silicon Macs only."
}

rosetta_is_ready() {
  /usr/bin/arch -x86_64 /usr/bin/true >/dev/null 2>&1
}

is_safe_managed_path() {
  trackmania_mac_python -m trackmania_mac.guard.managed_paths path "$1"
}

validate_managed_layout() {
  trackmania_mac_python -m trackmania_mac.guard.managed_paths layout \
    "$TRACKMANIA_MAC_PREFIX" "$TRACKMANIA_MAC_RUNTIME" "$TRACKMANIA_MAC_LAUNCHER" "$TRACKMANIA_MAC_USERDATA"
}

require_owned_prefix() {
  trackmania_mac_python -m trackmania_mac.guard.managed_paths prefix "$TRACKMANIA_MAC_PREFIX"
}

# require_owned_prefix then validate_managed_layout, in one Python start. The
# prefix is checked first and keeps its own message; exit status 3 means the
# prefix passed and the layout did not.
require_owned_managed_layout() {
  local status=0
  trackmania_mac_python -m trackmania_mac.guard.managed_paths prefix-layout \
    "$TRACKMANIA_MAC_PREFIX" "$TRACKMANIA_MAC_RUNTIME" "$TRACKMANIA_MAC_LAUNCHER" "$TRACKMANIA_MAC_USERDATA" || status=$?
  case "$status" in
    0) ;;
    3) die "Unsafe installation layout." ;;
    *) die "A managed Wine prefix is required." ;;
  esac
}

guard_prefix_operation() {
  validate_managed_layout || die "Unsafe installation layout."
  hold_prefix_operation "$@"
}

# Takes the operation lock, or validates the inherited one. For callers that
# have already checked the layout.
hold_prefix_operation() {
  if test "${TRACKMANIA_MAC_OPERATION_FD+x}" != x; then
    mkdir -p "$(dirname "$TRACKMANIA_MAC_PREFIX")"
    check_python
    # Process replacement (not a helper call) preserves lock FD inheritance.
    exec /usr/bin/env PYTHONPATH="$TRACKMANIA_MAC_PYTHONPATH" "$TRACKMANIA_MAC_PYTHON" -m trackmania_mac.guard.operation_guard run "$TRACKMANIA_MAC_PREFIX" /bin/bash "$@"
  fi
  trackmania_mac_python -m trackmania_mac.guard.operation_guard held "$TRACKMANIA_MAC_PREFIX" \
    || die "Invalid inherited installation lock."
}

# hold_app_operation COMMAND [ARGS...] — run the CLI's COMMAND again under the
# app lock and exit with its status, or validate the inherited lock.
hold_app_operation() {
  if test "${TRACKMANIA_MAC_APP_OPERATION_FD+x}" != x; then
    trackmania_mac_python -m trackmania_mac.guard.operation_guard app-run "$TRACKMANIA_MAC_PREFIX" \
      /bin/bash "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" "$@" || exit "$?"
    exit 0
  fi
  trackmania_mac_python -m trackmania_mac.guard.operation_guard app-held "$TRACKMANIA_MAC_PREFIX" \
    || die "Invalid app operation lock."
}

without_operation_lock() (
  if test "${TRACKMANIA_MAC_OPERATION_FD+x}" = x; then
    case "$TRACKMANIA_MAC_OPERATION_FD" in ''|*[!0-9]*) die "Invalid operation descriptor." ;; esac
    # Bash 3.2 has no dynamic-FD redirection. The descriptor is digits only and
    # the guarded entry point verified its identity before any Wine invocation.
    eval "exec ${TRACKMANIA_MAC_OPERATION_FD}>&-"
  fi
  unset TRACKMANIA_MAC_OPERATION_FD
  # A Connect session keeper also holds its log's lock (operation_guard keep)...
  if test "${TRACKMANIA_MAC_LOG_LOCK_FD+x}" = x; then
    case "$TRACKMANIA_MAC_LOG_LOCK_FD" in ''|*[!0-9]*) die "Invalid log lock descriptor." ;; esac
    eval "exec ${TRACKMANIA_MAC_LOG_LOCK_FD}>&-"
  fi
  unset TRACKMANIA_MAC_LOG_LOCK_FD
  # ... and the session record's lock, which marks the session alive.
  if test "${TRACKMANIA_MAC_SESSION_LOCK_FD+x}" = x; then
    case "$TRACKMANIA_MAC_SESSION_LOCK_FD" in ''|*[!0-9]*) die "Invalid session lock descriptor." ;; esac
    eval "exec ${TRACKMANIA_MAC_SESSION_LOCK_FD}>&-"
  fi
  unset TRACKMANIA_MAC_SESSION_LOCK_FD
  # No exec here: "$@" may be a shell function (exec only replaces external
  # commands). The descriptor above is already closed in this subshell.
  "$@"
)

# Move an install from the folders of earlier releases into TRACKMANIA_MAC_DATA_DIR before
# a title command uses the new locations. Does nothing when a location was given
# explicitly or nothing is left to move; src/python/trackmania_mac/guard/relocate.py owns
# every rule and creates no folder unless something moves.
migrate_legacy_install() {
  local status=0
  test -z "$TRACKMANIA_MAC_EXPLICIT_PATHS" || return 0
  # Once per command: guarded re-executions and install.sh inherit the answer.
  test -z "${TRACKMANIA_MAC_MIGRATION_CHECKED:-}" || return 0
  export TRACKMANIA_MAC_MIGRATION_CHECKED=1
  # Exit status 3: nothing to move. 0: files of an earlier release are left.
  trackmania_mac_python -m trackmania_mac.guard.relocate pending || status=$?
  case "$status" in
    0) ;;
    3) return 0 ;;
    *) die "Cannot check for files of an earlier release." ;;
  esac
  say "Moving your TrackMania files into ${TRACKMANIA_MAC_DATA_DIR}"
  if ! /bin/bash "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" migrate; then
    # Whether anything moved decides what is still safe to use; relocate.py says.
    die "$(trackmania_mac_python -m trackmania_mac.guard.relocate advice 2>/dev/null \
      || printf 'Your files were not moved completely, so this command did not run.')"
  fi
}
