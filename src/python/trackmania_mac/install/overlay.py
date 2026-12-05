"""Unpack a pinned overlay archive over an installed game folder.

Some titles finish their install by laying a replacement build over the files
the official installers left (config/titles/*.json `overlay`). The archive is
a tar (any compression tarfile reads) or a zip, told apart by its first bytes.
It is hashed and read through one descriptor, and every header is checked
before anything is written: only regular files and folders (no symlinks, also
none recorded in a zip's Unix attributes), no absolute, `..` or colliding
paths, no Python files (a game folder must never be able to supply code to this
project's Python), no setuid, setgid or sticky bits, and a bounded unpacked size
and entry count. A zip entry must also be unencrypted and stored or deflated.

`--root` names an archive folder the game files are in, and may be given more
than once: every entry must lie in one of them, and is taken relative to the
one that holds it, so the folders are unpacked side by side into the game
folder. Two roots may both hold a folder, but never the same file. `--skip`
names a file (relative to the roots) that is checked like the others but never
unpacked; each must be in the archive. `--last` and `--remove` are relative to
the roots as well. Folders that hold a root (an archive's top folder) are
accepted and write nothing.

trackmania_mac.install.game_archive also unpacks a player's game archive with
`apply`: its `ignore` names files outside the root (full archive paths) that
are checked and left out, `keep_out` names folders (the title's save folders,
linked after the unpack) whose folder entries are left out and in which a file
is refused unless skipped, and `label` starts the error messages.

It is unpacked into a staging folder beside the game folder, the merge is
checked against what is already there (no symlinked folders, no folder where
a file goes), and the staged files are moved in. The `--last` file (the game
executable) moves last, so a verified executable means every file is in;
the files the overlay makes obsolete are removed after it.

    python -m trackmania_mac.install.overlay apply ARCHIVE SHA256 GAME_DIR \
        --last GAME_EXE [--remove NAME]... [--root FOLDER]... [--skip PATH]...
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import pathlib
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import typing
import zipfile

from trackmania_mac.install import archives

STAGING_PREFIX = ".trackmania-mac-overlay."
# Unpacked bytes may be at most this many times the archive's own size.
MAX_UNPACK_RATIO = 16
MAX_ENTRIES = 1_000_000
# Names Python could import or run from a folder on sys.path.
PYTHON_SUFFIXES = (".py", ".pyc", ".pyo", ".pth")
FILE_MODE = archives.FILE_MODE
DIR_MODE = archives.DIR_MODE
ZIP_MAGIC = archives.ZIP_MAGIC
ZIP_UNIX = archives.ZIP_UNIX
_Entry = archives.Entry
_zip_entries = archives.zip_entries
_tar_entries = archives.tar_entries
_member_name = archives.member_name
_fold = archives.fold


def _members(
    entries: typing.Iterable[_Entry],
    last: str,
    remove: typing.Sequence[str],
    archive_size: int,
    roots: typing.Sequence[str] = (),
    skip: typing.Sequence[str] = (),
    ignore: typing.Sequence[str] = (),
    keep_out: typing.Sequence[str] = (),
    label: str = "Overlay",
) -> typing.Dict[str, _Entry]:
    """Every entry to unpack by its checked name relative to its root, in archive order."""
    lower = label.lower()
    checked: typing.Dict[str, _Entry] = {}
    spellings: typing.Dict[str, str] = {}
    unpacked = 0
    for count, entry in enumerate(entries, start=1):
        if count > MAX_ENTRIES:
            raise ValueError("The {} has more than {} entries".format(lower, MAX_ENTRIES))
        name = _member_name(entry.name, lower)
        if name.lower().endswith(PYTHON_SUFFIXES):
            raise ValueError("{} entries must not be Python files: {}".format(label, name))
        unpacked += 0 if entry.is_dir else entry.size
        if unpacked > MAX_UNPACK_RATIO * archive_size:
            raise ValueError(
                "The {} unpacks to more than {} times its own size".format(lower, MAX_UNPACK_RATIO)
            )
        if entry.mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX):
            raise ValueError("Unsafe {} permissions: {}".format(lower, name))
        parts = name.split("/")
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            if spellings.setdefault(_fold(prefix), prefix) != prefix:
                raise ValueError("Colliding {} paths: {}".format(lower, name))
        if name in checked:
            raise ValueError("Duplicate {} entry: {}".format(lower, name))
        checked[name] = entry
    # Folders that hold a root, such as an archive's top folder, write nothing.
    above_roots = {
        "/".join(root.split("/")[:index])
        for root in roots
        for index in range(1, root.count("/") + 1)
    }
    members: typing.Dict[str, _Entry] = {}
    relative_spellings: typing.Dict[str, str] = {}
    ignored = set(ignore)
    for name, entry in checked.items():
        if name in roots:
            if not entry.is_dir:
                raise ValueError("The {} folder {} is a file".format(lower, name))
            continue
        root = next((root for root in roots if name.startswith(root + "/")), None)
        if roots and root is None:
            if entry.is_dir and name in above_roots:
                continue
            if name in ignored and not entry.is_dir:
                ignored.discard(name)
                continue
            raise ValueError("{} entry outside {}: {}".format(label, " and ".join(roots), name))
        relative = name[len(root) + 1 :] if root else name
        if len(roots) > 1:
            # Two roots may share a folder, never a file or a spelling.
            parts = relative.split("/")
            for index in range(1, len(parts) + 1):
                prefix = "/".join(parts[:index])
                if relative_spellings.setdefault(_fold(prefix), prefix) != prefix:
                    raise ValueError("Colliding {} paths: {}".format(lower, name))
            if relative in members:
                if not (members[relative].is_dir and entry.is_dir):
                    raise ValueError("Colliding {} paths: {}".format(lower, name))
                continue
        members[relative] = entry
    if ignored:
        raise ValueError(
            "The {} does not contain {}, which it should leave out".format(lower, min(ignored))
        )
    for name in members:
        for parent in pathlib.PurePosixPath(name).parents:
            ancestor = members.get(parent.as_posix())
            if ancestor is not None and not ancestor.is_dir:
                raise ValueError("{} writes through a file: {}".format(label, name))
    for name in skip:
        skipped = members.get(name)
        if skipped is None or skipped.is_dir:
            raise ValueError("The {} does not contain {}, which it should skip".format(lower, name))
        del members[name]
    # Folders the game keeps elsewhere (its save folders, linked after the unpack)
    # are never written: their own folder entries are left out, and a file in one
    # is refused unless it is skipped.
    kept_out = [_fold(folder) for folder in keep_out]
    for name in list(members):
        spelled = _fold(name)
        if not any(spelled == folder or spelled.startswith(folder + "/") for folder in kept_out):
            continue
        if not members[name].is_dir:
            raise ValueError("The {} has a file in a save folder: {}".format(lower, name))
        del members[name]
    final = members.get(last)
    if final is None or final.is_dir:
        raise ValueError("The {} does not contain {}".format(lower, last))
    folded = {_fold(name) for name in members}
    for name in remove:
        if _fold(name) in folded:
            raise ValueError(
                "The {} itself contains {}, which it should remove".format(lower, name)
            )
    return members


def _check_target(dest: pathlib.Path, name: str, is_dir: bool) -> None:
    """The merge may not pass through a symlink or replace a folder with a file."""
    path = dest
    for part in name.split("/")[:-1]:
        path = path / part
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Not a plain folder in the game folder: {}".format(path))
    target = dest / name
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return
    if is_dir and not stat.S_ISDIR(info.st_mode):
        raise ValueError("Not a plain folder in the game folder: {}".format(target))
    if not is_dir and not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
        raise ValueError("A folder or special file is in the way: {}".format(target))


def _remove(dest: pathlib.Path, name: str) -> None:
    path = dest / name
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        raise ValueError("Refusing to remove a folder: {}".format(path))
    path.unlink()


def _sweep_staging(parent: pathlib.Path) -> None:
    """Remove staging folders a killed run left; the prefix lock rules out a live one."""
    pattern = re.compile(re.escape(STAGING_PREFIX) + r"[A-Za-z0-9_]+")
    for child in os.listdir(parent):
        path = parent / child
        if not pattern.fullmatch(child):
            continue
        info = os.lstat(path)
        if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid():
            shutil.rmtree(path)


def apply(
    archive: typing.Union[str, typing.BinaryIO],
    expected: str,
    game_dir: str,
    last: str,
    remove: typing.Sequence[str] = (),
    roots: typing.Sequence[str] = (),
    skip: typing.Sequence[str] = (),
    ignore: typing.Sequence[str] = (),
    keep_out: typing.Sequence[str] = (),
    label: str = "Overlay",
) -> None:
    """Unpack ARCHIVE over GAME_DIR (see the module docstring). ARCHIVE is a
    path, or a binary file already open for reading (read from its start and
    left open), so a caller that checked the open file hashes that file. ignore names
    files outside every root, as full archive paths, that are checked and left
    out; keep_out names folders, relative to the roots, that are never written.
    label starts the error messages ("Overlay", "Game archive")."""
    lower = label.lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Invalid {} SHA-256".format(lower))
    last = _member_name(last, lower)
    roots = [_member_name(root, lower) for root in roots]
    for index, root in enumerate(roots):
        for other in roots[:index]:
            if (
                _fold(root) == _fold(other)
                or (root + "/").startswith(other + "/")
                or (other + "/").startswith(root + "/")
            ):
                raise ValueError(
                    "{} folders must differ and not lie inside each other".format(label)
                )
    skip = [_member_name(name, lower) for name in skip]
    if last in skip:
        raise ValueError("The {} cannot skip {}".format(lower, last))
    ignore = [_member_name(name, lower) for name in ignore]
    keep_out = [_member_name(name, lower) for name in keep_out]
    for name in remove:
        if "/" in name or _member_name(name, lower) != name:
            raise ValueError("Unsafe file to remove: {!r}".format(name))
    dest = pathlib.Path(game_dir)
    info = os.lstat(dest)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("The game folder is not a plain folder: {}".format(dest))
    if isinstance(archive, str):
        opened: typing.ContextManager[typing.BinaryIO] = pathlib.Path(archive).open("rb")
    else:
        opened = contextlib.nullcontext(archive)
    with opened as stream:
        stream.seek(0)
        checksum = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
        if checksum.hexdigest() != expected:
            raise ValueError("{} SHA-256 mismatch".format(_archive_label(label)))
        archive_size = os.fstat(stream.fileno()).st_size
        stream.seek(0)
        is_zip = stream.read(len(ZIP_MAGIC)) == ZIP_MAGIC
        stream.seek(0)
        with contextlib.ExitStack() as stack:
            if is_zip:
                entries = _zip_entries(stack.enter_context(zipfile.ZipFile(stream)), label)
            else:
                entries = _tar_entries(
                    stack.enter_context(tarfile.open(fileobj=stream, mode="r:*")), label
                )
            members = _members(
                entries, last, remove, archive_size, roots, skip, ignore, keep_out, label
            )
            _merge(dest, members, last, remove, label)


def _archive_label(label: str) -> str:
    """ "Overlay archive" for an overlay, else the label itself ("Game archive")."""
    return label if label.lower().endswith("archive") else label + " archive"


def _merge(
    dest: pathlib.Path,
    members: typing.Dict[str, _Entry],
    last: str,
    remove: typing.Sequence[str],
    label: str = "Overlay",
) -> None:
    """Check the merge against the game folder, stage every file, then move them in."""
    for name, entry in members.items():
        _check_target(dest, name, entry.is_dir)
    # Removal runs after the merge, so refuse a folder before anything moves.
    for name in remove:
        if (dest / name).is_dir() and not (dest / name).is_symlink():
            raise ValueError("Refusing to remove a folder: {}".format(dest / name))
    _sweep_staging(dest.parent)
    staging = pathlib.Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=str(dest.parent)))
    try:
        for name, entry in members.items():
            path = staging / name
            if entry.is_dir:
                path.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
                continue
            path.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
            source = entry.open()
            if source is None:  # Only non-regular members have no data.
                raise ValueError("Cannot read {} entry: {}".format(label.lower(), name))
            with source, path.open("xb") as target:
                shutil.copyfileobj(source, target)
                if target.tell() != entry.size:
                    raise ValueError("{} entry has the wrong size: {}".format(label, name))
            path.chmod(FILE_MODE)
        files = [name for name, entry in members.items() if not entry.is_dir]
        files.sort(key=lambda name: name == last)
        for name, entry in members.items():
            if entry.is_dir:
                (dest / name).mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
        for name in files:
            (dest / name).parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
            os.replace(staging / name, dest / name)
        for name in remove:
            _remove(dest, name)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main(argv: typing.Optional[typing.List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Unpack a pinned overlay over a game folder.")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("apply")
    command.add_argument("archive")
    command.add_argument("sha256")
    command.add_argument("game_dir")
    command.add_argument("--last", required=True)
    command.add_argument("--remove", action="append", default=[])
    command.add_argument("--root", action="append", default=[])
    command.add_argument("--skip", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        apply(
            args.archive, args.sha256, args.game_dir, args.last, args.remove, args.root, args.skip
        )
    except (ValueError, OSError, tarfile.TarError, zipfile.BadZipFile, UnicodeError) as error:
        print("error: {}".format(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
