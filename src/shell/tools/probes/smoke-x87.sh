#!/bin/bash
# Check the precision mode used by TMNF before testing a CPU translator.
set -euo pipefail
# shellcheck source=src/shell/tools/probes/setup.sh
. "$(dirname -- "$0")/setup.sh"
probe_setup x87 i686 x86_64
configure_translation
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  "$compiler" -O2 -Wall -Wextra -Werror \
    "${PROJECT_DIR}/tests/x87-precision.c" -o "${probe_dir}/x87-${architecture}.exe"
  say "Testing $architecture x87 precision and rounding"
  run_wine_probe 60 "${probe_dir}/x87-${architecture}.exe"
  test "$TRACKMANIA_MAC_X87" = on || continue
  "$compiler" -O2 -Wall -Wextra -Werror \
    "${PROJECT_DIR}/tests/x87-hook.c" -o "${probe_dir}/x87-hook-${architecture}.exe"
  # Twice: a translation Rosetta saved in the first run would be used in the second.
  for run in first second; do
    say "Testing that $architecture Windows code reaches the x87 hook ($run run)"
    X87_KEEP_AOT=1 run_wine_probe 60 "${probe_dir}/x87-hook-${architecture}.exe" ||
      die "x87 code of a Windows program ran without x87sidecar. Games may compute different physics. See Saved translations in docs/runtime.md."
  done
done
