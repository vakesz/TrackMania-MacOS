#!/bin/bash
# Exercise alertable waits and WinMM timers through 32-bit and 64-bit Wine.
set -euo pipefail
# shellcheck source=src/shell/tools/probes/setup.sh
. "$(dirname -- "$0")/setup.sh"
probe_setup sync i686 x86_64
configure_translation
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  "$compiler" -O2 -Wall -Wextra -Werror \
    "${PROJECT_DIR}/tests/alertable-wait.c" -o "${probe_dir}/alertable-wait-${architecture}.exe"
  say "Testing $architecture (WINEDARWINFASTWAIT=${WINEDARWINFASTWAIT:-default})"
  run_wine_probe 60 "${probe_dir}/alertable-wait-${architecture}.exe"
  "$compiler" -O2 -Wall -Wextra -Werror \
    "${PROJECT_DIR}/tests/multimedia-timer.c" -o "${probe_dir}/multimedia-timer-${architecture}.exe" -lwinmm
  say "Testing $architecture WinMM multimedia timers"
  run_wine_probe 60 "${probe_dir}/multimedia-timer-${architecture}.exe"
done
