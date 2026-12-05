#!/bin/bash
# Print the Python interpreter this checkout uses (3.12 or newer), for the
# Makefile and the tests. The lookup lives in src/shell/lib/common.sh.

set -euo pipefail

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${SCRIPT_DIR}/../lib/common.sh"

check_python
printf '%s\n' "$TRACKMANIA_MAC_PYTHON"
