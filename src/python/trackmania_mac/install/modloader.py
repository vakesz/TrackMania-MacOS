"""ModLoader (TMLoader) layout for the Competition Patch: the one definition.

Install, verification and Play in the shell, and the hub's readiness probe,
all read these paths. The shell gets them through
`python -m trackmania_mac.hub.registry export` (the same single interpreter start that
loads the title), so it only hashes the files and never restates the layout.
Paths are POSIX and relative: to the prefix for PREFIX_DIR, and to the
ModLoader directory for everything else.

The TMLoader bundle supplies only the ModLoader app. Each product (Competition
Patch, CoreMod and the modded TmForever) comes from its own pinned zip, and
`python -m trackmania_mac.install.modloader describe DIR` writes the two
description.yaml files TMLoader expects for each: one for the product and one
for the pinned version, as TMLoader would after downloading it from its index.
"""

from __future__ import annotations

import pathlib
import re
import sys
import typing

# ModLoader's program for the Forever engine and the profile Play starts.
PROGRAM_ID = "TmForever"
PROFILE = "competition"
PREFIX_DIR = "drive_c/Program Files/TMLoader"
PRODUCTS_DIR = f"database/{PROGRAM_ID}/products"
DESCRIPTION = "description.yaml"


class PinnedFile(typing.NamedTuple):
    shell_name: str
    relpath: str
    sha256: str
    label: str


class Release(typing.NamedTuple):
    """A version's entry in the product server's index.json."""

    priority: typing.Optional[int]
    # (product id, semver range or None)
    dependencies: typing.Tuple[typing.Tuple[str, typing.Optional[str]], ...]
    changelog: str


class Product(typing.NamedTuple):
    id: str  # TMLoader's product id, also its folder name
    pin: str  # prefix of its keys in config/pins.json
    slug: str  # its cached download is ModLoader-<slug>-<version>.zip
    main_file: str
    main_sha_key: str  # pins key suffix of the main file's SHA-256
    shell_rel: str  # shell variable holding the main file's relative path
    label: str
    # Product-level description.yaml fields, in TMLoader's order.
    details: typing.Tuple[typing.Tuple[str, typing.Union[str, bool]], ...]
    # Version-level description.yaml fields for each version that may be pinned.
    releases: typing.Mapping[str, Release]


PRODUCTS: typing.Tuple[Product, ...] = (
    Product(
        id="Competition Patch",
        pin="tmcomp",
        slug="CompetitionPatch",
        main_file="TMCompPatch.dll",
        main_sha_key="dll_sha256",
        shell_rel="TMCOMP_DLL_REL",
        label="Competition Patch",
        details=(
            ("name", "Competition Patch"),
            ("author", "donadigo"),
            ("type", "modification"),
            ("homepage", "https://donadigo.com/tmcp"),
            ("description", "Competition Patch for Trackmania Nations and United Forever."),
            ("icon_link", "https://donadigo.com/assets/images/icons/cpicon.png"),
        ),
        releases={
            "2.0.1": Release(
                -2147483648,
                (("CoreMod", "^1.0.10"),),
                "- Fixed issues with Tab and Enter not working\n"
                "- Fixed some lag\n"
                "- Fixed multiple instances crashing",
            ),
        },
    ),
    Product(
        id="CoreMod",
        pin="coremod",
        slug="CoreMod",
        main_file="CoreMod.dll",
        main_sha_key="dll_sha256",
        shell_rel="TMLOADER_COREMOD_DLL_REL",
        label="CoreMod",
        details=(
            ("name", "CoreMod"),
            ("author", "Tomashu"),
            ("type", "modification"),
            ("homepage", "https://tomashu.dev/"),
            (
                "description",
                "CoreMod is required by other mods to work properly. "
                "It also fixes some known issues with the original game.",
            ),
        ),
        releases={
            "1.0.12": Release(
                2000000000,
                (("TmForever", None),),
                "- Prevent accidental clicks on window focus\n- Fix some 3D skins not loading",
            ),
        },
    ),
    Product(
        id=PROGRAM_ID,
        pin="tmforever",
        slug=PROGRAM_ID,
        main_file=f"{PROGRAM_ID}.exe",
        main_sha_key="exe_sha256",
        shell_rel="TMLOADER_GAME_EXE_REL",
        label="ModLoader game runtime",
        details=(
            ("name", "TrackMania Modded Forever"),
            ("author", "Nadeo, modded by Tomashu"),
            ("type", "program"),
            ("external", True),
            ("homepage", "https://www.trackmaniaforever.com/"),
            ("description", "TrackMania Forever with modding support for both Nations and United"),
            ("icon_link", "https://tomashu.pages.dev/modloader/TmForever/TmForever/icon.png"),
        ),
        releases={
            "2.12.0-compat": Release(
                None,
                (("CoreMod", None),),
                "- Added modding support\n- Increased RAM limit to 4GB\n- Changed icon",
            ),
        },
    ),
)


def version(product: Product, pins: typing.Mapping[str, str]) -> str:
    return pins[f"{product.pin}_version"]


def release(product: Product, pins: typing.Mapping[str, str]) -> Release:
    """The pinned version's index entry; a pin bump must add one here."""
    pinned = version(product, pins)
    try:
        return product.releases[pinned]
    except KeyError:
        raise KeyError(
            f"{product.id} {pinned} is pinned but trackmania_mac.install.modloader "
            "has no release entry for it"
        ) from None


def product_dir(product: Product, pins: typing.Mapping[str, str]) -> str:
    return f"{PRODUCTS_DIR}/{product.id}/{version(product, pins)}"


def archive_name(product: Product, pins: typing.Mapping[str, str]) -> str:
    """The cached download's file name, directly in the cache."""
    return f"ModLoader-{product.slug}-{version(product, pins)}.zip"


def pinned_files(pins: typing.Mapping[str, str]) -> typing.List[PinnedFile]:
    """Every file the installed ModLoader must provide, in verification order."""
    files = [
        PinnedFile(
            "TMLOADER_EXE_REL", "TMLoader.exe", pins["tmloader_exe_sha256"], "ModLoader executable"
        )
    ]
    for product in PRODUCTS:
        files.append(
            PinnedFile(
                product.shell_rel,
                f"{product_dir(product, pins)}/{product.main_file}",
                pins[f"{product.pin}_{product.main_sha_key}"],
                f"{product.label} {version(product, pins)}",
            )
        )
    return files


# A plain YAML scalar that needs no quotes: no leading indicator, no ": ", " #" or ",".
_PLAIN = re.compile(r"^[A-Za-z0-9^(][A-Za-z0-9 ._^/()-]*$")
_RESERVED = {"true", "false", "yes", "no", "on", "off", "null", "~"}


def _scalar(value: typing.Union[str, bool, int], indent: str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if "\n" in value:
        return "|-\n" + "\n".join(
            indent + "  " + line if line else "" for line in value.split("\n")
        )
    if (
        _PLAIN.fullmatch(value)
        and value.lower() not in _RESERVED
        and not value.endswith(" ")
        and not re.fullmatch(r"[-+0-9.eE]+", value)
    ):
        return value
    return "'" + value.replace("'", "''") + "'"


def _yaml(fields: typing.Iterable[typing.Tuple[str, typing.Any]]) -> str:
    lines = []
    for key, value in fields:
        if isinstance(value, list):
            lines.append(f"{key}:")
            for item in value:
                prefix = "- "
                for item_key, item_value in item:
                    lines.append(f"{prefix}{item_key}: {_scalar(item_value, '  ')}")
                    prefix = "  "
        else:
            lines.append(f"{key}: {_scalar(value, '')}")
    return "\n".join(lines) + "\n"


def description_files(pins: typing.Mapping[str, str]) -> typing.List[typing.Tuple[str, str]]:
    """(relative path, text) of both description.yaml levels for every product."""
    files = []
    for product in PRODUCTS:
        entry = release(product, pins)
        files.append((f"{PRODUCTS_DIR}/{product.id}/{DESCRIPTION}", _yaml(product.details)))
        fields: typing.List[typing.Tuple[str, typing.Any]] = [("executable", product.main_file)]
        if entry.priority is not None:
            fields.append(("priority", entry.priority))
        fields.append(
            (
                "dependencies",
                [
                    [("id", dep)] + ([("version", ver)] if ver is not None else [])
                    for dep, ver in entry.dependencies
                ],
            )
        )
        fields.append(("changelog", entry.changelog))
        files.append((f"{product_dir(product, pins)}/{DESCRIPTION}", _yaml(fields)))
    return files


def describe(root: pathlib.Path, pins: typing.Mapping[str, str]) -> None:
    """Write every description.yaml under the ModLoader directory ROOT (LF endings)."""
    for relpath, text in description_files(pins):
        path = root / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)


def config_files() -> typing.Tuple[str, str]:
    """The product settings and the Play profile that configuration writes."""
    return (
        f"{PRODUCTS_DIR}/{PROGRAM_ID}/settings.yaml",
        f"database/{PROGRAM_ID}/profiles/{PROFILE}.yaml",
    )


def shell_assignments(pins: typing.Mapping[str, str]) -> typing.List[typing.Tuple[str, str]]:
    """(NAME, value) pairs for the shell: program, profile, products and relative paths."""
    settings, profile = config_files()
    pairs = [
        ("TMLOADER_PROGRAM_ID", PROGRAM_ID),
        ("TMLOADER_PROFILE", PROFILE),
        ("TMLOADER_PREFIX_DIR", PREFIX_DIR),
        ("TMLOADER_PRODUCTS", " ".join(product.pin.upper() for product in PRODUCTS)),
    ]
    for product in PRODUCTS:
        pairs.append((f"{product.pin.upper()}_ARCHIVE_NAME", archive_name(product, pins)))
        pairs.append((f"{product.pin.upper()}_DIR_REL", product_dir(product, pins)))
    pairs += [(item.shell_name, item.relpath) for item in pinned_files(pins)]
    pairs += [("TMLOADER_SETTINGS_REL", settings), ("TMLOADER_PROFILE_REL", profile)]
    return pairs


def main(argv: typing.Optional[typing.List[str]] = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 2 or arguments[0] != "describe":
        print("usage: python -m trackmania_mac.install.modloader describe DIR", file=sys.stderr)
        return 2
    # Imported here: the registry imports this module for its shell export.
    from trackmania_mac.hub import registry

    root = pathlib.Path(arguments[1])
    if not root.is_dir():
        print(f"error: not a directory: {root}", file=sys.stderr)
        return 1
    try:
        describe(root, registry.pins())
    except (registry.RegistryError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
