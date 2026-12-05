"""Build the TrackMania Original start patch, config/exe-patches/tm-original/skip-version-log.json.

The StarForce-free TMORIGINAL.EXE of the community repack starts with a stub that
its stripper put into padding before WinMain, at 0x410a70:

    410a70: e8 8b fc ff ff   call 0x410700   ; logs the Version registry value
    410a75: e8 46 2c 00 00   call 0x4136c0   ; logs from globals
    410a7a: e9 31 22 ff ff   jmp  0x402cb0   ; malloc

WinMain calls it in place of malloc(0x38). The first call uses ECX as its object,
but nothing sets ECX there, so it reads a garbage object and the game stops with
"abnormal program termination" (see "TrackMania Original" in docs/runtime.md).
The patch skips that call: a jmp at 0x410a70 into the added section, whose only
code is a jmp back to 0x410a75.

The code is one relative jmp, so this builder writes it from the constants below
and needs no compiler or assembler. It is the patch's `source`.

    python -m trackmania_mac.build.tmo_version_call_builder           # rewrite the patch
    python -m trackmania_mac.build.tmo_version_call_builder --check   # check, change nothing

--check fails unless the committed patch is exactly what the builder writes, and
checks the code itself: one 5-byte jmp to 0x410a75 from the section's start.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import pathlib
import struct
import sys
import typing

from trackmania_mac.install import exe_patch

ROOT = pathlib.Path(__file__).resolve().parents[4]
PATCH = ROOT / "config/exe-patches/tm-original/skip-version-log.json"
SOURCE = "src/python/trackmania_mac/build/tmo_version_call_builder.py"
IMAGE_BASE = 0x400000
SECTION_NAME = ".tmo"
SECTION_RVA = 0x7D9000  # the end of the repack's 1.5.2 image
# The stub's first call (call 0x410700), replaced by the jmp into the section.
HOOK_VA = 0x410A70
HOOK_REPLACES = "e88bfcffff"
# The stub's second call, where the section's code returns.
RETURN_VA = 0x410A75
SUMMARY = (
    "Skips the call at 0x410a70 in the StarForce stripper's stub before WinMain of "
    "TrackMania Original 1.5.2 (repack TMORIGINAL.EXE), which runs with an unset ECX."
)


def code() -> bytes:
    """The section: a jmp from its start back to RETURN_VA."""
    start = IMAGE_BASE + SECTION_RVA
    return b"\xe9" + struct.pack("<i", RETURN_VA - (start + 5))


def check_code(data: bytes) -> None:
    """The code is exactly one relative jmp to RETURN_VA."""
    start = IMAGE_BASE + SECTION_RVA
    if len(data) != 5 or data[0] != 0xE9:
        raise SystemExit("the code must be one 5-byte relative jmp")
    (distance,) = struct.unpack_from("<i", data, 1)
    if start + 5 + distance != RETURN_VA:
        raise SystemExit(f"the jmp does not return to {RETURN_VA:#x}")


def patch_document(data: bytes) -> str:
    encoded = base64.b64encode(data).decode()
    document = {
        "format": exe_patch.FORMAT,
        "version": exe_patch.VERSION,
        "summary": SUMMARY,
        "source": SOURCE,
        "section": {
            "name": SECTION_NAME,
            "rva": f"{SECTION_RVA:#x}",
            "data": [encoded[start : start + 76] for start in range(0, len(encoded), 76)],
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        "hooks": [{"va": f"{HOOK_VA:#x}", "replaces": HOOK_REPLACES, "target": "0x0"}],
    }
    return json.dumps(document, indent=2) + "\n"


def check(path: pathlib.Path = PATCH) -> None:
    """The committed patch at PATH is what the builder writes, and its code is checked."""
    patch = exe_patch.load(path)
    check_code(patch.data)
    if path.read_text() != patch_document(code()):
        raise SystemExit(f"{path.name} is not what the builder writes; rebuild it.")
    if [(hook.va, hook.replaces.hex(), hook.target) for hook in patch.hooks] != [
        (HOOK_VA, HOOK_REPLACES, 0)
    ]:
        raise SystemExit(f"{path.name} does not hook only {HOOK_VA:#x}")


def main(argv: typing.Optional[typing.List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="check only; change nothing")
    args = parser.parse_args(argv)
    name = PATCH.relative_to(ROOT)
    if args.check:
        check()
        print(f"{name} matches its builder")
        return 0
    data = code()
    check_code(data)
    PATCH.parent.mkdir(parents=True, exist_ok=True)
    PATCH.write_text(patch_document(data))
    print(f"Wrote {name} ({len(data)} bytes of code)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
