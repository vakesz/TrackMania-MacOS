import json
import os
import plistlib
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

from trackmania_mac.guard import operation_guard as guard
from trackmania_mac.hub import registry
from trackmania_mac.install import version as project_version
from hang_guard import SUBPROCESS_TIMEOUT
from helpers import wait_for


ROOT = Path(__file__).resolve().parents[1]


class AppInstallTests(unittest.TestCase):
    """Every test starts from one installed app.

    Installing takes seconds and always gives the same files, so the class
    installs once and each test gets a fresh copy at the same path.
    """

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-app-", dir="/private/tmp")
        cls.addClassCleanup(temporary.cleanup)
        cls.home = Path(temporary.name) / "home"
        cls.installed = Path(temporary.name) / "installed"

    def setUp(self):
        self.project = self.home / "current project"
        tools = self.home / "tools"
        self.prefix = self.home / "prefix"
        self.launcher = self.home / "launcher"
        self.app = self.home / "apps/Game.app"
        # Where an earlier release put Nations Forever's Settings app: beside the Game app.
        self.settings = self.home / "apps/TrackMania Settings.app"
        self.env = dict(
            HOME=str(self.home),
            PATH=str(tools) + ":" + os.environ["PATH"],
            PYTHONDONTWRITEBYTECODE="1",
            TRACKMANIA_MAC_ROOT=str(self.home / "game"),
            TRACKMANIA_MAC_PREFIX=str(self.prefix),
            TRACKMANIA_MAC_RUNTIME=str(self.home / "runtime"),
            TRACKMANIA_MAC_SUPPORT=str(self.home / "support"),
            TRACKMANIA_MAC_CACHE=str(self.home / "cache"),
            TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"),
            TRACKMANIA_MAC_LAUNCHER=str(self.launcher),
            TRACKMANIA_MAC_APP=str(self.app),
            TRACKMANIA_MAC_APPS_DIR=str(self.home / "apps"),
            TRACKMANIA_MAC_X87="off",
        )
        self.game_exe = self.prefix / "drive_c/Program Files (x86)/TmNationsForever/TmForever.exe"
        self.cli = ["/bin/bash", str(self.project / "src/shell/cli/trackmania-mac"), "app"]
        self.addCleanup(shutil.rmtree, self.home)
        if not self.installed.exists():
            self.install(tools)
            shutil.copytree(self.home, self.installed, symlinks=True)
        else:
            shutil.copytree(self.installed, self.home, symlinks=True)
        self.before = self.snapshot()

    def install(self, tools):
        self.project.mkdir(parents=True)
        for name in ("src", "config"):
            shutil.copytree(ROOT / name, self.project / name)
        shutil.copy2(ROOT / "pyproject.toml", self.project / "pyproject.toml")
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        self.game_exe.parent.mkdir(parents=True)
        self.game_exe.write_bytes(b"MZ")
        result = self.run_app()
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.app / "keep").write_text("old game content")

    def run_app(self, **overrides):
        return subprocess.run(
            self.cli,
            env=dict(self.env, **overrides),
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )

    def snapshot(self):
        return {
            str(path.relative_to(self.home)): path.read_bytes()
            for root in (self.app, self.launcher)
            for path in root.rglob("*")
            if path.is_file()
        }

    def blocking_icon(self):
        ready = self.home / "icon-ready"
        (self.project / "src/python/trackmania_mac/app/icon.py").write_text(
            "import os, pathlib, time\n"
            'assert "TRACKMANIA_MAC_OPERATION_FD" not in os.environ\n'
            'assert "TRACKMANIA_MAC_APP_OPERATION_FD" not in os.environ\n'
            f"pathlib.Path({str(ready)!r}).touch()\n"
            "time.sleep(60)\n"
        )
        return ready

    def test_concurrent_refresh_refuses_without_mutating_existing_apps(self):
        ready = self.blocking_icon()
        fd = guard.acquire(self.prefix)
        self.addCleanup(os.close, fd)
        env = dict(self.env, **{guard.TOKEN: str(fd)})
        process = subprocess.Popen(
            [
                sys.executable,
                str(self.project / "src/python/trackmania_mac/guard/operation_guard.py"),
                "app-run",
                str(self.prefix),
                *self.cli,
            ],
            env=env,
            pass_fds=(fd,),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            wait_for(ready, what="the icon extractor to start", process=process)
            result = self.run_app(TRACKMANIA_MAC_PREFIX=str(self.home / "second-prefix"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Another app installation", result.stderr)
            self.assertEqual(self.snapshot(), self.before)
            process.send_signal(signal.SIGTERM)
            stdout, stderr = process.communicate(timeout=SUBPROCESS_TIMEOUT)
            self.assertEqual(process.returncode, 143, (stdout, stderr))
            self.assertEqual(self.snapshot(), self.before)
            with self.assertRaisesRegex(ValueError, "Another operation"):
                guard.acquire(self.prefix)
            (self.project / "src/python/trackmania_mac/app/icon.py").write_text(
                "raise SystemExit(1)\n"
            )
            result = self.run_app(TRACKMANIA_MAC_PREFIX=str(self.home / "second-prefix"))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((self.app / "keep").read_text(), "old game content")
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
            process.communicate(timeout=SUBPROCESS_TIMEOUT)

    def test_overlap_and_forged_token_preserve_existing_content(self):
        for overrides in (
            {"TRACKMANIA_MAC_APP": str(self.launcher / "Game.app")},
            {"TRACKMANIA_MAC_LAUNCHER": str(self.app / "support")},
            {guard.APP_TOKEN: "999999"},
        ):
            with self.subTest(overrides=overrides):
                result = self.run_app(**overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.snapshot(), self.before)

    def earlier_settings_app(self, identifier="local.trackmania-mac.settings", marker=True):
        """The Settings app an earlier release installed beside the Game app."""
        contents = self.settings / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": identifier}))
        (contents / "MacOS/TrackManiaMac").write_text("#!/bin/bash\n")
        (contents / "MacOS/TrackManiaMac").chmod(0o755)
        if marker:
            (contents / ".trackmania-mac-app").touch()
        return self.settings

    def test_an_earlier_releases_settings_app_is_removed(self):
        titles = registry.load_all(Path(__file__).resolve().parents[1] / "config/titles")
        nations = {title.id: title for title in titles}
        # Both the identifier of the last release and the one before the rename.
        for identifier in nations["tmnf"].legacy_bundle_ids_settings:
            with self.subTest(identifier=identifier):
                self.earlier_settings_app(identifier)
                result = self.run_app()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(os.path.lexists(self.settings))
                self.assertIn(f"Removed {self.settings}", result.stdout)
                self.assertTrue(self.app.is_dir())

    def test_anything_else_at_the_settings_apps_path_is_kept(self):
        for identifier, marker in (
            ("com.example.other", True),
            ("local.trackmania-mac.settings", False),
        ):
            with self.subTest(identifier=identifier, marker=marker):
                self.earlier_settings_app(identifier, marker)
                result = self.run_app()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(self.settings.is_dir())
                self.assertIn(f"Left {self.settings} in place", result.stderr)
                shutil.rmtree(self.settings)

    def test_sourced_install_app_returns_and_uses_current_project(self):
        (self.project / "pyproject.toml").write_text('[project]\nversion = "fixture-current"\n')
        fd = guard.acquire(self.prefix)
        self.addCleanup(os.close, fd)
        result = subprocess.run(
            [
                "/bin/bash",
                "-euc",
                ". ./src/shell/cli/install.sh; . ./src/shell/lib/apps/wrappers.sh; install_app; "
                'PYTHONPATH=src/python python3 -m trackmania_mac.guard.operation_guard held "$TRACKMANIA_MAC_PREFIX"; printf "returned\\n"',
            ],
            cwd=self.project,
            env=dict(self.env, **{guard.TOKEN: str(fd)}),
            pass_fds=(fd,),
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("returned", result.stdout)
        self.assertEqual(project_version.read(self.launcher), "fixture-current")

    def test_platform_setup_refreshes_only_installed_apps(self):
        # The prefix steps are stubbed; the CLI the setup calls (d9vk, app) logs
        # its arguments instead of running.
        log = self.home / "cli.log"
        cli = self.project / "src/shell/cli/trackmania-mac"
        cli.write_text('#!/bin/bash\nprintf \'%s\\n\' "$*" >>"$CLI_LOG"\n')
        script = """. ./src/shell/cli/install.sh
validate_launch_options() { :; }; migrate_legacy_install() { :; }
validate_managed_layout() { :; }; trackmania_mac_python() { :; }
guard_prefix_operation() { :; }; require_macos() { :; }; install_rosetta() { :; }
install_wine_runtime() { :; }; initialize_prefix() { :; }; install_directx_runtime() { :; }
wait_prefix_idle() { printf 'idle\\n' >>"$CLI_LOG"; }
main setup"""
        for installed in (True, False):
            with self.subTest(installed=installed):
                if not installed:
                    shutil.rmtree(self.launcher)
                log.write_text("")
                result = subprocess.run(
                    ["/bin/bash", "-euc", script],
                    cwd=self.project,
                    env=dict(self.env, CLI_LOG=str(log)),
                    text=True,
                    capture_output=True,
                    timeout=SUBPROCESS_TIMEOUT,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Platform setup complete", result.stdout)
                expected = ["d9vk", "idle", "app"] if installed else ["d9vk", "idle"]
                self.assertEqual(log.read_text().splitlines(), expected)

    def test_refresh_carries_a_bundled_python_into_installed_app_support(self):
        bundled = self.project / "python/bin/python3"
        bundled.parent.mkdir(parents=True)
        bundled.symlink_to(sys.executable)

        result = self.run_app()
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.launcher / "python/bin/python3"
        self.assertTrue(installed.is_file())
        self.assertTrue(os.access(installed, os.X_OK))
        wrapper = (self.app / "Contents/MacOS/TrackManiaMac").read_text()
        self.assertIn(str(installed), wrapper)

    def cached_launch_module(self):
        cache = self.launcher / "src/python/trackmania_mac/app/__pycache__"
        return cache / f"launch.{sys.implementation.cache_tag}.pyc"

    def test_the_installed_launcher_has_checked_bytecode(self):
        # setUp installed a launcher without a Python, so without bytecode.
        self.assertEqual(list(self.launcher.rglob("*.pyc")), [])
        bundled = self.project / "python/bin/python3"
        bundled.parent.mkdir(parents=True)
        bundled.symlink_to(sys.executable)
        # Upgrade over that launcher, then over one that already has bytecode.
        for _ in range(2):
            result = self.run_app()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("Could not compile", result.stderr)
            bytecode = self.cached_launch_module().read_bytes()
            self.assertEqual(int.from_bytes(bytecode[4:8], "little"), 0b11)
            self.assertNotIn(b".launcher-install.", bytecode)

    def test_a_failed_compile_still_installs_the_launcher(self):
        python = self.write_launcher_python(0)
        python.write_text('#!/bin/sh\ncase "$*" in *compileall*) exit 1 ;; esac\n')
        result = self.run_app()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not compile the launcher's Python modules", result.stderr)
        self.assertTrue(python.is_file())
        self.assertFalse(self.cached_launch_module().exists())
        self.assertTrue(self.app.is_dir())

    def per_title_env(self, title, **extra):
        """Environment for a title using the default per-title launcher location."""
        env = {k: v for k, v in self.env.items() if k != "TRACKMANIA_MAC_LAUNCHER"}
        env.update(
            TRACKMANIA_MAC_TITLE=title,
            TRACKMANIA_MAC_PREFIX=str(self.home / f"{title}-prefix"),
            TRACKMANIA_MAC_APP=str(self.home / f"apps/{title}-Game.app"),
        )
        env.update(extra)
        return env

    def run_env(self, env):
        return subprocess.run(
            self.cli, env=env, text=True, capture_output=True, timeout=SUBPROCESS_TIMEOUT
        )

    def test_titles_install_into_separate_launchers(self):
        support = self.home / "support"
        for title in ("tmnf", "tmu"):
            result = self.run_env(self.per_title_env(title))
            self.assertEqual(result.returncode, 0, result.stderr)
        for title in ("tmnf", "tmu"):
            launcher = support / "launchers" / title
            settings = (launcher / "config/installation.sh").read_text()
            self.assertIn(f"export TRACKMANIA_MAC_TITLE={title}; fi\n", settings)
            wrapper = (
                self.home / f"apps/{title}-Game.app/Contents/MacOS/TrackManiaMac"
            ).read_text()
            self.assertIn(str(launcher / "python/bin/python3"), wrapper)
            log_name = "play.log" if title == "tmnf" else f"{title}-play.log"
            self.assertIn(f"Library/TrackManiaMacOS/logs/{log_name}", wrapper)
        self.assertNotIn(
            "TRACKMANIA_MAC_TITLE=tmu",
            (support / "launchers/tmnf/config/installation.sh").read_text(),
        )

    def test_symlinked_legacy_launcher_is_never_followed(self):
        support = self.home / "support"
        victim = self.home / "victim"
        victim.mkdir()
        (victim / "keep").write_text("data")
        support.mkdir(exist_ok=True)
        (support / "launcher").symlink_to(victim)
        result = self.run_env(self.per_title_env("tmnf"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((victim / "keep").read_text(), "data")
        self.assertTrue((support / "launcher").is_symlink())

    def write_launcher_python(self, exit_status):
        python = self.launcher / "python/bin/python3"
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text(f"#!/bin/sh\nexit {exit_status}\n")
        python.chmod(0o755)
        return python

    def test_the_launcher_python_is_kept_when_the_payload_has_none(self):
        python = self.write_launcher_python(0)
        result = self.run_app()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Keeping the launcher's bundled Python.", result.stdout)
        self.assertNotIn("no bundled Python", result.stderr)
        self.assertTrue(python.is_file() and os.access(python, os.X_OK))
        self.assertTrue((self.launcher / ".trackmania-mac-launcher").is_file())
        self.assertEqual(list(self.launcher.parent.glob(".launcher-*")), [])

    def test_a_launcher_python_older_than_3_12_is_not_kept(self):
        python = self.write_launcher_python(1)
        result = self.run_app()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("older than 3.12", result.stderr)
        self.assertFalse(python.exists())

    def test_plist_values_are_xml_escaped(self):
        app = self.home / 'apps/R&D <"it\'s">.app'
        result = self.run_app(TRACKMANIA_MAC_APP=str(app))
        self.assertEqual(result.returncode, 0, result.stderr)
        plist = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        self.assertEqual(plist["CFBundleName"], 'R&D <"it\'s">')

    def test_symlinked_executable_or_icon_is_refused(self):
        for relative in ("Contents/MacOS/TrackManiaMac", "Contents/Resources/AppIcon.icns"):
            with self.subTest(relative=relative):
                target = self.home / "target"
                target.write_text("untouched")
                entry = self.app / relative
                entry.unlink(missing_ok=True)
                entry.symlink_to(target)
                result = self.run_app()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("symlink", result.stderr)
                self.assertEqual(target.read_text(), "untouched")
                entry.unlink()

    def test_wrapper_fails_closed_without_launcher_python(self):
        entry = self.app / "Contents/MacOS/TrackManiaMac"
        self.assertEqual(os.stat(entry).st_mode & 0o111, 0o111)
        self.assertFalse((self.launcher / "python/bin/python3").exists())
        alerts = self.home / "alerts"
        alert = self.home / "alert"
        alert.write_text(f'#!/bin/bash\necho "$@" >> {alerts}\n')
        alert.chmod(0o755)
        entry.write_text(entry.read_text().replace("/usr/bin/osascript", str(alert)))
        # self.env's PATH has a python3; it must not be used as a fallback.
        result = subprocess.run(
            ["/bin/bash", str(entry)],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("launcher support files are missing", alerts.read_text())

    def run_wrapper_with_status(self, status):
        entry = self.app / "Contents/MacOS/TrackManiaMac"
        python = self.launcher / "python/bin/python3"
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text(f"#!/bin/bash\nexit {status}\n")
        python.chmod(0o755)
        alerts = self.home / "alerts"
        alerts.unlink(missing_ok=True)
        alert = self.home / "alert"
        alert.write_text(f'#!/bin/bash\necho "$@" >> {alerts}\n')
        alert.chmod(0o755)
        entry.write_text(entry.read_text().replace("/usr/bin/osascript", str(alert)))
        result = subprocess.run(
            ["/bin/bash", str(entry)],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        return result, alerts.read_text() if alerts.exists() else ""

    def test_wrapper_alerts_match_the_exit_status(self):
        result, alerts = self.run_wrapper_with_status(75)
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("Another TrackMania session is still finishing", alerts)
        self.assertNotIn("failed or its state is uncertain", alerts)
        result, alerts = self.run_wrapper_with_status(1)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("failed or its state is uncertain", alerts)
        self.assertNotIn("still finishing", alerts)
        result, alerts = self.run_wrapper_with_status(0)
        self.assertEqual((result.returncode, alerts), (0, ""))

    def stub_icon_tool(self):
        (self.project / "src/python/trackmania_mac/app/icon.py").write_text(
            "import pathlib, sys\n"
            'pathlib.Path(sys.argv[-1]).write_bytes(b"icns-converted" if sys.argv[1] == "--from-png" '
            'else b"icns-extracted")\n'
        )

    def test_game_icon_is_extracted_lazily_and_copied_into_the_app(self):
        self.stub_icon_tool()
        cache = self.home / "support/icons/tmnf.icns"
        self.assertFalse(cache.exists())
        self.assertEqual(self.run_app().returncode, 0)
        self.assertEqual(cache.read_bytes(), b"icns-extracted")
        self.assertEqual(
            (self.app / "Contents/Resources/AppIcon.icns").read_bytes(), b"icns-extracted"
        )
        self.assertFalse(list(cache.parent.glob(".extract.*")))

    def test_bundled_artwork_is_the_fallback_until_a_game_icon_exists(self):
        self.stub_icon_tool()
        self.game_exe.unlink()
        art = self.project / "assets/titles"
        art.mkdir(parents=True)
        (art / "tmnf.png").write_bytes(b"png")
        self.assertEqual(self.run_app().returncode, 0)
        self.assertEqual(
            (self.app / "Contents/Resources/AppIcon.icns").read_bytes(), b"icns-converted"
        )
        self.assertFalse((self.home / "support/icons/tmnf.icns").exists())
        # A cached game icon wins over the bundled artwork.
        (self.home / "support/icons").mkdir(parents=True, exist_ok=True)
        (self.home / "support/icons/tmnf.icns").write_bytes(b"icns-game")
        self.assertEqual(self.run_app().returncode, 0)
        self.assertEqual((self.app / "Contents/Resources/AppIcon.icns").read_bytes(), b"icns-game")

    def test_title_without_game_icon_never_extracts_and_uses_bundled_artwork(self):
        self.stub_icon_tool()
        config = self.project / "config/titles/tmnf.json"
        data = json.loads(config.read_text())
        data["game_icon"] = False
        config.write_text(json.dumps(data))
        art = self.project / "assets/titles"
        art.mkdir(parents=True)
        (art / "tmnf.png").write_bytes(b"png")
        # A stale cache from before the title opted out is ignored, not deleted.
        cache = self.home / "support/icons/tmnf.icns"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(b"icns-stale")
        self.assertEqual(self.run_app().returncode, 0)
        self.assertEqual(
            (self.app / "Contents/Resources/AppIcon.icns").read_bytes(), b"icns-converted"
        )
        self.assertEqual(cache.read_bytes(), b"icns-stale")
        cache.unlink()
        self.assertEqual(self.run_app().returncode, 0)
        self.assertFalse(cache.exists())


class AppRenameTests(unittest.TestCase):
    """trackmania-mac rename-apps with the default locations in a scratch HOME."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-rename-", dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.project = self.home / "project"
        self.project.mkdir()
        for name in ("src", "config"):
            shutil.copytree(ROOT / name, self.project / name)
        shutil.copy2(ROOT / "pyproject.toml", self.project / "pyproject.toml")
        tools = self.home / "tools"
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        self.apps = self.home / "apps"
        self.data = self.home / "Library/TrackManiaMacOS"
        self.root = self.data / "games/tmu"
        prefix = self.root / "prefix"
        prefix.mkdir(parents=True)
        (prefix / ".trackmania-mac-prefix").write_text("tmu:1\n")
        self.env = dict(
            HOME=str(self.home),
            PATH=str(tools) + ":" + os.environ["PATH"],
            PYTHONDONTWRITEBYTECODE="1",
            TRACKMANIA_MAC_TITLE="tmu",
            TRACKMANIA_MAC_APPS_DIR=str(self.apps),
            TRACKMANIA_MAC_X87="off",
        )
        self.game = self.apps / "TrackMania United Forever.app"
        self.settings = self.apps / "TrackMania United Settings.app"
        self.config = self.data / "launchers/tmu/config/installation.sh"
        result = self.cli("app")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.game.is_dir())
        self.assertFalse(os.path.lexists(self.settings))

    def cli(self, *arguments, **overrides):
        return subprocess.run(
            ["/bin/bash", str(self.project / "src/shell/cli/trackmania-mac"), *arguments],
            env=dict(self.env, **overrides),
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )

    @staticmethod
    def plist(app):
        return plistlib.loads((app / "Contents/Info.plist").read_bytes())

    def recorded(self, key):
        prefix = f'if test -z "${{TRACKMANIA_MAC_{key}:-}}"; then export TRACKMANIA_MAC_{key}='
        for line in self.config.read_text().splitlines():
            if line.startswith(prefix):
                return line[len(prefix) : -len("; fi")]
        return None

    def earlier_settings_app(self):
        """The Settings app an earlier release installed, still at the registry name."""
        contents = self.settings / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": "local.trackmania-mac.tmu.settings"})
        )
        (contents / "MacOS/TrackManiaMac").write_text("#!/bin/bash\n")
        (contents / "MacOS/TrackManiaMac").chmod(0o755)
        (contents / ".trackmania-mac-app").touch()

    def test_rename_keeps_the_bundle_survives_a_reinstall_and_uninstalls(self):
        inode = os.stat(self.game).st_ino
        (self.game / "keep").write_text("game")
        # The Settings app of an earlier release goes first; it would keep its old name.
        self.earlier_settings_app()
        result = self.cli("rename-apps", "TMU")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Renamed the app to TMU.", result.stdout)
        game = self.apps / "TMU.app"
        self.assertFalse(os.path.lexists(self.game) or os.path.lexists(self.settings))
        self.assertEqual(os.stat(game).st_ino, inode)
        self.assertEqual((game / "keep").read_text(), "game")
        self.assertEqual(self.plist(game)["CFBundleName"], "TMU")
        self.assertEqual(self.plist(game)["CFBundleIdentifier"], "local.trackmania-mac.tmu.game")
        self.assertEqual((self.root / "app-name").read_text(), "TMU\n")
        self.assertEqual(self.recorded("APP"), str(game).replace(" ", "\\ "))
        self.assertIsNone(self.recorded("SETTINGS_APP"))

        result = self.cli("rename-apps", "--name=TMU")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already named TMU", result.stdout)

        # Reinstalling the app writes it at the custom name.
        result = self.cli("app")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([path.name for path in self.apps.iterdir()], [game.name])
        self.assertEqual(os.stat(game).st_ino, inode)

        result = self.cli("rename-apps", "--reset")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.game.is_dir())
        self.assertFalse(game.exists() or (self.root / "app-name").exists())
        self.assertEqual(self.plist(self.game)["CFBundleName"], "TrackMania United Forever")
        self.assertEqual(self.recorded("APP"), str(self.game).replace(" ", "\\ "))

        # The default name counts as a reset too.
        self.assertEqual(self.cli("rename-apps", "Mine").returncode, 0)
        result = self.cli("rename-apps", "trackmania united forever")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.game.is_dir())
        self.assertFalse((self.root / "app-name").exists())

        # Uninstall removes the renamed app and then the name.
        self.assertEqual(self.cli("rename-apps", "TMU").returncode, 0)
        result = self.cli("uninstall", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.apps.iterdir()), [])
        self.assertFalse((self.root / "app-name").exists())
        removed = [line for line in result.stdout.splitlines() if line.startswith("Removed ")]
        self.assertTrue(removed[-1].endswith("/app-name"), removed)

    def test_refusals_change_nothing(self):
        (self.apps / "Taken.app").mkdir()
        cases = [
            (("rename-apps", "Taken"), {}, "already exists"),
            (
                ("rename-apps", "TrackMania Nations Forever"),
                {},
                "TrackMania Nations Forever uses the name",
            ),
            (("rename-apps", "a/b"), {}, "cannot contain"),
            (("rename-apps", "X.app"), {}, "Leave out .app"),
            (("rename-apps",), {}, "Give one new name"),
            (("rename-apps", "A", "B"), {}, "Give one new name"),
            (("rename-apps", "--bogus"), {}, "Unknown option"),
        ]
        for arguments, overrides, message in cases:
            with self.subTest(arguments=arguments, overrides=overrides):
                result = self.cli(*arguments, **overrides)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stderr)
                self.assertTrue(self.game.is_dir())
                self.assertFalse((self.root / "app-name").exists())
        # A held prefix refuses with the busy status.
        fd = guard.acquire(self.root / "prefix")
        self.addCleanup(os.close, fd)
        result = self.cli("rename-apps", "TMU", TRACKMANIA_MAC_LOCK_WAIT="0")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertTrue(self.game.is_dir())
        self.assertFalse((self.root / "app-name").exists())


if __name__ == "__main__":
    unittest.main()
