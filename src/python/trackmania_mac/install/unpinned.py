"""Downloads that cannot be pinned to a hash: Ubisoft Connect's and Openplanet's installers.

Both vendors publish only their latest build, so there is no fixed file to pin in
config/titles. Instead every download here must come over https from a host in
ALLOWED_HOSTS (checked again after redirects), start like a Windows program, and,
where the vendor signs it, carry a valid Authenticode signature from the expected
publisher (install/authenticode.py). Openplanet's installer is not signed, so it is
trusted on https and the host allow-list alone; tests/test_supply_chain.py labels
that exception. openplanet.dev serves only the version page, which is parsed for a
version number and never run.

Usage: python -m trackmania_mac.install.unpinned fetch KIND DEST [VERSION]
       python -m trackmania_mac.install.unpinned openplanet-plan PREFIX GAME_DIR GAME_EXE [--force]
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import re
import secrets
import string
import subprocess
import sys
import tempfile
import urllib.parse

from trackmania_mac.install import authenticode, connect

ALLOWED_HOSTS = frozenset({"static3.cdn.ubi.com", "cdn.openplanet.dev", "openplanet.dev"})
CONNECT_INSTALLER_FILE = "UbisoftConnectInstaller.exe"
OPENPLANET_INSTALLER_FILE = "OpenplanetNext.exe"
_VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,6}){1,3}")
# The version page lists each build as `<h1 class="title"> 1.29.14 <small>for Trackmania</small>`.
_VERSION_HEADING = re.compile(
    r'<h1 class="title">\s*(' + _VERSION.pattern + r")\s*<small", re.IGNORECASE
)
_PAGE_MAX_BYTES = 2 << 20
_PAGE_SECONDS = 5


@dataclasses.dataclass(frozen=True)
class Source:
    label: str
    url: str  # {version} is replaced for versioned sources
    # Allowed Authenticode signers (subject O=); None for an unsigned vendor.
    publishers: frozenset[str] | None
    max_bytes: int
    version_page: str | None = None


SOURCES = {
    "ubisoft-connect": Source(
        label="Ubisoft Connect installer",
        url="https://static3.cdn.ubi.com/orbit/launcher_installer/UbisoftConnectInstaller.exe",
        publishers=frozenset({"UBISOFT ENTERTAINMENT INC."}),
        max_bytes=512 << 20,
    ),
    "openplanet": Source(
        label="Openplanet installer",
        url="https://cdn.openplanet.dev/builds/next/OpenplanetNext_{version}.exe",
        publishers=None,
        max_bytes=128 << 20,
        version_page="https://openplanet.dev/download/next",
    ),
}


class DownloadError(Exception):
    """The download failed or came from somewhere it must not."""


class SignatureError(DownloadError):
    """The file arrived but its signature could not be verified; it is kept."""


def _check_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise DownloadError(f"refused a download from {parsed.hostname or url}")


def _curl(url: str, output: pathlib.Path, max_bytes: int, extra: list[str]) -> None:
    _check_url(url)
    command = [
        "curl", "-q", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
        "--max-redirs", "3", "--max-filesize", str(max_bytes), *extra,
        "--write-out", "%{url_effective}", "--output", str(output), url,
    ]  # fmt: skip
    result = subprocess.run(command, stdout=subprocess.PIPE, text=True, check=False)
    if result.returncode != 0:
        raise DownloadError(f"the download failed (curl exit {result.returncode}): {url}")
    # Redirects stay on https (--proto-redir); the final host must be allowed too.
    _check_url(result.stdout.strip())
    if output.stat().st_size > max_bytes:
        raise DownloadError(f"the download is larger than {max_bytes} bytes: {url}")


def source_url(kind: str, version: str | None = None) -> str:
    source = SOURCES[kind]
    if "{version}" in source.url:
        if version is None or not _VERSION.fullmatch(version):
            raise DownloadError(f"invalid {source.label} version: {version}")
        return source.url.format(version=version)
    return source.url


def verify(kind: str, path: pathlib.Path) -> str:
    """Check a downloaded file; a sentence about its trust, or SignatureError."""
    source = SOURCES[kind]
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise SignatureError("it is not a Windows program")
    if source.publishers is None:
        return "not signed by its vendor; downloaded over https from an allowed host"
    try:
        signature = authenticode.verify(path, source.publishers)
    except (OSError, authenticode.VerificationError) as error:
        raise SignatureError(str(error)) from None
    return f"signed by {signature.publisher}"


def _partial(destination: pathlib.Path) -> pathlib.Path:
    """A new empty `DEST.partial.XXXXXX`, named like the shell's mktemp downloads
    so that `clean downloads` and uninstall recognise a leftover one."""
    alphabet = string.ascii_letters + string.digits
    while True:
        suffix = "".join(secrets.choice(alphabet) for _ in range(6))
        partial = destination.with_name(f"{destination.name}.partial.{suffix}")
        try:
            os.close(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
        except FileExistsError:
            continue
        return partial


def fetch(kind: str, destination: pathlib.Path, version: str | None = None, *, max_time=None):
    """Download KIND to DESTINATION and check it; return a sentence about its trust.

    A cached DESTINATION that still passes the check is used as it is. A file whose
    check fails is left at DESTINATION (so it can be looked at) and SignatureError
    is raised; the next fetch replaces it."""
    source = SOURCES[kind]
    url = source_url(kind, version)
    if destination.is_symlink() or destination.is_dir():
        raise DownloadError(f"the download destination is not a plain file: {destination}")
    if destination.is_file() and version is None:
        try:
            return "cached, " + verify(kind, destination)
        except SignatureError:
            pass
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = _partial(destination)
    try:
        extra = ["--retry", "2", "--connect-timeout", "20", "--progress-bar"]
        if max_time:
            extra += ["--max-time", str(int(max_time))]
        _curl(url, partial, source.max_bytes, extra)
        try:
            trust = verify(kind, partial)
        except SignatureError:
            os.replace(partial, destination)
            raise
        os.replace(partial, destination)
        return trust
    finally:
        if os.path.lexists(partial):
            os.unlink(partial)


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def latest_version(page: str) -> str | None:
    """The highest Openplanet version on its download page, or None."""
    versions = _VERSION_HEADING.findall(page)
    return max(versions, key=_version_key) if versions else None


def fetch_latest_version(kind: str = "openplanet") -> str | None:
    """Read the latest version from the vendor's page; None on any failure."""
    page_url = SOURCES[kind].version_page
    if page_url is None:
        return None
    with tempfile.TemporaryDirectory(prefix="trackmania-mac-version.") as folder:
        output = pathlib.Path(folder) / "page.html"
        try:
            _curl(
                page_url,
                output,
                _PAGE_MAX_BYTES,
                ["--silent", "--show-error", "--max-time", str(_PAGE_SECONDS)],
            )
            page = output.read_bytes()[:_PAGE_MAX_BYTES].decode("utf-8", "replace")
        except (OSError, DownloadError):
            return None
    return latest_version(page)


def openplanet_plan(
    prefix: pathlib.Path,
    game_dir: pathlib.Path,
    game_exe: str,
    *,
    force: bool = False,
    latest=fetch_latest_version,
) -> tuple[str, str]:
    """What Play does about Openplanet: ("install", VERSION), ("current", VERSION) or
    ("skip", REASON). Never raises for network trouble: Play must go on."""
    if not (game_dir / game_exe).is_file():
        return "skip", "the game is not installed yet"
    state = connect.openplanet_state(prefix, game_dir, game_exe=game_exe)
    version = latest()
    if version is None:
        return "skip", "the latest Openplanet version could not be read"
    recorded = state["version"]
    if force or state["status"] != "current" or not recorded:
        return "install", version
    try:
        newer = _version_key(version) > _version_key(recorded)
    except ValueError:
        newer = True
    return ("install", version) if newer else ("current", recorded)


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    command, rest = (arguments[0], arguments[1:]) if arguments else ("", [])
    if command == "fetch" and len(rest) in (2, 3) and rest[0] in SOURCES:
        kind, destination = rest[0], pathlib.Path(rest[1])
        label = SOURCES[kind].label
        try:
            trust = fetch(kind, destination, rest[2] if len(rest) == 3 else None)
        except SignatureError as error:
            print(
                f"error: the downloaded {label}'s signature could not be verified ({error}); "
                f"it is kept at {destination}",
                file=sys.stderr,
            )
            return 3
        except (OSError, DownloadError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        print(f"{label}: {trust}")
        return 0
    if command == "openplanet-plan" and len(rest) in (3, 4):
        force = rest[3:] == ["--force"]
        if len(rest) == 4 and not force:
            print(__doc__.split("Usage: ", 1)[1].rstrip(), file=sys.stderr)
            return 2
        action, detail = openplanet_plan(
            pathlib.Path(rest[0]), pathlib.Path(rest[1]), rest[2], force=force
        )
        print(f"{action} {detail}")
        return 0
    print(__doc__.split("Usage: ", 1)[1].rstrip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
