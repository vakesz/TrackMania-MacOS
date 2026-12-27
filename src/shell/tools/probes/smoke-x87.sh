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
done
