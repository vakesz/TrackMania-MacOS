import contextlib
import fcntl
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import zipfile
import unittest
from unittest import mock

from trackmania_mac.hub import run as hub_run
from trackmania_mac.hub import paths as hub_paths
from trackmania_mac.hub import diagnostics, registry, snapshot, state
from trackmania_mac.install import modloader, system_config
from trackmania_mac.install import version as project_version
from hang_guard import SUBPROCESS_TIMEOUT


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "src/shell/cli/trackmania-mac"
# A synthetic key in the shape the Sunrise eXtreme launcher registers; never a real one.
FAKE_SUNRISE_KEY = "TEST0-FAKE0-KEY00-00000"


def write_launcher_python(home, title_id):
    """The bundled Python a packaged hub copies into TITLE_ID's launcher."""
    python = home / "Library/TrackManiaMacOS/launchers" / title_id / state.LAUNCHER_PYTHON
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    return python


def sunrise_system_config(key):
    """A text Default.SystemConfig.Gbx whose key chunk 0x0B005012 holds KEY."""
    chunk = system_config._chunk
    tokens = ["b005000", "0", "1", "0"]
    tokens += chunk("b005012", ["", "", key, "False", "0"])
    tokens += chunk("b005020", ["False"] + chunk("b013001", ["800", "600"]) + ["facade01"])
    tokens += ["facade01", ""]
    return system_config.TEXT_2006_HEADER + "\r\n".join(tokens).encode("ascii")


FIXTURE = ROOT / "tests/fixtures/hub/snapshot.json"
FIXTURE_HOME = "/Users/me"


def normalised(value, home):
    """VALUE with the scratch HOME and the checkout replaced by fixed paths."""
    if isinstance(value, dict):
        return {key: normalised(item, home) for key, item in value.items()}
    if isinstance(value, list):
        return [normalised(item, home) for item in value]
    if isinstance(value, str):
        return value.replace(home, FIXTURE_HOME).replace(str(ROOT), "/repo")
    return value


def shape(value):
    """What the fixture test compares: key sets, list lengths and JSON types,
    with titles matched by id; values are ignored."""
    if isinstance(value, dict):
        return {key: shape(item) for key, item in value.items()}
    if isinstance(value, list):
        if value and all(isinstance(item, dict) and "id" in item for item in value):
            return {
                "[ids]": [item["id"] for item in value],
                **{item["id"]: shape(item) for item in value},
            }
        return [shape(item) for item in value]
    return "null" if value is None else type(value).__name__


class HubBackendTests(unittest.TestCase):
    def setUp(self):
        # An empty HOME unless a test sets its own: the real one may hold
        # files of an earlier release, and then every action would wait for them.
        # Its Applications folder too: apps in the real /Applications would offer Uninstall.
        temporary = tempfile.TemporaryDirectory(
            dir="/private/tmp", prefix="trackmania-mac-hub-home-"
        )
        self.addCleanup(temporary.cleanup)
        patcher = mock.patch.dict(
            os.environ,
            HOME=temporary.name,
            TRACKMANIA_MAC_APPS_DIR=str(Path(temporary.name) / "Applications"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_actions_wait_while_files_of_an_earlier_release_are_left(self):
        legacy = Path(os.environ["HOME"]) / "Library/Logs/TMNF"
        legacy.mkdir(parents=True)
        payload = snapshot.snapshot()
        self.assertEqual(payload["migration"]["state"], "pending")
        self.assertEqual(payload["migration"]["from"], [str(legacy)])
        self.assertTrue(all(title["actions"] == [] for title in payload["titles"]))
        with mock.patch.object(hub_run.os, "execve") as execve, self.assertRaises(SystemExit):
            hub_run.run("tmnf", "doctor", None)
        execve.assert_not_called()

    def test_migrate_runs_the_cli_migration_without_title_overrides(self):
        environment = {
            "TRACKMANIA_MAC_ROOT": "/x",
            "TRACKMANIA_MAC_TITLE": "tmu",
            "TRACKMANIA_MAC_SUPPORT": "/support",
        }
        with (
            mock.patch.dict(os.environ, environment),
            mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
            self.assertRaises(KeyboardInterrupt),
        ):
            hub_run.migrate()
        command, env = execve.call_args.args[1], execve.call_args.args[2]
        self.assertTrue(command[1].endswith("src/shell/cli/trackmania-mac"))
        self.assertEqual(command[2:], ["migrate"])
        self.assertNotIn("TRACKMANIA_MAC_ROOT", env)
        self.assertNotIn("TRACKMANIA_MAC_TITLE", env)
        self.assertEqual(env["TRACKMANIA_MAC_SUPPORT"], "/support")

    def run_hub(self, *arguments, home, titles_dir=None):
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "TRACKMANIA_MAC_APPS_DIR": str(Path(home) / "Applications"),
        }
        if titles_dir is not None:
            env["TRACKMANIA_MAC_TITLES_DIR"] = str(titles_dir)
        return subprocess.run(
            ["/bin/bash", str(CLI), "hub", *arguments],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )

    def hub_snapshot(self, home, titles_dir=None):
        """`hub snapshot` in this process, as run_hub returns it (no CLI spawn).

        The environment is rebuilt, not filtered, as the CLI does; nothing leaks out
        because mock.patch.dict restores it. The registry and state modules keep no
        caches between calls.
        """
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "TRACKMANIA_MAC_APPS_DIR": str(Path(home) / "Applications"),
        }
        if titles_dir is not None:
            env["TRACKMANIA_MAC_TITLES_DIR"] = str(titles_dir)
        # The controller list runs and parses `ioreg` (1.5 s); one test covers it.
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(snapshot.controllers, "payload", return_value={"devices": []}),
        ):
            document = snapshot.snapshot()
        return subprocess.CompletedProcess(
            ["hub", "snapshot"], 0, json.dumps(document, sort_keys=True), ""
        )

    def test_snapshot_uses_each_titles_own_paths_without_running_wine(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            canyon_game = (
                home
                / "Library/TrackManiaMacOS/games/tm-canyon/prefix/drive_c/Program Files (x86)/ManiaPlanet"
                "/ManiaPlanet.exe"
            )
            canyon_game.parent.mkdir(parents=True)
            canyon_game.touch()

            result = self.run_hub("snapshot", home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            snapshot = json.loads(result.stdout)
            self.assertEqual(snapshot["schema"], 3)
            titles = {title["id"]: title for title in snapshot["titles"]}
            # The shipped JSON files, not the registry the snapshot itself reads.
            self.assertEqual(
                set(titles), {path.stem for path in (ROOT / "config/titles").glob("*.json")}
            )
            # Oldest release first; the hub keeps this order within its sections.
            self.assertEqual(
                [(title["releaseDate"], title["id"]) for title in snapshot["titles"]],
                sorted((title["releaseDate"], title["id"]) for title in snapshot["titles"]),
            )
            self.assertEqual(snapshot["titles"][0]["id"], "tm-original")
            canyon = titles["tm-canyon"]
            self.assertEqual(canyon["state"]["game"]["ready"], True)
            self.assertEqual(canyon["kind"], "online-trial")
            self.assertEqual(canyon["status"], "unsupported")
            self.assertEqual(canyon["releaseDate"], "2011-09-14")
            self.assertEqual(titles["tmu"]["status"], "supported")
            self.assertEqual(titles["tmnf"]["status"], "supported")
            self.assertEqual(Path(canyon["apps"]["game"]).name, "TrackMania 2 Canyon.app")
            # TMU's retail installer keeps the serial-key note surfaced.
            self.assertEqual(titles["tmu"]["requiresSerial"], True)
            # ESWC's download size counts its update and overlay too.
            eswc = titles["tmn-eswc"]
            self.assertEqual(eswc["status"], "supported")
            self.assertEqual(eswc["kind"], "online")
            self.assertEqual(eswc["sourceSize"], 278695200 + 19194902 + 67468269)
            self.assertEqual(titles["tmnf"]["sourceSize"], None)
            # A retail title downloads its pinned disc image, updates and overlay; without any, nothing.
            self.assertEqual(
                titles["tm-sunrise-extreme"]["sourceSize"],
                713338880 + 417826835 + 21567628 + 135814066,
            )
            self.assertEqual(titles["tm-sunrise-extreme"]["kind"], "disk-image")
            self.assertEqual(titles["tm-sunrise-extreme"]["status"], "supported")
            # The hub downloads the game archive; the track pack is counted apart.
            original = titles["tm-original"]
            self.assertEqual(original["kind"], "archive")
            self.assertEqual(original["status"], "supported")
            self.assertEqual(original["sourceSize"], 428723317)
            self.assertIsNone(original["installerNote"])
            self.assertEqual(
                original["link"],
                {
                    "url": "https://www.myabandonware.com/game/trackmania-gcf",
                    "label": "TrackMania Original on My Abandonware",
                },
            )
            self.assertEqual(
                [(action["id"], action["label"]) for action in eswc["actions"]],
                [("install", "Install or Repair"), ("diagnostics", "Create Diagnostics Report")],
            )

    def test_retail_game_is_not_ready_until_its_updates_are_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            drive_c = home / "Library/TrackManiaMacOS/games/tm-sunrise-extreme/prefix/drive_c"
            game = drive_c / "Program Files (x86)/TrackMania Sunrise/TmSunrise.exe"
            game.parent.mkdir(parents=True)
            game.touch()
            title = registry.get("tm-sunrise-extreme")
            done = drive_c / state.UPDATES_DONE

            def game_state():
                result = self.hub_snapshot(home=home)
                self.assertEqual(result.returncode, 0, result.stderr)
                titles = {entry["id"]: entry for entry in json.loads(result.stdout)["titles"]}
                return titles["tm-sunrise-extreme"]["state"]["game"]

            pending = game_state()
            self.assertFalse(pending["ready"])
            self.assertIn("official updates are not finished", pending["note"])
            done.write_text(title.updates[0].sha256 + "\n")
            self.assertFalse(game_state()["ready"])
            done.write_text("".join(update.sha256 + "\n" for update in title.updates))
            # The overlay and NX_COMPAT steps end with the pinned executable.
            unfinished = game_state()
            self.assertFalse(unfinished["ready"])
            self.assertIn("remaining install steps are not finished", unfinished["note"])
            with mock.patch.dict(os.environ, HOME=str(home)):
                paths = hub_paths.compute(title)
                prefix = paths.prefix
                pinned = title._replace(game_exe_sha256=hashlib.sha256(b"").hexdigest())
                self.assertTrue(state._game_ready(pinned, paths, prefix).ready)
                # A retail title without an overlay or the flag needs no pin.
                plain = title._replace(overlay=None, nx_compat=())
                self.assertTrue(state._game_ready(plain, paths, prefix).ready)

            # Importing again finishes the steps, so the hub offers it.
            result = self.hub_snapshot(home=home)
            titles = {entry["id"]: entry for entry in json.loads(result.stdout)["titles"]}
            actions = [action["id"] for action in titles["tm-sunrise-extreme"]["actions"]]
            self.assertNotIn("install-apps", actions)

    def test_updates_done_log_name_matches_the_shell(self):
        game_sh = (ROOT / "src/shell/lib/install/game.sh").read_text()
        self.assertIn(f'/drive_c/{state.UPDATES_DONE}"', game_sh)
        title = registry.get("tm-sunrise-extreme")
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            self.assertTrue(state.updates_pending(title, prefix))
            (prefix / "drive_c").mkdir()
            (prefix / "drive_c" / state.UPDATES_DONE).write_bytes(b"\xff\xfe")
            self.assertTrue(state.updates_pending(title, prefix))
            self.assertFalse(state.updates_pending(registry.get("tm-original"), prefix))

    def test_cd_key_gate_reads_install_key_for_united_forever_only(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            games = home / "Library/TrackManiaMacOS/games"
            program_files = "prefix/drive_c/Program Files (x86)"
            tmu = games / "tmu" / program_files / "TmUnitedForever"
            tmnf = games / "tmnf" / program_files / "TmNationsForever"
            for folder in (tmu, tmnf):
                folder.mkdir(parents=True)
                (folder / "TmForever.exe").touch()
            ini = tmu / "Nadeo.ini"

            def titles():
                result = self.hub_snapshot(home=home)
                self.assertEqual(result.returncode, 0, result.stderr)
                return {t["id"]: t for t in json.loads(result.stdout)["titles"]}

            # Not installed yet: no CD key item, so the hub shows no notice.
            (tmu / "TmForever.exe").unlink()
            self.assertNotIn("cdKey", titles()["tmu"]["state"])
            (tmu / "TmForever.exe").touch()

            found = titles()
            self.assertEqual(found["tmu"]["state"]["cdKey"]["ready"], False)
            self.assertIn("Nadeo.ini", found["tmu"]["state"]["cdKey"]["note"])
            for other in ("tmnf", "tm-original", "tm-canyon", "tm-turbo"):
                self.assertNotIn("cdKey", found[other]["state"])

            header = (
                ";;;;;;;;;;;\n; WARNING ;\n;;;;;;;;;;;\n"
                "; In order to avoid any misfunctioning do no edit this file !\n \n"
                "[TmForever]\nVersion=2.11.25\nUserSubDir=TrackMania\n"
                "Key=Ask\nDistro=TAHOR\nLanguage=en\n"
            )
            for line in ("", "InstallKey=\n", "InstallKey=%CDKEY%\n", "InstallKey=Ask\n"):
                ini.write_text(header + line)
                cd_key = titles()["tmu"]["state"]["cdKey"]
                self.assertEqual(cd_key, {"ready": False, "note": "CD key required"}, line)

            # A key in another section does not count.
            ini.write_text(header + "[Other]\nInstallKey=PLACEHOLDER-KEY\n")
            self.assertFalse(titles()["tmu"]["state"]["cdKey"]["ready"])

            # A header with a trailing comment still opens the section.
            ini.write_text(header.replace("[TmForever]", "[TmForever] ; game") + "InstallKey=K-1\n")
            self.assertTrue(titles()["tmu"]["state"]["cdKey"]["ready"])

            placeholder = "TEST-PLACEHOLDER-0000"
            ini.write_text(header + f"InstallKey={placeholder}\r\n")
            result = self.hub_snapshot(home=home)
            cd_key = {t["id"]: t for t in json.loads(result.stdout)["titles"]}["tmu"]["state"][
                "cdKey"
            ]
            self.assertEqual(cd_key, {"ready": True, "note": "CD key present"})
            # The snapshot reports only whether a key exists, never the key.
            self.assertNotIn(placeholder, result.stdout)

    def test_cd_key_gate_reads_the_key_registered_in_the_sunrise_settings_file(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            game = home / "Library/TrackManiaMacOS/games/tm-sunrise-extreme/prefix/drive_c"
            game = game / "Program Files (x86)/TrackMania Sunrise"
            game.mkdir(parents=True)
            settings = game / "Default.SystemConfig.Gbx"

            def snapshot_text():
                result = self.hub_snapshot(home=home)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            def cd_key():
                titles = {t["id"]: t for t in json.loads(snapshot_text())["titles"]}
                return titles["tm-sunrise-extreme"]["state"].get("cdKey")

            # Not installed yet: no CD key item.
            self.assertIsNone(cd_key())
            (game / "TmSunrise.exe").touch()
            # The launcher writes the file on its first run.
            self.assertEqual(cd_key(), {"ready": False, "note": "CD key required"})
            settings.write_bytes(sunrise_system_config(""))
            self.assertEqual(cd_key(), {"ready": False, "note": "CD key required"})
            settings.write_bytes(sunrise_system_config(FAKE_SUNRISE_KEY))
            self.assertEqual(cd_key(), {"ready": True, "note": "CD key present"})
            # The snapshot reports only whether a key exists, never the key.
            self.assertNotIn(FAKE_SUNRISE_KEY, snapshot_text())
            # A Nadeo.ini key does not count for this title, nor a symlinked file.
            settings.unlink()
            (game / "Nadeo.ini").write_text("[TmForever]\nInstallKey=K-1\n")
            self.assertEqual(cd_key(), {"ready": False, "note": "CD key required"})
            real = game / "real.Gbx"
            real.write_bytes(sunrise_system_config(FAKE_SUNRISE_KEY))
            settings.symlink_to(real)
            self.assertEqual(cd_key(), {"ready": False, "note": "CD key required"})

    def test_cd_key_gate_reads_the_key_registered_in_the_original_settings_file(self):
        # TrackMania Original's launcher registers the key the way Sunrise's does.
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            game = home / "Library/TrackManiaMacOS/games/tm-original/prefix/drive_c"
            game = game / "Program Files (x86)/TrackMania Original"
            game.mkdir(parents=True)

            def snapshot_text():
                result = self.hub_snapshot(home=home)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            def cd_key():
                titles = {t["id"]: t for t in json.loads(snapshot_text())["titles"]}
                return titles["tm-original"]["state"].get("cdKey")

            self.assertIsNone(cd_key())
            (game / "TMORIGINAL.EXE").touch()
            self.assertEqual(cd_key(), {"ready": False, "note": "CD key required"})
            settings = game / "Default.SystemConfig.Gbx"
            settings.write_bytes(sunrise_system_config(""))
            self.assertEqual(cd_key(), {"ready": False, "note": "CD key required"})
            settings.write_bytes(sunrise_system_config(FAKE_SUNRISE_KEY))
            self.assertEqual(cd_key(), {"ready": True, "note": "CD key present"})
            self.assertNotIn(FAKE_SUNRISE_KEY, snapshot_text())

    def test_cd_key_gate_accepts_a_key_registered_in_the_game_launcher(self):
        # The retail launcher's Register key stores the key in the player's
        # Config/pkey.dat and leaves Nadeo.ini at Key=Ask with no InstallKey.
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            game = home / "Library/TrackManiaMacOS/games/tmu/prefix/drive_c/Program Files (x86)"
            game = game / "TmUnitedForever"
            game.mkdir(parents=True)
            (game / "TmForever.exe").touch()
            (game / "Nadeo.ini").write_text("[TmForever]\nKey=Ask\n")
            config = home / "Library/TrackManiaMacOS/saves/tmu/TrackMania/Config"
            config.mkdir(parents=True)

            def cd_key():
                result = self.hub_snapshot(home=home)
                self.assertEqual(result.returncode, 0, result.stderr)
                titles = {t["id"]: t for t in json.loads(result.stdout)["titles"]}
                return titles["tmu"]["state"]["cdKey"]

            # An empty file is not a registered key.
            (config / "pkey.dat").touch()
            self.assertEqual(cd_key(), {"ready": False, "note": "CD key required"})
            (config / "pkey.dat").write_bytes(b"\x01" * 824)
            self.assertEqual(cd_key(), {"ready": True, "note": "CD key present"})
            # Only a regular file counts.
            (config / "pkey.dat").unlink()
            (config / "pkey.dat").symlink_to(game / "Nadeo.ini")
            self.assertEqual(cd_key(), {"ready": False, "note": "CD key required"})

    def test_install_key_parses_the_tmforever_section(self):
        with tempfile.TemporaryDirectory() as directory:
            ini = Path(directory) / "Nadeo.ini"
            self.assertIsNone(state.install_key(ini))
            ini.write_bytes(b"[TmForever]\r\nKey=Ask\r\n installkey = ABC-123 \r\n")
            self.assertEqual(state.install_key(ini), "ABC-123")
            # The last InstallKey in the section wins.
            ini.write_bytes(b"[TmForever]\nInstallKey=%CDKEY%\nInstallKey=ABC-456\n")
            self.assertEqual(state.install_key(ini), "ABC-456")
            ini.write_bytes(b"[TmForever]\nKey=Ask\n")
            self.assertIsNone(state.install_key(ini))

    def test_snapshot_icon_prefers_game_icon_then_bundled_artwork(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            support = home / "Library/TrackManiaMacOS"

            def titles():
                result = self.hub_snapshot(home=home)
                self.assertEqual(result.returncode, 0, result.stderr)
                return {t["id"]: t for t in json.loads(result.stdout)["titles"]}

            for title in titles().values():
                self.assertEqual(title["iconSource"], "bundled")
                self.assertEqual(Path(title["icon"]).parent, ROOT / "assets/titles")
                self.assertIn(Path(title["icon"]).suffix, (".png", ".svg"))
            (support / "icons").mkdir(parents=True)
            (support / "icons/tmu.icns").write_bytes(b"icns")
            found = titles()
            self.assertEqual(found["tmu"]["iconSource"], "game")
            self.assertEqual(found["tmu"]["icon"], str(support / "icons/tmu.icns"))
            self.assertEqual(found["tmnf"]["iconSource"], "bundled")
            # tm-original opts out of its executable's icon, so a cached one is ignored.
            (support / "icons/tm-original.icns").write_bytes(b"icns")
            original = titles()["tm-original"]
            self.assertEqual(original["iconSource"], "bundled")
            self.assertEqual(Path(original["icon"]).parent, ROOT / "assets/titles")

    def test_run_validates_only_the_target_title(self):
        with tempfile.TemporaryDirectory() as directory:
            titles = Path(directory) / "titles"
            titles.mkdir()
            for path in (ROOT / "config/titles").glob("*.json"):
                (titles / path.name).write_text(path.read_text())
            (titles / "tm-turbo.json").write_text("{}")
            environment = {
                "TRACKMANIA_MAC_TITLES_DIR": str(titles),
                "HOME": directory,
                # Never the real /Applications: wrappers there would offer Uninstall.
                "TRACKMANIA_MAC_APPS_DIR": str(Path(directory) / "Applications"),
            }
            with mock.patch.dict(os.environ, environment):
                actions = hub_run.available_action_ids(registry.get("tmu"))
            self.assertEqual(actions, {"install", "diagnostics"})

    def test_state_ignores_the_environment_that_run_scrubs(self):
        scrubbed = {name: "/private/tmp/elsewhere" for name in hub_paths.TITLE_ENV}
        with mock.patch.dict(os.environ, scrubbed):
            paths = hub_paths.compute(registry.get("tmu"))
            env = hub_run._scrubbed_env("tmu")
        self.assertNotIn("elsewhere", str(paths))
        self.assertFalse(set(hub_paths.TITLE_ENV) & set(env))

    def test_titles_dir_is_not_scrubbed(self):
        with mock.patch.dict(os.environ, {"TRACKMANIA_MAC_TITLES_DIR": "/private/tmp/t"}):
            self.assertEqual(
                hub_run._scrubbed_env("tmu")["TRACKMANIA_MAC_TITLES_DIR"], "/private/tmp/t"
            )

    def test_runtime_source_never_leaks_from_the_caller(self):
        inherited = {
            "TRACKMANIA_MAC_RUNTIME_SOURCE": "build",
            "TRACKMANIA_MAC_RUNTIME_ARCHIVE": "/private/tmp/x.tar",
            "TRACKMANIA_MAC_RUNTIME_SHA256": "0" * 64,
        }
        with mock.patch.dict(os.environ, inherited):
            self.assertFalse(set(inherited) & set(hub_run._scrubbed_env("tmu")))
            self.assertFalse(
                (set(inherited) - {"TRACKMANIA_MAC_RUNTIME_SOURCE"})
                & set(hub_run._scrubbed_env("tmu", "download"))
            )
            self.assertEqual(
                hub_run._scrubbed_env("tmu", "download")["TRACKMANIA_MAC_RUNTIME_SOURCE"],
                "download",
            )

    def test_runtime_flag_sets_env_for_install_actions(self):
        cases = (
            (None, "install", []),
            ("build", "install", []),
            ("download", "install-platform", ["setup"]),
            (None, "install-platform", ["setup"]),
        )
        for runtime, action, extra in cases:
            with (
                self.subTest(runtime=runtime, action=action),
                mock.patch.dict(os.environ, {"TRACKMANIA_MAC_RUNTIME_SOURCE": "build"}),
                mock.patch.object(hub_run, "available_action_ids", return_value={action}),
                mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
                self.assertRaises(KeyboardInterrupt),
            ):
                hub_run.run("tmnf", action, None, runtime)
            command, env = execve.call_args.args[1], execve.call_args.args[2]
            self.assertTrue(command[1].endswith("src/shell/cli/install.sh"))
            self.assertEqual(command[2:], extra)
            self.assertEqual(env.get("TRACKMANIA_MAC_RUNTIME_SOURCE"), runtime)

    def test_runtime_flag_is_rejected_for_other_actions_and_bad_values(self):
        for action, runtime in (
            ("update", "download"),
            ("import", "build"),
            ("install-apps", "build"),
            ("install", "auto"),
            ("install", "bogus"),
            ("install", ""),
        ):
            with (
                self.subTest(action=action, runtime=runtime),
                mock.patch.object(hub_run.os, "execve") as execve,
                self.assertRaises(SystemExit),
            ):
                hub_run.run("tmnf", action, "/tmp" if action == "import" else None, runtime)
            execve.assert_not_called()

    def fixture_snapshot(self):
        """The snapshot tests/fixtures/hub/snapshot.json records: the real registry
        plus one invalid entry, an installed tmnf launcher and apps, and one
        controller, in a scratch HOME with paths and versions normalised."""
        home = Path(os.environ["HOME"]).resolve()
        titles = home / "titles"
        shutil.copytree(ROOT / "config/titles", titles)
        env = {key: value for key, value in os.environ.items() if key.startswith("TRACKMANIA_MAC_")}
        pads = [snapshot.controllers.Gamepad("Pad", 1, 2, "USB")]
        with mock.patch.dict(os.environ, HOME=str(home)):
            for key in env:
                del os.environ[key]
            os.environ["TRACKMANIA_MAC_APPS_DIR"] = str(home / "Applications")
            os.environ["TRACKMANIA_MAC_TITLES_DIR"] = str(titles)
            self.write_apps("tmnf")
            self.write_launcher("tmnf", {})
            # Taken before the invalid entry exists, which would block the move
            # and so empty every title's actions.
            moving = snapshot.relocate.status()
            (titles / "broken.json").write_text('{"id": "broken"}')
            with (
                mock.patch.object(snapshot.relocate, "status", return_value=moving),
                mock.patch.object(snapshot.controllers, "list_gamepads", return_value=pads),
                # A checkout with a local runtime build would otherwise mark it ready.
                mock.patch("trackmania_mac.hub.paths.local_runtime_fallback", return_value=None),
            ):
                document = normalised(snapshot.snapshot(), str(home))
        runtimes = document["storage"]["runtimes"]
        document["hubVersion"] = runtimes["current"] = "0.0.0"
        runtimes["inUse"] = ["0.0.0" for _ in runtimes["inUse"]]
        return document

    def test_snapshot_fixture_matches_the_backend(self):
        """Swift decodes the committed fixture (HubSnapshotFixtureTests); its shape
        must stay what the backend emits. UPDATE_HUB_FIXTURE=1 rewrites it."""
        document = self.fixture_snapshot()
        if os.environ.get("UPDATE_HUB_FIXTURE") == "1":
            FIXTURE.parent.mkdir(parents=True, exist_ok=True)
            FIXTURE.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
        recorded = json.loads(FIXTURE.read_text())
        self.assertEqual(
            shape(recorded),
            shape(document),
            "The hub snapshot changed shape: regenerate tests/fixtures/hub/snapshot.json "
            "with UPDATE_HUB_FIXTURE=1 (docs/hub-app.md).",
        )
        titles = {title["id"]: title for title in document["titles"]}
        self.assertIsNotNone(titles["tmnf"]["launchOptions"])
        self.assertIsNotNone(titles["tmnf"]["appNames"])
        self.assertEqual(titles["tmnf"]["launcher"], {"label": "Open Launcher"})
        self.assertTrue(titles["broken"]["error"])
        self.assertNotIn("/private/", json.dumps(recorded))

    def test_usage_errors_exit_1_with_one_error_line(self):
        with tempfile.TemporaryDirectory() as directory:
            for arguments in (
                ("run", "tmnf", "install", "--bogus"),
                ("run", "tmnf", "install", "--app", "foo"),
                ("run", "tmnf"),
                ("frob",),
                ("clean",),
            ):
                with self.subTest(arguments=arguments):
                    result = self.run_hub(*arguments, home=directory)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertTrue(result.stderr.startswith("error: "), result.stderr)
            result = self.run_hub("--help", home=directory)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_every_title_entry_has_the_same_keys(self):
        tmnf = registry.get("tmnf")
        live = snapshot.title_payload(tmnf)
        with mock.patch.object(snapshot.state, "probe", side_effect=OSError("boom")):
            failed = snapshot.contained_payload(tmnf)
        placeholder = snapshot._error_placeholder("broken", "bad")
        self.assertEqual(failed["error"], "boom")
        self.assertEqual(set(failed), set(live))
        self.assertEqual(set(placeholder), set(live))
        for entry in (failed, placeholder):
            self.assertEqual(entry["includes"], [])
            self.assertEqual(entry["actions"], [])
        self.assertIsNone(placeholder["trackPack"])
        sunrise = registry.get("tm-sunrise-extreme")
        with mock.patch.object(snapshot.state, "probe", side_effect=OSError("boom")):
            self.assertIsNotNone(snapshot.contained_payload(sunrise)["trackPack"])

    def test_runtime_choice_marks_install_actions_while_the_runtime_is_missing(self):
        self.assertIs(hub_run.hub_snapshot.RUNTIME_ACTIONS, snapshot.RUNTIME_ACTIONS)

        def choices(title_id, **ready):
            items = {
                name: state.Probe(ready.get(name, False), "")
                for name in (
                    "runtime",
                    "prefix",
                    "directx",
                    "renderer",
                    "game",
                    "gameApp",
                )
            }
            actions = snapshot._actions(registry.get(title_id), items, removable=True)
            return {action["id"]: action["runtimeChoice"] for action in actions}

        self.assertEqual(
            choices("tmnf"), {"install": True, "diagnostics": False, "uninstall": False}
        )
        self.assertEqual(
            choices("tmnf", runtime=True),
            {"install": False, "diagnostics": False, "uninstall": False},
        )
        self.assertEqual(
            choices("tmnf", prefix=True),
            {
                "install": True,
                "update": False,
                "doctor": False,
                "diagnostics": False,
                "uninstall": False,
            },
        )
        self.assertEqual(
            choices("tm-turbo"),
            {"install-platform": True, "diagnostics": False, "uninstall": False},
        )
        self.assertEqual(
            choices("tm-turbo", runtime=True),
            {"install-platform": False, "diagnostics": False, "uninstall": False},
        )

    def test_error_placeholders_report_no_icon_source(self):
        placeholder = snapshot._error_placeholder("broken", "bad")
        self.assertIsNone(placeholder["icon"])
        self.assertIsNone(placeholder["iconSource"])

    def test_invalid_entries_become_unsupported_placeholders(self):
        placeholder = snapshot._error_placeholder("broken", "bad")
        self.assertEqual(placeholder["status"], "unsupported")
        self.assertIsNone(placeholder["releaseDate"])
        with tempfile.TemporaryDirectory() as directory:
            titles = Path(directory) / "titles"
            shutil.copytree(ROOT / "config/titles", titles)
            data = json.loads((titles / "tm-original.json").read_text())
            data["release_date"] = "2003-02-30"
            (titles / "tm-original.json").write_text(json.dumps(data))
            with mock.patch.dict(os.environ, {"TRACKMANIA_MAC_TITLES_DIR": str(titles)}):
                loaded, errors, _ = registry.load_registry()
            self.assertIn("tm-original", errors)
            self.assertEqual(
                [title.id for title in loaded],
                [
                    "tm-sunrise-extreme",
                    "tmn-eswc",
                    "tmnf",
                    "tmu",
                    "tm-canyon",
                    "tm-stadium",
                    "tm-valley",
                    "tm-turbo",
                    "tm-lagoon",
                    "tm-2020",
                ],
            )

    def connect_title(self):
        """tm-2020 and its paths in the scratch HOME, with a local runtime build ignored."""
        patcher = mock.patch("trackmania_mac.hub.paths.local_runtime_fallback", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        title = registry.get("tm-2020")
        return title, hub_paths.compute(title)

    def test_a_connect_title_entry_before_install(self):
        title, paths = self.connect_title()
        payload = snapshot.title_payload(title)
        self.assertEqual(payload["kind"], "ubisoft-connect")
        # Not installed yet: no button opens Ubisoft Connect.
        self.assertIsNone(payload["launcher"])
        self.assertEqual(payload["apps"], {"game": str(paths.app)})
        self.assertEqual(
            payload["installNotice"],
            {"text": title.install_notice, "url": title.install_notice_url},
        )
        self.assertEqual(payload["includes"], ["Openplanet"])
        self.assertEqual(payload["openplanet"], {"enabled": True})
        self.assertIsNone(payload["launchOptions"])
        self.assertIsNone(payload["appNames"])
        self.assertIsNone(payload["sourceSize"])
        self.assertEqual(
            list(payload["state"]),
            ["runtime", "prefix", "connect", "game", "gameApp"],
        )
        self.assertIn("sign in and install", payload["state"]["game"]["note"])
        self.assertEqual(
            payload["locations"]["gameDir"],
            str(
                paths.prefix
                / "drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher/games"
                / "Trackmania"
            ),
        )
        self.assertEqual(
            payload["actions"],
            [
                {
                    "id": "install",
                    "label": "Install",
                    "primary": True,
                    "kind": "install",
                    "runtimeChoice": True,
                    "openplanetChoice": True,
                },
                {
                    "id": "check-download",
                    "label": "Check Download Server",
                    "primary": False,
                    "kind": "verify",
                    "runtimeChoice": False,
                    "openplanetChoice": False,
                },
                {
                    "id": "diagnostics",
                    "label": "Create Diagnostics Report",
                    "primary": False,
                    "kind": "maintenance",
                    "runtimeChoice": False,
                    "openplanetChoice": False,
                },
            ],
        )
        # The launcher button names Ubisoft Connect once the app is ready; other
        # titles name their own launcher, and offer no Openplanet.
        ready = {"gameApp": state.Probe(True, "")}
        self.assertEqual(snapshot.launcher(title, ready), {"label": "Open Ubisoft Connect"})
        tmnf_title = registry.get("tmnf")
        self.assertEqual(snapshot.launcher(tmnf_title, ready), {"label": "Open Launcher"})
        tmnf = snapshot.title_payload(tmnf_title)
        self.assertIsNone(tmnf["installNotice"])
        self.assertIsNone(tmnf["openplanet"])
        self.assertIn("directx", tmnf["state"])
        placeholder = snapshot._error_placeholder("broken", "bad")
        self.assertEqual(
            (placeholder["launcher"], placeholder["installNotice"], placeholder["openplanet"]),
            (None, None, None),
        )
        self.assertNotIn("settingsLabel", placeholder)
        with mock.patch.object(snapshot, "title_payload", side_effect=OSError("boom")):
            self.assertIsNone(snapshot.contained_payload(title)["openplanet"])

    def test_a_connect_title_follows_connect_the_game_and_openplanet(self):
        title, paths = self.connect_title()
        prefix = paths.prefix
        prefix.mkdir(parents=True)
        (prefix / ".trackmania-mac-prefix").write_text("tm-2020:1\n")
        (prefix / "system.reg").write_text("WINE REGISTRY Version 2\n")
        connect_exe = prefix / "drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher"
        connect_exe.mkdir(parents=True)
        (connect_exe / "UbisoftConnect.exe").touch()

        def entry():
            return snapshot.title_payload(title)

        payload = entry()
        self.assertTrue(payload["state"]["connect"]["ready"])
        self.assertEqual(payload["actions"][0]["label"], "Install or Repair")
        self.assertEqual(
            [action["id"] for action in payload["actions"]],
            ["install", "check-download", "doctor", "diagnostics", "uninstall"],
        )
        game = paths.game_dir
        game.mkdir(parents=True)
        (game / "Trackmania.exe").write_bytes(b"MZ")
        payload = entry()
        self.assertEqual(payload["state"]["game"], {"ready": True, "note": "Installed"})
        self.assertEqual(
            payload["state"]["openplanet"],
            {"ready": False, "note": "Installs before the next Play"},
        )
        self.assertIn("openplanet", [action["id"] for action in payload["actions"]])
        reinstall = next(a for a in payload["actions"] if a["id"] == "openplanet")
        self.assertEqual(
            (reinstall["label"], reinstall["kind"], reinstall["primary"]),
            ("Reinstall Openplanet", "maintenance", False),
        )
        snapshot.connect.record_openplanet(prefix, game, "1.29.14", game_exe=title.game_exe)
        (game / "Openplanet.dll").touch()
        self.assertEqual(
            entry()["state"]["openplanet"], {"ready": True, "note": "Openplanet 1.29.14"}
        )
        # Turned off: no state item and no reinstall action.
        (paths.root / ".trackmania-mac-openplanet-choice").write_text("off\n")
        payload = entry()
        self.assertEqual(payload["openplanet"], {"enabled": False})
        self.assertNotIn("openplanet", payload["state"])
        self.assertNotIn("openplanet", [action["id"] for action in payload["actions"]])
        self.assertTrue(payload["actions"][0]["openplanetChoice"])
        # A game Connect installed outside the prefix is reported, not managed.
        reg = (
            "WINE REGISTRY Version 2\n\n"
            "[Software\\\\Wow6432Node\\\\Ubisoft\\\\Launcher\\\\Installs\\\\5595] 1\n"
            '"InstallDir"="Z:/Users/me/Games/Trackmania/"\n'
        )
        (prefix / "system.reg").write_text(reg)
        state_game = entry()["state"]["game"]
        self.assertFalse(state_game["ready"])
        self.assertIn("outside the Wine prefix (Z:/Users/me/Games/Trackmania/)", state_game["note"])

    def test_link_is_an_object_or_null_and_survives_a_failed_probe(self):
        linked = registry.get("tm-2020")
        self.assertEqual(
            snapshot._link(linked),
            {"label": linked.link_label, "url": linked.link_url},
        )
        self.assertTrue(linked.link_url.startswith("https://"))
        self.assertIsNone(snapshot._link(registry.get("tmnf")))
        self.assertIsNone(snapshot._error_placeholder("broken", "bad")["link"])
        with mock.patch.object(snapshot, "title_payload", side_effect=OSError("boom")):
            self.assertEqual(snapshot.contained_payload(linked)["link"], snapshot._link(linked))

    def test_key_help_and_installer_note_survive_a_failed_probe(self):
        tmu = registry.get("tmu")
        extreme = registry.get("tm-sunrise-extreme")._replace(installer_note="Pick the disc.")
        with mock.patch.object(snapshot, "title_payload", side_effect=OSError("boom")):
            contained = snapshot.contained_payload(tmu)
            contained_extreme = snapshot.contained_payload(extreme)
        self.assertEqual(contained["cdKeyHelp"], tmu.cd_key_help_url)
        self.assertIsNone(contained["installerNote"])
        self.assertIsNone(contained_extreme["cdKeyHelp"])
        self.assertEqual(contained_extreme["installerNote"], extreme.installer_note)
        placeholder = snapshot._error_placeholder("broken", "bad")
        self.assertIsNone(placeholder["cdKeyHelp"])
        self.assertIsNone(placeholder["installerNote"])

    def test_contained_payload_keeps_status_and_release_date(self):
        title = registry.get("tm-turbo")
        with mock.patch.object(snapshot, "title_payload", side_effect=OSError("boom")):
            payload = snapshot.contained_payload(title)
        self.assertEqual(payload["error"], "boom")
        self.assertEqual(payload["status"], "unsupported")
        self.assertEqual(payload["releaseDate"], "2016-03-24")

    def test_launchers_are_per_title(self):
        with mock.patch.dict(
            os.environ, {"TRACKMANIA_MAC_SUPPORT": "/private/tmp/x/support"}, clear=False
        ):
            for name in ("TRACKMANIA_MAC_LAUNCHER", "TRACKMANIA_MAC_TITLE"):
                os.environ.pop(name, None)
            launchers = {
                title_id: hub_paths.compute(registry.get(title_id)).launcher
                for title_id in ("tmnf", "tmu")
            }
        self.assertEqual(launchers["tmnf"], Path("/private/tmp/x/support/launchers/tmnf"))
        self.assertEqual(launchers["tmu"], Path("/private/tmp/x/support/launchers/tmu"))

    def test_actions_matrix_per_installer_kind(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.hub_snapshot(home=directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            titles = {t["id"]: t for t in json.loads(result.stdout)["titles"]}
            self.assertEqual(
                {a["id"] for a in titles["tmnf"]["actions"]}, {"install", "diagnostics"}
            )
            self.assertEqual(
                {a["id"] for a in titles["tmu"]["actions"]}, {"install", "diagnostics"}
            )
            self.assertEqual(
                {a["id"] for a in titles["tm-canyon"]["actions"]}, {"install", "diagnostics"}
            )
            self.assertEqual(
                {a["id"] for a in titles["tm-turbo"]["actions"]},
                {"install-platform", "diagnostics"},
            )
            self.assertEqual(
                {a["id"] for a in titles["tm-original"]["actions"]},
                {"install-platform", "diagnostics"},
            )
            for title in titles.values():
                for action in title["actions"]:
                    self.assertEqual(
                        action.keys(),
                        {"id", "label", "primary", "kind", "runtimeChoice", "openplanetChoice"},
                    )

    def test_game_ready_offers_apps_for_import_kinds(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            turbo = (
                home
                / "Library/TrackManiaMacOS/games/tm-turbo/prefix/drive_c/Program Files (x86)/TrackMania Turbo"
                "/TrackmaniaTurbo.exe"
            )
            turbo.parent.mkdir(parents=True)
            turbo.touch()
            result = self.hub_snapshot(home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            titles = {t["id"]: t for t in json.loads(result.stdout)["titles"]}
            actions = titles["tm-turbo"]["actions"]
            self.assertEqual(
                [action["id"] for action in actions],
                ["install-platform", "install-apps", "diagnostics"],
            )
            self.assertTrue(actions[0]["primary"])
            self.assertFalse(actions[1]["primary"])

    def test_united_is_ready_only_with_the_competition_patch(self):
        title = registry.get("tmu")
        self.assertTrue(title.needs_tmloader)
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory) / "prefix"
            game = prefix / "drive_c/Program Files (x86)" / title.game_dir_name / title.game_exe
            game.parent.mkdir(parents=True)
            game.touch()
            paths = mock.Mock(game_exe=game)
            self.assertFalse(state._game_ready(title, paths, prefix).ready)

            pins = dict(registry.pins())
            loader = prefix / "drive_c/Program Files/TMLoader"
            products = loader / "database/TmForever/products"
            # The probe checks exactly modloader.pinned_files; pin each fake file's digest.
            keys = ["tmloader_exe_sha256"] + [
                f"{product.pin}_{product.main_sha_key}" for product in modloader.PRODUCTS
            ]
            items = modloader.pinned_files(pins)
            self.assertEqual([item.sha256 for item in items], [pins[key] for key in keys])
            for key, item in zip(keys, items, strict=False):
                path = loader / item.relpath
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(key.encode())
                pins[key] = hashlib.sha256(path.read_bytes()).hexdigest()
            (products / "TmForever/settings.yaml").write_text("install: x\n")
            profiles = loader / "database/TmForever/profiles"
            profiles.mkdir(parents=True)
            (profiles / "competition.yaml").write_text("program:\n")
            with mock.patch.object(registry, "pins", return_value=pins):
                self.assertTrue(state._game_ready(title, paths, prefix).ready)

    def test_imported_game_makes_app_wrappers_primary_after_platform_ready(self):
        title = registry.get("tm-turbo")
        items = {
            name: state.Probe(True, "")
            for name in ("runtime", "prefix", "directx", "renderer", "game")
        }
        items.update({"gameApp": state.Probe(False, "")})
        actions = snapshot._actions(title, items)
        self.assertEqual(
            [action["id"] for action in actions],
            ["install-apps", "doctor", "diagnostics", "uninstall"],
        )
        self.assertTrue(actions[0]["primary"])

    def test_archive_titles_offer_the_archive_import(self):
        # Without a copy to download, an archive title asks for the player's zip.
        title = registry.get("tm-original")._replace(source_url=None)
        items = {
            name: state.Probe(True, "") for name in ("runtime", "prefix", "directx", "renderer")
        }
        items.update(
            {
                "game": state.Probe(False, ""),
                "gameApp": state.Probe(False, ""),
            }
        )
        actions = snapshot._actions(title, items)
        self.assertEqual(
            actions[0],
            {
                "id": "import",
                "label": "Install from a Zip Archive",
                "primary": True,
                "kind": "import",
                "runtimeChoice": False,
                "openplanetChoice": False,
            },
        )

    def test_archive_game_is_not_ready_until_its_executable_is_pinned(self):
        title = registry.get("tm-original")
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory) / "prefix"
            game = prefix / "drive_c/Program Files (x86)" / title.game_dir_name / title.game_exe
            game.parent.mkdir(parents=True)
            game.write_bytes(b"unflagged")
            paths = mock.Mock(game_exe=game)
            unfinished = state._game_ready(title, paths, prefix)
            self.assertFalse(unfinished.ready)
            self.assertIn("Choose Download and Install again", unfinished.note)
            picked = state._game_ready(title._replace(source_url=None), paths, prefix)
            self.assertIn("Install from the archive again", picked.note)
            pinned = title._replace(game_exe_sha256=hashlib.sha256(b"unflagged").hexdigest())
            self.assertTrue(state._game_ready(pinned, paths, prefix).ready)

    def test_apps_whose_launcher_cannot_start_are_offered_a_repair(self):
        ready = {
            name: state.Probe(True, "")
            for name in ("runtime", "prefix", "directx", "renderer", "game")
        }
        for broken in (
            state.Probe(False, state.BROKEN_LAUNCHER, repair=True),
            state.Probe(False, state.outdated_launcher_note("0.7.0", "0.8.0"), repair=True),
        ):
            items = {**ready, "gameApp": broken}
            actions = snapshot._actions(registry.get("tm-turbo"), items)
            self.assertEqual(actions[0]["id"], "install-apps")
            self.assertEqual(actions[0]["label"], "Repair Game App")
            self.assertTrue(actions[0]["primary"])
            self.assertIn("uninstall", [action["id"] for action in actions])
            # An online title's primary Install or Repair reinstalls the apps too.
            actions = snapshot._actions(registry.get("tmnf"), items)
            self.assertEqual(actions[0]["label"], "Install or Repair")
            self.assertNotIn("install-apps", [action["id"] for action in actions])
            self.assertIn("uninstall", [action["id"] for action in actions])
        # Apps that are only missing are installed, not repaired.
        missing = state.Probe(False, "")
        items = {**ready, "gameApp": missing}
        actions = snapshot._actions(registry.get("tm-turbo"), items)
        self.assertEqual(actions[0]["label"], "Install Game App")

    def test_unmanaged_or_symlinked_app_is_not_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            app = home / "Applications/TrackMania Turbo.app"
            app.mkdir(parents=True)
            result = self.hub_snapshot(home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            titles = {t["id"]: t for t in json.loads(result.stdout)["titles"]}
            self.assertFalse(titles["tm-turbo"]["state"]["gameApp"]["ready"])

            contents = app / "Contents"
            contents.mkdir()
            (contents / ".trackmania-mac-app").touch()
            (contents / "Info.plist").write_bytes(
                plistlib.dumps({"CFBundleExecutable": "TrackManiaMac"})
            )
            executable = contents / "MacOS/TrackManiaMac"
            executable.parent.mkdir()
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)
            # The wrapper runs only the launcher's bundled Python; an app
            # installed from a source checkout has none and cannot start.
            result = self.hub_snapshot(home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            titles = {t["id"]: t for t in json.loads(result.stdout)["titles"]}
            game_app = titles["tm-turbo"]["state"]["gameApp"]
            self.assertFalse(game_app["ready"])
            self.assertEqual(game_app["note"], state.BROKEN_LAUNCHER)

            write_launcher_python(home, "tm-turbo")
            result = self.hub_snapshot(home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            titles = {t["id"]: t for t in json.loads(result.stdout)["titles"]}
            self.assertTrue(titles["tm-turbo"]["state"]["gameApp"]["ready"])

    def test_apps_on_an_earlier_releases_runtime_are_not_ready(self):
        current = project_version.read(ROOT)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = self.hub_snapshot(home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            titles = {t["id"]: t for t in json.loads(result.stdout)["titles"]}
            for app in titles["tm-turbo"]["apps"].values():
                contents = Path(app) / "Contents"
                executable = contents / "MacOS/TrackManiaMac"
                executable.parent.mkdir(parents=True)
                (contents / ".trackmania-mac-app").touch()
                (contents / "Info.plist").write_bytes(
                    plistlib.dumps({"CFBundleExecutable": "TrackManiaMac"})
                )
                executable.write_text("#!/bin/sh\nexit 0\n")
                executable.chmod(0o755)
            python = write_launcher_python(home, "tm-turbo")
            launcher = python.parents[2]
            (launcher / ".trackmania-mac-launcher").touch()
            config = launcher / "config/installation.sh"
            config.parent.mkdir()

            def record_runtime(value):
                config.write_text(
                    "".join(
                        f'if test -z "${{TRACKMANIA_MAC_{key}:-}}"; then '
                        f"export TRACKMANIA_MAC_{key}={word}; fi\n"
                        for key, word in (("TITLE", "tm-turbo"), ("RUNTIME", value))
                    )
                )
                result = self.hub_snapshot(home=home)
                self.assertEqual(result.returncode, 0, result.stderr)
                titles = {t["id"]: t for t in json.loads(result.stdout)["titles"]}
                return titles["tm-turbo"]["state"]

            runtimes = home / "Library/TrackManiaMacOS/runtime"
            items = record_runtime(runtimes / "0.0.1")
            note = state.outdated_launcher_note("0.0.1", current)
            self.assertEqual(items["gameApp"], {"ready": False, "note": note})
            self.assertNotIn("settingsApp", items)

            # The runtime of this release; one outside the versioned folders,
            # which is the user's own choice; settings that cannot be read,
            # which launchOptions reports instead.
            for value in (runtimes / current, home / "my-runtime", "$(true)"):
                items = record_runtime(value)
                self.assertEqual(items["gameApp"], {"ready": True}, value)

    def test_bad_registry_entry_is_contained_per_title(self):
        with tempfile.TemporaryDirectory() as directory:
            homedir = Path(directory) / "home"
            titles = Path(directory) / "titles"
            titles.mkdir(parents=True)
            for path in (ROOT / "config/titles").glob("*.json"):
                (titles / path.name).write_text(path.read_text())
            (titles / "tmnf.json").write_text('{"id": "broken"}')  # Malformed.
            result = self.hub_snapshot(home=homedir, titles_dir=titles)
            self.assertEqual(result.returncode, 0, result.stderr)
            snapshot = json.loads(result.stdout)
            titles = {t["id"]: t for t in snapshot["titles"]}
            self.assertTrue(titles["tmnf"]["error"])
            self.assertIn("tmu", titles)
            self.assertEqual(titles["tmu"]["error"], None)
            for title in snapshot["titles"]:
                for key in ("id", "name", "shortName", "status", "notes"):
                    self.assertIsInstance(title[key], str, (title["id"], key))

    def test_broken_registry_file_is_contained(self):
        with tempfile.TemporaryDirectory() as directory:
            homedir = Path(directory) / "home"
            titles = Path(directory) / "titles"
            titles.mkdir(parents=True)
            for path in (ROOT / "config/titles").glob("*.json"):
                if path.stem != "tmnf":
                    (titles / path.name).write_text(path.read_text())
            (titles / "tmnf.json").write_text("not json at all")
            result = self.hub_snapshot(home=homedir, titles_dir=titles)
            self.assertEqual(result.returncode, 0, result.stderr)
            snapshot = json.loads(result.stdout)
            titles = {t["id"]: t for t in snapshot["titles"]}
            # The real registry still carries tmnf; other titles parse.
            self.assertIn("tmu", titles)
            self.assertNotIn("tmnf", titles)

    def test_all_unreadable_registry_files_return_a_root_error(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            titles = Path(directory) / "titles"
            titles.mkdir(parents=True)
            (titles / "tmnf.json").write_text("not valid json")
            result = self.hub_snapshot(home=home, titles_dir=titles)
            self.assertEqual(result.returncode, 0, result.stderr)
            document = json.loads(result.stdout)
            self.assertEqual(document["titles"], [])
            self.assertEqual(document["error"], "tmnf.json: not valid JSON")

    def test_snapshot_survives_mistyped_launch_options(self):
        """A bad launch option must not break the whole hub UI (state probe only)."""
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": str(home),
                "TRACKMANIA_MAC_AUDIO": "bogus",
                "TRACKMANIA_MAC_WINDOW_SIZE": "0x0",
            }
            result = subprocess.run(
                ["/bin/bash", str(CLI), "hub", "snapshot"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=SUBPROCESS_TIMEOUT,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["schema"], 3)

    def test_run_rejects_unknown_or_non_snapshot_actions_before_installing(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            for arguments in (
                ("run", "unknown", "install"),
                ("run", "tmnf", "not-an-action"),
                ("run", "tmnf", "install", "--source", "/tmp/ignored"),
            ):
                with self.subTest(arguments=arguments):
                    result = self.run_hub(*arguments, home=home)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue(result.stderr.strip())
                    self.assertFalse((home / "Games").exists())

    NEW_FIELDS = {"sourceSize": (int, type(None)), "locations": dict, "sessionActive": bool}

    def test_new_fields_for_titles_and_placeholders(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.hub_snapshot(home=directory)
            data = json.loads(result.stdout)
            self.assertEqual(data["hubVersion"], project_version.read(ROOT))
            for title in data["titles"]:
                for key, kind in self.NEW_FIELDS.items():
                    self.assertIsInstance(title[key], kind, key)
                self.assertEqual(
                    set(title["locations"]), {"root", "prefix", "gameDir", "userdata", "logs"}
                )
                for value in title["locations"].values():
                    self.assertTrue(value.startswith("/"))
                self.assertEqual(
                    title["locations"]["logs"],
                    str(Path(directory) / "Library/TrackManiaMacOS/logs"),
                )
                self.assertFalse(title["sessionActive"])
                self.assertIsNone(title["launchOptions"])  # no launcher installed
                self.assertIsNone(title["appNames"])  # no apps installed
            self.assertEqual(set(data["storage"]), {"downloads", "runtimes", "logs", "error"})
            self.assertEqual(data["storage"]["runtimes"]["current"], project_version.read(ROOT))
            self.assertEqual(data["storage"]["downloads"], {"bytes": 0, "items": []})
        placeholder = snapshot._error_placeholder("broken", "bad")
        self.assertIsNone(placeholder["launchOptions"])
        self.assertIsNone(placeholder["appNames"])
        self.assertIsNone(placeholder["removal"])
        self.assertEqual(placeholder["locations"], {})
        self.assertIsNone(placeholder["sourceSize"])
        self.assertIs(placeholder["sessionActive"], False)

    def test_doctor_and_stop_need_a_ready_prefix_but_diagnostics_does_not(self):
        title = registry.get("tmnf")
        items = {
            name: state.Probe(False, "")
            for name in (
                "runtime",
                "prefix",
                "directx",
                "renderer",
                "game",
                "gameApp",
            )
        }

        def ids(active=False):
            return [a["id"] for a in snapshot._actions(title, items, active)]

        self.assertEqual(ids(True), ["install", "diagnostics"])
        items["prefix"] = state.Probe(True, "")
        self.assertEqual(ids(), ["install", "update", "doctor", "diagnostics", "uninstall"])
        self.assertEqual(
            ids(True), ["install", "update", "doctor", "diagnostics", "stop", "uninstall"]
        )
        kinds = {a["id"]: a["kind"] for a in snapshot._actions(title, items, True)}
        self.assertEqual(
            (kinds["doctor"], kinds["diagnostics"], kinds["stop"], kinds["uninstall"]),
            ("verify", "maintenance", "maintenance", "destructive"),
        )

    def test_uninstall_is_offered_whenever_a_title_left_something_behind(self):
        # A managed root: the uninstall preview never lists paths outside one.
        with tempfile.TemporaryDirectory(dir="/private/tmp") as directory:
            home = Path(directory).resolve()
            apps = home / "Applications"
            tmu = registry.get("tmu")
            for name, bundle in (
                (tmu.app_name, tmu.bundle_id_game),
                (tmu.legacy_settings_app_name, tmu.legacy_bundle_ids_settings[0]),
            ):
                contents = apps / name / "Contents"
                (contents / "MacOS").mkdir(parents=True)
                (contents / "Info.plist").write_bytes(
                    plistlib.dumps({"CFBundleIdentifier": bundle})
                )
                (contents / ".trackmania-mac-app").touch()
            (home / "Library/TrackManiaMacOS/saves/tm-canyon").mkdir(parents=True)
            result = self.hub_snapshot(home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            titles = {title["id"]: title for title in json.loads(result.stdout)["titles"]}

        def action_ids(title_id):
            return [action["id"] for action in titles[title_id]["actions"]]

        self.assertIn("uninstall", action_ids("tmu"))
        self.assertEqual(
            [item["kind"] for item in titles["tmu"]["removal"]["items"]],
            ["game-app", "settings-app"],
        )
        self.assertEqual(
            titles["tmu"]["removal"]["items"][0],
            {"kind": "game-app", "label": "Game app", "path": str(apps / tmu.app_name)},
        )
        self.assertIsNone(titles["tmu"]["removal"]["saves"])
        self.assertIn("uninstall", action_ids("tm-canyon"))
        self.assertEqual(
            titles["tm-canyon"]["removal"],
            {"items": [], "saves": str(home / "Library/TrackManiaMacOS/saves/tm-canyon")},
        )
        self.assertNotIn("uninstall", action_ids("tm-original"))
        self.assertEqual(titles["tm-original"]["removal"], {"items": [], "saves": None})

    def test_include_saves_only_reaches_uninstall(self):
        for include_saves, extra in (
            (False, ["uninstall", "--yes"]),
            (True, ["uninstall", "--yes", "--include-saves"]),
        ):
            with (
                self.subTest(include_saves=include_saves),
                mock.patch.object(hub_run, "available_action_ids", return_value={"uninstall"}),
                mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
                self.assertRaises(KeyboardInterrupt),
            ):
                hub_run.run("tmnf", "uninstall", None, include_saves=include_saves)
            self.assertEqual(execve.call_args.args[1][2:], extra)
        for action in ("install", "doctor", "stop"):
            with (
                self.subTest(action=action),
                mock.patch.object(hub_run.os, "execve") as execve,
                self.assertRaises(SystemExit),
            ):
                hub_run.run("tmnf", action, None, include_saves=True)
            execve.assert_not_called()

    def test_track_pack_flag_sets_env_only_for_import(self):
        with tempfile.NamedTemporaryFile(suffix=".iso") as source:
            for value in ("on", "off", None):
                with (
                    self.subTest(value=value),
                    mock.patch.dict(os.environ, {"TRACKMANIA_MAC_TRACK_PACK": "on"}),
                    mock.patch.object(hub_run, "available_action_ids", return_value={"import"}),
                    mock.patch.object(
                        hub_run.os, "execve", side_effect=KeyboardInterrupt
                    ) as execve,
                    self.assertRaises(KeyboardInterrupt),
                ):
                    hub_run.run("tm-sunrise-extreme", "import", source.name, track_pack=value)
                command, env = execve.call_args.args[1], execve.call_args.args[2]
                self.assertEqual(command[2:], ["import", source.name])
                # An inherited value never reaches the shell; only the flag sets it.
                self.assertEqual(env.get("TRACKMANIA_MAC_TRACK_PACK"), value)
            for title_id, action, value, message in (
                ("tm-sunrise-extreme", "doctor", "on", "does not accept --track-pack"),
                ("tm-turbo", "import", "on", "has no track pack"),
                ("tm-sunrise-extreme", "import", "yes", "expected on or off"),
                ("tm-sunrise-extreme", "import", "", "expected on or off"),
            ):
                stderr = io.StringIO()
                with (
                    self.subTest(title=title_id, action=action, value=value),
                    mock.patch.object(hub_run.os, "execve") as execve,
                    contextlib.redirect_stderr(stderr),
                    self.assertRaises(SystemExit),
                ):
                    hub_run.run(
                        title_id,
                        action,
                        source.name if action == "import" else None,
                        track_pack=value,
                    )
                execve.assert_not_called()
                self.assertIn(message, stderr.getvalue())

    def test_cli_parses_the_flags_it_passes_on(self):
        from trackmania_mac.hub import __main__ as hub_main

        launch_none = {
            "--window-size": None,
            "--audio": None,
            "--x87": None,
            "--resolution": None,
            "--frame-rate": None,
        }
        for arguments, expected in (
            (
                ["tm-sunrise-extreme", "import", "--source", "/x", "--track-pack", "off"],
                {"track_pack": "off"},
            ),
            (["tm-sunrise-extreme", "import", "--source", "/x"], {"track_pack": None}),
            (["tm-2020", "install", "--openplanet", "off"], {"openplanet": "off"}),
            (["tm-2020", "install"], {"openplanet": None}),
            (["tmu", "uninstall", "--include-saves"], {"include_saves": True}),
            (["tmu", "uninstall"], {"include_saves": False}),
            (
                ["tmu", "rename-apps", "--app-name=-x y"],
                {"app_name": "-x y", "reset_app_name": False},
            ),
            (
                ["tmu", "rename-apps", "--reset-app-name"],
                {"app_name": None, "reset_app_name": True},
            ),
            (
                ["tmu", "set-defaults", "--window-size", "800x600"],
                {"launch_options": {**launch_none, "--window-size": "800x600"}},
            ),
            (
                ["tmu", "set-defaults", "--resolution", "retina", "--frame-rate", "60"],
                {"launch_options": {**launch_none, "--resolution": "retina", "--frame-rate": "60"}},
            ),
        ):
            with (
                self.subTest(arguments=arguments),
                mock.patch.object(hub_main.hub_run, "run", side_effect=SystemExit(0)) as run,
                self.assertRaises(SystemExit),
            ):
                hub_main.main(["run", *arguments])
            self.assertEqual({key: run.call_args.kwargs[key] for key in expected}, expected)
        with mock.patch.object(hub_main.hub_run, "clean", side_effect=SystemExit(0)) as clean:
            with self.assertRaises(SystemExit):
                hub_main.main(["clean", "logs"])
        clean.assert_called_once_with("logs")

    def test_openplanet_flag_is_only_for_installing_a_title_that_offers_it(self):
        for value in ("on", "off", None):
            with (
                self.subTest(value=value),
                mock.patch.dict(os.environ, {"TRACKMANIA_MAC_OPENPLANET": "on"}),
                mock.patch.object(hub_run, "available_action_ids", return_value={"install"}),
                mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
                self.assertRaises(KeyboardInterrupt),
            ):
                hub_run.run("tm-2020", "install", None, openplanet=value)
            command, env = execve.call_args.args[1], execve.call_args.args[2]
            self.assertTrue(command[1].endswith("src/shell/cli/install.sh"))
            self.assertEqual(command[2:], [])
            # An inherited value never reaches the shell; only the flag sets it.
            self.assertEqual(env.get("TRACKMANIA_MAC_OPENPLANET"), value)
        for title_id, action, value, message in (
            ("tm-2020", "doctor", "on", "does not accept --openplanet"),
            ("tm-2020", "openplanet", "off", "does not accept --openplanet"),
            ("tmnf", "install", "on", "does not offer Openplanet"),
            ("tm-2020", "install", "yes", "expected on or off"),
            ("tm-2020", "install", "", "expected on or off"),
        ):
            stderr = io.StringIO()
            with (
                self.subTest(title=title_id, action=action, value=value),
                mock.patch.object(hub_run.os, "execve") as execve,
                contextlib.redirect_stderr(stderr),
                self.assertRaises(SystemExit),
            ):
                hub_run.run(title_id, action, None, openplanet=value)
            execve.assert_not_called()
            self.assertIn(message, stderr.getvalue())

    def test_an_inherited_openplanet_choice_never_reaches_other_actions(self):
        with (
            mock.patch.dict(os.environ, {"TRACKMANIA_MAC_OPENPLANET": "off"}),
            mock.patch.object(hub_run, "available_action_ids", return_value={"doctor"}),
            mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
            self.assertRaises(KeyboardInterrupt),
        ):
            hub_run.run("tm-2020", "doctor", None)
        self.assertNotIn("TRACKMANIA_MAC_OPENPLANET", execve.call_args.args[2])

    def test_connect_actions_run_their_cli_commands_without_flags(self):
        for action in ("openplanet", "check-download"):
            with (
                self.subTest(action=action),
                mock.patch.object(hub_run, "available_action_ids", return_value={action}),
                mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
                self.assertRaises(KeyboardInterrupt),
            ):
                hub_run.run("tm-2020", action, None)
            command = execve.call_args.args[1]
            self.assertTrue(command[1].endswith("src/shell/cli/trackmania-mac"))
            self.assertEqual(command[2:], [action])
            self.assertEqual(execve.call_args.args[2]["TRACKMANIA_MAC_TITLE"], "tm-2020")

    def test_a_connect_title_refuses_launch_defaults_and_app_names(self):
        for action, kwargs, message in (
            (
                "set-defaults",
                {"launch_options": {"--window-size": "1280x720"}},
                "Trackmania (2020) has no launch defaults here; change them in the game.",
            ),
            (
                "rename-apps",
                {"app_name": "Speed"},
                "Renaming the Trackmania (2020) app is not supported yet.",
            ),
        ):
            stderr = io.StringIO()
            with (
                self.subTest(action=action),
                mock.patch.object(hub_run, "available_action_ids", return_value={action}),
                mock.patch.object(hub_run.os, "execve") as execve,
                contextlib.redirect_stderr(stderr),
                self.assertRaises(SystemExit),
            ):
                hub_run.run("tm-2020", action, None, **kwargs)
            execve.assert_not_called()
            self.assertIn(message, stderr.getvalue())

    def platform_items(self, game=False):
        items = {
            name: state.Probe(True, "") for name in ("runtime", "prefix", "directx", "renderer")
        }
        items.update(
            game=state.Probe(game, ""),
            gameApp=state.Probe(False, ""),
        )
        return items

    def test_a_downloadable_source_offers_install_download_instead_of_import(self):
        extreme, original = registry.get("tm-sunrise-extreme"), registry.get("tm-original")
        self.assertIn("source-download", extreme.components)
        self.assertIn("source-download", original.components)
        expected = [
            {
                "id": "install-download",
                "label": "Download and Install",
                "primary": True,
                "kind": "install",
            }
        ]
        self.assertEqual(snapshot._base_actions(original, self.platform_items()), expected)
        base = snapshot._base_actions(extreme, self.platform_items())
        self.assertEqual(
            base,
            [
                {
                    "id": "install-download",
                    "label": "Download and Install",
                    "primary": True,
                    "kind": "install",
                }
            ],
        )
        # Without the platform, only the platform step; with the game, the apps step.
        not_ready = self.platform_items()
        not_ready["renderer"] = state.Probe(False, "")
        self.assertEqual(
            [a["id"] for a in snapshot._base_actions(extreme, not_ready)], ["install-platform"]
        )
        self.assertEqual(
            [a["id"] for a in snapshot._base_actions(extreme, self.platform_items(game=True))],
            ["install-apps"],
        )
        # A disk-image or archive title without a pinned copy keeps the file picker.
        for title in (extreme, original):
            plain = title._replace(source_url=None)
            self.assertNotIn("source-download", plain.components)
            self.assertEqual(
                [a["id"] for a in snapshot._base_actions(plain, self.platform_items())],
                ["import"],
            )

    def test_install_download_runs_the_download_import_with_the_tracks(self):
        for title_id in ("tm-sunrise-extreme", "tm-original"):
            with (
                self.subTest(title=title_id),
                mock.patch.dict(os.environ, {"TRACKMANIA_MAC_TRACK_PACK": "off"}),
                mock.patch.object(
                    hub_run, "available_action_ids", return_value={"install-download"}
                ),
                mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
                self.assertRaises(KeyboardInterrupt),
            ):
                hub_run.run(title_id, "install-download", None)
            command, env = execve.call_args.args[1], execve.call_args.args[2]
            self.assertTrue(command[1].endswith("src/shell/cli/trackmania-mac"))
            self.assertEqual(command[2:], ["import", "--download"])
            self.assertEqual(env["TRACKMANIA_MAC_TRACK_PACK"], "on")
            self.assertEqual(env["TRACKMANIA_MAC_TITLE"], title_id)

    def test_install_download_takes_no_flags_and_needs_the_offer(self):
        with tempfile.NamedTemporaryFile(suffix=".iso") as source:
            for title_id, action, kwargs, available, message in (
                (
                    "tm-sunrise-extreme",
                    "install-download",
                    {"source": source.name},
                    {"install-download"},
                    "does not accept --source",
                ),
                (
                    "tm-sunrise-extreme",
                    "install-download",
                    {"track_pack": "on"},
                    {"install-download"},
                    "does not accept --track-pack",
                ),
                # The snapshot offers install-download, not import, for a downloadable source.
                (
                    "tm-sunrise-extreme",
                    "import",
                    {"source": source.name},
                    {"install-download"},
                    "not currently available",
                ),
                ("tm-turbo", "install-download", {}, {"import"}, "not currently available"),
            ):
                stderr = io.StringIO()
                with (
                    self.subTest(title=title_id, action=action, kwargs=kwargs),
                    mock.patch.object(hub_run, "available_action_ids", return_value=available),
                    mock.patch.object(hub_run.os, "execve") as execve,
                    contextlib.redirect_stderr(stderr),
                    self.assertRaises(SystemExit),
                ):
                    hub_run.run(
                        title_id,
                        action,
                        kwargs.get("source"),
                        track_pack=kwargs.get("track_pack"),
                    )
                execve.assert_not_called()
                self.assertIn(message, stderr.getvalue())

    def test_track_pack_is_an_object_or_null(self):
        tmsx = registry.get("tm-sunrise-extreme")
        self.assertEqual(
            snapshot._track_pack(tmsx),
            {"label": tmsx.track_pack.label, "size": tmsx.track_pack.size},
        )
        self.assertIsNone(snapshot._track_pack(registry.get("tmnf")))

    def test_action_labels_are_title_case(self):
        small = {"a", "an", "and", "for", "from", "of", "or", "the", "to"}
        names = (
            "runtime",
            "prefix",
            "directx",
            "renderer",
            "connect",
            "game",
            "gameApp",
            "openplanet",
        )
        labels = {
            action["label"]
            for title in registry.load_all()
            for ready, active, removable in itertools.product((False, True), repeat=3)
            for action in snapshot._actions(
                title, {name: state.Probe(ready, "") for name in names}, active, removable
            )
        }
        self.assertIn("Install or Repair", labels)
        for label in labels:
            words = label.rstrip("…").split()
            for index, word in enumerate(words):
                if index and word in small:
                    continue
                self.assertTrue(word[:1].isupper(), f"{label!r}: {word!r}")

    def test_includes_names_what_the_install_adds(self):
        pin = registry.pins()
        self.assertEqual(
            snapshot._includes(registry.get("tmu")),
            [f"Competition Patch {pin['tmcomp_version']}", f"CoreMod {pin['coremod_version']}"],
        )
        # A track pack is listed with a capital first letter.
        pack = registry.get("tm-original").track_pack.label
        self.assertEqual(
            snapshot._includes(registry.get("tm-original")), [pack[:1].upper() + pack[1:]]
        )

    def test_session_active_is_safe(self):
        guard = state.operation_guard
        with mock.patch.object(
            guard, "check_inactive", side_effect=ValueError("Wine is active for prefix: x")
        ):
            self.assertTrue(state.session_active(Path("/x")))
        for error in (ValueError("Unsafe Wine prefix"), OSError("boom"), RuntimeError("x")):
            with mock.patch.object(guard, "check_inactive", side_effect=error):
                self.assertFalse(state.session_active(Path("/x")))
        with mock.patch.object(guard, "check_inactive", return_value=None):
            self.assertFalse(state.session_active(Path("/x")))
        self.assertFalse(state.session_active(Path("/private/tmp/does-not-exist-tmnf")))

    def test_session_active_sees_a_held_wine_server_lock(self):
        # Managed paths must sit below home or /private/tmp.
        with tempfile.TemporaryDirectory(dir="/private/tmp") as directory:
            root = Path(directory).resolve()
            prefix = root / "prefix"
            prefix.mkdir(mode=0o755)
            info = prefix.lstat()
            user_dir = root / f".wine-{os.getuid()}"
            lock_dir = user_dir / f"server-{info.st_dev:x}-{info.st_ino:x}"
            for private in (user_dir, lock_dir):
                private.mkdir(mode=0o700)
            lock = lock_dir / "lock"
            lock.touch(mode=0o600)
            with mock.patch.object(state.operation_guard, "WINE_SERVER_ROOT", root):
                self.assertFalse(state.session_active(prefix))
                code = (
                    "import fcntl,sys,time;f=open(sys.argv[1],'r+b');"
                    "fcntl.lockf(f,fcntl.LOCK_EX,1,0,0);print('ok',flush=True);time.sleep(30)"
                )
                child = subprocess.Popen(
                    ["/usr/bin/python3", "-c", code, str(lock)], stdout=subprocess.PIPE, text=True
                )
                try:
                    self.assertEqual(child.stdout.readline().strip(), "ok")
                    self.assertTrue(state.session_active(prefix))
                finally:
                    child.kill()
                    child.wait()
                self.assertFalse(state.session_active(prefix))

    def test_new_actions_dispatch_to_the_cli(self):
        cases = {
            "doctor": ["doctor"],
            "diagnostics": ["diagnostics"],
            "stop": ["stop"],
            "uninstall": ["uninstall", "--yes"],
        }
        for action, extra in cases.items():
            with (
                self.subTest(action=action),
                mock.patch.object(hub_run, "available_action_ids", return_value={action}),
                mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
                self.assertRaises(KeyboardInterrupt),
            ):
                hub_run.run("tmnf", action, None)
            command = execve.call_args.args[1]
            self.assertTrue(command[1].endswith("src/shell/cli/trackmania-mac"))
            self.assertEqual(command[2:], extra)

    def write_launcher(self, title_id, lines):
        launcher = Path(os.environ["HOME"]) / "Library/TrackManiaMacOS/launchers" / title_id
        (launcher / "config").mkdir(parents=True)
        (launcher / ".trackmania-mac-launcher").touch()
        settings = {"TITLE": title_id, **lines}
        (launcher / "config/installation.sh").write_text(
            "".join(
                f'if test -z "${{TRACKMANIA_MAC_{key}:-}}"; then export TRACKMANIA_MAC_{key}={value}; fi\n'
                for key, value in settings.items()
            )
        )
        return launcher

    def test_launch_options_read_the_installed_launcher(self):
        tmnf = registry.get("tmnf")
        self.assertIsNone(snapshot.title_payload(tmnf)["launchOptions"])
        launcher = self.write_launcher("tmnf", {"WINDOW_SIZE": "1280x720", "AUDIO": "off"})
        self.assertEqual(
            snapshot.title_payload(tmnf)["launchOptions"],
            {
                "windowSize": "1280x720",
                "audio": "off",
                "x87": "on",
                "renderer": "d9vk",
                "resolution": "game",
                "frameRate": "game",
                "editable": True,
                "reason": None,
                "resolutionSupported": True,
                "presetsReady": False,
            },
        )
        config = launcher / "config/installation.sh"
        config.write_text(config.read_text().replace("AUDIO=off", "AUDIO=loud"))
        options = snapshot.title_payload(tmnf)["launchOptions"]
        self.assertEqual((options["audio"], options["editable"]), ("on", True))
        self.assertIn("audio", options["reason"])
        with config.open("a") as stream:
            stream.write("echo surprise\n")
        options = snapshot.title_payload(tmnf)["launchOptions"]
        self.assertFalse(options["editable"])
        self.assertTrue(options["reason"])
        (launcher / ".trackmania-mac-launcher").unlink()
        config.write_text(config.read_text().replace("echo surprise\n", ""))
        self.assertFalse(snapshot.title_payload(tmnf)["launchOptions"]["editable"])

    def test_display_presets_follow_the_launcher_and_the_settings_file(self):
        tmnf = registry.get("tmnf")
        launcher = self.write_launcher("tmnf", {"RESOLUTION": "retina", "FRAME_RATE": "60"})
        options = snapshot.title_payload(tmnf)["launchOptions"]
        self.assertEqual((options["resolution"], options["frameRate"]), ("retina", "60"))
        self.assertEqual((options["resolutionSupported"], options["presetsReady"]), (True, False))
        module = launcher / snapshot.PRESETS_MODULE
        module.parent.mkdir(parents=True)
        module.touch()
        self.assertTrue(snapshot.title_payload(tmnf)["launchOptions"]["presetsReady"])
        # A settings file the game wrote compressed cannot be changed.
        paths = hub_paths.compute(tmnf)
        config = paths.userdata / tmnf.user_subdir / "Config" / "Default.SystemConfig.Gbx"
        config.parent.mkdir(parents=True)
        config.write_bytes(b"GBX\x06\x00BUCR" + bytes(16))
        self.assertFalse(snapshot.title_payload(tmnf)["launchOptions"]["resolutionSupported"])
        config.write_bytes(b"GBX\x06\x00BUUR" + bytes(16))
        self.assertTrue(snapshot.title_payload(tmnf)["launchOptions"]["resolutionSupported"])
        (launcher / "config/installation.sh").write_text(
            (launcher / "config/installation.sh").read_text().replace("=60;", "=120;")
        )
        options = snapshot.title_payload(tmnf)["launchOptions"]
        self.assertEqual(options["frameRate"], "game")
        self.assertIn("frameRate", options["reason"])
        self.write_launcher("tm-turbo", {})
        options = snapshot.title_payload(registry.get("tm-turbo"))["launchOptions"]
        self.assertFalse(options["resolutionSupported"])

    def test_the_snapshot_lists_controllers_and_survives_their_failure(self):
        devices = {
            "devices": [{"name": "Pad", "vendorId": 1, "productId": 2, "transport": "USB"}],
            "error": None,
        }
        with mock.patch.object(snapshot.controllers, "payload", return_value=devices):
            self.assertEqual(snapshot.snapshot()["controllers"], devices)
        with mock.patch.object(
            snapshot.controllers.subprocess, "run", side_effect=OSError("no ioreg")
        ):
            self.assertEqual(
                snapshot.snapshot()["controllers"], {"devices": [], "error": "no ioreg"}
            )

    def write_apps(self, title_id, base=None):
        """Our Game app wrapper of TITLE_ID in the apps folder, and the Settings app an
        earlier release installed beside it, named after BASE if given."""
        title = registry.get(title_id)
        apps = Path(os.environ["TRACKMANIA_MAC_APPS_DIR"])
        if base is None:
            names = (title.app_name, title.legacy_settings_app_name)
        else:
            names = (f"{base}.app", f"{base} Settings.app")
        for name, identifier in zip(
            names, (title.bundle_id_game, title.legacy_bundle_ids_settings[0]), strict=False
        ):
            contents = apps / name / "Contents"
            (contents / "MacOS").mkdir(parents=True)
            (contents / ".trackmania-mac-app").touch()
            with (contents / "Info.plist").open("wb") as stream:
                plistlib.dump(
                    {"CFBundleIdentifier": identifier, "CFBundleExecutable": "TrackManiaMac"},
                    stream,
                )
            (contents / "MacOS/TrackManiaMac").write_text("#!/bin/bash\n")
            (contents / "MacOS/TrackManiaMac").chmod(0o755)
        write_launcher_python(Path(os.environ["HOME"]), title_id)
        return [apps / name for name in names]

    def test_app_names_follow_the_installed_apps_and_launcher(self):
        apps = Path(os.environ["HOME"]) / "Applications"
        tmu = registry.get("tmu")
        with mock.patch.dict(os.environ, TRACKMANIA_MAC_APPS_DIR=str(apps)):
            self.assertIsNone(snapshot.title_payload(tmu)["appNames"])
            self.write_apps("tmu")
            self.write_launcher("tmu", {})
            payload = snapshot.title_payload(tmu)
            self.assertEqual(
                payload["appNames"],
                {
                    "name": "TrackMania United Forever",
                    "default": "TrackMania United Forever",
                    "custom": False,
                    "game": "TrackMania United Forever.app",
                    "editable": True,
                    "reason": None,
                },
            )
            # A launcher this hub did not install: shown, not editable.
            launcher = Path(os.environ["HOME"]) / "Library/TrackManiaMacOS/launchers/tmu"
            (launcher / ".trackmania-mac-launcher").unlink()
            names = snapshot.title_payload(tmu)["appNames"]
            self.assertFalse(names["editable"])
            self.assertIn("not installed by this hub", names["reason"])
            (launcher / ".trackmania-mac-launcher").touch()

            # Custom names: the apps, the probes and the removal follow the file.
            shutil.rmtree(apps)
            game, settings = self.write_apps("tmu", base="TMU")
            root = Path(os.environ["HOME"]) / "Library/TrackManiaMacOS/games/tmu"
            root.mkdir(parents=True)
            (root / "app-name").write_text("TMU\n")
            payload = snapshot.title_payload(tmu)
            self.assertEqual(payload["apps"], {"game": str(game)})
            self.assertTrue(payload["state"]["gameApp"]["ready"])
            self.assertEqual(payload["launcher"], {"label": "Open Launcher"})
            self.assertEqual(
                (payload["appNames"]["name"], payload["appNames"]["custom"]), ("TMU", True)
            )
            self.assertEqual(payload["appNames"]["game"], "TMU.app")
            self.assertNotIn("settings", payload["appNames"])
            removal = {item["kind"]: item["path"] for item in payload["removal"]["items"]}
            self.assertEqual(removal["game-app"], str(game))
            # An earlier release's Settings app is still removed by an uninstall.
            self.assertEqual(removal["settings-app"], str(settings))

            # A name file that is not valid: the registry names apply again.
            (root / "app-name").write_text("bad/name\n")
            payload = snapshot.title_payload(tmu)
            self.assertIsNone(payload["appNames"])
            self.assertEqual(payload["apps"]["game"], str(apps / tmu.app_name))
            shutil.rmtree(apps)
            self.write_apps("tmu")
            names = snapshot.title_payload(tmu)["appNames"]
            self.assertEqual((names["custom"], names["editable"]), (True, True))
            self.assertIn("Reset it", names["reason"])
            # Without the launcher's settings the apps cannot be renamed.
            shutil.rmtree(launcher / "config")
            (launcher / ".trackmania-mac-launcher").unlink()
            names = snapshot.title_payload(tmu)["appNames"]
            self.assertFalse(names["editable"])
            # Without the launcher at all the apps cannot start: they need
            # installing again, so they have no names to change.
            shutil.rmtree(launcher)
            self.assertIsNone(snapshot.title_payload(tmu)["appNames"])

    def test_rename_apps_runs_the_rename_command(self):
        apps = Path(os.environ["HOME"]) / "Applications"
        with mock.patch.dict(os.environ, TRACKMANIA_MAC_APPS_DIR=str(apps)):
            self.write_apps("tmu")
            self.write_launcher("tmu", {})
            for arguments, expected in (
                ({"app_name": "-My game"}, ["rename-apps", "--name=-My game"]),
                ({"reset_app_name": True}, ["rename-apps", "--reset"]),
            ):
                with (
                    self.subTest(arguments=arguments),
                    mock.patch.object(
                        hub_run.os, "execve", side_effect=KeyboardInterrupt
                    ) as execve,
                    self.assertRaises(KeyboardInterrupt),
                ):
                    hub_run.run("tmu", "rename-apps", None, **arguments)
                command, env = execve.call_args.args[1], execve.call_args.args[2]
                self.assertTrue(command[1].endswith("src/shell/cli/trackmania-mac"))
                self.assertEqual(command[2:], expected)
                self.assertEqual(env["TRACKMANIA_MAC_TITLE"], "tmu")

    def test_rename_apps_flags_are_checked(self):
        apps = Path(os.environ["HOME"]) / "Applications"
        with mock.patch.dict(os.environ, TRACKMANIA_MAC_APPS_DIR=str(apps)):
            self.write_apps("tmu")
            self.write_launcher("tmu", {})
            broken = self.write_launcher("tm-canyon", {})
            self.write_apps("tm-canyon")
            (broken / ".trackmania-mac-launcher").unlink()
            cases = [
                ("tmu", "doctor", {"app_name": "X"}, "does not accept --app-name"),
                ("tmu", "install-apps", {"reset_app_name": True}, "does not accept --app-name"),
                ("tmu", "rename-apps", {}, "exactly one"),
                ("tmu", "rename-apps", {"app_name": "X", "reset_app_name": True}, "exactly one"),
                ("tmu", "rename-apps", {"app_name": "X.app"}, "Leave out .app"),
                ("tmnf", "rename-apps", {"app_name": "X"}, "no installed apps"),
                ("tm-canyon", "rename-apps", {"app_name": "X"}, "not installed by this hub"),
            ]
            for title_id, action, arguments, message in cases:
                with (
                    self.subTest(title=title_id, action=action, arguments=arguments),
                    mock.patch.object(hub_run, "available_action_ids", return_value={action}),
                    mock.patch.object(hub_run.os, "execve") as execve,
                    mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
                    self.assertRaises(SystemExit) as raised,
                ):
                    hub_run.run(title_id, action, None, **arguments)
                execve.assert_not_called()
                self.assertEqual(raised.exception.code, 1)
                self.assertTrue(stderr.getvalue().startswith("error: "), stderr.getvalue())
                self.assertIn(message, stderr.getvalue())

    def open_launcher(self, title_id="tmu", **arguments):
        """`hub run TITLE launcher` with Popen replaced: (Popen mock, exit code, stdout, stderr)."""
        with (
            mock.patch.object(hub_run.subprocess, "Popen") as popen,
            mock.patch.object(hub_run.os, "execve") as execve,
            mock.patch("sys.stdout", new_callable=io.StringIO) as stdout,
            mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
            self.assertRaises(SystemExit) as raised,
        ):
            hub_run.run(title_id, "launcher", None, **arguments)
        execve.assert_not_called()
        return popen, raised.exception.code, stdout.getvalue(), stderr.getvalue()

    def test_launcher_starts_the_installed_launchers_configure_detached(self):
        home = Path(os.environ["HOME"])
        apps = home / "Applications"
        with mock.patch.dict(
            os.environ,
            TRACKMANIA_MAC_APPS_DIR=str(apps),
            TRACKMANIA_MAC_OPERATION_FD="9",
            TRACKMANIA_MAC_APP_OPERATION_FD="8",
            TRACKMANIA_MAC_ROOT="/elsewhere",
            TRACKMANIA_MAC_TITLE_GAME_EXE="Other.exe",
            PYTHONPATH="/hub/src/python",
            PYTHONHOME="/hub/python",
        ):
            self.write_apps("tmu")
            launcher = self.write_launcher("tmu", {})
            popen, code, stdout, _ = self.open_launcher()
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "Opening Launcher.\n")
        command = popen.call_args.args[0]
        log = home / "Library/TrackManiaMacOS/logs/tmu-configure.log"
        self.assertEqual(
            command,
            [
                str(launcher / "python/bin/python3"),
                "-m",
                "trackmania_mac.app.launch",
                "--alert",
                str(launcher / "src/shell/cli/trackmania-mac"),
                "configure",
                str(log),
            ],
        )
        options = popen.call_args.kwargs
        self.assertEqual(options["cwd"], "/")
        self.assertTrue(options["start_new_session"])
        self.assertTrue(options["close_fds"])
        for stream in ("stdin", "stdout", "stderr"):
            self.assertEqual(options[stream], subprocess.DEVNULL)
        env = options["env"]
        self.assertEqual(env["TRACKMANIA_MAC_TITLE"], "tmu")
        self.assertEqual(env["PYTHONPATH"], str(launcher / "src/python"))
        for name in (
            "TRACKMANIA_MAC_OPERATION_FD",
            "TRACKMANIA_MAC_APP_OPERATION_FD",
            "TRACKMANIA_MAC_ROOT",
            "TRACKMANIA_MAC_TITLE_GAME_EXE",
            "PYTHONHOME",
        ):
            self.assertNotIn(name, env)
        self.assertEqual(env["TRACKMANIA_MAC_APPS_DIR"], str(apps))

    def test_launcher_names_ubisoft_connect_for_a_connect_title(self):
        with mock.patch("trackmania_mac.hub.paths.local_runtime_fallback", return_value=None):
            self.write_apps("tm-2020")
            self.write_launcher("tm-2020", {})
            popen, code, stdout, _ = self.open_launcher("tm-2020")
        self.assertEqual((code, stdout), (0, "Opening Ubisoft Connect.\n"))
        self.assertEqual(popen.call_args.args[0][-2], "configure")

    def test_an_open_launcher_is_left_as_it_is(self):
        self.write_apps("tmu")
        self.write_launcher("tmu", {})
        lock = Path(os.environ["HOME"]) / "Library/TrackManiaMacOS/logs/tmu-configure.log.lock"
        lock.parent.mkdir(parents=True)
        with lock.open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            popen, code, stdout, _ = self.open_launcher()
        popen.assert_not_called()
        self.assertEqual((code, stdout), (0, "Launcher is already open.\n"))
        # Free again: it opens.
        popen, code, _, _ = self.open_launcher()
        popen.assert_called_once()

    def test_launcher_needs_the_installed_app_and_takes_no_flags(self):
        popen, code, _, stderr = self.open_launcher()
        popen.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("Install the TrackMania United Forever app first", stderr)
        self.write_apps("tmu")
        self.write_launcher("tmu", {})
        source = Path(os.environ["HOME"])
        for arguments, message in (
            ({"source": str(source)}, "does not accept --source"),
            ({"runtime": "download"}, "does not accept --runtime"),
            ({"include_saves": True}, "does not accept --include-saves"),
            ({"launch_options": {"--audio": "on"}}, "does not accept --window-size"),
            ({"app_name": "X"}, "does not accept --app-name"),
            ({"track_pack": "on"}, "does not accept --track-pack"),
            ({"openplanet": "on"}, "does not accept --openplanet"),
        ):
            with self.subTest(arguments=arguments):
                with (
                    mock.patch.object(hub_run.subprocess, "Popen") as popen,
                    mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
                    self.assertRaises(SystemExit) as raised,
                ):
                    source_argument = arguments.pop("source", None)
                    hub_run.run("tmu", "launcher", source_argument, **arguments)
                popen.assert_not_called()
                self.assertEqual(raised.exception.code, 1)
                self.assertIn(message, stderr.getvalue())

    def test_launcher_waits_for_files_of_an_earlier_release(self):
        self.write_apps("tmu")
        self.write_launcher("tmu", {})
        (Path(os.environ["HOME"]) / "Library/Logs/TMNF").mkdir(parents=True)
        popen, code, _, stderr = self.open_launcher()
        popen.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("earlier release", stderr)

    def test_set_defaults_runs_the_defaults_command(self):
        self.write_launcher("tmnf", {})
        with (
            mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
            self.assertRaises(KeyboardInterrupt),
        ):
            hub_run.run(
                "tmnf",
                "set-defaults",
                None,
                launch_options={"--audio": "off", "--window-size": "1280x720", "--x87": None},
            )
        command, env = execve.call_args.args[1], execve.call_args.args[2]
        self.assertTrue(command[1].endswith("src/shell/cli/trackmania-mac"))
        self.assertEqual(command[2:], ["defaults", "--window-size", "1280x720", "--audio", "off"])
        self.assertEqual(env["TRACKMANIA_MAC_TITLE"], "tmnf")

    def test_set_defaults_is_refused_without_flags_apps_or_a_readable_config(self):
        cases = [("tmnf", {}), ("tmu", {"--audio": "off"})]  # tmu has no launcher
        self.write_launcher("tmnf", {})
        broken = self.write_launcher("tm-canyon", {})
        with (broken / "config/installation.sh").open("a") as stream:
            stream.write("echo surprise\n")
        cases.append(("tm-canyon", {"--x87": "off"}))
        for title_id, options in cases:
            with (
                self.subTest(title=title_id, options=options),
                mock.patch.object(hub_run.os, "execve") as execve,
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
                self.assertRaises(SystemExit) as raised,
            ):
                hub_run.run(title_id, "set-defaults", None, launch_options=options)
            execve.assert_not_called()
            self.assertEqual(raised.exception.code, 1)
            self.assertTrue(stderr.getvalue().startswith("error: "), stderr.getvalue())

    def test_display_presets_need_a_launcher_that_applies_them(self):
        launcher = self.write_launcher("tmnf", {})
        self.write_launcher("tm-turbo", {})
        refused = [
            ("tmnf", {"--frame-rate": "60"}, "Update the"),
            ("tmnf", {"--resolution": "native"}, "Update the"),
        ]
        for title_id, options, message in refused:
            with (
                self.subTest(title=title_id, options=options),
                mock.patch.object(hub_run.os, "execve") as execve,
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
                self.assertRaises(SystemExit),
            ):
                hub_run.run(title_id, "set-defaults", None, launch_options=options)
            execve.assert_not_called()
            self.assertIn(message, stderr.getvalue())
        for title_id in ("tmnf", "tm-turbo"):
            module = Path(os.environ["HOME"]) / "Library/TrackManiaMacOS/launchers" / title_id
            (module / snapshot.PRESETS_MODULE).parent.mkdir(parents=True)
            (module / snapshot.PRESETS_MODULE).touch()
        with (
            mock.patch.object(hub_run.os, "execve") as execve,
            mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
            self.assertRaises(SystemExit),
        ):
            hub_run.run("tm-turbo", "set-defaults", None, launch_options={"--resolution": "native"})
        execve.assert_not_called()
        self.assertIn("cannot change the resolution", stderr.getvalue())
        with (
            mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
            self.assertRaises(KeyboardInterrupt),
        ):
            hub_run.run(
                "tmnf",
                "set-defaults",
                None,
                launch_options={"--resolution": "retina", "--frame-rate": "display"},
            )
        self.assertEqual(
            execve.call_args.args[1][2:],
            ["defaults", "--resolution", "retina", "--frame-rate", "display"],
        )
        self.assertTrue(launcher.is_dir())

    def test_launch_flags_only_reach_set_defaults(self):
        for action in ("install", "doctor", "uninstall"):
            with (
                self.subTest(action=action),
                mock.patch.object(hub_run, "available_action_ids", return_value={action}),
                mock.patch.object(hub_run.os, "execve") as execve,
                self.assertRaises(SystemExit),
            ):
                hub_run.run("tmnf", action, None, launch_options={"--audio": "off"})
            execve.assert_not_called()

    def test_clean_runs_the_cli_without_title_overrides(self):
        environment = {"TRACKMANIA_MAC_ROOT": "/x", "TRACKMANIA_MAC_TITLE": "tmu"}
        with (
            mock.patch.dict(os.environ, environment),
            mock.patch.object(hub_run.os, "execve", side_effect=KeyboardInterrupt) as execve,
            self.assertRaises(KeyboardInterrupt),
        ):
            hub_run.clean("downloads")
        command, env = execve.call_args.args[1], execve.call_args.args[2]
        self.assertTrue(command[1].endswith("src/shell/cli/trackmania-mac"))
        self.assertEqual(command[2:], ["clean", "downloads"])
        self.assertNotIn("TRACKMANIA_MAC_ROOT", env)
        self.assertNotIn("TRACKMANIA_MAC_TITLE", env)

    def test_clean_refuses_unknown_kinds_and_waits_for_the_migration(self):
        with (
            mock.patch.object(hub_run.os, "execve") as execve,
            mock.patch("sys.stderr", new_callable=io.StringIO),
            self.assertRaises(SystemExit),
        ):
            hub_run.clean("everything")
        execve.assert_not_called()
        (Path(os.environ["HOME"]) / "Library/Logs/TMNF").mkdir(parents=True)
        with (
            mock.patch.object(hub_run.os, "execve") as execve,
            mock.patch("sys.stderr", new_callable=io.StringIO),
            self.assertRaises(SystemExit),
        ):
            hub_run.clean("logs")
        execve.assert_not_called()

    def test_hub_clean_and_set_defaults_end_to_end(self):
        home = Path(os.environ["HOME"])
        logs = home / "Library/TrackManiaMacOS/logs"
        logs.mkdir(parents=True)
        (logs / "play.log").write_text("log")
        result = self.run_hub("clean", "logs", home=home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Removed {logs.resolve() / 'play.log'}", result.stdout)
        self.assertTrue((logs / "play.log.lock").exists())
        result = self.run_hub("clean", "bogus", home=home)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.startswith("error: "), result.stderr)
        result = self.run_hub("run", "tmnf", "set-defaults", "--audio", "off", home=home)
        self.assertEqual(result.returncode, 1)
        self.assertIn("error: ", result.stderr)

    def test_redact_home_and_username(self):
        text = "/Users/alice/Games and alice here, malice and alice_x stay; ~/x"
        out = diagnostics.redact(text, "/Users/alice", "alice")
        self.assertNotIn("/Users/alice", out)
        self.assertIn("~/Games", out)
        self.assertIn("<user> here", out)
        self.assertIn("malice", out)
        self.assertIn("alice_x", out)

    def test_diagnostics_zip_contents_are_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve() / "alice"
            logs = home / "Library/TrackManiaMacOS/logs"
            logs.mkdir(parents=True)
            (logs / "tmu-configure.log").write_text(f"line from {home} by alice\n")
            (logs / "tmu-install.log").write_text(f"install failed for alice at {home}\n")
            # Only the logs the title's apps write count, not their backups or other files.
            for name in ("tmu-play.log.1", "tmu-other.log", "play.log"):
                (logs / name).write_text("not this title's log")
            (logs / "tmu-play.log").write_text(
                "x" * (diagnostics.LOG_TAIL_BYTES + 100) + f"END {home}"
            )
            with (
                mock.patch.dict(os.environ, {"HOME": str(home), "TRACKMANIA_MAC_TITLE": "tmu"}),
                mock.patch.object(diagnostics.getpass, "getuser", return_value="alice"),
            ):
                with mock.patch.object(diagnostics, "_run", self._fake_run):
                    target = diagnostics.build("tmu", doctor_output=f"doctor says {home}\n").path
            self.assertEqual(target.parent, logs)
            self.assertRegex(target.name, r"^diagnostics-tmu-\d{8}-\d{6}\.zip$")
            with zipfile.ZipFile(target) as archive:
                names = set(archive.namelist())
                self.assertTrue({"summary.txt", "doctor.txt", "snapshot.json"} <= names)
                self.assertEqual(
                    {n for n in names if n.startswith("logs/")},
                    {"logs/tmu-play.log", "logs/tmu-configure.log", "logs/tmu-install.log"},
                )
                for name in names:
                    body = archive.read(name).decode()
                    self.assertNotIn(str(home), body, name)
                    self.assertNotIn("alice", body, name)
                self.assertLessEqual(
                    len(archive.read("logs/tmu-play.log")), diagnostics.LOG_TAIL_BYTES + 100
                )
                self.assertTrue(archive.read("logs/tmu-play.log").decode().endswith("END ~"))
                self.assertEqual(json.loads(archive.read("snapshot.json"))["id"], "tmu")

    SERIAL = "C02ZZ1234ABC"

    @staticmethod
    def _fake_run(command, timeout=20):
        if command[0] == "/usr/bin/sw_vers" and "-productVersion" in command:
            return "15.1\n"
        if command[0] == "/usr/bin/sw_vers" and "-buildVersion" in command:
            return "24B83\n"
        return {
            "/usr/sbin/sysctl": "Apple M1 Pro\n",
            "/usr/sbin/ioreg": f'  | "IOPlatformSerialNumber" = "{HubBackendTests.SERIAL}"\n',
            "/usr/bin/uname": "arm64\n",
        }.get(command[0], "")

    def _build_report(self, doctor_output, home_name="alice"):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name).resolve() / home_name
        (home / "Library/TrackManiaMacOS/logs").mkdir(parents=True)
        with (
            mock.patch.dict(os.environ, {"HOME": str(home), "TRACKMANIA_MAC_TITLE": "tmu"}),
            mock.patch.object(diagnostics.getpass, "getuser", return_value=home_name),
            mock.patch.object(diagnostics, "_run", self._fake_run),
        ):
            return home, diagnostics.build(
                "tmu", doctor_output=doctor_output.replace("@HOME", str(home))
            )

    def test_diagnostics_never_carry_a_registered_key(self):
        # The zip holds the summary, doctor output, snapshot and log tails; no
        # game-folder file, so neither kind of stored key can reach it.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name).resolve() / "alice"
        (home / "Library/TrackManiaMacOS/logs").mkdir(parents=True)
        nadeo_key = "TEST-NADEO-INSTALLKEY-0000"
        pkey = b"TEST-PKEY-0000"
        games = home / "Library/TrackManiaMacOS/games"
        sunrise = games / "tm-sunrise-extreme/prefix/drive_c/Program Files (x86)/TrackMania Sunrise"
        united = games / "tmu/prefix/drive_c/Program Files (x86)/TmUnitedForever"
        for folder, exe in ((sunrise, "TmSunrise.exe"), (united, "TmForever.exe")):
            folder.mkdir(parents=True)
            (folder / exe).touch()
        (sunrise / "Default.SystemConfig.Gbx").write_bytes(sunrise_system_config(FAKE_SUNRISE_KEY))
        (united / "Nadeo.ini").write_text(f"[TmForever]\nInstallKey={nadeo_key}\n")
        config = home / "Library/TrackManiaMacOS/saves/tmu/TrackMania/Config"
        config.mkdir(parents=True)
        (config / "pkey.dat").write_bytes(pkey)
        for title_id in ("tm-sunrise-extreme", "tmu"):
            with (
                self.subTest(title=title_id),
                mock.patch.dict(os.environ, {"HOME": str(home), "TRACKMANIA_MAC_TITLE": title_id}),
                mock.patch.object(diagnostics.getpass, "getuser", return_value="alice"),
                mock.patch.object(diagnostics, "_run", self._fake_run),
            ):
                report = diagnostics.build(title_id, doctor_output="Result: ready to play\n")
                with zipfile.ZipFile(report.path) as archive:
                    snapshot_json = json.loads(archive.read("snapshot.json"))
                    self.assertTrue(snapshot_json["state"]["cdKey"]["ready"])
                    for name in archive.namelist():
                        body = archive.read(name)
                        for secret in (FAKE_SUNRISE_KEY.encode(), nadeo_key.encode(), pkey):
                            self.assertNotIn(secret, body, name)
                self.assertNotIn(FAKE_SUNRISE_KEY, urllib.parse.unquote(report.form_url))

    def test_diagnostics_form_url_fields(self):
        doctor = "ok: fine\nwarning: gpu slow\nerror: no wine\nResult: 1 problem\n\n(doctor exit status 1)\n"
        _home, report = self._build_report(doctor)
        url = report.form_url
        self.assertTrue(
            url.startswith(diagnostics.ISSUE_FORM + "?template=bug_report.yml&version=")
        )
        self.assertNotIn("\n", url)
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        self.assertEqual(list(query), ["template", "version", "runtime", "system", "doctor"])
        self.assertEqual(query["runtime"], ["apps not installed"])
        self.assertEqual(query["system"], ["macOS 15.1 (24B83), Apple M1 Pro"])
        self.assertEqual(
            query["doctor"][0].split("\n"),
            [
                "Title: tmu (TrackMania United Forever)",
                "warning: gpu slow",
                "error: no wine",
                "Result: 1 problem",
                "(doctor exit status 1)",
            ],
        )

    def test_diagnostics_form_and_zip_hide_home_user_and_serial(self):
        home, report = self._build_report(f"warning: @HOME/x alice {self.SERIAL}\n")
        for text in (report.form_url, urllib.parse.unquote(report.form_url)):
            self.assertNotIn(str(home), text)
            self.assertNotIn("alice", text)
            self.assertNotIn(self.SERIAL, text)
        self.assertIn("%3Cserial%3E", report.form_url)
        with zipfile.ZipFile(report.path) as archive:
            for name in archive.namelist():
                body = archive.read(name).decode()
                self.assertNotIn(self.SERIAL, body, name)
                self.assertNotIn("alice", body, name)
            self.assertIn("<serial>", archive.read("doctor.txt").decode())
            self.assertIn("Chip: Apple M1 Pro", archive.read("summary.txt").decode())
            self.assertIn("Runtime: apps not installed", archive.read("summary.txt").decode())

    def test_diagnostics_form_url_is_trimmed_to_the_limit(self):
        doctor = "".join(f"warning: {'w' * 150} {index}\n" for index in range(40))
        with mock.patch.object(diagnostics, "FORM_LINE_COUNT", 100):
            _home, report = self._build_report(doctor)
        self.assertLessEqual(len(report.form_url), diagnostics.FORM_URL_LIMIT)
        lines = urllib.parse.parse_qs(urllib.parse.urlsplit(report.form_url).query)["doctor"][
            0
        ].split("\n")
        self.assertTrue(lines[0].startswith("Title: tmu"))
        self.assertEqual(lines[-1], diagnostics.MORE_NOTE)
        self.assertGreater(len(lines), 2)

    def test_diagnostics_logs_are_per_title(self):
        with tempfile.TemporaryDirectory() as directory:
            logs = Path(directory)
            names = ["play.log", "configure.log", "tmu-play.log", "tmu-configure.log", "other.log"]
            for index, name in enumerate(names):
                (logs / name).write_text("x")
                os.utime(logs / name, (1000 + index, 1000 + index))

            def found(title):
                return sorted(p.name for p in diagnostics._recent_logs(logs, title))

            self.assertEqual(found("tmnf"), ["configure.log", "play.log"])
            self.assertEqual(found("tmu"), ["tmu-configure.log", "tmu-play.log"])
            self.assertEqual(found("tm-canyon"), [])

    def test_doctor_timeout_signals_the_process_group_and_waits_for_guard_grace(self):
        # Fake doctor: a shell that forks a child, ignores nothing, and sleeps.
        script = (
            "import os, signal, subprocess, sys, time\n"
            "pidfile = sys.argv[1]\n"
            "child = subprocess.Popen(['sleep', '60'])\n"
            "open(pidfile, 'w').write(str(child.pid))\n"
            "signal.signal(signal.SIGTERM, lambda *a: (time.sleep(0.3), sys.exit(143)))\n"
            "time.sleep(60)\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            pidfile = Path(directory) / "child.pid"
            real_popen = subprocess.Popen

            def fake_popen(command, **kwargs):
                self.assertTrue(kwargs.get("start_new_session"))
                # The doctor command must name the CLI that exists.
                self.assertTrue(Path(command[1]).is_file(), command)
                return real_popen([sys.executable, "-c", script, str(pidfile)], **kwargs)

            waits = []
            real_stop = diagnostics._stop_group

            def recording_stop(child):
                waits.append(child.pid)
                real_stop(child)

            with (
                mock.patch.object(diagnostics.subprocess, "Popen", fake_popen),
                mock.patch.object(diagnostics, "DOCTOR_TIMEOUT", 1),
                mock.patch.object(diagnostics, "_stop_group", recording_stop),
            ):
                output = diagnostics._doctor("tmnf")
            self.assertIn("timed out", output)
            self.assertEqual(len(waits), 1)
            grandchild = int(pidfile.read_text())
            deadline = time.monotonic() + SUBPROCESS_TIMEOUT
            while time.monotonic() < deadline:
                try:
                    os.kill(grandchild, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                os.kill(grandchild, signal.SIGKILL)
                self.fail("the doctor's child survived the timeout")

    def test_doctor_timeout_escalation_outlasts_guard_grace(self):
        # A child that ignores SIGTERM must get at least INTERRUPT_GRACE before SIGKILL.
        child = mock.Mock(pid=4242)
        child.wait.side_effect = [subprocess.TimeoutExpired("x", 1), None]
        with mock.patch.object(diagnostics.os, "killpg") as killpg:
            diagnostics._stop_group(child)
        self.assertEqual(
            [call.args for call in killpg.call_args_list],
            [(4242, signal.SIGTERM), (4242, signal.SIGKILL)],
        )
        self.assertGreater(
            child.wait.call_args_list[0].kwargs["timeout"],
            diagnostics.operation_guard.INTERRUPT_GRACE,
        )

    def test_prefix_with_initializing_marker_is_not_ready(self):
        title = registry.get("tmnf")
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            (prefix / ".trackmania-mac-prefix").write_text(title.prefix_marker)
            (prefix / "system.reg").write_text("")
            self.assertTrue(state._prefix_ready(title, prefix).ready)
            (prefix / ".trackmania-mac-initializing").touch()
            probe = state._prefix_ready(title, prefix)
            self.assertFalse(probe.ready)
            self.assertIn("run install again", probe.note)
            # Legacy tmnf prefix (empty marker) is covered by the same check.
            (prefix / ".trackmania-mac-prefix").write_text("")
            self.assertFalse(state._prefix_ready(title, prefix).ready)


if __name__ == "__main__":
    unittest.main()
