#!/bin/bash
# shellcheck disable=SC2034
# Ubisoft Connect titles: Connect in the prefix, its Wine settings, and Openplanet.
# Sourced after common.sh by install.sh and trackmania-mac. Connect, not this
# project, downloads and updates the game; src/python/trackmania_mac/install/connect.py
# finds where it put it.

readonly CONNECT_DIR="${TRACKMANIA_MAC_PREFIX:-}/drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher"
readonly CONNECT_EXE="${CONNECT_DIR}/UbisoftConnect.exe"
readonly CONNECT_EXE_WIN='C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\UbisoftConnect.exe'
readonly CONNECT_WEB_CORE_EXE=UplayWebCore.exe
# Mono and Gecko stay off for every Wine start of a Connect title, as for wineboot.
readonly CONNECT_DLL_OVERRIDES='mscoree,mshtml=d'
# Openplanet's own uninstaller in the game folder (NSIS; /S is silent and
# _?=DIR runs it in place, so it is waited for).
readonly OPENPLANET_UNINSTALLER=OpenplanetUninstall.exe
readonly OPENPLANET_SECONDS=120
# install/unpinned.py's fetch exits with this when the file's signature failed.
readonly UNPINNED_SIGNATURE_FAILED=3

connect_python() {
  trackmania_mac_python -m trackmania_mac.install.connect "$@"
}

# refuse_while_connect_runs — say what to do instead of the lock's "Another
# operation is using prefix", with the same status (EX_TEMPFAIL).
refuse_while_connect_runs() {
  connect_python session-alive "$TRACKMANIA_MAC_ROOT" || return 0
  warn "Ubisoft Connect is still running. Quit it from its menu bar icon or choose Stop Game, then try again."
  exit 75
}

# connect_game_exe — Trackmania.exe where Connect installed it (or will).
connect_game_exe() {
  local dir
  dir="$(title_game_dir)" || return 1
  printf '%s/%s\n' "$dir" "$TRACKMANIA_MAC_TITLE_GAME_EXE"
}

# windows_path PATH — PATH under the prefix's drive_c as a C:\ path.
windows_path() {
  local relative="${1#"${TRACKMANIA_MAC_PREFIX}/drive_c/"}"
  test "$relative" != "$1" || die "Not inside the Wine prefix: $1"
  printf 'C:\\%s\n' "${relative//\//\\}"
}

# connect_wine ARGS... — Wine for a Connect title, with the lock closed.
connect_wine() {
  WINEDLLOVERRIDES="$CONNECT_DLL_OVERRIDES" run_wine "$@"
}

connect_wineserver() {
  local wine_bin server
  wine_bin="$(wine_binary)" || return 0
  server="$(wineserver_binary "$wine_bin")" || return 0
  without_operation_lock env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" "$server" "$@"
}

# connect_wine_bounded SECONDS ARGS... — Wine for a one-off installer that must
# finish in time; afterwards the prefix is idle again. When time runs out every
# Wine process of the prefix is stopped (only called before Connect starts, under
# the lock, so nothing else runs there) and the status is 124. With
# connect_shared=1 (a running Connect session shares the prefix) only the
# installer's own Wine process is stopped, and nothing waits for an idle prefix.
connect_wine_bounded() {
  local seconds="$1" pid ticks=0 status=0 victim
  shift
  connect_wine "$@" &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    if test "$ticks" -ge $((seconds * 10)); then
      if test "${connect_shared:-0}" = 1; then
        # connect_wine runs Wine in subshells; stop the whole chain.
        for victim in $(_installer_descendants "$pid") "$pid"; do
          kill -KILL "$victim" 2>/dev/null || true
        done
        wait "$pid" 2>/dev/null || true
        return 124
      fi
      connect_wineserver -k || true
      wait "$pid" 2>/dev/null || true
      connect_wineserver -w
      return 124
    fi
    sleep 0.1
    ticks=$((ticks + 1))
  done
  wait "$pid" || status=$?
  test "${connect_shared:-0}" = 1 || connect_wineserver -w
  return "$status"
}

# connect_wine_line SECONDS EXE ARGS — connect_wine_bounded for EXE with ARGS as
# its exact command line. Wine quotes an argument that holds a space, and NSIS
# reads /D= and _?= only unquoted and last, so the line goes through a batch
# file, which cmd passes on as written. EXE is a Unix path.
connect_wine_line() {
  local seconds="$1" exe="$2" args="$3" bat status=0 char
  if test "${exe#"${TRACKMANIA_MAC_PREFIX}/drive_c/"}" != "$exe"; then
    exe="$(windows_path "$exe")"
  else
    exe="Z:${exe//\//\\}"
  fi
  # cmd's own characters stay literal: ^ first, then the rest; % doubles. EXE is
  # written in quotes, where cmd keeps a ^ as it is, so it gets only the %.
  for char in '^' '&' '|' '<' '>'; do
    args="${args//"$char"/^$char}"
  done
  exe="${exe//%/%%}"
  args="${args//%/%%}"
  bat="${TRACKMANIA_MAC_PREFIX}/drive_c/trackmania-mac-run.bat"
  printf '@echo off\r\n"%s" %s\r\nexit /b %%errorlevel%%\r\n' "$exe" "$args" >"$bat"
  connect_wine_bounded "$seconds" cmd /c 'C:\trackmania-mac-run.bat' || status=$?
  rm -f -- "$bat"
  return "$status"
}

# connect_reg_present KEY VALUE [KIND] — user.reg already has VALUE under KEY as a
# KIND (REG_SZ, the default, or REG_DWORD), whatever its data, so a setting the
# user changed stays. KEY uses single backslashes below HKCU. Any doubt about
# the file means no, and the value is written again. The strings go through the
# environment: awk -v would turn the doubled backslashes back into single ones.
connect_reg_present() {
  local key="${1//\\/\\\\}"
  test -f "${TRACKMANIA_MAC_PREFIX}/user.reg" || return 1
  REG_SECTION="[${key}]" REG_NAME="\"$2\"=" REG_KIND="${3:-REG_SZ}" awk '
    BEGIN {
      section = tolower(ENVIRON["REG_SECTION"]); name = tolower(ENVIRON["REG_NAME"])
      data = ENVIRON["REG_KIND"] == "REG_DWORD" ? "^dword:[0-9a-f]+$" : "^\"([^\"\\\\]|\\\\.)*\"$"
    }
    index($0, "[") == 1 { inside = (tolower(substr($0, 1, length(section))) == section) }
    inside && tolower(substr($0, 1, length(name))) == name { found = (substr($0, length(name) + 1) ~ data) }
    END { exit found ? 0 : 1 }
  ' "${TRACKMANIA_MAC_PREFIX}/user.reg"
}

connect_reg_add() {
  local key="$1" value="$2" kind="$3" data="$4"
  connect_reg_present "${key#HKCU\\}" "$value" "$kind" && return 0
  connect_wine reg add "$key" /v "$value" /t "$kind" /d "$data" /f >/dev/null
}

# configure_connect_prefix — Wine settings Connect and the game need: wined3d's
# OpenGL backend for Connect's window, crashes as log backtraces instead of a
# dialog, and the bundled DXVK for Connect's browser and the game.
configure_connect_prefix() {
  local exe dll
  connect_reg_add 'HKCU\Software\Wine\Direct3D' renderer REG_SZ gl
  connect_reg_add 'HKCU\Software\Wine\WineDbg' ShowCrashDialog REG_DWORD 0
  for exe in "$CONNECT_WEB_CORE_EXE" "$TRACKMANIA_MAC_TITLE_GAME_EXE"; do
    for dll in d3d11 dxgi; do
      connect_reg_add "HKCU\\Software\\Wine\\AppDefaults\\${exe}\\DllOverrides" "$dll" REG_SZ native
    done
  done
}

# connect_dxvk_current — the prefix's d3d11/dxgi are this runtime's DXVK.
connect_dxvk_current() {
  local bits system dll
  for bits in x32:syswow64 x64:system32; do
    system="${bits#*:}"
    for dll in d3d11 dxgi; do
      cmp -s "${TRACKMANIA_MAC_RUNTIME}/lib/dxvk/${bits%%:*}/${dll}.dll" \
        "${TRACKMANIA_MAC_PREFIX}/drive_c/windows/${system}/${dll}.dll" || return 1
    done
  done
}

# install_connect_dxvk — copy the runtime's DXVK into the prefix when it differs,
# so a runtime update needs no repair.
install_connect_dxvk() {
  local bits system dll source target
  for bits in x32:syswow64 x64:system32; do
    system="${bits#*:}"
    for dll in d3d11 dxgi; do
      source="${TRACKMANIA_MAC_RUNTIME}/lib/dxvk/${bits%%:*}/${dll}.dll"
      target="${TRACKMANIA_MAC_PREFIX}/drive_c/windows/${system}/${dll}.dll"
      test -f "$source" || die "The runtime has no lib/dxvk/${bits%%:*}/${dll}.dll. Choose Install or Repair in the hub."
      test ! -L "$target" || die "Refusing to replace a link: $target"
      cmp -s "$source" "$target" || cp -f "$source" "$target" || die "Cannot install DXVK into the prefix."
    done
  done
}

# fetch_unpinned KIND DEST [VERSION] — download a vendor's latest installer and
# check it (install/unpinned.py). Status 3: the signature failed; the file is kept.
fetch_unpinned() {
  sweep_stale "$(dirname "$2")" "$(basename "$2").partial.*" f
  trackmania_mac_python -m trackmania_mac.install.unpinned fetch "$@"
}

# prepare_connect — what every Connect start needs, also after a runtime update.
prepare_connect() {
  install_connect_dxvk
  configure_connect_prefix
  connect_python software-compositing "$TRACKMANIA_MAC_PREFIX" \
    || warn "Could not turn off hardware acceleration in Ubisoft Connect; its window may stay blank."
  if title_has openplanet; then
    connect_python link-openplanet "$TRACKMANIA_MAC_PREFIX" "$TRACKMANIA_MAC_USERDATA" \
      || warn "Could not link Openplanet's folder to ${TRACKMANIA_MAC_USERDATA}."
  fi
}

install_ubisoft_connect() {
  local installer status=0
  if test -n "${TRACKMANIA_MAC_TITLE_INSTALL_NOTICE:-}"; then
    say "$TRACKMANIA_MAC_TITLE_INSTALL_NOTICE"
  fi
  if ! test -f "$CONNECT_EXE"; then
    installer="$(_cache_download_path "$TRACKMANIA_MAC_TITLE" UbisoftConnectInstaller.exe)"
    say "Downloading Ubisoft Connect's installer"
    fetch_unpinned ubisoft-connect "$installer" || status=$?
    case "$status" in
      0) ;;
      "$UNPINNED_SIGNATURE_FAILED") die "The downloaded Ubisoft Connect installer's signature could not be verified, so it was not run; it is kept at $installer." ;;
      *) die "Could not download Ubisoft Connect's installer." ;;
    esac
    say "Installing Ubisoft Connect. This takes a few minutes."
    connect_wine start /wait /unix "$installer" /S || warn "Ubisoft Connect's installer reported a problem."
    connect_wineserver -w
    test -f "$CONNECT_EXE" || die "Ubisoft Connect did not install; its installer is kept at $installer. Choose Install or Repair to try again."
    rm -f -- "$installer"
  else
    say "Ubisoft Connect is installed"
  fi
  prepare_connect
}

# openplanet_choice — on or off: TRACKMANIA_MAC_OPENPLANET when install was
# given --openplanet, else the recorded choice, else on. trackmania-mac unsets
# the variable for every command but install, so only install sees it.
openplanet_choice() {
  local file="${TRACKMANIA_MAC_ROOT}/.trackmania-mac-openplanet-choice"
  case "${TRACKMANIA_MAC_OPENPLANET:-}" in
    on|off) printf '%s\n' "$TRACKMANIA_MAC_OPENPLANET"; return ;;
    '') ;;
    *) die "Unknown TRACKMANIA_MAC_OPENPLANET: $TRACKMANIA_MAC_OPENPLANET (use on or off)" ;;
  esac
  if test -f "$file" && test ! -L "$file" && test "$(cat "$file" 2>/dev/null)" = off; then
    printf 'off\n'
  else
    printf 'on\n'
  fi
}

# record_openplanet_choice — write the choice into the title root, atomically.
record_openplanet_choice() {
  local choice="$1" file="${TRACKMANIA_MAC_ROOT}/.trackmania-mac-openplanet-choice" staging
  mkdir -p "$TRACKMANIA_MAC_ROOT"
  staging="$(mktemp "${file}.XXXXXX")" || die "Cannot record the Openplanet choice."
  if ! { printf '%s\n' "$choice" >"$staging" && mv -f "$staging" "$file"; }; then
    rm -f -- "$staging"
    die "Cannot record the Openplanet choice."
  fi
}

openplanet_enabled() {
  title_has openplanet && test "$(openplanet_choice)" = on
}

# remove_openplanet — run Openplanet's own uninstaller from the game folder.
# The marker goes only once Openplanet.dll is gone.
remove_openplanet() {
  local dir uninstaller status=0
  dir="$(title_game_dir)" || return 0
  test -f "${dir}/Openplanet.dll" || {
    rm -f -- "${TRACKMANIA_MAC_PREFIX}/.trackmania-mac-openplanet"
    return 0
  }
  uninstaller="${dir}/${OPENPLANET_UNINSTALLER}"
  if ! test -f "$uninstaller"; then
    warn "Openplanet stays installed: it has no uninstaller. To remove it, delete Openplanet.dll, dinput8.dll and the Openplanet folder from ${dir}."
    return 0
  fi
  say "Removing Openplanet"
  connect_wine_line "$OPENPLANET_SECONDS" "$uninstaller" "/S _?=$(windows_path "$dir")" || status=$?
  if test -f "${dir}/Openplanet.dll"; then
    warn "Openplanet's uninstaller did not remove it (status $status). To remove it, delete Openplanet.dll, dinput8.dll and the Openplanet folder from ${dir}."
    return 0
  fi
  # With _?= the uninstaller cannot delete itself.
  rm -f -- "$uninstaller" "${TRACKMANIA_MAC_PREFIX}/.trackmania-mac-openplanet"
  say "Removed Openplanet"
}

# apply_openplanet_choice — record install's choice; turning it off removes Openplanet.
apply_openplanet_choice() {
  local choice
  title_has openplanet || return 0
  choice="$(openplanet_choice)"
  record_openplanet_choice "$choice"
  if test "$choice" = on; then
    say "Openplanet: installs before the next Play once the game is downloaded"
  else
    say "Openplanet: off"
    remove_openplanet
  fi
}
