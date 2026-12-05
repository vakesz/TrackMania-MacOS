"""Regenerate the Authenticode test fixtures in this folder (tests/test_authenticode.py).

    PYTHONPATH=src/python python3 tests/fixtures/authenticode/make_fixtures.py

Only the standard library is used. The RSA keys are throwaway and exist only in memory while it
runs, so only certificates and tiny signed programs are committed. The programs are named `.bin`
so that the repository's `*.exe` ignore rule keeps applying to every real installer. Every
program is a minimal PE32 file signed by a fixed-date chain: root (2020-2045) -> signer
(2025-01-01 to 2025-01-04, like Microsoft's short-lived code-signing certificates) and
root -> timestamping authority (2024-2035).
"""

from __future__ import annotations

import datetime
import hashlib
import pathlib
import struct
import secrets
import sys

from trackmania_mac.install import authenticode

HERE = pathlib.Path(__file__).resolve().parent
PUBLISHER = "Example Publisher Ltd"
OIDS = {
    "sha1": "1.3.14.3.2.26",
    "sha256": "2.16.840.1.101.3.4.2.1",
}


# --- DER encoding ------------------------------------------------------------------------------


def tlv(tag: int, value: bytes) -> bytes:
    if len(value) < 0x80:
        return bytes([tag, len(value)]) + value
    size = len(value).to_bytes((len(value).bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(size)]) + size + value


def seq(*items: bytes) -> bytes:
    return tlv(0x30, b"".join(items))


def set_of(*items: bytes) -> bytes:
    return tlv(0x31, b"".join(sorted(items)))


def oid(text: str) -> bytes:
    parts = [int(part) for part in text.split(".")]
    body = bytearray([40 * parts[0] + parts[1]])
    for number in parts[2:]:
        chunk = [number & 0x7F]
        number >>= 7
        while number:
            chunk.append(0x80 | (number & 0x7F))
            number >>= 7
        body += bytes(reversed(chunk))
    return tlv(0x06, bytes(body))


def integer(number: int) -> bytes:
    return tlv(0x02, number.to_bytes(number.bit_length() // 8 + 1, "big", signed=True))


def octets(value: bytes) -> bytes:
    return tlv(0x04, value)


def explicit(number: int, value: bytes) -> bytes:
    return tlv(0xA0 | number, value)


def algorithm(name: str) -> bytes:
    return seq(oid(name), b"\x05\x00")


def gentime(when: datetime.datetime) -> bytes:
    return tlv(0x18, when.strftime("%Y%m%d%H%M%SZ").encode())


# --- keys and certificates ---------------------------------------------------------------------


def prime(bits: int) -> int:
    while True:
        candidate = secrets.randbits(bits) | (3 << (bits - 2)) | 1
        if all(candidate % small for small in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)):
            if probably_prime(candidate):
                return candidate


def probably_prime(number: int) -> bool:
    odd, shift = number - 1, 0
    while not odd & 1:
        odd, shift = odd >> 1, shift + 1
    for _ in range(40):
        value = pow(secrets.randbelow(number - 3) + 2, odd, number)
        if value in (1, number - 1):
            continue
        for _ in range(shift - 1):
            value = pow(value, 2, number)
            if value == number - 1:
                break
        else:
            return False
    return True


def name(*pairs: tuple[str, str]) -> bytes:
    types = {"C": "2.5.4.6", "O": "2.5.4.10", "CN": "2.5.4.3"}
    return seq(*(set_of(seq(oid(types[k]), tlv(0x0C, v.encode()))) for k, v in pairs))


def utctime(text: str) -> bytes:
    return tlv(0x17, text[2:].encode())


def extension(kind: str, value: bytes, critical: bool = False) -> bytes:
    return seq(oid(kind), b"\x01\x01\xff" if critical else b"", octets(value))


class Party:
    def __init__(self, subject: bytes) -> None:
        exponent = 65537
        while True:
            p, q = prime(1024), prime(1024)
            totient = (p - 1) * (q - 1)
            if p != q and totient % exponent:
                break
        self.modulus, self.exponent = p * q, exponent
        self.private = pow(exponent, -1, totient)
        self.subject = subject
        bits = seq(integer(self.modulus), integer(exponent))
        self.key_info = seq(algorithm(authenticode._OID_RSA), tlv(0x03, b"\x00" + bits))
        self.key_id = hashlib.sha1(bits).digest()
        self.der = b""

    def parsed(self) -> authenticode._Certificate:
        return authenticode._certificate(authenticode._parse_one(self.der))

    def sign(self, digest: str, message: bytes) -> bytes:
        info = seq(algorithm(OIDS[digest]), octets(hashlib.new(digest, message).digest()))
        size = (self.modulus.bit_length() + 7) // 8
        block = b"\x00\x01" + b"\xff" * (size - len(info) - 3) + b"\x00" + info
        return pow(int.from_bytes(block, "big"), self.private, self.modulus).to_bytes(size, "big")


def certify(
    party: Party,
    issuer: Party | None,
    dates: tuple[str, str],
    serial: int,
    *,
    ca: bool = False,
    ekus: tuple[str, ...] = (),
    eku_critical: bool = False,
) -> None:
    signer = issuer or party
    extensions = [
        extension("2.5.29.19", seq(b"\x01\x01\xff") if ca else seq(), critical=True),
        extension("2.5.29.15", tlv(0x03, b"\x01\x06" if ca else b"\x07\x80"), critical=True),
        extension("2.5.29.14", octets(party.key_id)),
    ]
    if issuer is not None:
        extensions.append(extension("2.5.29.35", seq(tlv(0x80, issuer.key_id))))
    if ekus:
        extensions.append(
            extension(authenticode._OID_EKU, seq(*(oid(e) for e in ekus)), critical=eku_critical)
        )
    tbs = seq(
        explicit(0, integer(2)),
        integer(serial),
        algorithm("1.2.840.113549.1.1.11"),
        signer.subject,
        seq(utctime(dates[0]), utctime(dates[1])),
        party.subject,
        party.key_info,
        explicit(3, seq(*extensions)),
    )
    signature = signer.sign("sha256", tbs)
    party.der = seq(tbs, algorithm("1.2.840.113549.1.1.11"), tlv(0x03, b"\x00" + signature))


# --- signing -----------------------------------------------------------------------------------


def program() -> bytearray:
    """A minimal PE32 header (no sections) followed by some body bytes."""
    data = bytearray(0x40)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x40)
    data += b"PE\0\0" + struct.pack("<HHIIIHH", 0x14C, 0, 0, 0, 0, 224, 0x0102)
    optional = bytearray(224)
    struct.pack_into("<H", optional, 0, 0x10B)
    struct.pack_into("<I", optional, 92, 16)
    data += optional
    data += bytes(range(256)) * 4
    return data


def signer_info(
    signer: Party, digest: str, content_type: str, content: bytes, unsigned: bytes = b""
) -> tuple[bytes, bytes]:
    cert = signer.parsed()
    attributes = [
        seq(oid(authenticode._OID_CONTENT_TYPE), set_of(oid(content_type))),
        seq(
            oid(authenticode._OID_MESSAGE_DIGEST),
            set_of(octets(hashlib.new(digest, content).digest())),
        ),
    ]
    signed = set_of(*attributes)
    signature = signer.sign(digest, signed)
    info = seq(
        integer(1),
        seq(cert.issuer, integer(cert.serial)),
        algorithm(OIDS[digest]),
        b"\xa0" + signed[1:],
        algorithm(authenticode._OID_RSA),
        octets(signature),
        tlv(0xA1, unsigned) if unsigned else b"",
    )
    return info, signature


def signed_data(content_type: str, content: bytes, certs: list[Party], info: bytes) -> bytes:
    body = seq(
        integer(1),
        set_of(algorithm(OIDS["sha256"])),
        seq(oid(content_type), explicit(0, content)),
        explicit(0, b"".join(party.der for party in certs)),
        set_of(info),
    )
    return seq(oid(authenticode._OID_SIGNED_DATA), explicit(0, body))


def timestamp(tsa: Party, signature: bytes, when: datetime.datetime) -> bytes:
    info = seq(
        integer(1),
        oid("1.2.3.4"),
        seq(algorithm(OIDS["sha256"]), octets(hashlib.sha256(signature).digest())),
        integer(7),
        gentime(when),
    )
    signer, _ = signer_info(tsa, "sha256", authenticode._OID_TST_INFO, info)
    return signed_data(authenticode._OID_TST_INFO, octets(info), [tsa], signer)


def sign(
    out: pathlib.Path,
    signer: Party,
    tsa: Party | None,
    when: datetime.datetime | None,
    digest: str = "sha256",
) -> None:
    data = program()
    optional = 0x40 + 24
    entry = optional + 96 + 4 * 8
    offset = len(data)
    image = hashlib.new(digest)
    for start, end in ((0, optional + 64), (optional + 68, entry), (entry + 8, offset)):
        image.update(data[start:end])
    spc = seq(
        seq(oid("1.3.6.1.4.1.311.2.1.15"), seq(tlv(0x03, b"\x00"))),
        seq(algorithm(OIDS[digest]), octets(image.digest())),
    )
    # Authenticode signs the content without its SEQUENCE header.
    content_value = authenticode._parse_one(spc).value
    info, signature = signer_info(
        signer, digest, authenticode._OID_SPC_INDIRECT_DATA, content_value
    )
    if tsa is not None and when is not None:
        token = timestamp(tsa, signature, when)
        unsigned = seq(oid(authenticode._OID_TIMESTAMP_TOKEN), set_of(token))
        info, _ = signer_info(
            signer, digest, authenticode._OID_SPC_INDIRECT_DATA, content_value, unsigned
        )
    blob = signed_data(authenticode._OID_SPC_INDIRECT_DATA, spc, [signer], info)
    blob += b"\0" * (-len(blob) % 8)
    certificate = struct.pack("<IHH", len(blob) + 8, 0x0200, 0x0002) + blob
    struct.pack_into("<II", data, entry, offset, len(certificate))
    out.write_bytes(bytes(data) + certificate)


def main() -> int:
    utc = datetime.UTC
    org = name(("C", "GB"), ("O", PUBLISHER), ("CN", PUBLISHER))
    root = Party(name(("O", "Test Root"), ("CN", "Test Root")))
    other = Party(name(("O", "Other Root"), ("CN", "Other Root")))
    leaf, long_leaf, plain = Party(org), Party(org), Party(org)
    stranger = Party(name(("O", "Someone Else"), ("CN", "Someone Else")))
    tsa = Party(name(("O", "Test TSA"), ("CN", "Test TSA")))
    bad_tsa = Party(name(("O", "Test TSA"), ("CN", "Bad TSA")))
    lifetime = ("20200101000000Z", "20450101000000Z")
    short = ("20250101000000Z", "20250104000000Z")
    tsa_life = ("20240101000000Z", "20350101000000Z")
    code, stamping = (authenticode._EKU_CODE_SIGNING,), (authenticode._EKU_TIME_STAMPING,)
    certify(root, None, lifetime, 1, ca=True)
    certify(other, None, lifetime, 2, ca=True)
    certify(leaf, root, short, 10, ekus=code)
    certify(long_leaf, root, lifetime, 11, ekus=code)
    certify(stranger, root, short, 12, ekus=code)
    certify(plain, root, short, 13)
    certify(tsa, root, tsa_life, 20, ekus=stamping, eku_critical=True)
    certify(bad_tsa, root, tsa_life, 21, ekus=code)
    inside = datetime.datetime(2025, 1, 2, 12, 0, tzinfo=utc)
    outside = datetime.datetime(2025, 2, 1, 12, 0, tzinfo=utc)
    sign(HERE / "good.bin", leaf, tsa, inside)
    sign(HERE / "untimestamped.bin", long_leaf, None, None)
    sign(HERE / "expired-untimestamped.bin", leaf, None, None)
    sign(HERE / "outside-window.bin", leaf, tsa, outside)
    sign(HERE / "wrong-publisher.bin", stranger, tsa, inside)
    sign(HERE / "no-eku.bin", plain, tsa, inside)
    sign(HERE / "tsa-no-eku.bin", leaf, bad_tsa, inside)
    sign(HERE / "sha1.bin", leaf, tsa, inside, digest="sha1")
    (HERE / "root.cer").write_bytes(root.der)
    (HERE / "other-root.cer").write_bytes(other.der)
    return 0


if __name__ == "__main__":
    sys.exit(main())
