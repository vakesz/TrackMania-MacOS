"""Rename one title's installed Game app.

`python -m trackmania_mac.guard.app_rename rename ROOT GAME_APP
(--name=NAME | --reset)` moves the wrapper to the name a base name gives
(trackmania_mac.app.names) and records it in ROOT's `app-name` file; --reset,
or a name equal to the registry's, goes back to the registry name and removes
the file. The shell runs it holding the title's prefix and app locks, after it
removed the Settings app an earlier release installed (uninstall
retire-settings-app), which keeps its old name otherwise.

Only our own wrapper of this title moves (the check uninstall uses), never onto
anything that exists, and never onto a name another title's app has or would
have. A move keeps the bundle's inode, so the Dock usually follows it. A
failure puts back what moved. On success stdout holds shell assignments of the
new path and whether anything changed.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shlex
import sys
import typing
from pathlib import Path

from trackmania_mac.app import names
from trackmania_mac.hub import paths as hub_paths
from trackmania_mac.hub import registry

from . import managed_paths
from . import uninstall


class Result(typing.NamedTuple):
    game: Path
    changed: bool


def _same(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _taken(title: registry.Title, titles: typing.Sequence[registry.Title]) -> dict[str, str]:
    """{key: other title's name} for every app name another title has or would have."""
    taken: dict[str, str] = {}
    for other in titles:
        if other.id == title.id:
            continue
        found = {other.app_name, names.effective(other, hub_paths.title_root(other.id)).game}
        for name in found:
            taken.setdefault(names.key(name), other.name)
    return taken


def _move(source: Path, target: Path) -> None:
    """Rename SOURCE to TARGET without ever replacing anything; a target that is
    SOURCE itself (a change of case on APFS) is the one exception."""
    if os.path.lexists(target):
        if not _same(source, target):
            raise FileExistsError(f"{target} already exists")
        os.rename(source, target)
    else:
        managed_paths.rename_exclusive(source, target)


def _write_name(root: Path, base: str | None) -> None:
    """Record BASE in ROOT's app-name file atomically, or remove the file for None."""
    path = root / names.FILE
    if base is None:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        return
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / f".{names.FILE}.{secrets.token_hex(4)}"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write((base + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def rename(root: str, game_app: str, name: str | None) -> Result:
    """Give the title's Game app the name NAME gives (None: the registry's).

    Raises ValueError/OSError (or RegistryError) and changes nothing when a
    check fails; a failure while moving puts back what moved.
    """
    title, titles = uninstall.load_titles()
    root_path = Path(root)
    game = Path(game_app)
    entry = uninstall.app_entry(game_app, title, "game-app", root_path)
    if entry is None:
        raise ValueError(f"{game_app} is not installed. Install the app first.")
    if entry.verb != "remove":
        raise ValueError(f"Refusing to rename {entry.path}: {entry.reason}")

    base = None if name is None else names.validate(name)
    if base is not None and names.key(base) == names.key(names.default_base(title)):
        base = None  # The registry's own name: the same as a reset.
    target = game.parent / (title.app_name if base is None else names.file_names(base)[0])

    other = _taken(title, titles).get(names.key(target.name))
    if other is not None:
        raise ValueError(f"{other} uses the name {target.name}. Choose another name.")
    if game.name != target.name and os.path.lexists(target) and not _same(game, target):
        raise ValueError(f"{target} already exists. Choose another name.")
    managed_paths.check_layout([str(target)], apps=True)

    current = names.effective(title, root_path)
    recorded = current.base if current.custom else None
    file_current = recorded == base and current.problem is None
    if game.name == target.name and file_current:
        return Result(target, False)

    moved = False
    try:
        if game.name != target.name:
            _move(game, target)
            moved = True
        _write_name(root_path, base)
    except BaseException:
        if moved:
            try:
                _move(target, game)
            except OSError as error:
                print(f"warning: cannot move {target} back: {error}", file=sys.stderr)
        raise
    return Result(target, moved)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("rename",))
    parser.add_argument("root")
    parser.add_argument("game_app")
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--name")
    choice.add_argument("--reset", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = rename(args.root, args.game_app, None if args.reset else args.name)
    except (OSError, ValueError, RuntimeError, registry.RegistryError) as error:
        message = str(error)
        shown = message if uninstall._printable(message) else repr(message)
        print(f"error: {shown}", file=sys.stderr)
        return 1
    print(f"_trackmania_mac_renamed_app={shlex.quote(str(result.game))}")
    print(f"_trackmania_mac_renamed={int(result.changed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
