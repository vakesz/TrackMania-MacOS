"""Read the release version: [project] version in pyproject.toml.

uv.lock mirrors it. src/shell/lib/version.sh reads it the same way, and
tests/test_project.py checks that both readers agree. The shell reads only that
line; this one also needs the rest of the file to be valid TOML.
"""

from __future__ import annotations

import pathlib
import re
import tomllib

# The value ends up in runtime paths and release URLs.
_FORMAT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")


class VersionError(ValueError):
    """pyproject.toml has no usable [project] version."""


def read(root: str | pathlib.Path) -> str:
    """The [project] version from ROOT/pyproject.toml.

    Raises OSError when the file cannot be read and VersionError when the
    value is missing or not a plain token.
    """
    path = pathlib.Path(root) / "pyproject.toml"
    try:
        project = tomllib.loads(path.read_text(encoding="utf-8")).get("project")
    except tomllib.TOMLDecodeError as error:
        raise VersionError(f"{path} is not valid TOML: {error}") from error
    version = project.get("version") if isinstance(project, dict) else None
    if not isinstance(version, str) or not _FORMAT.fullmatch(version):
        raise VersionError(f"{path} has no valid [project] version (got {version!r})")
    return version
