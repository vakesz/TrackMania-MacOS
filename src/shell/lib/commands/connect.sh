#!/bin/bash
# Play, the second app, Openplanet and the doctor for Ubisoft Connect titles.
# Sourced by trackmania-mac after common.sh and lib/install/connect.sh.
#
# Play does not wait for Connect. It prepares the prefix, then hands the prefix
# lock to a session keeper (`trackmania-mac connect-session`) in its own session,
# which starts Connect, waits until the prefix is idle (`wineserver -w`, so also
# after Stop Game) and only then lets the lock go. Play returns at once, so the
# app wrapper quits and the next Play forwards to the running Connect.

readonly CONNECT_SESSION_RECORD="${TRACKMANIA_MAC_ROOT:-}/.trackmania-mac-connect-session"
# How long a second Play waits for a just-started session to start Wine.
readonly CONNECT_FORWARD_WAIT_TICKS=150

connect_log() {
  printf '%s/%s\n' "$TRACKMANIA_MAC_LOG_DIR" "$(title_log_name "$TRACKMANIA_MAC_TITLE" connect)"
}

# connect_launch_url MODE — Connect's argument that starts the game, for launch.
connect_launch_url() {
  test "$1" = launch || return 0
  printf 'uplay://launch/%s/0\n' "$TRACKMANIA_MAC_TITLE_UBISOFT_GAME_ID"
}

# connect_env — the environment of every Wine start in a Connect session.
connect_env() {
  local dxvk_conf="${DXVK_CONFIG_FILE:-$DXVK_CONF}"
  printf '%s\n' \
    "WINEPREFIX=${TRACKMANIA_MAC_PREFIX}" \
    "WINEDEBUG=${WINEDEBUG:-fixme-all}" \
    "WINEDLLOVERRIDES=${CONNECT_DLL_OVERRIDES}" \
    "DXVK_CONFIG_FILE=Z:${dxvk_conf//\//\\}" \
    "DXVK_STATE_CACHE_PATH=Z:${TRACKMANIA_MAC_PREFIX//\//\\}" \
    "DXVK_LOG_LEVEL=warn" \
    "DXVK_LOG_PATH=none"
  # connect_session rebuilds the Dock-name folder; a forwarding start only
  # uses the folder that is there.
  if test -d "$(dock_bundles_dir)"; then
    printf '%s\n' "WINE_APP_BUNDLES=$(dock_bundles_dir)"
  fi
}

# connect_forward_if_running MODE — hand MODE to a Connect session that is
# already running and exit 0; return when there is none. Never takes the lock.
connect_forward_if_running() {
  local mode="$1" ticks=0 wine_bin url status=0 environment=()
  title_has ubisoft-connect || return 0
  test -f "$CONNECT_EXE" || return 0
  trackmania_mac_python -m trackmania_mac.guard.operation_guard busy "$TRACKMANIA_MAC_PREFIX" || status=$?
  test "$status" -eq 0 || return 0
  connect_python session-alive "$TRACKMANIA_MAC_ROOT" || return 0
  # A session that has just started may not have started Wine yet.
  until trackmania_mac_python -m trackmania_mac.guard.operation_guard wine-active "$TRACKMANIA_MAC_PREFIX"; do
    ticks=$((ticks + 1))
    test "$ticks" -le "$CONNECT_FORWARD_WAIT_TICKS" || return 0
    connect_python session-alive "$TRACKMANIA_MAC_ROOT" || return 0
    sleep 0.1
  done
  wine_bin="$(wine_binary)" || return 0
  if test "$mode" = launch && openplanet_enabled; then
    openplanet_play_running
    # Connect may have been closed during the install; then this is a normal Play.
    connect_python session-alive "$TRACKMANIA_MAC_ROOT" || return 0
  fi
  url="$(connect_launch_url "$mode")"
  while IFS= read -r line; do environment+=("$line"); done < <(connect_env)
  say "Ubisoft Connect is running; handing it ${url:-the window request}."
  without_operation_lock env "${environment[@]}" "$wine_bin" "$CONNECT_EXE_WIN" ${url:+"$url"} \
    >>"$(connect_log)" 2>&1 </dev/null || warn "Ubisoft Connect did not take the request."
  exit 0
}

# play_connect MODE — prepare the prefix and start a Connect session (launch:
# Connect then starts the game; open: only Connect). Runs holding the lock.
play_connect() {
  local mode="$1" log
  require_owned_prefix || die "A managed Wine prefix is required."
  test -f "$CONNECT_EXE" || die "Ubisoft Connect is not installed. Choose Install or Repair in the hub."
  wine_binary >/dev/null || die "Wine is not installed. Choose Install or Repair in the hub."
  prepare_connect
  if test "$mode" = launch && openplanet_enabled; then
    openplanet_update || warn "Starting the game without the Openplanet update."
  fi
  ensure_title_icon || true
  log="$(connect_log)"
  mkdir -p "$TRACKMANIA_MAC_LOG_DIR"
  trackmania_mac_python -m trackmania_mac.guard.operation_guard keep "$TRACKMANIA_MAC_PREFIX" \
    "$CONNECT_SESSION_RECORD" "$log" \
    /bin/bash "${TRACKMANIA_MAC_PROJECT_DIR}/src/shell/cli/trackmania-mac" connect-session "$mode" \
    || die "Could not start the Ubisoft Connect session."
  say "Started Ubisoft Connect; its output goes to $log."
}

# connect_session MODE — the session keeper: the only process holding the lock
# (and the Connect log's lock, so `clean logs` keeps the log, and the session
# record's lock, which tells a second Play the session is alive) while Connect
# runs. Every Wine process it starts has all three closed (without_operation_lock).
connect_session() {
  local mode="$1" wine_bin idle url environment=() line
  case "$mode" in launch|open) ;; *) die "Unknown Connect session mode: $mode" ;; esac
  # shellcheck disable=SC2064
  trap "connect_session_done $$" EXIT
  trap 'exit 1' HUP INT TERM
  wine_bin="$(wine_binary)" || die "Wine is not installed."
  prepare_dock_bundles "$wine_bin"
  while IFS= read -r line; do environment+=("$line"); done < <(connect_env)
  say "$(date -u +%Y-%m-%dT%H:%M:%SZ) Ubisoft Connect session (${mode}) pid $$"
  idle="$(dirname "$(dirname "$wine_bin")")/libexec/trackmania-mac-connect-idle.exe"
  if test -f "$idle"; then
    without_operation_lock env "${environment[@]}" "$wine_bin" "$idle" >/dev/null 2>&1 &
  else
    warn "This runtime has no Connect idle helper; Connect keeps drawing behind the game."
  fi
  url="$(connect_launch_url "$mode")"
  without_operation_lock env "${environment[@]}" "$wine_bin" "$CONNECT_EXE_WIN" ${url:+"$url"} \
    || warn "Ubisoft Connect exited with status $?."
  # Connect restarts itself after an update and starts the game itself; the
  # session ends only when nothing of the prefix runs any more.
  connect_wineserver -w
  say "$(date -u +%Y-%m-%dT%H:%M:%SZ) Ubisoft Connect session ended"
}

# connect_session_done PID — remove the session record if it is still ours.
connect_session_done() {
  test "$(cat "$CONNECT_SESSION_RECORD" 2>/dev/null)" = "$1" || return 0
  rm -f -- "$CONNECT_SESSION_RECORD"
}

# openplanet_update [--force] — install Openplanet's latest build when the plan
# (install/unpinned.py openplanet-plan) says so. Returns nonzero with a warning
# on any failure; callers decide whether that stops them.
openplanet_update() {
  local force="${1:-}" dir plan action version installer status=0
  dir="$(title_game_dir)" || { warn "Openplanet: the game is outside the Wine prefix."; return 1; }
  plan="$(trackmania_mac_python -m trackmania_mac.install.unpinned openplanet-plan \
    "$TRACKMANIA_MAC_PREFIX" "$dir" "$TRACKMANIA_MAC_TITLE_GAME_EXE" ${force:+"$force"})" \
    || { warn "Could not check for Openplanet updates."; return 1; }
  action="${plan%% *}"
  version="${plan#* }"
  case "$action" in
    current) say "Openplanet $version is current"; return 0 ;;
    skip) warn "Openplanet was not updated: ${version}."; return 1 ;;
    install) ;;
    *) warn "Could not check for Openplanet updates."; return 1 ;;
  esac
  installer="$(_cache_download_path "$TRACKMANIA_MAC_TITLE" OpenplanetNext.exe)"
  say "Downloading Openplanet $version"
  fetch_unpinned openplanet "$installer" "$version" || status=$?
  if test "$status" -ne 0; then
    warn "Openplanet $version could not be downloaded."
    return 1
  fi
  if test "${connect_shared:-0}" = 1; then openplanet_shared_still_safe || return 1; fi
  say "Installing Openplanet $version"
  connect_wine_line "$OPENPLANET_SECONDS" "$installer" "/S /D=$(windows_path "$dir")" || status=$?
  if test "$status" -ne 0 || ! test -f "${dir}/Openplanet.dll"; then
    warn "Openplanet's installer did not finish (status $status)."
    return 1
  fi
  connect_python record-openplanet "$TRACKMANIA_MAC_PREFIX" "$dir" "$version" "$TRACKMANIA_MAC_TITLE_GAME_EXE" \
    || warn "Could not record the Openplanet version; it is checked again at the next Play."
  rm -f -- "$installer"
  say "Openplanet $version is installed. In the game, press F3 (fn-F3 on most Mac keyboards) to open it."
}

# openplanet_update_shared [--force] — openplanet_update beside a running Connect
# session, which keeps the prefix lock. A pid lock keeps a second one out: status
# 75 then, else openplanet_update's.
# --force arrives through openplanet_command.
# shellcheck disable=SC2120
openplanet_update_shared() {
  # Read by connect_wine_bounded: leave Connect alone.
  # shellcheck disable=SC2034
  local connect_shared=1 lock status=0
  lock="${TMPDIR:-/tmp}/trackmania-mac-openplanet-$(id -u).lock"
  /usr/bin/shlock -f "$lock" -p $$ || return 75
  openplanet_update "$@" || status=1
  rm -f -- "$lock"
  return "$status"
}

# openplanet_shared_still_safe — after the download, which can take minutes: is
# Connect still there, and the game still closed? While Connect's Wine runs, its
# session keeps the prefix lock until the installer has ended too. Without it
# nothing keeps an uninstall away, so the caller starts over under the lock.
openplanet_shared_still_safe() {
  if ! connect_python session-alive "$TRACKMANIA_MAC_ROOT"; then
    warn "Ubisoft Connect was closed during the download."
    return 1
  fi
  if connect_game_running; then
    warn "Openplanet was not installed: $TRACKMANIA_MAC_TITLE_NAME was started during the download."
    return 1
  fi
}

connect_game_running() {
  connect_python game-running "$TRACKMANIA_MAC_TITLE_GAME_EXE"
}

# openplanet_play_running — for a Play that finds Connect running, as it is after
# the player downloaded the game there. Skipped while the game runs, which has
# Openplanet's files open. When Play or Reinstall Openplanet is already installing
# it, this one ends here, because its files are being replaced.
openplanet_play_running() {
  local status=0
  if connect_game_running; then return 0; fi
  # shellcheck disable=SC2119
  openplanet_update_shared || status=$?
  case "$status" in
    0) ;;
    75) warn "Openplanet is already being installed. Try Play again when it is done."; exit 75 ;;
    *) warn "Starting the game without the Openplanet update." ;;
  esac
}

# openplanet_command [UPDATE] — the hub's Reinstall Openplanet: install the latest
# build now, with UPDATE (openplanet_update, or its shared form). Returns 1 only
# when the shared form lost its Connect session.
openplanet_command() {
  local update="${1:-openplanet_update}" status=0
  title_has openplanet || die "$TRACKMANIA_MAC_TITLE_NAME does not use Openplanet."
  openplanet_enabled || die "Openplanet is off. Choose Install or Repair and tick Openplanet to turn it on."
  require_owned_prefix || die "A managed Wine prefix is required."
  test -f "$(connect_game_exe)" || die "Install $TRACKMANIA_MAC_TITLE_NAME in Ubisoft Connect first."
  "$update" --force || status=$?
  if test "$status" -eq 75; then
    warn "Openplanet is already being installed."
    exit 75
  fi
  test "$status" -ne 0 || return 0
  if test "$update" = openplanet_update_shared && ! connect_python session-alive "$TRACKMANIA_MAC_ROOT"; then
    return 1
  fi
  die "Openplanet could not be installed."
}

# openplanet_if_connect_running — Reinstall Openplanet beside a running Connect
# session, then exit; return when there is none (any more).
openplanet_if_connect_running() {
  title_has openplanet || return 0
  connect_python session-alive "$TRACKMANIA_MAC_ROOT" || return 0
  if connect_game_running; then die "Quit $TRACKMANIA_MAC_TITLE_NAME first, then reinstall Openplanet."; fi
  openplanet_command openplanet_update_shared || return 0
  exit 0
}

check_download_command() {
  local line status=0
  line="$(connect_python check-download)" || status=$?
  say "Download server: $line"
  return "$status"
}

# refuse_for_connect COMMAND — the commands that do not apply to this kind.
refuse_for_connect() {
  local name="$TRACKMANIA_MAC_TITLE_NAME"
  case "$1" in
    update) die "Ubisoft Connect keeps $name up to date." ;;
    directx|d9vk) die "$name brings its own DirectX; nothing to install here." ;;
    play-vanilla) die "$name starts through Ubisoft Connect; use play." ;;
    import) die "Ubisoft Connect downloads $name; there is nothing to import." ;;
    defaults) die "$name has no launch defaults here; change them in the game." ;;
    rename-apps) die "Renaming the $name app is not supported yet." ;;
    setup) die "$name is set up with install." ;;
  esac
}

# doctor_connect — doctor for a Connect title. Needs the lock (or a session
# that owns it, which skips the prefix checks).
doctor_connect() {
  local failures=0 wine_bin game_exe dir state note line
  report_rosetta || failures=$((failures + 1))
  if wine_bin="$(wine_binary)" && trackmania_mac_python -m trackmania_mac.install.runtime_manifest verify \
      "$(dirname "$(dirname "$wine_bin")")" "$RUNTIME_VERSION"; then
    say "Wine runtime: $RUNTIME_VERSION (with DXVK and the Connect idle helper)"
  else
    warn "Wine runtime is missing, incomplete, modified, or a different version; choose Install or Repair."
    failures=$((failures + 1))
  fi
  if require_owned_prefix >/dev/null 2>&1 && test -f "${TRACKMANIA_MAC_PREFIX}/system.reg"; then
    say "Prefix: $TRACKMANIA_MAC_PREFIX"
  else
    warn "The Wine prefix is missing; choose Install or Repair."
    failures=$((failures + 1))
  fi
  if test -f "$CONNECT_EXE"; then
    say "Ubisoft Connect: installed"
  else
    warn "Ubisoft Connect is not installed; choose Install or Repair."
    failures=$((failures + 1))
  fi
  if test "${TRACKMANIA_MAC_DOCTOR_SESSION_ACTIVE:-}" != 1 && test -f "${TRACKMANIA_MAC_PREFIX}/system.reg"; then
    if connect_dxvk_current; then
      say "DXVK in the prefix: current"
    else
      say "DXVK in the prefix: refreshed at the next Play"
    fi
    if connect_reg_present 'Software\Wine\Direct3D' renderer \
      && connect_reg_present "Software\\Wine\\AppDefaults\\${CONNECT_WEB_CORE_EXE}\\DllOverrides" d3d11 \
      && connect_reg_present "Software\\Wine\\AppDefaults\\${CONNECT_WEB_CORE_EXE}\\DllOverrides" dxgi \
      && connect_reg_present "Software\\Wine\\AppDefaults\\${TRACKMANIA_MAC_TITLE_GAME_EXE}\\DllOverrides" d3d11 \
      && connect_reg_present "Software\\Wine\\AppDefaults\\${TRACKMANIA_MAC_TITLE_GAME_EXE}\\DllOverrides" dxgi; then
      say "Wine settings for Connect and the game: set"
    else
      say "Wine settings for Connect and the game: set at the next Play"
    fi
    note="$(connect_python profile-note "$TRACKMANIA_MAC_PREFIX" 2>/dev/null || true)"
    test -z "$note" || warn "${note#warning: }"
  fi
  if dir="$(title_game_dir 2>&1)"; then
    game_exe="${dir}/${TRACKMANIA_MAC_TITLE_GAME_EXE}"
    if test -f "$game_exe"; then
      say "Game: $game_exe"
    else
      # Not a failure: Play opens Connect, which downloads it.
      say "Game: not downloaded yet; open Ubisoft Connect, sign in and install $TRACKMANIA_MAC_TITLE_NAME there"
    fi
  else
    warn "${dir#error: }"
    failures=$((failures + 1))
  fi
  if title_has openplanet; then
    if ! openplanet_enabled; then
      say "Openplanet: off"
    elif test -n "${game_exe:-}" && test -f "$game_exe"; then
      state="$(connect_python openplanet-state "$TRACKMANIA_MAC_PREFIX" "$dir" "$TRACKMANIA_MAC_TITLE_GAME_EXE" 2>/dev/null || true)"
      case "$state" in
        current\ *) say "Openplanet: ${state#current }" ;;
        stale\ *) say "Openplanet: ${state#stale } (updated at the next Play, after a game update)" ;;
        *) say "Openplanet: installs at the next Play" ;;
      esac
    else
      say "Openplanet: installs at the first Play after the game is downloaded"
    fi
  fi
  line="$(connect_python check-download 2>/dev/null || true)"
  say "Download server: ${line:-UNKNOWN: no answer from the check}"
  if test "$failures" -ne 0; then
    die "$failures check(s) failed"
  fi
  say "Result: ready to play"
}
