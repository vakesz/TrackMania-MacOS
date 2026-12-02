"""Checks shared by the modules that unpack a pinned archive (overlay, track_pack).

`zip_entries` reads a zip's headers and refuses what neither module ever
unpacks: encrypted entries, compression other than stored or deflated, and
symlinks or special files recorded in an entry's Unix attributes.
`tar_entries` refuses tar entries other than regular files and folders.
`member_name` refuses absolute, `..`, backslash and control-character paths.
`label` starts each error message, so each module keeps its own wording.

`rar_as_tar` reads a RAR4 archive (only track packs use it) with macOS's own
`/usr/bin/bsdtar` (libarchive), which rewrites every entry, unchanged, as a pax
tar in an unlinked temporary file: no name is altered (`-P`), and symlinks or
links stay links, so `tar_entries` and `member_name` refuse them as for any tar.
"""

from __future__ import annotations

import functools
import os
import stat
import subprocess
import tarfile
import tempfile
import typing
import unicodedata
import zipfile

FILE_MODE = 0o644
DIR_MODE = 0o755
ZIP_MAGIC = b"PK\x03\x04"
RAR4_MAGIC = b"Rar!\x1a\x07\x00"
# Shipped with macOS; an absolute path, so PATH never picks another program.
BSDTAR = "/usr/bin/bsdtar"
# The most a pax tar adds to each entry: its headers and the padding of its data.
TAR_ENTRY_OVERHEAD = 2048
CHUNK = 1024 * 1024
# Zip compression methods accepted.
ZIP_METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
# ZipInfo.create_system of an entry whose external attributes hold a Unix mode.
ZIP_UNIX = 3


class Entry(typing.NamedTuple):
    """One archive entry, whatever the format: its raw name, kind, size and mode."""

    name: str
    is_dir: bool
    size: int
    mode: int
    open: typing.Callable[[], typing.Optional[typing.IO[bytes]]]


def zip_entries(archive: zipfile.ZipFile, label: str = "Overlay") -> typing.Iterator[Entry]:
    for info in archive.infolist():
        name = info.filename
        is_dir = name.endswith("/")
        if info.flag_bits & 0x1:
            raise ValueError("{} entries must not be encrypted: {}".format(label, name))
        if info.compress_type not in ZIP_METHODS:
            raise ValueError("Unsupported {} compression: {}".format(label.lower(), name))
        mode = (DIR_MODE if is_dir else FILE_MODE) | (stat.S_IFDIR if is_dir else stat.S_IFREG)
        if info.create_system == ZIP_UNIX and info.external_attr >> 16:
            mode = info.external_attr >> 16
        kind = stat.S_IFMT(mode)
        if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise ValueError("{} entries must be files or folders: {}".format(label, name))
        if kind and stat.S_ISDIR(mode) != is_dir:
            raise ValueError("{} entries must be files or folders: {}".format(label, name))
        yield Entry(
            name,
            is_dir,
            0 if is_dir else info.file_size,
            mode,
            functools.partial(archive.open, info),
        )


def tar_entries(tar: tarfile.TarFile, label: str = "Overlay") -> typing.Iterator[Entry]:
    for member in tar:
        if not (member.isreg() or member.isdir()):
            raise ValueError("{} entries must be files or folders: {}".format(label, member.name))
        yield Entry(
            member.name,
            member.isdir(),
            member.size if member.isreg() else 0,
            member.mode,
            functools.partial(tar.extractfile, member),
        )


def rar_as_tar(stream: typing.BinaryIO, limit: int, label: str) -> typing.BinaryIO:
    """The RAR archive STREAM (a file, read from its start) as a pax tar.

    bsdtar reads the archive from STREAM's own descriptor, the one that was
    hashed, and writes into an unlinked temporary file, which the caller
    closes. ValueError when bsdtar fails or writes more than LIMIT bytes."""
    # bsdtar reads the descriptor itself, so its own offset must be the start:
    # a buffered seek back into what was already read leaves it elsewhere.
    descriptor = stream.fileno()
    os.lseek(descriptor, 0, os.SEEK_SET)
    output = tempfile.TemporaryFile()
    errors = tempfile.TemporaryFile()
    try:
        process = subprocess.Popen(
            [BSDTAR, "-c", "-f", "-", "--format", "pax", "-P", "@-"],
            stdin=descriptor,
            stdout=subprocess.PIPE,
            stderr=errors,
            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
        )
        pipe = typing.cast(typing.IO[bytes], process.stdout)
        with pipe:
            written = 0
            for chunk in iter(lambda: pipe.read(CHUNK), b""):
                written += len(chunk)
                if written > limit:
                    process.kill()
                    process.wait()
                    raise ValueError("The {} unpacks to more than it may".format(label.lower()))
                output.write(chunk)
        if process.wait() != 0:
            errors.seek(0)
            detail = errors.read(4096).decode("utf-8", "replace").strip().splitlines()
            raise ValueError(
                "Cannot read the {} RAR archive{}".format(
                    label.lower(), ": " + detail[0] if detail else ""
                )
            )
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise
    finally:
        errors.close()


def member_name(name: str, label: str = "overlay") -> str:
    """A relative archive path with no traversal, backslash or control bytes."""
    name = name[:-1] if name.endswith("/") else name
    if (
        not name
        or name.startswith("/")
        or "\\" in name
        or any(ord(char) < 32 or ord(char) == 127 for char in name)
        or any(part in ("", ".", "..") for part in name.split("/"))
    ):
        raise ValueError("Unsafe {} path: {!r}".format(label, name))
    return name


def fold(name: str) -> str:
    # macOS compares names case- and normalization-insensitively.
    return unicodedata.normalize("NFD", name).casefold()
