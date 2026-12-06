"""Hub action dispatch.

Actions run through the managed shell flows with a scrubbed environment so one
title's overrides cannot leak into another's installation. Only genuinely
shared preferences (TRACKMANIA_MAC_APPS_DIR, TRACKMANIA_MAC_SUPPORT and TRACKMANIA_MAC_CACHE) survive, and
so does TRACKMANIA_MAC_TITLES_DIR: the registry directory applies to every consumer.
TRACKMANIA_MAC_RUNTIME_SOURCE is the exception: only the explicit --runtime flag sets it.
TRACKMANIA_MAC_RUNTIME_ARCHIVE and TRACKMANIA_MAC_RUNTIME_SHA256 are never inherited either.
Only uninstall accepts --include-saves, which also removes the title's saves.
Only set-defaults accepts --window-size, --audio, --x87, --resolution and
--frame-rate; it records them in the title's installed launcher (trackmania-mac
defaults), which checks them. --resolution and --frame-rate need a launcher
that applies them (launchOptions.presetsReady), and --resolution other than
game needs a title whose settings file the hub can change (resolutionSupported).
Only rename-apps accepts --app-name NAME or --reset-app-name, exactly one of
them; it renames the title's installed apps (trackmania-mac rename-apps).
Only import accepts --track-pack on|off, and only for a title with a track pack;
it sets TRACKMANIA_MAC_TRACK_PACK, which is otherwise never inherited (off).
install-download, offered instead of import for a disk-image or archive title
that pins a copy of its disc image or game archive (source-download), takes no
flags: it runs `trackmania-mac import --download` with the track pack on, since
it installs everything.
Only install accepts --openplanet on|off, and only for a title that offers
Openplanet; it sets TRACKMANIA_MAC_OPENPLANET, which is otherwise never inherited
(omitted, install keeps the recorded choice; on for a first install).
For a Ubisoft Connect title, `openplanet` runs `trackmania-mac openplanet`
(install Openplanet's latest build now) and `check-download` runs
`trackmania-mac check-download`; neither takes flags. Such a title has no
launch defaults or app names here, so set-defaults and rename-apps refuse it.
`launcher` opens the title's own launcher (its graphics settings program, or
Ubisoft Connect) once the snapshot offers it (`launcher`), and takes no flags:
it starts the installed launcher's `trackmania-mac configure` through
trackmania_mac.app.launch, as the Game app starts Play, in a new session of
its own, and returns once it has started. It takes no lock itself; configure
takes the title's operation lock, and its session supervisor closes it before
Wine starts. A launcher that is already open is left as it is.
No action runs while files of an earlier release wait to move; `migrate` moves
them (trackmania-mac migrate), and it and `clean` (trackmania-mac clean) are the
only commands that are not per title.
"""

from __future__ import annotations

import fcntl
import os
import pathlib
import subprocess
import sys
import typing

from trackmania_mac.app import names as app_names
from trackmania_mac.guard import relocate

from . import paths as hub_paths
from . import registry
from . import snapshot as hub_snapshot


RUNTIME_SOURCES = ("download", "build")
# set-defaults flags, as `trackmania-mac defaults` takes them.
LAUNCH_FLAGS = ("--window-size", "--audio", "--x87", "--resolution", "--frame-rate")
# The display presets, which only a launcher of this release applies.
PRESET_FLAGS = ("--resolution", "--frame-rate")
LAUNCH_FLAG_NAMES = "--window-size, --audio, --x87, --resolution or --frame-rate"
CLEAN_KINDS = ("downloads", "runtimes", "logs")
# Runtime inputs the hub never takes from its own environment.
RUNTIME_ENV = (
    "TRACKMANIA_MAC_RUNTIME_SOURCE",
    "TRACKMANIA_MAC_RUNTIME_ARCHIVE",
    "TRACKMANIA_MAC_RUNTIME_SHA256",
    "TRACKMANIA_MAC_TRACK_PACK",
    "TRACKMANIA_MAC_OPENPLANET",
)
TRACK_PACK_CHOICES = ("on", "off")
OPENPLANET_CHOICES = ("on", "off")
# What the shell sets for its own children only: the launcher must take its own
# locks (common.sh, operation_guard) and load its own title facts.
INTERNAL_ENV = (
    "TRACKMANIA_MAC_OPERATION_FD",
    "TRACKMANIA_MAC_APP_OPERATION_FD",
    "TRACKMANIA_MAC_MIGRATION_CHECKED",
    "TRACKMANIA_MAC_RELOCATION_MAP",
)


def _scrubbed_env(
    title_id: str,
    runtime: str | None = None,
    track_pack: str | None = None,
    openplanet: str | None = None,
) -> dict[str, str]:
    # The same allowlist paths.compute ignores, so hub state and actions agree.
    env = _shared_env()
    env["TRACKMANIA_MAC_TITLE"] = title_id
    if runtime is not None:
        env["TRACKMANIA_MAC_RUNTIME_SOURCE"] = runtime
    if track_pack is not None:
        env["TRACKMANIA_MAC_TRACK_PACK"] = track_pack
    if openplanet is not None:
        env["TRACKMANIA_MAC_OPENPLANET"] = openplanet
    return env


def die(message: str) -> typing.NoReturn:
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(1)


def _exec(
    script: pathlib.Path,
    argv: list[str],
    title_id: str,
    runtime: str | None = None,
    track_pack: str | None = None,
    openplanet: str | None = None,
) -> typing.NoReturn:
    command = ["/bin/bash", str(script), *argv]
    os.execve("/bin/bash", command, _scrubbed_env(title_id, runtime, track_pack, openplanet))


def _shared_env() -> dict[str, str]:
    """The environment of a command that is not per title."""
    return {
        key: value
        for key, value in os.environ.items()
        if key not in hub_paths.TITLE_ENV
        and key not in RUNTIME_ENV
        and key != "TRACKMANIA_MAC_TITLE"
    }


def migrate() -> typing.NoReturn:
    """Move every title's files out of the folders of earlier releases."""
    os.execve("/bin/bash", ["/bin/bash", str(_cli()), "migrate"], _shared_env())


def _require_moved() -> None:
    moving = relocate.status()
    if moving["state"] != "none":
        die(
            "Your files are still in the folders of an earlier release"
            + (f": {moving['reason']}" if moving["reason"] else "; the hub moves them first.")
        )


def clean(kind: str) -> typing.NoReturn:
    """Remove cached downloads, unused runtimes or logs (trackmania-mac clean)."""
    if kind not in CLEAN_KINDS:
        die(f"Unknown cleanup '{kind}': use downloads, runtimes or logs.")
    _require_moved()
    os.execve("/bin/bash", ["/bin/bash", str(_cli()), "clean", kind], _shared_env())


def _project_script(*parts: str) -> pathlib.Path:
    return registry.project_dir().joinpath(*parts)


def _cli() -> pathlib.Path:
    """The trackmania-mac command of this checkout or bundle."""
    return _project_script("src", "shell", "cli", hub_paths.CLI_NAME)


def _install_script() -> pathlib.Path:
    return _project_script("src", "shell", "cli", "install.sh")


def available_action_ids(title: registry.Title) -> set:
    # Only the target title's payload: an unrelated broken entry must not block it.
    payload = hub_snapshot.contained_payload(title)
    if payload.get("error"):
        die(f"Title {title.id} has a problem: {payload['error']}")
    return {action["id"] for action in payload["actions"]}


def run(
    title_id: str,
    action_id: str,
    source: str | None,
    runtime: str | None = None,
    include_saves: bool = False,
    launch_options: dict[str, str] | None = None,
    app_name: str | None = None,
    reset_app_name: bool = False,
    track_pack: str | None = None,
    openplanet: str | None = None,
) -> typing.NoReturn:
    title = registry.get(title_id)  # Registry-level validation with a precise message.
    options = {flag: value for flag, value in (launch_options or {}).items() if value is not None}
    if set(options) - set(LAUNCH_FLAGS):
        die(f"Unknown launch option: {sorted(set(options) - set(LAUNCH_FLAGS))[0]}")
    if action_id == "import":
        if not source:
            die(
                "Import requires --source ABSOLUTE_PATH (a folder for Steam copies, "
                "a disc image, disc folder or setup program for retail imports, "
                "the game archive for archive titles)"
            )
        if not source.startswith("/"):
            die(f"Import source must be an absolute path: {source}")
        if not os.path.exists(source):
            die(f"Import source does not exist: {source}")
    elif source is not None:
        die(f"Action {action_id} does not accept --source.")
    if runtime is not None:
        if action_id not in hub_snapshot.RUNTIME_ACTIONS:
            die(f"Action {action_id} does not accept --runtime.")
        if runtime not in RUNTIME_SOURCES:
            die(f"Invalid --runtime '{runtime}': expected download or build.")
    if track_pack is not None:
        if action_id != "import":
            die(f"Action {action_id} does not accept --track-pack.")
        if title.track_pack is None:
            die(f"{title.name} has no track pack.")
        if track_pack not in TRACK_PACK_CHOICES:
            die(f"Invalid --track-pack '{track_pack}': expected on or off.")
    if openplanet is not None:
        if action_id != "install":
            die(f"Action {action_id} does not accept --openplanet.")
        if "openplanet" not in title.components:
            die(f"{title.name} does not offer Openplanet.")
        if openplanet not in OPENPLANET_CHOICES:
            die(f"Invalid --openplanet '{openplanet}': expected on or off.")
    if include_saves and action_id != "uninstall":
        die(f"Action {action_id} does not accept --include-saves.")
    if options and action_id != "set-defaults":
        die(f"Action {action_id} does not accept {LAUNCH_FLAG_NAMES}.")
    if (app_name is not None or reset_app_name) and action_id != "rename-apps":
        die(f"Action {action_id} does not accept --app-name or --reset-app-name.")
    if action_id == "rename-apps":
        if (app_name is not None) == reset_app_name:
            die("Give exactly one of --app-name and --reset-app-name.")
        if app_name is not None:
            try:
                app_names.validate(app_name)
            except ValueError as error:
                die(str(error))
    connect_title = title.installer == registry.CONNECT_INSTALLER
    if connect_title and action_id == "set-defaults":
        die(f"{title.name} has no launch defaults here; change them in the game.")
    if connect_title and action_id == "rename-apps":
        die(f"Renaming the {title.name} app is not supported yet.")
    _require_moved()
    if action_id == "set-defaults":
        _set_defaults(title, options)
    if action_id == "rename-apps":
        _rename_apps(title, app_name)
    if action_id == "launcher":
        _open_launcher(title)
    availability = available_action_ids(title)
    if action_id not in availability:
        die(
            f"Action {action_id} is not currently available for title {title_id}. "
            "Refresh the hub and finish prerequisite steps."
        )

    cli = _cli()
    if action_id == "install":
        _exec(_install_script(), [], title_id, runtime, openplanet=openplanet)
    if action_id == "install-platform":
        _exec(_install_script(), ["setup"], title_id, runtime)
    if action_id == "update":
        _exec(cli, ["update"], title_id)
    if action_id == "install-apps":
        _exec(cli, ["app"], title_id)
    if action_id == "import":
        _exec(cli, ["import", source], title_id, track_pack=track_pack)  # type: ignore[list-item]  # validated non-empty above
    if action_id == "install-download":
        _exec(cli, ["import", "--download"], title_id, track_pack="on")
    if action_id == "doctor":
        _exec(cli, ["doctor"], title_id)
    if action_id == "openplanet":
        _exec(cli, ["openplanet"], title_id)
    if action_id == "check-download":
        _exec(cli, ["check-download"], title_id)
    if action_id == "diagnostics":
        _exec(cli, ["diagnostics"], title_id)
    if action_id == "stop":
        _exec(cli, ["stop"], title_id)
    if action_id == "uninstall":
        saves = ["--include-saves"] if include_saves else []
        _exec(cli, ["uninstall", "--yes", *saves], title_id)
    die(f"Unsupported hub action: {action_id}")


def _set_defaults(title: registry.Title, options: dict[str, str]) -> typing.NoReturn:
    if not options:
        die("Choose at least one of --window-size, --audio, --x87, --resolution and --frame-rate.")
    payload = hub_snapshot.contained_payload(title)
    if payload.get("error"):
        die(f"Title {title.id} has a problem: {payload['error']}")
    current = payload.get("launchOptions")
    if current is None:
        die(f"{title.name} has no installed apps yet. Install them first.")
    if not current["editable"]:
        die(current["reason"])
    if any(flag in options for flag in PRESET_FLAGS) and not current.get("presetsReady"):
        die(f"Update the {title.name} apps to use the resolution and frame rate settings.")
    if options.get("--resolution", "game") != "game" and not current.get("resolutionSupported"):
        die(f"The hub cannot change the resolution of {title.name}; use its settings app.")
    argv = ["defaults"]
    for flag in LAUNCH_FLAGS:
        if flag in options:
            argv += [flag, options[flag]]
    _exec(_cli(), argv, title.id)


def _rename_apps(title: registry.Title, name: str | None) -> typing.NoReturn:
    """Rename the title's installed apps to NAME, or back to the registry's for None."""
    payload = hub_snapshot.contained_payload(title)
    if payload.get("error"):
        die(f"Title {title.id} has a problem: {payload['error']}")
    current = payload.get("appNames")
    if current is None:
        die(f"{title.name} has no installed apps yet. Install them first.")
    if not current["editable"]:
        die(current["reason"])
    argv = ["rename-apps", "--reset" if name is None else f"--name={name}"]
    _exec(_cli(), argv, title.id)


def _launcher_open(lock: pathlib.Path) -> bool:
    """Whether a launch holds LOCK, the configure log's lock (app.launch)."""
    try:
        descriptor = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(descriptor)  # Also releases a lock this probe took.
    return False


def _launcher_env(title_id: str, launcher: pathlib.Path) -> dict[str, str]:
    """The scrubbed title environment, without any operation lock descriptor or
    Python setting of the hub: the launcher's own Python reads only its own code,
    and the launcher's recorded settings apply."""
    env = {
        key: value
        for key, value in _scrubbed_env(title_id).items()
        if key not in INTERNAL_ENV and not key.startswith(("PYTHON", "TRACKMANIA_MAC_TITLE_"))
    }
    env["PYTHONPATH"] = str(launcher / "src" / "python")
    return env


def _open_launcher(title: registry.Title) -> typing.NoReturn:
    """Start the title's own launcher from its installed launcher, detached."""
    payload = hub_snapshot.contained_payload(title)
    if payload.get("error"):
        die(f"Title {title.id} has a problem: {payload['error']}")
    offered = payload.get("launcher")
    if offered is None:
        die(f"Install the {title.name} app first, or repair it.")
    paths = hub_paths.compute(title)
    launcher = paths.launcher
    log = hub_paths.log_dir() / hub_paths.log_name(title.id, "configure")
    label = offered["label"].removeprefix("Open ")
    if _launcher_open(pathlib.Path(str(log) + ".lock")):
        print(f"{label} is already open.")
        raise SystemExit(0)
    command = [
        str(launcher / "python" / "bin" / "python3"),
        "-m",
        "trackmania_mac.app.launch",
        "--alert",
        str(launcher / "src" / "shell" / "cli" / hub_paths.CLI_NAME),
        "configure",
        str(log),
    ]
    try:
        # A session of its own: it outlives this command and the hub, and it
        # holds none of the hub's descriptors, so the hub's output pipe ends here.
        subprocess.Popen(
            command,
            cwd="/",
            env=_launcher_env(title.id, launcher),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    except OSError as error:
        die(f"Cannot start {label}: {error.strerror or error}")
    print(f"Opening {label}.")
    raise SystemExit(0)
