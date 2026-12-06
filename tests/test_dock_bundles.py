"""Dock names: the folder the patched Wine reads through WINE_APP_BUNDLES.

Everything lives under a temporary directory; nothing touches the real data folder.
"""

import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from trackmania_mac.hub import registry
from trackmania_mac.session import dock_bundles

from hang_guard import SUBPROCESS_TIMEOUT

ROOT = Path(__file__).resolve().parents[1]
TITLES = {title.id: title for title in registry.load_all(ROOT / "config/titles")}


class DockBundlesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.loader = self.tmp / "runtime/lib/wine/x86_64-unix/wine"
        self.directory = self.tmp / "prefix/.trackmania-mac-dock"
        self.directory.parent.mkdir()

    def build(self, title_id, game="Game", loader_exe=None):
        mapping = dock_bundles.mapping_for(TITLES[title_id], game, loader_exe)
        dock_bundles.build(self.directory, title_id, self.loader, mapping)
        return mapping

    def test_layout_and_link_targets(self):
        title = TITLES["tmnf"]
        self.build("tmnf", "Nations")
        game = self.directory / title.game_exe.lower()
        launcher = self.directory / title.launcher_exe.lower()
        self.assertEqual(os.readlink(game), "Nations.app")
        # The game's own launcher has a Dock bundle of its own.
        self.assertEqual(os.readlink(launcher), "Nations Launcher.app")
        wine = self.directory / "Nations.app/Contents/MacOS/wine"
        self.assertEqual(os.readlink(wine), str(self.loader))
        with (self.directory / "Nations.app/Contents/Info.plist").open("rb") as stream:
            info = plistlib.load(stream)
        self.assertEqual(info["CFBundleExecutable"], "wine")
        self.assertEqual(info["CFBundleName"], "Nations")
        self.assertEqual(info["CFBundlePackageType"], "APPL")
        self.assertIs(info["LSUIElement"], True)
        self.assertEqual(info["CFBundleIdentifier"], "local.trackmania-mac.tmnf.dock.nations")

    def test_names_follow_the_game_apps_name(self):
        self.build("tmnf", "My Game (1)")
        names = sorted(path.name for path in self.directory.iterdir() if path.suffix == ".app")
        self.assertEqual(names, ["My Game (1) Launcher.app", "My Game (1).app"])

    def test_connect_title_maps_connect_and_game(self):
        title = TITLES["tm-2020"]
        self.build("tm-2020", "Trackmania (2020)")
        for exe in ("upc.exe", "ubisoftconnect.exe", "ubisoftgamelauncher.exe"):
            self.assertEqual(os.readlink(self.directory / exe), "Ubisoft Connect.app")
        self.assertEqual(
            os.readlink(self.directory / title.game_exe.lower()), "Trackmania (2020).app"
        )
        self.assertEqual(
            os.readlink(self.directory / title.launcher_exe.lower()),
            "Trackmania (2020) Launcher.app",
        )

    def test_competition_patch_loader_shows_the_game_name(self):
        self.build("tmnf", "Nations", loader_exe="TMLoader.exe")
        self.assertEqual(os.readlink(self.directory / "tmloader.exe"), "Nations.app")

    def test_no_loader_entry_without_the_option(self):
        self.build("tmnf")
        self.assertFalse(os.path.lexists(self.directory / "tmloader.exe"))

    def test_display_names_are_sanitised(self):
        cases = {
            "a/b": "a b",
            "..hidden": "hidden",
            "x:y\nz": "x y z",
            "": "Wine",
            "///": "Wine",
            "Trackmania (2020)": "Trackmania (2020)",
            "Name.app": "Name",
            "é" * 80: "é" * 50,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                name = dock_bundles.display_name(raw)
                self.assertEqual(name, expected)
                self.assertNotIn("/", name)

    def test_unsafe_names_stay_inside_the_folder(self):
        dock_bundles.build(self.directory, "tmnf", self.loader, {"A.exe": "../../escape"})
        self.assertEqual(
            sorted(path.name for path in self.directory.iterdir()), ["a.exe", "escape.app"]
        )
        self.assertEqual(os.readlink(self.directory / "a.exe"), "escape.app")

    def test_executable_keys_must_be_plain_names(self):
        mapping = {"dir/x.exe": "A", ".hidden.exe": "B", "Ok.exe": "C"}
        dock_bundles.build(self.directory, "tmnf", self.loader, mapping)
        self.assertEqual(
            sorted(path.name for path in self.directory.iterdir()), ["C.app", "ok.exe"]
        )

    def test_rebuild_replaces_stale_entries(self):
        self.build("tmnf", "Old")
        (self.directory / "stale.exe").symlink_to("Old.app")
        self.build("tmnf", "New")
        names = sorted(path.name for path in self.directory.iterdir())
        self.assertNotIn("stale.exe", names)
        self.assertNotIn("Old.app", names)
        self.assertIn("New.app", names)
        # No staging or tombstone folders are left beside it.
        self.assertEqual(
            [path.name for path in self.directory.parent.iterdir()], [self.directory.name]
        )

    def test_command_line(self):
        loader = self.tmp / "wine"
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "trackmania_mac.session.dock_bundles",
                "build",
                "tm-2020",
                str(self.directory),
                str(loader),
                "Trackmania (2020)",
            ],
            env={**os.environ, "PYTHONPATH": str(ROOT / "src/python")},
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(os.readlink(self.directory / "upc.exe"), "Ubisoft Connect.app")


if __name__ == "__main__":
    unittest.main()
