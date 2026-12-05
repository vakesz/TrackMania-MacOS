#!/bin/bash
# Per-title icon cache: ${TRACKMANIA_MAC_SUPPORT}/icons/<id>.icns is extracted from the
# locally installed game executable, so nothing of Nadeo's is redistributed.
# Until it exists (or always, when the registry sets game_icon false), app wrappers fall back to the project's own bundled artwork.

# icon_tool ARGS... — run trackmania_mac.app.icon without any operation-lock descriptor.
# A leaked copy of either token would keep the prefix or app lock alive after
# the caller exits, and sips/iconutil never need them.
icon_tool() (
  if test "${TRACKMANIA_MAC_APP_OPERATION_FD+x}" = x; then
    case "$TRACKMANIA_MAC_APP_OPERATION_FD" in ''|*[!0-9]*) : ;; *) eval "exec ${TRACKMANIA_MAC_APP_OPERATION_FD}>&-" ;; esac
    unset TRACKMANIA_MAC_APP_OPERATION_FD
  fi
  if test "${TRACKMANIA_MAC_OPERATION_FD+x}" = x; then
    case "$TRACKMANIA_MAC_OPERATION_FD" in ''|*[!0-9]*) : ;; *) eval "exec ${TRACKMANIA_MAC_OPERATION_FD}>&-" ;; esac
    unset TRACKMANIA_MAC_OPERATION_FD
  fi
  without_operation_lock trackmania_mac_python -m trackmania_mac.app.icon "$@"
)

# ensure_title_icon — refresh the cached game icon when the game exists and the
# cache is missing or older than the executable. Returns nonzero when no icon
# could be produced; callers treat that as cosmetic.
ensure_title_icon() {
  local icons="${TRACKMANIA_MAC_SUPPORT}/icons" cache work dir exe
  cache="${icons}/${TRACKMANIA_MAC_TITLE}.icns"
  # A title whose executable icon is unusable (registry game_icon false) never extracts one.
  test "${TRACKMANIA_MAC_TITLE_GAME_ICON:-true}" = false && return 0
  # A Connect title's game is wherever Connect put it; none yet keeps the bundled art.
  dir="$(title_game_dir 2>/dev/null)" || return 0
  exe="${dir}/${TRACKMANIA_MAC_TITLE_GAME_EXE}"
  test -f "$exe" || return 0
  if test -f "$cache" && test ! -L "$cache" && test ! "$exe" -nt "$cache"; then
    return 0
  fi
  is_safe_managed_path "$icons" 2>/dev/null || return 1
  test ! -L "$cache" || return 1
  mkdir -p "$icons" || return 1
  work="$(mktemp -d "${icons}/.extract.XXXXXX")" || return 1
  if icon_tool "$exe" "${work}/icon.icns" 2>/dev/null && test -s "${work}/icon.icns" \
    && mv -f "${work}/icon.icns" "$cache"; then
    rm -rf -- "$work"
    return 0
  fi
  rm -rf -- "$work"
  return 1
}
