"""The game controllers Wine can pass to the game, as macOS lists them.

The runtime's Wine is built without SDL and udev, so its HID bus driver
(winebus.sys) finds controllers only through macOS IOHID, and opens only HID
devices whose primary usage is Generic Desktop Joystick (1, 4) or Game Pad (1, 5)
(dlls/winebus.sys/bus_iohid.c in the pinned Wine). Those reach the game's
DirectInput through Wine's hidclass and dinput. This module applies the same
rule to what `ioreg` lists, without starting Wine, so the hub and `doctor` can
say which connected controllers the game can use. Whether the game then binds
them is checked in the game itself.

`ioreg` gets about a second; when it fails or is slower, the hub's snapshot
reports an error and no devices, and `doctor` says it could not check.

    python -m trackmania_mac.hub.controllers doctor PREFIX GAME_DIR
"""

from __future__ import annotations

import argparse
import os
import pathlib
import plistlib
import re
import stat
import subprocess
import sys
import typing

IOREG = "/usr/sbin/ioreg"
TIMEOUT = 1.0
# Generic Desktop Joystick and Game Pad, the usages winebus opens.
GAMEPAD_USAGES = frozenset({(1, 4), (1, 5)})
# DLLs that carry controller input from winebus to the game; native or disabled
# copies in the prefix's DllOverrides take Wine's path away.
INPUT_DLLS = ("dinput8", "dinput", "xinput1_3", "hidclass.sys", "winebus.sys")
# DirectInput DLLs that, in the game folder, load instead of Wine's.
GAME_FOLDER_DLLS = ("dinput8.dll", "dinput.dll")
REG_LIMIT = 64 * 1024 * 1024
# A complete `ioreg -a` device list, and the primary usages in it.
DEVICE_LIST = re.compile(rb"\s*<\?xml.*?<plist[^>]*>\s*<array>", re.DOTALL)
PRIMARY_USAGE = re.compile(
    rb"<key>PrimaryUsage</key>\s*<integer>(\d+)</integer>\s*"
    rb"<key>PrimaryUsagePage</key>\s*<integer>(\d+)</integer>"
)


class Gamepad(typing.NamedTuple):
    name: str
    vendor_id: int | None
    product_id: int | None
    transport: str | None


def _int(value: object) -> int | None:
    return value if type(value) is int else None


def _primary_usage(device: dict) -> tuple[int | None, int | None]:
    # winebus reads only the primary usage (kIOHIDPrimaryUsagePageKey and
    # kIOHIDPrimaryUsageKey), not every pair in DeviceUsagePairs.
    return _int(device.get("PrimaryUsagePage")), _int(device.get("PrimaryUsage"))


def _rules_out_gamepads(data: bytes) -> bool:
    """True only when a complete device list certainly has no gamepad.

    macOS lists every HID device with all its report elements, several megabytes
    of XML that take a fifth of a second to parse, and usually none is a gamepad.
    Anything unexpected returns False, so parse() reads it in full.
    """
    if not DEVICE_LIST.match(data) or not data.rstrip().endswith(b"</array>\n</plist>"):
        return False
    pairs = PRIMARY_USAGE.findall(data)
    for key in (b"PrimaryUsage</key>", b"PrimaryUsagePage</key>"):
        if len(pairs) != data.count(key):
            return False  # a usage without its page, or written some other way
    return not any((int(page), int(usage)) in GAMEPAD_USAGES for usage, page in pairs)


def parse(data: bytes) -> list[Gamepad]:
    """The gamepads in `ioreg -a` output; ValueError when it is not such a list."""
    if _rules_out_gamepads(data):
        return []
    try:
        devices = plistlib.loads(data)
    except Exception as error:  # plistlib raises several types for malformed input
        raise ValueError("ioreg printed something that is not a property list") from error
    if not isinstance(devices, list):
        raise ValueError("ioreg did not print a list of devices")
    found = []
    for device in devices:
        if not isinstance(device, dict) or _primary_usage(device) not in GAMEPAD_USAGES:
            continue
        name = device.get("Product")
        transport = device.get("Transport")
        found.append(
            Gamepad(
                name.strip() if isinstance(name, str) and name.strip() else "Controller",
                _int(device.get("VendorID")),
                _int(device.get("ProductID")),
                transport if isinstance(transport, str) and transport else None,
            )
        )
    return found


def list_gamepads(timeout: float = TIMEOUT) -> list[Gamepad]:
    """The connected gamepads winebus would open; OSError or ValueError on failure."""
    try:
        result = subprocess.run(
            [IOREG, "-a", "-r", "-c", "IOHIDDevice", "-d", "1"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise OSError("ioreg did not answer in time") from None
    if result.returncode != 0:
        raise OSError(f"ioreg failed with status {result.returncode}")
    if not result.stdout.strip():
        return []
    return parse(result.stdout)


def payload(timeout: float = TIMEOUT) -> dict:
    """The snapshot's `controllers` object; never raises."""
    try:
        devices = list_gamepads(timeout)
    except Exception as error:  # the snapshot must not fail because of this
        return {"devices": [], "error": str(error) or type(error).__name__}
    return {
        "devices": [
            {
                "name": device.name,
                "vendorId": device.vendor_id,
                "productId": device.product_id,
                "transport": device.transport,
            }
            for device in devices
        ],
        "error": None,
    }


def _read_reg(path: pathlib.Path) -> str | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > REG_LIMIT:
            return None
        raw = stream.read(REG_LIMIT + 1)
    return raw.decode("utf-8", "replace") if len(raw) <= REG_LIMIT else None


def _section(text: str, key: str) -> dict[str, str]:
    """The values of KEY (as Wine writes it, backslashes doubled) by lower-case name."""
    header = "[" + key + "]"
    values: dict[str, str] = {}
    inside = False
    for line in text.split("\n"):
        if line.startswith("["):
            inside = line.lower() == header.lower() or line.lower().startswith(header.lower() + " ")
        elif inside:
            match = re.fullmatch(r'"([^"]*)"=(.*)', line.strip())
            if match:
                values[match.group(1).lower()] = match.group(2)
    return values


def prefix_problems(prefix: pathlib.Path) -> list[str]:
    """Settings in the prefix's registry that keep controllers from the game."""
    problems = []
    system = _read_reg(prefix / "system.reg")
    if system is not None:
        # Wine makes CurrentControlSet a link to ControlSet001 in a new prefix.
        for control_set in ("ControlSet001", "CurrentControlSet"):
            winebus = _section(system, f"System\\\\{control_set}\\\\Services\\\\WineBus")
            if winebus.get("disablehidraw", "").lower() not in ("", "dword:00000000"):
                problems.append(
                    "Wine's controller support is turned off in this prefix (WineBus DisableHidraw)."
                )
                break
    user = _read_reg(prefix / "user.reg")
    if user is not None:
        overrides = _section(user, "Software\\\\Wine\\\\DllOverrides")
        for name in INPUT_DLLS:
            for spelling in (name, "*" + name):
                value = overrides.get(spelling)
                if value is None:
                    continue
                setting = value.strip('"').lower()
                if setting == "" or setting.startswith("n"):
                    problems.append(
                        f"The prefix overrides {name} with {setting or 'nothing'}; "
                        "controllers may not reach the game."
                    )
    return problems


def game_folder_problems(game_dir: pathlib.Path) -> list[str]:
    try:
        names = {name.lower(): name for name in os.listdir(game_dir)}
    except OSError:
        return []
    return [
        f"{names[dll]} in the game folder replaces Wine's DirectInput; controllers may not work."
        for dll in GAME_FOLDER_DLLS
        if dll in names
    ]


def _describe(device: Gamepad) -> str:
    return f"{device.name} ({device.transport})" if device.transport else device.name


def doctor(prefix: pathlib.Path, game_dir: pathlib.Path) -> list[str]:
    """Doctor's lines: plain ones, and warnings starting with `warning: `."""
    lines = []
    try:
        devices = list_gamepads()
    except (OSError, ValueError) as error:
        lines.append(f"warning: Could not list the connected controllers: {error}")
    else:
        names = ", ".join(_describe(device) for device in devices) or "none connected"
        lines.append(f"Controllers the game can use: {names}")
    lines += ["warning: " + problem for problem in prefix_problems(prefix)]
    lines += ["warning: " + problem for problem in game_folder_problems(game_dir)]
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("doctor")
    command.add_argument("prefix", type=pathlib.Path)
    command.add_argument("game_dir", type=pathlib.Path)
    args = parser.parse_args(argv)
    for line in doctor(args.prefix, args.game_dir):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
