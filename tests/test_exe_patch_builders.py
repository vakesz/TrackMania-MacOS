"""The committed exe patches are what their builders write (tmo_version_call, sse_particles)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "python"))

from trackmania_mac.build import sse_particles_builder as sse  # noqa: E402
from trackmania_mac.build import tmo_version_call_builder as tmo  # noqa: E402
from trackmania_mac.install import exe_patch  # noqa: E402


class TmoVersionCallBuilderTests(unittest.TestCase):
    def test_the_committed_patch_matches_its_builder(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(tmo.main(["--check"]), 0)
        self.assertIn("matches its builder", out.getvalue())

    def test_a_changed_patch_file_fails_the_check(self):
        document = json.loads(tmo.PATCH.read_text())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "patch.json"
            # Valid for exe_patch.load, but not what the builder writes.
            path.write_text(json.dumps(dict(document, summary="other"), indent=2) + "\n")
            with self.assertRaisesRegex(SystemExit, "not what the builder writes"):
                tmo.check(path)
            hooks = [dict(document["hooks"][0], va="0x410a75")]
            path.write_text(json.dumps(dict(document, hooks=hooks), indent=2) + "\n")
            with self.assertRaises(SystemExit):
                tmo.check(path)

    def test_code_policy(self):
        tmo.check_code(tmo.code())
        start = tmo.IMAGE_BASE + tmo.SECTION_RVA
        elsewhere = b"\xe9" + struct.pack("<i", 0x410A7A - (start + 5))
        for code in (b"\x90" * 5, elsewhere, tmo.code() + b"\xcc"):
            with self.subTest(code=code.hex()), self.assertRaises(SystemExit):
                tmo.check_code(code)

    def test_the_code_jumps_back_after_the_skipped_call(self):
        patch = exe_patch.load(tmo.PATCH)
        self.assertEqual(patch.data, tmo.code())
        self.assertEqual(
            hashlib.sha256(patch.data).hexdigest(),
            json.loads(tmo.PATCH.read_text())["section"]["sha256"],
        )


COMMITTED = exe_patch.load(sse.PATCH).data
START = sse.IMAGE_BASE + sse.SECTION_RVA


@unittest.skipUnless(
    shutil.which(sse.ASSEMBLER) and shutil.which(sse.OBJDUMP),
    "needs the i686 MinGW binutils",
)
class SseParticlesBuilderTests(unittest.TestCase):
    def check(self, assembler, assembled=None):
        out = io.StringIO()
        with (
            mock.patch.object(sse, "compiler_version", return_value=None),
            mock.patch.object(sse, "assembler_version", return_value=assembler),
            contextlib.redirect_stdout(out),
        ):
            if assembled is None:
                return sse.main(["--check"]), out.getvalue()
            with mock.patch.object(sse, "assemble", return_value=assembled):
                return sse.main(["--check"]), out.getvalue()

    def test_the_pinned_assembler_reproduces_the_committed_code(self):
        status, out = self.check(sse.ASSEMBLER_VERSION)
        self.assertEqual(status, 0)
        self.assertIn("matches billboards.s and entry.s (2080 bytes of code)", out)
        with self.assertRaisesRegex(SystemExit, "does not match its source"):
            self.check(sse.ASSEMBLER_VERSION, assembled=COMMITTED[:-1] + b"\xcc")

    def test_another_assembler_checks_the_committed_code_without_comparing_bytes(self):
        status, out = self.check("2.41", assembled=b"encoded differently")
        self.assertEqual(status, 0)
        self.assertIn(
            "the byte comparison was skipped because i686-w64-mingw32-as is binutils 2.41, "
            "not the pinned 2.47",
            out,
        )

    def test_the_committed_code_is_checked_whatever_the_assembler(self):
        broken = COMMITTED[:0x40] + b"\xd9\x05\x00\x90\xce\x00" + COMMITTED[0x46:]
        with (
            mock.patch.object(exe_patch, "load", return_value=mock.Mock(data=broken)),
            mock.patch.object(sse, "patch_document", return_value=sse.PATCH.read_text()),
            self.assertRaisesRegex(SystemExit, "x87 instruction"),
        ):
            self.check("2.41")

    def test_code_policy(self):
        sse.check_code(COMMITTED)

        def at(offset, data):
            return COMMITTED[:offset] + data + COMMITTED[offset + len(data) :]

        jump = (START + 0x500000 - (START + 0x45)).to_bytes(4, "little")
        for code, message in (
            (at(0x40, b"\xd9\x05\x00\x90\xce\x00"), "x87 instruction"),
            (at(0x40, b"\xa1\x00\x90\xce\x00"), "absolute address"),
            (at(0x40, b"\xe9" + jump), "jump out of the code"),
            (at(0x1A, b"\x90" * 5), "all of the game's three"),
            (at(0x00, b"\x90"), "no entry at offset 0x0"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(SystemExit, message):
                sse.check_code(code)


if __name__ == "__main__":
    unittest.main()
