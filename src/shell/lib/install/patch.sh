#!/bin/bash
# Competition Patch and CoreMod via TMLoader. Sourced by install.sh after common.sh.

configure_competition_patch() {
  test -n "$TRACKMANIA_MAC_TITLE_GAME_DIR_NAME" || die "The title registry has no game_dir_name."
  mkdir -p "$(dirname "$TMLOADER_SETTINGS")" "$(dirname "$TMLOADER_PROFILE_FILE")"
  printf 'install: "C:/Program Files (x86)/%s"\n' "$TRACKMANIA_MAC_TITLE_GAME_DIR_NAME" >"$TMLOADER_SETTINGS"
  printf '%s\n' \
    'program:' \
    "  id: ${TMLOADER_PROGRAM_ID}" \
    "  version: ${TMFOREVER_VERSION}" \
    'mods:' \
    '  - id: Competition Patch' \
    '  - id: CoreMod' >"$TMLOADER_PROFILE_FILE"
}

# Put NEW in place of TMLOADER_DIR.
swap_tmloader_dir() {
  # Without the registry's ModLoader layout TMLOADER_DIR would be the prefix itself.
  test -n "$TMLOADER_PREFIX_DIR" || die "The ModLoader layout is not loaded."
  mkdir -p "$(dirname "$TMLOADER_DIR")" || die "Cannot create $(dirname "$TMLOADER_DIR")"
  swap_dir "$1" "$TMLOADER_DIR" .tmloader-old "Cannot install ModLoader into $TMLOADER_DIR"
}

# The TMLoader bundle supplies only the ModLoader app; each product
# (TMLOADER_PRODUCTS) comes from its own pinned zip, and modloader.py writes the
# description.yaml files TMLoader would have written after downloading it.
install_competition_patch() (
  local extract_dir cleanup product url sha archive dir_rel
  local -a archives=()

  if competition_patch_is_current; then
    configure_competition_patch
    say "Competition Patch $TMCOMP_VERSION is already installed"
    return
  fi

  test -n "$TMLOADER_PRODUCTS" || die "The ModLoader layout is not loaded."
  is_safe_managed_path "$TMLOADER_DIR" || die "Unsafe ModLoader path: $TMLOADER_DIR"
  download_verified "$TMLOADER_URL" "$TMLOADER_ARCHIVE" "$TMLOADER_SHA256"
  for product in $TMLOADER_PRODUCTS; do
    url="${product}_URL" sha="${product}_SHA256" archive="${product}_ARCHIVE_NAME"
    archive="${TRACKMANIA_MAC_CACHE}/${!archive}"
    download_verified "${!url}" "$archive" "${!sha}"
    archives+=("$archive")
  done

  sweep_stale "$TRACKMANIA_MAC_CACHE" '*-extract.*'
  extract_dir="$(mktemp -d "${TRACKMANIA_MAC_CACHE}/tmloader-extract.XXXXXX")"
  printf -v cleanup 'rm -rf -- %q' "$extract_dir"
  # shellcheck disable=SC2064
  trap "$cleanup" EXIT
  unzip -q "$TMLOADER_ARCHIVE" -x "database/${TMLOADER_PROGRAM_ID}/products/*" -d "$extract_dir"
  test ! -e "${extract_dir}/database/${TMLOADER_PROGRAM_ID}/products" \
    || die "The ModLoader bundle still carries its own mod database."
  set -- "${archives[@]}"
  for product in $TMLOADER_PRODUCTS; do
    dir_rel="${product}_DIR_REL"
    mkdir -p "${extract_dir}/${!dir_rel}"
    unzip -q "$1" -d "${extract_dir}/${!dir_rel}"
    shift
  done
  trackmania_mac_python -m trackmania_mac.install.modloader describe "$extract_dir" \
    || die "Cannot describe the ModLoader products."

  verify_file "${extract_dir}/${TMLOADER_EXE_REL}" "$TMLOADER_EXE_SHA256" \
    || die "ModLoader executable verification failed."
  verify_file "${extract_dir}/${TMCOMP_DLL_REL}" "$TMCOMP_DLL_SHA256" \
    || die "Competition Patch verification failed."
  verify_file "${extract_dir}/${TMLOADER_GAME_EXE_REL}" "$TMFOREVER_EXE_SHA256" \
    || die "ModLoader compatibility runtime verification failed."
  verify_file "${extract_dir}/${TMLOADER_COREMOD_DLL_REL}" "$COREMOD_DLL_SHA256" \
    || die "CoreMod verification failed."

  swap_tmloader_dir "$extract_dir"

  configure_competition_patch

  say "Installed Competition Patch $TMCOMP_VERSION and CoreMod $COREMOD_VERSION with ModLoader bundle $TMLOADER_BUNDLE_VERSION"
)
