"""Check the Authenticode signature of a downloaded Windows installer.

Vendors that publish only their latest build (no fixed hash to pin) are trusted through https,
a host allow-list and this check. Only the standard library and /usr/bin/security are used:

1. The PE security directory holds exactly one WIN_CERTIFICATE (its size is that certificate's,
   padded with zeros to 8 bytes) with a PKCS#7 SignedData whose content is SpcIndirectDataContent
   for a PE image. The signer may carry no unsigned attribute but the RFC 3161 timestamp.
2. The Authenticode image hash (SHA-256 or stronger; SHA-1 is refused) matches its digest, the
   signed messageDigest matches the content, and the RSA PKCS#1 v1.5 signature over the signed
   attributes is valid for the signer certificate (the whole encoded message is compared;
   keys over 8192 bits or with an exponent other than 65537 are refused).
3. The signer has the codeSigning EKU and its subject O= is one of the expected publishers.
4. Code-signing certificates now live for days, so the time that matters is the RFC 3161
   timestamp: its token must be signed by a certificate with the timeStamping EKU, carry the
   hash of the signature, and its genTime must fall inside the signer's validity.
5. The signer and the timestamp authority must both chain to a pinned root at genTime
   (`security verify-cert -r ROOT -d genTime -L -N`, policies codeSign and timestamping);
   without a timestamp the current time is used.

Revocation is not checked.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import hashlib
import os
import pathlib
import struct
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Sequence

SECURITY = "/usr/bin/security"
# Microsoft Identity Verification Root Certificate Authority 2020, which anchors Microsoft's
# Trusted Signing (code signing) and its public timestamping service.
DEFAULT_ROOT = (
    pathlib.Path(__file__).resolve().parents[4]
    / "config"
    / "trust"
    / "microsoft-identity-verification-root-2020.cer"
)

_OID_SIGNED_DATA = "1.2.840.113549.1.7.2"
_OID_SPC_INDIRECT_DATA = "1.3.6.1.4.1.311.2.1.4"
_OID_SPC_PE_IMAGE_DATA = "1.3.6.1.4.1.311.2.1.15"
_OID_TST_INFO = "1.2.840.113549.1.9.16.1.4"
_OID_CONTENT_TYPE = "1.2.840.113549.1.9.3"
_OID_MESSAGE_DIGEST = "1.2.840.113549.1.9.4"
_OID_TIMESTAMP_TOKEN = "1.3.6.1.4.1.311.3.3.1"
_OID_RSA = "1.2.840.113549.1.1.1"
_OID_EKU = "2.5.29.37"
_OID_SKI = "2.5.29.14"
_OID_ORGANIZATION = "2.5.4.10"
_EKU_CODE_SIGNING = "1.3.6.1.5.5.7.3.3"
_EKU_TIME_STAMPING = "1.3.6.1.5.5.7.3.8"
_OID_SHA1 = "1.3.14.3.2.26"
_DIGESTS = {
    "2.16.840.1.101.3.4.2.1": "sha256",
    "2.16.840.1.101.3.4.2.2": "sha384",
    "2.16.840.1.101.3.4.2.3": "sha512",
}
# RSA signature algorithm ids that name their digest; rsaEncryption takes it from digestAlgorithm.
_RSA_WITH = {
    "1.2.840.113549.1.1.11": "sha256",
    "1.2.840.113549.1.1.12": "sha384",
    "1.2.840.113549.1.1.13": "sha512",
}
_MAX_SIGNATURE = 1 << 20
# RSA keys past this size only cost time (pow() on attacker-chosen numbers); real ones are smaller.
_MAX_RSA_BITS = 8192
_RSA_EXPONENT = 65537


class VerificationError(Exception):
    """The file is unsigned, malformed, tampered with or not from an expected publisher."""


@dataclasses.dataclass(frozen=True)
class Signature:
    publisher: str
    signed_at: datetime.datetime | None


# --- DER ---------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Node:
    tag: int
    raw: bytes  # the whole element, tag and length included
    value: bytes  # the contents

    def children(self) -> list[_Node]:
        if not self.tag & 0x20:
            raise VerificationError("malformed signature (primitive element used as constructed)")
        return _parse_all(self.value)


def _parse(data: bytes, offset: int = 0) -> tuple[_Node, int]:
    if offset + 2 > len(data):
        raise VerificationError("malformed signature (truncated element)")
    tag = data[offset]
    if tag & 0x1F == 0x1F:
        raise VerificationError("malformed signature (unsupported tag)")
    length = data[offset + 1]
    start = offset + 2
    if length & 0x80:
        count = length & 0x7F
        if count == 0 or count > 4 or start + count > len(data):
            raise VerificationError("malformed signature (bad length)")
        length = int.from_bytes(data[start : start + count], "big")
        start += count
    end = start + length
    if end > len(data):
        raise VerificationError("malformed signature (truncated element)")
    return _Node(tag, data[offset:end], data[start:end]), end


def _parse_one(data: bytes) -> _Node:
    node, end = _parse(data)
    if end != len(data):
        raise VerificationError("malformed signature (trailing data)")
    return node


def _parse_all(data: bytes) -> list[_Node]:
    nodes, offset = [], 0
    while offset < len(data):
        node, offset = _parse(data, offset)
        nodes.append(node)
    return nodes


def _expect(node: _Node, tag: int, what: str) -> _Node:
    if node.tag != tag:
        raise VerificationError(f"malformed signature ({what})")
    return node


def _oid(node: _Node) -> str:
    _expect(node, 0x06, "object identifier expected")
    value = node.value
    if not value:
        raise VerificationError("malformed signature (empty object identifier)")
    if value[-1] & 0x80:
        raise VerificationError("malformed signature (unterminated object identifier)")
    parts, number = [], 0
    for byte in value:
        number = (number << 7) | (byte & 0x7F)
        if not byte & 0x80:
            parts.append(number)
            number = 0
    first = min(parts[0] // 40, 2)
    return ".".join(str(part) for part in (first, parts[0] - 40 * first, *parts[1:]))


def _integer(node: _Node) -> int:
    return int.from_bytes(_expect(node, 0x02, "integer expected").value, "big", signed=True)


def _time(node: _Node) -> datetime.datetime:
    text = node.value.decode("ascii", "replace")
    try:
        if node.tag == 0x17:  # UTCTime
            parsed = datetime.datetime.strptime(text, "%y%m%d%H%M%SZ")
        elif node.tag == 0x18:  # GeneralizedTime, optionally with fractional seconds
            parsed = datetime.datetime.strptime(text.split(".")[0].rstrip("Z"), "%Y%m%d%H%M%S")
        else:
            raise ValueError
    except ValueError:
        raise VerificationError("malformed signature (bad time)") from None
    return parsed.replace(tzinfo=datetime.UTC)


def _digest_name(algorithm: _Node) -> str:
    oid = _oid(algorithm.children()[0])
    if oid == _OID_SHA1:
        raise VerificationError("the signature uses SHA-1, which is refused")
    if oid not in _DIGESTS:
        raise VerificationError(f"the signature uses an unsupported digest ({oid})")
    return _DIGESTS[oid]


# --- certificates ------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Certificate:
    der: bytes
    issuer: bytes
    serial: int
    subject: _Node
    not_before: datetime.datetime
    not_after: datetime.datetime
    key_algorithm: str
    modulus: int
    exponent: int
    ekus: frozenset[str] | None
    key_id: bytes | None

    def organization(self) -> str | None:
        for rdn in self.subject.children():
            for attribute in rdn.children():
                kind, value = attribute.children()
                if _oid(kind) == _OID_ORGANIZATION:
                    return value.value.decode("utf-8", "replace")
        return None


def _certificate(node: _Node) -> _Certificate:
    tbs = _expect(node.children()[0], 0x30, "certificate expected").children()
    if tbs and tbs[0].tag == 0xA0:
        tbs = tbs[1:]
    serial, _algorithm, issuer, validity, subject, key_info, *rest = tbs
    not_before, not_after = (_time(item) for item in validity.children())
    key_algorithm, key_bits = key_info.children()
    algorithm = _oid(key_algorithm.children()[0])
    modulus = exponent = 0
    if algorithm == _OID_RSA:
        bits = _expect(key_bits, 0x03, "bit string expected").value
        modulus_node, exponent_node = _parse_one(bits[1:]).children()
        modulus, exponent = _integer(modulus_node), _integer(exponent_node)
    ekus: frozenset[str] | None = None
    key_id = None
    for item in rest:
        if item.tag != 0xA3:
            continue
        for extension in item.children()[0].children():
            parts = extension.children()
            oid, value = _oid(parts[0]), _parse_one(parts[-1].value)
            if oid == _OID_EKU:
                ekus = frozenset(_oid(child) for child in value.children())
            elif oid == _OID_SKI:
                key_id = value.value
    return _Certificate(
        der=node.raw,
        issuer=issuer.raw,
        serial=_integer(serial),
        subject=subject,
        not_before=not_before,
        not_after=not_after,
        key_algorithm=algorithm,
        modulus=modulus,
        exponent=exponent,
        ekus=ekus,
        key_id=key_id,
    )


# --- CMS ---------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Signed:
    content_type: str
    content: _Node  # the [0] EXPLICIT encapsulated content
    certificates: list[_Certificate]
    signer: _Node


def _signed_data(raw: bytes) -> _Signed:
    content_info = _expect(_parse_one(raw), 0x30, "ContentInfo expected").children()
    if len(content_info) != 2 or _oid(content_info[0]) != _OID_SIGNED_DATA:
        raise VerificationError("malformed signature (not SignedData)")
    fields = _expect(content_info[1].children()[0], 0x30, "SignedData expected").children()
    encapsulated = fields[2].children()
    if len(encapsulated) != 2:
        raise VerificationError("the signature has no signed content")
    certificates: list[_Certificate] = []
    signers = None
    for item in fields[3:]:
        if item.tag == 0xA0:
            certificates = [_certificate(child) for child in item.children() if child.tag == 0x30]
        elif item.tag == 0x31:
            signers = item.children()
    if not signers or len(signers) != 1:
        raise VerificationError("the signature must have exactly one signer")
    return _Signed(_oid(encapsulated[0]), encapsulated[1], certificates, signers[0])


@dataclasses.dataclass(frozen=True)
class _SignerInfo:
    certificate: _Certificate
    digest: str
    attributes: dict[str, list[_Node]]
    attributes_der: bytes  # the signed attributes re-tagged as a SET, as signed
    unsigned: dict[str, list[_Node]]
    signature: bytes
    signature_digest: str


def _attributes(node: _Node) -> dict[str, list[_Node]]:
    result: dict[str, list[_Node]] = {}
    for attribute in node.children():
        kind, values = attribute.children()
        oid = _oid(kind)
        if oid in result:
            raise VerificationError("malformed signature (repeated attribute)")
        result[oid] = values.children()
    return result


def _signer_info(signed: _Signed) -> _SignerInfo:
    fields = signed.signer.children()
    identifier = fields[1]
    if identifier.tag == 0x30:
        issuer, serial = identifier.children()
        matches = [
            cert
            for cert in signed.certificates
            if cert.issuer == issuer.raw and cert.serial == _integer(serial)
        ]
    elif identifier.tag == 0x80:
        matches = [cert for cert in signed.certificates if cert.key_id == identifier.value]
    else:
        raise VerificationError("malformed signature (signer identifier)")
    if not matches:
        raise VerificationError("the signing certificate is not in the signature")
    digest = _digest_name(fields[2])
    rest = fields[3:]
    if not rest or rest[0].tag != 0xA0:
        raise VerificationError("the signature has no signed attributes")
    signed_attributes = rest[0]
    algorithm = _oid(rest[1].children()[0])
    if algorithm == _OID_RSA:
        signature_digest = digest
    elif algorithm in _RSA_WITH:
        signature_digest = _RSA_WITH[algorithm]
    elif algorithm == "1.2.840.113549.1.1.5":
        raise VerificationError("the signature uses SHA-1, which is refused")
    else:
        raise VerificationError(f"the signature uses an unsupported algorithm ({algorithm})")
    signature = _expect(rest[2], 0x04, "signature expected").value
    unsigned = _attributes(rest[3]) if len(rest) > 3 and rest[3].tag == 0xA1 else {}
    return _SignerInfo(
        certificate=matches[0],
        digest=digest,
        attributes=_attributes(signed_attributes),
        attributes_der=b"\x31" + signed_attributes.raw[1:],
        unsigned=unsigned,
        signature=signature,
        signature_digest=signature_digest,
    )


def _check_signer(signer: _SignerInfo, content_type: str, content: bytes) -> None:
    types = signer.attributes.get(_OID_CONTENT_TYPE)
    if not types or _oid(types[0]) != content_type:
        raise VerificationError("the signed content type does not match")
    digests = signer.attributes.get(_OID_MESSAGE_DIGEST)
    if not digests or len(digests) != 1:
        raise VerificationError("the signature has no message digest")
    if (
        _expect(digests[0], 0x04, "digest expected").value
        != hashlib.new(signer.digest, content).digest()
    ):
        raise VerificationError("the signed content does not match its digest")
    _check_rsa(signer.certificate, signer.signature, signer.signature_digest, signer.attributes_der)


def _check_rsa(certificate: _Certificate, signature: bytes, digest: str, message: bytes) -> None:
    if certificate.key_algorithm != _OID_RSA:
        raise VerificationError("the signing key is not RSA")
    if certificate.modulus.bit_length() > _MAX_RSA_BITS or certificate.exponent != _RSA_EXPONENT:
        raise VerificationError("the signing key is not a supported RSA key")
    size = (certificate.modulus.bit_length() + 7) // 8
    if size < 256 or len(signature) != size:
        raise VerificationError("the signature has the wrong size")
    encoded = pow(int.from_bytes(signature, "big"), certificate.exponent, certificate.modulus)
    if encoded.to_bytes(size, "big") != _pkcs1_v15(digest, message, size):
        raise VerificationError("the signature is not valid")


def _der(tag: int, value: bytes) -> bytes:
    if len(value) < 0x80:
        return bytes([tag, len(value)]) + value
    length = len(value).to_bytes((len(value).bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(length)]) + length + value


def _oid_der(text: str) -> bytes:
    parts = [int(part) for part in text.split(".")]
    body = bytearray([40 * parts[0] + parts[1]])
    for number in parts[2:]:
        chunk = [number & 0x7F]
        number >>= 7
        while number:
            chunk.append(0x80 | (number & 0x7F))
            number >>= 7
        body += bytes(reversed(chunk))
    return _der(0x06, bytes(body))


def _pkcs1_v15(digest: str, message: bytes, size: int) -> bytes:
    """The whole EMSA-PKCS1-v1_5 encoded message (RFC 8017 9.2), to compare byte for byte."""
    oid = next(key for key, name in _DIGESTS.items() if name == digest)
    algorithm = _der(0x30, _oid_der(oid) + b"\x05\x00")
    info = _der(0x30, algorithm + _der(0x04, hashlib.new(digest, message).digest()))
    if size < len(info) + 11:
        raise VerificationError("the signature has the wrong size")
    return b"\x00\x01" + b"\xff" * (size - len(info) - 3) + b"\x00" + info


# --- PE ----------------------------------------------------------------------------------------


def _pe_signature(data: bytes) -> tuple[bytes, list[tuple[int, int]]]:
    """The PKCS#7 blob and the byte ranges the Authenticode hash covers."""
    if data[:2] != b"MZ" or len(data) < 0x40:
        raise VerificationError("the file is not a Windows program")
    header = struct.unpack_from("<I", data, 0x3C)[0]
    if data[header : header + 4] != b"PE\0\0":
        raise VerificationError("the file is not a Windows program")
    optional = header + 24
    magic = struct.unpack_from("<H", data, optional)[0]
    if magic == 0x10B:
        directories = optional + 96
    elif magic == 0x20B:
        directories = optional + 112
    else:
        raise VerificationError("the file is not a Windows program")
    if struct.unpack_from("<I", data, directories - 4)[0] < 5:
        raise VerificationError("the file is not signed")
    checksum = optional + 64
    entry = directories + 4 * 8
    offset, size = struct.unpack_from("<II", data, entry)
    if not offset or not size:
        raise VerificationError("the file is not signed")
    if offset + size != len(data) or size > _MAX_SIGNATURE or offset < entry + 8:
        raise VerificationError("the signature is not where it belongs in the file")
    length, revision, kind = struct.unpack_from("<IHH", data, offset)
    if revision != 0x0200 or kind != 0x0002 or length < 8 or offset + length > len(data):
        raise VerificationError("the file has an unsupported signature")
    # The directory holds exactly one WIN_CERTIFICATE, padded with zeros to a multiple
    # of 8 bytes; anything more would be unsigned data appended to a signed file.
    if size != (length + 7) & ~7 or data[offset + length : offset + size].strip(b"\0"):
        raise VerificationError("the file has an unsupported signature")
    # WIN_CERTIFICATE pads its PKCS#7 blob with zeros to a multiple of 8 bytes.
    blob, end = _parse(data[offset + 8 : offset + length])
    if length - 8 - end >= 8 or data[offset + 8 + end : offset + length].strip(b"\0"):
        raise VerificationError("the file has an unsupported signature")
    ranges = [(0, checksum), (checksum + 4, entry), (entry + 8, offset)]
    return blob.raw, ranges


def is_signed(path: pathlib.Path) -> bool:
    try:
        _pe_signature(path.read_bytes())
    except VerificationError:
        return False
    return True


# --- verification ------------------------------------------------------------------------------


def _verify_chain(
    leaf: _Certificate,
    certificates: Iterable[_Certificate],
    anchors: Sequence[pathlib.Path],
    policy: str,
    when: datetime.datetime | None,
    security: str,
) -> bool:
    for anchor in anchors:
        if not anchor.is_file():
            raise VerificationError(f"the trusted root certificate is missing: {anchor}")
    with tempfile.TemporaryDirectory(prefix="trackmania-mac-chain.") as folder:
        command = [security, "verify-cert"]
        others = [cert for cert in certificates if cert.der != leaf.der]
        for index, cert in enumerate([leaf, *others]):
            file = pathlib.Path(folder) / f"{index}.cer"
            file.write_bytes(cert.der)
            command += ["-c", str(file)]
        for anchor in anchors:
            command += ["-r", str(anchor)]
        command += ["-p", policy, "-L", "-N", "-q"]
        if when is not None:
            command += ["-d", when.astimezone(datetime.UTC).strftime("%Y-%m-%d-%H:%M:%S")]
        result = subprocess.run(command, capture_output=True, check=False)
    return result.returncode == 0


def _timestamp(signer: _SignerInfo) -> tuple[_Signed, _SignerInfo, datetime.datetime] | None:
    tokens = signer.unsigned.get(_OID_TIMESTAMP_TOKEN)
    if not tokens:
        return None
    if len(tokens) != 1:
        raise VerificationError("the signature has more than one timestamp")
    token = _signed_data(tokens[0].raw)
    if token.content_type != _OID_TST_INFO:
        raise VerificationError("the timestamp is malformed")
    content = _expect(token.content.children()[0], 0x04, "timestamp content expected").value
    authority = _signer_info(token)
    _check_signer(authority, _OID_TST_INFO, content)
    info = _parse_one(content).children()
    imprint = info[2].children()
    digest = _digest_name(imprint[0])
    if imprint[1].value != hashlib.new(digest, signer.signature).digest():
        raise VerificationError("the timestamp does not belong to this signature")
    gen_time = _time(info[4])
    if authority.certificate.ekus is None or _EKU_TIME_STAMPING not in authority.certificate.ekus:
        raise VerificationError("the timestamp was not made by a timestamping authority")
    return token, authority, gen_time


def verify(
    path: pathlib.Path,
    publishers: Iterable[str],
    *,
    anchors: Sequence[pathlib.Path] = (DEFAULT_ROOT,),
    security: str = SECURITY,
) -> Signature:
    """Raise VerificationError unless `path` is validly signed by one of `publishers`."""
    try:
        return _verify(path, frozenset(publishers), anchors, security)
    except (IndexError, ValueError, struct.error):
        raise VerificationError("malformed signature") from None


def _verify(
    path: pathlib.Path, allowed: frozenset[str], anchors: Sequence[pathlib.Path], security: str
) -> Signature:
    data = path.read_bytes()
    blob, ranges = _pe_signature(data)
    signed = _signed_data(blob)
    if signed.content_type != _OID_SPC_INDIRECT_DATA:
        raise VerificationError("the signature is not an Authenticode signature")
    spc = _expect(signed.content.children()[0], 0x30, "SpcIndirectDataContent expected")
    if _oid(spc.children()[0].children()[0]) != _OID_SPC_PE_IMAGE_DATA:
        raise VerificationError("the signature is not for a Windows program")
    digest_info = spc.children()[1].children()
    image_digest = _digest_name(digest_info[0])
    image_hash = hashlib.new(image_digest)
    for start, end in ranges:
        image_hash.update(data[start:end])
    if image_hash.digest() != _expect(digest_info[1], 0x04, "digest expected").value:
        raise VerificationError("the file does not match its signature (it was changed)")

    signer = _signer_info(signed)
    # Unsigned attributes are not covered by the signature; only the timestamp may be there.
    if set(signer.unsigned) - {_OID_TIMESTAMP_TOKEN}:
        raise VerificationError("the signature carries unsigned data other than a timestamp")
    # Authenticode signs the SpcIndirectDataContent value without its own tag and length.
    _check_signer(signer, _OID_SPC_INDIRECT_DATA, spc.value)
    leaf = signer.certificate
    if leaf.ekus is None or _EKU_CODE_SIGNING not in leaf.ekus:
        raise VerificationError("the signing certificate is not for code signing")
    publisher = leaf.organization()
    if publisher not in allowed:
        raise VerificationError(f"the file is signed by {publisher or 'an unnamed signer'}")

    stamp = _timestamp(signer)
    when = None
    if stamp is not None:
        token, authority, when = stamp
        if not leaf.not_before <= when <= leaf.not_after:
            raise VerificationError("the timestamp is outside the signing certificate's validity")
        if not _verify_chain(
            authority.certificate, token.certificates, anchors, "timestamping", when, security
        ):
            raise VerificationError("the timestamping authority is not trusted")
    if not _verify_chain(leaf, signed.certificates, anchors, "codeSign", when, security):
        raise VerificationError("the signing certificate is not trusted")
    return Signature(publisher, when)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="authenticode")
    parser.add_argument("file", type=pathlib.Path)
    parser.add_argument("publisher", nargs="+")
    parser.add_argument("--root", type=pathlib.Path, action="append")
    args = parser.parse_args(argv)
    try:
        signature = verify(args.file, args.publisher, anchors=args.root or (DEFAULT_ROOT,))
    except (OSError, VerificationError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    when = signature.signed_at.isoformat() if signature.signed_at else "no timestamp"
    print(f"signed by {signature.publisher} ({when})")
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
