"""Names of earlier releases that installed files or a user's environment may still carry.

Recognising them lives here alone; src/shell/lib/legacy.sh holds the shell side and
src/swift/Sources/TrackManiaHub/HubLegacy.swift the hub's. tests/test_naming.py allows
these names in those three files only.
"""

from __future__ import annotations

import os
import sys
import typing

# Settings of earlier releases were named TMNF_*.
ENV_PREFIX = "TMNF_"
NEW_ENV_PREFIX = "TRACKMANIA_MAC_"
# Internal names an earlier release passed between its own processes: dropped.
INTERNAL_ENV = ("OPERATION_FD", "APP_OPERATION_FD", "MIGRATION_CHECKED", "RELOCATION_MAP")
INTERNAL_ENV_PREFIXES = ("TITLE_",)
# The CLI an installed launcher of an earlier release runs.
CLI_NAME = "tmnf"
# Folders of earlier releases under the home folder (guard/relocate.py moves them).
# Runtime, launchers and icons.
SUPPORT_DIR = ("Library", "Application Support", "TMNF")
# Downloads.
CACHE_DIR = ("Library", "Caches", "TMNF")
# Logs.
LOGS_DIR = ("Library", "Logs", "TMNF")
# Holds each title's prefix and saves, at its registry legacy_prefix_subdir.
GAMES_DIR = "Games"


def adopt_settings(
    environ: typing.MutableMapping[str, str] | None = None,
    stream: typing.TextIO | None = None,
) -> None:
    """Map each TMNF_X to TRACKMANIA_MAC_X (the new name wins), say so once, unset TMNF_X.

    The same rule as adopt_legacy_settings in src/shell/lib/legacy.sh, for Python
    entry points started without the shell. Notices go to stderr only.
    """
    environ = os.environ if environ is None else environ
    stream = sys.stderr if stream is None else stream
    for old in sorted(name for name in environ if name.startswith(ENV_PREFIX)):
        rest = old[len(ENV_PREFIX) :]
        value = environ.pop(old)
        if rest in INTERNAL_ENV or rest.startswith(INTERNAL_ENV_PREFIXES):
            continue
        new = NEW_ENV_PREFIX + rest
        if new in environ:
            print(f"warning: {old} is ignored because {new} is set.", file=stream)
        else:
            environ[new] = value
            print(f"warning: {old} is now {new}; the old name still works.", file=stream)


# Markers of earlier releases, by the name of this release's constant in
# markers.py. Readers accept them; prefix markers are kept beside the new ones,
# because a relinked launcher of an earlier release reads only these.
MARKERS = {
    "PREFIX": ".tmnf-prefix",
    "INITIALIZING": ".tmnf-initializing",
    "PROFILE_BASELINE": ".tmnf-profile-baseline",
    "DIRECTX": ".tmnf-directx-jun2010",
    "OPENAL": ".tmnf-openal",
    "APP": ".tmnf-app",
    "LAUNCHER": ".tmnf-launcher",
    # A runtime an earlier release installed; read only when deciding whether
    # an old runtime may be removed (guard/storage.py).
    "RUNTIME": ".tmnf-runtime",
}
# In a prefix of v0.1.0 to v0.3.0, which only had tmnf: ownership (empty before
# v0.3.0) and a setup that did not finish. Only guard/relocate.py reads them, to
# give such a prefix this release's marker as it moves.
FIRST_TITLE = "tmnf"  # the only one they installed
FIRST_PREFIX_MARKER = ".mactmnf-prefix"
FIRST_INITIALIZING_MARKER = ".mactmnf-initializing"
FIRST_OPERATION_LOCK_SUFFIX = ".mactmnf-operation.lock"
TOMBSTONE_INFIX = ".tmnf-removing"
RELINK_INFIX = ".tmnf-relink"
# A relinked launcher of an earlier release locks its prefix under this name,
# so every operation also takes it (operation_guard.acquire_legacy).
OPERATION_LOCK_SUFFIX = ".tmnf-operation.lock"
# Bundle identifier of the shared launcher app of the first releases.
LAUNCHER_APP_ID = "local.tmnf.launcher"
# Session line prefixes earlier releases wrote; logs and their backups still hold them.
LOG_STATE = "tmnf-state:"
LOG_MAP = "tmnf-map:"
LOG_MONITOR = "tmnf-mon:"
LOG_RUN = "tmnf-run:"
# The app wrappers' executable (CFBundleExecutable) before this release.
WRAPPER_EXECUTABLE = "TMNF"


class Port(typing.NamedTuple):
    """An install of another project that a title of this hub takes over.

    Paths are relative to the home folder, except `evidence`, relative to the
    old prefix: a prefix without it is not that project's.
    """

    title: str  # the registry id the install becomes
    root: tuple[str, ...]  # holds prefix, dxvk-cache and logs
    support: tuple[str, ...]  # holds runtime and launcher
    cache: tuple[str, ...]
    app_name: str  # in /Applications or ~/Applications
    bundle_id: str
    app_executable: str  # Contents/MacOS/<this>, a script naming the root
    app_root_variable: str  # `export NAME=<root>` in that script
    evidence: str
    dxvk_cache: str  # the game's DXVK state cache, kept beside the prefix


# Trackmania2020-MacOS (github.com/V-Roman-V/Trackmania2020-MacOS), at its
# default locations only (guard/relocate.py moves it).
PORTS = (
    Port(
        title="tm-2020",
        root=("Games", "TM2020"),
        support=("Library", "Application Support", "Trackmania2020"),
        cache=("Library", "Caches", "Trackmania2020"),
        app_name="Trackmania 2020.app",
        bundle_id="local.trackmania2020-macos.connect",
        app_executable="tm2020",
        app_root_variable="TM2020_ROOT",
        evidence="drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher/UbisoftConnect.exe",
        dxvk_cache="Trackmania.dxvk-cache",
    ),
)
# What such an install leaves that may be deleted once its prefix has moved;
# anything else is kept. Regular expressions, matched against whole names.
PORT_LOG_FILES = r"[^/]+\.log|session\.tsv"
PORT_DXVK_CACHE_FILES = r"[^/]+\.dxvk-cache"
PORT_CACHE_FILES = (
    r"UbisoftConnectInstaller\.exe(?:\.partial)?|trackmania2020-macos-[0-9.]+-runtime\.tar\.xz"
)
PORT_CACHE_FOLDERS = r"source-v[0-9.]+"
# What its install.sh unpacks into source-v<version>: the top of its repository.
PORT_SOURCE_CHILDREN = (
    ".github", ".gitignore", "bin", "config", "docs", "install.sh", "LICENSE", "licenses",
    "Makefile", "patches", "README.md", "tests", "tools", "VERSION",
)  # fmt: skip
# runtime/<version> (with bin/wine) or an unfinished runtime/<version>.partial,
# holding only what its tools/build-runtime.sh (and so its release archive) puts there.
PORT_RUNTIME_FOLDERS = r"[0-9]+(?:\.[0-9]+)*(?:\.partial)?"
PORT_RUNTIME_CHILDREN = (
    "bin", "lib", "share", "libexec", "licenses", "build-info.txt", "sources.json",
)  # fmt: skip
PORT_LAUNCHER_FOLDERS = r"launcher(?:\.partial)?"
PORT_LAUNCHER_CHILDREN = ("bin", "config", "tools", "VERSION", "LICENSE")
PORT_LAUNCHER_CONFIG = ("dxvk.conf",)
