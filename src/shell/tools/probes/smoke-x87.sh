#!/bin/bash
# Check the precision mode used by TMNF before testing a CPU translator.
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
probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-x87.XXXXXX")"
trap 'rm -rf "$probe_dir"' EXIT
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  "$compiler" -O2 -Wall -Wextra -Werror \
    "${PROJECT_DIR}/tests/x87-precision.c" -o "${probe_dir}/x87-${architecture}.exe"
  say "Testing $architecture x87 precision and rounding"
  trackmania_mac_python -m trackmania_mac.probes.probe_runner 60 env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all \
    "$wine_bin" "${probe_dir}/x87-${architecture}.exe"
  test "$TRACKMANIA_MAC_X87" = on || continue
  "$compiler" -O2 -Wall -Wextra -Werror \
    "${PROJECT_DIR}/tests/x87-hook.c" -o "${probe_dir}/x87-hook-${architecture}.exe"
  # Twice: a translation Rosetta saved in the first run would be used in the second.
  for run in first second; do
    say "Testing that $architecture Windows code reaches the x87 hook ($run run)"
    trackmania_mac_python -m trackmania_mac.probes.probe_runner 60 env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all \
      X87_KEEP_AOT=1 "$wine_bin" "${probe_dir}/x87-hook-${architecture}.exe" ||
      die "x87 code of a Windows program ran without x87sidecar. Games may compute different physics. See Saved translations in docs/runtime.md."
  done
done
