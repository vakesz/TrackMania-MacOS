"""Per-title installation state probe.

The verdicts mirror what the shell flows enforce (src/shell/lib/common.sh,
src/shell/lib/install/*.sh), so the hub never tells a different story than an
actual run through the installer. No Wine process is started here.
"""

from __future__ import annotations

import os
import pathlib
import stat
import typing

from . import paths as hub_paths
from . import registry
from trackmania_mac.guard import managed_paths, operation_guard, storage, uninstall
from trackmania_mac.install import connect, hashing, modloader, system_config
from trackmania_mac.install import version as project_version

__all__ = ["install_key", "probe", "session_active"]


class Probe(typing.NamedTuple):
    ready: bool
    note: str
    # The title's apps are installed but must be installed again; the hub's
    # install-apps action then reads as a repair. Not part of the payload.
    repair: bool = False

    def payload(self) -> dict:
        value: dict[str, object] = {"ready": self.ready}
        if self.note:
            value["note"] = self.note
        return value


def _same_bytes(left: pathlib.Path, right: pathlib.Path) -> bool:
    if not (left.is_file() and right.is_file()):
        return False
    if left.stat().st_size != right.stat().st_size:
        return False
    with left.open("rb") as one, right.open("rb") as two:
        while True:
            block_one = one.read(1024 * 1024)
            block_two = two.read(1024 * 1024)
            if block_one != block_two:
                return False
            if not block_one:
                return True


def _pin_ok(path: pathlib.Path, expected: str) -> bool:
    try:
        return path.is_file() and hashing.sha256_file(path) == expected
    except OSError:
        return False


def _loader_dir(prefix: pathlib.Path) -> pathlib.Path:
    return prefix / modloader.PREFIX_DIR


def _runtime_ready(wine: pathlib.Path | None) -> Probe:
    if wine is None:
        return Probe(False, "Wine runtime not installed")
    return Probe(True, "Wine runtime present")


def _prefix_ready(title: registry.Title, prefix: pathlib.Path) -> Probe:
    expected = title.prefix_marker
    try:
        text = managed_paths.read_marker(prefix, "PREFIX")
    except ValueError as error:
        return Probe(False, str(error))
    except (OSError, UnicodeDecodeError):
        return Probe(False, "Wine prefix not created")
    if text is None:
        return Probe(False, "Wine prefix not created")
    identity = text.strip()
    if managed_paths.marker_present(prefix, "INITIALIZING"):
        return Probe(False, "Initialization is incomplete; run install again")
    if identity == expected and (prefix / "system.reg").is_file():
        return Probe(True, "Managed wine prefix initialized")
    if not identity and title.id == "tmnf" and (prefix / "system.reg").is_file():
        return Probe(True, "Prefix from an early TrackMania Mac release preserved")
    if not identity and title.id == "tmnf":
        return Probe(False, "Legacy marker present but the prefix is not initialized")
    if identity == expected:
        return Probe(False, "Managed prefix exists but is not initialized")
    if identity and identity != expected:
        return Probe(
            False,
            f"Prefix belongs to another registered title ({identity}), "
            "clean it up or choose another TRACKMANIA_MAC_PREFIX",
        )
    return Probe(False, "Wine prefix not created")


def _directx_ready(prefix: pathlib.Path) -> Probe:
    try:
        text = managed_paths.read_marker(prefix, "DIRECTX")
        ok = text is not None and text.strip() == registry.pins()["directx_sha256"]
    except (OSError, UnicodeDecodeError, ValueError):
        ok = False
    if ok:
        return Probe(True, "DirectX June 2010 runtimes present")
    return Probe(False, "DirectX June 2010 runtimes missing")


def _renderer_ready(prefix: pathlib.Path, wine: pathlib.Path | None) -> Probe:
    if wine is None:
        return Probe(False, "Renderer needs the runtime installed first")
    source = wine.parent.parent / "lib" / "d9vk" / "d3d9.dll"
    installed = prefix / "drive_c" / "windows" / "syswow64" / "d3d9.dll"
    if _same_bytes(source, installed):
        return Probe(True, "D9VK (Direct3D 9 over Metal) ready")
    if installed.is_file():
        return Probe(False, "Prefix D9VK does not match the runtime; rerun the renderer install")
    return Probe(False, "D9VK not installed in the prefix")


def _competition_patch_ready(prefix: pathlib.Path) -> Probe:
    loader = _loader_dir(prefix)
    pin = registry.pins()
    for item in modloader.pinned_files(pin):
        if not _pin_ok(loader / item.relpath, item.sha256):
            return Probe(False, f"{item.label} is missing or does not match the pinned release")
    settings, profile = (loader / relpath for relpath in modloader.config_files())
    if not (
        settings.is_file()
        and settings.stat().st_size
        and profile.is_file()
        and profile.stat().st_size
    ):
        return Probe(False, "Competition Patch configuration files are missing")
    return Probe(
        True,
        (
            f"Competition Patch {pin['tmcomp_version']} "
            f"and CoreMod {pin['coremod_version']} "
            f"with ModLoader {pin['tmloader_bundle_version']}"
        ),
    )


# Where install and import record each official update that finished, by its
# SHA-256 (apply_official_updates in src/shell/lib/install/game.sh).
UPDATES_DONE = "trackmania-mac-updates.done"


def updates_pending(title: registry.Title, prefix: pathlib.Path) -> bool:
    """True when one of the title's pinned updates is not recorded as finished."""
    if not title.updates:
        return False
    try:
        done = set((prefix / "drive_c" / UPDATES_DONE).read_text().split())
    except (OSError, UnicodeDecodeError):
        done = set()
    return any(update.sha256 not in done for update in title.updates)


def _connect_ready(prefix: pathlib.Path) -> Probe:
    if connect.connect_exe(prefix).is_file():
        return Probe(True, "Ubisoft Connect installed")
    return Probe(False, "Ubisoft Connect not installed")


def _connect_game_ready(title: registry.Title, paths: hub_paths.TitlePaths) -> Probe:
    """Ubisoft Connect downloads the game, wherever it recorded its folder."""
    if paths.game_dir_problem is not None:
        return Probe(
            False, f"{title.name} is {paths.game_dir_problem}; TrackMania Mac cannot manage it."
        )
    if not paths.game_exe.is_file():
        return Probe(
            False,
            f"Not downloaded yet. Open Ubisoft Connect, sign in and install {title.name} there.",
        )
    return Probe(True, "Installed")


def _openplanet_ready(title: registry.Title, paths: hub_paths.TitlePaths) -> Probe:
    """Openplanet for the current game executable; Play installs it when not."""
    found = connect.openplanet_state(paths.prefix, paths.game_dir, game_exe=title.game_exe)
    if found["status"] == "current":
        return Probe(True, f"Openplanet {found['version']}")
    return Probe(False, "Installs before the next Play")


def _game_ready(title: registry.Title, paths: hub_paths.TitlePaths, prefix: pathlib.Path) -> Probe:
    if not paths.game_exe.is_file():
        return Probe(False, f"{title.name} is not installed yet")
    # A retail import whose official updates stopped: importing again skips
    # the setup and finishes them. The download flow finishes them on install.
    if title.installer == "disk-image" and updates_pending(title, prefix):
        return Probe(
            False,
            "Installed; the official updates are not finished. "
            "Run the retail installer again to finish them.",
        )
    # The overlay and NX_COMPAT steps end with the pinned executable; until then
    # importing again finishes them (src/shell/lib/commands/import.sh).
    if (
        title.installer in registry.IMPORT_INSTALLERS
        and (title.overlay is not None or title.nx_compat)
        and title.game_exe_sha256
        and not _pin_ok(paths.game_exe, title.game_exe_sha256)
    ):
        if title.source_url:
            again = "Choose Download and Install again"
        elif title.installer == registry.ARCHIVE_INSTALLER:
            again = "Install from the archive again"
        else:
            again = "Run the retail installer again"
        return Probe(
            False,
            f"Installed; the remaining install steps are not finished. {again} to finish them.",
        )
    if "competition-patch" in title.components:
        return _competition_patch_ready(prefix)
    if title.requires_serial:
        return Probe(True, "Installed; register your key with Register Player Key")
    return Probe(True, "Installed")


# Placeholders the game ships before a real key replaces them: Steam's
# STEAM_Nadeo.ini carries the template token, and "Ask" means no key yet.
_CD_KEY_PLACEHOLDERS = frozenset({"", "%cdkey%", "ask"})


def install_key(ini: pathlib.Path) -> str | None:
    """The InstallKey value from the [TmForever] section of Nadeo.ini, or None."""
    try:
        text = ini.read_bytes().decode("latin-1")
    except OSError:
        return None
    section = ""
    found: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("["):
            header = line.split(";", 1)[0].strip()
            if header.endswith("]"):
                section = header[1:-1].strip().lower()
                continue
        name, sep, value = line.partition("=")
        if sep and section == "tmforever" and name.strip().lower() == "installkey":
            # The last line wins, as in most INI readers.
            found = value.strip()
    return found


def _launcher_key_registered(title: registry.Title, paths: hub_paths.TitlePaths) -> bool:
    """Whether the game launcher stored a registered key in the player's Config.

    The retail launcher's Register key writes Config/pkey.dat under the title's
    user folder and leaves Nadeo.ini at Key=Ask. Only its presence is checked.
    """
    pkey = paths.userdata / title.user_subdir / "Config" / "pkey.dat"
    try:
        info = pkey.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size > 0


def _cd_key_ready(title: registry.Title, paths: hub_paths.TitlePaths) -> Probe:
    """Whether the game has a CD key. The key is never read into a result.

    cd_key_in_system_config: the key the launcher registered in the game folder's
    Default.SystemConfig.Gbx. cd_key_in_nadeo_ini: a real InstallKey in Nadeo.ini
    (Steam copies) or a key registered in the game launcher."""
    if title.cd_key_in_system_config:
        settings = paths.game_dir / system_config.SYSTEM_CONFIG_FILE
        if system_config.install_key_present(settings):
            return Probe(True, "CD key present")
        return Probe(False, "CD key required")
    if _launcher_key_registered(title, paths):
        return Probe(True, "CD key present")
    ini = paths.game_dir / "Nadeo.ini"
    if not ini.is_file():
        return Probe(False, "Nadeo.ini not found in the game folder")
    key = install_key(ini)
    if key is None or key.lower() in _CD_KEY_PLACEHOLDERS:
        return Probe(False, "CD key required")
    return Probe(True, "CD key present")


def _app_ready(path: pathlib.Path) -> bool:
    """A launchable app must be one of our complete, non-symlinked wrappers."""
    contents = path / "Contents"
    info = contents / "Info.plist"
    try:
        return (
            path.is_dir()
            and not path.is_symlink()
            and contents.is_dir()
            and not contents.is_symlink()
            and uninstall.has_marker(contents, "APP")
            and info.is_file()
            and not info.is_symlink()
            and uninstall.wrapper_executable(contents) is not None
        )
    except OSError:
        return False


LAUNCHER_PYTHON = "python/bin/python3"
BROKEN_LAUNCHER = (
    "The app's launcher files are incomplete, so it cannot start. Install the apps again."
)


def _launcher_python_ready(launcher: pathlib.Path) -> bool:
    """Whether the launcher holds the bundled Python the app wrappers run.

    The wrappers never fall back to another python3, and an install from a
    source checkout has none to copy, so such apps show an alert and exit."""
    python = launcher / LAUNCHER_PYTHON
    try:
        return (
            launcher.is_dir()
            and not launcher.is_symlink()
            and python.is_file()
            and os.access(python, os.X_OK)
        )
    except OSError:
        return False


def outdated_launcher_note(used: str, current: str) -> str:
    return (
        f"These apps use runtime {used} from an earlier version of the hub; this hub "
        f"uses runtime {current}. Install the apps again to update them."
    )


def _launcher_runtime_problem(paths: hub_paths.TitlePaths, title_id: str) -> str | None:
    """The note for a launcher that uses another release's runtime, or None.

    install_app records the runtime path the shell computes by default,
    runtime/<release version> in the data folder (common.sh, paths.compute), so
    its version name says which release's runtime the apps start. Once the
    shared platform of this release is set up, the prefix holds this runtime's
    D9VK, and the earlier runtime no longer matches it. A launcher whose
    settings cannot be read, or that records a runtime outside the versioned
    folders, is left to the other checks.
    """
    try:
        used = storage.launcher_runtime(paths.support, title_id)
        current = hub_paths.runtime_version()
    except (OSError, ValueError, project_version.VersionError):
        return None
    if used is None or not storage.RUNTIME_VERSION.fullmatch(used) or used == current:
        return None
    return outdated_launcher_note(used, current)


def _app_probe(app: pathlib.Path, launcher_ok: bool, outdated: str | None) -> Probe:
    if not _app_ready(app):
        return Probe(False, "")
    if not launcher_ok:
        return Probe(False, BROKEN_LAUNCHER, repair=True)
    if outdated:
        return Probe(False, outdated, repair=True)
    return Probe(True, "")


def probe(title: registry.Title, paths: hub_paths.TitlePaths | None = None) -> dict[str, Probe]:
    """State items, exactly the ones the shell flows gate on, plus cdKey.

    cdKey gates only the hub's Play button; it is added once the game files
    are in place, so a title that is not installed never shows it.

    A Ubisoft Connect title has no directx or renderer (Connect and the game
    use DXVK, which install and Play set up); it has connect instead, and
    openplanet once the game is downloaded, while the player has Openplanet on.
    Openplanet never gates Play.
    """
    resolved = paths if paths is not None else hub_paths.compute(title)
    wine = hub_paths.wine_binary(resolved)
    launcher_ok = _launcher_python_ready(resolved.launcher)
    outdated = _launcher_runtime_problem(resolved, title.id)
    items = {
        "runtime": _runtime_ready(wine),
        "prefix": _prefix_ready(title, resolved.prefix),
    }
    if "ubisoft-connect" in title.components:
        items["connect"] = _connect_ready(resolved.prefix)
        items["game"] = _connect_game_ready(title, resolved)
    else:
        items["directx"] = _directx_ready(resolved.prefix)
        items["renderer"] = _renderer_ready(resolved.prefix, wine)
        items["game"] = _game_ready(title, resolved, resolved.prefix)
    items["gameApp"] = _app_probe(resolved.app, launcher_ok, outdated)
    items["settingsApp"] = _app_probe(resolved.settings_app, launcher_ok, outdated)
    if (
        "openplanet" in title.components
        and items["game"].ready
        and connect.openplanet_enabled(resolved.root)
    ):
        items["openplanet"] = _openplanet_ready(title, resolved)
    if (title.cd_key_in_nadeo_ini or title.cd_key_in_system_config) and resolved.game_exe.is_file():
        items["cdKey"] = _cd_key_ready(title, resolved)
    return items


def session_active(prefix: pathlib.Path) -> bool:
    """True only when Wine's server lock for this prefix is provably held.

    One stat plus a momentary non-blocking lockf; never starts Wine. Anything
    unexpected counts as inactive, so the answer never raises.
    """
    try:
        operation_guard.check_inactive(prefix)
    except ValueError as error:
        return str(error).startswith("Wine is active")
    except Exception:  # noqa: BLE001 - a probe must never break the snapshot
        return False
    return False
