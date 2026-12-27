#!/bin/bash
# Exercise TMNF's precision mode across the optional translator's code paths.
set -euo pipefail
SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/../../../.." && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${PROJECT_DIR}/src/shell/lib/common.sh"

check_python
export TRACKMANIA_MAC_X87=on
source_dir="${TRACKMANIA_MAC_X87_SRC:-${PROJECT_DIR}/.build/release/work/x87sidecar}"
sidecar="${source_dir}/bin/x87sidecar"
if test ! -x "$sidecar"; then
  if test "${TRACKMANIA_MAC_X87_SOURCE_ONLY:-0}" = 1; then
    die "Source-only probe requires an executable sidecar: $sidecar"
  fi
  say 'SKIP: source-only (no source-built x87sidecar); falling back to the installed-runtime Wine probe series (smoke-x87.sh, several minutes).'
  export ROSETTA_X87_PATH="$TRACKMANIA_MAC_SIDECAR"
  say 'Testing installed translator Wine integration (TRACKMANIA_MAC_X87=on)'
  exec "${SCRIPT_DIR}/smoke-x87.sh"
fi
export ROSETTA_X87_PATH="$sidecar"
# The probes are Mach-O programs: with saved translations their x87 code would skip the hook.
unset X87_KEEP_AOT
trackmania_mac_python -m trackmania_mac.probes.probe_runner 60 "$sidecar" --probe
for mode in default general exact direct unfused pressure; do
  mode_vars=(X87_DISABLE_X87_IR=0 X87_DISABLE_ALL_FUSIONS=0)
  case "$mode" in
    general) mode_vars=(X87_DISABLE_X87_IR=0 X87_DISABLE_ALL_FUSIONS=0 X87_PC24_ERROR_TERM=0) ;;
    exact) mode_vars=(X87_DISABLE_X87_IR=0 X87_DISABLE_ALL_FUSIONS=0 X87_PC24_RUNS=0) ;;
    direct) mode_vars=(X87_DISABLE_X87_IR=1 X87_DISABLE_ALL_FUSIONS=0) ;;
    unfused) mode_vars=(X87_DISABLE_X87_IR=1 X87_DISABLE_ALL_FUSIONS=1) ;;
    pressure) mode_vars=(X87_DISABLE_X87_IR=0 X87_DISABLE_ALL_FUSIONS=0 X87_FPR_POOL_LIMIT=5) ;;
  esac
  # Storm checks interruption stability, not an independent numeric RC oracle.
  # STORM_PC24 sets its input CW; the sample does not load it before every case.
  # test_x87_cross_reply_exact (patch 0006) needs the native slots and enough GPRs
  # for its exact integer stores, so neither knob is inherited.
  for probe in test_precision_control test_pc24_arithmetic test_pc24_host_state test_rc_rounding \
    test_pc24_slot_reads test_arith test_flags_across_x87 test_fxch test_x87_signal_storm \
    test_x87_cross_reply_exact; do
    say "Testing $probe ($mode)"
    trackmania_mac_python -m trackmania_mac.probes.probe_runner 60 \
      env -u X87_FPR_POOL_LIMIT -u X87_PC24_RUNS -u X87_PC24_ERROR_TERM -u X87_NATIVE_SLOTS -u X87_GPR_POOL_LIMIT -u STORM_CASE STORM_PC24=1 TEST_PC24=1 X87_ENABLE_IR_SPLIT=1 X87_ENABLE_IR_REMAT=1 X87_ENABLE_FMA_CONTRACT=0 X87_FAST_ROUND=0 \
      "${mode_vars[@]}" "$sidecar" --cooperative "${source_dir}/bin/tests/$probe"
  done
done
if test "${TRACKMANIA_MAC_X87_SOURCE_ONLY:-0}" = 1; then
  exit 0
fi
say "Testing automatic Wine integration (32-bit and 64-bit)"
ROSETTA_X87_PATH="$sidecar" X87_ENABLE_FMA_CONTRACT=0 X87_FAST_ROUND=0 \
  "${SCRIPT_DIR}/smoke-x87.sh"
