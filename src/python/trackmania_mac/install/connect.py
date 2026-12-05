"""Ubisoft Connect titles: where Connect put the game, the Wine user's profile,
Openplanet's state, and the folders carried over from an earlier install.

Connect, not this project, downloads and updates the game, so the game folder
is whatever Connect recorded in the prefix's system.reg. The hub
(trackmania_mac.hub.paths) and the shell (`game-dir`) both read it here, so they
always agree.

Usage: python -m trackmania_mac.install.connect game-dir PREFIX GAME_ID FALLBACK
       python -m trackmania_mac.install.connect profile PREFIX
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import pathlib
import pwd
import re
import secrets
import shutil
import stat
import sys
import typing

from trackmania_mac import markers
from trackmania_mac.guard import managed_paths

CONNECT_DIR = "drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher"
CONNECT_EXE_WIN = r"C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\UbisoftConnect.exe"
CONNECT_EXE = "UbisoftConnect.exe"
WEB_CORE_EXE = "UplayWebCore.exe"
# Only its status line is read; the body is discarded.
DOWNLOAD_CHECK_URL = "http://uplaypc-s-ubisoft.cdn.ubi.com/"
# The section Connect writes per installed game (HKLM, 32-bit view), and its value.
_INSTALLS_KEY = "software\\wow6432node\\ubisoft\\launcher\\installs\\"
_INSTALL_DIR = "installdir"
# What Openplanet puts in the game folder; its user folder is in the Wine profile.
OPENPLANET_DLL = "Openplanet.dll"
OPENPLANET_FOLDER = "OpenplanetNext"
# The ~/Documents folders an earlier install kept the game's and Openplanet's files in.
DOCUMENTS_FOLDERS = ("Trackmania", OPENPLANET_FOLDER)
# Room left on the volume after a copy.
_SPARE_BYTES = 1 << 30

Report = typing.Callable[[str], None]


def _stderr(line: str) -> None:
    print(line, file=sys.stderr)


def connect_exe(prefix: pathlib.Path) -> pathlib.Path:
    """UbisoftConnect.exe in the prefix, where its installer puts it."""
    return prefix / CONNECT_DIR / CONNECT_EXE


def _install_dir_value(registry: pathlib.Path, game_id: int) -> str | None:
    """The InstallDir Connect recorded for GAME_ID in system.reg, or None.

    ValueError when the file is there but cannot be read as a Wine registry.
    """
    text = managed_paths._registry_text(registry)
    section = _INSTALLS_KEY + str(game_id)
    lines: list[str] = []
    for line in text.split("\n"):
        line = line.rstrip("\r")
        # A long hex value continues on the next line after a trailing backslash.
        if lines and lines[-1].endswith("\\") and not lines[-1].startswith(("[", "#")):
            lines[-1] = lines[-1][:-1] + line.strip()
        else:
            lines.append(line)
    inside = False
    found = None
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            name, _ = managed_paths._read_reg_string(line, 1, "]")
            inside = name.casefold() == section
        elif inside and line.startswith('"'):
            name, end = managed_paths._read_reg_string(line, 1, '"')
            if name.casefold() == _INSTALL_DIR and line.startswith("=", end):
                found = managed_paths._parse_reg_value(line[end + 1 :].strip())
    return found


def _within(path: pathlib.Path, folder: pathlib.Path) -> bool:
    real, base = os.path.realpath(path), os.path.realpath(folder)
    return real == base or real.startswith(base.rstrip("/") + "/")


def _map_c_path(prefix: pathlib.Path, value: str) -> pathlib.Path | None:
    """VALUE, a C: path, as a path under prefix/drive_c, or None when it is not one
    (another drive, `..`, control characters) or leads out of drive_c."""
    if not re.match(r"[Cc]:[\\/]", value):
        return None
    parts = [part for part in re.split(r"[\\/]+", value[3:]) if part not in ("", ".")]
    if any(
        part == ".." or ":" in part or any(ord(char) < 32 or ord(char) == 127 for char in part)
        for part in parts
    ):
        return None
    drive_c = prefix / "drive_c"
    try:
        # Case-insensitive, as Wine looks it up; None while the folder does not exist yet.
        location = managed_paths._windows_location(prefix, value)
    except (OSError, ValueError):
        return None
    if location is None:
        location = drive_c.joinpath(*parts)
    # A link inside the prefix must not lead out of it.
    return location if _within(location, drive_c) else None


def game_dir(prefix: pathlib.Path, game_id: int, fallback: str) -> tuple[pathlib.Path, str | None]:
    """Where Connect installs the game, and a problem note or None.

    Read from InstallDir in system.reg; while Connect has recorded nothing, the
    folder it uses by default, `<Connect>/games/FALLBACK`. A location outside the
    prefix is never used: the default folder is returned with a note saying where
    the game is instead.
    """
    default = prefix / CONNECT_DIR / "games" / fallback
    registry = prefix / "system.reg"
    if not os.path.lexists(registry):
        return default, None
    try:
        value = _install_dir_value(registry, game_id)
    except (OSError, ValueError):
        return default, None
    if not value:
        return default, None
    location = _map_c_path(prefix, value)
    if location is None:
        return default, f"installed outside the Wine prefix ({value})"
    return location, None


def profile_dir(prefix: pathlib.Path) -> pathlib.Path:
    """The Wine user's profile folder, `drive_c/users/<name>`.

    Wine names it after the account it runs as; USER wins when it names another
    profile that exists."""
    name = pwd.getpwuid(os.getuid()).pw_name
    users = prefix / "drive_c" / "users"
    other = os.environ.get("USER")
    if other and other != name and "/" not in other and other not in (".", ".."):
        candidate = users / other
        if candidate.is_dir() and not candidate.is_symlink():
            return candidate
    return users / name


def link_openplanet_folder(
    prefix: pathlib.Path, userdata: pathlib.Path, report: Report = _stderr
) -> None:
    """Link the profile's OpenplanetNext folder to the one in the saves folder, so
    an uninstall that keeps saves keeps Openplanet's plugins and settings.

    A real folder there (from an earlier install) is moved into the saves folder
    when that has none yet; otherwise it is kept and reported. Nothing is ever
    overwritten or deleted."""
    profile = profile_dir(prefix)
    if profile.is_symlink() or not profile.is_dir():
        report(f"warning: the Wine profile {profile} is missing; Openplanet's folder is not linked")
        return
    link = profile / OPENPLANET_FOLDER
    target = userdata / OPENPLANET_FOLDER
    if target.is_symlink() or (os.path.lexists(target) and not target.is_dir()):
        report(f"warning: {target} is not a folder; Openplanet's folder is not linked")
        return
    if link.is_symlink():
        if os.readlink(link) != str(target):
            report(f"warning: {link} links elsewhere; it is kept")
        return
    if os.path.lexists(link):
        if not link.is_dir():
            report(f"warning: {link} is not a folder; it is kept")
            return
        if os.path.lexists(target):
            report(f"warning: {link} is kept because {target} already exists")
            return
        userdata.mkdir(parents=True, exist_ok=True)
        try:
            managed_paths.rename_exclusive(link, target)
        except OSError as error:
            report(f"warning: could not move {link} to {target} ({error.strerror}); it is kept")
            return
    target.mkdir(parents=True, exist_ok=True)
    os.symlink(target, link)


def _tree_size(folder: pathlib.Path) -> int:
    total = 0
    for root, _, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def import_documents(
    home: pathlib.Path, userdata: pathlib.Path, root: pathlib.Path, report: Report = _stderr
) -> list[str]:
    """Copy ~/Documents/Trackmania and ~/Documents/OpenplanetNext into the saves
    folder once per title root, and return the names copied.

    Only the migration of an earlier install calls this: even checking whether a
    folder exists under ~/Documents makes macOS ask for access to Documents.
    A folder is copied only when it is a real folder and the saves folder has
    none of that name; the source is never moved, changed or deleted. The
    marker is written once every folder was handled; after a failure it is not,
    so a later run tries again."""
    marker = root / markers.DOCUMENTS_IMPORTED
    if os.path.lexists(marker):
        return []
    documents = home / "Documents"
    copied: list[str] = []
    complete = True
    for name in DOCUMENTS_FOLDERS:
        source = documents / name
        try:
            info = source.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            # EPERM: macOS did not allow access to Documents.
            report(f"warning: cannot read {source} ({error.strerror}); copy it yourself")
            complete = False
            continue
        if source.is_symlink() or not stat.S_ISDIR(info.st_mode):
            continue
        target = userdata / name
        if os.path.lexists(target):
            report(f"Kept {source}: {target} already exists")
            continue
        userdata.mkdir(parents=True, exist_ok=True)
        staging = userdata / f".{name}{markers.COPY_INFIX}.{secrets.token_hex(4)}"
        try:
            needed = _tree_size(source) + _SPARE_BYTES
            if shutil.disk_usage(userdata).free < needed:
                raise OSError(errno.ENOSPC, "not enough free space")
            shutil.copytree(source, staging, symlinks=True)
            managed_paths.rename_exclusive(staging, target)
        except (OSError, shutil.Error) as error:
            shutil.rmtree(staging, ignore_errors=True)
            detail = error.strerror if isinstance(error, OSError) and error.strerror else error
            report(f"warning: could not copy {source} to {target} ({detail})")
            complete = False
            continue
        copied.append(name)
        report(f"Copied {source} to {target}")
    if complete:
        root.mkdir(parents=True, exist_ok=True)
        marker.write_text("1\n")
    return copied


def openplanet_enabled(root: pathlib.Path) -> bool:
    """The player's Openplanet choice recorded in the title root (`on` or `off`).

    Without a readable choice it is on, the default of a first install."""
    choice = root / markers.OPENPLANET_CHOICE
    try:
        if choice.is_symlink():
            return True
        return choice.read_text().strip() != "off"
    except (OSError, UnicodeDecodeError):
        return True


def _exe_identity(exe: pathlib.Path) -> tuple[int, int] | None:
    try:
        info = exe.stat()
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns


def _sha256(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def openplanet_state(prefix: pathlib.Path, game_dir: pathlib.Path, *, game_exe: str) -> dict:
    """{"status": current | stale | missing, "version": str | None}.

    current: Openplanet.dll is in the game folder and the marker records the
    game executable as it is now (size and mtime, else its SHA-256). stale: it
    was installed for an executable Connect has since updated."""
    marker = prefix / markers.OPENPLANET
    exe = game_dir / game_exe
    try:
        record = json.loads(marker.read_text())
        version = record["version"]
        if not isinstance(version, str):
            raise ValueError("version")
    except (OSError, ValueError, KeyError, TypeError):
        return {"status": "missing", "version": None}
    identity = _exe_identity(exe)
    if identity is None or not (game_dir / OPENPLANET_DLL).is_file():
        return {"status": "missing", "version": version}
    if identity == (record.get("exe_size"), record.get("exe_mtime_ns")):
        return {"status": "current", "version": version}
    try:
        same = _sha256(exe) == record.get("exe_sha256")
    except OSError:
        same = False
    return {"status": "current" if same else "stale", "version": version}


def record_openplanet(
    prefix: pathlib.Path, game_dir: pathlib.Path, version: str, *, game_exe: str
) -> None:
    """Record that Openplanet VERSION was installed for the current game executable."""
    exe = game_dir / game_exe
    info = exe.stat()
    record = {
        "version": version,
        "exe_size": info.st_size,
        "exe_mtime_ns": info.st_mtime_ns,
        "exe_sha256": _sha256(exe),
    }
    marker = prefix / markers.OPENPLANET
    staging = prefix / f"{markers.OPENPLANET}.{secrets.token_hex(4)}"
    staging.write_text(json.dumps(record) + "\n")
    os.replace(staging, marker)


def software_compositing(prefix: pathlib.Path) -> None:
    """Turn off hardware acceleration in Connect's browser (its Local State file).

    Not implemented yet (T3 main step)."""
    raise NotImplementedError("software_compositing")


def check_download() -> tuple[str, str]:
    """Whether Ubisoft's download server answers: (OPEN | BLOCKED | NO ANSWER |
    UNKNOWN, a sentence). Not implemented yet (T3 main step)."""
    raise NotImplementedError("check_download")


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) == 4 and arguments[0] == "game-dir" and arguments[2].isdigit():
        location, problem = game_dir(pathlib.Path(arguments[1]), int(arguments[2]), arguments[3])
        if problem is not None:
            print(f"error: the game is {problem}", file=sys.stderr)
            return 1
        print(location)
        return 0
    if len(arguments) == 2 and arguments[0] == "profile":
        print(profile_dir(pathlib.Path(arguments[1])))
        return 0
    print(__doc__.split("Usage: ", 1)[1].rstrip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
