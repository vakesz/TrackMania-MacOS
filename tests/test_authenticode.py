"""Authenticode checks for unpinned installer downloads (install/authenticode.py).

The fixtures come from tests/fixtures/authenticode/make_fixtures.py: a throwaway root, a signer
valid 2025-01-01 to 2025-01-04 and a timestamping authority, so every case is dated and repeatable.
"""

from pathlib import Path
import hashlib
import os
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/python"))

from trackmania_mac.install import authenticode  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/authenticode"
PUBLISHER = "Example Publisher Ltd"
MICROSOFT_ROOT_SHA256 = "5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270"
HAS_SECURITY = os.access(authenticode.SECURITY, os.X_OK)


def verify(name, publishers=(PUBLISHER,), root="root.cer", path=None):
    return authenticode.verify(path or FIXTURES / name, publishers, anchors=(FIXTURES / root,))


class PinnedRoot(unittest.TestCase):
    def test_the_committed_root_is_microsofts_identity_verification_root(self):
        data = authenticode.DEFAULT_ROOT.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), MICROSOFT_ROOT_SHA256)
        cert = authenticode._certificate(authenticode._parse_one(data))
        self.assertEqual(cert.organization(), "Microsoft Corporation")
        subject = authenticode._parse_one(cert.subject.raw).value
        self.assertIn(b"Microsoft Identity Verification Root Certificate Authority 2020", subject)
        # Self-signed: its issuer is its subject.
        self.assertEqual(cert.issuer, cert.subject.raw)

    def test_the_root_lives_where_the_launcher_payload_copies_it(self):
        self.assertEqual(authenticode.DEFAULT_ROOT.parent, ROOT / "config/trust")


@unittest.skipUnless(HAS_SECURITY, "needs /usr/bin/security")
class Verify(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-authenticode-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def copy(self, name="good.bin"):
        target = self.folder / name
        target.write_bytes((FIXTURES / name).read_bytes())
        return target

    def flip(self, path, offset):
        data = bytearray(path.read_bytes())
        data[offset] ^= 1
        path.write_bytes(bytes(data))

    def test_a_good_signature_with_a_timestamp_passes(self):
        signature = verify("good.bin")
        self.assertEqual(signature.publisher, PUBLISHER)
        self.assertEqual(signature.signed_at.isoformat(), "2025-01-02T12:00:00+00:00")

    def test_a_current_signature_without_a_timestamp_passes(self):
        signature = verify("untimestamped.bin")
        self.assertIsNone(signature.signed_at)

    def test_an_expired_signature_without_a_timestamp_is_refused(self):
        with self.assertRaisesRegex(authenticode.VerificationError, "not trusted"):
            verify("expired-untimestamped.bin")

    def test_any_changed_byte_in_the_program_is_refused(self):
        path = self.copy()
        self.flip(path, 0x200)
        with self.assertRaisesRegex(authenticode.VerificationError, "was changed"):
            verify("", path=path)

    def test_a_changed_byte_in_the_signature_is_refused(self):
        data = (FIXTURES / "good.bin").read_bytes()
        for offset in range(len(data) - 300, len(data) - 8, 37):
            path = self.copy()
            self.flip(path, offset)
            with self.subTest(offset=offset), self.assertRaises(authenticode.VerificationError):
                verify("", path=path)

    def test_another_publisher_is_refused(self):
        with self.assertRaisesRegex(authenticode.VerificationError, "signed by Someone Else"):
            verify("wrong-publisher.bin")
        verify("wrong-publisher.bin", publishers=("Someone Else",))

    def test_a_signer_without_the_code_signing_use_is_refused(self):
        with self.assertRaisesRegex(authenticode.VerificationError, "not for code signing"):
            verify("no-eku.bin")

    def test_sha1_is_refused(self):
        with self.assertRaisesRegex(authenticode.VerificationError, "SHA-1"):
            verify("sha1.bin")

    def test_a_root_that_is_not_pinned_is_refused(self):
        with self.assertRaisesRegex(authenticode.VerificationError, "not trusted"):
            verify("good.bin", root="other-root.cer")
        with self.assertRaisesRegex(authenticode.VerificationError, "not trusted"):
            verify("untimestamped.bin", root="other-root.cer")

    def test_a_timestamp_outside_the_signers_validity_is_refused(self):
        with self.assertRaisesRegex(authenticode.VerificationError, "outside the signing"):
            verify("outside-window.bin")

    def test_a_timestamp_from_a_non_timestamping_certificate_is_refused(self):
        with self.assertRaisesRegex(authenticode.VerificationError, "timestamping authority"):
            verify("tsa-no-eku.bin")

    def test_a_missing_root_file_is_named(self):
        with self.assertRaisesRegex(authenticode.VerificationError, "root certificate is missing"):
            verify("good.bin", root="absent.cer")

    def test_the_command_line_prints_the_signer_or_one_error_line(self):
        command = [sys.executable, "-m", "trackmania_mac.install.authenticode"]
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src/python"))
        good = subprocess.run(
            [*command, str(FIXTURES / "good.bin"), PUBLISHER, "--root", str(FIXTURES / "root.cer")],
            env=env, text=True, capture_output=True, check=False,
        )  # fmt: skip
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(good.stdout, f"signed by {PUBLISHER} (2025-01-02T12:00:00+00:00)\n")
        bad = subprocess.run(
            [*command, str(FIXTURES / "sha1.bin"), PUBLISHER, "--root", str(FIXTURES / "root.cer")],
            env=env, text=True, capture_output=True, check=False,
        )  # fmt: skip
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(bad.stderr, "error: the signature uses SHA-1, which is refused\n")


class Malformed(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-authenticode-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def write(self, data):
        path = self.folder / "file.exe"
        path.write_bytes(data)
        return path

    def test_unsigned_and_foreign_files_are_refused(self):
        good = (FIXTURES / "good.bin").read_bytes()
        unsigned = bytearray(good)
        entry = 0x40 + 24 + 96 + 32
        struct.pack_into("<II", unsigned, entry, 0, 0)
        cases = {
            "not a Windows program": b"#!/bin/sh\n" + bytes(100),
            "not signed": bytes(unsigned),
            "where it belongs": good + b"\0" * 8,
        }
        for text, data in cases.items():
            with self.subTest(text), self.assertRaisesRegex(authenticode.VerificationError, text):
                authenticode.verify(self.write(data), [PUBLISHER], anchors=(FIXTURES / "root.cer",))
        self.assertFalse(authenticode.is_signed(self.write(bytes(unsigned))))
        self.assertTrue(authenticode.is_signed(FIXTURES / "good.bin"))

    def test_garbage_inside_the_certificate_table_is_refused_without_a_crash(self):
        good = bytearray((FIXTURES / "good.bin").read_bytes())
        offset = struct.unpack_from("<I", good, 0x40 + 24 + 96 + 32)[0]
        for position in range(offset + 8, offset + 200, 3):
            data = bytearray(good)
            data[position] = 0xFF
            with self.subTest(position=position), self.assertRaises(authenticode.VerificationError):
                authenticode.verify(
                    self.write(bytes(data)), [PUBLISHER], anchors=(FIXTURES / "other-root.cer",)
                )


if __name__ == "__main__":
    unittest.main()
