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


def directory_entry(data):
    """Offset of the security directory entry (offset, size) in a PE32 fixture."""
    return struct.unpack_from("<I", data, 0x3C)[0] + 24 + 96 + 32


def rebuild(node, children):
    """NODE with its contents replaced by CHILDREN, lengths re-encoded."""
    return authenticode._der(node.tag, b"".join(children))


def with_blob(data, blob):
    """DATA with its WIN_CERTIFICATE replaced by one holding BLOB (padded to 8 bytes)."""
    data = bytearray(data)
    entry = directory_entry(data)
    offset = struct.unpack_from("<I", data, entry)[0]
    blob += b"\0" * (-len(blob) % 8)
    certificate = struct.pack("<IHH", len(blob) + 8, 0x0200, 0x0002) + blob
    struct.pack_into("<II", data, entry, offset, len(certificate))
    return bytes(data[:offset]) + certificate


def with_unsigned_attribute(data, attribute):
    """DATA with ATTRIBUTE added to the main signer's unsigned attributes. They are not
    covered by the signature, so everything else still verifies."""
    blob, _ = authenticode._pe_signature(data)
    info = authenticode._parse_one(blob)
    kind, wrapper = info.children()
    (signed_data,) = wrapper.children()
    *fields, signers = signed_data.children()
    (signer,) = signers.children()
    *signer_fields, unsigned = signer.children()
    assert unsigned.tag == 0xA1
    unsigned = rebuild(unsigned, [child.raw for child in unsigned.children()] + [attribute])
    signer = rebuild(signer, [child.raw for child in signer_fields] + [unsigned])
    signers = rebuild(signers, [signer])
    signed_data = rebuild(signed_data, [child.raw for child in fields] + [signers])
    return with_blob(data, rebuild(info, [kind.raw, rebuild(wrapper, [signed_data])]))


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

    def test_bytes_appended_inside_a_grown_security_directory_are_refused(self):
        data = bytearray((FIXTURES / "good.bin").read_bytes())
        entry = directory_entry(data)
        offset, size = struct.unpack_from("<II", data, entry)
        for extra, filler in ((4096, b"EVIL".ljust(4096, b"A")), (8, b"\0" * 8)):
            grown = bytearray(data)
            struct.pack_into("<II", grown, entry, offset, size + extra)
            path = self.folder / "grown.bin"
            path.write_bytes(bytes(grown) + filler)
            with self.subTest(extra=extra):
                with self.assertRaisesRegex(
                    authenticode.VerificationError, "unsupported signature"
                ):
                    verify("", path=path)
        # Non-zero padding inside the 8-byte rounding is refused too.
        length = struct.unpack_from("<I", data, offset)[0]
        short = bytearray(data)
        struct.pack_into("<I", short, offset, length - 1)
        path = self.folder / "padding.bin"
        path.write_bytes(bytes(short[:-1]) + b"X")
        with self.assertRaisesRegex(authenticode.VerificationError, "unsupported signature"):
            verify("", path=path)

    def test_an_unsigned_attribute_other_than_the_timestamp_is_refused(self):
        data = (FIXTURES / "good.bin").read_bytes()
        # The rebuilt file still verifies as long as it adds nothing.
        path = self.folder / "rebuilt.bin"
        path.write_bytes(with_blob(data, authenticode._pe_signature(data)[0]))
        verify("", path=path)
        nested = authenticode._der(
            0x30,
            authenticode._oid_der("1.3.6.1.4.1.311.2.4.1")
            + authenticode._der(0x31, authenticode._der(0x04, b"another signature")),
        )
        path.write_bytes(with_unsigned_attribute(data, nested))
        with self.assertRaisesRegex(authenticode.VerificationError, "other than a timestamp"):
            verify("", path=path)

    def test_a_signature_for_something_other_than_a_pe_image_is_refused(self):
        data = (FIXTURES / "good.bin").read_bytes()
        pe_image = authenticode._oid_der(authenticode._OID_SPC_PE_IMAGE_DATA)
        self.assertEqual(data.count(pe_image), 1)
        path = self.folder / "other-type.bin"
        path.write_bytes(data.replace(pe_image, pe_image[:-1] + b"\x10"))
        with self.assertRaisesRegex(authenticode.VerificationError, "not for a Windows program"):
            verify("", path=path)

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


class Rsa(unittest.TestCase):
    """_check_rsa compares the whole PKCS#1 v1.5 encoded message and bounds the key."""

    @classmethod
    def setUpClass(cls):
        # A throwaway 2048-bit key (two 1024-bit primes as make_fixtures.py makes them).
        sys.path.insert(0, str(FIXTURES))
        try:
            import make_fixtures
        finally:
            sys.path.remove(str(FIXTURES))
        cls.make = make_fixtures
        cls.party = make_fixtures.Party(make_fixtures.name(("O", "Key"), ("CN", "Key")))

    def certificate(self, modulus=None, exponent=None):
        return authenticode._Certificate(
            der=b"", issuer=b"", serial=1, subject=authenticode._Node(0x30, b"\x30\x00", b""),
            not_before=None, not_after=None, key_algorithm=authenticode._OID_RSA,
            modulus=modulus or self.party.modulus, exponent=exponent or self.party.exponent,
            ekus=None, key_id=None,
        )  # fmt: skip

    def raw_sign(self, block):
        party = self.party
        size = (party.modulus.bit_length() + 7) // 8
        return pow(int.from_bytes(block, "big"), party.private, party.modulus).to_bytes(size, "big")

    def test_only_the_exact_encoding_passes(self):
        message = b"signed attributes"
        size = (self.party.modulus.bit_length() + 7) // 8
        authenticode._check_rsa(
            self.certificate(), self.party.sign("sha256", message), "sha256", message
        )
        make = self.make
        digest = hashlib.sha256(message).digest()
        loose = {
            # No NULL parameters: the old DigestInfo parse took it.
            "no NULL": make.seq(make.seq(make.oid(make.OIDS["sha256"])), make.octets(digest)),
            # Trailing bytes after the DigestInfo.
            "trailing": make.seq(make.algorithm(make.OIDS["sha256"]), make.octets(digest)) + b"\0",
        }
        for label, info in loose.items():
            block = b"\x00\x01" + b"\xff" * (size - len(info) - 3) + b"\x00" + info
            with (
                self.subTest(label),
                self.assertRaisesRegex(authenticode.VerificationError, "not valid"),
            ):
                authenticode._check_rsa(self.certificate(), self.raw_sign(block), "sha256", message)

    def test_huge_moduli_and_other_exponents_are_refused_before_the_math(self):
        for certificate in (
            self.certificate(modulus=(1 << 8200) + 1),
            self.certificate(exponent=3),
            self.certificate(exponent=(1 << 4096) + 1),
        ):
            with self.assertRaisesRegex(authenticode.VerificationError, "not a supported RSA"):
                authenticode._check_rsa(certificate, bytes(1025), "sha256", b"")


class Malformed(unittest.TestCase):
    def test_an_object_identifier_with_an_unterminated_last_byte_is_refused(self):
        self.assertEqual(authenticode._oid(authenticode._parse_one(b"\x06\x01\x2b")), "1.3")
        with self.assertRaisesRegex(authenticode.VerificationError, "unterminated"):
            authenticode._oid(authenticode._parse_one(b"\x06\x02\x2b\x86"))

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
