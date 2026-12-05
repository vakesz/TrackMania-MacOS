#!/bin/bash
# Check the runtime parts Ubisoft Connect and Trackmania (2020) use: each fast path of Wine
# 0013 and 0016-0018 against its off-switch, and the adapter the 32-bit DXVK reports to
# Connect's browser. Older titles run with the off-switches set, so both states must work.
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
dxvk_dir="${runtime_dir}/lib/dxvk"
for dll in x32/d3d11.dll x32/dxgi.dll x64/d3d11.dll x64/dxgi.dll; do
  test -f "${dxvk_dir}/${dll}" || die "The runtime has no lib/dxvk/${dll}. Run make build."
done
probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-connect.XXXXXX")"
trap 'rm -rf "$probe_dir"' EXIT

# Runs a probe with the fast paths on (on) or off (off), printing its standard output.
run_probe() {
  local state="$1"
  shift
  local switches=(-u WINEVULKAN_NO_BATCH -u WINE_QPC_NO_TSC -u WINE_MSGWAIT_ASK_SERVER -u WINE_WOW64_FAR_JMP)
  if test "$state" = off; then
    switches=(WINEVULKAN_NO_BATCH=1 WINE_QPC_NO_TSC=1 WINE_MSGWAIT_ASK_SERVER=1 WINE_WOW64_FAR_JMP=1)
  fi
  trackmania_mac_python -m trackmania_mac.probes.probe_runner 120 env "${switches[@]}" \
    WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all "$@"
}

# Runs a probe in both states; they must both succeed and print the same thing.
same_in_both() {
  local name="$1" on off
  shift
  on="$(run_probe on "$@")" || die "${name} failed with the fast paths on."
  off="$(run_probe off "$@")" || die "${name} failed with the fast paths off."
  printf '%s\n' "$on"
  test "$on" = "$off" || {
    printf 'With the fast paths off:\n%s\n' "$off"
    die "${name} differs with the fast paths on and off."
  }
}

x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -Werror \
  "${PROJECT_DIR}/tests/qpc-counter.c" -o "${probe_dir}/qpc-counter.exe"
say 'Testing QueryPerformanceCounter (Wine 0017), WINE_QPC_NO_TSC unset and set'
for state in on off; do
  run_probe "$state" "$wine_bin" "${probe_dir}/qpc-counter.exe" || die "qpc-counter failed with the fast paths ${state}."
done

for architecture in i686 x86_64; do
  "${architecture}-w64-mingw32-gcc" -O2 -Wall -Wextra -Werror \
    "${PROJECT_DIR}/tests/message-wait.c" -o "${probe_dir}/message-wait-${architecture}.exe"
  say "Testing $architecture MsgWaitForMultipleObjectsEx (Wine 0018), WINE_MSGWAIT_ASK_SERVER unset and set"
  same_in_both "message-wait ${architecture}" "$wine_bin" "${probe_dir}/message-wait-${architecture}.exe"
done

# The draw goes through the 64-bit DXVK beside the probe.
mkdir "${probe_dir}/draw"
cp "${dxvk_dir}/x64/d3d11.dll" "${dxvk_dir}/x64/dxgi.dll" "${probe_dir}/draw/"
x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -Werror \
  "${PROJECT_DIR}/tests/vulkan-batch-draw.c" -o "${probe_dir}/draw/vulkan-batch-draw.exe" -ld3d11
say 'Testing batched Vulkan calls (Wine 0016), WINEVULKAN_NO_BATCH unset and set'
same_in_both vulkan-batch-draw env WINEDLLOVERRIDES='d3d11,dxgi=n' DXVK_LOG_LEVEL=none \
  "$wine_bin" "${probe_dir}/draw/vulkan-batch-draw.exe"

# Named like Connect's browser so that the [UplayWebCore.exe] section of dxvk.conf applies.
# A 32-bit process, so it also crosses into 64-bit code through Wine 0013 either way.
mkdir "${probe_dir}/connect"
cp "${dxvk_dir}/x32/d3d11.dll" "${dxvk_dir}/x32/dxgi.dll" "${probe_dir}/connect/"
i686-w64-mingw32-gcc -municode -O2 -Wall -Wextra -Werror \
  "${PROJECT_DIR}/tests/dxgi-adapter.c" -o "${probe_dir}/connect/UplayWebCore.exe" -ldxgi -ldxguid
dxvk_config="${runtime_dir}/config/dxvk.conf"
say 'Testing the adapter Connect sees (DXVK x32 0001 and dxvk.conf), WINE_WOW64_FAR_JMP unset and set'
same_in_both dxgi-adapter env WINEDLLOVERRIDES='d3d11,dxgi=n' DXVK_LOG_LEVEL=none \
  DXVK_CONFIG_FILE="Z:${dxvk_config//\//\\}" \
  "$wine_bin" "${probe_dir}/connect/UplayWebCore.exe" 'AMD Radeon RX 6800 XT'
