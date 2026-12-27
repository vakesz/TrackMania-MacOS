"""Per-title uninstall: plan every path one title owns, then remove exactly those.

`plan` validates every path and describes it for the confirmation prompt;
`remove` builds the same plan in this process and deletes it. No other layer
parses a plan, so no path or app metadata can be read back as an instruction.
`preview` is the cheap read-only view the hub snapshot shows in its dialog.
`retire-settings-app` removes only the separate Settings app an earlier
release installed; install_app and relink-apps run it, as rename-apps does.

What a title owns:
- its prefix (`check_prefix` accepts it) and, only with include_saves, its
  default UserData folder, which is the prefix's Windows Documents folder.
  Keeping saves refuses a prefix whose game folder still holds files in a
  registry `game_save_dirs` folder instead of a link to the saves folder;
- its Game app wrapper, and the Settings app wrapper an earlier release
  installed beside it, only when they carry our app marker (this release's or
  an earlier one's) and this title's bundle identifier, current or earlier;
- its launcher support directory, cached installer, logs and extracted icon;
- its `app-name` file (custom app names), last of all;
- tombstones a previous, interrupted uninstall left beside any of these.

Never removed: a title root (`games/<id>` in the data folder holds its
operation lock), the runtime, shared downloads, another title's paths, or
anything outside the managed roots.

Removal renames each folder to a tombstone in its own parent first, so a
removal that stops halfway never leaves a folder that has lost its ownership
marker under its real name; the next run finds the tombstone and finishes it.
"""

from __future__ import annotations

import argparse
import errno
import os
import plistlib
import re
import secrets
import shutil
import stat
import sys
import typing
import unicodedata
from pathlib import Path

from trackmania_mac import legacy, markers
from trackmania_mac.app import names
from trackmania_mac.hub import paths as hub_paths
from trackmania_mac.hub import registry
from trackmania_mac.install import game_saves, modloader, unpinned

from . import managed_paths

if typing.TYPE_CHECKING:
    from trackmania_mac.hub.paths import TitlePaths

LEGACY_APP_ID = legacy.LAUNCHER_APP_ID
LOG_SUFFIXES = ("", ".1", ".2", ".3")
# Always matched with fullmatch: "$" would also accept a trailing newline. An
# earlier release's tombstones are recognised too and finished the same way.
TOMBSTONE = re.compile(
    rf"\.(?P<name>.+)(?:{re.escape(markers.TOMBSTONE_INFIX)}|{re.escape(legacy.TOMBSTONE_INFIX)})\.[0-9a-f]{{8}}"
)
MOUNTED = "is a mounted volume; unmount it first"
GAME_SAVES_MOVED = "saves in the game folder; moved to the saves folder before removal"
UNFINISHED_SAVES = "saves from an unfinished uninstall"
# plan exits with this status when nothing is left to remove.
NOTHING_TO_REMOVE = 3

Identity = tuple[int, int]


class Entry(typing.NamedTuple):
    # "remove", "prune" (remove only if empty), "restore" (rename back to
    # target) or "keep"
    verb: str
    kind: str
    path: Path
    reason: str = ""
    # (st_dev, st_ino) of the path and of its parent when planned; removal
    # refuses to act on anything that no longer matches.
    identity: Identity | None = None
    parent: Identity | None = None
    target: Path | None = None

    def describe(self) -> str:
        if self.verb == "keep":
            return f"{self.path} ({self.reason})"
        if self.verb == "restore":
            return f"{self.path} ({self.reason}; moved back to {self.target})"
        return str(self.path)


def _identity(info: os.stat_result) -> Identity:
    return (info.st_dev, info.st_ino)


def _planned(verb: str, kind: str, path: Path) -> Entry:
    """A removal of PATH (resolved, not a symlink) with its identity recorded.

    A path on another device than its parent is a mount point: removing it
    would empty that whole volume, so it is kept instead.
    """
    info, parent = os.lstat(path), os.lstat(path.parent)
    if info.st_dev != parent.st_dev:
        return _keep(kind, path, MOUNTED)
    return Entry(verb, kind, path, identity=_identity(info), parent=_identity(parent))


def _mount_point(path: Path) -> bool:
    try:
        return os.lstat(path).st_dev != os.lstat(path.parent).st_dev
    except OSError:
        return False


def _remove(kind: str, path: Path) -> Entry:
    return _planned("remove", kind, path)


def _keep(kind: str, path: Path, reason: str) -> Entry:
    return Entry("keep", kind, path, reason)


# Control (C0 and C1), format (bidi overrides, zero-width) and line or
# paragraph separators can all disguise or break a line of output.
_UNPRINTABLE = frozenset(("Cc", "Cf", "Zl", "Zp"))


def _printable(text: str) -> bool:
    return not any(unicodedata.category(char) in _UNPRINTABLE for char in text)


def _plain_absolute(value: str, what: str) -> Path:
    if (
        not value.startswith("/")
        or any(part in (".", "..") for part in value.split("/"))
        or not _printable(value)
    ):
        raise ValueError(f"Unsafe {what} path: {value!r}")
    return Path(value.rstrip("/") or "/")


def _owned(path: Path) -> bool:
    return os.lstat(path).st_uid == os.getuid()


def _same(left: Path, right: Path) -> bool:
    """Same file by device and inode: APFS compares names case-insensitively."""
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def load_titles() -> tuple[registry.Title, list[registry.Title]]:
    """(this title, every registry entry), from TRACKMANIA_MAC_TITLES_DIR and the shipped registry.

    Fails closed: without every title, `limits` cannot prove that a removal
    stays out of another title's files.
    """
    title_id = managed_paths._current_title()
    directories = [registry.titles_dir()]
    shipped = registry.project_dir() / "config" / "titles"
    if shipped.resolve() != directories[0].resolve():
        directories.append(shipped)
    current = None
    titles: list[registry.Title] = []
    for index, directory in enumerate(directories):
        loaded, schema_errors, unreadable = registry.load_registry(directory)
        problems = [f"{stem}: {message}" for stem, message in sorted(schema_errors.items())]
        problems += [f"{path.name}: not valid JSON" for path in unreadable]
        if problems:
            raise ValueError(
                "Fix the title registry before uninstalling: {}".format("; ".join(problems))
            )
        titles.extend(loaded)
        if index == 0:
            current = next((title for title in loaded if title.id == title_id), None)
    if current is None:
        raise ValueError(f"Unknown title: {title_id}")
    return current, titles


def title_root(title: registry.Title, home: Path) -> Path:
    return hub_paths.title_root(title.id, home)


def default_userdata(title: registry.Title, home: Path) -> Path:
    return hub_paths.default_userdata(title.id, home)


def installer_cache_path(title: registry.Title, cache: Path) -> Path | None:
    """Mirror of _cache_installer_path in src/shell/lib/titles.sh (parity-tested)."""
    if not title.source_url:
        return None
    name = title.source_url.rsplit("/", 1)[-1]
    if title.id == "tmnf":
        # The historical single-title location, directly in the shared cache.
        return cache / name
    return cache / "games" / title.id / name


def download_cache_paths(title: registry.Title, cache: Path) -> list[tuple[Path, str]]:
    """(path, role) of every pinned download: the installer, updates, overlay, track pack.

    Mirrors _cache_installer_path and _cache_download_path in
    src/shell/lib/titles.sh (parity-tested). Extra downloads always sit in
    `games/<id>`; role is installer, update, overlay, track-pack, or for a
    Ubisoft Connect title connect-installer and openplanet.
    """
    paths: list[tuple[Path, str]] = []
    installer = installer_cache_path(title, cache)
    if installer is not None:
        paths.append((installer, "installer"))
    folder = cache / "games" / title.id
    paths += [(folder / registry.url_file_name(update.url), "update") for update in title.updates]
    if title.overlay is not None:
        paths.append((folder / registry.url_file_name(title.overlay.url), "overlay"))
    if title.track_pack is not None:
        paths.append((folder / registry.url_file_name(title.track_pack.url), "track-pack"))
    if "ubisoft-connect" in title.components:
        # Unpinned vendor installers (install/unpinned.py); fixed names, deleted after use.
        paths.append((folder / unpinned.CONNECT_INSTALLER_FILE, "connect-installer"))
        if "openplanet" in title.components:
            paths.append((folder / unpinned.OPENPLANET_INSTALLER_FILE, "openplanet"))
    return paths


def shared_cache_names() -> set[str]:
    """Files directly in the cache that every title uses (see common.sh)."""
    pins = registry.pins()
    return {
        "directx_Jun2010_redist.exe",
        pins["directx_url"].rsplit("/", 1)[-1],
        "TMLoader-{}.zip".format(pins["tmloader_bundle_version"]),
        "openal-soft-{}-bin.zip".format(pins["openal_soft_version"]),
        ".app-install.lock",
    } | {modloader.archive_name(product, pins) for product in modloader.PRODUCTS}


def log_names(title_id: str) -> set[str]:
    """A title's logs (hub_paths.log_name) and their rotated backups, including
    the Ubisoft Connect session log of a Connect title."""
    actions = hub_paths.LOG_ACTIONS + (hub_paths.CONNECT_LOG_ACTION,)
    return {
        hub_paths.log_name(title_id, action) + suffix
        for action in actions
        for suffix in LOG_SUFFIXES
    }


def _chain(path: Path) -> set[Identity]:
    """Identities of PATH (if it exists) and of every existing ancestor, symlinks followed."""
    found = set()
    for candidate in (path, *path.parents):
        try:
            found.add(_identity(os.stat(candidate)))
        except (FileNotFoundError, NotADirectoryError):
            continue
    return found


class Limits:
    """Paths a removal must never equal or contain, and areas it must stay out of.

    Compared by (st_dev, st_ino), never by spelling: APFS is case-insensitive,
    so "games/tmnf" and "Games/TMNF" are the same folder.
    """

    def __init__(self, protected: typing.Sequence[Path], foreign: typing.Sequence[Path]):
        # A removal equals or contains a protected path exactly when its identity
        # is that path's own or one of its existing ancestors'.
        self.containing: dict[Identity, Path] = {}
        for path in protected:
            for identity in _chain(path):
                self.containing.setdefault(identity, path)
        self.foreign: dict[Identity, Path] = {}
        for area in foreign:
            try:
                self.foreign[_identity(os.stat(area))] = area
            except (FileNotFoundError, NotADirectoryError):
                continue  # Nothing can be inside an area that does not exist.

    def check(self, entry: Entry) -> None:
        identity = entry.identity or _identity(os.lstat(entry.path))
        if identity in self.containing:
            raise ValueError(
                f"Refusing to remove {entry.path}: it is or contains {self.containing[identity]}, which is kept"
            )
        for ancestor in _chain(entry.path.parent):
            if ancestor in self.foreign:
                raise ValueError(
                    f"Refusing to remove {entry.path}: it belongs to another title ({self.foreign[ancestor]})"
                )


def limits(
    title: registry.Title,
    titles: typing.Sequence[registry.Title],
    home: Path,
    support: Path,
    cache: Path,
    apps_dir: Path,
) -> Limits:
    data = hub_paths.data_dir(home)
    protected = [
        home,
        data,
        data / "games",
        hub_paths.saves_dir(home),
        title_root(title, home),
        support,
        support / "runtime",
        support / "launchers",
        support / "icons",
        cache,
        cache / "games",
        logs_dir(home),
        apps_dir,
    ]
    foreign = []
    # Every title has its own root and saves folder; none holds another's.
    for other in titles:
        if other.id == title.id:
            continue
        root = title_root(other, home)
        saves = default_userdata(other, home)
        protected += [root, root / "prefix", saves]
        foreign += [root, saves]
    return Limits(protected, foreign)


def logs_dir(home: Path) -> Path:
    return hub_paths.log_dir(home)


def tombstone_name(name: str) -> str:
    return f".{name}{markers.TOMBSTONE_INFIX}.{secrets.token_hex(4)}"


def has_marker(folder: Path, key: str) -> bool:
    """FOLDER carries marker KEY under this release's name or an earlier one, as a
    plain file; a symlink under either name means it is not ours."""
    names = [folder / getattr(markers, key), folder / legacy.MARKERS[key]]
    if any(path.is_symlink() for path in names):
        return False
    return any(path.is_file() for path in names)


def wrapper_executable(contents: Path) -> Path | None:
    """The executable a wrapper's Info.plist names, when it is ours and exists.

    Ours means this release's name or an earlier release's; a wrapper written
    before CFBundleExecutable was read here may lack it, and then whichever
    of the two exists counts. Never a symlink.
    """
    try:
        with (contents / "Info.plist").open("rb") as stream:
            info = plistlib.load(stream)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    named = info.get("CFBundleExecutable") if isinstance(info, dict) else None
    names = (markers.WRAPPER_EXECUTABLE, legacy.WRAPPER_EXECUTABLE)
    if named is not None and named not in names:
        return None
    for name in (named,) if named else names:
        path = contents / "MacOS" / name
        if path.is_file() and not path.is_symlink() and os.access(path, os.X_OK):
            return path
    return None


def bundle_ids(title: registry.Title, kind: str) -> set[str]:
    """The identifiers this title's app of KIND carries now or carried before."""
    if kind == "game-app":
        found = {title.bundle_id_game, title.legacy_bundle_id_game}
    else:
        found = set(title.legacy_bundle_ids_settings)
    return {identifier for identifier in found if identifier}


def legacy_settings_app(app: Path, title: registry.Title, root: Path) -> Path | None:
    """Where an earlier release put the title's Settings app: beside the Game
    app APP, under the name ROOT's app-name file gives (else the registry's).
    None for a title that never had one."""
    name = names.effective(title, root).legacy_settings
    return app.parent / name if name else None


def leftover_entries(directory: Path, name: str, kind: str) -> list[Entry]:
    """Tombstones of NAME that an interrupted uninstall left in DIRECTORY.

    Names compare casefolded: a tombstone keeps the spelling the folder was
    reached by, and APFS treats "userdata" and "UserData" as one name.
    """
    if not directory.is_dir():
        return []
    entries = []
    for child in sorted(os.listdir(directory)):
        match = TOMBSTONE.fullmatch(child)
        if not match or match.group("name").casefold() != name.casefold():
            continue
        path = directory.resolve(strict=True) / child
        info = os.lstat(path)
        if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid():
            entries.append(_remove(kind, path))
        else:
            entries.append(_keep(kind, path, "not a folder this hub left behind"))
    return entries


def app_entry(
    value: str, title: registry.Title, kind: str, root: Path | None = None
) -> Entry | None:
    """Remove only our complete wrapper for this title; anything else is kept.

    Its name is the one the title's app-name file in ROOT (the title root by
    default) gives, else the registry's. A title that never had a Settings app
    has no settings-app entry (None).
    """
    path = _plain_absolute(value, "app")
    current = names.effective(title, root if root is not None else hub_paths.title_root(title.id))
    expected = current.game if kind == "game-app" else current.legacy_settings
    if expected is None:
        return None
    if path.name != expected:
        raise ValueError(f"App path {path} does not end in {expected}")
    if not os.path.lexists(path):
        return None
    contents = path / "Contents"
    info = contents / "Info.plist"
    if path.is_symlink():
        return _keep(kind, path, "a symlink, not an app this hub installed")
    if not path.is_dir() or contents.is_symlink() or not contents.is_dir():
        return _keep(kind, path, "not an app this hub installed")
    if info.is_symlink() or not info.is_file():
        return _keep(kind, path, "not an app this hub installed")
    try:
        with info.open("rb") as stream:
            info_data = plistlib.load(stream)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return _keep(kind, path, "its Info.plist cannot be read")
    if not isinstance(info_data, dict):
        return _keep(kind, path, "its Info.plist cannot be read")
    identifier = info_data.get("CFBundleIdentifier")
    if not has_marker(contents, "APP"):
        if identifier == LEGACY_APP_ID:
            return _keep(kind, path, "an older launcher app; remove it yourself")
        return _keep(kind, path, "not an app this hub installed")
    if identifier not in bundle_ids(title, kind):
        # The identifier comes from a file anyone could have written: repr() it.
        return _keep(kind, path, f"belongs to another app ({identifier!r})")
    if not _owned(path):
        return _keep(kind, path, "owned by another user")
    return _remove(kind, path.parent.resolve(strict=True) / path.name)


def launcher_entry(value: str, support: Path, title: registry.Title) -> Entry | None:
    path = _plain_absolute(value, "launcher")
    if not os.path.lexists(path):
        return None
    if path.is_symlink():
        return _keep("launcher", path, "a symlink")
    resolved = managed_paths.safe_path(value)
    if resolved.name != title.id or not _same(resolved.parent, support / "launchers"):
        return _keep("launcher", path, "not this game's launcher folder")
    if not resolved.is_dir() or not has_marker(resolved, "LAUNCHER"):
        return _keep("launcher", path, "not a launcher folder this hub installed")
    if not _owned(resolved):
        return _keep("launcher", path, "owned by another user")
    return _remove("launcher", resolved)


def _regular_file(path: Path) -> bool:
    info = os.lstat(path)
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()


def _installer_files(directory: Path, name: str) -> list[Entry]:
    """NAME and its `.partial.XXXXXX` downloads in DIRECTORY (see download_verified)."""
    partial = re.compile(rf"{re.escape(name)}\.partial\.[A-Za-z0-9]{{6}}")
    entries = []
    for child in sorted(os.listdir(directory)):
        if child != name and not partial.fullmatch(child):
            continue
        path = directory / child
        if _regular_file(path):
            entries.append(_remove("cache", path))
        else:
            entries.append(_keep("cache", path, "not a regular file"))
    return entries


def cache_entries(title: registry.Title, cache: Path) -> list[Entry]:
    """The title's cached downloads, their partial downloads and the unpacked staging.

    tmnf's installer sits directly in the shared cache. Other installers, and
    every title's updates and overlay, download to `games/<id>`, which carries
    no ownership marker, so only the known files in it are removed and the
    folder itself only once it is empty. An import title downloads only its
    updates and the like, and its disc image or game archive when it pins a
    copy to download (source-download).
    """
    target = installer_cache_path(title, cache)
    extras = [path.name for path, role in download_cache_paths(title, cache) if role != "installer"]
    if (target is None and not extras) or not os.path.lexists(cache) or cache.is_symlink():
        return []
    name = target.name if target is not None else None
    entries: list[Entry] = []
    names = ([name] if name else []) + extras
    if title.id == "tmnf":
        if not name or name in shared_cache_names():
            raise ValueError(f"The cached installer name {name!r} is shared by every title")
        resolved_cache = managed_paths.safe_path(str(cache))
        entries = _installer_files(resolved_cache, name) if resolved_cache.is_dir() else []
        if not extras:
            return entries
        names = extras
    folder = cache / "games" / title.id
    if not os.path.lexists(folder):
        return entries
    if folder.is_symlink():
        return entries + [_keep("cache", folder, "a symlink")]
    resolved = managed_paths.safe_path(str(folder))
    if not resolved.is_dir() or not _same(resolved.parent, cache / "games"):
        return entries + [_keep("cache", folder, "not this game's cache folder")]
    for download in names:
        entries += _installer_files(resolved, download)
    if name is not None and name in names:
        # unpack_inner_inno stages `${installer%.exe}.inner` next to the installer.
        staging = (name[: -len(".exe")] if name.endswith(".exe") else name) + ".inner"
        inner = resolved / staging
        if os.path.lexists(inner):
            info = os.lstat(inner)
            if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid():
                entries.append(_remove("cache", inner))
            else:
                entries.append(_keep("cache", inner, "not a folder this hub unpacked"))
        entries += leftover_entries(resolved, staging, "cache")
    if _owned(resolved):
        entries.append(_planned("prune", "cache", resolved))
    return entries


def log_entries(title: registry.Title, home: Path) -> list[Entry]:
    """Exact per-title log names and diagnostics reports; launch locks stay."""
    directory = logs_dir(home)
    if not os.path.lexists(directory):
        return []
    if directory.is_symlink() or not directory.is_dir():
        return [_keep("logs", directory, "the logs folder is not a plain folder")]
    names = log_names(title.id)
    report = re.compile(rf"diagnostics-{re.escape(title.id)}-\d{{8}}-\d{{6}}\.zip")
    resolved = managed_paths.safe_path(str(directory))
    entries = []
    for child in sorted(os.listdir(resolved)):
        if child not in names and not report.fullmatch(child):
            continue
        path = resolved / child
        if _regular_file(path):
            entries.append(_remove("logs", path))
        else:
            entries.append(_keep("logs", path, "not a regular file"))
    return entries


def icon_entry(title: registry.Title, support: Path) -> Entry | None:
    path = support / "icons" / f"{title.id}.icns"
    if not os.path.lexists(path):
        return None
    if path.is_symlink() or not _regular_file(path):
        return _keep("icon", path, "not a regular file")
    return _remove("icon", managed_paths.safe_path(str(path)))


def app_name_entry(root: Path) -> Entry | None:
    """The title's app-name file (trackmania_mac.app.names), a plain file only."""
    path = root / names.FILE
    if not os.path.lexists(path):
        return None
    if path.is_symlink() or not _regular_file(path):
        return _keep("app-name", path, "not a regular file")
    return _remove("app-name", path.parent.resolve(strict=True) / path.name)


def _external_saves(prefix: Path, userdata: Path, warnings: list[str]) -> list[Entry]:
    """Documents locations outside the prefix and UserData: reported, never removed."""
    locations: list[Path] = []
    try:
        locations += list(managed_paths.profile_documents(prefix))
    except (OSError, ValueError) as error:
        warnings.append(f"Could not list the prefix's Documents folders ({error}).")
    try:
        locations += managed_paths.redirected_documents(prefix)
    except (OSError, ValueError) as error:
        warnings.append(
            f"Could not read where the prefix keeps Documents ({error}). Files outside the prefix "
            "and the saves folder are never removed."
        )
    own = set()
    for path in (prefix, userdata):
        try:
            own.add(_identity(os.stat(path)))
        except OSError:
            continue
    entries: list[Entry] = []
    seen: set[Identity] = set()
    for location in locations:
        try:
            resolved = location.resolve(strict=True)
            identity = _identity(os.stat(resolved))
        except OSError:
            continue
        # Inside the prefix or the saves folder (by identity, at any depth): not elsewhere.
        if identity in seen or own & _chain(resolved):
            continue
        seen.add(identity)
        entries.append(_keep("saves-elsewhere", resolved, "outside the managed folders"))
    return entries


def prefix_entries(
    prefix_value: str,
    userdata_value: str,
    title: registry.Title,
    include_saves: bool,
    warnings: list[str],
    move_game_saves: bool = False,
) -> list[Entry]:
    if not os.path.lexists(prefix_value.rstrip("/") or "/"):
        return []
    if not include_saves:
        # Saves inside the prefix block this removal, exactly as before, and so
        # do saves still in the game folder (registry game_save_dirs). Only the
        # confirmation's plan may list those as moved first: the shell moves
        # them after the answer, and `remove` plans again without this.
        prefix = managed_paths.check_uninstall(prefix_value, userdata_value, title=title.id)
        if not move_game_saves:
            game_saves.check_prefix(prefix, title)
            return [_remove("prefix", prefix)]
        moved = [
            _keep("game-saves", path, GAME_SAVES_MOVED)
            for path in game_saves.saves_found(prefix, title)
        ]
        return [_remove("prefix", prefix)] + moved
    managed_paths.check_layout([prefix_value, userdata_value])
    managed_paths.check_prefix(prefix_value, title=title.id)
    prefix = managed_paths.safe_path(prefix_value)
    userdata = Path(userdata_value).resolve()
    return [_remove("prefix", prefix)] + _external_saves(prefix, userdata, warnings)


def userdata_entries(
    value: str,
    title: registry.Title,
    titles: typing.Sequence[registry.Title],
    home: Path,
    include_saves: bool,
) -> list[Entry]:
    """The whole default UserData folder: it is this title's Windows Documents folder.

    save_dirs overlap between titles (tmu also lists TmForever), so removing
    save folders from a shared or custom folder could delete another title's
    saves. Only the title's own default folder is ever removed.
    """
    path = _plain_absolute(value, "saves")
    if not os.path.lexists(path):
        return []
    if not include_saves:
        return [_keep("saves", path, "saves are kept")]
    if path.is_symlink():
        raise ValueError(f"The saves folder is a symlink: {path}")
    resolved = managed_paths.safe_path(value)
    if not _same(resolved, default_userdata(title, home)):
        raise ValueError(
            f"Your saves are in a custom folder ({path}) that this uninstall does not remove. "
            "Remove it yourself, or uninstall without removing saves."
        )
    if not resolved.is_dir() or not _owned(resolved):
        raise ValueError(f"The saves folder is not a folder you own: {path}")
    ours = _identity(os.stat(resolved))
    for other in titles:
        if other.id == title.id:
            continue
        other_prefix = title_root(other, home) / "prefix"
        if not managed_paths._exists(other_prefix) or not other_prefix.is_dir():
            continue
        try:
            # Both the profile folders and any user.reg redirection of Documents.
            documents = list(managed_paths.profile_documents(other_prefix))
            documents += managed_paths.redirected_documents(other_prefix)
            chains = [_chain(location.resolve(strict=True)) for location in documents]
        except (OSError, ValueError) as error:
            raise ValueError(f"Cannot check whether {other.name} uses {path}: {error}") from error
        if any(ours in chain for chain in chains):
            raise ValueError(f"{other.name} also keeps its saves in {path}")
    return [_remove("saves", resolved)]


def _saves_kept(found: list[Entry], name: str) -> list[Entry]:
    """Keeping saves never deletes them: an unfinished uninstall's saves go back.

    The first saves tombstone is renamed back to NAME (the canonical "UserData")
    beside it when that name is free; any other is reported and kept. The
    target is built from the tombstone's own resolved parent, so a HOME
    reached through a symlink or a root spelled in another case still names
    the same folder.
    """
    entries: list[Entry] = []
    taken: bool | None = None
    for entry in found:
        target = entry.path.parent / name
        if taken is None:
            taken = os.path.lexists(target)
        if entry.verb == "remove" and not taken:
            taken = True
            entries.append(entry._replace(verb="restore", reason=UNFINISHED_SAVES, target=target))
        elif entry.verb == "remove":
            entries.append(_keep("saves", entry.path, UNFINISHED_SAVES))
        else:
            entries.append(entry)
    return entries


def _leftovers(
    title: registry.Title,
    home: Path,
    prefix: Path,
    userdata: Path,
    apps: typing.Sequence[tuple[Path, str]],
    launcher: Path,
    support: Path,
    include_saves: bool,
) -> list[Entry]:
    """Tombstones of every folder this title's uninstall renames before deleting.

    Each kind is looked for only where its live folder would pass that
    folder's own ownership rules: prefix tombstones only in this title's root,
    saves tombstones only beside its default saves folder, launcher tombstones
    only as `launchers/<id>`, app tombstones only under this title's registry
    app names.
    """
    entries = []
    homes = {"prefix": title_root(title, home), "saves": default_userdata(title, home).parent}
    for path, kind in ((prefix, "prefix"), (userdata, "saves")):
        if not _same(path.parent, homes[kind]):
            continue
        # Every title's saves folder shares one parent: only this title's own
        # name there is its saves folder, never another title's.
        if kind == "saves" and path.name.casefold() != title.id.casefold():
            continue
        found = leftover_entries(path.parent, path.name, kind)
        if kind == "saves" and not include_saves:
            found = _saves_kept(found, default_userdata(title, home).name)
        if kind == "prefix" and not include_saves:
            # The same rule as a live prefix: saves inside it block keep-saves mode.
            for entry in found:
                if entry.verb == "remove":
                    managed_paths.check_prefix_saves(entry.path)
                    game_saves.check_prefix(entry.path, title)
        entries += found
    for path, kind in apps:
        parent = path.parent
        if os.path.lexists(parent) and not parent.is_symlink():
            entries += leftover_entries(parent, path.name, kind)
    if launcher.name == title.id and _same(launcher.parent, support / "launchers"):
        entries += leftover_entries(launcher.parent, title.id, "launcher")
    return entries


def _other_titles_documents(
    entries: typing.Sequence[Entry],
    title: registry.Title,
    titles: typing.Sequence[registry.Title],
    home: Path,
) -> None:
    """Refuse removing a folder another title keeps its Documents (saves) in.

    Applies to the prefix as well as the saves folder: a profile link or a
    user.reg redirection in another prefix may point into either.
    """
    removals = [e for e in entries if e.verb != "keep" and e.kind in ("prefix", "saves")]
    if not removals:
        return
    for other in titles:
        if other.id == title.id:
            continue
        other_prefix = title_root(other, home) / "prefix"
        if not managed_paths._exists(other_prefix) or not other_prefix.is_dir():
            continue
        try:
            documents = list(managed_paths.profile_documents(other_prefix))
            documents += managed_paths.redirected_documents(other_prefix)
            chains = [_chain(location.resolve(strict=True)) for location in documents]
        except (OSError, ValueError) as error:
            raise ValueError(f"Cannot check where {other.name} keeps its saves: {error}") from error
        for entry in removals:
            if any(entry.identity in chain for chain in chains):
                raise ValueError(f"{other.name} keeps its saves inside {entry.path}")


def plan(
    prefix: str,
    userdata: str,
    app: str,
    launcher: str,
    support: str,
    cache: str,
    include_saves: bool = False,
    warnings: list[str] | None = None,
    move_game_saves: bool = False,
    root: str | None = None,
) -> list[Entry]:
    """Validate every path and return what to remove and what is kept, in removal order.

    Raises ValueError/OSError/RuntimeError (or RegistryError) when anything is
    uncertain. The caller must hold the prefix and app operation locks.
    MOVE_GAME_SAVES (for the confirmation only, never for a removal) lists
    saves still in the live prefix's game folder as kept instead of refusing.
    ROOT is the title root that holds its app-name file (the default one when
    None); that file goes last, so the apps can always be found until they are gone.
    """
    warnings = warnings if warnings is not None else []
    title, titles = load_titles()
    home = Path.home().resolve()
    root_path = _plain_absolute(root, "root") if root is not None else title_root(title, home)
    app_path = _plain_absolute(app, "app")
    # An earlier release's Settings app, beside the Game app, goes too.
    apps = [(app_path, "game-app")]
    settings_path = legacy_settings_app(app_path, title, root_path)
    if settings_path is not None:
        apps.append((settings_path, "settings-app"))
    support_path = _plain_absolute(support, "support").resolve()
    cache_path = _plain_absolute(cache, "cache")
    bounds = limits(
        title, titles, home, support_path, cache_path.resolve(), app_path.parent.resolve()
    )
    entries: list[Entry] = []
    for path, kind in apps:
        entry = app_entry(str(path), title, kind, root_path)
        if entry is not None:
            entries.append(entry)
    entry = launcher_entry(launcher, support_path, title)
    if entry is not None:
        entries.append(entry)
    entries += prefix_entries(prefix, userdata, title, include_saves, warnings, move_game_saves)
    entries += userdata_entries(userdata, title, titles, home, include_saves)
    entries += _leftovers(
        title,
        home,
        _plain_absolute(prefix, "prefix"),
        _plain_absolute(userdata, "saves"),
        apps,
        _plain_absolute(launcher, "launcher"),
        support_path,
        include_saves,
    )
    entries += cache_entries(title, cache_path)
    entries += log_entries(title, home)
    entry = icon_entry(title, support_path)
    if entry is not None:
        entries.append(entry)
    entry = app_name_entry(root_path)
    if entry is not None:
        entries.append(entry)
    entries = [
        _contains_mount(entry)
        if entry.verb == "remove" and entry.kind in ("prefix", "saves")
        else entry
        for entry in entries
    ]
    for entry in entries:
        # Fail closed: a resolved path or reason that could break a line of
        # output is never shown, let alone removed.
        if not _printable(str(entry.path)) or not _printable(entry.reason):
            raise ValueError(f"Unsafe path in the uninstall plan: {str(entry.path)!r}")
        if entry.verb != "keep":
            bounds.check(entry)
    _other_titles_documents(entries, title, titles, home)
    return entries


def mounted_inside(path: Path) -> Path | None:
    """The first folder inside PATH that is another volume's mount point, if any."""
    device = os.lstat(path).st_dev
    for root, directories, _files in os.walk(path, followlinks=False):
        for child in directories:
            candidate = Path(root) / child
            if os.lstat(candidate).st_dev != device:
                return candidate
    return None


def _contains_mount(entry: Entry) -> Entry:
    """Keep a folder with a volume mounted inside it; say where, before any rename."""
    found = mounted_inside(entry.path)
    if found is None:
        return entry
    return _keep(entry.kind, entry.path, f"contains a mounted volume at {found}; unmount it first")


def _same_volume(directory: int, parent: Path, name: str, device: int) -> None:
    """Refuse a tree with another volume mounted inside it; nothing is crossed.

    Walks from the parent's descriptor without following symlinks. PARENT is
    only for the message, which names the full path.
    """
    for root, directories, files, root_fd in os.fwalk(name, dir_fd=directory):
        for child in directories + files:
            if os.stat(child, dir_fd=root_fd, follow_symlinks=False).st_dev != device:
                raise ValueError(
                    f"{parent / name} contains a mounted volume at {parent / root / child}; unmount it first"
                )


def _delete_tree(directory: int, parent: Path, name: str, expected: Identity) -> None:
    """Delete folder NAME inside the open DIRECTORY, which holds it under that name.

    Fully descriptor-relative: no path is resolved again after the checks.
    """
    if _identity(os.stat(name, dir_fd=directory, follow_symlinks=False)) != expected:
        raise ValueError(f"{parent / name} changed after it was checked")
    _same_volume(directory, parent, name, expected[0])
    shutil.rmtree(name, dir_fd=directory)


def _apply(entry: Entry) -> bool:
    """Carry out one planned entry; False when it was already gone or not empty."""
    assert entry.identity is not None and entry.parent is not None
    parent = entry.path.parent
    # O_NOFOLLOW refuses a parent swapped for a symlink; the identity check
    # refuses one swapped for another folder anywhere along its path.
    descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parent_info = os.fstat(descriptor)
        if _identity(parent_info) != entry.parent:
            raise ValueError(f"{parent} changed after it was checked")
        try:
            info = os.stat(entry.path.name, dir_fd=descriptor, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if _identity(info) != entry.identity:
            raise ValueError(f"{entry.path} changed after it was checked")
        if info.st_dev != parent_info.st_dev:
            # A mount point: deleting its contents would empty the whole volume.
            raise ValueError(f"{entry.path} {MOUNTED}")
        if entry.verb == "restore":
            if entry.target is None or entry.target.parent != parent:
                raise ValueError(f"Cannot restore {entry.path}: its target is not beside it")
            try:
                os.stat(entry.target.name, dir_fd=descriptor, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                return False  # The saves folder exists again; the tombstone stays.
            os.rename(
                entry.path.name, entry.target.name, src_dir_fd=descriptor, dst_dir_fd=descriptor
            )
            return True
        if entry.verb == "prune":
            try:
                os.rmdir(entry.path.name, dir_fd=descriptor)
            except OSError as error:
                if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                    return False
                raise
            return True
        if not stat.S_ISDIR(info.st_mode):
            os.unlink(entry.path.name, dir_fd=descriptor)
            return True
        name = entry.path.name
        # Before the rename: a renamed mount point can no longer be unmounted
        # with diskutil or hdiutil. Checked again after it, before deleting.
        _same_volume(descriptor, parent, name, info.st_dev)
        if not TOMBSTONE.fullmatch(name):
            name = tombstone_name(name)
            os.rename(entry.path.name, name, src_dir_fd=descriptor, dst_dir_fd=descriptor)
        _delete_tree(descriptor, parent, name, entry.identity)
        return True
    finally:
        os.close(descriptor)


def remove(
    entries: typing.Sequence[Entry],
    report: typing.Callable[[str], None] | None = None,
) -> int:
    """Carry out every planned entry in order and report each; returns how many acted."""
    report = report or print
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError(
            "This Python cannot remove folders without following symlinks; nothing was removed"
        )
    done = 0
    for entry in entries:
        if entry.verb == "keep":
            report(f"Kept {entry.describe()}")
        elif _apply(entry):
            done += 1
            if entry.verb == "restore":
                report(f"Restored {entry.target} from an unfinished uninstall")
            else:
                report(f"Removed {entry.path}")
    return done


PREVIEW_LABELS = {
    "prefix": "Wine prefix and game files",
    "game-app": "Game app",
    "settings-app": "Settings app",
    "launcher": "Launcher files",
    "leftover": "Files left by an unfinished uninstall",
    "cache": "Cached installer",
    "logs": "Logs for this game",
    "icon": "Game icon",
}
# Any of these makes the title uninstallable; cache, logs and icon alone do not.
REMOVABLE_KINDS = ("prefix", "game-app", "settings-app", "launcher", "leftover")


def preview(title: registry.Title, paths: TitlePaths) -> dict:
    """What an uninstall would remove, for the hub dialog. Never raises.

    Existence and marker checks only; `plan` performs the full validation
    (save-tree walk, nesting, registry completeness) when the action runs.
    """
    items: list[dict] = []

    def add(kind: str, path: Path) -> None:
        items.append({"kind": kind, "label": PREVIEW_LABELS[kind], "path": str(path)})

    failures = (OSError, ValueError, RuntimeError, registry.RegistryError)

    def attempt(function, *arguments):
        try:
            return function(*arguments)
        except failures:
            return None

    def owned_prefix() -> bool:
        try:
            managed_paths.check_prefix(str(paths.prefix), title=title.id)
        except failures:
            return False
        return True

    # A mount point is kept by plan, so the dialog does not list it either.
    if os.path.lexists(paths.prefix) and owned_prefix() and not _mount_point(paths.prefix):
        add("prefix", paths.prefix)
    apps = [(paths.app, "game-app")]
    if paths.legacy_settings_app is not None:
        apps.append((paths.legacy_settings_app, "settings-app"))
    for value, kind in apps:
        entry = attempt(app_entry, str(value), title, kind, paths.root)
        if entry is not None and entry.verb == "remove":
            add(kind, value)
    entry = attempt(launcher_entry, str(paths.launcher), paths.support.resolve(), title)
    if entry is not None and entry.verb == "remove":
        add("launcher", paths.launcher)
    leftovers = attempt(
        _leftovers,
        title,
        Path.home(),
        paths.prefix,
        paths.userdata,
        apps,
        paths.launcher,
        paths.support,
        True,
    )
    unfinished_saves = None
    for entry in leftovers or ():
        if entry.verb != "remove":
            continue
        if entry.kind == "saves":
            # Saves still: the dialog offers keeping (restoring) or removing them.
            unfinished_saves = unfinished_saves or str(entry.path)
        else:
            add("leftover", entry.path)
    cache = [e for e in attempt(cache_entries, title, paths.cache) or () if e.verb == "remove"]
    if cache:
        add("cache", cache[0].path)
    logs = [e for e in attempt(log_entries, title, Path.home()) or () if e.verb == "remove"]
    if logs:
        add("logs", logs_dir(Path.home()))
    entry = attempt(icon_entry, title, paths.support)
    if entry is not None and entry.verb == "remove":
        add("icon", entry.path)
    saves = unfinished_saves
    userdata = paths.userdata
    if userdata.is_dir() and not userdata.is_symlink() and not _mount_point(userdata):
        saves = str(userdata)
    return {"items": items, "saves": saves}


def removable(removal: dict) -> bool:
    return removal.get("saves") is not None or any(
        item.get("kind") in REMOVABLE_KINDS for item in removal.get("items", ())
    )


def retire_settings_app(
    app: str, root: str | None = None, report: typing.Callable[[str], None] | None = None
) -> bool:
    """Remove the separate Settings app an earlier release installed beside the
    Game app APP, when it is ours; anything else at that path is kept and
    reported. True when it was removed. The caller holds the app lock.
    """
    report = report or print
    title, _ = load_titles()
    root_path = (
        _plain_absolute(root, "root") if root is not None else title_root(title, Path.home())
    )
    path = legacy_settings_app(_plain_absolute(app, "app"), title, root_path)
    if path is None:
        return False
    entry = app_entry(str(path), title, "settings-app", root_path)
    if entry is None:
        return False
    if not _printable(str(entry.path)) or not _printable(entry.reason):
        raise ValueError(f"Unsafe path: {str(entry.path)!r}")
    if entry.verb != "remove":
        print(
            f"warning: Left {entry.path} in place: {entry.reason}. "
            "The hub opens the game's launcher now, so it is no longer needed.",
            file=sys.stderr,
        )
        return False
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError("This Python cannot remove folders without following symlinks")
    if not _apply(entry):
        return False
    report(f"Removed {entry.path}; the hub opens the game's launcher now.")
    return True


def _retire_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="uninstall retire-settings-app")
    parser.add_argument("--root", default=None)
    parser.add_argument("app")
    args = parser.parse_args(argv)
    try:
        retire_settings_app(args.app, args.root)
    except (OSError, ValueError, RuntimeError, registry.RegistryError) as error:
        message = str(error)
        print(f"error: {message if _printable(message) else repr(message)}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments[:1] == ["retire-settings-app"]:
        return _retire_main(arguments[1:])
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("plan", "remove"))
    parser.add_argument("--include-saves", action="store_true")
    # plan only: the shell moves game-folder saves after the confirmation.
    parser.add_argument("--move-game-saves", action="store_true")
    # The title root holding the app-name file; the default root without it.
    parser.add_argument("--root", default=None)
    for name in ("prefix", "userdata", "app", "launcher", "support", "cache"):
        parser.add_argument(name)
    args = parser.parse_args(arguments)
    if args.move_game_saves and (args.command != "plan" or args.include_saves):
        parser.error("--move-game-saves only describes a plan that keeps saves")
    warnings: list[str] = []
    try:
        entries = plan(
            args.prefix,
            args.userdata,
            args.app,
            args.launcher,
            args.support,
            args.cache,
            include_saves=args.include_saves,
            warnings=warnings,
            move_game_saves=args.move_game_saves,
            root=args.root,
        )
        for warning in warnings:
            shown = warning if _printable(warning) else repr(warning)
            print(f"warning: {shown}", file=sys.stderr)
        if args.command == "remove":
            if not remove(entries):
                print("Nothing was left to remove.")
            return 0
    except (OSError, ValueError, RuntimeError, registry.RegistryError) as error:
        message = str(error)
        # File names inside a prefix reach messages; never print them raw.
        print(f"error: {message if _printable(message) else repr(message)}", file=sys.stderr)
        return 1
    removals = [entry for entry in entries if entry.verb == "remove"]
    restores = [entry for entry in entries if entry.verb == "restore"]
    kept = [entry for entry in entries if entry.verb == "keep"]
    if not removals and not restores:
        print("Nothing is left to remove.")
        return NOTHING_TO_REMOVE
    if removals:
        print("This removes:")
        for entry in removals:
            print(f"  {entry.describe()}")
    if restores:
        print("This restores:")
        for entry in restores:
            print(f"  {entry.describe()}")
    if kept:
        print("This keeps:")
        for entry in kept:
            print(f"  {entry.describe()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
