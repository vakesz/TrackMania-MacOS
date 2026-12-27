#!/bin/bash
# Check that Direct3D 9 shaders draw the same picture as MSL 3.0, which Play asks for, as with
# MoltenVK's own choice of Metal language version, also when MSL 3.0 cannot be compiled because
# Wine's Metal cache is out of reach (MoltenVK 0002).
set -euo pipefail
SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/../../../.." && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${PROJECT_DIR}/src/shell/lib/common.sh"

check_python
have i686-w64-mingw32-gcc || die "Missing i686-w64-mingw32-gcc. Install mingw-w64 to build smoke probes."
wine_bin="$(wine_binary)" || die "Wine is not installed."
test -f "${TRACKMANIA_MAC_PREFIX}/system.reg" || die "Wine prefix is missing. Run make install first."
test -f "$TRACKMANIA_MAC_D9VK_DLL" || die "The runtime has no lib/d9vk/d3d9.dll. Run make build."
configure_translation
probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-msl.XXXXXX")"
trap 'rm -rf "$probe_dir"' EXIT

cp "$TRACKMANIA_MAC_D9VK_DLL" "${probe_dir}/d3d9.dll"
i686-w64-mingw32-gcc -O2 -Wall -Wextra -Werror \
  "${PROJECT_DIR}/tests/d3d9-shader-draw.c" -o "${probe_dir}/d3d9-shader-draw.exe" -ld3d9
# A draw skipped while its shader compiles would look like a fault. Ignore the user's settings too.
printf 'dxvk.enableAsync = False\n' >"${probe_dir}/dxvk.conf"

sandbox_rule=
# Draws every case with the given setting of the version and prints the checksums. MoltenVK
# names the version it uses in its log.
draw() {
  local log="$1"
  shift
  trackmania_mac_python -m trackmania_mac.probes.probe_runner 300 env -u MVK_MAX_MSL_VERSION "$@" \
    WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all MVK_CONFIG_LOG_LEVEL=3 \
    WINEDLLOVERRIDES='d3d9=n;d3dx9_43,wined3d=b' WINE_D3D_CONFIG=renderer=gdi \
    DXVK_LOG_LEVEL=none DXVK_STATE_CACHE=0 DXVK_CONFIG_FILE="${probe_dir}/dxvk.conf" \
    /usr/bin/sandbox-exec -p "(version 1)(allow default)${sandbox_rule}" \
    "$wine_bin" "${probe_dir}/d3d9-shader-draw.exe" 2>"$log"
}

say 'Testing Direct3D 9 shaders (MoltenVK 0002), MVK_MAX_MSL_VERSION unset and 30000'
newest="$(draw "${probe_dir}/newest.log")" || die "The shaders failed with MoltenVK's own version."
capped="$(draw "${probe_dir}/capped.log" MVK_MAX_MSL_VERSION=30000)" || die "The shaders failed as MSL 3.0."
grep -aFq 'Metal Shading Language 3.0' "${probe_dir}/capped.log" \
  || die "MoltenVK ignored MVK_MAX_MSL_VERSION. Is this runtime older than MoltenVK 0002?"
tail -n 1 <<<"$capped"
test "$newest" = "$capped" || {
  diff <(printf '%s\n' "$newest") <(printf '%s\n' "$capped") || true
  die "Some shaders draw differently as MSL 3.0."
}

# On macOS 14, MoltenVK's own choice needs the cache too, so there is nothing to fall back to.
if grep -aFq 'Metal Shading Language 3.1' "${probe_dir}/newest.log"; then
  exit 0
fi
say "Testing MVK_MAX_MSL_VERSION=30000 without access to Wine's Metal cache"
sandbox_rule="(deny file* (subpath \"/private$(getconf DARWIN_USER_CACHE_DIR)org.winehq.wine\"))"
blocked="$(draw "${probe_dir}/blocked.log" MVK_MAX_MSL_VERSION=30000)" \
  || die "The shaders failed as MSL 3.0 without Wine's Metal cache."
grep -aFq 'Ignoring MVK_MAX_MSL_VERSION' "${probe_dir}/blocked.log" \
  || die "MoltenVK did not go back to its own version without Wine's Metal cache."
test "$newest" = "$blocked" || die "Some shaders draw differently without Wine's Metal cache."
