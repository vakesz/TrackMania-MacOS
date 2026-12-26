#!/bin/bash
# Check that new shaders do not freeze a frame with the D9VK renderer (D9VK 0005): a target drawn
# in every frame skips a draw until its shader is compiled, whether it is the back buffer or an
# offscreen target. A target drawn once or not cleared would keep the gap, so it waits. The image
# must match synchronous compilation.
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
probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-async.XXXXXX")"
trap 'rm -rf "$probe_dir"' EXIT

cp "$TRACKMANIA_MAC_D9VK_DLL" "${probe_dir}/d3d9.dll"
i686-w64-mingw32-gcc -O2 -Wall -Wextra -Werror \
  "${PROJECT_DIR}/tests/d3d9-async-compile.c" -o "${probe_dir}/d3d9-async-compile.exe" -ld3d9 -lgdi32
printf 'dxvk.enableAsync = True\n' >"${probe_dir}/async.conf"
printf 'dxvk.enableAsync = False\n' >"${probe_dir}/sync.conf"

# Prints the image hash of one run with an empty state cache.
draw() {
  local config="$1" target="$2" expected="$3" output cache
  cache="$(mktemp -d "${probe_dir}/cache.XXXXXX")"
  output="$(trackmania_mac_python -m trackmania_mac.probes.probe_runner 120 env \
    WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all WINE_D3D_CONFIG=renderer=gdi MVK_CONFIG_LOG_LEVEL=1 \
    WINEDLLOVERRIDES='d3d9=n;wined3d=b' DXVK_LOG_LEVEL=none DXVK_STATE_CACHE_PATH="$cache" \
    DXVK_CONFIG_FILE="${probe_dir}/${config}.conf" \
    "$wine_bin" "${probe_dir}/d3d9-async-compile.exe" "$target" 20 "$RANDOM" "$expected")" || {
    printf '%s\n' "$output" >&2
    return 1
  }
  printf '%s\n' "$output" >&2
  printf '%s\n' "$output" | tr -d '\r' | sed -n 's/.*, image \([0-9a-f]*\)$/\1/p'
}

say 'Testing synchronous shader compilation'
reference="$(draw sync bb2 wait)" || die "The synchronous run failed."
test -n "$reference" || die "The synchronous run printed no image hash."
for target in bb1 bb2 bb3 off both once keep never; do
  expected="skip"
  case "$target" in once|keep|never) expected="wait" ;; esac
  say "Testing asynchronous shader compilation, target ${target}"
  image="$(draw async "$target" "$expected")" || die "Asynchronous compilation failed for ${target}."
  test "$image" = "$reference" || die "The image for ${target} differs from the synchronous one."
done
