"""Hub snapshot assembly (schema 3).

One defective title registry entry must not truncate the document; the layer
above gets a per-title error field instead. Swift clients render `error` as a
title-card problem, never as a broken window.

`migration` says whether files of an earlier release still wait to move into
the data folder (trackmania_mac.guard.relocate). Until they have, no title offers an
action: a fresh install would otherwise start beside the old one.

`storage` (trackmania_mac.guard.storage) sizes what the Settings window can clean,
and each title's `launchOptions` are the game defaults its installed launcher
records; both are read without running anything. `controllers`
(trackmania_mac.hub.controllers) lists the connected controllers Wine can pass
to the games; it asks `ioreg` for about a second at most and never starts Wine. `appNames` are the names of
its installed apps, which `rename-apps` changes (trackmania_mac.app.names).
"""

from __future__ import annotations

import os
import pathlib

from trackmania_mac.app import launcher_config
from trackmania_mac.guard import relocate
from trackmania_mac.guard import storage
from trackmania_mac.guard import uninstall
from trackmania_mac.install import connect
from trackmania_mac.install import display_config
from trackmania_mac.install import version as project_version

from . import controllers
from . import paths as hub_paths
from . import registry
from . import state

SCHEMA = 3
# The actions that accept --runtime; the snapshot flags them (runtimeChoice)
# while the runtime is missing, and `hub run` refuses --runtime for the rest.
RUNTIME_ACTIONS = ("install", "install-platform")
# The action that asks whether to install Openplanet, for titles that offer it
# (openplanetChoice).
OPENPLANET_ACTIONS = ("install",)
# What the hub calls a title's own launcher when the registry names none
# (launcher_label): its button reads "Open Launcher".
DEFAULT_LAUNCHER_LABEL = "Launcher"


def _actions(
    title: registry.Title,
    items: dict[str, state.Probe],
    session_active: bool = False,
    removable: bool = False,
) -> list[dict]:
    actions = _base_actions(title, items)
    diagnostics = {
        "id": "diagnostics",
        "label": "Create Diagnostics Report",
        "primary": False,
        "kind": "maintenance",
    }
    if items["prefix"].ready:
        actions.append({"id": "doctor", "label": "Run Checks", "primary": False, "kind": "verify"})
        actions.append(diagnostics)
        if session_active:
            actions.append(
                {"id": "stop", "label": "Stop Game", "primary": False, "kind": "maintenance"}
            )
    else:
        # A failed first install has no prefix yet, but its diagnostics
        # report is exactly what Report a Problem needs then.
        actions.append(diagnostics)
    # Offered whenever the title left anything behind: a prefix, its apps or
    # launcher, or only its saves after an uninstall that kept them.
    if removable or items["prefix"].ready:
        actions.append(
            {"id": "uninstall", "label": "Uninstall\u2026", "primary": False, "kind": "destructive"}
        )
    # Whether the hub asks where the runtime comes from before running it, and
    # whether to install Openplanet.
    offers_openplanet = "openplanet" in title.components
    for item in actions:
        item["runtimeChoice"] = item["id"] in RUNTIME_ACTIONS and not items["runtime"].ready
        item["openplanetChoice"] = offers_openplanet and item["id"] in OPENPLANET_ACTIONS
    return actions


_APPS_REPAIR = "Repair Game App"


def _apps_broken(items: dict[str, state.Probe]) -> bool:
    """Whether the title's installed Game app must be installed again: its launcher
    is incomplete or uses an earlier release's runtime."""
    return items["gameApp"].repair


def _base_actions(title: registry.Title, items: dict[str, state.Probe]) -> list[dict]:
    def action(action_id: str, label: str, *, kind: str, primary: bool = False) -> dict:
        return {"id": action_id, "label": label, "primary": primary, "kind": kind}

    prefix = items["prefix"].ready
    game = items["game"].ready
    if title.installer == registry.CONNECT_INSTALLER:
        # Ubisoft Connect downloads and updates the game, so there is no update,
        # import or separate app action: Install or Repair also repairs the app.
        core = all(items[name].ready for name in ("runtime", "prefix", "connect", "gameApp"))
        actions = [
            action(
                "install",
                "Install or Repair" if prefix else "Install",
                primary=not core,
                kind="install",
            )
        ]
        # Present only while the player has Openplanet on and the game is there.
        if "openplanet" in items:
            actions.append(action("openplanet", "Reinstall Openplanet", kind="maintenance"))
        actions.append(action("check-download", "Check Download Server", kind="verify"))
        return actions
    if title.downloads:
        label = {
            "online": "Install or Repair",
            "online-retail": "Download and Install",
            "online-trial": "Install Trial",
        }[title.installer]
        actions = [action("install", label, primary=True, kind="install")]
        if prefix and title.installer == "online":
            actions.append(action("update", "Check for Updates", kind="verify"))
        # Install or Repair also reinstalls apps that must be installed again
        # (state.Probe.repair), so online titles need no separate action.
        return actions
    if title.installer in ("steam-copy",) + registry.IMPORT_INSTALLERS:
        actions = []
        platform_ready = all(
            items[name].ready for name in ("runtime", "prefix", "directx", "renderer")
        )
        if not platform_ready:
            actions.append(
                action("install-platform", "Install Shared Platform", primary=True, kind="install")
            )
        if game:
            if not items["gameApp"].ready:
                actions.append(
                    action(
                        "install-apps",
                        _APPS_REPAIR if _apps_broken(items) else "Install Game App",
                        primary=not actions,
                        kind="apps",
                    )
                )
            return actions
        if platform_ready and "source-download" in title.components:
            # Downloads the pinned disc image or game archive and everything
            # after it; no picker.
            actions.append(
                action(
                    "install-download", "Download and Install", primary=not actions, kind="install"
                )
            )
        elif platform_ready:
            label = {
                "steam-copy": "Copy from an Existing Steam Install",
                "disk-image": "Run a Retail Installer",
                registry.ARCHIVE_INSTALLER: "Install from a Zip Archive",
            }[title.installer]
            actions.append(action("import", label, primary=not actions, kind="import"))
        return actions
    raise registry.RegistryError(f"Unhandled installer kind: {title.installer}")


def log_dir() -> pathlib.Path:
    return hub_paths.log_dir()


def _locations(paths: hub_paths.TitlePaths) -> dict:
    return {
        "root": str(paths.root),
        "prefix": str(paths.prefix),
        "gameDir": str(paths.game_dir),
        "userdata": str(paths.userdata),
        "logs": str(log_dir()),
    }


LAUNCH_FIELDS = (
    ("WINDOW_SIZE", "windowSize"),
    ("AUDIO", "audio"),
    ("X87", "x87"),
    ("RENDERER", "renderer"),
    ("RESOLUTION", "resolution"),
    ("FRAME_RATE", "frameRate"),
)
# A launcher whose own code has this file applies the display presets; an older
# one ignores them until the apps are updated.
PRESETS_MODULE = pathlib.Path("src/python/trackmania_mac/install/display_config.py")
REINSTALL = "Reinstall the Game app from the hub to change them here."


def launch_options(launcher: pathlib.Path) -> dict | None:
    """The game defaults an installed launcher records, or None without one.

    A value that is missing reads as its default (common.sh). The hub may
    change them (`set-defaults`) only when every line is in the form install_app
    writes; an invalid recorded value is shown as its default and replaced by
    the next change.
    """
    config = launcher / launcher_config.CONFIG
    if not os.path.lexists(config):
        return None
    options: dict = {field: launcher_config.LAUNCH_DEFAULTS[key] for key, field in LAUNCH_FIELDS}
    options.update(editable=False, reason=None)
    if launcher.is_symlink() or not uninstall.has_marker(launcher, "LAUNCHER"):
        options["reason"] = "These apps were not installed by this hub. " + REINSTALL
        return options
    try:
        settings = launcher_config.read(config)
    except (OSError, ValueError):
        options["reason"] = "The game's launch settings are not in the expected form. " + REINSTALL
        return options
    invalid = []
    for key, field in LAUNCH_FIELDS:
        value = settings.get(key)
        if value is None:
            continue
        if launcher_config.valid_launch_option(key, value):
            options[field] = value
        else:
            invalid.append(field)
    options["editable"] = True
    if invalid:
        options["reason"] = (
            "A recorded setting is not valid ({}); the game will not start until "
            "it is changed here.".format(", ".join(invalid))
        )
    return options


NO_LAUNCHER = "The launcher support files are missing. " + REINSTALL


def display_presets(title: registry.Title, paths: hub_paths.TitlePaths) -> dict:
    """Whether the Resolution preset can change this title's settings file, and
    whether its installed launcher applies the display presets at all.

    Only the file's header is read: a file the game wrote in a form the hub
    cannot change (the Forever engine's compressed body, say) is unsupported.
    """
    found = display_config.target(title, str(paths.game_dir), str(paths.userdata))
    try:
        supported = found is not None and display_config.editable(found)
    except (OSError, ValueError):
        supported = False
    ready = paths.launcher.is_dir() and (paths.launcher / PRESETS_MODULE).is_file()
    return {"resolutionSupported": supported, "presetsReady": ready}


def app_names(
    paths: hub_paths.TitlePaths,
    items: dict[str, state.Probe],
    options: dict | None,
) -> dict | None:
    """The installed Game app's name, or None unless it is installed.

    They may change (`rename-apps`) under the same condition as the game
    defaults: a launcher this hub installed whose settings are in the expected
    form. A running game is for the client to check.
    """
    if not items["gameApp"].ready:
        return None
    reason: str | None
    if options is None:
        editable, reason = False, NO_LAUNCHER
    else:
        editable = bool(options["editable"])
        reason = None if editable else options["reason"]
    if paths.app_name_problem is not None:
        reason = f"The recorded app name is not valid ({paths.app_name_problem}). Reset it here."
    return {
        "name": paths.app_base,
        "default": paths.app_base_default,
        # An app-name file that is not valid counts too, so Reset can remove it.
        "custom": paths.app_name_custom or paths.app_name_problem is not None,
        "game": paths.app.name,
        "editable": editable,
        "reason": reason,
    }


def launcher(title: registry.Title, items: dict[str, state.Probe]) -> dict | None:
    """The hub's button that opens the title's own launcher (`hub run TITLE
    launcher`), or None while it cannot: the installed launcher the Game app
    uses must be complete and of this release, which is when the Game app is ready."""
    if not items["gameApp"].ready:
        return None
    return {"label": f"Open {title.launcher_label or DEFAULT_LAUNCHER_LABEL}"}


def _link(title: registry.Title) -> dict | None:
    """The title's related page, or None; the registry sets both fields or neither."""
    if not title.link_url or not title.link_label:
        return None
    return {"label": title.link_label, "url": title.link_url}


def _track_pack(title: registry.Title) -> dict | None:
    """What the hub's import prompt shows about the title's track pack, or None."""
    if title.track_pack is None:
        return None
    return {"label": title.track_pack.label, "size": title.track_pack.size}


def _install_notice(title: registry.Title) -> dict | None:
    """What the hub shows once before the title's first install, or None."""
    if not title.install_notice:
        return None
    return {"text": title.install_notice, "url": title.install_notice_url}


def _openplanet(title: registry.Title, paths: hub_paths.TitlePaths) -> dict | None:
    """The player's Openplanet choice, or None when the title does not offer it."""
    if "openplanet" not in title.components:
        return None
    return {"enabled": connect.openplanet_enabled(paths.root)}


def _includes(title: registry.Title) -> list[str]:
    """Short names of what an install adds to the base game, shown as badges by the hub."""
    components = title.components
    includes = []
    if "competition-patch" in components:
        pin = registry.pins()
        includes.append(f"Competition Patch {pin['tmcomp_version']}")
        includes.append(f"CoreMod {pin['coremod_version']}")
    if "updates" in components:
        includes.append(
            f"Official patch {title.game_version}" if title.game_version else "Official updates"
        )
    if title.overlay is not None and title.overlay.label:
        includes.append(title.overlay.label)
    if title.track_pack is not None:
        label = title.track_pack.label
        includes.append(label[:1].upper() + label[1:])
    if "openplanet" in components:
        includes.append("Openplanet")
    return includes


def _metadata(title: registry.Title) -> dict:
    """The registry facts of a title entry; read from the title alone, so it
    cannot fail. `includes` is not here: it reads the pins, which can."""
    return {
        "id": title.id,
        "name": title.name,
        "shortName": title.short_name,
        "status": title.status,
        "releaseDate": title.release_date,
        "engine": title.engine,
        "kind": title.installer,
        "installNotice": _install_notice(title),
        "notes": title.notes,
        "link": _link(title),
        "cdKeyHelp": title.cd_key_help_url,
        "installerNote": title.installer_note or None,
        "requiresSerial": title.requires_serial,
        "sourceSize": title.download_size,
        "trackPack": _track_pack(title),
    }


def _empty_state(error: str) -> dict:
    """The live fields of a title entry that could not be probed."""
    return {
        "includes": [],
        "locations": {},
        "sessionActive": False,
        "error": error,
        "icon": None,
        "iconSource": None,
        "state": {},
        "apps": {"game": ""},
        "launcher": None,
        "removal": None,
        "launchOptions": None,
        "appNames": None,
        "openplanet": None,
        "actions": [],
    }


def title_payload(title: registry.Title, paths: hub_paths.TitlePaths | None = None) -> dict:
    resolved = paths if paths is not None else hub_paths.compute(title)
    items = state.probe(title, resolved)
    icon, icon_source = resolved.resolve_icon()
    # Fails safe: any probe error reads as inactive, which hides Stop game.
    active = state.session_active(resolved.prefix)
    removal = uninstall.preview(title, resolved)
    # A Ubisoft Connect title has no launch defaults the hub sets, and its apps
    # are not renamed (yet): window size, audio, x87, renderer and the display
    # presets do not apply to it.
    connect_title = title.installer == registry.CONNECT_INSTALLER
    options = None if connect_title else launch_options(resolved.launcher)
    if options is not None:
        options.update(display_presets(title, resolved))
    return {
        **_metadata(title),
        "includes": _includes(title),
        "locations": _locations(resolved),
        "sessionActive": active,
        "error": None,
        "icon": str(icon) if icon else None,
        "iconSource": icon_source,
        "state": {name: probe.payload() for name, probe in items.items()},
        "apps": {"game": str(resolved.app)},
        "launcher": launcher(title, items),
        "removal": removal,
        "launchOptions": options,
        "appNames": None if connect_title else app_names(resolved, items, options),
        "openplanet": _openplanet(title, resolved),
        "actions": _actions(title, items, active, uninstall.removable(removal)),
    }


def contained_payload(title: registry.Title) -> dict:
    try:
        return title_payload(title)
    except (registry.RegistryError, OSError, project_version.VersionError) as error:
        payload = {**_metadata(title), **_empty_state(str(error))}
        if title.status not in registry.STATUSES:
            payload["status"] = "unsupported"
        return payload


def _error_placeholder(title_id: str, message: str) -> dict:
    # Swift decodes id, name, shortName, status and notes as non-optional
    # strings: a placeholder must never emit null for them.
    metadata: dict[str, object] = {
        "id": title_id,
        "name": title_id,
        "shortName": title_id,
        "status": "unsupported",
        "releaseDate": None,
        "engine": None,
        "kind": None,
        "installNotice": None,
        "notes": "",
        "link": None,
        "cdKeyHelp": None,
        "installerNote": None,
        "requiresSerial": False,
        "sourceSize": None,
        "trackPack": None,
    }
    return {**metadata, **_empty_state(message)}


def _hub_version() -> str:
    try:
        return hub_paths.runtime_version()
    except (OSError, project_version.VersionError):
        return ""


def migration() -> dict:
    """The relocate status; never raises, never changes a file."""
    try:
        return relocate.status()
    except Exception as error:  # noqa: BLE001 - one probe must not break the snapshot
        return {
            "state": "blocked",
            "reason": f"Cannot check for files of an earlier release: {error}",
            "from": [],
            "to": str(hub_paths.data_dir()),
            "partial": False,
        }


def snapshot() -> dict:
    # TRACKMANIA_MAC_TITLES_DIR (read by the registry) allows probing other title
    # directories; failures stay contained per title so one bad file never
    # buries the rest.
    error = None
    moving = migration()
    try:
        titles, schema_errors, unreadable = registry.load_registry()
    except registry.RegistryError as failure:
        return {
            "schema": SCHEMA,
            "hubVersion": _hub_version(),
            "migration": moving,
            "storage": storage.preview(),
            "controllers": controllers.payload(),
            "titles": [],
            "error": str(failure),
        }
    payloads = []
    for title in titles:
        payload = contained_payload(title)
        if moving["state"] != "none":
            payload["actions"] = []
        payloads.append(payload)
    for stem, message in sorted(schema_errors.items()):
        payloads.append(_error_placeholder(stem, message))
    notes = [f"{stem}: {message}" for stem, message in sorted(schema_errors.items())]
    notes += [f"{path.name}: not valid JSON" for path in unreadable]
    if notes:
        error = "; ".join(notes)
    payload = {
        "schema": SCHEMA,
        "hubVersion": _hub_version(),
        "migration": moving,
        "storage": storage.preview(),
        "controllers": controllers.payload(),
        "titles": payloads,
    }
    if error is not None:
        payload["error"] = error
    return payload
