#!/bin/bash
set -euo pipefail
arguments=("$@")
if test "${1:-}" = --async; then shift; fi
if test "${#arguments[@]}" -ne 0; then
  if test "$#" -ne 4 || test "$1" != --local; then
    printf '%s\n' 'Usage: smoke-network.sh [[--async] --local CONTROL_URL CASE_URL valid|untrusted|expired|hostname]' >&2
    exit 2
  fi
  case "$4" in valid|untrusted|expired|hostname) ;; *) printf '%s\n' 'Unknown TLS expectation.' >&2; exit 2 ;; esac
  for url in "$2" "$3"; do
    if ! [[ "$url" =~ ^https://127\.0\.0\.1:[0-9]+/[^\?\#@]*$ ]]; then
      printf '%s\n' 'Local TLS tests require https://127.0.0.1:PORT/path URLs without query or fragment.' >&2
      exit 2
    fi
  done
fi
# shellcheck source=src/shell/tools/probes/setup.sh
. "$(dirname -- "$0")/setup.sh"
probe_setup network i686 x86_64
configure_translation
for architecture in i686 x86_64; do
  "${architecture}-w64-mingw32-gcc" -O2 -Wall -Wextra -Werror \
    "${PROJECT_DIR}/tests/network.c" -o "${probe_dir}/${architecture}.exe" -lwinhttp
  run_wine_probe 90 "${probe_dir}/${architecture}.exe" ${arguments[@]+"${arguments[@]}"}
done
