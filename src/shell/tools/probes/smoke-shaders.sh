#!/bin/bash
# Check legacy shader profile overloads through the real D3DX entry points.
set -euo pipefail
# shellcheck source=src/shell/tools/probes/setup.sh
. "$(dirname -- "$0")/setup.sh"
probe_setup shaders i686 x86_64
configure_translation
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  "$compiler" -O2 -Wall -Wextra -Werror \
    "${PROJECT_DIR}/tests/shader-profiles.c" -o "${probe_dir}/shader-profiles-${architecture}.exe"
  for sdk in 30 36 37 43; do
    mode=legacy
    test "$sdk" -le 36 || mode=modern
    say "Testing $architecture D3DX9 SDK $sdk ($mode compiler)"
    WINEDLLOVERRIDES="d3dx9_${sdk},d3dcompiler_43,wined3d=b" \
      run_wine_probe 60 "${probe_dir}/shader-profiles-${architecture}.exe" "d3dx9_${sdk}.dll" "$mode"
    if test "$sdk" -gt 36; then
      say "Testing $architecture D3DX9 SDK $sdk legacy compiler flag"
      WINEDLLOVERRIDES="d3dx9_${sdk},d3dcompiler_43,wined3d=b" \
        run_wine_probe 60 "${probe_dir}/shader-profiles-${architecture}.exe" "d3dx9_${sdk}.dll" legacy-flag
    fi
  done
done
