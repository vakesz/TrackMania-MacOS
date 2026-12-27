"""Move an install from the folders of earlier releases into the shared data folder.

Earlier releases kept each title's prefix and saves in
~/Games/<legacy_prefix_subdir> (from the title registry), the runtime,
launchers and icons in ~/Library/Application Support/TMNF, downloads in
~/Library/Caches/TMNF and logs in ~/Library/Logs/TMNF; trackmania_mac.legacy
names those folders. Everything now lives in ~/Library/TrackManiaMacOS
(trackmania_mac.hub.paths).

Rules that keep saves safe:
- Folders are only ever renamed, whole, with renamex_np(RENAME_EXCL). Nothing is
  copied, opened for writing, truncated or deleted inside a saves folder, and no
  rename can replace an existing path. At every instant each save exists under
  exactly one name, old or new.
- Everything is checked before the first rename (same volume, free targets, no
  running game, our ownership markers); a failed check changes nothing.
- A prefix of v0.1.0 to v0.3.0 gains this release's ownership marker before it
  moves; a rollback takes it away again. Its own marker is never touched.
- A journal (.migration.json in the data folder) records every planned rename
  with the folder's (device, inode) before the first one. A failure renames
  everything back; a crash leaves the journal, and the next run resumes by
  identity, never acting on a folder it did not record.

Locations given in TRACKMANIA_MAC_SUPPORT or TRACKMANIA_MAC_CACHE are the user's and stay where they
are; so does a prefix without our ownership marker.

An install of another project that a title takes over (trackmania_mac.legacy.PORTS)
moves the same way: its prefix is renamed into the title root after it gains this
title's ownership marker. Once it has moved, its Documents and Openplanet folders
are carried into the saves folder, and that project's app, runtime, launcher,
downloads and logs are deleted file by file, only where they hold exactly what
it leaves (see _finish_port); anything else is kept and listed, and ~/Games is
left in place. A problem with such an install keeps it where it is and never
blocks the move of anything else.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import typing
from pathlib import Path

from trackmania_mac import legacy, markers
from trackmania_mac.hub import paths as hub_paths
from trackmania_mac.hub import registry
from trackmania_mac.install import connect

from . import managed_paths
from . import operation_guard
from . import uninstall

JOURNAL = ".migration.json"
JOURNAL_VERSION = 1
SUPPORT_CHILDREN = ("runtime", "launchers", "icons")
LEGACY_APP_LOCK = ".app-install.lock"
# Files we may delete from an emptied old folder: Finder's metadata and our locks.
DISPOSABLE = (
    ".DS_Store",
    LEGACY_APP_LOCK,
    operation_guard.operation_lock_name("prefix"),
    operation_guard.operation_lock_name("prefix", legacy.OPERATION_LOCK_SUFFIX),
    operation_guard.operation_lock_name("prefix", legacy.FIRST_OPERATION_LOCK_SUFFIX),
)
# `pending` exit status when nothing is left to move.
NOTHING_TO_MOVE = 3
BUSY = "A game or another TrackMania task is running. Quit it, then try again."

KINDS = ("prefix", "saves", "leftover", "support", "cache", "logs", "port-prefix")
# Moves whose folder is a Wine prefix: locked, never moved while Wine is active.
PREFIX_KINDS = ("prefix", "port-prefix")

Identity = tuple[int, int]


class Blocked(ValueError):
    """The migration cannot start; nothing was moved."""


class Busy(Blocked):
    """A game or another operation holds a prefix or the app lock."""


class Move(typing.NamedTuple):
    kind: str  # one of KINDS
    source: Path  # resolved: the folder renamed
    target: Path
    nominal: Path  # the default spelling earlier releases recorded
    title: str | None = None
    identity: Identity | None = None

    def record(self) -> dict:
        return {
            "kind": self.kind,
            "source": str(self.source),
            "target": str(self.target),
            "nominal": str(self.nominal),
            "title": self.title,
            "identity": list(self.identity) if self.identity else None,
        }


@dataclasses.dataclass
class Plan:
    moves: list[Move] = dataclasses.field(default_factory=list)
    kept: list[str] = dataclasses.field(default_factory=list)
    blocked: list[str] = dataclasses.field(default_factory=list)
    # Existing old prefixes: locked, never active.
    prefixes: list[Path] = dataclasses.field(default_factory=list)
    # (nominal, resolved) old title roots
    roots: list[tuple[str, str]] = dataclasses.field(default_factory=list)


def _identity(path: Path) -> Identity:
    info = os.lstat(path)
    return (info.st_dev, info.st_ino)


def _device(path: Path) -> int:
    """Device of PATH, or of its nearest existing ancestor (the folder it would join)."""
    for candidate in (path, *path.parents):
        try:
            return os.stat(candidate).st_dev
        except FileNotFoundError:
            continue
    raise Blocked(f"Cannot find a folder for {path}")


def _check_text(path: Path) -> None:
    if not uninstall._printable(str(path)):
        raise Blocked(f"A folder name contains control characters: {str(path)!r}")


def _emptied_link(nominal: Path) -> bool:
    """NOMINAL is a dangling link as an earlier version of this module left it.

    It removed the emptied folder a link led to, so that folder was under home
    and the one above it is still there. A disk that is not connected fails this.
    """
    target = nominal.resolve()
    try:
        managed_paths.safe_path(str(target))
    except ValueError:
        return False
    return not os.path.lexists(target) and target.parent.is_dir()


def _old_folder(nominal: Path, moved_to: typing.Iterable[Path]) -> Path | None:
    """The resolved old folder NOMINAL names, or None when there is none.

    A symlinked old folder is followed, but it must lead to a real folder
    under the home folder, as every managed path must. A link that dangles
    since an earlier move is no folder: one of MOVED_TO, where that move put
    what it held, then exists.
    """
    _check_text(nominal)
    if not os.path.lexists(nominal):
        return None
    try:
        resolved = nominal.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        if (
            isinstance(error, FileNotFoundError)
            and any(os.path.lexists(path) for path in moved_to)
            and _emptied_link(nominal)
        ):
            return None
        raise Blocked(
            f"{nominal} is a link to a folder that no longer exists ({error}). Reconnect the disk or "
            "folder it points to, then try again."
        ) from error
    _check_text(resolved)
    if not resolved.is_dir():
        raise Blocked(
            f"{nominal} is not a folder. Move it out of the way, for example to your Desktop, then "
            "try again."
        )
    try:
        managed_paths.safe_path(str(resolved))
    except ValueError as error:
        raise Blocked(str(error)) from error
    return resolved


def _empty_dir(path: Path) -> bool:
    return not path.is_symlink() and path.is_dir() and not any(path.iterdir())


def _holds_nothing(path: Path) -> bool:
    """A folder with nothing in it but Finder metadata: nothing to move."""
    return not path.is_symlink() and all(name == ".DS_Store" for name in os.listdir(path))


COUNT_LIMIT = 10_000


def _describe(path: Path) -> str:
    """How much PATH holds, so a message can say which folder has the data."""
    count = 0
    for _root, _directories, files in os.walk(path):
        count += sum(1 for name in files if name != ".DS_Store")
        if count >= COUNT_LIMIT:
            return f"more than {COUNT_LIMIT} files"
    return "no files" if count == 0 else "1 file" if count == 1 else f"{count} files"


def _first_release_prefix(prefix: Path, title: registry.Title) -> bool:
    """PREFIX is the one v0.1.0 to v0.3.0 installed, with its setup finished."""
    marker = prefix / legacy.FIRST_PREFIX_MARKER
    return (
        title.id == legacy.FIRST_TITLE
        and managed_paths.read_marker(prefix, "PREFIX") is None
        and all(
            path.is_file() and not path.is_symlink() for path in (marker, prefix / "system.reg")
        )
        and marker.read_text().strip() in ("", title.prefix_marker)
        and not os.path.lexists(prefix / legacy.FIRST_INITIALIZING_MARKER)
    )


class _Planner:
    def __init__(self, home: Path, environ: typing.Mapping[str, str], deep: bool):
        self.home = home
        self.environ = environ
        self.deep = deep
        self.data = hub_paths.data_dir(home)
        self.plan = Plan()

    def add(self, kind: str, source: Path, target: Path, nominal: Path, title=None) -> None:
        """One whole-folder rename; the target must be free (or an empty folder)."""
        _check_text(source)
        _check_text(target)
        info = os.lstat(source)
        if stat.S_ISLNK(info.st_mode):
            raise Blocked(f"{source} is a link; move the folder it points to yourself")
        if info.st_uid != os.getuid():
            raise Blocked(f"{source} belongs to another user")
        if info.st_dev != os.lstat(source.parent).st_dev:
            raise Blocked(f"{source} {uninstall.MOUNTED}")
        if info.st_dev != _device(target.parent):
            raise Blocked(
                f"{source} is on a different disk than {self.data}. TrackMania Mac moves folders but never "
                f"copies them: move {source} to {target} yourself in Finder, then try again."
            )
        if os.path.lexists(target) and not _empty_dir(target):
            raise Blocked(
                f"Both {source} ({_describe(source)}) and {target} ({_describe(target)}) exist, so nothing was moved and nothing was "
                f"removed. TrackMania Mac uses {target} from now on: move anything you want to keep "
                "from the first folder into it, then move the first folder somewhere outside "
                f"{source.parent}, for example to your Desktop, and try again."
            )
        # The target must not lie inside what moves (a link loop through HOME).
        if (info.st_dev, info.st_ino) in uninstall._chain(target.parent):
            raise Blocked(f"{target} lies inside {source}")
        if self.deep and kind in ("prefix", "saves", "leftover", "port-prefix"):
            inside = uninstall.mounted_inside(source)
            if inside is not None:
                raise Blocked(f"{source} contains a mounted volume at {inside}; unmount it first")
        self.plan.moves.append(
            Move(kind, source, target, nominal, title, (info.st_dev, info.st_ino))
        )

    def merge(self, kind: str, source: Path, target: Path, nominal: Path) -> None:
        """A shared folder: whole when the target is free, else child by child.

        A child whose name is already taken stays where it is and is reported;
        nothing is overwritten and nothing is deleted. A folder reached through
        the user's link NOMINAL stays too, so the link never dangles.
        """
        free = not os.path.lexists(target) or _empty_dir(target)
        if free and (source.is_symlink() or not nominal.is_symlink()):
            self.add(kind, source, target, nominal)
            return
        if not free and (target.is_symlink() or not target.is_dir()):
            raise Blocked(f"{target} exists and is not a folder")
        for name in sorted(os.listdir(source)):
            if name == ".DS_Store" or (kind == "cache" and name == LEGACY_APP_LOCK):
                continue
            if os.path.lexists(target / name):
                self.plan.kept.append(f"{source / name} (kept: {target / name} already exists)")
                continue
            self.add(kind, source / name, target / name, nominal / name)

    def title(self, title: registry.Title, old_roots: typing.Mapping[str, str]) -> None:
        """OLD_ROOTS maps every title's nominal old root to its id (see _old_roots)."""
        if not title.legacy_prefix_subdir:
            return
        nominal = self.home / legacy.GAMES_DIR / title.legacy_prefix_subdir
        # An old root also held other titles' roots; any of them proves the move.
        moved_to = [
            hub_paths.title_root(title_id, self.home)
            for old, title_id in old_roots.items()
            if nominal in (Path(old), *Path(old).parents)
        ]
        root = _old_folder(nominal, moved_to)
        if root is None:
            return
        self.plan.roots.append((str(nominal), str(root)))
        new_root = hub_paths.title_root(title.id, self.home)
        new_saves = hub_paths.default_userdata(title.id, self.home)
        prefix = root / "prefix"
        if os.path.lexists(prefix):
            target = new_root / "prefix"
            try:
                first = _first_release_prefix(prefix, title)
                if not first:
                    managed_paths.check_prefix(str(prefix), title=title.id)
            except (OSError, ValueError, RuntimeError) as error:
                self.plan.kept.append(f"{prefix} (kept: not a prefix this hub manages: {error})")
            else:
                if first and os.path.lexists(target) and not _empty_dir(target):
                    self.plan.kept.append(
                        f"{prefix} (kept: {target} already exists; the hub uses that one)"
                    )
                else:
                    self.plan.prefixes.append(prefix)
                    self.add("prefix", prefix, target, nominal / "prefix", title.id)
        userdata = root / "UserData"
        if os.path.lexists(userdata):
            if userdata.is_symlink() or not userdata.is_dir():
                raise Blocked(
                    f"{userdata} is a link or not a folder, and TrackMania Mac never moves saves "
                    f"through a link. Move the folder holding your saves to {new_saves} yourself in "
                    "Finder, then try again."
                )
            if _holds_nothing(userdata):
                self.plan.kept.append(f"{userdata} (kept: it holds no saves)")
            else:
                self.add("saves", userdata, new_saves, nominal / "UserData", title.id)
        # An unfinished uninstall's tombstones go where the new uninstall looks.
        for name in sorted(os.listdir(root)):
            match = uninstall.TOMBSTONE.fullmatch(name)
            if not match:
                continue
            folded = match.group("name").casefold()
            suffix = name[len(match.group("name")) + 1 :]
            if folded == "prefix":
                target = new_root / name
            elif folded == "userdata":
                target = new_saves.parent / f".{title.id}{suffix}"
            else:
                continue
            if (root / name).is_symlink() or not (root / name).is_dir():
                self.plan.kept.append(f"{root / name} (kept: not a folder this hub left behind)")
                continue
            self.add("leftover", root / name, target, nominal / name, title.id)

    def port(self, port: legacy.Port) -> None:
        """Another project's prefix at its default place, when this title can take it over.

        Anything that keeps it from moving keeps it where it is (and listed),
        never blocks the move: that project's app keeps working with it.
        """
        nominal = self.home.joinpath(*port.root, "prefix")
        _check_text(nominal)
        try:
            info = os.lstat(nominal)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(info.st_mode):
            return
        for relative in ("system.reg", port.evidence):
            evidence = nominal / relative
            if evidence.is_symlink() or not evidence.is_file():
                return
        try:
            title = registry.get(port.title)
            text = managed_paths.read_marker(nominal, "PREFIX")
        except (OSError, ValueError, registry.RegistryError) as error:
            self.plan.kept.append(f"{nominal} (kept: {error})")
            return
        if text is not None and text.strip() != title.prefix_marker:
            self.plan.kept.append(f"{nominal} (kept: it carries another ownership marker)")
            return
        target = hub_paths.title_root(title.id, self.home) / "prefix"
        if os.path.lexists(target) and not _empty_dir(target):
            self.plan.kept.append(
                f"{nominal} (kept: {target} already exists; the hub uses that one, and "
                f"{port.app_name} keeps using this one)"
            )
            return
        try:
            self.add("port-prefix", nominal, target, nominal, title.id)
        except Blocked as error:
            self.plan.kept.append(f"{nominal} (kept: {error})")
            return
        self.plan.prefixes.append(nominal)

    def shared(self) -> None:
        if not self.environ.get("TRACKMANIA_MAC_SUPPORT"):
            nominal = self.home.joinpath(*legacy.SUPPORT_DIR)
            support = hub_paths.default_support(self.home)
            folder = _old_folder(nominal, [support / name for name in SUPPORT_CHILDREN])
            if folder is not None:
                for name in SUPPORT_CHILDREN:
                    if os.path.lexists(folder / name):
                        self.merge("support", folder / name, support / name, nominal / name)
        if not self.environ.get("TRACKMANIA_MAC_CACHE"):
            nominal = self.home.joinpath(*legacy.CACHE_DIR)
            cache = hub_paths.default_cache(self.home)
            folder = _old_folder(nominal, [cache])
            if folder is not None:
                self.merge("cache", folder, cache, nominal)
        nominal = self.home.joinpath(*legacy.LOGS_DIR)
        logs = hub_paths.log_dir(self.home)
        folder = _old_folder(nominal, [logs])
        if folder is not None:
            self.merge("logs", folder, logs, nominal)


def _old_roots(home: Path, titles: typing.Iterable[registry.Title]) -> dict[str, str]:
    """Each title's nominal old root, and the title's id."""
    return {
        str(home / legacy.GAMES_DIR / title.legacy_prefix_subdir): title.id
        for title in titles
        if title.legacy_prefix_subdir
    }


def plan(
    home: Path | None = None,
    environ: typing.Mapping[str, str] | None = None,
    deep: bool = False,
) -> Plan:
    """What would move, read-only. Every problem is collected in `blocked`."""
    home = home if home is not None else Path.home()
    environ = environ if environ is not None else os.environ
    planner = _Planner(home, environ, deep)
    result = planner.plan
    try:
        titles, schema_errors, unreadable = registry.load_registry()
        problems = [f"{stem}: {message}" for stem, message in sorted(schema_errors.items())]
        problems += [f"{path.name}: not valid JSON" for path in unreadable]
        if problems:
            raise Blocked("Fix the title registry first: {}".format("; ".join(problems)))
        _check_text(home)
        old_roots = _old_roots(home, titles)
        for title in titles:
            try:
                planner.title(title, old_roots)
            except Blocked as error:
                result.blocked.append(str(error))
        try:
            planner.shared()
        except Blocked as error:
            result.blocked.append(str(error))
        for port in legacy.PORTS:
            planner.port(port)
        targets: dict[str, Move] = {}
        for move in result.moves:
            other = targets.setdefault(str(move.target).casefold(), move)
            if other is not move:
                result.blocked.append(
                    f"{other.source} and {move.source} would both move to {move.target}"
                )
    except (Blocked, OSError, registry.RegistryError) as error:
        result.blocked.append(str(error))
    return result


def _journal_path(home: Path) -> Path:
    return hub_paths.data_dir(home) / JOURNAL


def _port_titles() -> dict[str, legacy.Port]:
    return {port.title: port for port in legacy.PORTS}


def _read_journal(path: Path, home: Path) -> tuple[list[Move], list[tuple[str, str]]]:
    """(moves, old title roots) of an unfinished move.

    This module wrote the file whole, so its paths are not judged again: _state
    and _move act only on the recorded (device, inode) and never replace
    anything. What a later step could not work with, such as a title this
    registry does not have, is refused here, before anything moves.
    """
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError("not a regular file")
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["version"] != JOURNAL_VERSION:
            raise ValueError("unknown format")
        titles = registry.load_all()
        old_roots = _old_roots(home, titles)
        ports = [title.id for title in titles if title.id in _port_titles()]
        moves = []
        for item in data["moves"]:
            kind, title = item["kind"], item["title"]
            if kind not in KINDS:
                raise ValueError(f"unknown kind {kind!r}")
            if kind in PREFIX_KINDS + ("saves", "leftover"):
                if title not in (ports if kind == "port-prefix" else old_roots.values()):
                    raise ValueError(f"unknown title {title!r}")
            device, inode = item["identity"]
            if type(device) is not int or type(inode) is not int:
                raise ValueError("bad identity")
            source, target, nominal = (Path(item[key]) for key in ("source", "target", "nominal"))
            moves.append(Move(kind, source, target, nominal, title, (device, inode)))
        roots = [(nominal, str(Path(resolved))) for nominal, resolved in data["roots"]]
        for nominal, _ in roots:
            if nominal not in old_roots:
                raise ValueError(f"unknown old folder {nominal!r}")
        return moves, roots
    except (OSError, ValueError, KeyError, TypeError, registry.RegistryError) as error:
        detail = f"{error} is missing" if isinstance(error, KeyError) else error
        raise Blocked(
            f"The record of an unfinished move ({path}) cannot be used: {detail}. Nothing was changed; "
            "check the folders it names before moving it out of the way."
        ) from error


def _state(move: Move) -> str:
    """ "todo" (still at its source), "done" (at its target) or "lost" (neither)."""
    for path, state in ((move.source, "todo"), (move.target, "done")):
        try:
            if _identity(path) == move.identity:
                return state
        except OSError:
            continue
    return "lost"


def legacy_paths(home: Path, result: Plan) -> list[str]:
    """The old folders that still hold something to move, for the hub."""
    found: list[str] = []
    for move in result.moves:
        if move.kind in ("prefix", "saves", "leftover", "port-prefix"):
            entry = str(move.nominal.parent)
        elif move.kind == "support":
            entry = str(home.joinpath(*legacy.SUPPORT_DIR))
        else:
            entry = str(
                home.joinpath(*(legacy.CACHE_DIR if move.kind == "cache" else legacy.LOGS_DIR))
            )
        if entry not in found:
            found.append(entry)
        if move.kind == "port-prefix":
            port = _port_titles()[str(move.title)]
            for parts in (port.support, port.cache):
                folder = home.joinpath(*parts)
                if os.path.lexists(folder) and str(folder) not in found:
                    found.append(str(folder))
    return found


def status(home: Path | None = None, environ: typing.Mapping[str, str] | None = None) -> dict:
    """The hub's view: read-only, never creates or changes anything.

    state is "none" (nothing to move), "pending" (the hub moves it now) or
    "blocked" (reason says why). partial is True once part of the move has
    happened (an unfinished move's record exists): only then may the apps of the
    earlier release stop working. The hub and the CLI both decide on it.
    """
    home = home if home is not None else Path.home()
    target = str(hub_paths.data_dir(home))
    journal = _journal_path(home)
    if os.path.lexists(journal):
        try:
            moves, _ = _read_journal(journal, home)
            lost = [move for move in moves if _state(move) == "lost"]
            if lost:
                raise Blocked(_lost_message(lost))
        except Blocked as error:
            return {
                "state": "blocked",
                "reason": str(error),
                "partial": True,
                "from": [],
                "to": target,
            }
        return {"state": "pending", "reason": None, "partial": True, "from": [], "to": target}
    result = plan(home, environ)
    if not result.moves and not result.blocked:
        return {"state": "none", "reason": None, "partial": False, "from": [], "to": target}
    reason = "; ".join(result.blocked) if result.blocked else None
    if reason is None:
        for prefix in result.prefixes:
            try:
                operation_guard.check_inactive(prefix)
            except operation_guard.Busy:
                reason = BUSY
                break
            except (OSError, ValueError):
                continue
    return {
        "state": "blocked" if reason else "pending",
        "reason": reason,
        "partial": False,
        "from": legacy_paths(home, result),
        "to": target,
    }


# What the CLI says when the move did not finish, by status()["partial"]; the hub
# shows the same two cases from the same field.
NOT_MOVED = (
    "Your files were not moved, so this command did not run. Your TrackMania apps in "
    "Applications keep working with your files where they are. Fix the problem above, then run "
    "the command again or open the hub."
)
PARTLY_MOVED = (
    "Part of the move has already happened, so this command did not run, and your "
    "TrackMania apps may not work until the move finishes. Fix the problem above, then run the "
    "command again or open the hub to finish it."
)


def advice(moving: dict) -> str:
    return PARTLY_MOVED if moving.get("partial") else NOT_MOVED


def _lost_message(lost: typing.Sequence[Move]) -> str:
    return (
        f"{lost[0].kind} is no longer at {lost[0].source} or {lost[0].target}. Nothing else was changed; put it back in one of "
        "those places, then try again."
    )


def _derived(
    home: Path, moves: typing.Sequence[Move], roots: typing.Sequence[tuple[str, str]]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(exact, set) for the relink, derived from the moves and ROOTS.

    `exact`: an old title root or shared folder maps only as a whole (an old
    root also held other titles' roots). `set`: settings a launcher must gain.
    """
    exact: list[tuple[str, str]] = []
    old_roots = _old_roots(home, registry.load_all())
    for nominal, resolved in roots:
        new = str(hub_paths.title_root(old_roots[nominal], home))
        for old in {nominal, resolved}:
            exact.append((old, new))
    kinds = {move.kind for move in moves}
    for key, parts, default in (
        ("support", legacy.SUPPORT_DIR, hub_paths.default_support(home)),
        ("cache", legacy.CACHE_DIR, hub_paths.default_cache(home)),
        ("logs", legacy.LOGS_DIR, hub_paths.log_dir(home)),
    ):
        if key in kinds:
            nominal_path = home.joinpath(*parts)
            for old in {str(nominal_path), str(nominal_path.resolve())}:
                exact.append((old, str(default)))
    settings = [("CACHE", str(hub_paths.default_cache(home)))] if "cache" in kinds else []
    return exact, settings


def _relocation_map(
    home: Path, moves: typing.Sequence[Move], roots: typing.Sequence[tuple[str, str]]
) -> list[str]:
    """Lines for the shell's relink: `prefix OLD NEW`, `exact OLD NEW`, `set NAME VALUE`.

    Paths with control characters never get here, so tab and newline separate.
    A `set` NAME has no prefix; the shell adds the launcher's own.
    """
    lines = [f"prefix\t{old}\t{new}" for old, new in _link_mapping(home, moves)]
    exact, settings = _derived(home, moves, roots)
    for old, new in exact:
        lines.append(f"exact\t{old}\t{new}")
    for name, value in settings:
        lines.append(f"set\t{name}\t{value}")
    return lines


def _link_mapping(home: Path, moves: typing.Sequence[Move]) -> list[tuple[str, str]]:
    """(old, new) of every moved folder, and of the saves of every moved prefix.

    An earlier version moved a first release's saves but left its prefix, so
    that prefix still links to a UserData that is no longer beside it.
    """
    pairs = set()
    for move in moves:
        for old in (move.nominal, move.source):
            pairs.add((str(old), str(move.target)))
            userdata = old.parent / "UserData"
            if move.kind == "prefix" and not os.path.lexists(userdata):
                saves = hub_paths.default_userdata(str(move.title), home)
                pairs.add((str(userdata), str(saves)))
    return sorted(pairs)


def _move(move: Move, created: list[Path]) -> None:
    """Rename one recorded folder; refuses anything that is not the folder recorded.

    Folders this creates for the target are added to CREATED, outermost first.
    """
    if _identity(move.source) != move.identity:
        raise Blocked(f"{move.source} changed after it was checked")
    if os.path.lexists(move.target):
        # An empty folder in the way is removed, never renamed over; rmdir
        # itself refuses a folder that gained files since.
        if not _empty_dir(move.target):
            raise Blocked(f"{move.target} appeared while moving")
        os.rmdir(move.target)
    for parent in reversed(move.target.parents):
        if not os.path.lexists(parent):
            parent.mkdir()
            created.append(parent)
    managed_paths.rename_exclusive(move.source, move.target)


def _rollback(done: typing.Sequence[Move]) -> list[str]:
    """Rename moved folders back, newest first; returns what could not go back."""
    failures = []
    for move in reversed(done):
        try:
            if _identity(move.target) != move.identity:
                failures.append(f"{move.target} is no longer the folder moved there")
                continue
            managed_paths.rename_exclusive(move.target, move.source)
        except OSError as error:
            failures.append(f"{move.target}: {error}")
    return failures


def _write_journal(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.urandom(4).hex()}")
    with open(temporary, "x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=1)
        stream.flush()
        os.fsync(stream.fileno())
    managed_paths.rename_exclusive(temporary, path)


def _remove_if_empty(folder: Path, kept: list[str]) -> None:
    """Delete FOLDER when nothing but Finder metadata or our lock file is left in it."""
    if folder.is_symlink() or not folder.is_dir():
        return
    names = os.listdir(folder)
    if any(name not in DISPOSABLE for name in names):
        kept.append(f"{folder} (kept: it still holds other files)")
        return
    for name in names:
        path = folder / name
        if path.is_symlink() or not path.is_file():
            kept.append(f"{folder} (kept: it still holds other files)")
            return
    for name in names:
        (folder / name).unlink()
    folder.rmdir()


def _cleanup(
    home: Path,
    moves: typing.Sequence[Move],
    roots: typing.Sequence[tuple[str, str]],
    kept: list[str],
) -> None:
    """Remove the emptied old folders, deepest first, then ~/Games itself. Best effort.

    Only folders this module derives itself: each title's old root (from the
    registry) and the old support, cache and logs folders. A folder the user
    linked there stays, so the link never dangles. A failure is reported, never fatal.
    """
    games = home / legacy.GAMES_DIR
    folders: set[Path] = set()
    recorded = {nominal for nominal, _ in roots}
    for title in registry.load_all():
        if not title.legacy_prefix_subdir:
            continue
        nominal = games / title.legacy_prefix_subdir
        if str(nominal) not in recorded:
            continue
        if nominal.is_symlink():
            kept.append(f"{nominal} (kept: a link you made)")
        else:
            try:
                folders.add(nominal.resolve(strict=True))
            except (OSError, RuntimeError):
                continue
        for parent in nominal.parents:
            if parent == games or games not in parent.parents:
                break
            folders.add(parent)
    shared = []
    kinds = {move.kind for move in moves}
    for key, parts in (
        ("support", legacy.SUPPORT_DIR),
        ("cache", legacy.CACHE_DIR),
        ("logs", legacy.LOGS_DIR),
    ):
        if key in kinds:
            nominal = home.joinpath(*parts)
            if nominal.is_symlink():
                kept.append(f"{nominal} (kept: a link you made)")
            else:
                shared.append(nominal)
    ordered = sorted(folders, key=lambda path: len(path.parts), reverse=True)
    if roots:
        ordered.append(games)
    for folder in ordered + shared:
        try:
            if folder == games:
                _remove_if_empty(folder, [])
            else:
                _remove_if_empty(folder, kept)
        except OSError as error:
            kept.append(f"{folder} (kept: {error.strerror or error})")


def _remove_build_workspace(
    home: Path, moves: typing.Sequence[Move], report: typing.Callable[[str], None]
) -> None:
    """A moved runtime build workspace records its old folder in its build files; drop it.

    Only the new cache's own `build` folder, and only when this move brought it
    there (the whole cache, or `build` itself in a merge); never a folder that
    merely has that name deeper in the cache.
    """
    cache = hub_paths.default_cache(home)
    build = cache / "build"
    moved = {move.target for move in moves if move.kind == "cache"}
    if not moved & {cache, build}:
        return
    if build.is_symlink() or not build.is_dir() or not shutil.rmtree.avoids_symlink_attacks:
        return
    try:
        shutil.rmtree(build)
        report(f"Removed the unfinished runtime build in {build}")
    except OSError as error:
        report(f"Could not remove {build}: {error}")


def _locks(prefixes: typing.Sequence[Path], home: Path) -> list[int]:
    """Every old prefix's lock with Wine inactive, then the app locks (old and new).

    Wine is probed first, which changes nothing; the data folder only comes
    into being with the app lock, once every prefix is known to be free.
    """
    fds: list[int] = []
    try:
        fds = operation_guard.acquire_prefixes(prefixes)
        old_lock = home.joinpath(*legacy.CACHE_DIR) / LEGACY_APP_LOCK
        if old_lock.is_file() and not old_lock.is_symlink():
            fds.append(operation_guard._acquire(old_lock, BUSY))
        fds.insert(0, operation_guard._acquire(operation_guard.app_lock_path(create=True), BUSY))
    except operation_guard.Busy as error:
        for fd in fds:
            os.close(fd)
        raise Busy(BUSY) from error
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise
    return fds


def _relink(
    home: Path,
    command: typing.Sequence[str] | None,
    moves: typing.Sequence[Move],
    roots: typing.Sequence[tuple[str, str]],
    app_fd: int,
    report: typing.Callable[[str], None],
) -> None:
    """Point every title's installed apps and launcher at the moved folders (shell owns their format)."""
    if not command:
        return
    mapping = "\n".join(_relocation_map(home, moves, roots))
    try:
        titles = registry.load_all()
    except registry.RegistryError as error:
        report(f"warning: could not update the apps ({error}); reinstall them from the hub")
        return
    for title in titles:
        env = dict(os.environ)
        for name in hub_paths.TITLE_ENV:
            env.pop(name, None)
        env.update(
            TRACKMANIA_MAC_TITLE=title.id,
            TRACKMANIA_MAC_RELOCATION_MAP=mapping,
            **{operation_guard.APP_TOKEN: str(app_fd)},
        )
        result = subprocess.run(list(command), env=env, pass_fds=(app_fd,), check=False)
        if result.returncode != 0:
            report(
                f"warning: the {title.name} apps still point at the old folders; reinstall them from "
                "the hub"
            )


def _mark_prefixes(todo: typing.Sequence[Move], marked: list[Path]) -> None:
    """Give each prefix still to move its title's ownership marker, before it moves.

    Only a port's prefix or one of the first releases lacks it.

    The prefix is then ours at every instant after its rename, and a resumed move
    finds it valid. Markers written here are added to MARKED (a rollback removes them).
    """
    for move in todo:
        if move.kind not in PREFIX_KINDS or move.title is None:
            continue
        if managed_paths.read_marker(move.source, "PREFIX") is not None:
            continue
        text = registry.get(move.title).prefix_marker + "\n"
        if managed_paths.write_marker(move.source, "PREFIX", text):
            marked.append(move.source / markers.PREFIX)


def _unmark(marked: typing.Sequence[Path]) -> None:
    """Remove the markers _mark_prefixes wrote, once their prefixes are back where they were."""
    for path in marked:
        try:
            if not path.is_symlink() and path.is_file():
                path.unlink()
        except OSError:
            pass


def _port_app_dirs(home: Path) -> tuple[Path, ...]:
    """Where a port's app may be: the folders its project wrote it to."""
    return (Path("/Applications"), home / "Applications")


def _owned_entry(path: Path, directory: bool) -> bool:
    info = os.lstat(path)
    kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    return kind and info.st_uid == os.getuid()


def _only(folder: Path, names: typing.Iterable[str]) -> bool:
    allowed = set(names) | {".DS_Store"}
    return all(name in allowed for name in os.listdir(folder))


def _app_root(script: Path, variable: str) -> str | None:
    """The value the app's script exports as VARIABLE (bash printf %q, unescaped)."""
    pattern = re.compile(rf"(?:^|\s){re.escape(variable)}=((?:\\.|[^\s\\'\"$])+)(?:\s|$)")
    for line in script.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("export "):
            match = pattern.search(line)
            if match:
                return re.sub(r"\\(.)", r"\1", match.group(1))
    return None


def _port_app_problem(app: Path, port: legacy.Port, home: Path) -> str | None:
    """None when APP is exactly the app PORT's project writes for this home folder."""
    if app.is_symlink():
        return "a link"
    if not _owned_entry(app, directory=True):
        return "not an app this install made, or owned by another user"
    contents = app / "Contents"
    info = contents / "Info.plist"
    macos = contents / "MacOS"
    resources = contents / "Resources"
    script = macos / port.app_executable
    try:
        shape = (
            _only(app, ["Contents"])
            and _owned_entry(contents, directory=True)
            and _only(contents, ["Info.plist", "MacOS", "Resources"])
            and _owned_entry(info, directory=False)
            and _owned_entry(macos, directory=True)
            and _only(macos, [port.app_executable])
            and _owned_entry(script, directory=False)
            and (
                not os.path.lexists(resources)
                or (
                    _owned_entry(resources, directory=True)
                    and _only(resources, ["AppIcon.icns"])
                    and all(
                        _owned_entry(resources / name, directory=False)
                        for name in os.listdir(resources)
                    )
                )
            )
        )
    except OSError:
        shape = False
    if not shape:
        return "it holds more than that install's app"
    try:
        with info.open("rb") as stream:
            data = plistlib.load(stream)
        root = _app_root(script, port.app_root_variable)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return "its files cannot be read"
    if not isinstance(data, dict) or (
        data.get("CFBundleIdentifier"),
        data.get("CFBundleExecutable"),
    ) != (port.bundle_id, port.app_executable):
        return "belongs to another app"
    if root != str(home.joinpath(*port.root)):
        return "it uses another folder than the one moved"
    return None


def _delete(kind: str, path: Path, kept: list[str], report: typing.Callable[[str], None]) -> None:
    """Delete PATH through the uninstall's checked removal; a failure keeps it, listed."""
    try:
        uninstall.remove([uninstall._remove(kind, path)], report)
    except (OSError, ValueError, RuntimeError) as error:
        kept.append(f"{path} (kept: {error})")


def _delete_expected(
    folder: Path,
    files: str,
    kept: list[str],
    report: typing.Callable[[str], None],
    folders: str | None = None,
    check: typing.Callable[[Path], bool] | None = None,
) -> None:
    """Delete each regular file of FOLDER whose name matches FILES, and each folder
    matching FOLDERS that passes CHECK. Nothing else is touched."""
    if folder.is_symlink() or not folder.is_dir():
        return
    for name in sorted(os.listdir(folder)):
        path = folder / name
        try:
            if re.fullmatch(files, name) and _owned_entry(path, directory=False):
                _delete("leftover", path, kept, report)
            elif (
                folders is not None
                and re.fullmatch(folders, name)
                and _owned_entry(path, directory=True)
                and (check is None or check(path))
            ):
                _delete("leftover", path, kept, report)
        except OSError as error:
            kept.append(f"{path} (kept: {error.strerror or error})")


def _prune(folder: Path, kept: list[str]) -> None:
    """Remove FOLDER when only disposable files are left; else list what is left."""
    if folder.is_symlink() or not folder.is_dir():
        return
    try:
        left = [name for name in sorted(os.listdir(folder)) if name not in DISPOSABLE]
        if left:
            kept.extend(
                f"{folder / name} (kept: not something this hub can remove)" for name in left
            )
            return
        _remove_if_empty(folder, kept)
    except OSError as error:
        kept.append(f"{folder} (kept: {error.strerror or error})")


def _runtime_folder(path: Path) -> bool:
    """A runtime the port's project built or unpacked: only its top-level names, and
    bin/wine unless it is an unfinished `.partial`."""
    if not _only(path, legacy.PORT_RUNTIME_CHILDREN):
        return False
    wine = path / "bin" / "wine"
    return path.name.endswith(".partial") or (wine.is_file() and not wine.is_symlink())


def _source_folder(path: Path) -> bool:
    """A copy of the port's repository its installer unpacked into the cache."""
    return _only(path, legacy.PORT_SOURCE_CHILDREN)


def _launcher_folder(port: legacy.Port) -> typing.Callable[[Path], bool]:
    def check(path: Path) -> bool:
        if not _only(path, legacy.PORT_LAUNCHER_CHILDREN):
            return False
        config = path / "config"
        if os.path.lexists(config) and (
            config.is_symlink()
            or not config.is_dir()
            or not _only(config, legacy.PORT_LAUNCHER_CONFIG)
        ):
            return False
        script = path / "bin" / port.app_executable
        return path.name.endswith(".partial") or (script.is_file() and not script.is_symlink())

    return check


def _check_profile_user(prefix: Path, report: typing.Callable[[str], None]) -> None:
    """Warn when Connect's data is under another Windows user than the one Wine uses now."""
    note = connect.profile_user_note(prefix)
    if note:
        report(note)


def _finish_port(
    home: Path,
    port: legacy.Port,
    prefix: Path,
    kept: list[str],
    report: typing.Callable[[str], None],
) -> None:
    """After a port's prefix moved: carry its saves over, then delete what its project left.

    Only what that project writes is deleted, and a folder only when every top-level
    name in it is one the project puts there: runtime/<version> (with bin/wine) and
    runtime/<version>.partial hold only its runtime's names, launcher and
    launcher.partial only its launcher's (config/ only its dxvk.conf), and the
    cache's source-v<version> only its repository's. ~/Games itself is never removed.

    Best effort: each step that fails is reported and the next one still runs.
    Every step can run again, for a move resumed after a crash.
    """
    userdata = hub_paths.default_userdata(port.title, home)
    root = hub_paths.title_root(port.title, home)
    old_root = home.joinpath(*port.root)

    def step(what: str, action: typing.Callable[[], None]) -> None:
        try:
            action()
        except (OSError, ValueError, RuntimeError, shutil.Error) as error:
            detail = error.strerror if isinstance(error, OSError) and error.strerror else error
            report(f"warning: could not {what} ({detail})")

    def profile() -> None:
        userdata.mkdir(parents=True, exist_ok=True)
        for path in managed_paths.adopt_port_profile(prefix, userdata, home, title=port.title):
            report(f"Updated {path}")

    def documents() -> None:
        connect.import_documents(home, userdata, root, report)
        if os.path.lexists(root / markers.DOCUMENTS_IMPORTED):
            return
        for name in connect.DOCUMENTS_FOLDERS:
            if not os.path.lexists(userdata / name):
                report(
                    f"warning: copy {home / 'Documents' / name} to {userdata / name} yourself in "
                    "Finder, if you have it; the game uses that folder from now on"
                )

    def dxvk_cache() -> None:
        source = old_root / "dxvk-cache" / port.dxvk_cache
        target = prefix / port.dxvk_cache
        if source.is_symlink() or not source.is_file() or os.path.lexists(target):
            return
        managed_paths.rename_exclusive(source, target)
        report(f"Moved {source} to {target}")

    def apps() -> None:
        for folder in _port_app_dirs(home):
            app = folder / port.app_name
            if not os.path.lexists(app):
                continue
            problem = _port_app_problem(app, port, home)
            if problem is None:
                _delete("leftover", app, kept, report)
            else:
                kept.append(f"{app} (kept: {problem})")

    def leftovers() -> None:
        for name, pattern in (
            ("dxvk-cache", legacy.PORT_DXVK_CACHE_FILES),
            ("logs", legacy.PORT_LOG_FILES),
        ):
            _delete_expected(old_root / name, pattern, kept, report)
            _prune(old_root / name, kept)
        _prune(old_root, kept)
        support = home.joinpath(*port.support)
        if not support.is_symlink() and support.is_dir():
            _delete_expected(
                support / "runtime",
                r"(?!)",
                kept,
                report,
                legacy.PORT_RUNTIME_FOLDERS,
                _runtime_folder,
            )
            _prune(support / "runtime", kept)
            _delete_expected(
                support, r"(?!)", kept, report, legacy.PORT_LAUNCHER_FOLDERS, _launcher_folder(port)
            )
            _prune(support, kept)
        cache = home.joinpath(*port.cache)
        _delete_expected(
            cache, legacy.PORT_CACHE_FILES, kept, report, legacy.PORT_CACHE_FOLDERS, _source_folder
        )
        _prune(cache, kept)
        # The folder above the old root (~/Games) stays even when empty: it is the user's.

    step("relink the profile folders in " + str(prefix), profile)
    step("check the Windows user of " + str(prefix), lambda: _check_profile_user(prefix, report))
    step(
        "link Openplanet's folder",
        lambda: connect.link_openplanet_folder(prefix, userdata, report),
    )
    step("copy the Documents folders", documents)
    step("move the DXVK state cache", dxvk_cache)
    step("remove " + port.app_name, apps)
    step("remove the old files", leftovers)


def migrate(
    home: Path | None = None,
    environ: typing.Mapping[str, str] | None = None,
    relink: typing.Sequence[str] | None = None,
    report: typing.Callable[[str], None] | None = None,
) -> int:
    """Move everything (or resume an interrupted move). Returns how many folders moved.

    Raises Blocked (nothing moved), Busy, or OSError after a failure that was
    rolled back (or, if even that failed, left for the next run to resume).
    """
    home = home if home is not None else Path.home()
    environ = environ if environ is not None else os.environ
    report = report or print
    journal_path = _journal_path(home)
    resuming = os.path.lexists(journal_path)
    if resuming:
        moves, roots = _read_journal(journal_path, home)
        states = [_state(move) for move in moves]
        lost = [move for move, state in zip(moves, states, strict=False) if state == "lost"]
        if lost:
            raise Blocked(_lost_message(lost))
        prefixes = [
            move.source if state == "todo" else move.target
            for move, state in zip(moves, states, strict=False)
            if move.kind in PREFIX_KINDS
        ]
        todo = [move for move, state in zip(moves, states, strict=False) if state == "todo"]
        report(f"Finishing an unfinished move into {hub_paths.data_dir(home)}")
        kept: list[str] = []
    else:
        result = plan(home, environ, deep=True)
        if result.blocked:
            raise Blocked("; ".join(result.blocked))
        if not result.moves:
            return 0
        moves = todo = result.moves
        roots = result.roots
        prefixes = result.prefixes
        kept = list(result.kept)
    fds = _locks(prefixes, home)
    try:
        if not resuming:
            _write_journal(
                journal_path,
                {
                    "version": JOURNAL_VERSION,
                    "moves": [move.record() for move in moves],
                    "roots": roots,
                },
            )
        done: list[Move] = []
        created: list[Path] = []
        marked: list[Path] = []
        try:
            _mark_prefixes(todo, marked)
            for move in todo:
                _move(move, created)
                done.append(move)
                report(f"Moved {move.source} to {move.target}")
        except BaseException as error:
            if resuming:
                # Earlier runs moved the rest: going forward is the only way back
                # to one complete layout, so the record stays for the next run.
                raise OSError(
                    f"The move stopped again ({error}). Open the hub again to finish it."
                ) from error
            failures = _rollback(done)
            if not failures:
                _unmark(marked)
            if failures:
                raise OSError(
                    "The move stopped ({}) and some folders could not be moved back ({}). "
                    "Open the hub again to finish the move.".format(error, "; ".join(failures))
                ) from error
            journal_path.unlink()
            for folder in reversed(created):
                try:
                    folder.rmdir()
                except OSError:
                    pass
            if not isinstance(error, Exception):
                raise
            raise OSError(
                f"The move stopped and everything was put back where it was: {error}"
            ) from error
        # Every folder has moved: from here on nothing may leave the move pending.
        # A failure is reported and the record removed, so the hub never loops.
        for move in moves:
            if move.kind in PREFIX_KINDS:
                try:
                    for link in managed_paths.remap_links(move.target, _link_mapping(home, moves)):
                        report(f"Updated {link}")
                    # This release's marker names beside the earlier ones, which stay
                    # for the launcher of that release until the next Update.
                    if move.kind == "prefix":
                        managed_paths.adopt_prefix_markers(move.target, title=move.title)
                except (OSError, ValueError, RuntimeError) as error:
                    report(
                        f"warning: could not update the links in {move.target} ({error}). The game may not find "
                        "its saves until they point at the new saves folder; write a diagnostics "
                        "report from the hub and report it."
                    )
                if move.kind == "prefix" and os.path.lexists(
                    move.target / legacy.FIRST_PREFIX_MARKER
                ):
                    report(
                        "The installed game app comes from a release too old to follow the move. "
                        "Choose Install in the hub before you play again."
                    )
        for move in moves:
            if move.kind == "port-prefix":
                assert move.title is not None
                _finish_port(home, _port_titles()[move.title], move.target, kept, report)
        _relink(home, relink, moves, roots, fds[0], report)
        _remove_build_workspace(home, moves, report)
        _cleanup(home, moves, roots, kept)
        journal_path.unlink()
    finally:
        for fd in fds:
            os.close(fd)
    for line in kept:
        report(f"Kept {line}")
    report(f"Your TrackMania files are now in {hub_paths.data_dir(home)}")
    return len(todo)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("pending", help="exit 0 when files of an earlier release are left, 3 if not")
    sub.add_parser("status", help="print the hub's migration object as JSON")
    sub.add_parser("advice", help="what the CLI says when the move did not finish")
    run = sub.add_parser("run", help="move everything; RELINK runs once per title")
    run.add_argument("relink", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.command == "pending":
            return 0 if status()["state"] != "none" else NOTHING_TO_MOVE
        if args.command == "status":
            print(json.dumps(status(), sort_keys=True))
            return 0
        if args.command == "advice":
            print(advice(status()))
            return 0
        migrate(relink=args.relink or None)
        return 0
    except Busy as error:
        print(f"error: {error}", file=sys.stderr)
        return operation_guard.EXIT_BUSY
    except (Blocked, OSError, ValueError, RuntimeError, registry.RegistryError) as error:
        message = str(error)
        print(
            f"error: {message if uninstall._printable(message) else repr(message)}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
