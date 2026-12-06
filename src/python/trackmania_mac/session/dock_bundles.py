"""Dock names for Wine programs.

The Dock shows the name of the app folder in a process's executable path. The
patched Wine, when `WINE_APP_BUNDLES` names a folder, starts a Windows program
`Foo.exe` through `$WINE_APP_BUNDLES/<Display Name>.app/Contents/MacOS/wine` if
the folder holds a symlink `foo.exe` (the name lowercased) to `<Display Name>.app`
and that path resolves to the loader Wine would start anyway.

`build` makes that folder: one bundle per display name, whose `wine` links to
the runtime's loader, and one link per executable. Only the launchers' own
names are used: the title's Game app name (which follows `app-name`), that
name followed by " Launcher" for the game's own launcher, and Ubisoft
Connect's executables. It is rebuilt on every start,
so renames and runtime changes apply; a failure only costs the Dock name.
Each bundle is an LSUIElement app, so Wine still gives the process the
program's own icon and menu when its first window appears.

    python -m trackmania_mac.session.dock_bundles build TITLE_ID DIR LOADER \\
        GAME_NAME [--loader-exe NAME]
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import secrets
import shutil
import sys
import unicodedata
from pathlib import Path

from trackmania_mac.hub import registry

# Ubisoft Connect's own programs, which the registry does not list.
CONNECT_EXES = ("upc.exe", "ubisoftconnect.exe", "ubisoftgamelauncher.exe")
CONNECT_NAME = "Ubisoft Connect"
# The game's own launcher (launcher_exe) shows as "<Game app name> Launcher",
# so it never shares a Dock bundle with the game.
LAUNCHER_SUFFIX = " Launcher"
MAX_BYTES = 100
_UNPRINTABLE = frozenset(("Cc", "Cf", "Zl", "Zp"))


def display_name(raw: str) -> str:
    """RAW as a safe bundle name: no `/`, `:` or invisible characters, no leading dot."""
    text = unicodedata.normalize("NFC", raw)
    text = "".join(
        " " if char in "/:" or unicodedata.category(char) in _UNPRINTABLE else char for char in text
    )
    text = text.strip().lstrip(". ").strip()
    if text.casefold().endswith(".app"):
        text = text[: -len(".app")].strip()
    while len(text.encode("utf-8")) > MAX_BYTES:
        text = text[:-1]
    text = text.strip()
    return text or "Wine"


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "wine"


def _exe_key(name: str) -> str | None:
    base = name.strip()
    if not base or "/" in base or "\\" in base or base.startswith(".") or "\0" in base:
        return None
    return base.lower()


def mapping_for(
    title: registry.Title,
    game_name: str,
    loader_exe: str | None = None,
) -> dict[str, str]:
    """{executable: display name} for TITLE, given its Game app's name."""
    result: dict[str, str] = {}
    if "ubisoft-connect" in title.components:
        for exe in CONNECT_EXES:
            result[exe] = CONNECT_NAME
    for exe, name in (
        (title.launcher_exe, display_name(game_name) + LAUNCHER_SUFFIX),
        (loader_exe or "", game_name),
        (title.game_exe, game_name),
    ):
        key = _exe_key(exe or "")
        if key is not None:
            result[key] = name
    return result


def build(directory: Path, title_id: str, loader: Path, mapping: dict[str, str]) -> None:
    """Replace DIRECTORY with bundles for MAPPING, all linking to LOADER."""
    directory = Path(directory)
    parent = directory.parent
    stage = parent / f".{directory.name}.new.{secrets.token_hex(4)}"
    stage.mkdir(parents=True)
    try:
        bundles: dict[str, str] = {}  # case-folded display name -> bundle folder name
        for exe, raw in sorted(mapping.items()):
            key = _exe_key(exe)
            if key is None:
                continue
            name = display_name(raw)
            folder = bundles.get(name.casefold())
            if folder is None:
                folder = bundles[name.casefold()] = f"{name}.app"
                macos = stage / folder / "Contents" / "MacOS"
                macos.mkdir(parents=True)
                (macos / "wine").symlink_to(loader)
                with (stage / folder / "Contents" / "Info.plist").open("wb") as stream:
                    plistlib.dump(
                        {
                            "CFBundleExecutable": "wine",
                            "CFBundleIdentifier": f"local.trackmania-mac.{title_id}.dock.{_slug(name)}",
                            "CFBundleName": name,
                            "CFBundlePackageType": "APPL",
                            # Starts as a background app, like the bare loader:
                            # Wine sets the program's icon and menu only when it
                            # makes a background process a regular app.
                            "LSUIElement": True,
                        },
                        stream,
                    )
            (stage / key).symlink_to(folder)
        old = None
        if os.path.lexists(directory):
            old = parent / f".{directory.name}.old.{secrets.token_hex(4)}"
            os.rename(directory, old)
        os.rename(stage, directory)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dock_bundles")
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("build")
    one.add_argument("title")
    one.add_argument("directory", type=Path)
    one.add_argument("loader", type=Path)
    one.add_argument("game_name")
    one.add_argument("--loader-exe")
    arguments = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        title = registry.get(arguments.title)
        mapping = mapping_for(title, arguments.game_name, arguments.loader_exe)
        build(arguments.directory, title.id, arguments.loader, mapping)
    except (OSError, registry.RegistryError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
