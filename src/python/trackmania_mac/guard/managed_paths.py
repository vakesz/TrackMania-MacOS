#!/usr/bin/env python3
"""Check installation ownership without creating directories or invoking Wine."""

import argparse
import ctypes
import errno
import json
import os
import pwd
import re
import stat
from pathlib import Path
import sys
import unicodedata

try:
    from trackmania_mac import legacy, markers
except ImportError:  # Run as a script: the package is two folders up.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from trackmania_mac import legacy, markers


def safe_path(value):
    """Validate a managed path and return it resolved exactly once.

    Trailing slashes are normalized away (so a symlink cannot hide behind
    "link/"), the final component must not be a symlink, and the RESOLVED path
    must lie below an allowed root. Ancestor symlinks are allowed as long as
    they resolve inside those roots. Destructive callers must act on the
    returned path, never on the original string.
    """
    value = value.rstrip("/") or "/"
    path = Path(value)
    if (
        not path.is_absolute()
        or any(part in (".", "..") for part in value.split("/"))
        or any(ord(char) < 32 for char in value)
        or path.is_symlink()
    ):
        raise ValueError(f"Unsafe managed path: {value!r}")
    resolved = path.resolve()
    home = Path.home().resolve()
    roots = (home, Path("/private/tmp"), Path("/tmp").resolve())
    if (
        resolved in roots
        or resolved in home.parents
        or not any(root in resolved.parents for root in roots)
    ):
        raise ValueError(f"Managed path must be below home or the temporary directory: {value}")
    return resolved


_TITLE_MARKERS = None


def title_markers():
    """Prefix ownership markers from config/titles/*.json, next to this file."""
    global _TITLE_MARKERS
    if _TITLE_MARKERS is None:
        markers = set()
        titles = Path(__file__).resolve().parents[4] / "config" / "titles"
        if not titles.is_dir():
            # Never an empty-set fallback that would accept everything; the
            # operator learns why instead of a mystery "Unrecognized prefix".
            raise RuntimeError(
                f"The title registry is missing at {titles}. The installed launcher "
                "payload or checkout is incomplete."
            )
        # Each readable entry's marker is derived from its id (the file stem),
        # exactly as the registry's Title.prefix_marker does.
        for path in sorted(titles.glob("*.json")):
            try:
                json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            markers.add(f"{path.stem}:1")
        _TITLE_MARKERS = markers
    return _TITLE_MARKERS


def _current_title(explicit=None):
    """The title whose prefix is checked; configuration travels with the entry."""
    title = explicit if explicit is not None else os.environ.get("TRACKMANIA_MAC_TITLE") or "tmnf"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", title or ""):
        raise ValueError(f"Unsafe title identifier: {title!r}")
    return title


def _check_owned_directory(path):
    """A prefix another account controls is not managed by this one."""
    info = path.stat()
    if info.st_uid != os.getuid():
        raise ValueError(
            f"Prefix {path} is owned by uid {info.st_uid}; refusing to treat it as managed"
        )


def _exists(path):
    """Whether PATH is there, links not followed. Only a missing name means no:
    any other failure raises, so a check never takes "cannot look" for "absent"."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _place(path):
    """Where the resolved PATH is, however it is spelled: the (device, inode) of its
    nearest existing ancestor, then the missing names as APFS compares them."""
    missing = []
    while True:
        try:
            info = os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            missing.insert(0, path.name)
            path = path.parent
        else:
            return (info.st_dev, info.st_ino, *_folded_parts("/".join(missing)))


def _holds(folder, path):
    """Whether the resolved PATH is FOLDER or lies in it."""
    place = _place(folder)
    return any(_place(candidate) == place for candidate in (path, *path.parents))


def check_layout(values, apps=False):
    if apps and any(not Path(value).is_absolute() for value in values):
        raise ValueError("App destinations must be absolute paths")
    # App bundles may live in /Applications or a user-selected apps volume.
    # Their existing-content ownership is checked separately before publication.
    paths = [Path(value).resolve() if apps else safe_path(value) for value in values]
    for index, left in enumerate(paths):
        for right in paths[index + 1 :]:
            if _holds(left, right) or _holds(right, left):
                raise ValueError(f"Managed paths overlap: {left} and {right}")


def _marker_names(key):
    """(this release's name, an earlier release's name) of marker KEY (see markers.py)."""
    return getattr(markers, key), legacy.MARKERS[key]


# Markers that record an applied component, not whose folder it is. Only this
# release's name is written when the choice changes, so it wins over the earlier one.
VALUE_MARKERS = ("DIRECTX", "OPENAL")


def read_marker(folder, key):
    """Text of marker KEY in FOLDER, under this release's name or an earlier one.

    None when neither exists. A symlink or non-file under either name, or both
    names of an ownership marker holding different text, raise ValueError: whose
    folder it is would then be uncertain, so nothing may treat it as ours.
    """
    texts = []
    for name in _marker_names(key):
        path = Path(folder) / name
        if path.is_symlink():
            raise ValueError(f"Marker {path} must not be a symlink")
        if path.is_file():
            texts.append(path.read_text())
        elif os.path.lexists(path):
            raise ValueError(f"Marker {path} is not a file")
    if key not in VALUE_MARKERS and len(texts) == 2 and texts[0].strip() != texts[1].strip():
        raise ValueError(
            "The markers {} and {} in {} disagree; whose folder it is is uncertain".format(
                *_marker_names(key), folder
            )
        )
    return texts[0] if texts else None


def marker_present(folder, key):
    return any(os.path.lexists(Path(folder) / name) for name in _marker_names(key))


def write_marker(folder, key, text):
    """Write this release's marker KEY into FOLDER, whole or not at all.

    The file is written beside it and renamed into place without replacing
    anything. Returns False when the marker exists already.
    """
    new = folder / _marker_names(key)[0]
    temporary = folder / ".{}.{}".format(new.name.lstrip("."), os.urandom(4).hex())
    with open(temporary, "x", encoding="utf-8") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        rename_exclusive(temporary, new)
    except FileExistsError:
        temporary.unlink()
        return False
    return True


def adopt_marker(folder, key):
    """Give FOLDER this release's marker KEY when only an earlier release's exists.

    The earlier one stays, so the folder is ours at every instant. A run stopped
    halfway leaves the earlier marker and a temporary file, and the next run
    finishes. Returns True when it wrote the new marker.
    """
    folder = Path(folder)
    text = read_marker(folder, key)
    if text is None or os.path.lexists(folder / _marker_names(key)[0]):
        return False
    return write_marker(folder, key, text)


# Prefix markers an earlier release's launcher reads: adopted, never removed.
PREFIX_MARKERS = ("PREFIX", "DIRECTX", "OPENAL")


def adopt_prefix_markers(prefix, title=None):
    """Write this release's prefix markers beside an earlier release's, for a prefix of ours."""
    check_prefix(str(prefix), title=title)
    prefix = safe_path(str(prefix))
    return [key for key in PREFIX_MARKERS if adopt_marker(prefix, key)]


def check_prefix(value, creating=False, title=None):
    """Accept exactly this title's marker; cross-title markers never pass."""
    path = safe_path(value)
    if not path.exists():
        if creating:
            return
        raise ValueError(f"Wine prefix is missing: {path}")

    if not path.is_dir():
        raise ValueError(f"Wine prefix is not a directory: {path}")
    _check_owned_directory(path)
    title = _current_title(title)
    for name in _marker_names("INITIALIZING"):
        initializing = path / name
        if initializing.is_symlink() or (initializing.exists() and not initializing.is_file()):
            raise ValueError("Invalid prefix initialization marker")
    for name in _marker_names("PREFIX"):
        if (path / name).is_symlink():
            raise ValueError("Prefix ownership marker must not be a symlink")
    text = read_marker(path, "PREFIX")
    if text is not None:
        identity = text.strip()
        expected = f"{title}:1"
        if identity == expected:
            return
        if identity in title_markers():
            raise ValueError(
                f"Prefix {path} belongs to another TrackMania title ({identity}, not {expected}); "
                "each title keeps its own prefix"
            )
        # Shipped TMNF installations used an empty marker. Require Wine layout
        # or the interrupted-initialization marker before accepting it, and only
        # for the reference title whose installed base that compatibility keeps.
        if not identity:
            if title != "tmnf":
                raise ValueError(
                    f"Prefix {path} has no ownership marker; title {title} requires {expected}"
                )
            if any(
                (path / name).is_file() and not (path / name).is_symlink()
                for name in ("system.reg", *_marker_names("INITIALIZING"))
            ):
                return
            raise ValueError(
                f"Prefix {path} carries a legacy empty marker and no Wine layout; "
                "choose a fresh TRACKMANIA_MAC_PREFIX"
            )
        raise ValueError(f"Unrecognized prefix ownership: {path}")
    if creating and not any(path.iterdir()):
        return
    raise ValueError(f"Refusing a nonempty unmanaged prefix: {path}")


def existing_directory(path):
    """Allow absent paths, but never mistake a broken link for an absent path."""
    if not _exists(path):
        for parent in path.parents:
            if _exists(parent):
                if not parent.resolve(strict=True).is_dir():
                    raise ValueError(f"Expected a directory: {parent}")
                break
        return False
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError(f"Expected a directory: {path}")
    return True


def profile_documents(prefix, links=False):
    for root in (prefix / "drive_c/users", prefix / "drive_c/Documents and Settings"):
        if not existing_directory(root):
            continue
        for profile in root.iterdir():
            if not existing_directory(profile):
                continue
            for name in ("Documents", "My Documents"):
                documents = profile / name
                if (links and documents.is_symlink()) or existing_directory(documents):
                    yield documents


def save_dir_names():
    """Save-directory names, joined from the authoritative title registry.

    The registry's save_dirs entries are the source of truth; config drift in
    either direction is a test failure, not a silent desync of the guards.
    """
    names = set()
    titles = Path(__file__).resolve().parents[4] / "config" / "titles"
    if titles.is_dir():
        for path in sorted(titles.glob("*.json")):
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            for item in data.get("save_dirs") or ():
                if isinstance(item, str) and item and "/" not in item:
                    names.add(item)
    # Hard minimum for any prefix whose registry is unreadable: a legacy
    # uninstall must never quietly skip a known save family.
    names.update(
        (
            "TmForever",
            "TmUnited",
            "TrackMania",
            "TrackMania United",
            "ManiaPlanet",
            "Canyon",
            "Turbo",
            "Config",
            "Replays",
            "Tracks",
        )
    )
    return tuple(sorted(names))


_SHELL_FOLDER_SECTIONS = (
    "software\\microsoft\\windows\\currentversion\\explorer\\shell folders",
    "software\\microsoft\\windows\\currentversion\\explorer\\user shell folders",
)
_REG_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "t": "\t",
    "n": "\n",
    "v": "\v",
    "f": "\f",
    "r": "\r",
    "e": "\x1b",
}
_HEX_ESCAPE = re.compile("[0-9A-Fa-f]{1,4}")
_OCTAL_ESCAPE = re.compile("[0-7]{1,3}")
_USERPROFILE = "%USERPROFILE%"


def _unreadable_registry(registry, detail):
    return ValueError(
        f"Cannot verify the Documents location in {registry} ({detail}); back up your saves manually "
        "before removing the prefix yourself"
    )


def _read_reg_string(text, index, terminator):
    """Read a Wine-escaped string from text[index:]; return (value, index past terminator).

    Wine's dump_strW writes backslash, the terminator, C escapes (\\n), octal and \\xHHHH
    (UTF-16 code unit) escapes. A surrogate pair stays two escapes and is joined here.
    """
    out: list[str] = []
    while index < len(text):
        char = text[index]
        index += 1
        if char == terminator:
            value = "".join(out)
            try:
                value = value.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
            except UnicodeError as error:
                raise ValueError("lone surrogate escape") from error
            return value, index
        if char != "\\":
            out.append(char)
            continue
        if index >= len(text):
            break
        char = text[index]
        if char in _REG_ESCAPES:
            out.append(_REG_ESCAPES[char])
            index += 1
        elif char == "x":
            digits = _HEX_ESCAPE.match(text, index + 1)
            if not digits:
                raise ValueError("malformed \\x escape")
            out.append(chr(int(digits.group(), 16)))
            index = digits.end()
        elif char in "01234567":
            digits = _OCTAL_ESCAPE.match(text, index)
            # char is an octal digit, so the pattern always matches here.
            out.append(chr(int(digits.group(), 8)))  # type: ignore[union-attr]
            index = digits.end()  # type: ignore[union-attr]
        else:
            out.append(char)
            index += 1
    raise ValueError("unterminated string")


def _parse_reg_value(rest):
    """The string held by a Wine REG_SZ/REG_EXPAND_SZ value body (the text after '=')."""
    for tag in ('"', 'str:"', 'str(2):"'):
        if rest.startswith(tag):
            value, end = _read_reg_string(rest, len(tag), '"')
            if rest[end:].strip():
                raise ValueError("trailing text after the value")
            return value
    match = re.match(r"hex\([12]\):", rest, re.IGNORECASE)
    if not match:
        raise ValueError("not a string value")
    items = [item.strip() for item in rest[match.end() :].split(",")]
    if not all(re.fullmatch("[0-9A-Fa-f]{2}", item) for item in items):
        raise ValueError("malformed hex value")
    try:
        value = bytes(int(item, 16) for item in items).decode("utf-16-le")
    except UnicodeError as error:
        raise ValueError("malformed hex string") from error
    return value.rstrip("\0")


def _registry_text(registry):
    if registry.is_symlink() or not registry.is_file():
        raise _unreadable_registry(registry, "not a regular file")
    data = registry.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # Wine escapes non-ASCII as \x, so this is a legacy or hand-edited file.
        return data.decode("latin-1")


def _personal_values(registry):
    """Raw 'Personal' values from the Shell Folders sections of a Wine user.reg.

    Real Wine format (server/registry.c): `WINE REGISTRY Version 2`, sections like
    `[Software\\\\Microsoft\\\\...\\\\Shell Folders] <time>`, values like
    `"Personal"="C:\\\\users\\\\name\\\\Documents"` and, for REG_EXPAND_SZ,
    `"Personal"=str(2):"%USERPROFILE%\\\\Documents"`; hex values wrap with a trailing
    backslash. Lines outside the two sections are never interpreted.
    """
    try:
        text = _registry_text(registry)
    except UnicodeError as error:
        raise _unreadable_registry(registry, "undecodable file") from error
    lines: list[str] = []
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if lines and lines[-1].endswith("\\") and not lines[-1].startswith(("[", "#")):
            lines[-1] = lines[-1][:-1] + line.strip()
        else:
            lines.append(line)
    values = []
    section = None
    for number, line in enumerate(lines, 1):
        line = line.strip()
        try:
            if line.startswith("["):
                name, _ = _read_reg_string(line, 1, "]")
                section = name.casefold() in _SHELL_FOLDER_SECTIONS
            elif section and line and not line.startswith(("#", ";", "@")):
                if not line.startswith('"'):
                    raise ValueError("unrecognized line")
                name, end = _read_reg_string(line, 1, '"')
                if not line.startswith("=", end):
                    raise ValueError('missing "="')
                if name.casefold() == "personal":
                    values.append(_parse_reg_value(line[end + 1 :].strip()))
        except ValueError as error:
            raise _unreadable_registry(registry, f"line {number}: {error}") from error
    return values


def _profile_windows_paths(prefix):
    """Windows paths of each profile folder in the prefix, for %USERPROFILE%."""
    for root in ("users", "Documents and Settings"):
        folder = prefix / "drive_c" / root
        if existing_directory(folder):
            for profile in sorted(folder.iterdir()):
                if existing_directory(profile):
                    yield f"C:\\{root}\\{profile.name}"


def _windows_location(prefix, value):
    """Map a Windows path to its location in the prefix, or None if it does not exist."""
    if not value or not re.match(r"[A-Za-z]:[\\/]", value):
        raise ValueError(f"unsupported path {value!r}")
    parts = [part for part in re.split(r"[\\/]+", value[3:]) if part not in ("", ".")]
    for part in parts:
        if (
            part == ".."
            or ":" in part
            or part.endswith((" ", "."))
            or any(ord(char) < 32 for char in part)
        ):
            raise ValueError(f"unsupported path {value!r}")
    letter = value[0].lower()
    if letter == "c":
        current = prefix / "drive_c"
    else:
        drive = prefix / "dosdevices" / (letter + ":")
        if not _exists(drive):
            return None
        current = drive.resolve(strict=True)
    if not _exists(current):
        return None
    for part in parts:
        candidate = current / part
        if not _exists(candidate):
            # Windows names are case-insensitive, and so is Wine's lookup.
            try:
                names = [name for name in os.listdir(current) if name.casefold() == part.casefold()]
            except (FileNotFoundError, NotADirectoryError):
                return None
            if not names:
                return None
            if len(names) > 1:
                raise ValueError(f"ambiguous path {value!r}")
            candidate = current / names[0]
        current = candidate
    return current


def redirected_documents(prefix):
    """Existing locations the prefix's registry gives the Windows Personal shell folder.

    A missing user.reg is a fresh prefix and yields nothing. Anything else that cannot
    be read or mapped raises ValueError, so callers fail closed.
    """
    registry = prefix / "user.reg"
    if not _exists(registry):
        return []
    locations = []
    for value in _personal_values(registry):
        try:
            if "%" in value:
                if (
                    value[: len(_USERPROFILE)].upper() != _USERPROFILE
                    or "%" in value[len(_USERPROFILE) :]
                ):
                    raise ValueError(f"unsupported variable in {value!r}")
                candidates = [
                    profile + value[len(_USERPROFILE) :]
                    for profile in _profile_windows_paths(prefix)
                ]
            else:
                candidates = [value]
            for candidate in candidates:
                location = _windows_location(prefix, candidate)
                if location is not None:
                    locations.append(location)
        except ValueError as error:
            raise _unreadable_registry(registry, error) from error
    return locations


def check_uninstall(prefix, userdata, title=None):
    """Read-only guard for every known save location in the prefix.

    Returns the resolved prefix path, the only path a caller may remove.
    Raises ValueError/OSError/RuntimeError if ownership or save safety is uncertain.
    The caller must hold the prefix operation lock through removal. Locations are the
    default profile Documents folders plus the Personal shell folder redirections in
    the prefix's user.reg, which is read only for that value and fails closed when it
    exists but cannot be understood (a missing user.reg is a fresh prefix).
    """
    check_layout([str(prefix), str(userdata)])
    check_prefix(str(prefix), title=title)
    prefix = safe_path(str(prefix))
    check_prefix_saves(prefix)
    return prefix


# Bounds on the save tree check_prefix_saves walks; beyond them it refuses.
MAX_SAVE_DEPTH = 32
MAX_SAVE_ENTRIES = 200_000


def check_prefix_saves(prefix):
    """Raise unless no user file in PREFIX's Documents would go with it.

    PREFIX is an already resolved folder; ownership is the caller's concern
    (check_uninstall checks the marker, an uninstall tombstone has none).
    """
    prefix = Path(prefix)
    prefix_info = os.stat(prefix)
    prefix_identity = (prefix_info.st_dev, prefix_info.st_ino)
    entries = 0

    def count(depth):
        nonlocal entries
        entries += 1
        if entries > MAX_SAVE_ENTRIES:
            raise RuntimeError(
                f"The save tree is too large to verify safely (>{MAX_SAVE_ENTRIES}) before removal; "
                "back up user files manually and remove the prefix yourself"
            )
        if depth > MAX_SAVE_DEPTH:
            raise RuntimeError(
                f"The save tree nests deeper than {MAX_SAVE_DEPTH} levels; back up user files "
                "manually before removal"
            )

    def refuse(path):
        raise ValueError(f"Back up user files before uninstalling: {str(path)!r}")

    def folder_identity(path, resolved):
        info = os.lstat(resolved)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"The save folder changed during the check, try again: {str(path)!r}")
        return info.st_dev, info.st_ino

    def inspect(path, ancestors=(), depth=0):
        """Check a location that may be a link, already counted."""
        resolved = path.resolve(strict=True)
        inside = _holds(prefix, resolved)
        if resolved.is_dir():
            inspect_folder(path, resolved, inside, ancestors, depth)
        elif inside:
            refuse(path)

    def inspect_folder(path, resolved, inside, ancestors, depth):
        """Check what the folder PATH holds; RESOLVED is its real path, INSIDE
        whether it was reached inside the prefix.

        An entry that is not a link resolves to its name below RESOLVED, so one
        lstat settles it. Only links need resolving again. That holds while the
        folder stays in place, and another title's Play can move a save folder
        into this prefix and leave a link, so make sure of it before and after.
        """
        if resolved in ancestors:
            raise ValueError(f"Cyclic save location: {str(path)!r}")
        identity = folder_identity(path, resolved)
        ancestors += (resolved,)
        depth += 1
        in_prefix = inside or identity == prefix_identity
        for child in path.iterdir():
            count(depth)
            # lstat below RESOLVED, as resolve() does, so an error names the same path.
            mode = os.lstat(os.path.join(resolved, child.name)).st_mode
            if stat.S_ISLNK(mode):
                inspect(child, ancestors, depth)
            elif stat.S_ISDIR(mode):
                inspect_folder(child, resolved / child.name, in_prefix, ancestors, depth)
            elif in_prefix:
                refuse(child)
        if folder_identity(path, resolved) != identity:
            raise ValueError(f"The save folder changed during the check, try again: {str(path)!r}")

    names = save_dir_names()
    checked = set()

    def check_location(documents):
        resolved = documents.resolve(strict=True)
        if resolved in checked:
            return
        checked.add(resolved)
        if _holds(prefix, resolved):
            count(0)
            inspect(documents)
        else:
            # Outside Documents may contain a save-folder alias back into Wine.
            for name in names:
                child = documents / name
                if _exists(child):
                    count(0)
                    inspect(child)

    for documents in profile_documents(prefix):
        check_location(documents)
    for documents in redirected_documents(prefix):
        check_location(documents)


def _links_to_userdata(path, userdata):
    """True when a Documents entry already resolves to the userdata folder."""
    try:
        return path.resolve(strict=True) == userdata
    except OSError:
        return False


def documents_linked(prefix, userdata):
    """Read-only: True when every Documents entry of the prefix is already userdata.

    This is the arrangement setup_documents leaves behind; a prefix with a
    legacy or custom Documents folder is not linked and nothing here changes it.
    """
    check_layout([str(prefix), str(userdata)])
    check_prefix(str(prefix))
    prefix, userdata = Path(prefix).resolve(), Path(userdata).resolve()
    documents = list(profile_documents(prefix, links=True))
    return bool(documents) and all(_links_to_userdata(path, userdata) for path in documents)


def setup_documents(prefix, userdata):
    """Redirect empty folders and proven fresh Wine defaults, never host data."""
    check_layout([str(prefix), str(userdata)])
    check_prefix(str(prefix))
    prefix, userdata = Path(prefix).resolve(), Path(userdata).resolve()
    # An initialization an earlier release began recorded it under its own name.
    baseline = next(
        (
            prefix / name
            for name in _marker_names("PROFILE_BASELINE")
            if os.path.lexists(prefix / name)
        ),
        prefix / markers.PROFILE_BASELINE,
    )
    provenance = None
    if os.path.lexists(baseline):
        if baseline.is_symlink() or not baseline.is_file():
            raise ValueError("Invalid profile initialization provenance")
        provenance = json.loads(baseline.read_text())
        if (
            not isinstance(provenance, dict)
            or provenance.get("version") != 1
            or not isinstance(provenance.get("home"), str)
            or not isinstance(provenance.get("account_home", provenance["home"]), str)
            or not isinstance(provenance.get("profiles"), list)
            or not all(isinstance(item, str) for item in provenance["profiles"])
        ):
            raise ValueError("Invalid profile initialization provenance")

    def fresh_default(path, name):
        return (
            provenance is not None
            and path.is_symlink()
            and path.parent.resolve(strict=True) == path.parent
            and str(path.parent.relative_to(prefix)) not in provenance["profiles"]
            and any(
                path.readlink() == Path(home) / name
                for home in (provenance["home"], provenance.get("account_home", provenance["home"]))
            )
        )

    documents = list(profile_documents(prefix, links=True))
    if not documents:
        raise ValueError(
            "Wine created no known Documents folder; back up custom save locations and repair the profile"
        )
    replacements = []
    for path in documents:
        if fresh_default(path, "Documents"):
            replacements.append(path)
            continue
        if path.is_symlink() and any(
            path.readlink() in (candidate, Path(candidate.name))
            and candidate.parent == path.parent
            and fresh_default(candidate, "Documents")
            for candidate in documents
            if candidate != path
        ):
            continue
        resolved = path.resolve(strict=True)
        if _links_to_userdata(path, userdata):
            continue
        # Wine commonly exposes My Documents as an alias of Documents.
        if path.is_symlink() and any(
            candidate != path
            and candidate.resolve(strict=True) == resolved
            and (not candidate.is_symlink() or fresh_default(candidate, "Documents"))
            for candidate in documents
        ):
            continue
        if path.is_symlink() or prefix not in resolved.parents or any(path.iterdir()):
            raise ValueError(
                f"Existing Documents arrangement preserved: {path}. Back up user files and explicitly link Documents to {userdata} before retrying"
            )
        replacements.append(path)
    userdata.mkdir(parents=True, exist_ok=True)
    for path in replacements:
        target = path.readlink() if path.is_symlink() else None
        if target is not None:
            path.unlink()  # Only the Wine-created link, never its host target.
        else:
            path.rmdir()  # Refuses if files appeared after preflight.
        try:
            path.symlink_to(userdata, target_is_directory=True)
        except OSError:
            if target is None:
                path.mkdir()
            else:
                path.symlink_to(target, target_is_directory=True)
            raise
    # Shield fresh Wine defaults from macOS privacy prompts. Preexisting and
    # custom profile links remain untouched, including links into the prefix.
    for profile in {path.parent for path in documents}:
        for name in ("Desktop", "Downloads", "Music", "Pictures", "Videos"):
            path = profile / name
            if fresh_default(path, name) or (name == "Videos" and fresh_default(path, "Movies")):
                target = path.readlink()
                path.unlink()
                try:
                    path.mkdir()
                except OSError:
                    path.symlink_to(target, target_is_directory=True)
                    raise


def record_profile_baseline(prefix):
    """Persist pre-Wineboot profiles once so retries recognize our default links."""
    check_prefix(str(prefix))
    prefix = Path(prefix).resolve()
    for name in _marker_names("PROFILE_BASELINE")[1:]:
        if os.path.lexists(prefix / name):
            return  # An earlier release recorded it; never recapture.
    baseline = prefix / markers.PROFILE_BASELINE
    if os.path.lexists(baseline):
        if baseline.is_symlink() or not baseline.is_file():
            raise ValueError("Invalid profile initialization provenance")
        return  # Never recapture Wine-created profiles on an interrupted retry.
    profiles: list[str] = []
    for root in (prefix / "drive_c/users", prefix / "drive_c/Documents and Settings"):
        if existing_directory(root):
            profiles.extend(str(path.relative_to(prefix)) for path in root.iterdir())
    with baseline.open("x") as stream:
        # Wine on macOS may use the OS account home rather than environment HOME.
        # Record names only; replacing our new links never requires opening targets.
        json.dump(
            dict(
                version=1,
                home=str(Path.home().resolve()),
                account_home=pwd.getpwuid(os.getuid()).pw_dir,
                profiles=profiles,
            ),
            stream,
        )
        stream.flush()
        os.fsync(stream.fileno())


# renamex_np flags from <stdio.h> on macOS.
RENAME_SWAP = 0x2
RENAME_EXCL = 0x4
# A link being swapped by remap_links; a leftover is removed on the next run.
RELINK_TEMP = re.compile(
    rf"\.(?P<name>.+)(?:{re.escape(markers.RELINK_INFIX)}|{re.escape(legacy.RELINK_INFIX)})\.[0-9a-f]{{8}}"
)


def _renamex(source, target, flags):
    libc = ctypes.CDLL(None, use_errno=True)
    function = getattr(libc, "renamex_np", None)
    if function is None:
        raise OSError(errno.ENOTSUP, "renamex_np is not available", str(source))
    function.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    function.restype = ctypes.c_int
    if function(os.fsencode(str(source)), os.fsencode(str(target)), flags) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(source), None, str(target))


def rename_exclusive(source, target):
    """Rename SOURCE to TARGET atomically; fail if TARGET exists in any form.

    The kernel refuses an existing target (EEXIST), so no rename here can ever
    replace a file or folder, not even an empty one.
    """
    _renamex(source, target, RENAME_EXCL)


def swap(left, right):
    """Exchange two existing paths atomically; neither is ever missing."""
    _renamex(left, right, RENAME_SWAP)


def _profile_children(prefix):
    for root in (prefix / "drive_c/users", prefix / "drive_c/Documents and Settings"):
        if root.is_symlink() or not root.is_dir():
            continue
        for profile in sorted(root.iterdir()):
            if profile.is_symlink() or not profile.is_dir():
                continue
            yield from sorted(profile.iterdir())


def _link_candidates(prefix):
    """Symlinks Wine and setup_documents create to host folders: drives and profile folders."""
    dosdevices = prefix / "dosdevices"
    if not dosdevices.is_symlink() and dosdevices.is_dir():
        yield from sorted(dosdevices.iterdir())
    yield from _profile_children(prefix)


def _folded_parts(text):
    """Path components as APFS compares them: Unicode NFC, case folded."""
    return [unicodedata.normalize("NFC", part).casefold() for part in text.split("/") if part]


def _moved(text, mapping):
    """TEXT's new spelling when it is, or lies below, an old path of MAPPING.

    Compared and cut by whole components, so a case or NFC/NFD difference in the
    old path never shifts where the rest of TEXT starts.
    """
    if not text.startswith("/"):
        return None
    parts = [part for part in text.split("/") if part]
    folded = _folded_parts(text)
    # Longest old path first: a moved folder inside another moved folder wins.
    for old, new in sorted(
        mapping, key=lambda pair: len(_folded_parts(str(pair[0]))), reverse=True
    ):
        old_folded = _folded_parts(str(old))
        if folded[: len(old_folded)] == old_folded:
            rest = parts[len(old_folded) :]
            return "/".join([str(new).rstrip("/")] + rest)
    return None


def remap_links(prefix, mapping):
    """Point the prefix's host links that lead into a moved folder at its new place.

    MAPPING holds (old, new) absolute paths. Only symlinks among the prefix's
    drives (dosdevices) and profile folders (setup_documents' Documents links)
    whose text is an absolute path at or below an old path change; names
    compare casefolded, as on APFS. A link is never followed and nothing that
    is not a symlink is touched. Each link is replaced by swapping in a new one
    (renamex_np RENAME_SWAP), so the name never goes missing, and the swapped
    out link is then removed. Returns the links that changed.
    """
    prefix = safe_path(str(prefix))
    changed = []
    for path in list(_link_candidates(prefix)):
        if RELINK_TEMP.fullmatch(path.name):
            if path.is_symlink():
                path.unlink()  # Left by an interrupted swap; its partner is in place.
            continue
        if not path.is_symlink():
            continue
        target = _moved(os.readlink(path), mapping)
        if target is None:
            continue
        temporary = path.with_name(f".{path.name}{markers.RELINK_INFIX}.{os.urandom(4).hex()}")
        os.symlink(target, temporary)
        try:
            swap(temporary, path)
        except BaseException:
            temporary.unlink()
            raise
        temporary.unlink()
        changed.append(path)
    return changed


# Profile folders Wine links to the account's own folders, by the host folder's name.
_HOST_PROFILE_FOLDERS = (
    ("Desktop", "Desktop"),
    ("Downloads", "Downloads"),
    ("Music", "Music"),
    ("Pictures", "Pictures"),
    ("Videos", "Videos"),
    ("Videos", "Movies"),
)


def adopt_port_profile(prefix, userdata, home, title=None):
    """Give a prefix another project made the profile setup_documents gives a new one.

    In each profile, a Documents or My Documents link to exactly HOME/Documents
    (or the account's home folder's) is pointed at USERDATA, and Desktop,
    Downloads, Music, Pictures and Videos links to the matching host folder
    become empty folders. Links are only read with readlink, never followed, so
    the host folders (and macOS's privacy prompts for them) are never touched.
    Each change swaps the new entry in (renamex_np RENAME_SWAP), so the name is
    never missing. Anything else stays. Returns the paths that changed.
    """
    check_prefix(str(prefix), title=title)
    prefix = safe_path(str(prefix))
    userdata = Path(userdata)
    homes = {str(Path(home)), pwd.getpwuid(os.getuid()).pw_dir}
    changed: list[Path] = []
    users = prefix / "drive_c/users"
    if users.is_symlink() or not users.is_dir():
        return changed
    for profile in sorted(users.iterdir()):
        if profile.is_symlink() or not profile.is_dir():
            continue
        for name in ("Documents", "My Documents"):
            path = profile / name
            if not path.is_symlink() or os.readlink(path) not in {
                os.path.join(base, "Documents") for base in homes
            }:
                continue
            temporary = path.with_name(f".{path.name}{markers.RELINK_INFIX}.{os.urandom(4).hex()}")
            os.symlink(userdata, temporary, target_is_directory=True)
            try:
                swap(temporary, path)
            except BaseException:
                temporary.unlink()
                raise
            temporary.unlink()
            changed.append(path)
        for name, host in _HOST_PROFILE_FOLDERS:
            path = profile / name
            if not path.is_symlink() or os.readlink(path) not in {
                os.path.join(base, host) for base in homes
            }:
                continue
            temporary = path.with_name(f".{path.name}{markers.RELINK_INFIX}.{os.urandom(4).hex()}")
            temporary.mkdir()
            try:
                swap(temporary, path)
            except BaseException:
                temporary.rmdir()
                raise
            temporary.unlink()
            changed.append(path)
    return changed


# Exit status of prefix-layout when the prefix is fine but the layout is not.
# Any other failure (status 1) is a prefix failure, as for the `prefix` command.
LAYOUT_FAILED = 3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "path",
            "layout",
            "app-layout",
            "prefix",
            "new-prefix",
            "uninstall",
            "setup-documents",
            "documents-linked",
            "profile-baseline",
            "prefix-layout",
            "adopt-markers",
        ),
    )
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()
    try:
        if args.command in ("uninstall", "setup-documents", "documents-linked"):
            if len(args.paths) != 2:
                raise ValueError(f"{args.command} requires PREFIX USERDATA")
            if args.command == "uninstall":
                resolved_prefix = check_uninstall(*args.paths)
                # The one path the caller may remove: resolved once, already verified.
                print(resolved_prefix)
            elif args.command == "documents-linked":
                # A query, not a failure: exit 1 without a message when unlinked.
                return 0 if documents_linked(*args.paths) else 1
            else:
                setup_documents(*args.paths)
        elif args.command == "profile-baseline":
            if len(args.paths) != 1:
                raise ValueError("profile-baseline requires PREFIX")
            record_profile_baseline(args.paths[0])
        elif args.command == "adopt-markers":
            if len(args.paths) != 1:
                raise ValueError("adopt-markers requires PREFIX")
            adopt_prefix_markers(args.paths[0])
        elif args.command == "prefix-layout":
            # `prefix PATHS[0]` then `layout PATHS`, in one process. The prefix is
            # checked first, so its error wins exactly as it does for two calls.
            check_prefix(args.paths[0])
            try:
                check_layout(args.paths)
            except (OSError, ValueError, RuntimeError) as error:
                print(f"error: {error}", file=sys.stderr)
                return LAYOUT_FAILED
        elif args.command in ("layout", "app-layout"):
            check_layout(args.paths, apps=args.command == "app-layout")
        elif args.command == "path":
            for path in args.paths:
                safe_path(path)
        else:
            for path in args.paths:
                check_prefix(path, creating=args.command == "new-prefix")
    except (OSError, ValueError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
