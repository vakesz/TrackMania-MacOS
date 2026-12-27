"""Title registry: one authoritative loader for hub, install and doctor paths.

Every field checked here travels inside config/titles/*.json, which ships
unchanged inside the installed launcher payload. Validation is deliberately
strict: an inconsistent registry entry is an operator error, not a hub quirk.

The shell flows read the same data through one process:
`python -m trackmania_mac.hub.registry export [TITLE]` prints shell-quoted assignments
for the title (TRACKMANIA_MAC_TITLE_*) and the release pins (config/pins.json), so a
shell process pays a single interpreter start for everything.

Download integrity is guaranteed by the pinned SHA-256, not by the transport:
an http:// source_url is accepted only because the installer is rejected when
its digest differs from source_sha256. On a disk-image title, source_url,
source_sha256 and source_size pin a copy of the disc image that import can
download (the source-download component); they go together and must be https.
On an archive title source_sha256 and source_size pin the game archive, a zip
read in place and refused unless its size and SHA-256 match; an optional https
source_url names a copy import can download (source-download) instead of the
one the player chooses.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import shlex
import sys
import typing
import unicodedata
import urllib.parse

from trackmania_mac.install import modloader


ONLINE_INSTALLERS = ("online", "online-retail", "online-trial")
# A title installed from a game archive the player downloaded themselves: a zip
# pinned by source_sha256 and source_size and unpacked through
# trackmania_mac.install.game_archive (source_archive).
ARCHIVE_INSTALLER = "archive"
# A title whose game Ubisoft Connect downloads and updates: install sets up
# Connect in the prefix, and Connect, not this project, installs the game
# (trackmania_mac.install.connect). Nothing about the game is pinned.
CONNECT_INSTALLER = "ubisoft-connect"
INSTALLERS = frozenset(
    ONLINE_INSTALLERS + ("steam-copy", "disk-image", ARCHIVE_INSTALLER, CONNECT_INSTALLER)
)
# Installer kinds whose game files come from the player through the import
# action: a retail setup (disk-image) or a game archive (archive).
IMPORT_INSTALLERS = ("disk-image", ARCHIVE_INSTALLER)
# Installer kinds whose flow runs pinned official updates, an overlay and the
# NX_COMPAT step after the base setup: the direct download (install) and a
# retail setup (import).
UPDATE_INSTALLERS = ("online", "disk-image")
# The installer kinds each layer after the base setup is allowed for. An archive
# import sets the NX_COMPAT flag and seeds the settings file after unpacking,
# but has no overlay.
_LAYER_INSTALLERS = {
    "overlay": UPDATE_INSTALLERS,
    "nx_compat": UPDATE_INSTALLERS + (ARCHIVE_INSTALLER,),
    "game_system_config": UPDATE_INSTALLERS + (ARCHIVE_INSTALLER,),
}
# tmf-classic: 32-bit programs only, so DirectX setup leaves out its 64-bit half
# (install/directx.sh). Turbo and Trackmania (2020) are 64-bit.
ENGINES = frozenset({"tmf-classic", "maniaplanet", "turbo", "ubiservices"})
# supported: developed and checked against. provisional: installs, not yet
# qualified under Wine. unsupported: listed, not expected to run yet.
STATUSES = frozenset({"supported", "provisional", "unsupported"})
# The Forever-engine executable. ModLoader's program and the runtime's
# Default.SystemConfig.Gbx both belong to it, so it decides those components.
FOREVER_EXE = "TmForever.exe"
# Optional install components a title can have; Title.components derives them.
COMPONENTS = (
    "competition-patch",
    "openal",
    "system-config",
    "source-patch",
    "updates",
    "overlay",
    "nx-compat",
    "game-exe-patch",
    "game-saves",
    "game-system-config",
    "track-pack",
    "source-download",
    "ubisoft-connect",
    "openplanet",
    "wine-fast-paths",
)
# Fields a ubisoft-connect title must not carry: Connect installs and updates
# the game, so nothing about its files is pinned, patched or seeded here.
_CONNECT_FORBIDDEN = (
    "source_interactive",
    "source_patch",
    "source_archive",
    "updates",
    "overlay",
    "nx_compat",
    "game_exe_patch",
    "game_save_dirs",
    "game_system_config",
    "track_pack",
    "installer_note",
    "game_version",
    "game_exe_sha256",
    "creative_openal_sha256",
    "cd_key_in_nadeo_ini",
    "cd_key_in_system_config",
    "cd_key_help_url",
)
# The hub's name for the title's launcher is a short button label ("Open <label>").
_LAUNCHER_LABEL_MAX = 30
_INSTALL_NOTICE_MAX = 600
_GAME_ID_MAX = 9_999_999
# Settings-file formats install can seed into a game folder
# (trackmania_mac.install.system_config). text-2006: the text GBX that
# TrackMania Nations ESWC reads as Default.SystemConfig.Gbx.
SYSTEM_CONFIG_FORMATS = ("text-2006",)


class _Field(typing.NamedTuple):
    """One registry key: its value kind and whether the entry must carry it."""

    name: str
    kind: str
    required: bool


# Every key a title entry may carry, in Title order. Unknown keys are rejected,
# so a misspelt field fails loudly instead of silently taking its default.
_FIELDS: tuple[_Field, ...] = (
    _Field("id", "text", True),
    _Field("name", "text", True),
    _Field("short_name", "name", True),
    _Field("engine", "text", True),
    _Field("installer", "text", True),
    _Field("status", "text", True),
    # First release, YYYY-MM-DD. Titles are listed oldest first.
    _Field("release_date", "date", True),
    # Where releases before the shared data folder kept this title, relative
    # to ~/Games. Only the migration reads it; new paths come from the id.
    _Field("legacy_prefix_subdir", "subpath", False),
    _Field("app_name", "name", True),
    # What the hub's button that opens the title's own launcher names it
    # ("Open <label>"); default "Launcher".
    _Field("launcher_label", "label", False),
    _Field("bundle_id_game", "bundle", True),
    # The identifier an earlier release gave this title's Game app; still
    # recognised as ours, and replaced by the current one when the app is rewritten.
    _Field("legacy_bundle_id_game", "bundle", False),
    # The separate Settings app earlier releases installed: its registry name and
    # every identifier it carried. Only the cleanup that removes it reads them.
    _Field("legacy_settings_app_name", "name", False),
    _Field("legacy_bundle_ids_settings", "bundles", False),
    _Field("game_dir_name", "name", True),
    _Field("game_exe", "name", True),
    _Field("launcher_exe", "name", True),
    _Field("user_subdir", "name", True),
    _Field("save_dirs", "names", True),
    _Field("needs_tmloader", "bool", True),
    # False when the executable's own icon is unusable (TrackMania Original: a white
    # logo on transparency): the hub and apps then use assets/titles/<id>. Default true.
    _Field("game_icon", "bool", False),
    # Ubisoft Connect's product id: the uplay://launch/<id>/0 target and its
    # Installs\<id> registry key. Required for installer kind ubisoft-connect.
    _Field("ubisoft_game_id", "game_id", False),
    # The title offers Openplanet (installed and refreshed before Play when the
    # player chose it at install). Only for installer kind ubisoft-connect.
    _Field("openplanet", "bool", False),
    # The title runs with the runtime's newer Wine fast paths on; without it the
    # shell sets their off-switches (common.sh).
    _Field("wine_fast_paths", "bool", False),
    _Field("source_url", "url", False),
    _Field("source_sha256", "sha", False),
    _Field("source_size", "size", False),
    # The pinned setup needs a person to click through its wizard.
    _Field("source_interactive", "bool", False),
    # Byte edits to the pinned Inno Setup's header, run from a copy of the setup:
    # {header_sha256, edits: [{offset, before, after}], sha256_after}
    # (trackmania_mac.install.setup_patch).
    _Field("source_patch", "source_patch", False),
    # How an archive title's game archive is unpacked: {root, skip, ignore}. root
    # is the archive folder holding the game folder, skip the files in it never
    # unpacked, ignore the files outside it (trackmania_mac.install.game_archive).
    _Field("source_archive", "source_archive", False),
    # Official update installers, run silently in order after the base setup
    # (the pinned download, or a retail setup for disk-image titles).
    _Field("updates", "downloads", False),
    # One archive (tar or zip) unpacked over the game folder after the updates:
    # {url, sha256, size, remove, root, skip}. root is the archive folder holding
    # the game files, skip the files in it never unpacked, remove the game
    # files it makes obsolete.
    _Field("overlay", "overlay", False),
    # Game-folder files that install marks as compatible with memory protection
    # (the PE NX_COMPAT flag), so Wine does not make all memory executable.
    _Field("nx_compat", "file_names", False),
    # A patch for game_exe applied after the NX_COMPAT step: {file, sha256_before},
    # file relative to config/exe-patches; game_exe_sha256 is the hash after it
    # (trackmania_mac.install.exe_patch).
    _Field("game_exe_patch", "exe_patch", False),
    # Save folders the game writes inside its game folder, relative to it. They
    # are kept under <user_subdir> in the saves folder and linked back, so an
    # uninstall that keeps saves keeps them (trackmania_mac.install.game_saves).
    _Field("game_save_dirs", "subpaths", False),
    # A default settings file install writes into the game folder when none
    # exists: {format, file} (trackmania_mac.install.system_config).
    _Field("game_system_config", "system_config", False),
    # An optional zip of community tracks import offers to unpack into one of
    # game_save_dirs: {url, sha256, size, root, into, suffix, label}
    # (trackmania_mac.install.track_pack).
    _Field("track_pack", "track_pack", False),
    # Per-title release pins; set only where the exact build is known.
    _Field("game_version", "version", False),
    _Field("game_exe_sha256", "sha", False),
    _Field("creative_openal_sha256", "sha", False),
    _Field("requires_serial", "bool", True),
    # The hub keeps Play off until Nadeo.ini in the game folder holds a real
    # InstallKey (United Forever).
    _Field("cd_key_in_nadeo_ini", "bool", False),
    # The hub keeps Play off until the game folder's text Default.SystemConfig.Gbx
    # holds a registered key (Sunrise eXtreme; trackmania_mac.install.system_config).
    _Field("cd_key_in_system_config", "bool", False),
    # Where the hub's "CD key required" notice links to; needs a cd_key_* field.
    _Field("cd_key_help_url", "url", False),
    _Field("notes", "notes", False),
    # A note the hub shows before the import file picker (disk-image and archive titles).
    _Field("installer_note", "notes", False),
    # Text the hub shows once before the first install, and an https page with more.
    _Field("install_notice", "notes", False),
    _Field("install_notice_url", "url", False),
    # An optional related page the hub shows under the notes; both or neither.
    _Field("link_url", "url", False),
    _Field("link_label", "label", False),
)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_BUNDLE_ID = re.compile(r"^[A-Za-z0-9.-]+$")
_URL = re.compile(r"^https?://[A-Za-z0-9._~:/?#@!$&()*+,;=%\[\]-]+$")
_PIN_TEXT = re.compile(r"^[A-Za-z0-9._ ()-]+$")
# Patterns are applied with fullmatch: `$` alone would accept a trailing newline.
# A cached download's file name or a file the overlay removes: no spaces or
# glob characters, so the shell can split a list of them on spaces.
_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# The last component of a download URL: no query or fragment; percent escapes allowed.
_URL_FILE = re.compile(r"^[A-Za-z0-9._~%-]+$")
# A patch file under config/exe-patches: <title id>/<name>.json.
_EXE_PATCH_FILE = re.compile(r"^[a-z0-9-]+/[a-z0-9][a-z0-9-]*\.json$")
_HEX_OFFSET = re.compile(r"^0x[0-9a-f]{1,8}$")
_HEX_BYTES = re.compile(r"^(?:[0-9a-f]{2}){1,16}$")
_DOWNLOAD_KEYS = frozenset({"url", "sha256", "size"})
_TRACK_PACK_KEYS = frozenset({"root", "into", "suffix", "label"})
# A file-name ending such as ".Challenge.Gbx", matched ignoring case.
_SUFFIX = re.compile(r"^\.[A-Za-z0-9][A-Za-z0-9.]*$")
_LABEL_MAX = 60
_PIN_SHA_KEYS = (
    "directx_sha256",
    "tmloader_sha256",
    "tmloader_exe_sha256",
    "tmcomp_sha256",
    "tmcomp_dll_sha256",
    "coremod_sha256",
    "coremod_dll_sha256",
    "tmforever_sha256",
    "tmforever_exe_sha256",
    "openal_soft_sha256",
    "openal_soft_dll_sha256",
)
_PIN_TEXT_KEYS = (
    "directx_version",
    "tmloader_bundle_version",
    "tmcomp_version",
    "coremod_version",
    "tmforever_version",
    "openal_soft_version",
)
_PIN_URL_KEYS = (
    "directx_url",
    "tmloader_url",
    "tmcomp_url",
    "coremod_url",
    "tmforever_url",
    "openal_soft_url",
)


class RegistryError(Exception):
    """A title registry entry is missing, malformed or inconsistent."""


class Download(typing.NamedTuple):
    """One pinned extra download: an update installer or an overlay archive."""

    url: str
    sha256: str
    size: int


class Overlay(typing.NamedTuple):
    """An archive unpacked over the game folder, and the files it makes obsolete.

    root holds the archive folders the game files are in (empty for the top):
    each entry is taken relative to the one folder that holds it. skip lists the
    files, relative to the roots, that are never unpacked, and label an optional
    badge the hub shows for what the overlay adds."""

    url: str
    sha256: str
    size: int
    remove: tuple[str, ...]
    root: str = ""
    skip: tuple[str, ...] = ()
    label: str = ""


class SourceArchive(typing.NamedTuple):
    """How an archive title's game archive is unpacked into the game folder.

    root is the archive folder that holds the game files, skip the files in it
    (relative to root) that are checked but never unpacked, and ignore the
    files outside root (full archive paths) that are checked and left out."""

    root: str
    skip: tuple[str, ...] = ()
    ignore: tuple[str, ...] = ()


class TrackPack(typing.NamedTuple):
    """A zip of community tracks unpacked into one of the title's save folders.

    root is the archive folder holding the tracks, into the game_save_dirs entry
    they go to, suffix the file-name ending (any case) of the files unpacked,
    and label how the hub names the pack."""

    url: str
    sha256: str
    size: int
    root: str
    into: str
    suffix: str
    label: str


class GameSystemConfig(typing.NamedTuple):
    """A settings file seeded into the game folder: its format and plain file name."""

    format: str
    file: str


class GameExePatch(typing.NamedTuple):
    """A patch file for the game executable and the executable's SHA-256 before it."""

    file: str
    sha256_before: str


class SetupEdit(typing.NamedTuple):
    """Bytes at an offset of the setup's decompressed header, before and after the edit."""

    offset: int
    before: bytes
    after: bytes


class SourcePatch(typing.NamedTuple):
    """Edits to the pinned setup's header, the header's SHA-256 before them and the
    SHA-256 of the modified setup they give.

    setup_sha256 and setup_size pin the retail setup a disk-image title's patch
    is for (an online title's setup is its source_sha256); None otherwise."""

    header_sha256: str
    edits: tuple[SetupEdit, ...]
    sha256_after: str
    setup_sha256: str | None = None
    setup_size: int | None = None


class Title(typing.NamedTuple):
    id: str
    name: str
    short_name: str
    engine: str
    installer: str
    status: str
    release_date: str
    legacy_prefix_subdir: str | None
    app_name: str
    launcher_label: str | None
    bundle_id_game: str
    legacy_bundle_id_game: str | None
    legacy_settings_app_name: str | None
    legacy_bundle_ids_settings: tuple[str, ...]
    game_dir_name: str
    game_exe: str
    launcher_exe: str
    user_subdir: str
    save_dirs: tuple[str, ...]
    needs_tmloader: bool
    game_icon: bool
    ubisoft_game_id: int | None
    openplanet: bool | None
    wine_fast_paths: bool | None
    source_url: str | None
    source_sha256: str | None
    source_size: int | None
    source_interactive: bool | None
    source_patch: SourcePatch | None
    source_archive: SourceArchive | None
    updates: tuple[Download, ...]
    overlay: Overlay | None
    nx_compat: tuple[str, ...]
    game_exe_patch: GameExePatch | None
    game_save_dirs: tuple[str, ...]
    game_system_config: GameSystemConfig | None
    track_pack: TrackPack | None
    game_version: str | None
    game_exe_sha256: str | None
    creative_openal_sha256: str | None
    requires_serial: bool
    cd_key_in_nadeo_ini: bool | None
    cd_key_in_system_config: bool | None
    cd_key_help_url: str | None
    notes: str
    installer_note: str
    install_notice: str
    install_notice_url: str | None
    link_url: str | None
    link_label: str | None

    @property
    def prefix_marker(self) -> str:
        """Ownership text in the prefix's ownership marker; derived, never configured."""
        return f"{self.id}:1"

    @property
    def components(self) -> tuple[str, ...]:
        """Optional install components, derived from registry facts, in COMPONENTS order.

        competition-patch: the title runs through ModLoader (needs_tmloader).
        openal: its release ships a pinned Creative OpenAL32.dll to replace.
        system-config: it reads the runtime's Forever-format Default.SystemConfig.Gbx.
        source-patch: install runs a modified copy of the pinned setup (source_patch).
        updates: official update installers run after the base setup (updates).
        overlay: an archive is unpacked over the game folder (overlay).
        nx-compat: install sets the NX_COMPAT flag on some game files (nx_compat).
        game-exe-patch: install patches the game executable (game_exe_patch).
        game-saves: save folders in the game folder live in the saves folder (game_save_dirs).
        game-system-config: install seeds a settings file in the game folder (game_system_config).
        track-pack: import can unpack community tracks into a save folder (track_pack).
        source-download: import can download its source, the disc image or game
        archive (source_url on a disk-image or archive title).
        ubisoft-connect: install sets up Ubisoft Connect, which installs the game
        (installer kind ubisoft-connect).
        openplanet: the title offers Openplanet, installed before Play when the
        player chose it (openplanet).
        wine-fast-paths: the runtime's newer Wine fast paths stay on (wine_fast_paths).
        """
        present = {
            "competition-patch": self.needs_tmloader,
            "openal": bool(self.creative_openal_sha256),
            "system-config": self.game_exe == FOREVER_EXE,
            "source-patch": self.source_patch is not None,
            "updates": bool(self.updates),
            "overlay": self.overlay is not None,
            "nx-compat": bool(self.nx_compat),
            "game-exe-patch": self.game_exe_patch is not None,
            "game-saves": bool(self.game_save_dirs),
            "game-system-config": self.game_system_config is not None,
            "track-pack": self.track_pack is not None,
            "source-download": self.installer in IMPORT_INSTALLERS and bool(self.source_url),
            "ubisoft-connect": self.installer == CONNECT_INSTALLER,
            "openplanet": bool(self.openplanet),
            "wine-fast-paths": bool(self.wine_fast_paths),
        }
        return tuple(name for name in COMPONENTS if present[name])

    @property
    def extra_downloads(self) -> tuple[Download, ...]:
        """The pinned downloads besides the installer: updates first, then the overlay."""
        extras = list(self.updates)
        if self.overlay is not None:
            extras.append(Download(self.overlay.url, self.overlay.sha256, self.overlay.size))
        return tuple(extras)

    @property
    def download_size(self) -> int | None:
        """Bytes of every pinned download, or None while the installer size is unknown
        or the title downloads nothing (a retail disc without updates, or a game
        archive the player brings). Without a source_url, source_size pins a file
        the player chooses, which is not a download."""
        if self.source_url and self.source_size is None:
            return None
        installer = (self.source_size or 0) if self.source_url else 0
        total = installer + sum(extra.size for extra in self.extra_downloads)
        return total or None

    @property
    def downloads(self) -> bool:
        """True when the title installs from its official download (install, not import).

        A disk-image or archive title may pin a copy of its source too
        (source-download), but it still installs through import."""
        return self.installer in ONLINE_INSTALLERS


def project_dir() -> pathlib.Path:
    # src/python/trackmania_mac/hub/registry.py -> project root, in checkout and in the
    # installed launcher payload alike.
    return pathlib.Path(__file__).resolve().parents[4]


def titles_dir() -> pathlib.Path:
    """The registry directory; TRACKMANIA_MAC_TITLES_DIR overrides it for every consumer."""
    override = os.environ.get("TRACKMANIA_MAC_TITLES_DIR")
    return pathlib.Path(override) if override else project_dir() / "config" / "titles"


def exe_patches_dir() -> pathlib.Path:
    """Where game_exe_patch files live. Never follows TRACKMANIA_MAC_TITLES_DIR, so a
    registry override cannot point install at patch files elsewhere."""
    return project_dir() / "config" / "exe-patches"


def _plain_name(value: str) -> bool:
    """One path component with no traversal, home expansion or control bytes."""
    return (
        bool(value)
        and value not in (".", "..")
        and not value.startswith("~")
        and not any(char in "/\\" or ord(char) < 32 or ord(char) == 127 for char in value)
    )


def _iso_date(value: str) -> bool:
    """True for a real calendar date written as YYYY-MM-DD."""
    if not _DATE.fullmatch(value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def url_file_name(url: str) -> str:
    """The cache file name of a download: the last component of its URL,
    percent-decoded, with each run of other characters than letters, digits,
    `.`, `_` and `-` replaced by `-` (so `A%20B.zip` is cached as `A-B.zip`).

    This is the only place the rule lives: the shell receives the names
    (TRACKMANIA_MAC_TITLE_*_FILE) instead of deriving them from the URLs."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", urllib.parse.unquote(url.rsplit("/", 1)[-1]))


def _check_download(value: object, name: str, path: pathlib.Path, extra=frozenset()) -> dict:
    """A download object's keys and pins; returns it for the caller's own keys."""
    if not isinstance(value, dict) or not _DOWNLOAD_KEYS <= set(value):
        raise RegistryError(f"{path}: {name} needs url, sha256 and size")
    unknown = sorted(str(key) for key in value if key not in _DOWNLOAD_KEYS | extra)
    if unknown:
        raise RegistryError(f"{path}: {name} has unknown keys: {', '.join(unknown)}")
    url, sha, size = value["url"], value["sha256"], value["size"]
    if not isinstance(url, str) or not url.startswith("https://") or not _URL.fullmatch(url):
        raise RegistryError(f"{path}: {name} url must be an absolute https URL")
    if not _URL_FILE.fullmatch(url.rsplit("/", 1)[-1]) or not _FILE_NAME.fullmatch(
        url_file_name(url)
    ):
        raise RegistryError(f"{path}: {name} url must end in a plain file name")
    if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
        raise RegistryError(f"{path}: {name} sha256 must be a lowercase hex SHA-256")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise RegistryError(f"{path}: {name} size must be a positive integer")
    return value


def _archive_path(value: object) -> bool:
    """A relative archive path whose parts are plain names without outer spaces."""
    return isinstance(value, str) and all(
        _plain_name(part) and part == part.strip() for part in value.split("/")
    )


def _check_skip(value: object, name: str, path: pathlib.Path) -> tuple[str, ...]:
    """Files relative to an archive's roots that are checked but never unpacked."""
    # Parts are plain file names (no spaces), so the shell splits the list on spaces.
    if not isinstance(value, list) or not all(
        isinstance(entry, str) and all(_FILE_NAME.fullmatch(part) for part in entry.split("/"))
        for entry in value
    ):
        raise RegistryError(f"{path}: {name} skip must be a list of relative file paths")
    if len({entry.casefold() for entry in value}) != len(value):
        raise RegistryError(f"{path}: {name} skip lists a file twice")
    return tuple(value)


def _check_source_archive(value: object, name: str, path: pathlib.Path) -> SourceArchive:
    """{root, skip, ignore}: the game folder in the archive, files in it left out,
    and files outside it left out."""
    if not isinstance(value, dict) or "root" not in value:
        raise RegistryError(f"{path}: {name} needs root")
    unknown = sorted(str(key) for key in value if key not in ("root", "skip", "ignore"))
    if unknown:
        raise RegistryError(f"{path}: {name} has unknown keys: {', '.join(unknown)}")
    root = value["root"]
    if not root or not _archive_path(root):
        raise RegistryError(f"{path}: {name} root must be a relative folder path")
    skip = _check_skip(value.get("skip", []), name, path)
    ignore = value.get("ignore", [])
    if not isinstance(ignore, list) or not all(_archive_path(entry) for entry in ignore):
        raise RegistryError(f"{path}: {name} ignore must be a list of archive file paths")
    folded_root = _fold_parts(root)
    for entry in ignore:
        folded = _fold_parts(entry)
        if folded[: len(folded_root)] == folded_root:
            raise RegistryError(f"{path}: {name} ignore must lie outside root: {entry}")
        if folded_root[: len(folded)] == folded:
            raise RegistryError(
                f"{path}: {name} ignore must be a file path, not a folder above root: {entry}"
            )
    if len({_fold_parts(entry) for entry in ignore}) != len(ignore):
        raise RegistryError(f"{path}: {name} ignore lists a file twice")
    return SourceArchive(root, skip, tuple(ignore))


def _fold_parts(relative: str) -> tuple[str, ...]:
    # APFS compares names case- and normalization-insensitively.
    return tuple(unicodedata.normalize("NFD", part).casefold() for part in relative.split("/"))


def _check_subpaths(value: object, name: str, path: pathlib.Path) -> tuple[str, ...]:
    """A non-empty list of relative folder paths, none equal to or inside another."""
    if not isinstance(value, list) or not value:
        raise RegistryError(f"{path}: {name} must be a non-empty list of relative folder paths")
    for item in value:
        if not isinstance(item, str) or not all(
            _plain_name(part) and part == part.strip() for part in item.split("/")
        ):
            raise RegistryError(f"{path}: {name} must be a list of relative folder paths")
    folded = [_fold_parts(item) for item in value]
    for index, left in enumerate(folded):
        for right in folded[index + 1 :]:
            shorter = min(len(left), len(right))
            if left[:shorter] == right[:shorter]:
                raise RegistryError(f"{path}: {name} lists a folder twice or one inside another")
    return tuple(value)


def _check_source_patch(value: object, name: str, path: pathlib.Path) -> SourcePatch:
    """Byte edits at distinct, non-overlapping offsets, each changing its bytes."""
    keys = {"header_sha256", "edits", "sha256_after"}
    setup_keys = {"setup_sha256", "setup_size"}
    if not isinstance(value, dict) or set(value) not in (keys, keys | setup_keys):
        raise RegistryError(
            f"{path}: {name} needs exactly header_sha256, edits and sha256_after, "
            "and for a retail setup also setup_sha256 and setup_size"
        )
    for key in ("header_sha256", "sha256_after", "setup_sha256"):
        if key in value and (not isinstance(value[key], str) or not _SHA256.fullmatch(value[key])):
            raise RegistryError(f"{path}: {name} {key} must be a lowercase hex SHA-256")
    setup_size = value.get("setup_size")
    if "setup_size" in value and (
        not isinstance(setup_size, int) or isinstance(setup_size, bool) or setup_size <= 0
    ):
        raise RegistryError(f"{path}: {name} setup_size must be a positive integer")
    entries = value["edits"]
    if not isinstance(entries, list) or not entries:
        raise RegistryError(f"{path}: {name} edits must be a non-empty list")
    edits = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"offset", "before", "after"}:
            raise RegistryError(f"{path}: {name} edits need exactly offset, before and after")
        offset, before, after = entry["offset"], entry["before"], entry["after"]
        if not isinstance(offset, str) or not _HEX_OFFSET.fullmatch(offset):
            raise RegistryError(f"{path}: {name} offset must be lowercase hex like 0x3aed9")
        if not all(
            isinstance(item, str) and _HEX_BYTES.fullmatch(item) for item in (before, after)
        ):
            raise RegistryError(f"{path}: {name} before and after must be lowercase hex bytes")
        if len(before) != len(after) or before == after:
            raise RegistryError(f"{path}: {name} after must change as many bytes as before holds")
        edits.append(SetupEdit(int(offset, 16), bytes.fromhex(before), bytes.fromhex(after)))
    edits.sort()
    for left, right in zip(edits, edits[1:], strict=False):
        if left.offset + len(left.before) > right.offset:
            raise RegistryError(f"{path}: {name} edits must not overlap")
    return SourcePatch(
        value["header_sha256"],
        tuple(edits),
        value["sha256_after"],
        value.get("setup_sha256"),
        setup_size,
    )


def _check_label(value: object, name: str, path: pathlib.Path) -> str:
    """A non-empty one-line label of at most _LABEL_MAX characters."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _LABEL_MAX
        or value != value.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise RegistryError(f"{path}: {name} must be one line of at most {_LABEL_MAX} characters")
    return value


def _check_track_pack(value: object, name: str, path: pathlib.Path) -> TrackPack:
    """A download with a root folder, a target save folder, a suffix and a label."""
    item = _check_download(value, name, path, _TRACK_PACK_KEYS)
    missing = sorted(_TRACK_PACK_KEYS - set(item))
    if missing:
        raise RegistryError(f"{path}: {name} needs {', '.join(missing)}")
    for key in ("root", "into"):
        entry = item[key]
        if not isinstance(entry, str) or not all(
            _plain_name(part) and part == part.strip() for part in entry.split("/")
        ):
            raise RegistryError(f"{path}: {name} {key} must be a relative folder path")
    suffix = item["suffix"]
    if not isinstance(suffix, str) or not _SUFFIX.fullmatch(suffix):
        raise RegistryError(f"{path}: {name} suffix must be a file-name ending like .Challenge.Gbx")
    label = _check_label(item["label"], f"{name} label", path)
    return TrackPack(
        item["url"], item["sha256"], item["size"], item["root"], item["into"], suffix, label
    )


def _check_value(field: _Field, value: object, path: pathlib.Path) -> object:
    """The validated value of one present key, or None for an empty optional one."""
    kind, name = field.kind, field.name
    if kind == "downloads":
        if not isinstance(value, list) or not value:
            raise RegistryError(f"{path}: {name} must be a non-empty list of downloads")
        return tuple(
            Download(item["url"], item["sha256"], item["size"])
            for item in (_check_download(entry, name, path) for entry in value)
        )
    if kind == "overlay":
        item = _check_download(value, name, path, frozenset({"remove", "root", "skip", "label"}))
        remove = item.get("remove", [])
        if not isinstance(remove, list) or not all(
            isinstance(entry, str) and _FILE_NAME.fullmatch(entry) for entry in remove
        ):
            raise RegistryError(f"{path}: {name} remove must be a list of plain file names")
        if len({entry.casefold() for entry in remove}) != len(remove):
            raise RegistryError(f"{path}: {name} remove lists a file twice")
        root = item.get("root", "")
        if not isinstance(root, str) or (root and not _archive_path(root)):
            raise RegistryError(f"{path}: {name} root must be a relative folder path")
        skip = _check_skip(item.get("skip", []), name, path)
        label = _check_label(item["label"], f"{name} label", path) if "label" in item else ""
        return Overlay(item["url"], item["sha256"], item["size"], tuple(remove), root, skip, label)
    if kind == "source_archive":
        return _check_source_archive(value, name, path)
    if kind == "track_pack":
        return _check_track_pack(value, name, path)
    if kind == "file_names":
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(item, str) and _FILE_NAME.fullmatch(item) for item in value)
        ):
            raise RegistryError(f"{path}: {name} must be a non-empty list of plain file names")
        if len({item.casefold() for item in value}) != len(value):
            raise RegistryError(f"{path}: {name} lists a file twice")
        return tuple(value)
    if kind == "subpaths":
        return _check_subpaths(value, name, path)
    if kind == "system_config":
        if not isinstance(value, dict) or set(value) != {"format", "file"}:
            raise RegistryError(f"{path}: {name} needs exactly format and file")
        if value["format"] not in SYSTEM_CONFIG_FORMATS:
            raise RegistryError(
                f"{path}: {name} format must be one of {', '.join(SYSTEM_CONFIG_FORMATS)}"
            )
        file = value["file"]
        if not isinstance(file, str) or not _FILE_NAME.fullmatch(file):
            raise RegistryError(f"{path}: {name} file must be a plain file name")
        return GameSystemConfig(value["format"], file)
    if kind == "exe_patch":
        if not isinstance(value, dict) or set(value) != {"file", "sha256_before"}:
            raise RegistryError(f"{path}: {name} needs exactly file and sha256_before")
        file, sha = value["file"], value["sha256_before"]
        if not isinstance(file, str) or not _EXE_PATCH_FILE.fullmatch(file):
            raise RegistryError(f"{path}: {name} file must be <title id>/<name>.json")
        if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
            raise RegistryError(f"{path}: {name} sha256_before must be a lowercase hex SHA-256")
        return GameExePatch(file, sha)
    if kind == "source_patch":
        return _check_source_patch(value, name, path)
    if kind == "game_id":
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= _GAME_ID_MAX:
            raise RegistryError(f"{path}: {name} must be an integer from 1 to {_GAME_ID_MAX}")
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            raise RegistryError(f"{path}: {name} must be true or false")
        return value
    if kind == "notes":
        if not isinstance(value, str):
            raise RegistryError(f"{path}: {name} must be text")
        return value
    if kind == "names":
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(item, str) and _plain_name(item) for item in value)
        ):
            raise RegistryError(f"{path}: {name} must be a list of plain folder names")
        return tuple(value)
    if kind == "bundles":
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(item, str) and _BUNDLE_ID.fullmatch(item) for item in value)
            or len(set(value)) != len(value)
        ):
            raise RegistryError(
                f"{path}: {name} must be a list of distinct identifiers matching [A-Za-z0-9.-]+"
            )
        return tuple(value)
    if kind == "size":
        if value is None:
            return None
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise RegistryError(f"{path}: {name} must be a positive integer or null")
        return value
    if not field.required and value in (None, ""):
        return None
    if not isinstance(value, str) or not value:
        raise RegistryError(f"{path}: {name} must be non-empty text")
    if kind == "name" and not _plain_name(value):
        raise RegistryError(f"{path}: unsafe name field {name}")
    if kind == "subpath" and not all(_plain_name(part) for part in value.split("/")):
        raise RegistryError(f"{path}: unsafe {name}")
    if kind == "bundle" and not _BUNDLE_ID.fullmatch(value):
        raise RegistryError(f"{path}: {name} must match [A-Za-z0-9.-]+")
    if kind == "url" and not _URL.fullmatch(value):
        raise RegistryError(f"{path}: {name} must be an absolute http(s) URL")
    if kind == "version" and not _PIN_TEXT.fullmatch(value):
        raise RegistryError(f"{path}: unsafe {name}")
    if kind == "sha" and not _SHA256.fullmatch(value):
        raise RegistryError(f"{path}: {name} must be a lowercase hex SHA-256")
    if kind == "label" and (
        len(value) > _LABEL_MAX
        or value != value.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise RegistryError(f"{path}: {name} must be one line of at most {_LABEL_MAX} characters")
    if kind == "date" and not _iso_date(value):
        raise RegistryError(f"{path}: {name} must be a real date as YYYY-MM-DD")
    return value


def _validate(data: object, path: pathlib.Path) -> Title:
    if not isinstance(data, dict):
        raise RegistryError(f"{path}: registry entry must be a JSON object")
    known = {field.name for field in _FIELDS}
    unknown = sorted(str(key) for key in data if key not in known)
    if unknown:
        raise RegistryError(f"{path}: unknown fields: {', '.join(unknown)}")
    missing = [field.name for field in _FIELDS if field.required and field.name not in data]
    if missing:
        raise RegistryError(f"{path}: missing fields: {', '.join(missing)}")
    values: dict[str, object] = {
        field.name: _check_value(field, data[field.name], path)
        if field.name in data
        else (
            True
            if field.name == "game_icon"
            else {
                "notes": "",
                "downloads": (),
                "file_names": (),
                "subpaths": (),
                "bundles": (),
            }.get(field.kind)
        )
        for field in _FIELDS
    }

    if values["id"] != path.stem:
        raise RegistryError(f"{path}: id does not match the file name")
    if values["engine"] not in ENGINES:
        raise RegistryError(f"{path}: unknown engine {values['engine']}")
    if values["installer"] not in INSTALLERS:
        raise RegistryError(f"{path}: unknown installer kind {values['installer']}")
    if values["status"] not in STATUSES:
        raise RegistryError(f"{path}: unknown status {values['status']}")
    if not str(values["app_name"]).endswith(".app"):
        raise RegistryError(f"{path}: app_name must end with '.app'")
    legacy_settings = values["legacy_settings_app_name"]
    if legacy_settings is not None and not str(legacy_settings).endswith(".app"):
        raise RegistryError(f"{path}: legacy_settings_app_name must end with '.app'")
    if (legacy_settings is None) != (not values["legacy_bundle_ids_settings"]):
        raise RegistryError(
            f"{path}: legacy_settings_app_name and legacy_bundle_ids_settings go together"
        )
    if values["user_subdir"] not in typing.cast(tuple, values["save_dirs"]):
        raise RegistryError(f"{path}: user_subdir must be one of save_dirs")

    url, sha, size = values["source_url"], values["source_sha256"], values["source_size"]
    if isinstance(url, str) and url.startswith("http://") and not sha:
        raise RegistryError(f"{path}: an http:// source_url requires source_sha256")
    if values["installer"] in ONLINE_INSTALLERS:
        if not url or not sha:
            raise RegistryError(
                f"{path}: online installer kinds require source_url and source_sha256"
            )
    elif values["installer"] == ARCHIVE_INSTALLER:
        # The archive's hash and size are always pinned; a source_url is a copy
        # of it that import can download (source-download).
        if not sha or not size:
            raise RegistryError(
                f"{path}: installer kind archive requires source_sha256 and source_size"
            )
    elif values["installer"] == "disk-image" and (url or sha or size):
        # A copy of the disc image import can download (source-download).
        if not (url and sha and size):
            raise RegistryError(
                f"{path}: source_url, source_sha256 and source_size go together on a disk-image title"
            )
    elif url or sha or size:
        raise RegistryError(f"{path}: installer kind {values['installer']} must not carry pins")
    if url and values["installer"] in IMPORT_INSTALLERS:
        if not str(url).startswith("https://"):
            raise RegistryError(
                f"{path}: a {values['installer']} title's source_url must be an https URL"
            )
        # Cached under the raw last part of the URL (titles.sh _cache_installer_path).
        if not _FILE_NAME.fullmatch(str(url).rsplit("/", 1)[-1]):
            raise RegistryError(
                f"{path}: a {values['installer']} title's source_url must end in a plain file name"
            )
    source_archive = typing.cast(SourceArchive | None, values["source_archive"])
    if (source_archive is not None) != (values["installer"] == ARCHIVE_INSTALLER):
        raise RegistryError(f"{path}: source_archive goes with installer kind archive")
    if values["needs_tmloader"] and values["game_exe"] != FOREVER_EXE:
        raise RegistryError(f"{path}: needs_tmloader requires game_exe {FOREVER_EXE}")
    for key_field in ("cd_key_in_nadeo_ini", "cd_key_in_system_config"):
        if values[key_field] and not values["requires_serial"]:
            raise RegistryError(f"{path}: {key_field} requires requires_serial")
    if values["cd_key_in_nadeo_ini"] and values["cd_key_in_system_config"]:
        raise RegistryError(
            f"{path}: cd_key_in_nadeo_ini and cd_key_in_system_config are exclusive"
        )
    if values["cd_key_help_url"]:
        if not (values["cd_key_in_nadeo_ini"] or values["cd_key_in_system_config"]):
            raise RegistryError(f"{path}: cd_key_help_url requires a cd_key_* field")
        if not str(values["cd_key_help_url"]).startswith("https://"):
            raise RegistryError(f"{path}: cd_key_help_url must be an https URL")
    note = values["installer_note"]
    if note:
        text = typing.cast(str, note)
        if text != text.strip() or "\n" in text or "\r" in text or len(text) > 300:
            raise RegistryError(
                f"{path}: installer_note must be one line of at most 300 characters"
            )
        if values["installer"] not in IMPORT_INSTALLERS:
            raise RegistryError(
                f"{path}: installer_note requires installer kind disk-image or archive"
            )
    notice = typing.cast(str, values["install_notice"])
    if notice and (
        notice != notice.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in notice)
        or len(notice) > _INSTALL_NOTICE_MAX
    ):
        raise RegistryError(
            f"{path}: install_notice must be one line of at most {_INSTALL_NOTICE_MAX} characters"
        )
    if values["install_notice_url"]:
        if not notice:
            raise RegistryError(f"{path}: install_notice_url requires install_notice")
        if not str(values["install_notice_url"]).startswith("https://"):
            raise RegistryError(f"{path}: install_notice_url must be an https URL")
    label = values["launcher_label"]
    if label is not None and len(str(label)) > _LAUNCHER_LABEL_MAX:
        raise RegistryError(
            f"{path}: launcher_label must be at most {_LAUNCHER_LABEL_MAX} characters"
        )
    if values["installer"] == CONNECT_INSTALLER:
        if values["ubisoft_game_id"] is None:
            raise RegistryError(
                f"{path}: installer kind {CONNECT_INSTALLER} requires ubisoft_game_id"
            )
        carried = [name for name in _CONNECT_FORBIDDEN if name in data]
        if carried:
            raise RegistryError(
                f"{path}: installer kind {CONNECT_INSTALLER} must not carry {', '.join(carried)}"
            )
        if values["needs_tmloader"] or values["requires_serial"]:
            raise RegistryError(
                f"{path}: installer kind {CONNECT_INSTALLER} requires needs_tmloader and "
                "requires_serial false"
            )
    else:
        for connect_only in ("ubisoft_game_id", "openplanet"):
            if connect_only in data:
                raise RegistryError(
                    f"{path}: {connect_only} requires installer kind {CONNECT_INSTALLER}"
                )
    if values["game_exe_sha256"] and not values["game_version"]:
        raise RegistryError(f"{path}: game_exe_sha256 requires game_version")
    # The direct "online" flow verifies the installed executable against its pin,
    # and an archive import knows from it whether the game is complete.
    if values["installer"] in ("online", ARCHIVE_INSTALLER) and not values["game_exe_sha256"]:
        raise RegistryError(
            f"{path}: installer kind {values['installer']} requires game_exe_sha256"
        )
    # Official updates also follow a retail setup (disk-image import).
    if values["updates"] and values["installer"] not in UPDATE_INSTALLERS:
        raise RegistryError(f"{path}: updates requires installer kind online or disk-image")
    # An overlay, the NX_COMPAT step and the settings seed also follow a retail
    # setup (disk-image import); an archive import runs the last two after
    # unpacking.
    for layered, allowed in _LAYER_INSTALLERS.items():
        if values[layered] and values["installer"] not in allowed:
            kinds = ", ".join(allowed[:-1]) + " or " + allowed[-1]
            raise RegistryError(f"{path}: {layered} requires installer kind {kinds}")
    # An import seeds the settings file in the steps after its updates, overlay
    # or NX_COMPAT flag (install/game.sh finish_after_overlay), so it needs one.
    if (
        values["game_system_config"]
        and values["installer"] == "disk-image"
        and not (values["updates"] or values["overlay"] or values["nx_compat"])
    ):
        raise RegistryError(
            f"{path}: game_system_config on a disk-image title requires updates, overlay or nx_compat"
        )
    # Only the direct "online" flow runs an interactive setup.
    if values["source_interactive"] and values["installer"] != "online":
        raise RegistryError(f"{path}: source_interactive requires installer kind online")
    # The executable patch runs after the NX_COMPAT step, which the direct
    # "online" flow and an archive import both end with.
    if values["game_exe_patch"] and values["installer"] not in ("online", ARCHIVE_INSTALLER):
        raise RegistryError(f"{path}: game_exe_patch requires installer kind online or archive")
    # A patched setup: the online flow's pinned download, or a known retail
    # setup an import finds (disk-image), pinned in the patch itself.
    source_patch = typing.cast(SourcePatch | None, values["source_patch"])
    if source_patch is not None:
        if values["installer"] not in UPDATE_INSTALLERS:
            raise RegistryError(
                f"{path}: source_patch requires installer kind online or disk-image"
            )
        retail = source_patch.setup_sha256 is not None
        if values["installer"] == "disk-image" and not retail:
            raise RegistryError(
                f"{path}: source_patch on a disk-image title needs setup_sha256 and setup_size"
            )
        if values["installer"] == "online" and retail:
            raise RegistryError(
                f"{path}: source_patch setup_sha256 and setup_size are for disk-image titles; "
                "an online setup is pinned by source_sha256"
            )
        if source_patch.sha256_after in (sha, source_patch.setup_sha256):
            raise RegistryError(
                f"{path}: source_patch sha256_after must differ from the setup it patches"
            )
    exe_patch = typing.cast(GameExePatch | None, values["game_exe_patch"])
    if exe_patch is not None:
        if exe_patch.file.split("/", 1)[0] != values["id"]:
            raise RegistryError(f"{path}: game_exe_patch file must be in the folder {values['id']}")
        if exe_patch.sha256_before == values["game_exe_sha256"]:
            raise RegistryError(
                f"{path}: game_exe_patch sha256_before must differ from game_exe_sha256"
            )
    if source_archive is not None:
        installed = {
            str(values["game_exe"]).casefold(),
            str(values["launcher_exe"]).casefold(),
        } | {entry.casefold() for entry in typing.cast(tuple, values["nx_compat"])}
        for entry in source_archive.skip:
            if entry.casefold() in installed:
                raise RegistryError(
                    f"{path}: source_archive skip must not list game_exe, launcher_exe "
                    f"or an nx_compat file: {entry}"
                )
    overlay = typing.cast(Overlay | None, values["overlay"])
    if overlay is not None and str(values["game_exe"]).casefold() in {
        entry.casefold() for entry in overlay.remove
    }:
        raise RegistryError(f"{path}: overlay remove must not list game_exe")
    if overlay is not None and str(values["game_exe"]).casefold() in {
        entry.casefold() for entry in overlay.skip
    }:
        raise RegistryError(f"{path}: overlay skip must not list game_exe")
    if overlay is not None and {entry.casefold() for entry in overlay.remove} & {
        entry.casefold() for entry in typing.cast(tuple, values["nx_compat"])
    }:
        raise RegistryError(f"{path}: nx_compat must not list a file the overlay removes")
    # A save folder is a folder: never a file the title installs or changes.
    # The seeded settings file is a file of its own, never one of those either.
    files = {str(values["game_exe"]), str(values["launcher_exe"])}
    files.update(typing.cast(tuple, values["nx_compat"]))
    if overlay is not None:
        files.update(overlay.remove)
    folded_files = {_fold_parts(entry)[0] for entry in files}
    system_config = typing.cast(GameSystemConfig | None, values["game_system_config"])
    if system_config is not None:
        if _fold_parts(system_config.file)[0] in folded_files:
            raise RegistryError(
                f"{path}: game_system_config file must not be a file install changes"
            )
        # An archive's own copy would carry its previous owner's settings and key,
        # and would keep the seed from being written.
        if source_archive is not None and system_config.file.casefold() not in {
            entry.casefold() for entry in source_archive.skip
        }:
            raise RegistryError(
                f"{path}: an archive title's game_system_config file must be in source_archive skip"
            )
        folded_files.add(_fold_parts(system_config.file)[0])
    for entry in typing.cast(tuple, values["game_save_dirs"]):
        if _fold_parts(entry)[0] in folded_files:
            raise RegistryError(f"{path}: game_save_dirs must not lie under a game file: {entry}")
    # Every download shares the title's cache folder, so their names must differ.
    # The installer is cached under the raw basename of its URL (titles.sh
    # _cache_installer_path), the other downloads under url_file_name.
    names = [str(url).rsplit("/", 1)[-1]] if url else []
    names += [url_file_name(extra.url) for extra in typing.cast(tuple, values["updates"])]
    if overlay is not None:
        names.append(url_file_name(overlay.url))
    track_pack = typing.cast(TrackPack | None, values["track_pack"])
    if track_pack is not None:
        names.append(url_file_name(track_pack.url))
    if len({entry.casefold() for entry in names}) != len(names):
        raise RegistryError(
            f"{path}: the installer, updates, overlay and track pack need distinct file names"
        )
    # Only import (disk-image or archive) offers the pack, and it lands in a
    # linked save folder.
    if track_pack is not None:
        if values["installer"] not in IMPORT_INSTALLERS:
            raise RegistryError(f"{path}: track_pack requires installer kind disk-image or archive")
        if track_pack.into not in typing.cast(tuple, values["game_save_dirs"]):
            raise RegistryError(f"{path}: track_pack into must be one of game_save_dirs")

    if bool(values["link_url"]) != bool(values["link_label"]):
        raise RegistryError(f"{path}: link_url and link_label go together")
    if values["link_url"] and not str(values["link_url"]).startswith("https://"):
        raise RegistryError(f"{path}: link_url must be an https URL")

    return Title(**values)  # type: ignore[arg-type]  # each value checked by kind above


def subdir_conflicts(titles: typing.Sequence[Title]) -> dict[str, str]:
    """Titles whose folders would collide with another title's, by id.

    APFS compares names case-insensitively, so ids (which name each title's
    folders) and legacy_prefix_subdir values are compared casefolded. Two
    titles may not share an id or an old root, and no old root may sit inside
    another title's old prefix or UserData folder (an old root holding other
    titles' roots is fine; the migration moves prefix and UserData folders,
    never a root).
    """
    conflicts: dict[str, str] = {}
    ids: dict[str, str] = {}
    for title in titles:
        other = ids.setdefault(title.id.casefold(), title.id)
        if other != title.id:
            conflicts[title.id] = f"id {title.id} differs only in case from {other}"
    keys = {
        title.id: tuple(part.casefold() for part in title.legacy_prefix_subdir.split("/"))
        for title in titles
        if title.legacy_prefix_subdir
    }
    names = {title.id: title.legacy_prefix_subdir for title in titles}
    for inner, inner_key in keys.items():
        for outer, outer_key in keys.items():
            if inner == outer:
                continue
            if inner_key == outer_key:
                conflicts[inner] = f"legacy_prefix_subdir {names[inner]} is also used by {outer}"
            elif inner_key[: len(outer_key) + 1] in (
                outer_key + ("prefix",),
                outer_key + ("userdata",),
            ):
                conflicts[inner] = (
                    f"legacy_prefix_subdir {names[inner]} is inside the prefix or UserData "
                    f"of {outer}"
                )
    return conflicts


def load_registry(titles_dir_path=None):
    """Load every entry with per-title containment.

    Returns (titles, schema_errors, unreadable) where titles are oldest
    release first (ties by id), schema_errors maps a file stem to its validation
    message and unreadable is a list of paths whose content could not even be
    parsed as JSON.
    """
    directory = titles_dir_path if titles_dir_path is not None else titles_dir()
    titles, schema_errors, unreadable = [], {}, []
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            unreadable.append(path)
            continue
        try:
            titles.append(_validate(data, path))
        except RegistryError as error:
            schema_errors[path.stem] = str(error)
    conflicts = subdir_conflicts(titles)
    for title in [title for title in titles if title.id in conflicts]:
        titles.remove(title)
        schema_errors[title.id] = f"{directory / (title.id + '.json')}: {conflicts[title.id]}"
    if not titles and not schema_errors and not unreadable:
        raise RegistryError(f"{directory}: the title registry is empty")
    titles.sort(key=lambda title: (title.release_date, title.id))
    return titles, schema_errors, unreadable


def load_all(titles_dir_path=None):
    titles, schema_errors, unreadable = load_registry(titles_dir_path)
    if schema_errors or unreadable:
        raise RegistryError(
            "; ".join(
                [f"{stem}: {message}" for stem, message in sorted(schema_errors.items())]
                + [f"{path.name}: not valid JSON" for path in unreadable]
            )
        )
    return titles


def get(title_id: str, titles_dir_path: pathlib.Path | None = None) -> Title:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", title_id or ""):
        raise RegistryError(f"Unknown title: {title_id!r}")
    path = (titles_dir_path if titles_dir_path is not None else titles_dir()) / f"{title_id}.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        raise RegistryError(
            f"Unknown title: {title_id}. See the registry at {path.parent}"
        ) from None
    return _validate(data, path)


def pins_path() -> pathlib.Path:
    return project_dir() / "config" / "pins.json"


def pins() -> dict[str, str]:
    """Release-frozen DirectX, TMLoader and OpenAL Soft pins from config/pins.json."""
    path = pins_path()
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        raise RegistryError(f"{path}: release pins are missing or not valid JSON") from None
    if not isinstance(data, dict):
        raise RegistryError(f"{path}: pins must be a JSON object")
    for key in _PIN_SHA_KEYS + _PIN_TEXT_KEYS + _PIN_URL_KEYS:
        value = data.get(key)
        if not isinstance(value, str) or not value:
            raise RegistryError(f"{path}: missing pin {key}")
        if key in _PIN_SHA_KEYS and not _SHA256.fullmatch(value):
            raise RegistryError(f"{path}: {key} must be a lowercase hex SHA-256")
        if key in _PIN_TEXT_KEYS and not _PIN_TEXT.fullmatch(value):
            raise RegistryError(f"{path}: unsafe pin text {key}")
        if key in _PIN_URL_KEYS and not (value.startswith("https://") and _URL.fullmatch(value)):
            raise RegistryError(f"{path}: {key} must be an https URL")
    release = {key: data[key] for key in _PIN_SHA_KEYS + _PIN_TEXT_KEYS + _PIN_URL_KEYS}
    # Each pinned ModLoader product version needs its index entry for description.yaml.
    for product in modloader.PRODUCTS:
        try:
            modloader.release(product, release)
        except KeyError as error:
            raise RegistryError(f"{path}: {error.args[0]}") from None
    return release


def _shell_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, tuple):
        return " ".join(value)
    return str(value)


def _layer_assignments(title: Title) -> list[tuple[str, str]]:
    """Updates as TRACKMANIA_MAC_TITLE_UPDATE_<n>_*, the overlay as _OVERLAY_* and the
    track pack's download as _TRACK_PACK_*; always defined.

    nx_compat is exported by the generic loop as one space-separated scalar.
    """
    pairs = [("TRACKMANIA_MAC_TITLE_UPDATE_COUNT", str(len(title.updates)))]
    for index, update in enumerate(title.updates, start=1):
        pairs += [
            (f"TRACKMANIA_MAC_TITLE_UPDATE_{index}_URL", update.url),
            (f"TRACKMANIA_MAC_TITLE_UPDATE_{index}_SHA256", update.sha256),
            (f"TRACKMANIA_MAC_TITLE_UPDATE_{index}_SIZE", str(update.size)),
            (f"TRACKMANIA_MAC_TITLE_UPDATE_{index}_FILE", url_file_name(update.url)),
        ]
    overlay = title.overlay
    pack = title.track_pack
    # File names are plain (_FILE_NAME), so the remove list splits on spaces.
    pairs += [
        ("TRACKMANIA_MAC_TITLE_OVERLAY_URL", overlay.url if overlay else ""),
        ("TRACKMANIA_MAC_TITLE_OVERLAY_SHA256", overlay.sha256 if overlay else ""),
        ("TRACKMANIA_MAC_TITLE_OVERLAY_SIZE", str(overlay.size) if overlay else ""),
        ("TRACKMANIA_MAC_TITLE_OVERLAY_REMOVE", " ".join(overlay.remove) if overlay else ""),
        ("TRACKMANIA_MAC_TITLE_OVERLAY_FILE", url_file_name(overlay.url) if overlay else ""),
        ("TRACKMANIA_MAC_TITLE_OVERLAY_ROOT", overlay.root if overlay else ""),
        ("TRACKMANIA_MAC_TITLE_OVERLAY_SKIP", " ".join(overlay.skip) if overlay else ""),
        # root, into and suffix are read by trackmania_mac.install.track_pack itself.
        ("TRACKMANIA_MAC_TITLE_TRACK_PACK_URL", pack.url if pack else ""),
        ("TRACKMANIA_MAC_TITLE_TRACK_PACK_SHA256", pack.sha256 if pack else ""),
        ("TRACKMANIA_MAC_TITLE_TRACK_PACK_SIZE", str(pack.size) if pack else ""),
        ("TRACKMANIA_MAC_TITLE_TRACK_PACK_FILE", url_file_name(pack.url) if pack else ""),
    ]
    return pairs


def shell_assignments(title: Title | None) -> list[tuple[str, str]]:
    """(NAME, value) pairs: TRACKMANIA_MAC_TITLE_* for the title, the release pins, the ModLoader layout."""
    pairs = []
    if title is not None:
        # save_dirs and game_save_dirs are omitted: names may contain spaces, so
        # a joined string is ambiguous; the shell only needs user_subdir, and
        # trackmania_mac.install.game_saves, .system_config, .exe_patch and
        # .setup_patch and .game_archive read game_save_dirs, game_system_config,
        # game_exe_patch, source_patch and source_archive themselves.
        # updates, overlay and the track pack's download are spelled out below as scalars.
        pairs = [
            (f"TRACKMANIA_MAC_TITLE_{field.upper()}", _shell_value(getattr(title, field)))
            for field in Title._fields
            if field
            not in (
                "save_dirs",
                "game_save_dirs",
                "game_system_config",
                "game_exe_patch",
                "source_patch",
                "source_archive",
                "updates",
                "overlay",
                "track_pack",
            )
        ]
        pairs.append(("TRACKMANIA_MAC_TITLE_PREFIX_MARKER", title.prefix_marker))
        pairs.append(("TRACKMANIA_MAC_TITLE_COMPONENTS", " ".join(title.components)))
        pairs += _layer_assignments(title)
    release = pins()
    pairs += [(key.upper(), value) for key, value in release.items()]
    pairs += modloader.shell_assignments(release)
    return pairs


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] != "export" or len(arguments) > 2:
        print("usage: python -m trackmania_mac.hub.registry export [TITLE]", file=sys.stderr)
        return 2
    try:
        title = get(arguments[1]) if len(arguments) == 2 else None
        pairs = shell_assignments(title)
    except RegistryError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    sys.stdout.write("".join(f"{name}={shlex.quote(value)}\n" for name, value in pairs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
