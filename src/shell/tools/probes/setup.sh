#!/bin/bash
# Shared by the Wine smoke probes. Sourced; loads common.sh.
PROJECT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../../.." && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${PROJECT_DIR}/src/shell/lib/common.sh"

# probe_setup NAME ARCH... — check the compilers, Wine and the prefix, and set
# wine_bin and probe_dir, a scratch folder removed on exit.
probe_setup() {
  local name="$1" architecture compiler
  shift
  check_python
  for architecture in "$@"; do
    compiler="${architecture}-w64-mingw32-gcc"
    have "$compiler" || die "Missing $compiler. Install mingw-w64 to build smoke probes."
  done
  wine_bin="$(wine_binary)" || die "Wine is not installed."
  test -f "${TRACKMANIA_MAC_PREFIX}/system.reg" || die "Wine prefix is missing. Run make install first."
  probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-${name}.XXXXXX")"
  trap 'rm -rf "$probe_dir"' EXIT
}

# run_wine_probe SECONDS ARGS... — run Wine in the prefix, stopped after SECONDS.
run_wine_probe() {
  local seconds="$1"
  shift
  trackmania_mac_python -m trackmania_mac.probes.probe_runner "$seconds" \
    env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all "$wine_bin" "$@"
}
