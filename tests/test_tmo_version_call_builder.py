"""trackmania_mac.build.tmo_version_call_builder: the committed patch is what it writes."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "python"))

from trackmania_mac.build import tmo_version_call_builder as builder  # noqa: E402
from trackmania_mac.install import exe_patch  # noqa: E402


class CheckTests(unittest.TestCase):
    def test_the_committed_patch_matches_its_builder(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(builder.main(["--check"]), 0)
        self.assertIn("matches its builder", out.getvalue())

    def test_a_changed_patch_file_fails_the_check(self):
        document = json.loads(builder.PATCH.read_text())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "patch.json"
            # Valid for exe_patch.load, but not what the builder writes.
            path.write_text(json.dumps(dict(document, summary="other"), indent=2) + "\n")
            with self.assertRaisesRegex(SystemExit, "not what the builder writes"):
                builder.check(path)
            hooks = [dict(document["hooks"][0], va="0x410a75")]
            path.write_text(json.dumps(dict(document, hooks=hooks), indent=2) + "\n")
            with self.assertRaises(SystemExit):
                builder.check(path)

    def test_code_policy(self):
        builder.check_code(builder.code())
        start = builder.IMAGE_BASE + builder.SECTION_RVA
        elsewhere = b"\xe9" + struct.pack("<i", 0x410A7A - (start + 5))
        for code in (b"\x90" * 5, elsewhere, builder.code() + b"\xcc"):
            with self.subTest(code=code.hex()), self.assertRaises(SystemExit):
                builder.check_code(code)

    def test_the_code_jumps_back_after_the_skipped_call(self):
        patch = exe_patch.load(builder.PATCH)
        self.assertEqual(patch.data, builder.code())
        self.assertEqual(
            hashlib.sha256(patch.data).hexdigest(),
            json.loads(builder.PATCH.read_text())["section"]["sha256"],
        )


if __name__ == "__main__":
    unittest.main()
