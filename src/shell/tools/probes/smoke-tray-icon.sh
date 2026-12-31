#!/bin/bash
# Check that a program can add, change and remove a menu bar icon (Wine 0022).
# With --click the icon stays for two minutes, and the probe passes only when
# someone right-clicks it and chooses Quit: a script cannot click without
# the Accessibility permission.
set -euo pipefail
SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/../../../.." && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${PROJECT_DIR}/src/shell/lib/common.sh"

seconds=0
case "${1:-}" in
  '') ;;
  --click) seconds=120 ;;
  *) die "Unknown option: $1 (use --click)" ;;
esac
check_python
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  have "$compiler" || die "Missing $compiler. Install mingw-w64 to build smoke probes."
done
wine_bin="$(wine_binary)" || die "Wine is not installed."
test -f "${TRACKMANIA_MAC_PREFIX}/system.reg" || die "Wine prefix is missing. Run make install first."
configure_translation
probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-tray-icon.XXXXXX")"
trap 'rm -rf "$probe_dir"' EXIT
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  "$compiler" -O2 -Wall -Wextra -Werror "${PROJECT_DIR}/tests/tray-icon.c" \
    -o "${probe_dir}/tray-icon-${architecture}.exe" -lshell32 -lgdi32
  test "$seconds" -eq 0 || say "Right-click the new icon in the menu bar and choose Quit"
  say "Testing $architecture menu bar icon"
  trackmania_mac_python -m trackmania_mac.probes.probe_runner "$((seconds + 60))" env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all \
    "$wine_bin" "${probe_dir}/tray-icon-${architecture}.exe" "$seconds"
done
