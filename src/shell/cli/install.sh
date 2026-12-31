#!/bin/bash

set -euo pipefail

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${SCRIPT_DIR}/../lib/common.sh"

install_rosetta() {
  if rosetta_is_ready; then
    say "Rosetta 2 is ready"
    return
  fi

  say "Installing Rosetta 2"
  /usr/sbin/softwareupdate --install-rosetta --agree-to-license
  rosetta_is_ready || die "Rosetta installation did not complete."
}

# shellcheck source=src/shell/lib/install/runtime.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/install/runtime.sh"
# shellcheck source=src/shell/lib/install/prefix.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/install/prefix.sh"
# shellcheck source=src/shell/lib/install/directx.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/install/directx.sh"
# shellcheck source=src/shell/lib/install/game.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/install/game.sh"
# shellcheck source=src/shell/lib/install/patch.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/install/patch.sh"
# shellcheck source=src/shell/lib/install/openal.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/install/openal.sh"
# shellcheck source=src/shell/lib/apps/icons.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/apps/icons.sh"
# shellcheck source=src/shell/lib/install/connect.sh
. "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/lib/install/connect.sh"

usage() {
  say 'Usage: install.sh [--runtime=auto|download|build] [--openplanet=on|off] [directx|setup]'
}

# Titles that join an existing copy are set up with setup and import; install
# only downloads. Refuse before any runtime or prefix work.
reject_import_only_title() {
  case "$TRACKMANIA_MAC_TITLE_INSTALLER" in
    online|online-retail|online-trial|ubisoft-connect) ;;
    *)
      die "Title $TRACKMANIA_MAC_TITLE joins an existing copy:
run the shared platform setup, then use the hub's import action.
  make setup
  TRACKMANIA_MAC_TITLE=$TRACKMANIA_MAC_TITLE src/shell/cli/trackmania-mac import /path/to/existing-game-files"
      ;;
  esac
}

main() {
  local runtime_flag=0 openplanet_flag=0
  # The flag wins over TRACKMANIA_MAC_RUNTIME_SOURCE. It reaches the guarded re-exec through the environment.
  while test "$#" -gt 0; do
    case "$1" in
      --runtime=*|--runtime)
        test "$runtime_flag" = 0 || die "Give --runtime only once."
        runtime_flag=1
        if test "$1" = --runtime; then
          test "$#" -ge 2 || die "--runtime needs auto, download or build."
          TRACKMANIA_MAC_RUNTIME_SOURCE="$2"
          shift
        else
          TRACKMANIA_MAC_RUNTIME_SOURCE="${1#--runtime=}"
        fi
        shift
        ;;
      --openplanet=*|--openplanet)
        test "$openplanet_flag" = 0 || die "Give --openplanet only once."
        openplanet_flag=1
        if test "$1" = --openplanet; then
          test "$#" -ge 2 || die "--openplanet needs on or off."
          TRACKMANIA_MAC_OPENPLANET="$2"
          shift
        else
          TRACKMANIA_MAC_OPENPLANET="${1#--openplanet=}"
        fi
        shift
        ;;
      *) break ;;
    esac
  done
  export TRACKMANIA_MAC_RUNTIME_SOURCE="${TRACKMANIA_MAC_RUNTIME_SOURCE-auto}"
  validate_runtime_source
  # Omitted: install keeps the recorded choice (on for a first install).
  if test -n "${TRACKMANIA_MAC_OPENPLANET:-}"; then
    title_has openplanet || die "$TRACKMANIA_MAC_TITLE_NAME does not offer Openplanet."
    case "$TRACKMANIA_MAC_OPENPLANET" in
      on|off) export TRACKMANIA_MAC_OPENPLANET ;;
      *) die "--openplanet needs on or off." ;;
    esac
  fi
  case "${1:-}" in
    ''|directx|setup) test "$#" -le 1 || { usage >&2; die "Too many arguments."; } ;;
    -h|--help) usage; return ;;
    *) die "Unknown installation command: $1" ;;
  esac
  if test "${1:-}" != setup && test "${1:-}" != directx; then reject_import_only_title; fi
  if title_has ubisoft-connect && test -n "${1:-}"; then
    die "$TRACKMANIA_MAC_TITLE_NAME is installed with install alone; it brings its own DirectX."
  fi
  validate_launch_options
  migrate_legacy_install
  validate_managed_layout || die "Unsafe installation layout."
  trackmania_mac_python -m trackmania_mac.guard.managed_paths new-prefix "$TRACKMANIA_MAC_PREFIX" \
    || die "Choose an empty prefix or a managed TrackMania Mac installation."
  if title_has ubisoft-connect && test "${TRACKMANIA_MAC_OPERATION_FD+x}" != x; then
    refuse_while_connect_runs
  fi
  guard_prefix_operation "${SCRIPT_DIR}/install.sh" "$@"
  require_macos
  install_rosetta
  install_wine_runtime
  export TRACKMANIA_MAC_D9VK_DLL="${TRACKMANIA_MAC_RUNTIME}/lib/d9vk/d3d9.dll"
  export TRACKMANIA_MAC_SIDECAR="${TRACKMANIA_MAC_RUNTIME}/bin/x87sidecar"
  initialize_prefix

  if title_has ubisoft-connect; then
    install_ubisoft_connect
    apply_openplanet_choice
    ensure_title_icon || warn "Could not extract the game icon for the hub."
    "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" app
    "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor
    say "Open Ubisoft Connect from the hub, sign in and install Trackmania. Play then starts it."
    return
  fi

  if test "${1:-}" = "directx"; then
    install_directx_runtime
    return
  fi

  if test "${1:-}" != "setup"; then
    install_game
    # A finished install stays installed; Play links what is left.
    sync_game_save_links || warn "Some save folders in the game folder are not linked to the saves folder yet."
    ensure_title_icon || warn "Could not extract the game icon for the hub."
    install_directx_runtime
    if title_has competition-patch; then
      install_competition_patch
    fi
    if title_has openal; then
      install_openal
    fi
  else
    install_directx_runtime
  fi

  "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" d9vk
  wait_prefix_idle
  if test "${1:-}" = "setup"; then
    # The prefix now holds this runtime's D9VK, so apps installed by an earlier
    # release, which still use that release's runtime, could no longer start
    # the game. Install them again from this release.
    if managed_launcher_present; then
      say "Updating the Game app to runtime $RUNTIME_VERSION."
      "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" app
    fi
    say "Platform setup complete (runtime, prefix, DirectX, D9VK)."
    if title_has source-download; then
      say "Download and install the game (trackmania-mac import --download), then run src/shell/cli/trackmania-mac doctor to verify."
      return
    fi
    case "$TRACKMANIA_MAC_TITLE_INSTALLER" in
      steam-copy) say "Provide the Steam game folder, then run src/shell/cli/trackmania-mac doctor to verify." ;;
      archive) say "Provide the game archive, then run src/shell/cli/trackmania-mac doctor to verify." ;;
      *) say "Provide the retail game image, then run src/shell/cli/trackmania-mac doctor to verify." ;;
    esac
    return
  fi

  "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" app
  "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor
  say "Run src/shell/cli/trackmania-mac play to start the game."
}

if test "${BASH_SOURCE[0]}" = "$0"; then
  main "$@"
fi
