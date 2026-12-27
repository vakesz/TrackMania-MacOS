#!/bin/bash
# Copy the launcher payload used by the hub and app wrappers. A packaged hub
# adds a relocatable CPython tree at project/python; installed app wrappers
# inherit it from there and never depend on the user's developer tools.

# Pin the commit a hub was built from so its build mode can fetch that exact
# source. Only the project's own .git counts; a parent repository is never
# consulted. A tree without .git (a staged payload being staged again) passes
# its existing record on, and one with neither records nothing.
record_build_revision() {
  local project="$1" file="$2" revision state

  rm -f -- "$file"
  if test -e "${project}/.git"; then
    revision="$(git -C "$project" rev-parse HEAD 2>/dev/null)" || return 0
    state=clean
    if test -n "$(git -C "$project" status --porcelain 2>/dev/null)"; then state=dirty; fi
    printf '%s\n%s\n' "$revision" "$state" >"$file"
  elif test -f "${project}/config/build-revision"; then
    cp "${project}/config/build-revision" "$file"
  fi
}

stage_launcher_payload() {
  local project="$1" destination="$2" module art patch folder

  mkdir -p "${destination}/src/shell" "${destination}/src/python/trackmania_mac" "${destination}/config"
  cp -R "${project}/src/shell/cli" "${project}/src/shell/lib" "${destination}/src/shell/"
  cp "${project}/src/python/trackmania_mac/"*.py "${destination}/src/python/trackmania_mac/"
  for module in app guard hub install session; do
    mkdir -p "${destination}/src/python/trackmania_mac/${module}"
    cp "${project}/src/python/trackmania_mac/${module}/__init__.py" \
      "${project}/src/python/trackmania_mac/${module}/"*.py \
      "${destination}/src/python/trackmania_mac/${module}/"
  done
  # Bytecode is never copied: the launcher must run installed sources as-is. It
  # only gets bytecode compiled from the copy (compile_payload_sources).
  find "${destination}/src" \( -name '__pycache__' -o -name '*.pyc' \) -prune -exec rm -rf {} +
  cp "${project}/config/dxvk.conf" "${project}/config/pins.json" "${project}/config/game-settings.json" \
    "${destination}/config/"
  mkdir -p "${destination}/config/titles"
  cp "${project}/config/titles/"*.json "${destination}/config/titles/"
  # Pinned root certificates for downloads checked with install/authenticode.py.
  mkdir -p "${destination}/config/trust"
  cp "${project}/config/trust/"*.cer "${destination}/config/trust/"
  # Patches for game executables (registry game_exe_patch), applied by install:
  # regular files only, never through a symlink.
  for patch in "${project}/config/exe-patches/"*/*.json; do
    folder="${patch%/*}"
    test -f "$patch" && test ! -L "$patch" && test ! -L "$folder" || continue
    mkdir -p "${destination}/config/exe-patches/${folder##*/}"
    cp "$patch" "${destination}/config/exe-patches/${folder##*/}/"
  done
  # The release version is read from pyproject.toml (src/shell/lib/version.sh).
  cp "${project}/pyproject.toml" "${destination}/"
  record_build_revision "$project" "${destination}/config/build-revision"
  # The runtime checksum pin (written by package-app.sh) travels with every
  # staging of the payload, including the app wrappers' installed copies.
  rm -f -- "${destination}/config/runtime-pin"
  if test -f "${project}/config/runtime-pin" && test ! -L "${project}/config/runtime-pin"; then
    cp "${project}/config/runtime-pin" "${destination}/config/runtime-pin"
  fi
  # The release asset digests are the fallback trust root for the runtime download.
  rm -f -- "${destination}/config/release-assets.sha256"
  if test -f "${project}/config/release-assets.sha256" && test ! -L "${project}/config/release-assets.sha256"; then
    cp "${project}/config/release-assets.sha256" "${destination}/config/release-assets.sha256"
  fi
  # Original per-title artwork, rasterized to PNG at package time. A checkout
  # has no PNGs; the hub then falls back to the SVGs in assets/titles.
  if test -d "${project}/assets/titles"; then
    mkdir -p "${destination}/assets/titles"
    for art in "${project}/assets/titles/"*.png ; do
      test -f "$art" || continue
      cp "$art" "${destination}/assets/titles/"
    done
  fi
  if test -d "${project}/python"; then
    test -x "${project}/python/bin/python3" \
      || die "Bundled Python is invalid: ${project}/python/bin/python3"
    # An APFS clone is faster and shares the disk space. It keeps the source's
    # modes where cp -R applies the umask, so only under the default one. Older
    # macOS cp -c fails across volumes instead of copying: then cp -R.
    { test "$(umask)" = 0022 && cp -cR "${project}/python" "${destination}/" 2>/dev/null; } \
      || cp -R "${project}/python" "${destination}/"
  fi
}

# compile_payload_sources PAYLOAD MODE — compile PAYLOAD/src/python with the
# payload's own Python, so a start does not compile the project's modules again
# (both the app and the wrappers' Python run without writing bytecode). MODE is
# the pyc invalidation mode: unchecked-hash inside a sealed app, checked-hash
# where a source can still be edited, so that the edit is never ignored. The
# files record paths relative to PAYLOAD. -I keeps the working folder and the
# environment (PYTHONPYCACHEPREFIX among it) out of the compile.
compile_payload_sources() {
  "$1/python/bin/python3" -I -m compileall -q \
    --invalidation-mode "$2" -s "$1" -p launcher "$1/src/python"
}
