"""Write the D9VK config a launch uses when the Frame rate preset is not the game's.

The hub's Frame rate preset (launch option TRACKMANIA_MAC_FRAME_RATE) overrides
the presentation interval the game asks Direct3D 9 for, and can cap the frame
rate, through D9VK's own options (src/d3d9/d3d9_options.cpp in the pinned D9VK):

- `display`: d3d9.presentInterval = 1, so frames follow the display's refresh
  rate (VSync).
- `60`: the same, and d3d9.maxFrameRate = 60.
- `unlimited`: d3d9.presentInterval = 0 (no VSync, no cap).

`game` adds nothing; play.sh then uses config/dxvk.conf as it is. The options
go before the first `[executable]` section of the base file, because DXVK
applies a line to the section above it; at the end they would apply only to the
last section's executable.

    python -m trackmania_mac.session.dxvk_config write BASE OUT FRAME_RATE

OUT is written to a temporary file beside it and renamed into place.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import pathlib
import sys
import tempfile
import typing

FRAME_RATES = ("game", "display", "60", "unlimited")
OPTIONS: typing.Dict[str, typing.Tuple[str, ...]] = {
    "game": (),
    "display": ("d3d9.presentInterval = 1",),
    "60": ("d3d9.presentInterval = 1", "d3d9.maxFrameRate = 60"),
    "unlimited": ("d3d9.presentInterval = 0",),
}
HEADER = "# Frame rate chosen in the TrackMania hub ({})."


def render(base: str, frame_rate: str) -> str:
    """BASE with the options FRAME_RATE needs before its first section."""
    if frame_rate not in OPTIONS:
        raise ValueError(f"Unknown frame rate: {frame_rate} (use {', '.join(FRAME_RATES)})")
    options = OPTIONS[frame_rate]
    if not options:
        return base
    lines = base.splitlines(keepends=True)
    index = next(
        (number for number, line in enumerate(lines) if line.lstrip().startswith("[")),
        len(lines),
    )
    if lines[:index] and not lines[index - 1].endswith("\n"):
        lines[index - 1] += "\n"
    block = [HEADER.format(frame_rate) + "\n"] + [option + "\n" for option in options] + ["\n"]
    return "".join(lines[:index] + block + lines[index:])


def write(base: pathlib.Path, out: pathlib.Path, frame_rate: str) -> None:
    text = render(base.read_text(encoding="utf-8"), frame_rate)
    descriptor, temporary = tempfile.mkstemp(prefix="." + out.name + ".", dir=str(out.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, out)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temporary)


def main(argv: typing.Optional[typing.List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("write")
    command.add_argument("base", type=pathlib.Path)
    command.add_argument("out", type=pathlib.Path)
    command.add_argument("frame_rate", choices=FRAME_RATES)
    args = parser.parse_args(argv)
    try:
        write(args.base, args.out, args.frame_rate)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
