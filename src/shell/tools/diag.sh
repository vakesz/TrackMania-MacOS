#!/bin/bash
# make diag and make report: play (or only report) with session diagnostics for
# the title in TRACKMANIA_MAC_TITLE (tmnf by default). The log is the one the
# title's apps write.

set -euo pipefail

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${SCRIPT_DIR}/../lib/common.sh"

usage() {
  say 'Usage: diag.sh diag|report'
}

log="${TRACKMANIA_MAC_LOG_DIR}/$(title_log_name "$TRACKMANIA_MAC_TITLE" play)"

case "${1:-}" in
  diag)
    status=0
    TRACKMANIA_MAC_DIAG=on trackmania_mac_python -m trackmania_mac.app.launch \
      "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" play "$log" || status=$?
    trackmania_mac_python -m trackmania_mac.session.report --log "$log" || true
    exit "$status"
    ;;
  report)
    trackmania_mac_python -m trackmania_mac.session.report --log "$log"
    ;;
  *) usage >&2; exit 2 ;;
esac
