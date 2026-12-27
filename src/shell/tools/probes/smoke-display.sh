#!/bin/bash
# Check that Wine lists a primary display device in a new session, and that OpenGL
# still starts when a program uses it, which Wine 0021 leaves to that program.
set -euo pipefail
SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/../../../.." && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${PROJECT_DIR}/src/shell/lib/common.sh"

check_python
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  have "$compiler" || die "Missing $compiler. Install mingw-w64 to build smoke probes."
done
wine_bin="$(wine_binary)" || die "Wine is not installed."
test -f "${TRACKMANIA_MAC_PREFIX}/system.reg" || die "Wine prefix is missing. Run make install first."
configure_translation
probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-display.XXXXXX")"
trap 'rm -rf "$probe_dir"' EXIT
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  "$compiler" -O2 -Wall -Wextra -Werror "${PROJECT_DIR}/tests/display-devices.c" \
    -o "${probe_dir}/display-devices-${architecture}.exe" -lopengl32 -lgdi32
  say "Testing $architecture display devices and OpenGL"
  trackmania_mac_python -m trackmania_mac.probes.probe_runner 60 env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all \
    "$wine_bin" "${probe_dir}/display-devices-${architecture}.exe"
done
