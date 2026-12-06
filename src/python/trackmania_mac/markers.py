"""Names of the marker files, locks, tombstones and runtime files this release writes.

Each has one constant here; src/shell/lib/common.sh repeats the few the shell
writes. The names of earlier releases are in legacy.py, and readers accept both
(see managed_paths.read_marker).
"""

from __future__ import annotations

# In a Wine prefix: ownership (text "<title id>:1"), an interrupted
# initialization, the profiles before wineboot, and applied components.
PREFIX = ".trackmania-mac-prefix"
INITIALIZING = ".trackmania-mac-initializing"
PROFILE_BASELINE = ".trackmania-mac-profile-baseline"
DIRECTX = ".trackmania-mac-directx-jun2010"
OPENAL = ".trackmania-mac-openal"
# In a Wine prefix: the hub set the Mac driver's RetinaMode, so it may remove it.
RETINA = ".trackmania-mac-retina"
# In the saves folder a title's track pack fills (text: the pack's SHA-256), so a
# later import does not bring back tracks the player deleted.
TRACK_PACK = ".trackmania-mac-track-pack"
# In an app wrapper's Contents and in a launcher folder.
APP = ".trackmania-mac-app"
LAUNCHER = ".trackmania-mac-launcher"
# In a runtime built by this release. A release only ever runs a runtime of its
# own version; the earlier name is read only to remove an old runtime.
RUNTIME = ".trackmania-mac-runtime"
SESSION_EXE = "trackmania-mac-session.exe"
LICENSE = "trackmania-mac.txt"
# `.<name><infix>.<8 hex>`: an uninstall's tombstone, a link being swapped.
TOMBSTONE_INFIX = ".trackmania-mac-removing"
RELINK_INFIX = ".trackmania-mac-relink"
# Beside a prefix: `.<prefix name><suffix>`.
OPERATION_LOCK_SUFFIX = ".trackmania-mac-operation.lock"
# Prefixes of the session lines a diagnostic run adds to the play log
# (src/c/game-state.c writes the same spellings for state and map).
LOG_STATE = "trackmania-mac-state:"
LOG_MAP = "trackmania-mac-map:"
LOG_MONITOR = "trackmania-mac-mon:"
LOG_RUN = "trackmania-mac-run:"
# The app wrappers' executable (CFBundleExecutable), and so their process name.
WRAPPER_EXECUTABLE = "TrackManiaMac"
# The Ubisoft Connect idle helper in a runtime's libexec/ (src/c/connect-idle.c).
CONNECT_IDLE_EXE = "trackmania-mac-connect-idle.exe"
# In a Wine prefix: the Openplanet build installed for the current game
# executable (JSON: version, exe_size, exe_mtime_ns, exe_sha256).
OPENPLANET = ".trackmania-mac-openplanet"
# In a title root: whether the player chose Openplanet at install (text on/off).
OPENPLANET_CHOICE = ".trackmania-mac-openplanet-choice"
# In a title root: the pid of the shell holding the lock for a Connect session.
# The session is alive while that shell holds `<this>.lock` (operation_guard.keep).
CONNECT_SESSION = ".trackmania-mac-connect-session"
# In a title root: the migration copied ~/Documents folders once.
DOCUMENTS_IMPORTED = ".trackmania-mac-documents-imported"
# `.<name><infix>.<8 hex>`: a folder being copied into the saves folder.
COPY_INFIX = ".trackmania-mac-copy"
