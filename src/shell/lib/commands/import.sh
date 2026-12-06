#!/bin/bash
# Local imports for retail titles and existing Steam game folders (steam-copy
# titles). A disk-image title takes its retail setup program (.exe), a disc
# image (.iso or .dmg, mounted read-only for the whole import) or a folder that
# holds the disc's files; for the last two, find_disc_setup picks the setup
# program at the top of the disc. Local owned media only. Serial keys are
# entered inside the game and are never stored. An import does not change a
# title's registry status; it stays provisional or unsupported until user media
# is inventoried.
#
# A retail title with steps after its setup (title_is_layered: pinned official
# updates, an overlay, the NX_COMPAT flag) gets them from apply_title_layers in
# install/game.sh: the downloads are verified before the setup, so a failed
# download costs no clicks, the updates run silently, and each finished update
# is recorded in drive_c/trackmania-mac-updates.done. When the game is already
# installed, an import of such a title skips the setup: it does nothing when the
# executable is the pinned build, sets only the NX_COMPAT flag when that is all
# that is left, and otherwise repeats the steps (the updates not yet recorded,
# the overlay, the flag), which finishes an import that stopped.
#
# A retail title with a setup patch (title_has source-patch: Sunrise eXtreme)
# runs a modified copy of its disc's setup, silently, whose last page does not
# offer to start the game (trackmania_mac.install.setup_patch, written to a *.inner
# folder in the cache and removed when the setup ends). A setup that is not the
# one the registry pins, another printing or language, runs unchanged and is
# clicked through.
#
# An archive title (installer kind archive: TrackMania Original) takes the game
# archive the player downloaded, a zip pinned by its whole-file SHA-256 and
# size. It is read where it is, never copied, and unpacked into the game folder
# by trackmania_mac.install.game_archive (the registry's source_archive says
# which files are left out); the NX_COMPAT flag and the pinned-executable check
# follow. The executable moves into place last, so an import that stopped while
# unpacking unpacks again over what it wrote; one that stopped later only sets
# the flag. Another build already in the game folder is refused, and so is a
# folder that already holds a file the archive leaves out (such as a d3d9.dll
# that would load in front of D9VK): uninstalling clears it.
#
# A title with a track pack (title_has track-pack) also gets it when
# TRACKMANIA_MAC_TRACK_PACK=on. It is off by default, so a plain CLI import never
# downloads third-party tracks; the hub passes the choice from its prompt
# (hub run TITLE import --track-pack on|off). The pack downloads with the other
# extras before the setup and unpacks after the save folders are linked, into
# the saves folder (install/game.sh apply_track_pack). A failed download or
# unpack only warns. An import of an installed game with the pack on adds just
# the pack, unless the saves folder records it already.
#
# A disk-image or archive title that pins a copy of its disc image or game
# archive (title_has source-download: source_url on such a title; Sunrise
# eXtreme, TrackMania Original) also imports with `import --download` (or its
# older spelling `--download-disc`), which the hub's install-download action
# runs. The copy downloads into the cache and is verified before the setup or
# the unpack and before the other downloads, so a failed download costs no
# clicks, and is then imported like a chosen one (import_disc_image,
# import_game_archive). It is deleted after a successful import and kept when
# the import fails, so a retry does not download it again. When the game is
# already installed and the import would not read its source (the setup is
# skipped, or the archive game is in the game folder), nothing is downloaded.

# shellcheck source=src/shell/lib/apps/icons.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/apps/icons.sh"
# shellcheck source=src/shell/lib/install/game.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/install/game.sh"

import_source() {
  local source="$1" setup

  validate_launch_options
  case "${TRACKMANIA_MAC_TRACK_PACK:-off}" in
    on|off) ;;
    *) die "Unknown TRACKMANIA_MAC_TRACK_PACK: $TRACKMANIA_MAC_TRACK_PACK (use on or off)" ;;
  esac
  test -n "${source:-}" || die "Usage: trackmania-mac import <.iso|.dmg|setup.exe|disc-folder|steam-game-folder|game-archive.zip|--download>"
  case "$TRACKMANIA_MAC_TITLE_INSTALLER" in
    online|online-retail|online-trial)
      die "$TRACKMANIA_MAC_TITLE_NAME installs from its official download (src/shell/cli/install.sh); import is for Steam copies, retail discs and zip game archives." ;;
  esac
  require_owned_managed_layout

  case "$source" in
    --download|--download-disc)
      import_downloaded_source
      return
      ;;
  esac
  if test "$TRACKMANIA_MAC_TITLE_INSTALLER" = steam-copy; then
    test -d "$source" || die "$TRACKMANIA_MAC_TITLE imports from its Steam game folder: $source"
    import_steam_folder "$source"
    return
  fi
  if test "$TRACKMANIA_MAC_TITLE_INSTALLER" = archive; then
    test -f "$source" || die "$TRACKMANIA_MAC_TITLE_NAME installs from its game archive file: $source"
    import_game_archive "$source"
    return
  fi

  if test -d "$source"; then
    # die inside the substitution ends only the subshell.
    setup="$(find_disc_setup "$source")" || exit 1
    import_setup "$setup"
    return
  fi
  test -f "$source" || die "Import source not found: $source"
  case "$source" in
    *.dmg|*.DMG|*.iso|*.ISO) import_disc_image "$source" ;;
    *.exe|*.EXE) import_setup "$source" ;;
    *) die "Unsupported import type (use the disc image, its setup .exe or a folder with the disc's files): $source" ;;
  esac
}

# find_disc_setup FOLDER — prints the one setup program (*setup*.exe, any
# case) at the top of a disc folder. Symlinks are not followed.
find_disc_setup() {
  local folder="$1" found
  local -a setups=()
  while IFS= read -r -d '' found; do
    setups+=("$found")
  done < <(find "$folder" -mindepth 1 -maxdepth 1 -type f -iname '*setup*.exe' -print0 2>/dev/null)
  case "${#setups[@]}" in
    1) printf '%s\n' "${setups[0]}" ;;
    0) die "No setup program (a Setup .exe) at the top of $folder. Choose the disc image, the disc's folder or its setup .exe." ;;
    *) die "More than one setup program in $folder; choose the one to run:$(printf '\n  %s' "${setups[@]}")" ;;
  esac
}

# import_downloaded_source — downloads the title's pinned disc image or game
# archive (or uses a verified cached copy) and imports it; see the header for
# when it is kept.
import_downloaded_source() {
  local copy what
  if ! title_has source-download; then
    case "$TRACKMANIA_MAC_TITLE_INSTALLER" in
      archive) die "$TRACKMANIA_MAC_TITLE_NAME has no game archive to download; choose its game archive (a .zip file) instead." ;;
      steam-copy) die "$TRACKMANIA_MAC_TITLE_NAME has nothing to download; choose its Steam game folder instead." ;;
      *) die "$TRACKMANIA_MAC_TITLE_NAME has no disc image to download; import your own disc image instead." ;;
    esac
  fi
  if test "$TRACKMANIA_MAC_TITLE_INSTALLER" = archive; then
    what="game archive"
    if test -f "$GAME_EXE"; then
      say "$TRACKMANIA_MAC_TITLE_NAME is already in $GAME_DIR, so the game archive is not needed."
      # An installed or unfinished game never reads the archive, and another
      # build is refused.
      import_game_archive ""
      return
    fi
  else
    what="disc image"
    if import_skips_setup; then
      say "$TRACKMANIA_MAC_TITLE_NAME is already installed at $GAME_DIR, so the disc image is not needed."
      # The setup is skipped, so import_setup never reads its source.
      import_setup ""
      return
    fi
  fi
  download_pinned_installer "$TRACKMANIA_MAC_TITLE"
  copy="$(_cache_installer_path "$TRACKMANIA_MAC_TITLE")"
  # Every failure below exits, which keeps the copy for a retry.
  if test "$what" = "game archive"; then
    import_game_archive "$copy"
  else
    import_disc_image "$copy"
  fi
  if rm -f -- "$copy"; then
    say "Removed the downloaded $what."
  else
    warn "Could not remove the downloaded $what: $copy"
  fi
}

# import_disc_image IMAGE — mounts a .iso or .dmg read-only and runs its setup
# program; the image stays mounted until the import ends.
import_disc_image() {
  local image="$1" mount cleanup setup
  have hdiutil || die "hdiutil is required to mount disk images."
  mkdir -p "$TRACKMANIA_MAC_CACHE" || die "Cannot create $TRACKMANIA_MAC_CACHE"
  mount="$(mktemp -d "${TRACKMANIA_MAC_CACHE}/import-mount.XXXXXX")" || die "Cannot stage mount point."
  rmdir "$mount" || die "Cannot stage mount point."
  printf -v cleanup 'hdiutil detach %q >/dev/null 2>&1 || true; rmdir -- %q 2>/dev/null || true' "$mount" "$mount"
  # shellcheck disable=SC2064
  trap "$cleanup" EXIT
  hdiutil attach -readonly -nobrowse -mountpoint "$mount" "$image" >/dev/null \
    || die "Cannot mount disk image: $image"
  say "Mounted $image read-only."
  setup="$(find_disc_setup "$mount")" || exit 1
  import_setup "$setup"
  hdiutil detach "$mount" >/dev/null 2>&1 || warn "Could not unmount $mount; eject it in Finder."
  trap - EXIT
  rmdir -- "$mount" 2>/dev/null || true
}

# is_inno_setup EXE — the setup program is an Inno Setup: its manifest, near
# the start of the file, names the JR.Inno.Setup assembly.
is_inno_setup() {
  LC_ALL=C grep -aqF 'JR.Inno.Setup' < <(head -c 1048576 "$1" 2>/dev/null)
}

# run_retail_inno_setup SETUP — the user clicks through a retail Inno Setup.
# Under Rosetta its helper can spin after the last page instead of exiting, so
# it runs like an interactive download install (install/game.sh): with a log,
# the expected folder suggested, and wait_inno_setup stopping it once the log
# records the end of Setup.
run_retail_inno_setup() {
  local installer_log="${TRACKMANIA_MAC_PREFIX}/drive_c/trackmania-mac-install.log"
  rm -f "$installer_log"
  TRACKMANIA_MAC_INNO_DIR="C:\\Program Files (x86)\\${TRACKMANIA_MAC_TITLE_GAME_DIR_NAME}" \
    run_interactive_installer "$1" "$TRACKMANIA_MAC_TITLE_NAME"
  wait_inno_setup "$TRACKMANIA_MAC_INSTALLER_PID" "$installer_log" "$TRACKMANIA_MAC_TITLE_NAME" \
    "${TRACKMANIA_MAC_SETUP_WIZARD_TIMEOUT:-3600}"
  # Stops anything started from the setup's last page, should it offer one.
  stop_prefix_processes
}

# run_silent_retail_setup SETUP — the known disc setup needs no answers, so it
# runs like a pinned download (install/game.sh): silently, into the expected folder.
run_silent_retail_setup() {
  local installer_log="${TRACKMANIA_MAC_PREFIX}/drive_c/trackmania-mac-install.log"
  rm -f "$installer_log"
  TRACKMANIA_MAC_INNO_DIR="C:\\Program Files (x86)\\${TRACKMANIA_MAC_TITLE_GAME_DIR_NAME}" \
    run_released_installer "$1" "$TRACKMANIA_MAC_TITLE_NAME"
  wait_inno_setup "$TRACKMANIA_MAC_INSTALLER_PID" "$installer_log" "$TRACKMANIA_MAC_TITLE_NAME"
  stop_prefix_processes
}

# run_import_setup SETUP — runs a retail Inno Setup; for a title with a setup
# patch, the modified copy silently when SETUP is the pinned one, else SETUP
# itself, clicked through. The
# subshell keeps its own EXIT trap for the copy, so the trap of a mounted disc
# image (import_disc_image) still detaches it.
run_import_setup() {
  local source="$1" name
  if ! title_has source-patch; then
    run_retail_inno_setup "$source"
    return
  fi
  name="${source##*/}"
  (
    staging="${TRACKMANIA_MAC_CACHE}/games/${TRACKMANIA_MAC_TITLE}/${name%.*}.inner"
    printf -v cleanup 'remove_inno_staging %q' "$staging"
    # shellcheck disable=SC2064
    trap "$cleanup" EXIT
    status=0
    say "Checking the setup program"
    copy="$(prepare_retail_setup "$source" "$staging")" || status=$?
    case "$status" in
      0)
        say "Running the known disc setup silently."
        run_silent_retail_setup "$copy"
        ;;
      3)
        say "This is not the disc setup the hub knows, so its last page may offer to start the game; leave that unticked."
        run_retail_inno_setup "$source"
        ;;
      *)
        warn "Running the setup unchanged; its last page may offer to start the game, so leave that unticked."
        run_retail_inno_setup "$source"
        ;;
    esac
  ) || exit "$?"
}

# fetch_track_pack — download the track pack when the user asked for it;
# succeeds only when it is there to add. A failed download only warns.
fetch_track_pack() {
  track_pack_wanted || return 1
  download_track_pack && return 0
  warn "Could not download the community tracks; the game installs without them."
  return 1
}

# finish_import PACK — the steps after the game files are in: link the save
# folders, add the track pack when PACK is true, and extract the icon.
finish_import() {
  # The import holds the prefix lock; Play links what is left.
  sync_game_save_links || warn "Some save folders in the game folder are not linked to the saves folder yet."
  if "$1"; then
    apply_track_pack || warn "Could not add the community tracks; import the game again to retry."
  fi
  ensure_title_icon || warn "Could not extract the game icon for the hub."
  say "$TRACKMANIA_MAC_TITLE game files are installed. Use the hub to install its Game and Settings apps."
}

# import_game_archive ARCHIVE — archive titles: unpack the player's game archive
# into the game folder, then set the NX_COMPAT flag and check the executable.
import_game_archive() {
  local source="$1" pack=false state=new
  # Decided before the track pack downloads, so a refusal costs no download.
  if test -f "$GAME_EXE"; then
    if verify_file "$GAME_EXE" "$TRACKMANIA_MAC_TITLE_GAME_EXE_SHA256"; then
      state=installed
    elif game_exe_finish_pending; then
      state=finish
    else
      die "Another build of $TRACKMANIA_MAC_TITLE_NAME is in $GAME_DIR. Uninstall it from the hub, then install from the archive again."
    fi
  fi
  if test "$state" = new; then
    # The file's size and the game folder are checked here too, so a wrong zip
    # costs no track pack download. The hash is checked by the unpack.
    check_game_dir_chain
    TRACKMANIA_MAC_TITLE="$TRACKMANIA_MAC_TITLE" TRACKMANIA_MAC_TITLES_DIR="$TRACKMANIA_MAC_TITLES_DIR" \
      trackmania_mac_python -m trackmania_mac.install.game_archive check "$source" "$GAME_DIR" \
      || die "Could not install $TRACKMANIA_MAC_TITLE_NAME from $source."
  fi
  if fetch_track_pack; then
    pack=true
  fi
  case "$state" in
    installed)
      say "$TRACKMANIA_MAC_TITLE_NAME $TRACKMANIA_MAC_TITLE_GAME_VERSION is already installed at $GAME_DIR."
      ;;
    finish)
      say "Finishing the $TRACKMANIA_MAC_TITLE_NAME installation at $GAME_DIR."
      finish_after_overlay
      ;;
    new)
      check_game_dir_chain
      mkdir -p "$GAME_DIR" || die "Cannot create the game folder: $GAME_DIR"
      check_game_dir_chain
      say "Checking and unpacking $source"
      TRACKMANIA_MAC_TITLE="$TRACKMANIA_MAC_TITLE" TRACKMANIA_MAC_TITLES_DIR="$TRACKMANIA_MAC_TITLES_DIR" \
        trackmania_mac_python -m trackmania_mac.install.game_archive apply "$source" "$GAME_DIR" \
        || die "Could not install $TRACKMANIA_MAC_TITLE_NAME from $source."
      finish_after_overlay
      ;;
  esac
  finish_import "$pack"
}

# import_skips_setup — an import of this title runs no setup: the game is
# installed and the steps after the setup finish it (see the header).
import_skips_setup() {
  title_is_layered && test -f "$GAME_EXE"
}

# import_setup SETUP — runs a retail setup program, then the title's layers.
import_setup() {
  local source="$1" pack=false
  if title_has updates || title_has overlay; then
    download_title_extras
  fi
  if fetch_track_pack; then
    pack=true
  fi
  if import_skips_setup; then
    if test -n "${TRACKMANIA_MAC_TITLE_GAME_EXE_SHA256:-}" \
      && verify_file "$GAME_EXE" "$TRACKMANIA_MAC_TITLE_GAME_EXE_SHA256"; then
      say "$TRACKMANIA_MAC_TITLE_NAME $TRACKMANIA_MAC_TITLE_GAME_VERSION is already installed at $GAME_DIR."
    elif game_exe_finish_pending; then
      say "Finishing the $TRACKMANIA_MAC_TITLE_NAME installation at $GAME_DIR."
      finish_after_overlay
    else
      say "$TRACKMANIA_MAC_TITLE_NAME is already installed at $GAME_DIR; applying the remaining install steps."
      stop_prefix_processes
      apply_title_layers
    fi
  else
    if is_inno_setup "$source"; then
      run_import_setup "$source"
    else
      say "Running the retail installer in the managed prefix: $source"
      say "Choose its game install location; the hub will verify the expected executable when it exits."
      run_wine "$source" || die "The retail installer failed: $source"
    fi
    test -f "$GAME_EXE" || die \
      "The installer exited without creating the expected game executable: $GAME_EXE. Check its install location and retry."
    if title_is_layered; then
      # Stops anything started from the setup's last page before the next steps run.
      stop_prefix_processes
      apply_title_layers
    fi
  fi
  finish_import "$pack"
}

# check_game_dir_chain — no component between the prefix and the game folder
# may be a symlink, so the copy cannot be redirected outside the prefix.
check_game_dir_chain() {
  local drive_c="${TRACKMANIA_MAC_PREFIX}/drive_c" path part
  local -a parts
  test ! -L "$TRACKMANIA_MAC_PREFIX" || die "Refusing a symlink at the prefix: $TRACKMANIA_MAC_PREFIX"
  test ! -L "$drive_c" || die "Refusing a symlink at the managed destination: $drive_c"
  case "$GAME_DIR" in
    "${drive_c}/"*) ;;
    *) die "The game folder is outside the prefix: $GAME_DIR" ;;
  esac
  IFS=/ read -r -a parts <<<"${GAME_DIR#"${drive_c}"/}"
  path="$drive_c"
  for part in "${parts[@]}"; do
    path="${path}/${part}"
    test ! -L "$path" || die "Refusing a symlink at the managed game destination: $path"
  done
}

# import_steam_folder FOLDER — steam-copy titles.
import_steam_folder() {
  local source="$1" symlink_files staging cleanup

  test -n "$(find "$source" -mindepth 1 -maxdepth 1 -print -quit)" \
    || die "The game folder is empty: $source"
  # The copying walk is literal: no symlink ever leaves the chosen folder.
  symlink_files="$(find "$source" -type l 2>/dev/null | head -n 10)"
  if test -n "$symlink_files"; then
    die "Refusing a source that contains symlinks:"$'\n'"$symlink_files"
  fi

  check_game_dir_chain
  if test -e "$GAME_DIR" && test -n "$(find "$GAME_DIR" -mindepth 1 -maxdepth 1 -print -quit)"; then
    die "The managed game destination is not empty: $GAME_DIR. Move it aside before importing."
  fi
  mkdir -p "$(dirname "$GAME_DIR")"
  check_game_dir_chain
  # Copy into a staging directory inside the prefix, re-scan the copy, and only
  # then move it into place, so a source that changes mid-copy never reaches
  # the managed game destination with a symlink in it.
  sweep_stale "$TRACKMANIA_MAC_PREFIX" '.import-staging.*'
  staging="$(mktemp -d "${TRACKMANIA_MAC_PREFIX}/.import-staging.XXXXXX")" || die "Cannot stage the import."
  printf -v cleanup 'rm -rf -- %q' "$staging"
  # shellcheck disable=SC2064
  trap "$cleanup" EXIT
  say "Copying $TRACKMANIA_MAC_TITLE game files into the prefix"
  say "  from: $source"
  say "  into: $GAME_DIR"
  ditto "$source" "$staging" || die "Cannot copy the game files."
  symlink_files="$(find "$staging" -type l 2>/dev/null | head -n 10)"
  if test -n "$symlink_files"; then
    die "Refusing a copy that contains symlinks:"$'\n'"$symlink_files"
  fi
  test -f "${staging}/${GAME_EXE#"${GAME_DIR}"/}" \
    || die "Copied, but the game executable is missing at $GAME_EXE."
  chmod 755 "$staging"
  check_game_dir_chain
  if test -d "$GAME_DIR"; then
    rmdir "$GAME_DIR" || die "The managed game destination is not empty: $GAME_DIR."
  fi
  mv "$staging" "$GAME_DIR" || die "Cannot move the game files into place."
  trap - EXIT
  ensure_title_icon || warn "Could not extract the game icon for the hub."
  say "Copied. Finish the Windows-side prerequisites with:"
  say "  TRACKMANIA_MAC_TITLE=$TRACKMANIA_MAC_TITLE src/shell/cli/trackmania-mac directx"
  say "  TRACKMANIA_MAC_TITLE=$TRACKMANIA_MAC_TITLE src/shell/cli/trackmania-mac d9vk"
  say "Then verify with TRACKMANIA_MAC_TITLE=$TRACKMANIA_MAC_TITLE src/shell/cli/trackmania-mac doctor."
}
