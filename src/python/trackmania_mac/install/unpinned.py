"""Downloads that cannot be pinned to a hash: Ubisoft Connect's and Openplanet's installers.

Both vendors publish only their latest build, so there is no fixed file to pin in
config/titles. Instead every download here must come over https from the one host
its source allows (checked again after redirects), start like a Windows program,
and, where the vendor signs it, carry a valid Authenticode signature from the
expected publisher (install/authenticode.py). Openplanet's installer is not signed,
so it is trusted on https and the host allow-list alone; tests/test_supply_chain.py
labels that exception. openplanet.dev serves only the version page, which is parsed
for a version number and never run. Every transfer has an overall time limit and
fails when it stalls (below 1 KB/s for a minute), so a hung server cannot hold
Install or Play.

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

# By absolute path, so a curl earlier in PATH is never run.
CURL = "/usr/bin/curl"
CONNECT_INSTALLER_FILE = "UbisoftConnectInstaller.exe"
OPENPLANET_INSTALLER_FILE = "OpenplanetNext.exe"
_VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,6}){1,3}")
# The version page lists each build as `<h1 class="title"> 1.29.14 <small>for Trackmania</small>`.
_VERSION_HEADING = re.compile(
    r'<h1 class="title">\s*(' + _VERSION.pattern + r")\s*<small", re.IGNORECASE
)
_PAGE_MAX_BYTES = 2 << 20
_PAGE_SECONDS = 5
# A transfer slower than this many bytes a second for this many seconds fails.
_SPEED_LIMIT = ("--speed-limit", "1024", "--speed-time", "60")


@dataclasses.dataclass(frozen=True)
class Source:
    label: str
    url: str  # {version} is replaced for versioned sources
    # Allowed Authenticode signers (subject O=); None for an unsigned vendor.
    publishers: frozenset[str] | None
    max_bytes: int
    max_seconds: int  # the whole download, retries included
    host: str  # the only host the installer may come from
    version_page: str | None = None
    version_host: str | None = None  # the only host the version page may come from


SOURCES = {
    "ubisoft-connect": Source(
        label="Ubisoft Connect installer",
        url="https://static3.cdn.ubi.com/orbit/launcher_installer/UbisoftConnectInstaller.exe",
        publishers=frozenset({"UBISOFT ENTERTAINMENT INC."}),
        max_bytes=512 << 20,
        max_seconds=30 * 60,
        host="static3.cdn.ubi.com",
    ),
    "openplanet": Source(
        label="Openplanet installer",
        url="https://cdn.openplanet.dev/builds/next/OpenplanetNext_{version}.exe",
        publishers=None,
        max_bytes=128 << 20,
        max_seconds=120,
        host="cdn.openplanet.dev",
        version_page="https://openplanet.dev/download/next",
        version_host="openplanet.dev",
    ),
}
# Every host any source may use (tests/test_supply_chain.py keeps this exact).
ALLOWED_HOSTS = frozenset(
    host for source in SOURCES.values() for host in (source.host, source.version_host) if host
)


class DownloadError(Exception):
    """The download failed or came from somewhere it must not."""


class SignatureError(DownloadError):
    """The file arrived but its signature could not be verified; it is kept."""


def _check_url(url: str, host: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != host:
        raise DownloadError(f"refused a download from {parsed.hostname or url}")


def _curl(
    url: str, host: str, output: pathlib.Path, max_bytes: int, max_seconds: int, extra: list[str]
) -> None:
    _check_url(url, host)
    command = [
        CURL, "-q", "--fail", "--location", "--proto", "=https", "--proto-redir",
        "=https", "--max-redirs", "3", "--max-filesize", str(max_bytes),
        "--max-time", str(max_seconds), *_SPEED_LIMIT, *extra,
        "--write-out", "%{url_effective}", "--output", str(output), url,
    ]  # fmt: skip
    try:
        # curl starts --max-time again for every retry; this limit covers them all.
        result = subprocess.run(
            command, stdout=subprocess.PIPE, text=True, check=False, timeout=max_seconds
        )
    except subprocess.TimeoutExpired:
        raise DownloadError(f"the download took over {max_seconds} seconds: {url}") from None
    if result.returncode != 0:
        raise DownloadError(f"the download failed (curl exit {result.returncode}): {url}")
    # Redirects stay on https (--proto-redir); the final host must be the same one.
    _check_url(result.stdout.strip(), host)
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


def fetch(kind: str, destination: pathlib.Path, version: str | None = None):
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
        _curl(url, source.host, partial, source.max_bytes, source.max_seconds, extra)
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
    page_url, host = SOURCES[kind].version_page, SOURCES[kind].version_host
    if page_url is None or host is None:
        return None
    with tempfile.TemporaryDirectory(prefix="trackmania-mac-version.") as folder:
        output = pathlib.Path(folder) / "page.html"
        try:
            _curl(
                page_url,
                host,
                output,
                _PAGE_MAX_BYTES,
                _PAGE_SECONDS,
                ["--silent", "--show-error", "--connect-timeout", str(_PAGE_SECONDS)],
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
