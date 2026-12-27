#!/bin/bash
# Check that new shaders compile in parallel when Play asks for it (MoltenVK 0003), and that the
# frame that needs them is complete and the same as when they are compiled one by one.
set -euo pipefail
SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/../../../.." && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${PROJECT_DIR}/src/shell/lib/common.sh"

check_python
have i686-w64-mingw32-gcc || die "Missing i686-w64-mingw32-gcc. Install mingw-w64 to build smoke probes."
wine_bin="$(wine_binary)" || die "Wine is not installed."
test -f "${TRACKMANIA_MAC_PREFIX}/system.reg" || die "Wine prefix is missing. Run make install first."
test -f "$TRACKMANIA_MAC_D9VK_DLL" || die "D9VK d3d9.dll is missing: $TRACKMANIA_MAC_D9VK_DLL. Run make build."
configure_translation
probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-compile.XXXXXX")"
trap 'rm -rf "$probe_dir"' EXIT

cp "$TRACKMANIA_MAC_D9VK_DLL" "${probe_dir}/d3d9.dll"
i686-w64-mingw32-gcc -O2 -Wall -Wextra -Werror \
  "${PROJECT_DIR}/tests/d3d9-parallel-compile.c" -o "${probe_dir}/d3d9-parallel-compile.exe" -ld3d9
# D9VK would skip draws while their shaders compile, on some targets.
printf 'dxvk.enableAsync = False\n' >"${probe_dir}/dxvk.conf"

# Runs the program with shaders that Metal has not seen before.
seed="$((RANDOM * 3))"
draw() {
  local defer="$1"
  shift
  seed="$((seed + 1))"
  output="$(trackmania_mac_python -m trackmania_mac.probes.probe_runner 180 env \
    WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all WINE_D3D_CONFIG=renderer=gdi MVK_CONFIG_LOG_LEVEL=1 \
    WINEDLLOVERRIDES='d3d9=n;wined3d=b' DXVK_LOG_LEVEL=none DXVK_STATE_CACHE=0 \
    DXVK_CONFIG_FILE="${probe_dir}/dxvk.conf" MVK_DEFER_PIPELINE_COMPILES="$defer" \
    "$wine_bin" "${probe_dir}/d3d9-parallel-compile.exe" 60 "$seed" "$@" | tr -d '\r')" || {
    printf '%s\n' "$output" >&2
    return 1
  }
  printf '%s\n' "$output"
}
first_frame() { sed -n 's/.* first frame \([0-9]*\) ms.*/\1/p' <<<"$output"; }

say 'Testing 60 new shaders, compiled one by one'
draw 0 || die 'The shaders failed when compiled one by one.'
image="${output##* }" serial="$(first_frame)"
say 'Testing 60 new shaders, compiled in parallel (MoltenVK 0003)'
draw 1 || die 'The shaders failed when compiled in parallel.'
test "${output##* }" = "$image" || die 'The image differs from the one with shaders compiled one by one.'
# About a quarter of the time on an idle Mac. The margin is for a busy one.
test "$(($(first_frame) * 4))" -lt "$((serial * 3))" \
  || die 'The shaders did not compile in parallel. Is this runtime older than MoltenVK 0003?'
say 'Testing a device that is released while its shaders compile'
draw 1 release || die 'Releasing the device during a compile failed.'
