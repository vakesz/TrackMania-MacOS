#!/bin/bash

set -euo pipefail

# Re-enter with no user configuration before creating or invoking any fixtures.
if test "${1:-}" != --isolated; then
  exec env -i PATH="$PATH" /bin/bash "$0" --isolated
fi

PROJECT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)"
TEST_ROOT="$(mktemp -d /private/tmp/trackmania-mac-test.XXXXXX)"
TEST_ROOT="$(CDPATH='' cd -- "$TEST_ROOT" && pwd -P)"
# The Connect tests below start a detached session keeper and a fake Wine
# server holding a lock in the real /tmp/.wine-<uid>. Whatever happens, stop
# both and remove that server folder (named after a scratch prefix's inode, so
# never a real prefix's) along with the scratch folder.
CONNECT_SERVER_DIR=''
cleanup() {
  local pid
  if test -n "${CONNECT_TEST_DIR:-}"; then
    touch "${CONNECT_TEST_DIR}/release" 2>/dev/null || true
    for pid in "$(cat "${CONNECT_TEST_DIR}/holder.pid" 2>/dev/null)" \
      "$(cat "${CONNECT_ROOT:-/nonexistent}/.trackmania-mac-connect-session" 2>/dev/null)"; do
      test -z "$pid" || kill -9 "$pid" 2>/dev/null || true
    done
  fi
  if test -n "$CONNECT_SERVER_DIR"; then
    case "$CONNECT_SERVER_DIR" in
      /tmp/.wine-*/server-*) rm -rf -- "$CONNECT_SERVER_DIR" ;;
    esac
  fi
  rm -rf "$TEST_ROOT"
}
trap cleanup EXIT

FAKE_HOME="${TEST_ROOT}/home"
FAKE_DATA="${FAKE_HOME}/Library/TrackManiaMacOS"
FAKE_ROOT="${FAKE_DATA}/games/tmnf"
FAKE_PREFIX="${FAKE_ROOT}/prefix"
FAKE_GAME="${FAKE_PREFIX}/drive_c/Program Files (x86)/TmNationsForever"
FAKE_RUNTIME="${FAKE_HOME}/runtime"
FAKE_BIN="${FAKE_RUNTIME}/bin"
CALL_LOG="${TEST_ROOT}/wine-call.log"
FAKE_LOADER="${FAKE_PREFIX}/drive_c/Program Files/TMLoader"

FAKE_D9VK="${FAKE_RUNTIME}/lib/d9vk/d3d9.dll"
FAKE_HELPER="${FAKE_RUNTIME}/libexec/trackmania-mac-session.exe"

# One interpreter lookup for the whole test (the same one the CLI uses).
PYTHON="$(HOME="$FAKE_HOME" "${PROJECT_DIR}/src/shell/tools/find-python.sh")"

mkdir -p "$FAKE_HOME" "$FAKE_GAME" "$FAKE_BIN" "${FAKE_LOADER}/database/TmForever/products/Competition Patch/2.0.1"
mkdir -p "${FAKE_PREFIX}/drive_c/windows/syswow64" "$(dirname "$FAKE_D9VK")"
printf 'fake d9vk' >"$FAKE_D9VK"
touch "${FAKE_GAME}/TmForever.exe" "${FAKE_GAME}/TmForeverLauncher.exe"
touch "${FAKE_LOADER}/TMLoader.exe" "${FAKE_LOADER}/database/TmForever/products/Competition Patch/2.0.1/TMCompPatch.dll"
touch "${FAKE_PREFIX}/.trackmania-mac-prefix" "${FAKE_PREFIX}/system.reg"

cat >"${FAKE_BIN}/wine" <<'EOF'
#!/bin/bash
set -euo pipefail
if test "${1:-}" = "--version"; then
  echo "wine-test"
elif test "${1:-}" = 'C:\windows\syswow64\cmd.exe'; then
  printf '\r\nMicrosoft Windows 10.0.19045\r\n'
else
  if test "${1:-}" = reg && test "${TRACKMANIA_MAC_TEST_REG_STATUS:-0}" -ne 0; then
    exit "$TRACKMANIA_MAC_TEST_REG_STATUS"
  fi
  printf 'cwd=%s\n' "$PWD" >>"$TRACKMANIA_MAC_TEST_LOG"
  printf 'fastpaths=%s,%s,%s,%s\n' "${WINEVULKAN_NO_BATCH:-}" "${WINE_QPC_NO_TSC:-}" \
    "${WINE_MSGWAIT_ASK_SERVER:-}" "${WINE_WOW64_FAR_JMP:-}" >>"$TRACKMANIA_MAC_TEST_LOG"
  if test -n "${TRACKMANIA_MAC_TEST_LOCKS:-}"; then
    # Which of the session's lock files this Wine process holds open.
    IFS=: read -r -a test_locks <<<"$TRACKMANIA_MAC_TEST_LOCKS"
    printf 'locks=%s\n' "$("$TRACKMANIA_MAC_TEST_PYTHON" "$TRACKMANIA_MAC_TEST_HELD" "${test_locks[@]}")" \
      >>"$TRACKMANIA_MAC_TEST_LOG"
  fi
  printf 'overrides=%s\n' "${WINEDLLOVERRIDES:-}" >>"$TRACKMANIA_MAC_TEST_LOG"
  printf 'sidecar=%s\n' "${ROSETTA_X87_PATH:-}" >>"$TRACKMANIA_MAC_TEST_LOG"
  printf 'rounding=%s,%s\n' "${X87_ENABLE_FMA_CONTRACT:-}" "${X87_FAST_ROUND:-}" >>"$TRACKMANIA_MAC_TEST_LOG"
  printf 'dxvk_conf=%s\n' "${DXVK_CONFIG_FILE:-}" >>"$TRACKMANIA_MAC_TEST_LOG"
  printf 'd3d_config=%s\n' "${WINE_D3D_CONFIG:-}" >>"$TRACKMANIA_MAC_TEST_LOG"
  # One write per line: the Connect tests run two fake Wines at once.
  printf 'args=%s\n' "$(printf '<%s>' "$@")" >>"$TRACKMANIA_MAC_TEST_LOG"
  connect_dir="${WINEPREFIX:-}/drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher"
  if test "${1:-}" = start && test "${2:-}" = /wait && test "${3:-}" = /unix; then
    # Ubisoft Connect's installer.
    mkdir -p "$connect_dir"
    printf 'fake connect' >"${connect_dir}/UbisoftConnect.exe"
  elif test "${1:-}" = 'C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\UbisoftConnect.exe'; then
    # Connect starts its Wine server and keeps running; a second start hands
    # over its arguments. The holder ends when the test releases it.
    if ! kill -0 "$(cat "${TRACKMANIA_MAC_TEST_CONNECT}/holder.pid" 2>/dev/null)" 2>/dev/null; then
      "$TRACKMANIA_MAC_TEST_PYTHON" "$TRACKMANIA_MAC_TEST_HOLDER" "$WINEPREFIX" "$TRACKMANIA_MAC_TEST_CONNECT" \
        </dev/null >/dev/null 2>&1 &
      for _ in $(seq 1 100); do
        test -s "${TRACKMANIA_MAC_TEST_CONNECT}/holder.pid" && break
        sleep 0.05
      done
    fi
  elif test "${1##*/}" = OpenplanetUninstall.exe; then
    # NSIS run in place: `/S _?=C:\...` names the game folder.
    test "${2:-}" = /S
    game_dir="${3#_?=C:\\}"
    test "$game_dir" != "${3:-}"
    game_dir="${WINEPREFIX}/drive_c/${game_dir//\\//}"
    rm -rf -- "${game_dir}/Openplanet.dll" "${game_dir}/dinput8.dll" "${game_dir}/Openplanet"
  fi
  if test "${1##*/}" = trackmania-mac-session.exe; then
    shift
    result=''
    while test "$#" -gt 0; do
      case "$1" in
        --result) result="$2"; shift 2 ;;
        --) break ;;
        *) shift ;;
      esac
    done
    test -n "$result"
    umask 077
    if test "${TRACKMANIA_MAC_TEST_REDIRECT:-0}" = 1; then
      printf '%s\n' '{"state":"redirected","cleanup":true}' >"${result}.tmp"
    else
      printf '%s\n' '{"state":"exited","exit_code":0,"cleanup":true}' >"${result}.tmp"
    fi
    mv "${result}.tmp" "$result"
  fi
fi
EOF
chmod +x "${FAKE_BIN}/wine"

cat >"${FAKE_BIN}/wineserver" <<'EOF'
#!/bin/bash
printf 'server=<%s> prefix=%s\n' "$1" "$WINEPREFIX" >>"$TRACKMANIA_MAC_TEST_LOG"
if test -n "${TRACKMANIA_MAC_TEST_LOCKS:-}"; then
  IFS=: read -r -a test_locks <<<"$TRACKMANIA_MAC_TEST_LOCKS"
  printf 'server-locks=%s\n' "$("$TRACKMANIA_MAC_TEST_PYTHON" "$TRACKMANIA_MAC_TEST_HELD" "${test_locks[@]}")" \
    >>"$TRACKMANIA_MAC_TEST_LOG"
fi
holder="$(cat "${TRACKMANIA_MAC_TEST_CONNECT:-/nonexistent}/holder.pid" 2>/dev/null || true)"
if test -n "$holder"; then
  case "$1" in
    -k) kill "$holder" 2>/dev/null || true ;;
    # The prefix is idle once Connect's Wine server is gone.
    -w) while kill -0 "$holder" 2>/dev/null; do sleep 0.05; done ;;
  esac
fi
exit 0
EOF
chmod +x "${FAKE_BIN}/wineserver"
"$PYTHON" - "$PROJECT_DIR" "$FAKE_RUNTIME" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, str(Path(sys.argv[1]) / 'src' / 'python'))
from trackmania_mac.install import version as project_version
from trackmania_mac.install.hashing import sha256_file as digest
from trackmania_mac.install.runtime_manifest import EXECUTABLES, REQUIRED_FILES, verify_runtime

project, runtime = map(Path, sys.argv[1:])
for name in REQUIRED_FILES + EXECUTABLES + ('licenses/COPYING',):
    path = runtime / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text('#!/bin/bash\nexit 0\n' if name in EXECUTABLES else 'fake ' + name)
    if name in EXECUTABLES:
        path.chmod(0o755)
version = project_version.read(project)
(runtime / '.trackmania-mac-runtime').write_text(version + '\n')
(runtime / 'SHA256SUMS').write_text(''.join(
    '{}  {}\n'.format(digest(path), path.relative_to(runtime))
    for path in sorted(runtime.rglob('*')) if path.is_file() and path.name != 'SHA256SUMS'))
verify_runtime(runtime, version)
PY

export TRACKMANIA_MAC_ROOT="$FAKE_ROOT"
export HOME="$FAKE_HOME"
export TMPDIR="$TEST_ROOT"
export TRACKMANIA_MAC_CACHE="${FAKE_HOME}/cache"
export TRACKMANIA_MAC_USERDATA="${FAKE_DATA}/saves/tmnf"
export TRACKMANIA_MAC_RUNTIME="$FAKE_RUNTIME"
export TRACKMANIA_MAC_SUPPORT="${FAKE_HOME}/Application Support/TMNF"
export TRACKMANIA_MAC_PREFIX="$FAKE_PREFIX"
export TRACKMANIA_MAC_APP="${FAKE_HOME}/Applications/TrackMania Nations Forever.app"
unset TRACKMANIA_MAC_AUDIO
export TRACKMANIA_MAC_TEST_LOG="$CALL_LOG"

: >"$CALL_LOG"
help_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" help)"
grep -q 'directx.*June 2010 DirectX runtime' <<<"$help_output"
grep -q 'rename-apps.*Rename the game and settings apps' <<<"$help_output"

doctor_status=0
: >"$CALL_LOG"
doctor_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor 2>&1)" || doctor_status=$?
test "$doctor_status" -ne 0
grep -q 'Wine: wine-test' <<<"$doctor_output"
grep -q 'TMNF: installed executable' <<<"$doctor_output"
grep -q 'Competition Patch is missing' <<<"$doctor_output"
# A direct doctor on an idle prefix takes the lock itself and runs deep checks.
grep -q 'WoW64: Microsoft Windows' <<<"$doctor_output"
if grep -q 'A session owns the prefix' <<<"$doctor_output"; then
  echo 'doctor reported a busy prefix on an idle one' >&2
  exit 1
fi

# A prefix that is really busy degrades with the session message.
OPERATION_LOCK="${FAKE_ROOT}/.prefix.trackmania-mac-operation.lock"
# The guard starts its command only once it holds the lock, so the command
# creating this file proves the prefix is busy. The lock file itself is no
# proof: the idle doctor above already left it behind.
HOLDER_READY="${TEST_ROOT}/holder-ready"
# shellcheck disable=SC2016  # $1 is expanded by the child shell, not here
PYTHONPATH="${PROJECT_DIR}/src/python" "$PYTHON" -m trackmania_mac.guard.operation_guard \
  run "$FAKE_PREFIX" /bin/bash -c 'touch "$1" && exec /bin/sleep 60' _ "$HOLDER_READY" >/dev/null 2>&1 &
holder=$!
for _ in $(seq 1 300); do
  test -e "$HOLDER_READY" && break
  sleep 0.1
done
test -e "$HOLDER_READY" || { echo 'the lock holder never took the prefix lock' >&2; exit 1; }
busy_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor 2>&1)" || true
grep -q 'A session owns the prefix right now' <<<"$busy_output"
if grep -q 'WoW64:' <<<"$busy_output"; then
  echo 'doctor ran prefix probes while the prefix was busy' >&2
  exit 1
fi
grep -q 'Wine: wine-test' <<<"$busy_output"
pkill -P "$holder" 2>/dev/null || true
kill "$holder" 2>/dev/null || true
wait "$holder" 2>/dev/null || true

# Any other lock failure is reported as itself, never as a busy session.
chmod 666 "$OPERATION_LOCK"
unsafe_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor 2>&1)" || true
grep -q 'Cannot check the prefix' <<<"$unsafe_output"
if grep -q 'A session owns the prefix' <<<"$unsafe_output"; then
  echo 'doctor mislabelled an unsafe lock as a busy session' >&2
  exit 1
fi
rm -f "$OPERATION_LOCK"

# Diagnostics writes one zip and ends with the machine-readable line.
diagnostics_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" diagnostics 2>&1)"
diagnostics_last="$(printf '%s\n' "$diagnostics_output" | tail -1)"
case "$diagnostics_last" in
  "Diagnostics report: ${FAKE_HOME}/Library/TrackManiaMacOS/logs/diagnostics-tmnf-"*.zip) ;;
  *) echo "unexpected diagnostics output: $diagnostics_last" >&2; exit 1 ;;
esac
test -f "${diagnostics_last#Diagnostics report: }"

# The default renderer is D9VK; playing without it installed must fail clearly.
: >"$CALL_LOG"
if "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla >/dev/null 2>&1; then
  echo "play-vanilla unexpectedly succeeded without D9VK installed" >&2
  exit 1
fi

test ! -s "$CALL_LOG"

# A prefix holding another installed runtime's D9VK names the runtime mismatch
# and the hub step that fixes it: repairing the apps when the prefix is newer.
PREFIX_D9VK="${FAKE_PREFIX}/drive_c/windows/syswow64/d3d9.dll"
for other in 999.0.0 0.0.1; do
  mkdir -p "${TRACKMANIA_MAC_SUPPORT}/runtime/${other}/lib/d9vk"
  printf 'd9vk of %s' "$other" >"${TRACKMANIA_MAC_SUPPORT}/runtime/${other}/lib/d9vk/d3d9.dll"
done
cp "${TRACKMANIA_MAC_SUPPORT}/runtime/999.0.0/lib/d9vk/d3d9.dll" "$PREFIX_D9VK"
if mismatch_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla 2>&1)"; then
  echo "play-vanilla unexpectedly succeeded with another runtime's D9VK" >&2
  exit 1
fi
grep -q 'the Wine prefix was set up for runtime 999.0.0. Open the TrackMania Mac hub and repair the Game and Settings apps' <<<"$mismatch_output"
cp "${TRACKMANIA_MAC_SUPPORT}/runtime/0.0.1/lib/d9vk/d3d9.dll" "$PREFIX_D9VK"
mismatch_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla 2>&1)" || true
grep -q 'set up for runtime 0.0.1. Open the TrackMania Mac hub and set up the shared platform again' <<<"$mismatch_output"
test ! -s "$CALL_LOG"
mismatch_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor 2>&1)" || true
grep -q 'set up for runtime 0.0.1. Open the TrackMania Mac hub' <<<"$mismatch_output"
rm -rf "${TRACKMANIA_MAC_SUPPORT}/runtime" "$PREFIX_D9VK"

: >"$CALL_LOG"
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" d9vk >/dev/null
cmp -s "$FAKE_D9VK" "${FAKE_PREFIX}/drive_c/windows/syswow64/d3d9.dll"
grep -Fq '<reg><add><HKCU\Software\Wine\DllOverrides></v><d3d9>' "$CALL_LOG"

: >"$CALL_LOG"
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla /test-argument 'argument with spaces'
grep -Fq '<reg><add><HKCU\Software\Wine\Drivers></v><Audio></t><REG_SZ></d><coreaudio></f>' "$CALL_LOG"
grep -Fq "cwd=${FAKE_GAME}" "$CALL_LOG"
grep -Fq "overrides=d3d9=n" "$CALL_LOG"
grep -Fq 'overrides=d3d9=n;d3dx9_30,d3dx9_31,d3dx9_43,wined3d=b' "$CALL_LOG"
grep -Fq "sidecar=${FAKE_BIN}/x87sidecar" "$CALL_LOG"
grep -Fq 'rounding=0,0' "$CALL_LOG"
# Titles without the wine-fast-paths component run with the runtime's fast paths off.
grep -Fxq 'fastpaths=1,1,1,1' "$CALL_LOG"
if grep -vFxq 'fastpaths=1,1,1,1' < <(grep '^fastpaths=' "$CALL_LOG"); then
  echo 'tmnf ran without the Wine off-switches' >&2; exit 1
fi
grep -Fq "dxvk_conf=${PROJECT_DIR}/config/dxvk.conf" "$CALL_LOG"
# ddraw's wined3d adapter stays off OpenGL while D9VK renders.
grep -Fq 'd3d_config=renderer=gdi' "$CALL_LOG"
# Fullscreen uses the native helper without a virtual desktop.
grep -Fq "args=<${FAKE_HELPER}><--result>" "$CALL_LOG"
grep -Fq "<--watch><${FAKE_GAME}/TmForever.exe><--><${FAKE_GAME}/TmForever.exe></test-argument><argument with spaces>" "$CALL_LOG"
grep -Fxq "server=<-k> prefix=${FAKE_PREFIX}" "$CALL_LOG"
grep -Fxq "server=<-w> prefix=${FAKE_PREFIX}" "$CALL_LOG"
if grep -Eq '<explorer>|<--desktop>' "$CALL_LOG"; then
  echo 'fullscreen must not wrap the game in an explorer desktop' >&2
  exit 1
fi

# The display presets at their defaults change nothing: no Retina mode write,
# the project's own D9VK config, no derived config file.
if grep -Fq 'Mac Driver' "$CALL_LOG"; then
  echo 'the default resolution touched the Mac driver settings' >&2; exit 1
fi
test ! -e "${FAKE_PREFIX}/.trackmania-mac-dxvk.conf"
# A frame rate preset launches with the derived config; Retina turns on the
# Mac driver's Retina mode, records that the hub set it and waits for the
# server before the launch. A
# resolution that cannot be applied (no settings file here) only warns.
: >"$CALL_LOG"
TRACKMANIA_MAC_FRAME_RATE=60 TRACKMANIA_MAC_RESOLUTION=retina "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla >/dev/null 2>&1
grep -Fq "dxvk_conf=${FAKE_PREFIX}/.trackmania-mac-dxvk.conf" "$CALL_LOG"
grep -Fxq 'd3d9.maxFrameRate = 60' "${FAKE_PREFIX}/.trackmania-mac-dxvk.conf"
grep -Fq '<reg><add><HKCU\Software\Wine\Mac Driver></v><RetinaMode></t><REG_SZ></d><y></f>' "$CALL_LOG"
test "$(grep -c '^server=' "$CALL_LOG")" = 3
test -f "${FAKE_PREFIX}/.trackmania-mac-retina"
: >"$CALL_LOG"
TRACKMANIA_MAC_WINDOW_SIZE=1280x720 TRACKMANIA_MAC_RESOLUTION=retina "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla >/dev/null 2>&1
# Windowed is "off": the fake reg never stored the hub's value, so nothing is
# deleted.
if grep -Fq 'Mac Driver' "$CALL_LOG"; then
  echo 'a windowed retina launch touched the Mac driver settings' >&2; exit 1
fi
DXVK_CONFIG_FILE=/custom.conf TRACKMANIA_MAC_FRAME_RATE=unlimited "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla >/dev/null 2>&1
grep -Fq "dxvk_conf=/custom.conf" "$CALL_LOG"
rm -f "${FAKE_PREFIX}/.trackmania-mac-dxvk.conf"
if TRACKMANIA_MAC_FRAME_RATE=120 "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla >/dev/null 2>&1; then
  echo 'play accepted an unknown frame rate' >&2; exit 1
fi

# The native helper creates the virtual desktop, not a host explorer command.
: >"$CALL_LOG"
TRACKMANIA_MAC_WINDOW_SIZE=1280x720 "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla /test-argument
grep -Fq "<--watch><${FAKE_GAME}/TmForever.exe><--desktop><1280x720><--><${FAKE_GAME}/TmForever.exe></test-argument>" "$CALL_LOG"
if grep -Fq '<explorer>' "$CALL_LOG"; then
  echo 'The host must not launch an untracked explorer wrapper.' >&2
  exit 1
fi
grep -Fxq "server=<-k> prefix=${FAKE_PREFIX}" "$CALL_LOG"
grep -Fxq "server=<-w> prefix=${FAKE_PREFIX}" "$CALL_LOG"

: >"$CALL_LOG"
TRACKMANIA_MAC_AUDIO=off "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla
grep -Fq '<reg><add><HKCU\Software\Wine\Drivers></v><Audio></t><REG_SZ></d><></f>' "$CALL_LOG"
grep -Fq 'overrides=d3d9=n' "$CALL_LOG"

: >"$CALL_LOG"
if TRACKMANIA_MAC_AUDIO=invalid "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla >/dev/null 2>&1; then
  echo "play-vanilla unexpectedly accepted an invalid audio mode" >&2
  exit 1
fi
test ! -s "$CALL_LOG"

: >"$CALL_LOG"
if TRACKMANIA_MAC_TEST_REG_STATUS=1 "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla >/dev/null 2>&1; then
  echo "play-vanilla unexpectedly launched after audio configuration failed" >&2
  exit 1
fi
test ! -s "$CALL_LOG"

: >"$CALL_LOG"
TRACKMANIA_MAC_RENDERER=wined3d-vulkan "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla
grep -Fq "overrides=d3d9=b" "$CALL_LOG"
grep -Fq "d3d_config=renderer=vulkan" "$CALL_LOG"
: >"$CALL_LOG"
WINE_D3D_CONFIG=csmt=0 "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla
grep -Fq "d3d_config=renderer=gdi,csmt=0" "$CALL_LOG"

# A title without needs_tmloader launches its own executable on play and never
# looks for the Competition Patch (none of its files exist for Canyon here).
CANYON_GAME="${FAKE_PREFIX}/drive_c/Program Files (x86)/ManiaPlanet"
mkdir -p "$CANYON_GAME"
touch "${CANYON_GAME}/ManiaPlanet.exe"
cp "${FAKE_PREFIX}/.trackmania-mac-prefix" "${TEST_ROOT}/trackmania-mac-prefix.saved"
printf 'tm-canyon:1\n' >"${FAKE_PREFIX}/.trackmania-mac-prefix"
: >"$CALL_LOG"
TRACKMANIA_MAC_TITLE=tm-canyon "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play /test-argument
cp "${TEST_ROOT}/trackmania-mac-prefix.saved" "${FAKE_PREFIX}/.trackmania-mac-prefix"
grep -Fq "cwd=${CANYON_GAME}" "$CALL_LOG"
grep -Fq "<--watch><${CANYON_GAME}/ManiaPlanet.exe><--><${CANYON_GAME}/ManiaPlanet.exe></test-argument>" "$CALL_LOG"
if grep -Fq 'TMLoader' "$CALL_LOG"; then
  echo 'play for a title without needs_tmloader must not start ModLoader' >&2
  exit 1
fi
# Its settings launcher's game start is never redirected to Play.
touch "${CANYON_GAME}/ManiaPlanetLauncher.exe"
printf 'tm-canyon:1\n' >"${FAKE_PREFIX}/.trackmania-mac-prefix"
: >"$CALL_LOG"
TRACKMANIA_MAC_TITLE=tm-canyon "${PROJECT_DIR}/src/shell/cli/trackmania-mac" configure
cp "${TEST_ROOT}/trackmania-mac-prefix.saved" "${FAKE_PREFIX}/.trackmania-mac-prefix"
grep -Fq "<--watch><${CANYON_GAME}/ManiaPlanetLauncher.exe><--watch><${CANYON_GAME}/ManiaPlanet.exe><--><${CANYON_GAME}/ManiaPlanetLauncher.exe>" "$CALL_LOG"
if grep -Fq -e '--redirect' "$CALL_LOG"; then
  echo 'configure for a title without needs_tmloader must not redirect its launcher' >&2
  exit 1
fi

# A title with game_save_dirs: Play moves the saves its game writes in the game
# folder to the saves folder and links them back before Wine starts; a folder it
# cannot link only warns, and the game still starts.
ESWC_GAME="${FAKE_PREFIX}/drive_c/Program Files (x86)/TmNationsESWC"
ESWC_SAVES="${FAKE_DATA}/saves/tmn-eswc"
ESWC_KEPT="${ESWC_SAVES}/TmNationsESWC/GameData"
mkdir -p "${ESWC_GAME}/GameData/Profiles/Player" "${ESWC_GAME}/GameData/Tracks/Replays" "$ESWC_SAVES"
touch "${ESWC_GAME}/TmNationsESWC.exe"
printf 'profile' >"${ESWC_GAME}/GameData/Profiles/Player/profile.gbx"
printf 'not a folder' >"${ESWC_GAME}/GameData/Tracks/Replays/Autosaves"
printf 'tmn-eswc:1\n' >"${FAKE_PREFIX}/.trackmania-mac-prefix"
: >"$CALL_LOG"
eswc_output="$(TRACKMANIA_MAC_TITLE=tmn-eswc TRACKMANIA_MAC_USERDATA="$ESWC_SAVES" \
  "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play 2>&1)"
test "$(readlink "${ESWC_GAME}/GameData/Profiles")" = "${ESWC_KEPT}/Profiles"
test "$(cat "${ESWC_KEPT}/Profiles/Player/profile.gbx")" = profile
test "$(readlink "${ESWC_GAME}/GameData/Tracks/Replays/My Replays")" = "${ESWC_KEPT}/Tracks/Replays/My Replays"
test -f "${ESWC_GAME}/GameData/Tracks/Replays/Autosaves"
grep -Fq 'Autosaves is not a folder' <<<"$eswc_output"
grep -Fq 'not linked to the saves folder' <<<"$eswc_output"
grep -Fq "<--watch><${ESWC_GAME}/TmNationsESWC.exe><--><${ESWC_GAME}/TmNationsESWC.exe>" "$CALL_LOG"
# Doctor reports a folder left in the game folder, and nothing once all are linked.
eswc_doctor="$(TRACKMANIA_MAC_TITLE=tmn-eswc TRACKMANIA_MAC_USERDATA="$ESWC_SAVES" \
  "${PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor 2>&1)" || true
grep -Fq 'Autosaves is not a folder' <<<"$eswc_doctor"
if grep -Fq 'Game-folder saves: kept in' <<<"$eswc_doctor"; then
  echo 'doctor reported linked game-folder saves while one was not' >&2
  exit 1
fi
rm "${ESWC_GAME}/GameData/Tracks/Replays/Autosaves"
eswc_doctor="$(TRACKMANIA_MAC_TITLE=tmn-eswc TRACKMANIA_MAC_USERDATA="$ESWC_SAVES" \
  "${PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor 2>&1)" || true
grep -Fq 'Autosaves is not linked' <<<"$eswc_doctor"
TRACKMANIA_MAC_TITLE=tmn-eswc TRACKMANIA_MAC_USERDATA="$ESWC_SAVES" \
  "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play >/dev/null 2>&1
eswc_doctor="$(TRACKMANIA_MAC_TITLE=tmn-eswc TRACKMANIA_MAC_USERDATA="$ESWC_SAVES" \
  "${PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor 2>&1)" || true
grep -Fq "Game-folder saves: kept in ${ESWC_SAVES}" <<<"$eswc_doctor"
cp "${TEST_ROOT}/trackmania-mac-prefix.saved" "${FAKE_PREFIX}/.trackmania-mac-prefix"
rm -rf "$ESWC_GAME" "$ESWC_SAVES"

: >"$CALL_LOG"
doctor_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" doctor 2>&1)" || true
grep -q 'Renderer: d9vk' <<<"$doctor_output"
grep -q 'D9VK: installed in the prefix' <<<"$doctor_output"

: >"$CALL_LOG"
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" configure
grep -Fq '<reg><add><HKCU\Software\Wine\AppDefaults\TmForeverLauncher.exe\Direct3D>' "$CALL_LOG"
# The launcher's Play is redirected; its benchmark switches are not.
CONFIGURE_SESSION="<--watch><${FAKE_GAME}/TmForeverLauncher.exe><--watch><${FAKE_GAME}/TmForever.exe><--redirect><${FAKE_GAME}/TmForever.exe><--redirect-except></bench><--redirect-except></list_benchs><--><${FAKE_GAME}/TmForeverLauncher.exe>"
grep -Fq "$CONFIGURE_SESSION" "$CALL_LOG"
grep -Fxq "server=<-k> prefix=${FAKE_PREFIX}" "$CALL_LOG"
grep -Fxq "server=<-w> prefix=${FAKE_PREFIX}" "$CALL_LOG"
# A settings session that ends without a redirect does not start Play.
if grep -Fq 'TMLoader' "$CALL_LOG"; then
  echo 'configure started Play without a redirect' >&2
  exit 1
fi
# The launcher and its benchmark run with the game's renderer and translator.
grep -Fq 'overrides=d3d9=n;d3dx9_30,d3dx9_31,d3dx9_43,wined3d=b' "$CALL_LOG"
grep -Fq "sidecar=${FAKE_BIN}/x87sidecar" "$CALL_LOG"
grep -Fq "dxvk_conf=${PROJECT_DIR}/config/dxvk.conf" "$CALL_LOG"
# D9VK reports a listed GPU to the launcher only, so it does not benchmark.
grep -qx '\[TmForeverLauncher.exe\]' "${PROJECT_DIR}/config/dxvk.conf"
grep -Eq '^d3d9.customVendorId *= *10de$' "${PROJECT_DIR}/config/dxvk.conf"
grep -Eq '^d3d9.customDeviceId *= *0611$' "${PROJECT_DIR}/config/dxvk.conf"

# After a redirect the prefix is shut down and Play runs with its own checks,
# here failing as Play does because this fixture's Competition Patch is fake.
: >"$CALL_LOG"
if redirect_output="$(TRACKMANIA_MAC_TEST_REDIRECT=1 "${PROJECT_DIR}/src/shell/cli/trackmania-mac" configure 2>&1)"; then
  echo 'configure succeeded although Play could not start' >&2
  exit 1
fi
grep -Fq "$CONFIGURE_SESSION" "$CALL_LOG"
grep -Fxq "server=<-k> prefix=${FAKE_PREFIX}" "$CALL_LOG"
grep -Fxq "server=<-w> prefix=${FAKE_PREFIX}" "$CALL_LOG"
grep -Fq 'starting it as Play does' <<<"$redirect_output"
grep -Fq 'Competition Patch is missing, outdated, or unconfigured' <<<"$redirect_output"

: >"$CALL_LOG"
if "${PROJECT_DIR}/src/shell/cli/trackmania-mac" nonsense >/dev/null 2>&1; then
  echo "unknown command unexpectedly succeeded" >&2
  exit 1
fi

: >"$CALL_LOG"
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" app >/dev/null 2>&1
test -x "${TRACKMANIA_MAC_APP}/Contents/MacOS/TrackManiaMac"
grep -Fq '<key>CFBundleIconFile</key><string>AppIcon</string>' "${TRACKMANIA_MAC_APP}/Contents/Info.plist"
test ! -e "${TRACKMANIA_MAC_APP}/Contents/Resources/AppIcon.icns"  # the fake executable has no icon
test -x "${FAKE_HOME}/Applications/TrackMania Settings.app/Contents/MacOS/TrackManiaMac"
if grep -Fq "$PROJECT_DIR" "${TRACKMANIA_MAC_APP}/Contents/MacOS/TrackManiaMac"; then
  echo 'Installed app still depends on the checkout' >&2; exit 1
fi
cp -R "${TRACKMANIA_MAC_SUPPORT}/launchers/tmnf" "${TEST_ROOT}/relocated launcher"
: >"$CALL_LOG"
env -i PATH="$PATH" HOME="$FAKE_HOME" TRACKMANIA_MAC_TEST_LOG="$CALL_LOG" \
  "${TEST_ROOT}/relocated launcher/src/shell/cli/trackmania-mac" configure
grep -Fq "args=<${FAKE_HELPER}><--result>" "$CALL_LOG"
grep -Fq "$CONFIGURE_SESSION" "$CALL_LOG"
grep -Fq "sidecar=${FAKE_BIN}/x87sidecar" "$CALL_LOG"
grep -Fq "dxvk_conf=${TEST_ROOT}/relocated launcher/config/dxvk.conf" "$CALL_LOG"
grep -Fxq "server=<-k> prefix=${FAKE_PREFIX}" "$CALL_LOG"
grep -Fxq "server=<-w> prefix=${FAKE_PREFIX}" "$CALL_LOG"

: >"$CALL_LOG"
TRACKMANIA_MAC_X87=off "${PROJECT_DIR}/src/shell/cli/trackmania-mac" play-vanilla
grep -qx 'sidecar=' "$CALL_LOG"
if grep -Eq '^sidecar=.' "$CALL_LOG"; then
  echo 'Translator-off launch inherited a sidecar.' >&2
  exit 1
fi

: >"$CALL_LOG"
# Game defaults: `defaults` rewrites only the launch options the installed launcher records.
LAUNCHER_CONFIG="${TRACKMANIA_MAC_SUPPORT}/launchers/tmnf/config/installation.sh"
config_setting() {
  # shellcheck disable=SC2016 # The literal line install_app writes.
  printf 'if test -z "${%s:-}"; then export %s=%s; fi\n' "$1" "$1" "$2"
}
lines_before="$(wc -l <"$LAUNCHER_CONFIG")"
defaults_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" defaults --window-size 1280x720 --audio off)"
grep -Fq 'Display for TrackMania Nations Forever: 1280x720' <<<"$defaults_output"
grep -Fxq "$(config_setting TRACKMANIA_MAC_WINDOW_SIZE 1280x720)" "$LAUNCHER_CONFIG"
grep -Fxq "$(config_setting TRACKMANIA_MAC_AUDIO off)" "$LAUNCHER_CONFIG"
grep -Fxq "$(config_setting TRACKMANIA_MAC_X87 on)" "$LAUNCHER_CONFIG"
test "$(wc -l <"$LAUNCHER_CONFIG")" = "$lines_before"
defaults_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" defaults --resolution native --frame-rate 60)"
grep -Fq 'Resolution for TrackMania Nations Forever: native' <<<"$defaults_output"
grep -Fq 'Frame rate for TrackMania Nations Forever: 60' <<<"$defaults_output"
grep -Fxq "$(config_setting TRACKMANIA_MAC_RESOLUTION native)" "$LAUNCHER_CONFIG"
grep -Fxq "$(config_setting TRACKMANIA_MAC_FRAME_RATE 60)" "$LAUNCHER_CONFIG"
# A launcher an earlier release installed records neither; the change adds it.
grep -Fv -e TRACKMANIA_MAC_RESOLUTION -e TRACKMANIA_MAC_FRAME_RATE "$LAUNCHER_CONFIG" >"${TEST_ROOT}/installation.old"
cat "${TEST_ROOT}/installation.old" >"$LAUNCHER_CONFIG"
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" defaults --frame-rate display >/dev/null
grep -Fxq "$(config_setting TRACKMANIA_MAC_FRAME_RATE display)" "$LAUNCHER_CONFIG"
if grep -Fq TRACKMANIA_MAC_RESOLUTION "$LAUNCHER_CONFIG"; then
  echo 'defaults added a setting it was not given' >&2; exit 1
fi
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" defaults --resolution game --frame-rate game >/dev/null
cp "$LAUNCHER_CONFIG" "${TEST_ROOT}/installation.saved"
for arguments in '--resolution 4k' '--frame-rate 120' '--resolution' '--audio loud' '--window-size 0x720' '--x87' '--bogus on' '' '--audio on --audio off'; do
  # shellcheck disable=SC2086 # Each case is a list of words.
  if "${PROJECT_DIR}/src/shell/cli/trackmania-mac" defaults $arguments >/dev/null 2>&1; then
    echo "defaults accepted: $arguments" >&2; exit 1
  fi
  cmp -s "$LAUNCHER_CONFIG" "${TEST_ROOT}/installation.saved"
done
# Reinstalling the apps keeps the chosen defaults; one given explicitly wins.
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" app >/dev/null 2>&1
grep -Fxq "$(config_setting TRACKMANIA_MAC_WINDOW_SIZE 1280x720)" "$LAUNCHER_CONFIG"
grep -Fxq "$(config_setting TRACKMANIA_MAC_AUDIO off)" "$LAUNCHER_CONFIG"
TRACKMANIA_MAC_AUDIO=on "${PROJECT_DIR}/src/shell/cli/trackmania-mac" app >/dev/null 2>&1
grep -Fxq "$(config_setting TRACKMANIA_MAC_AUDIO on)" "$LAUNCHER_CONFIG"
grep -Fxq "$(config_setting TRACKMANIA_MAC_WINDOW_SIZE 1280x720)" "$LAUNCHER_CONFIG"
# A config not in the form install_app writes is refused and left alone.
printf 'echo surprise\n' >>"$LAUNCHER_CONFIG"
cp "$LAUNCHER_CONFIG" "${TEST_ROOT}/installation.saved"
if "${PROJECT_DIR}/src/shell/cli/trackmania-mac" defaults --x87 off >/dev/null 2>&1; then
  echo 'defaults rewrote a config in an unexpected form' >&2; exit 1
fi
cmp -s "$LAUNCHER_CONFIG" "${TEST_ROOT}/installation.saved"
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" app >/dev/null 2>&1
grep -Fxq "$(config_setting TRACKMANIA_MAC_WINDOW_SIZE fullscreen)" "$LAUNCHER_CONFIG"
# A running game (a held prefix) blocks the change with the busy status.
rm -f "$HOLDER_READY"
# shellcheck disable=SC2016  # $1 is expanded by the child shell, not here
PYTHONPATH="${PROJECT_DIR}/src/python" "$PYTHON" -m trackmania_mac.guard.operation_guard \
  run "$FAKE_PREFIX" /bin/bash -c 'touch "$1" && exec /bin/sleep 60' _ "$HOLDER_READY" >/dev/null 2>&1 &
holder=$!
for _ in $(seq 1 300); do
  test -e "$HOLDER_READY" && break
  sleep 0.1
done
test -e "$HOLDER_READY" || { echo 'the lock holder never took the prefix lock' >&2; exit 1; }
defaults_status=0
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" defaults --audio off >/dev/null 2>&1 || defaults_status=$?
test "$defaults_status" = 75
# rename-apps reports a mistake before it waits for any lock (status 1, not 75),
# and an app path given explicitly (TRACKMANIA_MAC_APP here) turns it off.
for arguments in '' 'A B' '--bogus' 'Mine'; do
  rename_status=0
  # shellcheck disable=SC2086 # Each case is a list of words.
  rename_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" rename-apps $arguments 2>&1)" || rename_status=$?
  test "$rename_status" = 1 || { echo "rename-apps $arguments exited $rename_status" >&2; exit 1; }
done
grep -Fq 'keep those names' <<<"$rename_output"
test ! -e "${FAKE_ROOT}/app-name"
pkill -P "$holder" 2>/dev/null || true
kill "$holder" 2>/dev/null || true
wait "$holder" 2>/dev/null || true
grep -Fxq "$(config_setting TRACKMANIA_MAC_AUDIO on)" "$LAUNCHER_CONFIG"

: >"$CALL_LOG"
# Uninstall removes only this title's files, never United Forever's beside them.
OTHER_ROOT="${FAKE_DATA}/games/tmu"
OTHER_SAVES="${FAKE_DATA}/saves/tmu"
FAKE_LOGS="${FAKE_DATA}/logs"
SETTINGS_APP="${FAKE_HOME}/Applications/TrackMania Settings.app"
mkdir -p "${OTHER_ROOT}/prefix" "${OTHER_SAVES}/TmForever" "${TRACKMANIA_MAC_USERDATA}/TmForever" "$FAKE_LOGS" "$TRACKMANIA_MAC_CACHE"
printf 'tmu:1\n' >"${OTHER_ROOT}/prefix/.trackmania-mac-prefix"
printf 'other save' >"${OTHER_SAVES}/TmForever/save"
printf 'save' >"${TRACKMANIA_MAC_USERDATA}/TmForever/save"
printf 'shared' >"${TRACKMANIA_MAC_CACHE}/directx_Jun2010_redist.exe"
printf 'installer' >"${TRACKMANIA_MAC_CACHE}/tmnationsforever_setup.exe"
printf 'log' >"${FAKE_LOGS}/play.log"
printf 'log' >"${FAKE_LOGS}/tmu-play.log"
test -d "${TRACKMANIA_MAC_SUPPORT}/launchers/tmnf"
test -d "$SETTINGS_APP"
: >"$CALL_LOG"
uninstall_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" uninstall --yes)"
for removed in "$FAKE_PREFIX" "$TRACKMANIA_MAC_APP" "$SETTINGS_APP" "${TRACKMANIA_MAC_SUPPORT}/launchers/tmnf" \
  "${TRACKMANIA_MAC_CACHE}/tmnationsforever_setup.exe" "${FAKE_LOGS}/play.log"; do
  if test -e "$removed"; then echo "uninstall left $removed" >&2; exit 1; fi
done
test -f "${TRACKMANIA_MAC_USERDATA}/TmForever/save"
grep -Fq "Kept ${TRACKMANIA_MAC_USERDATA} (saves are kept)" <<<"$uninstall_output"
# With only saves left, --include-saves removes the title's own saves folder.
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" uninstall --yes --include-saves >/dev/null
test ! -e "$TRACKMANIA_MAC_USERDATA"
test -d "$FAKE_ROOT"
test -f "${OTHER_SAVES}/TmForever/save"
test -f "${OTHER_ROOT}/prefix/.trackmania-mac-prefix"
test -f "${TRACKMANIA_MAC_CACHE}/directx_Jun2010_redist.exe"
test -f "${FAKE_LOGS}/tmu-play.log"
test -x "${FAKE_BIN}/wine"
if "${PROJECT_DIR}/src/shell/cli/trackmania-mac" uninstall --bogus >/dev/null 2>&1; then
  echo 'uninstall accepted an unknown option' >&2; exit 1
fi

# clean: only named downloads, runtimes no launcher uses, and logs no launch holds.
mkdir -p "${TRACKMANIA_MAC_CACHE}/build/.clone.abc123" "${TRACKMANIA_MAC_CACHE}/games/tmu"
printf 'x' >"${TRACKMANIA_MAC_CACHE}/trackmania-mac-0.1.0-runtime.tar.xz"
printf 'x' >"${TRACKMANIA_MAC_CACHE}/TMLoader-0.9.zip"
printf 'x' >"${TRACKMANIA_MAC_CACHE}/game-state-0123.exe"
printf 'x' >"${TRACKMANIA_MAC_CACHE}/notes.txt"
printf 'x' >"${TRACKMANIA_MAC_CACHE}/games/tmu/tmunitedforever_setup.exe"
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" clean downloads >/dev/null
for removed in directx_Jun2010_redist.exe trackmania-mac-0.1.0-runtime.tar.xz TMLoader-0.9.zip build games/tmu; do
  if test -e "${TRACKMANIA_MAC_CACHE}/${removed}"; then echo "clean downloads left $removed" >&2; exit 1; fi
done
test -f "${TRACKMANIA_MAC_CACHE}/game-state-0123.exe"
test -f "${TRACKMANIA_MAC_CACHE}/notes.txt"
test "$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" clean downloads)" = 'Nothing to remove.'
CURRENT_RUNTIME="${TRACKMANIA_MAC_SUPPORT}/runtime/$(PYTHONPATH="${PROJECT_DIR}/src/python" "$PYTHON" -c \
  'import sys; from trackmania_mac.install import version; print(version.read(sys.argv[1]))' "$PROJECT_DIR")"
mkdir -p "${TRACKMANIA_MAC_SUPPORT}/runtime/0.1.0" "${TRACKMANIA_MAC_SUPPORT}/runtime/0.2.0" "$CURRENT_RUNTIME"
touch "${TRACKMANIA_MAC_SUPPORT}/runtime/0.1.0/.trackmania-mac-runtime" "${CURRENT_RUNTIME}/.trackmania-mac-runtime"
"${PROJECT_DIR}/src/shell/cli/trackmania-mac" clean runtimes >/dev/null
test ! -e "${TRACKMANIA_MAC_SUPPORT}/runtime/0.1.0"
test -d "${TRACKMANIA_MAC_SUPPORT}/runtime/0.2.0"  # no runtime marker: not ours
test -d "$CURRENT_RUNTIME"
test -x "${FAKE_BIN}/wine"
printf 'log' >"${FAKE_LOGS}/play.log"
printf 'log' >"${FAKE_LOGS}/play.log.1"
printf 'zip' >"${FAKE_LOGS}/diagnostics-tmnf-20260101-120000.zip"
LOG_HELD="${TEST_ROOT}/log-held"
PYTHONPATH="${PROJECT_DIR}/src/python" "$PYTHON" -c '
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
open(sys.argv[2], "w").close()
time.sleep(60)' "${FAKE_LOGS}/tmu-play.log.lock" "$LOG_HELD" &
log_holder=$!
for _ in $(seq 1 300); do
  test -e "$LOG_HELD" && break
  sleep 0.1
done
clean_output="$("${PROJECT_DIR}/src/shell/cli/trackmania-mac" clean logs)"
kill "$log_holder" 2>/dev/null || true
wait "$log_holder" 2>/dev/null || true
grep -Fq "Kept ${FAKE_LOGS}/tmu-play.log (a game is writing it)" <<<"$clean_output"
test -f "${FAKE_LOGS}/tmu-play.log"
test -f "${FAKE_LOGS}/tmu-play.log.lock"
test -f "${FAKE_LOGS}/play.log.lock"
for removed in play.log play.log.1 diagnostics-tmnf-20260101-120000.zip; do
  if test -e "${FAKE_LOGS}/${removed}"; then echo "clean logs left $removed" >&2; exit 1; fi
done
if "${PROJECT_DIR}/src/shell/cli/trackmania-mac" clean everything >/dev/null 2>&1; then
  echo 'clean accepted an unknown kind' >&2; exit 1
fi

# find-python.sh honours TRACKMANIA_MAC_PYTHON and otherwise needs Python 3.12 or newer.
test "$(TRACKMANIA_MAC_PYTHON="$PYTHON" "${PROJECT_DIR}/src/shell/tools/find-python.sh")" = "$PYTHON"
OLD_PYTHON_BIN="${TEST_ROOT}/old-python-bin"
mkdir -p "$OLD_PYTHON_BIN"
printf '#!/bin/sh\nexit 1\n' >"${OLD_PYTHON_BIN}/python3"
chmod +x "${OLD_PYTHON_BIN}/python3"
old_python_output="$(PATH="${OLD_PYTHON_BIN}:/usr/bin:/bin" "${PROJECT_DIR}/src/shell/tools/find-python.sh" 2>&1)" && {
  echo 'find-python accepted a Python older than 3.12' >&2; exit 1
}
grep -Fq 'Python 3.12 or newer is required' <<<"$old_python_output"

# make diag and make report follow the title: tmnf keeps play.log, other titles get <id>-play.log.
DIAG_STUB="${TEST_ROOT}/diag-python"
DIAG_CALLS="${TEST_ROOT}/diag-calls.log"
cat >"$DIAG_STUB" <<EOF
#!/bin/bash
case "\$*" in
  *trackmania_mac.app.launch*|*trackmania_mac.session.report*) printf '%s\n' "\$*" >>"$DIAG_CALLS" ;;
  *) exec "$PYTHON" "\$@" ;;
esac
EOF
chmod +x "$DIAG_STUB"
for diag_title in tmnf tmu; do
  : >"$DIAG_CALLS"
  TRACKMANIA_MAC_TITLE="$diag_title" TRACKMANIA_MAC_PYTHON="$DIAG_STUB" "${PROJECT_DIR}/src/shell/tools/diag.sh" diag >/dev/null
  TRACKMANIA_MAC_TITLE="$diag_title" TRACKMANIA_MAC_PYTHON="$DIAG_STUB" "${PROJECT_DIR}/src/shell/tools/diag.sh" report >/dev/null
  if test "$diag_title" = tmnf; then diag_log=play.log; else diag_log="${diag_title}-play.log"; fi
  test "$(grep -c -F -- "${FAKE_DATA}/logs/${diag_log}" "$DIAG_CALLS")" = 3
done

# install refuses a title that joins an existing copy before it touches anything.
if install_output="$(TRACKMANIA_MAC_TITLE=tm-turbo "${PROJECT_DIR}/src/shell/cli/trackmania-mac" install 2>&1)"; then
  echo 'install accepted a steam-copy title' >&2; exit 1
fi
grep -Fq 'joins an existing copy' <<<"$install_output"
test ! -e "${FAKE_DATA}/games/tm-turbo"

# --- Trackmania (2020): Ubisoft Connect --------------------------------------
CONNECT_ROOT="${FAKE_DATA}/games/tm-2020"
CONNECT_PREFIX="${CONNECT_ROOT}/prefix"
CONNECT_LAUNCHER_DIR="${CONNECT_PREFIX}/drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher"
CONNECT_GAME="${CONNECT_LAUNCHER_DIR}/games/Trackmania"
CONNECT_LOG="${FAKE_DATA}/logs/tm-2020-connect.log"
CONNECT_INSTALLER="${TRACKMANIA_MAC_CACHE}/games/tm-2020/UbisoftConnectInstaller.exe"
CONNECT_TEST_DIR="${TEST_ROOT}/connect"
mkdir -p "$CONNECT_TEST_DIR" "${TEST_ROOT}/no-network"
# Nothing here may reach the network: every curl on PATH fails at once.
printf '#!/bin/sh\nexit 7\n' >"${TEST_ROOT}/no-network/curl"
chmod +x "${TEST_ROOT}/no-network/curl"
# The installer download and the download-server check run /usr/bin/curl
# itself, so they cannot run offline; this interpreter stands in for both and
# runs everything else with the real one.
FETCH_STUB="${TEST_ROOT}/fetch-python"
cat >"$FETCH_STUB" <<EOF
#!/bin/bash
if test "\${1:-}" = -m && test "\${2:-}" = trackmania_mac.install.connect && test "\${3:-}" = check-download; then
  echo 'NO ANSWER: the tests never reach the network.'
  exit 1
fi
if test "\${1:-}" = -m && test "\${2:-}" = trackmania_mac.install.unpinned && test "\${3:-}" = fetch; then
  mkdir -p "\$(dirname "\$5")"
  printf 'MZ fake installer' >"\$5"
  test "\${TRACKMANIA_MAC_TEST_FETCH:-ok}" = ok || exit 3
  exit 0
fi
exec "$PYTHON" "\$@"
EOF
chmod +x "$FETCH_STUB"
# Prints which of the given lock files this process (a fake wine) holds open.
cat >"${TEST_ROOT}/held.py" <<'PY'
import os, sys
targets = {}
for path in sys.argv[1:]:
    try:
        info = os.stat(path)
    except FileNotFoundError:
        continue
    targets[(info.st_dev, info.st_ino)] = os.path.basename(path)
held = set()
for name in os.listdir("/dev/fd"):
    try:
        info = os.fstat(int(name))
    except OSError:
        continue
    held.add(targets.get((info.st_dev, info.st_ino)))
held.discard(None)
print(",".join(sorted(held)) or "none")
PY
# Stands in for Connect's Wine server: holds the server lock Wine uses for the
# prefix (operation_guard.check_inactive) until the test releases it.
cat >"${TEST_ROOT}/holder.py" <<'PY'
import fcntl, os, shutil, sys, time
prefix, folder = sys.argv[1], sys.argv[2]
if not os.path.isdir(folder):
    sys.exit(0)  # the test is already over
info = os.lstat(prefix)
server = f"/tmp/.wine-{os.getuid()}/server-{info.st_dev:x}-{info.st_ino:x}"
os.makedirs(os.path.dirname(server), mode=0o700, exist_ok=True)
os.makedirs(server, mode=0o700, exist_ok=True)
fd = os.open(os.path.join(server, "lock"), os.O_RDWR | os.O_CREAT, 0o600)
fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0, os.SEEK_SET)
with open(os.path.join(folder, "holder.pid.tmp"), "w") as record:
    record.write(f"{os.getpid()}\n")
os.replace(os.path.join(folder, "holder.pid.tmp"), os.path.join(folder, "holder.pid"))
deadline = time.monotonic() + 300
release = os.path.join(folder, "release")
while os.path.isdir(folder) and not os.path.exists(release) and time.monotonic() < deadline:
    time.sleep(0.05)
# Like Wine's server leaving: nothing of this fake stays in /tmp.
shutil.rmtree(server, ignore_errors=True)
try:
    os.unlink(os.path.join(folder, "holder.pid"))
except FileNotFoundError:
    pass
PY

# The managed prefix an earlier install left, without Connect yet.
mkdir -p "${CONNECT_PREFIX}/drive_c/windows/syswow64" "${CONNECT_PREFIX}/drive_c/windows/system32"
printf 'tm-2020:1\n' >"${CONNECT_PREFIX}/.trackmania-mac-prefix"
touch "${CONNECT_PREFIX}/system.reg"
CONNECT_SERVER_DIR="$("$PYTHON" -c 'import os, sys; info = os.lstat(sys.argv[1]); print(f"/tmp/.wine-{os.getuid()}/server-{info.st_dev:x}-{info.st_ino:x}")' "$CONNECT_PREFIX")"
CONNECT_LOCK="$(PYTHONPATH="${PROJECT_DIR}/src/python" "$PYTHON" -c 'import sys; from trackmania_mac.guard import operation_guard as g; print(g.operation_lock_path(sys.argv[1]))' "$CONNECT_PREFIX")"

tm2020() {
  env PATH="${TEST_ROOT}/no-network:${PATH}" \
    TRACKMANIA_MAC_TITLE=tm-2020 \
    TRACKMANIA_MAC_ROOT="$CONNECT_ROOT" \
    TRACKMANIA_MAC_PREFIX="$CONNECT_PREFIX" \
    TRACKMANIA_MAC_USERDATA="${FAKE_DATA}/saves/tm-2020" \
    TRACKMANIA_MAC_APP="${FAKE_HOME}/Connect Apps/Trackmania (2020).app" \
    TRACKMANIA_MAC_PYTHON="$FETCH_STUB" \
    TRACKMANIA_MAC_TEST_PYTHON="$PYTHON" \
    TRACKMANIA_MAC_TEST_HELD="${TEST_ROOT}/held.py" \
    TRACKMANIA_MAC_TEST_HOLDER="${TEST_ROOT}/holder.py" \
    TRACKMANIA_MAC_TEST_CONNECT="$CONNECT_TEST_DIR" \
    TRACKMANIA_MAC_TEST_LOCKS="${CONNECT_LOCK}:${CONNECT_LOG}.lock:${CONNECT_ROOT}/.trackmania-mac-connect-session.lock" \
    "$@"
}

# install.sh's own flow, holding the lock as its guarded re-run does, with the
# Rosetta step left out (it would run softwareupdate where Rosetta is missing).
tm2020_install() {
  tm2020 /usr/bin/env PYTHONPATH="${PROJECT_DIR}/src/python" "$PYTHON" -m trackmania_mac.guard.operation_guard \
    run "$CONNECT_PREFIX" /bin/bash -c '. "$1/src/shell/cli/install.sh"; install_rosetta() { :; }; shift; main "$@"' \
    install "$PROJECT_DIR" "$@" 2>&1
}

expect_refusal() {  # MESSAGE COMMAND...
  local message="$1" output
  shift
  if output="$("$@" 2>&1)"; then
    echo "accepted: $*" >&2; exit 1
  fi
  grep -Fq -- "$message" <<<"$output" || { printf 'unexpected output for %s:\n%s\n' "$*" "$output" >&2; exit 1; }
}

# Commands that do not apply to a Connect title refuse in one sentence, before
# they migrate, lock or touch the prefix.
cli="${PROJECT_DIR}/src/shell/cli/trackmania-mac"
expect_refusal 'Ubisoft Connect keeps Trackmania (2020) up to date.' tm2020 "$cli" update
expect_refusal 'Trackmania (2020) brings its own DirectX; nothing to install here.' tm2020 "$cli" d9vk
expect_refusal 'Trackmania (2020) brings its own DirectX; nothing to install here.' tm2020 "$cli" directx
expect_refusal 'Trackmania (2020) starts through Ubisoft Connect; use play.' tm2020 "$cli" play-vanilla
expect_refusal 'Ubisoft Connect downloads Trackmania (2020); there is nothing to import.' tm2020 "$cli" import
expect_refusal 'Trackmania (2020) has no launch defaults here; change them in the game.' tm2020 "$cli" defaults --audio off
expect_refusal 'Renaming the Trackmania (2020) apps is not supported yet.' tm2020 "$cli" rename-apps Speed
expect_refusal 'Trackmania (2020) is set up with install.' tm2020 "$cli" setup
test ! -e "$CONNECT_LOCK"
expect_refusal 'TrackMania Nations Forever does not download through Ubisoft Connect.' "$cli" check-download
expect_refusal 'TrackMania Nations Forever does not offer Openplanet.' "$cli" install --openplanet on
expect_refusal '--openplanet needs on or off.' tm2020 "$cli" install --openplanet maybe
expect_refusal 'Give --openplanet only once.' tm2020 "$cli" install --openplanet on --openplanet=off
expect_refusal 'is installed with install alone; it brings its own DirectX.' tm2020 "$cli" install directx
test ! -e "$CONNECT_LOCK"
expect_refusal 'Ubisoft Connect is not installed. Choose Install or Repair in the hub.' tm2020 "$cli" play

# A downloaded installer whose signature fails is kept and never run.
: >"$CALL_LOG"
if output="$(TRACKMANIA_MAC_TEST_FETCH=unsigned tm2020_install)"; then
  echo 'install ran an installer whose signature failed' >&2; exit 1
fi
grep -Fq "The downloaded Ubisoft Connect installer's signature could not be verified, so it was not run; it is kept at ${CONNECT_INSTALLER}." <<<"$output"
test -f "$CONNECT_INSTALLER"
test ! -e "${CONNECT_LAUNCHER_DIR}/UbisoftConnect.exe"
if grep -Fq '<start>' "$CALL_LOG"; then echo 'the unverified installer ran' >&2; exit 1; fi

# Install: the sign-in notice, Connect's silent installer, its Wine settings and
# DXVK, Openplanet on by default, the apps and the doctor.
: >"$CALL_LOG"
install_output="$(tm2020_install)"
grep -Fq 'reports an AMD Radeon RX 6800 XT' <<<"$install_output"
grep -Fq "args=<start></wait></unix><${CONNECT_INSTALLER}></S>" "$CALL_LOG"
grep -Fq 'overrides=mscoree,mshtml=d' "$CALL_LOG"
test -f "${CONNECT_LAUNCHER_DIR}/UbisoftConnect.exe"
test ! -e "$CONNECT_INSTALLER"
grep -Fq 'args=<reg><add><HKCU\Software\Wine\Direct3D></v><renderer></t><REG_SZ></d><gl></f>' "$CALL_LOG"
grep -Fq 'args=<reg><add><HKCU\Software\Wine\AppDefaults\UplayWebCore.exe\DllOverrides></v><d3d11></t><REG_SZ></d><native></f>' "$CALL_LOG"
grep -Fq 'args=<reg><add><HKCU\Software\Wine\AppDefaults\Trackmania.exe\DllOverrides></v><dxgi></t><REG_SZ></d><native></f>' "$CALL_LOG"
cmp -s "${FAKE_RUNTIME}/lib/dxvk/x32/d3d11.dll" "${CONNECT_PREFIX}/drive_c/windows/syswow64/d3d11.dll"
cmp -s "${FAKE_RUNTIME}/lib/dxvk/x64/dxgi.dll" "${CONNECT_PREFIX}/drive_c/windows/system32/dxgi.dll"
test "$(cat "${CONNECT_ROOT}/.trackmania-mac-openplanet-choice")" = on
grep -Fq 'Openplanet: installs before the next Play once the game is downloaded' <<<"$install_output"
grep -Fq 'Ubisoft Connect: installed' <<<"$install_output"
grep -Fq 'Download server: ' <<<"$install_output"
grep -Fq 'Open Ubisoft Connect from the hub, sign in and install Trackmania. Play then starts it.' <<<"$install_output"
test -d "${FAKE_HOME}/Connect Apps/Trackmania (2020).app"
# Every Wine start ran without the lock and without the older titles' off-switches.
grep -Fxq 'locks=none' "$CALL_LOG"
grep -Fxq 'server-locks=none' "$CALL_LOG"
if grep -vFxq -e 'locks=none' -e 'server-locks=none' < <(grep -E '^locks=|^server-locks=' "$CALL_LOG"); then
  echo 'a Wine process of the Connect install held a lock' >&2; exit 1
fi
if grep -vFxq 'fastpaths=,,,' < <(grep '^fastpaths=' "$CALL_LOG"); then
  echo 'a Connect title ran with the older titles Wine off-switches' >&2; exit 1
fi
grep -Fxq 'fastpaths=,,,' "$CALL_LOG"

# --openplanet off is recorded; a later install without the flag keeps it.
grep -Fq 'Openplanet: off' <<<"$(tm2020_install --openplanet off)"
test "$(cat "${CONNECT_ROOT}/.trackmania-mac-openplanet-choice")" = off
tm2020_install >/dev/null
test "$(cat "${CONNECT_ROOT}/.trackmania-mac-openplanet-choice")" = off
expect_refusal 'Openplanet is off. Choose Install or Repair and tick Openplanet to turn it on.' tm2020 "$cli" openplanet
tm2020_install --openplanet=on >/dev/null
test "$(cat "${CONNECT_ROOT}/.trackmania-mac-openplanet-choice")" = on
expect_refusal 'Install Trackmania (2020) in Ubisoft Connect first.' tm2020 "$cli" openplanet

# Turning Openplanet off removes it with its own uninstaller, run in place;
# the marker goes once Openplanet.dll is gone.
mkdir -p "${CONNECT_GAME}/Openplanet"
touch "${CONNECT_GAME}/Trackmania.exe" "${CONNECT_GAME}/Openplanet.dll" "${CONNECT_GAME}/dinput8.dll" \
  "${CONNECT_GAME}/OpenplanetUninstall.exe" "${CONNECT_PREFIX}/.trackmania-mac-openplanet"
: >"$CALL_LOG"
off_output="$(tm2020_install --openplanet off)"
grep -Fq "args=<${CONNECT_GAME}/OpenplanetUninstall.exe></S><_?=C:\\Program Files (x86)\\Ubisoft\\Ubisoft Game Launcher\\games\\Trackmania>" "$CALL_LOG"
grep -Fq 'Removed Openplanet' <<<"$off_output"
test ! -e "${CONNECT_GAME}/Openplanet.dll"
test ! -e "${CONNECT_GAME}/OpenplanetUninstall.exe"
test ! -e "${CONNECT_PREFIX}/.trackmania-mac-openplanet"
test -f "${CONNECT_GAME}/Trackmania.exe"
# Without an uninstaller it stays, and the user is told how to remove it.
tm2020_install --openplanet on >/dev/null
touch "${CONNECT_GAME}/Openplanet.dll" "${CONNECT_PREFIX}/.trackmania-mac-openplanet"
off_output="$(tm2020_install --openplanet off)"
grep -Fq "Openplanet stays installed: it has no uninstaller. To remove it, delete Openplanet.dll, dinput8.dll and the Openplanet folder from ${CONNECT_GAME}." <<<"$off_output"
test -f "${CONNECT_GAME}/Openplanet.dll"
test -f "${CONNECT_PREFIX}/.trackmania-mac-openplanet"
rm -f "${CONNECT_GAME}/Openplanet.dll" "${CONNECT_PREFIX}/.trackmania-mac-openplanet" "${CONNECT_GAME}/Trackmania.exe"
tm2020_install --openplanet on >/dev/null

# Play hands the lock to a session keeper and returns at once; the keeper holds
# it (and the Connect log's lock) until Connect's Wine server is gone. No Wine
# process it starts holds either lock.
: >"$CALL_LOG"
rm -f "${CONNECT_TEST_DIR}/release"
play_output="$(tm2020 "$cli" play 2>&1)"
grep -Fq "Started Ubisoft Connect; its output goes to ${CONNECT_LOG}." <<<"$play_output"
grep -Fq 'Openplanet was not updated: the game is not installed yet.' <<<"$play_output"
keeper="$(cat "${CONNECT_ROOT}/.trackmania-mac-connect-session")"
kill -0 "$keeper"
for _ in $(seq 1 200); do
  grep -Fq 'args=<C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\UbisoftConnect.exe><uplay://launch/5595/0>' "$CALL_LOG" \
    && test -s "${CONNECT_TEST_DIR}/holder.pid" && break
  sleep 0.05
done
grep -Fq 'args=<C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\UbisoftConnect.exe><uplay://launch/5595/0>' "$CALL_LOG"
busy_status=0
tm2020 "$PYTHON" -c 'import sys; sys.path.insert(0, sys.argv[1]); from trackmania_mac.guard import operation_guard as g; sys.exit(0 if g.busy(sys.argv[2]) else 3)' \
  "${PROJECT_DIR}/src/python" "$CONNECT_PREFIX" || busy_status=$?
test "$busy_status" = 0
# A second Play and the second app hand their request to the running Connect
# without waiting for the lock.
second_output="$(TRACKMANIA_MAC_LOCK_WAIT=0 tm2020 "$cli" play 2>&1)"
grep -Fq 'Ubisoft Connect is running; handing it uplay://launch/5595/0.' <<<"$second_output"
open_output="$(TRACKMANIA_MAC_LOCK_WAIT=0 tm2020 "$cli" configure 2>&1)"
grep -Fq 'Ubisoft Connect is running; handing it the window request.' <<<"$open_output"
test "$(grep -c -F 'args=<C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\UbisoftConnect.exe><uplay://launch/5595/0>' "$CALL_LOG")" = 2
grep -Fxq 'args=<C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\UbisoftConnect.exe>' "$CALL_LOG"
# clean logs keeps the log the session writes.
grep -Fq "Kept ${CONNECT_LOG} (a game is writing it)" <<<"$("$cli" clean logs)"
test -f "$CONNECT_LOG"
kill -0 "$keeper"
touch "${CONNECT_TEST_DIR}/release"
for _ in $(seq 1 200); do
  kill -0 "$keeper" 2>/dev/null || break
  sleep 0.05
done
if kill -0 "$keeper" 2>/dev/null; then echo 'the session keeper outlived Connect' >&2; exit 1; fi
test ! -e "${CONNECT_ROOT}/.trackmania-mac-connect-session"
busy_status=0
tm2020 "$PYTHON" -c 'import sys; sys.path.insert(0, sys.argv[1]); from trackmania_mac.guard import operation_guard as g; sys.exit(0 if g.busy(sys.argv[2]) else 3)' \
  "${PROJECT_DIR}/src/python" "$CONNECT_PREFIX" || busy_status=$?
test "$busy_status" = 3
grep -Fq 'Ubisoft Connect session (launch) pid' "$CONNECT_LOG"
grep -Fq 'Ubisoft Connect session ended' "$CONNECT_LOG"
grep -Fxq "server=<-w> prefix=${CONNECT_PREFIX}" "$CALL_LOG"
grep -Fxq 'locks=none' "$CALL_LOG"
grep -Fxq 'server-locks=none' "$CALL_LOG"
if grep -vFxq -e 'locks=none' -e 'server-locks=none' < <(grep -E '^locks=|^server-locks=' "$CALL_LOG"); then
  echo 'a Wine process of the Connect session held a lock' >&2; exit 1
fi
if grep -vFxq 'fastpaths=,,,' < <(grep '^fastpaths=' "$CALL_LOG"); then
  echo 'a Connect title ran with the older titles Wine off-switches' >&2; exit 1
fi
# With the session over, Play starts a new one instead of forwarding. The
# Openplanet choice in the environment is install's alone: with the recorded
# choice off, Play does not touch Openplanet even when it says on.
printf 'off\n' >"${CONNECT_ROOT}/.trackmania-mac-openplanet-choice"
rm -f "${CONNECT_TEST_DIR}/release"
play_output="$(TRACKMANIA_MAC_OPENPLANET=on tm2020 "$cli" play 2>&1)"
grep -Fq 'Started Ubisoft Connect' <<<"$play_output"
# (With the choice on, this Play says "Openplanet was not updated: the game is
# not installed yet", as the first Play above checks.)
if grep -Eq 'Openplanet was not updated|Downloading Openplanet|Openplanet [0-9.]+ is current|Could not check for Openplanet|without the Openplanet update' <<<"$play_output"; then
  printf 'Play acted on Openplanet with the recorded choice off:\n%s\n' "$play_output" >&2; exit 1
fi
touch "${CONNECT_TEST_DIR}/release"
for _ in $(seq 1 200); do
  test -e "${CONNECT_ROOT}/.trackmania-mac-connect-session" || break
  sleep 0.05
done
test ! -e "${CONNECT_ROOT}/.trackmania-mac-connect-session"
openplanet_said_on() { TRACKMANIA_MAC_OPENPLANET=on tm2020 "$cli" openplanet; }
expect_refusal 'Openplanet is off. Choose Install or Repair and tick Openplanet to turn it on.' openplanet_said_on

echo "CLI tests passed"
