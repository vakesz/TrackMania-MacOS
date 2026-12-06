#!/bin/bash
# Check that Wine 0019 starts a program and its child through their app bundles
# in WINE_APP_BUNDLES (so the Dock shows the bundle's name), for 32-bit and 64-bit
# programs, and that a bundle whose loader is a different file is never used.
set -euo pipefail
SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/../../../.." && pwd)"
# shellcheck source=src/shell/lib/common.sh
. "${PROJECT_DIR}/src/shell/lib/common.sh"

check_python
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  have "$compiler" || die "Missing $compiler. Install mingw-w64 to build smoke probes."
done
wine_bin="$(wine_binary)" || die "Wine is not installed."
test -f "${TRACKMANIA_MAC_PREFIX}/system.reg" || die "Wine prefix is missing. Run make install first."
loader_dir="$(dirname -- "$wine_bin")/../lib/wine/x86_64-unix"
test -x "${loader_dir}/wine" || die "Wine loader is missing: ${loader_dir}/wine"
loader="$(CDPATH='' cd -P -- "$loader_dir" && pwd -P)/wine"
configure_translation
probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/trackmania-mac-app-bundles.XXXXXX")"
trap 'rm -rf "$probe_dir"' EXIT

# "parent" starts dockchild.exe from its own folder, with a command line that
# does not name it, and waits for it; otherwise sleep long enough to be seen.
cat >"${probe_dir}/dock-name.c" <<'EOF'
#include <windows.h>
#include <string.h>

int main( int argc, char **argv )
{
    char path[MAX_PATH], command[] = "not-the-image child", *slash;
    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    DWORD code = 1;

    memset( &si, 0, sizeof(si) );
    si.cb = sizeof(si);

    if (argc < 2 || strcmp( argv[1], "parent" ))
    {
        Sleep( 8000 );
        return 0;
    }
    if (!GetModuleFileNameA( NULL, path, sizeof(path) ) || !(slash = strrchr( path, '\\' ))) return 2;
    if (slash + sizeof("dockchild.exe") > path + sizeof(path)) return 2;
    strcpy( slash + 1, "dockchild.exe" );
    if (!CreateProcessA( path, command, NULL, NULL, FALSE, 0, NULL, NULL, &si, &pi )) return 3;
    WaitForSingleObject( pi.hProcess, INFINITE );
    GetExitCodeProcess( pi.hProcess, &code );
    return code ? 4 : 0;
}
EOF

# make_bundle DIR NAME LOADER: DIR/NAME.app/Contents/MacOS/wine -> LOADER.
make_bundle() {
  mkdir -p "$1/$2.app/Contents/MacOS"
  ln -s "$3" "$1/$2.app/Contents/MacOS/wine"
}

# run_watched DIR COMMAND...: run COMMAND (not a shell function) with
# WINE_APP_BUNDLES=DIR and the project's PYTHONPATH, print the
# path under DIR of every process started from inside DIR (the exec path the
# kernel recorded, which is what the Dock reads), and exit with its status.
run_watched() {
  local dir="$1"
  shift
  WINE_APP_BUNDLES="$dir" trackmania_mac_python - "$dir" "$@" <<'PY'
import ctypes
import subprocess
import sys
import time

root = sys.argv[1] + "/"
libc = ctypes.CDLL(None)


def exec_path(pid):
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(1 << 18)
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0):
        return ""
    return buf.raw[4 : size.value].split(b"\0", 1)[0].decode(errors="replace")


seen = set()
process = subprocess.Popen(sys.argv[2:], stdin=subprocess.DEVNULL, stdout=sys.stderr)
while process.poll() is None:
    pids = subprocess.run(["ps", "-x", "-o", "pid="], capture_output=True, text=True).stdout
    for pid in pids.split():
        path = exec_path(int(pid))
        if path.startswith(root):
            seen.add(path[len(root) :])
    time.sleep(0.2)
print("\n".join(sorted(seen)))
sys.exit(process.returncode)
PY
}

expect='Child.app/Contents/MacOS/wine
Parent.app/Contents/MacOS/wine'
for architecture in i686 x86_64; do
  compiler="${architecture}-w64-mingw32-gcc"
  mkdir -p "${probe_dir}/${architecture}"
  "$compiler" -O2 -Wall -Wextra -Werror "${probe_dir}/dock-name.c" -o "${probe_dir}/${architecture}/DockParent.exe"
  cp "${probe_dir}/${architecture}/DockParent.exe" "${probe_dir}/${architecture}/dockchild.exe"

  bundles="${probe_dir}/bundles-${architecture}"
  mkdir -p "$bundles"
  make_bundle "$bundles" Parent "$loader"
  make_bundle "$bundles" Child "$loader"
  ln -s Parent.app "${bundles}/dockparent.exe"
  ln -s Child.app "${bundles}/dockchild.exe"
  say "Testing $architecture parent and child through their bundles"
  seen="$(run_watched "$bundles" "$TRACKMANIA_MAC_PYTHON" -m trackmania_mac.probes.probe_runner 60 \
    env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all \
    "$wine_bin" "${probe_dir}/${architecture}/DockParent.exe" parent)" ||
    die "The $architecture probe failed through its bundles."
  test "$seen" = "$expect" ||
    die "The $architecture probe was not started through both bundles. Seen: ${seen:-nothing}"

  stale="${probe_dir}/stale-${architecture}"
  mkdir -p "$stale"
  make_bundle "$stale" Stale "$wine_bin"
  ln -s Stale.app "${stale}/dockparent.exe"
  ln -s Stale.app "${stale}/dockchild.exe"
  say "Testing $architecture with a bundle for a different loader"
  seen="$(run_watched "$stale" "$TRACKMANIA_MAC_PYTHON" -m trackmania_mac.probes.probe_runner 60 \
    env WINEPREFIX="$TRACKMANIA_MAC_PREFIX" WINEDEBUG=-all \
    "$wine_bin" "${probe_dir}/${architecture}/DockParent.exe" parent)" ||
    die "The $architecture probe failed next to a stale bundle."
  test -z "$seen" || die "The $architecture probe used a bundle for a different loader: $seen"
done
say 'App bundle names work.'
