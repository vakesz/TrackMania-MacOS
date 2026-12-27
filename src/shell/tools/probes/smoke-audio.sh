#!/bin/bash

set -euo pipefail

# shellcheck source=src/shell/tools/probes/setup.sh
. "$(dirname -- "$0")/setup.sh"
architectures=(i686)
test "$TRACKMANIA_MAC_AUDIO" != on || architectures+=(x86_64)
probe_setup audio "${architectures[@]}"
configure_translation

i686-w64-mingw32-gcc -O2 -Wall -Wextra -Werror \
  "${PROJECT_DIR}/tests/audio-devices.c" -o "${probe_dir}/audio-devices.exe" -lole32
# Current mmdevapi loads the Unix audio library directly, bypassing DLL
# overrides. An empty driver list is Wine's supported no-audio setting.
driver=""
test "$TRACKMANIA_MAC_AUDIO" != on || driver=coreaudio
run_wine_probe 60 reg add 'HKCU\Software\Wine\Drivers' /v Audio /t REG_SZ /d "$driver" /f >/dev/null
run_wine_probe 60 "${probe_dir}/audio-devices.exe" "$TRACKMANIA_MAC_AUDIO"
say "PASS: Wine's playback devices match TRACKMANIA_MAC_AUDIO=$TRACKMANIA_MAC_AUDIO."
if test "$TRACKMANIA_MAC_AUDIO" = on; then
  for architecture in i686 x86_64; do
    compiler="${architecture}-w64-mingw32-gcc"
    "$compiler" -O2 -Wall -Wextra -Werror \
      "${PROJECT_DIR}/tests/audio-playback.c" -o "${probe_dir}/playback-${architecture}.exe" \
      -ldsound -ldxguid -lole32
    say "Testing $architecture playback clocks and 3D API state (audibility/spatialization not verified)"
    MVK_CONFIG_LOG_LEVEL=1 run_wine_probe 60 "${probe_dir}/playback-${architecture}.exe"
  done
fi
