"""Unpack a game archive the player brings into an archive title's game folder.

A title with installer kind `archive` (config/titles/*.json) is installed from
an archive the player downloaded themselves, such as a community repack of a
game that is no longer sold. The hub has no copy to download, so it pins the
whole file instead: `source_size` and `source_sha256`. `source_archive` says
how it is unpacked: `root` is the archive folder that holds the game folder,
`skip` the files in it (relative to root) that are checked but never unpacked,
such as a bundled `d3d9.dll` that would sit in front of D9VK or a previous
owner's profile, and `ignore` the files outside root (full archive paths) that
are checked and left out, such as a readme beside the game folder.

The file is read where it is, through one descriptor: it is opened once
(non-blocking, so a FIFO put in its place cannot hang the import), and that
open file must be a regular file of exactly `source_size` bytes (a quick check
that names the wrong file before any hashing). trackmania_mac.install.overlay
then hashes and unpacks the same open file with every entry check it applies
to an overlay.

The game folder must not already hold a file the archive leaves out (`skip`),
in any case: a stopped earlier attempt or another build could have left a
`d3d9.dll` that would load in front of D9VK, or StarForce files, and the unpack
would leave them in place. Such a folder is refused before anything is written;
uninstalling the title clears it. Skipped files inside the save folders are
not checked, since those folders hold the player's own files. The title's
`game_save_dirs` are never written: their folder entries are left out, and the
import links them to the saves folder afterwards (trackmania_mac.install.game_saves);
a file in one that is not skipped is refused. The game executable moves into
place last, so a game folder that has it holds every file.

    python -m trackmania_mac.install.game_archive apply ARCHIVE GAME_DIR
    python -m trackmania_mac.install.game_archive check ARCHIVE GAME_DIR

The title is TRACKMANIA_MAC_TITLE, read from the registry. `apply` changes files
and needs the prefix operation lock; it exits 0 when the files are in and 1 on
an error, with one `error:` line. `check` only reads: it runs the file and
game folder checks `apply` starts with (a regular file of `source_size` bytes,
no leftover file the archive leaves out; the game folder may be missing), so the
import can refuse a wrong file before it downloads anything. It does not hash
the file; `apply` does.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import stat
import sys
import tarfile
import typing
import zipfile

from trackmania_mac.guard import managed_paths
from trackmania_mac.hub import registry
from trackmania_mac.install import archives, overlay

LABEL = "Game archive"


def _find(game_dir: str, relative: str) -> typing.Optional[str]:
    """The path of RELATIVE in GAME_DIR under any spelling, or None. Symlinks
    are never followed: a part that is not a plain folder ends the search."""
    folder = game_dir
    parts = relative.split("/")
    for index, part in enumerate(parts):
        wanted = archives.fold(part)
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            return None
        match = next((name for name in names if archives.fold(name) == wanted), None)
        if match is None:
            return None
        path = os.path.join(folder, match)
        if index == len(parts) - 1:
            return path
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            return None
        folder = path
    return None


def check_clean(game_dir: str, title: registry.Title) -> None:
    """Refuse a game folder that already holds a file the archive leaves out."""
    spec = title.source_archive
    if spec is None:
        return
    saves = [archives.fold(folder) for folder in title.game_save_dirs]
    for relative in spec.skip:
        folded = archives.fold(relative)
        if any(folded.startswith(folder + "/") for folder in saves):
            continue
        found = _find(game_dir, relative)
        if found is not None:
            raise ValueError(
                "The game folder already has {}, which the {} install leaves out. "
                "Uninstall {} from the hub, then install from the archive again.".format(
                    found, title.name, title.name
                )
            )


@contextlib.contextmanager
def _open(archive: str, title: registry.Title) -> typing.Iterator[typing.BinaryIO]:
    """ARCHIVE opened once, as a regular file of exactly the title's `source_size`."""
    not_a_file = "Choose the game archive file, not a folder or special file: {}".format(archive)
    descriptor = os.open(archive, os.O_RDONLY | os.O_NONBLOCK)
    # The open file is the one checked, hashed and unpacked. It is checked
    # before it becomes a Python file, which refuses a folder with its own error.
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(not_a_file)
        stream = os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise
    with stream:
        if info.st_size != title.source_size:
            raise ValueError(
                "This is not the {} archive the hub knows: it has {} bytes, not {}".format(
                    title.name, info.st_size, title.source_size
                )
            )
        yield stream


def _archive_spec(title: registry.Title) -> registry.SourceArchive:
    spec = title.source_archive
    if title.installer != registry.ARCHIVE_INSTALLER or spec is None:
        raise ValueError("{} is not installed from a game archive".format(title.name))
    return spec


def check(archive: str, game_dir: str, title: registry.Title) -> None:
    """Refuse a wrong file or a dirty game folder before anything is downloaded
    or written: ARCHIVE must be a regular file of the pinned size, and GAME_DIR
    (which may not exist yet) must hold no file the archive leaves out. The hash
    is checked by `apply`."""
    _archive_spec(title)
    with _open(archive, title):
        pass
    check_clean(game_dir, title)


def apply(archive: str, game_dir: str, title: registry.Title) -> None:
    """Unpack ARCHIVE, which must be the title's pinned archive, into GAME_DIR."""
    spec = _archive_spec(title)
    # The registry requires both pins for an archive title.
    expected = typing.cast(str, title.source_sha256)
    check_clean(game_dir, title)
    with _open(archive, title) as stream:
        overlay.apply(
            stream,
            expected,
            game_dir,
            title.game_exe,
            root=spec.root,
            skip=spec.skip,
            ignore=spec.ignore,
            keep_out=title.game_save_dirs,
            label=LABEL,
        )


def main(argv: typing.Optional[typing.List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("apply", "check"):
        command = commands.add_parser(name)
        command.add_argument("archive")
        command.add_argument("game_dir")
    args = parser.parse_args(argv)
    run = apply if args.command == "apply" else check
    try:
        run(args.archive, args.game_dir, registry.get(managed_paths._current_title()))
    except (
        OSError,
        ValueError,
        registry.RegistryError,
        tarfile.TarError,
        zipfile.BadZipFile,
        UnicodeError,
    ) as error:
        print("error: {}".format(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
