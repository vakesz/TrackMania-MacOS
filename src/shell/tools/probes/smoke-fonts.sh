#!/bin/bash
# Check that Wine picks the same face for every font family whether it lists the
# macOS fonts by file (Wine 0020) or reads a descriptor for each font.
set -euo pipefail
SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/../../../.." && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${PROJECT_DIR}/src/shell/lib/common.sh"

check_python
compiler=x86_64-w64-mingw32-gcc
have "$compiler" || die "Missing $compiler. Install mingw-w64 to build smoke probes."
wine_bin="$(wine_binary)" || die "Wine is not installed."
test -f "${TRACKMANIA_MAC_PREFIX}/system.reg" || die "Wine prefix is missing. Run make install first."
configure_translation
probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-fonts.XXXXXX")"
trap 'rm -rf "$probe_dir"' EXIT
"$compiler" -O2 -Wall -Wextra -Werror "${PROJECT_DIR}/tests/font-faces.c" -o "${probe_dir}/font-faces.exe" -lgdi32

list_faces() {
  trackmania_mac_python -m trackmania_mac.probes.probe_runner 60 \
    env -u WINE_FONTS_FROM_DESCRIPTORS WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all "$@" \
    "$wine_bin" "${probe_dir}/font-faces.exe"
}

say "Testing the faces Wine picks from the macOS fonts"
list_faces >"${probe_dir}/files"
list_faces WINE_FONTS_FROM_DESCRIPTORS=1 >"${probe_dir}/descriptors"
diff "${probe_dir}/descriptors" "${probe_dir}/files" \
  || die "Wine picks other faces when it lists the macOS fonts by file."
say "$(wc -l <"${probe_dir}/files" | tr -d ' ') font lookups give the same faces both ways"
