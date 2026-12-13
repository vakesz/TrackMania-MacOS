#!/bin/bash
# Complete runtime installation. Sourced by install.sh after common.sh.

runtime_is_complete() {
  trackmania_mac_python -m trackmania_mac.install.runtime_manifest verify "$1" "$RUNTIME_VERSION"
}

# auto installs a finished local build when present, else downloads; download
# always fetches the release runtime; build compiles it and installs the result.
validate_runtime_source() {
  # Unset means auto; an empty value is a mistake, not a default.
  case "${TRACKMANIA_MAC_RUNTIME_SOURCE-auto}" in
    auto|download|build) ;;
    *) die "Invalid TRACKMANIA_MAC_RUNTIME_SOURCE: use auto, download or build." ;;
  esac
  if test "${TRACKMANIA_MAC_RUNTIME_SOURCE-auto}" = build && test -n "${TRACKMANIA_MAC_RUNTIME_ARCHIVE:-}"; then
    die "TRACKMANIA_MAC_RUNTIME_ARCHIVE installs a downloaded runtime; it cannot be combined with TRACKMANIA_MAC_RUNTIME_SOURCE=build."
  fi
}

runtime_download_hint() {
  if test "${TRACKMANIA_MAC_RUNTIME_SOURCE-auto}" = auto; then
    printf 'Run make build, or supply TRACKMANIA_MAC_RUNTIME_ARCHIVE and TRACKMANIA_MAC_RUNTIME_SHA256.'
  else
    printf 'Check the connection, or supply TRACKMANIA_MAC_RUNTIME_ARCHIVE and TRACKMANIA_MAC_RUNTIME_SHA256.'
  fi
}

# Print the runtime checksum pinned in config/runtime-pin ("<version> <sha256>"),
# found like the payload's other config files. Prints nothing when there is no
# usable pin; a pin for another version is ignored with a warning.
_runtime_pin_file_checksum() {
  local file="${TRACKMANIA_MAC_PROJECT_DIR}/config/runtime-pin" version hash extra
  test -f "$file" && test ! -L "$file" || return 0
  read -r version hash extra <"$file" || true
  if [[ ! "$hash" =~ ^[0-9a-fA-F]{64}$ ]] || test -n "$extra"; then
    warn "Ignoring malformed runtime pin: $file"
    return 0
  fi
  if test "$version" != "$RUNTIME_VERSION"; then
    warn "Ignoring runtime pin for version ${version}; this is runtime ${RUNTIME_VERSION}."
    return 0
  fi
  printf '%s' "$hash" | tr 'A-F' 'a-f'
}

# Print the digest config/release-assets.sha256 lists for this runtime archive (the
# one line whose second field is exactly RUNTIME_ARCHIVE_NAME), under the same rules
# as the runtime pin file. Prints nothing when there is no usable entry.
_runtime_release_assets_checksum() {
  local file="${TRACKMANIA_MAC_PROJECT_DIR}/config/release-assets.sha256" lines hash _name extra
  test -f "$file" && test ! -L "$file" || return 0
  lines="$(awk -v name="$RUNTIME_ARCHIVE_NAME" '$2 == name' "$file")" || return 0
  test -n "$lines" || return 0
  if test "$(printf '%s\n' "$lines" | wc -l | tr -d ' ')" != 1; then
    warn "Ignoring ambiguous release-assets entry for $RUNTIME_ARCHIVE_NAME: $file"
    return 0
  fi
  read -r hash _name extra <<<"$lines"
  if [[ ! "$hash" =~ ^[0-9a-fA-F]{64}$ ]] || test -n "$extra"; then
    warn "Ignoring malformed release-assets entry for $RUNTIME_ARCHIVE_NAME: $file"
    return 0
  fi
  printf '%s' "$hash" | tr 'A-F' 'a-f'
}

# Print the trusted runtime checksum: config/runtime-pin first, then the entry in
# config/release-assets.sha256. Prints nothing when neither yields one.
runtime_pinned_checksum() {
  local pinned
  pinned="$(_runtime_pin_file_checksum)"
  if test -z "$pinned"; then pinned="$(_runtime_release_assets_checksum)"; fi
  printf '%s' "$pinned"
}

find_git() {
  if test -x /usr/bin/git; then
    printf '%s' /usr/bin/git
  else
    command -v git || true
  fi
}

# Run git without the user's global and system configuration, credential
# helpers, prompts, fsmonitor and hooks (the workspace's own and the configured
# hooks path), and without inherited repository-location variables. Proxy
# variables such as HTTPS_PROXY still apply.
git_isolated() {
  env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY \
    -u GIT_ALTERNATE_OBJECT_DIRECTORIES -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT \
    -u GIT_NAMESPACE -u GIT_CEILING_DIRECTORIES \
    GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 GIT_ASKPASS='' \
    "$git_bin" -c credential.helper= -c core.fsmonitor=false -c core.hooksPath=/dev/null "$@"
}

# Fetch exactly the commit this hub was built from (recorded in
# config/build-revision) into a workspace under the cache. Runs inside
# install_wine_runtime's subshell: it uses its cleanup trap, and sets the
# caller's tree (deliberately not local) and workspace. The workspace stays after a failure so a rerun
# resumes, and install_wine_runtime removes it after a successful install.
clone_source_revision() {
  local file="${TRACKMANIA_MAC_PROJECT_DIR}/config/build-revision"
  local revision state extra head clone git_bin

  test -f "$file" && test ! -L "$file" \
    || die "This hub has no build revision; build the runtime from a checkout with make install RUNTIME=build"
  revision="$(sed -n 1p "$file")"
  state="$(sed -n 2p "$file")"
  extra="$(sed -n '3,$p' "$file")"
  [[ "$revision" =~ ^[0-9a-f]{40}$ ]] \
    || die "This hub's build revision is malformed; build the runtime from a checkout with make install RUNTIME=build"
  case "$state" in
    clean|dirty) ;;
    *) die "This hub's build revision is malformed; build the runtime from a checkout with make install RUNTIME=build" ;;
  esac
  test -z "$extra" \
    || die "This hub's build revision is malformed; build the runtime from a checkout with make install RUNTIME=build"
  test "$state" = clean \
    || die "This hub was built from uncommitted changes; build the runtime from a checkout with make install RUNTIME=build"
  tree="${TRACKMANIA_MAC_CACHE}/build/${revision}"
  case "$tree" in
    *[[:space:]]*) die "Build from a cache folder without spaces; Wine makefiles require this. Set TRACKMANIA_MAC_CACHE to another path (now: $TRACKMANIA_MAC_CACHE)." ;;
  esac
  git_bin="$(find_git)"
  test -n "$git_bin" || die "git is required to build the runtime; install full Xcode."

  if test -e "$tree" || test -L "$tree"; then
    # Never delete or reuse something unexpected.
    test -d "$tree" && test ! -L "$tree" && test -d "${tree}/.git" && test ! -L "${tree}/.git" \
      || die "Unexpected build workspace; remove it to rebuild: $tree"
    head="$(git_isolated -C "$tree" rev-parse HEAD 2>/dev/null)" || head=
    test "$head" = "$revision" \
      || die "The build workspace is not at commit $revision; remove it to rebuild: $tree"
    # The builder writes only to .build/ and upstream/, both gitignored, so any
    # other change means the workspace was edited.
    test -z "$(git_isolated -C "$tree" status --porcelain)" \
      || die "The build workspace was modified. Remove it to rebuild: $tree"
    say "Resuming the build in $tree"
  else
    mkdir -p "${TRACKMANIA_MAC_CACHE}/build" || die "Cannot create the build cache."
    # Leftovers of an interrupted clone; a symlink is not ours to remove.
    for clone in "${TRACKMANIA_MAC_CACHE}/build/".clone.*; do
      if test -d "$clone" && test ! -L "$clone"; then rm -rf -- "$clone"; fi
    done
    clone="$(mktemp -d "${TRACKMANIA_MAC_CACHE}/build/.clone.XXXXXX")" || die "Cannot create build staging directory."
    printf -v cleanup '%s; rm -rf -- %q' "$cleanup" "$clone"
    # shellcheck disable=SC2064
    trap "$cleanup" EXIT
    say "Fetching commit $revision"
    git_isolated -C "$clone" init -q --template= || die "Cannot initialise the build workspace."
    git_isolated -C "$clone" remote add origin "$RUNTIME_REPOSITORY_URL" || die "Cannot configure the build workspace."
    git_isolated -C "$clone" fetch -q --depth 1 origin "$revision" \
      || die "Cannot fetch commit $revision from $RUNTIME_REPOSITORY_URL. Was it pushed?"
    git_isolated -C "$clone" checkout -q --detach "$revision" || die "Cannot check out commit $revision."
    head="$(git_isolated -C "$clone" rev-parse HEAD)" || head=
    test "$head" = "$revision" || die "Fetched commit does not match $revision."
    # BSD mv would nest into an existing directory, so refuse one first.
    test ! -e "$tree" && test ! -L "$tree" || die "Unexpected build workspace; remove it: $tree"
    mv "$clone" "$tree" || die "Cannot publish the build workspace."
  fi
  workspace="$tree"
  say "Build workspace: $tree (kept if the install fails so a rerun resumes; removed after success)"
}

homebrew_bin_dirs() {
  printf '%s\n' /usr/local/bin /opt/homebrew/bin
}

# Compile the runtime, in this checkout or in a clone of the hub's own commit,
# and set the caller's built to the result. Also runs inside the install subshell.
build_runtime_locally() {
  local script="${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/tools/build-runtime.sh"
  local tree="$TRACKMANIA_MAC_PROJECT_DIR" dir build_path="$PATH"

  if test ! -f "$script"; then
    clone_source_revision
    script="${tree}/src/shell/tools/build-runtime.sh"
  fi
  # A GUI-launched hub has a minimal PATH that hides Homebrew. Each hit is
  # prepended, so the later entry in homebrew_bin_dirs wins.
  if ! command -v brew >/dev/null 2>&1; then
    while IFS= read -r dir; do
      if test -x "${dir}/brew"; then build_path="${dir}:${build_path}"; fi
    done < <(homebrew_bin_dirs)
  fi
  say "Building the Wine runtime from source (this takes a long time)"
  without_operation_lock env PATH="$build_path" /bin/bash "$script" \
    || die "The runtime build failed. It resumes when you run the installer again${workspace:+ (workspace: $workspace)}."
  built="${tree}/.build/release/runtime"
  test -e "$built" || die "The runtime build produced no runtime at $built"
}

install_wine_runtime() {
  local built="${TRACKMANIA_MAC_PROJECT_DIR}/.build/release/runtime"
  local archive="${TRACKMANIA_MAC_RUNTIME_ARCHIVE:-}"
  local expected="${TRACKMANIA_MAC_RUNTIME_SHA256:-}"
  local mode="${TRACKMANIA_MAC_RUNTIME_SOURCE-auto}"
  local workspace=""
  local staging source cleanup status pinned

  validate_runtime_source
  is_safe_managed_path "$TRACKMANIA_MAC_RUNTIME" || die "Unsafe runtime path: $TRACKMANIA_MAC_RUNTIME"
  if test -e "$TRACKMANIA_MAC_RUNTIME" || test -L "$TRACKMANIA_MAC_RUNTIME"; then
    runtime_is_complete "$TRACKMANIA_MAC_RUNTIME" \
      || die "Existing runtime is damaged or not owned. Move it aside while the game is closed: $TRACKMANIA_MAC_RUNTIME"
    if test -z "$archive"; then
      if test "$mode" = auto; then
        say "Runtime $RUNTIME_VERSION is installed at $TRACKMANIA_MAC_RUNTIME"
      else
        say "Runtime $RUNTIME_VERSION is already installed at $TRACKMANIA_MAC_RUNTIME; remove it while the game is closed to reinstall."
      fi
      return
    fi
  fi
  mkdir -p "$(dirname "$TRACKMANIA_MAC_RUNTIME")" "$TRACKMANIA_MAC_CACHE" || die "Cannot create runtime directories."
  # Keep cleanup local to this operation, including a failed checksum or extraction.
  (
    set -e
    # build_runtime_locally appends its own clone cleanup to this EXIT trap.
    cleanup=':'
    # shellcheck disable=SC2064
    trap "$cleanup" EXIT
    trap 'exit 1' HUP INT TERM
    # A source build can take hours; create the staging directory only after
    # it, so a concurrent install's stale sweep never sees it idle for long.
    if test -z "$archive" && test "$mode" = build; then
      build_runtime_locally
    fi
    sweep_stale "$(dirname "$TRACKMANIA_MAC_RUNTIME")" '.runtime-install.*'
    staging="$(mktemp -d "$(dirname "$TRACKMANIA_MAC_RUNTIME")/.runtime-install.XXXXXX")" \
      || die "Cannot create runtime staging directory."
    # Bash 3.2 unwinds function locals before EXIT on errexit. Capture the path.
    printf -v cleanup '%s; rm -rf -- %q' "$cleanup" "$staging"
    # shellcheck disable=SC2064
    trap "$cleanup" EXIT
    if test -z "$archive" && test "$mode" != download && { test -e "$built" || test -L "$built"; }; then
      say "Installing the local source build"
      cp -pRP "$built" "${staging}/runtime" || die "Cannot copy the local runtime."
    else
      if test -z "$archive"; then
        archive="${TRACKMANIA_MAC_CACHE}/${RUNTIME_ARCHIVE_NAME}"
        pinned="$(runtime_pinned_checksum)"
        if test -z "$pinned" && test "${TRACKMANIA_MAC_RUNTIME_ALLOW_UNPINNED:-0}" != 1; then
          die "No pinned checksum for runtime $RUNTIME_VERSION (config/runtime-pin or config/release-assets.sha256). Refusing to trust a checksum fetched from the release itself; set TRACKMANIA_MAC_RUNTIME_ALLOW_UNPINNED=1 to accept it anyway."
        fi
        if curl -q --fail --location --retry 3 --retry-all-errors --connect-timeout 20 --speed-limit 1024 --speed-time 60 \
          --output "${staging}/release.sha256" \
          "${RUNTIME_RELEASE_URL}/${RUNTIME_ARCHIVE_NAME}.sha256"; then
          expected="$(awk 'NR==1 {print $1}' "${staging}/release.sha256")"
          [[ "$expected" =~ ^[0-9a-fA-F]{64}$ ]] || die "Invalid release checksum."
          expected="$(printf '%s' "$expected" | tr 'A-F' 'a-f')"
        elif test -n "$pinned"; then
          # The pin is authoritative; the release checksum is only a tamper
          # cross-check, so a cached archive still reinstalls offline.
          expected=""
        else
          die "Cannot download runtime release $RUNTIME_VERSION. $(runtime_download_hint)"
        fi
        if test -z "$pinned"; then
          warn "The runtime checksum is unpinned and came from the release itself; a compromised release could replace both archive and checksum."
        elif test -n "$expected" && test "$pinned" != "$expected"; then
          die "The release checksum for runtime $RUNTIME_VERSION ($expected) differs from the checksum pinned in this hub ($pinned). Refusing to install."
        else
          expected="$pinned"
        fi
        download_verified "${RUNTIME_RELEASE_URL}/${RUNTIME_ARCHIVE_NAME}" "$archive" "$expected" \
          || die "Cannot download the runtime archive."
      else
        [[ "$expected" =~ ^[0-9a-fA-F]{64}$ ]] || die "Set TRACKMANIA_MAC_RUNTIME_SHA256 to the downloaded archive's published checksum."
        expected="$(printf '%s' "$expected" | tr 'A-F' 'a-f')"
        verify_file "$archive" "$expected" || die "Runtime archive SHA-256 mismatch."
      fi
      trackmania_mac_python -m trackmania_mac.install.runtime_manifest extract "$archive" "$staging" "$expected" \
        || die "Cannot extract the runtime archive safely."
    fi
    source="${staging}/runtime"
    # Verify the staged tree before executing anything from it. When the
    # destination already exists no probe runs, and publish verifies the source
    # itself, so a second pass here would hash the same unchanged tree twice.
    # (The copy of a local build is verified here, not the original beforehand.)
    if test ! -e "$TRACKMANIA_MAC_RUNTIME" && test ! -L "$TRACKMANIA_MAC_RUNTIME"; then
      runtime_is_complete "$source" || die "The runtime is incomplete or has the wrong version. If a file listed in SHA256SUMS is missing above, antivirus software may have removed it; exclude $TRACKMANIA_MAC_SUPPORT from scanning and install again."
      without_operation_lock "${source}/bin/wine" --version || die "Wine runtime probe failed."
      # An unsupported Rosetta only costs speed, so it must not block the install.
      if test "$TRACKMANIA_MAC_X87" = on && ! without_operation_lock "${source}/bin/x87sidecar" --probe; then
        warn "$TRACKMANIA_MAC_X87_UNSUPPORTED_HINT"
      fi
    fi
    trackmania_mac_python -m trackmania_mac.install.runtime_manifest publish "$source" "$TRACKMANIA_MAC_RUNTIME" "$RUNTIME_VERSION" \
      || die "Cannot publish runtime. Existing destinations are never replaced. If a file listed in SHA256SUMS is missing above, antivirus software may have removed it; exclude $TRACKMANIA_MAC_SUPPORT from scanning and install again."
    # Only a workspace this installer cloned is removed; a checkout keeps its .build.
    if test -n "$workspace"; then rm -rf -- "$workspace"; fi
  )
  status=$?
  test "$status" -eq 0 || return "$status"
  say "Installed Wine, D9VK, MoltenVK and patched x87sidecar."
}
