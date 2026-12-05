"""Set the game's full-screen resolution in its settings file (Default.SystemConfig.Gbx).

The hub's Resolution preset (launch option TRACKMANIA_MAC_RESOLUTION) is
`native` or `retina`: at each Play the game's full-screen size becomes the
main display's current size, in points for `native` and in pixels for
`retina`, and the game starts full screen. The Wine Mac driver never changes
the display mode, so the display's own size is the one full-screen size that
fills the screen. `game` leaves the file alone; play.sh does not call this then.

Where the file is comes from the registry, as for the seeds:

- `text-2006` (registry `game_system_config`: Nations ESWC, Sunrise eXtreme):
  the text GBX in the game folder, described in install/system_config.py.
- `forever` (component `system-config`: Nations and United Forever): the binary
  GBX in USERDATA/<user_subdir>/Config, laid out as build/game_profile.py writes it.

In both, chunk 0x0B005020 (IsSafeMode, then the display node's chunks inline,
ended by facade01) holds chunk 0x0B013001, whose fields are ScreenSizeFS (width,
height), ScreenSizeWin, ColorDepth, Antialiasing, RefreshRate, VSync and
FullScreen (GBX.NET CSystemConfigDisplay). Only the width, height and FullScreen
values change, and in the text format the two chunk lengths that cover them;
every other byte stays as it was. The file can hold master-server credentials
(chunk 0x0B005012), so nothing here prints or logs its contents.

The walk follows every chunk by its length and refuses anything it does not
fully understand: another header, a compressed body (the Forever engine's
`BUCR`), a chunk without the skip marker, lengths that do not add up, a missing
or repeated display chunk, or bytes after the end. A refused file is never
written.

The first write links the file's original to `<name>.trackmania-mac-backup`
beside it; an existing backup (or anything at that name) is never replaced. The
new file is written to a temporary file in the same folder and renamed into
place, so it is complete or not changed at all. Callers hold the prefix lock.

    python -m trackmania_mac.install.display_config apply GAME_DIR USERDATA native|retina

The title is TRACKMANIA_MAC_TITLE. Exit status 0 when the file was set, already
set or is missing (the game then uses its own defaults), 1 on an error.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import os
import pathlib
import stat
import struct
import sys
import tempfile
import typing

from trackmania_mac.guard import managed_paths
from trackmania_mac.hub import registry
from trackmania_mac.install import system_config

TEXT_2006 = "text-2006"
FOREVER = "forever"
RESOLUTIONS = ("native", "retina")
BACKUP_SUFFIX = ".trackmania-mac-backup"
TEMP_PREFIX = ".trackmania-mac-display-config."
FOREVER_HEADER = b"GBX\x06\x00BUUR"
# The Forever header with a compressed body: valid for the game, not editable here.
FOREVER_COMPRESSED = b"GBX\x06\x00BUCR"
CONFIG_CLASS = 0x0B005000
DISPLAY_NODE = 0x0B005020
DISPLAY_CHUNK = 0x0B013001
END = 0xFACADE01
SKIP = b"PIKS"
# ScreenSizeFS width and height, then FullScreen: the 0th, 1st and 7th field.
FIELD_COUNT = 8
FULLSCREEN_FIELD = 7
_INT_MAX = 0x7FFFFFFF


class DisplayConfigError(ValueError):
    """The file is not one this module can change; its contents are never named."""


class Target(typing.NamedTuple):
    path: pathlib.Path
    format: str


def target(title: registry.Title, game_dir: str, userdata: str) -> typing.Optional[Target]:
    """The title's settings file and its format, or None when it has none we know."""
    if title.game_system_config is not None:
        if title.game_system_config.format != TEXT_2006:
            return None
        return Target(pathlib.Path(game_dir) / title.game_system_config.file, TEXT_2006)
    if "system-config" in title.components:
        folder = pathlib.Path(userdata) / title.user_subdir / "Config"
        return Target(folder / system_config.SYSTEM_CONFIG_FILE, FOREVER)
    return None


def editable(found: Target) -> bool:
    """False when the file exists but its header is not one set_display can change.

    Only the header is read, so a refusal of the body still happens at Play.
    A missing file counts as editable: install seeds one in a known form.
    """
    data = _read(found.path, missing_ok=True)
    if data is None:
        return True
    header = system_config.TEXT_2006_HEADER if found.format == TEXT_2006 else FOREVER_HEADER
    return data.startswith(header)


def _size(width: int, height: int) -> None:
    for value in (width, height):
        if type(value) is not int or not 1 <= value <= _INT_MAX:
            raise ValueError("The display size must be positive integers")


# --- text-2006 -------------------------------------------------------------------


def _text_chunks(
    tokens: typing.List[bytes], index: int, end: int
) -> typing.Iterator[typing.Tuple[int, int, int]]:
    """(id index, first token index, end index) of each chunk until a facade01 at END.

    Stops after yielding the last chunk; the facade01 must be the token at END.
    """
    while True:
        if index > end or index >= len(tokens):
            raise DisplayConfigError("a chunk list has no end marker")
        if tokens[index] == system_config.END.encode():
            if index != end:
                raise DisplayConfigError("a chunk list ends early")
            return
        if index + 3 > end or tokens[index + 1] != system_config.SKIP.encode():
            raise DisplayConfigError("a chunk has no skip marker")
        length = tokens[index + 2]
        if not length.isdigit():
            raise DisplayConfigError("a chunk length is not a number")
        remaining = int(length)
        first = cursor = index + 3
        while remaining > 0 and cursor < end:
            remaining -= len(tokens[cursor]) + 2
            cursor += 1
        if remaining != 0:
            raise DisplayConfigError("a chunk length does not match its tokens")
        yield index, first, cursor
        index = cursor


def _token_length(tokens: typing.List[bytes]) -> bytes:
    return str(sum(len(token) + 2 for token in tokens)).encode()


def _set_text(data: bytes, width: int, height: int) -> bytes:
    header = system_config.TEXT_2006_HEADER
    if not data.startswith(header):
        raise DisplayConfigError("not a text settings file")
    tokens = data[len(header) :].split(b"\r\n")
    # The class, its three header fields, the chunks, facade01 and an empty last token.
    if len(tokens) < 6 or tokens[0] != system_config.SYSTEM_CONFIG_CLASS.encode():
        raise DisplayConfigError("not a settings file")
    if tokens[-1] != b"" or tokens[-2] != system_config.END.encode():
        raise DisplayConfigError("the file does not end as expected")
    nodes = [
        chunk
        for chunk in _text_chunks(tokens, 4, len(tokens) - 2)
        if tokens[chunk[0]] == b"b005020"
    ]
    if len(nodes) != 1:
        raise DisplayConfigError("the file has no single display node")
    node, node_first, node_end = nodes[0]
    if tokens[node_first] not in (b"True", b"False") or tokens[node_end - 1] != b"facade01":
        raise DisplayConfigError("the display node is not as expected")
    displays = [
        chunk
        for chunk in _text_chunks(tokens, node_first + 1, node_end - 1)
        if tokens[chunk[0]] == b"b013001"
    ]
    if len(displays) != 1:
        raise DisplayConfigError("the display node has no single display chunk")
    chunk, first, chunk_end = displays[0]
    fields = tokens[first:chunk_end]
    if (
        len(fields) < FIELD_COUNT
        or not all(field.isdigit() for field in fields[:2])
        or fields[FULLSCREEN_FIELD] not in (b"True", b"False")
    ):
        raise DisplayConfigError("the display chunk is not as expected")
    tokens[first] = str(width).encode()
    tokens[first + 1] = str(height).encode()
    tokens[first + FULLSCREEN_FIELD] = b"True"
    tokens[chunk + 2] = _token_length(tokens[first:chunk_end])
    tokens[node + 2] = _token_length(tokens[node_first:node_end])
    return header + b"\r\n".join(tokens)


# --- forever ---------------------------------------------------------------------


def _binary_chunks(
    data: bytes, offset: int, end: int
) -> typing.Iterator[typing.Tuple[int, int, int]]:
    """(chunk id, data offset, data end) of each chunk until a facade01 ending at END."""
    while True:
        if offset + 4 > end:
            raise DisplayConfigError("a chunk list has no end marker")
        (ident,) = struct.unpack_from("<I", data, offset)
        if ident == END:
            if offset + 4 != end:
                raise DisplayConfigError("a chunk list ends early")
            return
        if offset + 12 > end or data[offset + 4 : offset + 8] != SKIP:
            raise DisplayConfigError("a chunk has no skip marker")
        (length,) = struct.unpack_from("<I", data, offset + 8)
        start = offset + 12
        if start + length > end:
            raise DisplayConfigError("a chunk length runs past its end")
        yield ident, start, start + length
        offset = start + length


def _set_forever(data: bytes, width: int, height: int) -> bytes:
    if data.startswith(FOREVER_COMPRESSED):
        raise DisplayConfigError("the settings file is compressed")
    if not data.startswith(FOREVER_HEADER):
        raise DisplayConfigError("not a binary settings file")
    offset = len(FOREVER_HEADER)
    if len(data) < offset + 8:
        raise DisplayConfigError("the file is truncated")
    ident, user_size = struct.unpack_from("<II", data, offset)
    offset += 8 + user_size
    if ident != CONFIG_CLASS or len(data) < offset + 8:
        raise DisplayConfigError("not a settings file")
    nodes, external = struct.unpack_from("<II", data, offset)
    offset += 8
    if nodes < 1 or external != 0:
        raise DisplayConfigError("the file references other files")
    found = [chunk for chunk in _binary_chunks(data, offset, len(data)) if chunk[0] == DISPLAY_NODE]
    if len(found) != 1:
        raise DisplayConfigError("the file has no single display node")
    _, start, end = found[0]
    # IsSafeMode, then the display node's chunks and their facade01.
    if end - start < 8 or struct.unpack_from("<I", data, start)[0] not in (0, 1):
        raise DisplayConfigError("the display node is not as expected")
    displays = [
        chunk for chunk in _binary_chunks(data, start + 4, end) if chunk[0] == DISPLAY_CHUNK
    ]
    if len(displays) != 1:
        raise DisplayConfigError("the display node has no single display chunk")
    _, first, chunk_end = displays[0]
    if chunk_end - first < 4 * FIELD_COUNT:
        raise DisplayConfigError("the display chunk is not as expected")
    fullscreen = first + 4 * FULLSCREEN_FIELD
    if struct.unpack_from("<I", data, fullscreen)[0] not in (0, 1):
        raise DisplayConfigError("the display chunk is not as expected")
    out = bytearray(data)
    struct.pack_into("<II", out, first, width, height)
    struct.pack_into("<I", out, fullscreen, 1)
    return bytes(out)


SETTERS: typing.Dict[str, typing.Callable[[bytes, int, int], bytes]] = {
    TEXT_2006: _set_text,
    FOREVER: _set_forever,
}


def set_display(data: bytes, format_name: str, width: int, height: int) -> bytes:
    """DATA with the full-screen size WIDTHxHEIGHT and full screen on; see the module docs."""
    _size(width, height)
    if format_name not in SETTERS:
        raise ValueError(f"Unknown settings format: {format_name}")
    return SETTERS[format_name](data, width, height)


# --- the display -----------------------------------------------------------------


def main_display_size(retina: bool) -> typing.Tuple[int, int]:
    """The main display's current mode: in pixels for RETINA, else in points.

    The main display is the one with the menu bar, the one Wine's Mac driver
    uses as the primary display.
    """
    library = ctypes.cdll.LoadLibrary(
        "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
    )
    library.CGMainDisplayID.restype = ctypes.c_uint32
    library.CGDisplayCopyDisplayMode.argtypes = [ctypes.c_uint32]
    library.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
    library.CGDisplayModeRelease.argtypes = [ctypes.c_void_p]
    library.CGDisplayModeRelease.restype = None
    names = ("PixelWidth", "PixelHeight") if retina else ("Width", "Height")
    getters = [getattr(library, "CGDisplayModeGet" + name) for name in names]
    for getter in getters:
        getter.argtypes = [ctypes.c_void_p]
        getter.restype = ctypes.c_size_t
    mode = library.CGDisplayCopyDisplayMode(library.CGMainDisplayID())
    if not mode:
        raise OSError("The main display's mode cannot be read")
    try:
        width, height = (int(getter(mode)) for getter in getters)
    finally:
        library.CGDisplayModeRelease(mode)
    _size(width, height)
    return width, height


# --- the file --------------------------------------------------------------------


def _folder(path: pathlib.Path) -> pathlib.Path:
    folder = path.parent
    if not folder.is_absolute():
        raise ValueError("The settings folder must be an absolute path")
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        raise FileNotFoundError(str(folder)) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"Not a plain folder: {folder}")
    return folder


def _read(path: pathlib.Path, missing_ok: bool = False) -> typing.Optional[bytes]:
    """The bytes of the regular file at PATH, never through a symlink; None when missing."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    except OSError as error:
        raise ValueError(f"The settings file cannot be opened: {path}") from error
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > system_config.MAX_READ:
            raise ValueError(f"Not a plain settings file: {path}")
        data = os.read(descriptor, system_config.MAX_READ + 1)
    finally:
        os.close(descriptor)
    if len(data) > system_config.MAX_READ:
        raise ValueError(f"Not a plain settings file: {path}")
    return data


def apply(found: Target, width: int, height: int) -> str:
    """Set the size in FOUND's file: "written", "unchanged" or "missing"."""
    folder = _folder(found.path)
    try:
        data = _read(found.path, missing_ok=True)
    except FileNotFoundError:
        data = None
    if data is None:
        return "missing"
    try:
        new = set_display(data, found.format, width, height)
    except DisplayConfigError as error:
        raise ValueError(f"{found.path} cannot be changed: {error}") from None
    if new == data:
        return "unchanged"
    mode = stat.S_IMODE(os.lstat(found.path).st_mode)
    backup = folder / (found.path.name + BACKUP_SUFFIX)
    if not os.path.lexists(backup):
        try:
            # The original's own inode: the rename below never touches it.
            os.link(found.path, backup, follow_symlinks=False)
        except FileExistsError:
            pass
    descriptor, temporary = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=str(folder))
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(new)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(temporary, found.path)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
    return "written"


def main(argv: typing.Optional[typing.List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("apply")
    command.add_argument("game_dir")
    command.add_argument("userdata")
    command.add_argument("resolution", choices=RESOLUTIONS)
    args = parser.parse_args(argv)
    try:
        title = registry.get(managed_paths._current_title())
        found = target(title, args.game_dir, args.userdata)
        if found is None:
            print(
                f"{title.name} has no settings file the hub can change; it keeps its own resolution."
            )
            return 0
        width, height = main_display_size(args.resolution == "retina")
        result = apply(found, width, height)
        if result == "missing":
            print("The game has no settings file yet; it starts with its own resolution.")
        elif result == "unchanged":
            print(f"Game resolution: {width} x {height}, full screen")
        else:
            print(f"Set the game resolution to {width} x {height}, full screen")
    except (OSError, ValueError, registry.RegistryError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
