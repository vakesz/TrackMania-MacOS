import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from hang_guard import SUBPROCESS_TIMEOUT


ROOT = Path(__file__).resolve().parents[1]
# A retail title with no steps after its setup. No shipped title is one any
# more, so tests that need it import a copy of TrackMania Original made a
# disk-image title without its archive pins and download, flag, executable patch, settings
# seed, key check, save folders and track pack, from a registry of their own.
PLAIN = "tm-original"
PLAIN_LAYERS = (
    "source_archive",
    "source_url",
    "source_sha256",
    "source_size",
    "installer_note",
    "nx_compat",
    "game_exe_patch",
    "game_system_config",
    "cd_key_in_system_config",
    "game_save_dirs",
    "track_pack",
    "game_version",
    "game_exe_sha256",
)


def plain_titles(home):
    """A copy of the registry under HOME in which PLAIN is a plain retail title."""
    titles = Path(home) / "plain-titles"
    if not titles.is_dir():
        shutil.copytree(ROOT / "config/titles", titles)
        path = titles / (PLAIN + ".json")
        data = json.loads(path.read_text())
        for key in PLAIN_LAYERS:
            data.pop(key, None)
        data.update(installer="disk-image", game_dir_name="TrackMania", game_exe="TrackMania.exe")
        path.write_text(json.dumps(data))
    return titles


class ImportFlowTests(unittest.TestCase):
    def run_import(self, title, source, home, wine_script, track_pack=None, shipped=False):
        """Import SOURCE for TITLE; PLAIN is the plain copy unless SHIPPED."""
        script = f"""
        set -o pipefail
        . {str(ROOT / "src/shell/lib/common.sh")!r}
        . {str(ROOT / "src/shell/lib/commands/import.sh")!r}
        validate_launch_options() {{ :; }}
        require_owned_managed_layout() {{ return 0; }}
        {wine_script}
        import_source "$1"
        """
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(home),
                "TRACKMANIA_MAC_TITLE": title,
                "TRACKMANIA_MAC_ROOT": str(home / "Games With Spaces" / title),
                "TRACKMANIA_MAC_CACHE": str(home / "Cache"),
                "PATH": "/usr/bin:/bin",
            }
        )
        env.pop("TRACKMANIA_MAC_TRACK_PACK", None)
        env.pop("TRACKMANIA_MAC_TITLES_DIR", None)
        if title == PLAIN and not shipped:
            env["TRACKMANIA_MAC_TITLES_DIR"] = str(plain_titles(home))
        if track_pack is not None:
            env["TRACKMANIA_MAC_TRACK_PACK"] = track_pack
        drive_c = home / "Games With Spaces" / title / "prefix/drive_c"
        drive_c.mkdir(parents=True, exist_ok=True)
        return subprocess.run(
            ["/bin/bash", "-euc", script, "import-test", str(source)],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )

    def test_online_titles_refuse_import(self):
        # Download titles install from their pinned installer; import never runs.
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "setup.exe"
            source.write_text("not a real installer")
            for title in ("tmnf", "tmu", "tm-canyon"):
                with self.subTest(title=title):
                    result = self.run_import(
                        title, source, home, 'run_wine() { touch "$HOME/wine-ran"; }'
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("installs from its official download", result.stderr)
                    self.assertFalse((home / "wine-ran").exists())

    def test_retail_setup_runs_interactively_and_checks_expected_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "My Retail Setup.exe"
            source.touch()
            result = self.run_import(
                PLAIN,
                source,
                home,
                'run_wine() { mkdir -p "$(dirname "$GAME_EXE")"; '
                'touch "$GAME_EXE"; printf "wine:%s\\n" "$1"; }',
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"wine:{source}", result.stdout)
            self.assertIn("game files are installed", result.stdout)
            expected = (
                home / "Games With Spaces/tm-original/prefix/drive_c/"
                "Program Files (x86)/TrackMania/TrackMania.exe"
            )
            self.assertTrue(expected.is_file())

    def test_retail_setup_failure_names_expected_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "Setup.exe"
            source.touch()
            result = self.run_import(
                PLAIN,
                source,
                home,
                "run_wine() { return 0; }",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("expected game executable", result.stderr)
            self.assertIn("TrackMania.exe", result.stderr)

    UPDATE_SHA = "179e8d5d2437ff25d92a5fe840bd798df7b5522f7189a4a48e1b7fda8e097844"
    PATCH_SHA = "9e456a76c39f9e528e831512a94c640e58c266190a5bdb6820e2e2a0d70a0f21"
    OVERLAY_SHA = "de3ec4cce962ba2d1283bb37fb7458c53be684355fadaf79bcab597d3411f883"
    # Every step the import takes is recorded in $HOME/steps instead of running.
    # The game executable has the pinned hash only when $HOME/pinned exists, and
    # only the NX_COMPAT flag is missing when $HOME/nx-pending exists.
    UPDATE_STUBS = (
        'step() { printf "%s\\n" "$*" >>"$HOME/steps"; }; '
        'download_verified() { step download "${1##*/}" "$3" "$4"; }; '
        'verify_file() { step verify-file "${1##*/}"; '
        'if test "$1" = "$GAME_EXE"; then test -f "$HOME/pinned"; fi; }; '
        "apply_overlay() { step overlay; }; "
        "apply_nx_compat() { step nx; }; "
        "apply_game_exe_patch() { step exe-patch; }; "
        "verify_installed_game() { step verify-game; }; "
        'game_exe_finish_pending() { test -f "$HOME/nx-pending"; }; '
        "sync_game_save_links() { if title_has game-saves; then step save-links; fi; }; "
        # Only a silent run carries flags, its last one /DIR.
        'run_wine() { if test "$#" -gt 1; then step silent "${1##*/}" "${!#}"; return; fi; '
        'step setup "$1"; mkdir -p "$(dirname "$GAME_EXE")"; touch "$GAME_EXE"; }; '
        "stop_prefix_processes() { step stop; }; "
        'wait_inno_setup() { wait "$1" || true; step wait "$3"; }; '
        "ensure_title_icon() { :; }; "
    )

    def steps(self, home):
        path = home / "steps"
        return path.read_text().splitlines() if path.exists() else []

    def done_log(self, home):
        return (
            home
            / "Games With Spaces/tm-sunrise-extreme/prefix/drive_c"
            / "trackmania-mac-updates.done"
        )

    def test_retail_setup_is_followed_by_the_pinned_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            result = self.run_import("tm-sunrise-extreme", source, home, self.UPDATE_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            folder = "/DIR=C:\\Program Files (x86)\\TrackMania Sunrise"
            self.assertEqual(
                self.steps(home),
                [
                    f"download TmSunriseExtreme_update.exe {self.UPDATE_SHA} 417826835",
                    f"download TmSunriseExtreme_150_to_151.exe {self.PATCH_SHA} 21567628",
                    f"download TrackmaniaSunriseExtreme_Win10Patch.zip {self.OVERLAY_SHA} 135814066",
                    f"setup {source}",
                    "stop",
                    "verify-file TmSunriseExtreme_update.exe",
                    "silent TmSunriseExtreme_update.exe " + folder,
                    "wait TrackMania Sunrise eXtreme update TmSunriseExtreme_update.exe",
                    "verify-file TmSunriseExtreme_150_to_151.exe",
                    "silent TmSunriseExtreme_150_to_151.exe " + folder,
                    "wait TrackMania Sunrise eXtreme update TmSunriseExtreme_150_to_151.exe",
                    "overlay",
                    "nx",
                    "verify-game",
                    "save-links",
                ],
            )
            self.assertEqual(
                self.done_log(home).read_text(), self.UPDATE_SHA + "\n" + self.PATCH_SHA + "\n"
            )

    def interrupted_after_patch(self, home, logged_setup):
        """An install whose first update is recorded and whose Inno log, left by a
        stopped run, says LOGGED_SETUP succeeded."""
        drive_c = home / "Games With Spaces/tm-sunrise-extreme/prefix/drive_c"
        game = drive_c / "Program Files (x86)/TrackMania Sunrise"
        game.mkdir(parents=True)
        (game / "TmSunrise.exe").touch()
        self.done_log(home).write_text(self.UPDATE_SHA + "\n")
        (drive_c / "trackmania-mac-install.log").write_text(
            f"Original Setup EXE: Z:\\cache\\{logged_setup}\r\nInstallation process succeeded.\r\n"
        )

    def test_an_update_whose_log_shows_it_finished_is_recorded_not_rerun(self):
        # A run stopped between the update's success and its record must not
        # run it again: an update that is already in refuses to run.
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.interrupted_after_patch(home, "TmSunriseExtreme_150_to_151.exe")
            source = home / "TmSunriseSetup.exe"
            source.touch()
            result = self.run_import("tm-sunrise-extreme", source, home, self.UPDATE_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("finished in an earlier run", result.stdout)
            self.assertFalse([step for step in self.steps(home) if step.startswith("silent")])
            self.assertEqual(
                self.done_log(home).read_text(), self.UPDATE_SHA + "\n" + self.PATCH_SHA + "\n"
            )

    def test_another_updates_log_does_not_count(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.interrupted_after_patch(home, "TmSunriseExtreme_update.exe")
            source = home / "TmSunriseSetup.exe"
            source.touch()
            result = self.run_import("tm-sunrise-extreme", source, home, self.UPDATE_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(
                "silent TmSunriseExtreme_150_to_151.exe /DIR=C:\\Program Files (x86)\\TrackMania Sunrise",
                self.steps(home),
            )

    def test_a_failed_update_download_runs_no_setup(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            result = self.run_import(
                "tm-sunrise-extreme",
                source,
                home,
                self.UPDATE_STUBS + 'download_verified() { die "download failed"; }; ',
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("download failed", result.stderr)
            self.assertEqual(self.steps(home), [])

    def test_a_failed_update_is_not_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            result = self.run_import(
                "tm-sunrise-extreme",
                source,
                home,
                self.UPDATE_STUBS + 'wait_inno_setup() { step wait "$3"; '
                'case "$3" in *150_to_151*) die "update failed" ;; esac; }; ',
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("update failed", result.stderr)
            self.assertEqual(self.done_log(home).read_text(), self.UPDATE_SHA + "\n")

    def test_a_setup_run_again_repeats_the_updates(self):
        # The game folder is gone, but the prefix still records both updates, and
        # the log is the last one's.
        for label, content in (("inno", self.INNO_MARKER), ("other", b"MZ")):
            with self.subTest(label), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                (home / "patch-mode").write_text("ok")
                source = home / "TmSunriseSetup.exe"
                source.write_bytes(content)
                done = self.done_log(home)
                done.parent.mkdir(parents=True)
                done.write_text(self.UPDATE_SHA + "\n" + self.PATCH_SHA + "\n")
                (done.parent / "trackmania-mac-install.log").write_text(
                    "Original Setup EXE: Z:\\cache\\TmSunriseExtreme_150_to_151.exe\r\n"
                    "Installation process succeeded.\r\n"
                )
                stubs = self.UPDATE_STUBS + self.PATCH_STUBS
                result = self.run_import("tm-sunrise-extreme", source, home, stubs)
                self.assertEqual(result.returncode, 0, result.stderr)
                updates = [step for step in self.steps(home) if "/TmSunriseExtreme_" in step]
                self.assertEqual(
                    [step.split(" ", 1)[0] + " " + step.rsplit("/", 1)[1] for step in updates],
                    [
                        "silent TmSunriseExtreme_update.exe",
                        "silent TmSunriseExtreme_150_to_151.exe",
                    ],
                )
                self.assertEqual(done.read_text(), self.UPDATE_SHA + "\n" + self.PATCH_SHA + "\n")

    def installed_game(self, home):
        game = (
            home / "Games With Spaces/tm-sunrise-extreme/prefix/drive_c/"
            "Program Files (x86)/TrackMania Sunrise/TmSunrise.exe"
        )
        game.parent.mkdir(parents=True)
        game.touch()
        return game

    def test_an_installed_game_gets_only_the_remaining_steps(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            self.installed_game(home)
            self.done_log(home).write_text(self.UPDATE_SHA + "\n")
            result = self.run_import("tm-sunrise-extreme", source, home, self.UPDATE_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            steps = self.steps(home)
            self.assertNotIn(f"setup {source}", steps)
            self.assertIn("applying the remaining install steps", result.stdout)
            self.assertIn("already installed", result.stdout)
            self.assertEqual(
                [step for step in steps if step.startswith("silent")],
                [
                    "silent TmSunriseExtreme_150_to_151.exe "
                    "/DIR=C:\\Program Files (x86)\\TrackMania Sunrise"
                ],
            )
            self.assertEqual(steps[-4:], ["overlay", "nx", "verify-game", "save-links"])
            self.assertEqual(
                self.done_log(home).read_text(), self.UPDATE_SHA + "\n" + self.PATCH_SHA + "\n"
            )

    def test_an_import_that_lacks_only_the_nx_flag_sets_only_the_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            self.installed_game(home)
            (home / "nx-pending").touch()
            result = self.run_import("tm-sunrise-extreme", source, home, self.UPDATE_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            steps = [step for step in self.steps(home) if not step.startswith("download")]
            self.assertEqual(
                steps, ["verify-file TmSunrise.exe", "nx", "verify-game", "save-links"]
            )
            self.assertIn("Finishing", result.stdout)

    def test_a_finished_import_runs_nothing_again(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            self.installed_game(home)
            (home / "pinned").touch()
            result = self.run_import("tm-sunrise-extreme", source, home, self.UPDATE_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            steps = [step for step in self.steps(home) if not step.startswith("download")]
            self.assertEqual(steps, ["verify-file TmSunrise.exe", "save-links"])
            self.assertIn("1.5.1 is already installed", result.stdout)

    DISC_SHA = "0347b2caab9d77155d89e5af278152b8f8349c17e92c5ad0b22b9dbc728ae667"
    DISC_DOWNLOAD = f"download TM-Sunrise.iso {DISC_SHA} 713338880"
    # The download writes the cached image; the mount runs the disc's setup.
    DISC_STUBS = (
        'download_verified() { step download "${1##*/}" "$3" "$4"; '
        'mkdir -p "$(dirname "$2")"; touch "$2"; }; '
        'import_disc_image() { step mount "${1##*/}"; touch "$HOME/TmSunriseSetup.exe"; '
        'import_setup "$HOME/TmSunriseSetup.exe"; }; '
    )

    def cached_disc(self, home):
        return home / "Cache/games/tm-sunrise-extreme/TM-Sunrise.iso"

    def test_the_downloaded_disc_comes_first_and_goes_after_the_import(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = self.run_import(
                "tm-sunrise-extreme", "--download", home, self.UPDATE_STUBS + self.DISC_STUBS
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            steps = self.steps(home)
            # Every download, the disc image first, before the setup's clicks.
            self.assertEqual(steps[:2], [self.DISC_DOWNLOAD, "mount TM-Sunrise.iso"])
            setup = steps.index("setup {}".format(home / "TmSunriseSetup.exe"))
            self.assertTrue(all(step.startswith("download") for step in steps[2:setup]))
            self.assertEqual(len(steps[2:setup]), 3)
            self.assertFalse(self.cached_disc(home).exists())
            self.assertIn("Removed the downloaded disc image", result.stdout)

    def test_a_failed_import_keeps_the_downloaded_disc(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            failing = 'import_disc_image() { step mount; die "Cannot mount disk image: $1"; }; '
            # --download-disc, the spelling of earlier releases, still works.
            result = self.run_import(
                "tm-sunrise-extreme",
                "--download-disc",
                home,
                self.UPDATE_STUBS + self.DISC_STUBS + failing,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.steps(home), [self.DISC_DOWNLOAD, "mount"])
            self.assertTrue(self.cached_disc(home).exists())

    def test_an_installed_game_needs_no_disc(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.installed_game(home)
            (home / "pinned").touch()
            result = self.run_import(
                "tm-sunrise-extreme", "--download-disc", home, self.UPDATE_STUBS + self.DISC_STUBS
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            steps = self.steps(home)
            self.assertNotIn(self.DISC_DOWNLOAD, steps)
            self.assertNotIn("mount TM-Sunrise.iso", steps)
            self.assertIn("the disc image is not needed", result.stdout)
            self.assertIn("1.5.1 is already installed", result.stdout)

    def test_only_a_title_with_a_pinned_source_downloads_one(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = self.run_import(PLAIN, "--download", home, self.UPDATE_STUBS + self.DISC_STUBS)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("has no disc image to download", result.stderr)
            self.assertEqual(self.steps(home), [])
            result = self.run_import(
                "tm-turbo", "--download", home, self.UPDATE_STUBS + self.DISC_STUBS, shipped=True
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("choose its Steam game folder", result.stderr)
            self.assertEqual(self.steps(home), [])

    PACK_SHA = "3c34c28b4dd195064663b85d40457880164fa354dde02691e20334a92bab3abf"
    PACK_DOWNLOAD = f"download CustomChallengesTMSX.zip {PACK_SHA} 70062938"
    PACK_STUBS = "apply_track_pack() { step pack; }; "

    def pack_marker(self, home):
        return (
            home
            / "Games With Spaces/tm-sunrise-extreme/UserData/TrackMania"
            / "GameData/Tracks/Challenges/Downloaded/.trackmania-mac-track-pack"
        )

    def test_the_track_pack_downloads_before_the_setup_and_unpacks_after_the_links(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            result = self.run_import(
                "tm-sunrise-extreme",
                source,
                home,
                self.UPDATE_STUBS + self.PACK_STUBS,
                track_pack="on",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            steps = self.steps(home)
            self.assertEqual(steps[3], self.PACK_DOWNLOAD)
            self.assertEqual(steps[4], f"setup {source}")
            self.assertEqual(steps[-2:], ["save-links", "pack"])

    def test_no_pack_step_runs_unless_it_is_on_and_new(self):
        cases = {
            "unset": dict(track_pack=None),
            "off": dict(track_pack="off"),
            "recorded": dict(track_pack="on", recorded=True),
            "a title without a pack": dict(track_pack="on", title=PLAIN),
        }
        for label, options in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                title = options.get("title", "tm-sunrise-extreme")
                source = home / "Setup.exe"
                source.touch()
                if options.get("recorded"):
                    self.installed_game(home)
                    (home / "pinned").touch()
                    marker = self.pack_marker(home)
                    marker.parent.mkdir(parents=True)
                    marker.write_text(self.PACK_SHA + "\n")
                result = self.run_import(
                    title,
                    source,
                    home,
                    self.UPDATE_STUBS + self.PACK_STUBS,
                    track_pack=options["track_pack"],
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn(self.PACK_DOWNLOAD, self.steps(home))
                self.assertNotIn("pack", self.steps(home))
                if title == PLAIN:
                    self.assertEqual(self.steps(home), [f"setup {source}"])

    def test_an_unknown_track_pack_value_stops_the_import(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            result = self.run_import(
                "tm-sunrise-extreme", source, home, self.UPDATE_STUBS, track_pack="yes"
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Unknown TRACKMANIA_MAC_TRACK_PACK", result.stderr)
            self.assertEqual(self.steps(home), [])

    def test_a_failed_track_pack_only_warns(self):
        for stubs, message in (
            (
                'download_verified() { case "$1" in *CustomChallenges*) return 1 ;; esac; '
                'step download "${1##*/}"; }; ',
                "Could not download the community tracks",
            ),
            ("apply_track_pack() { step pack; return 1; }; ", "Could not add the community tracks"),
        ):
            with self.subTest(message=message), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                source = home / "TmSunriseSetup.exe"
                source.touch()
                result = self.run_import(
                    "tm-sunrise-extreme",
                    source,
                    home,
                    self.UPDATE_STUBS + self.PACK_STUBS + stubs,
                    track_pack="on",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertIn("game files are installed", result.stdout)
                self.assertIn(f"setup {source}", self.steps(home))

    def test_a_finished_import_with_the_pack_on_adds_only_the_pack(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            self.installed_game(home)
            (home / "pinned").touch()
            result = self.run_import(
                "tm-sunrise-extreme",
                source,
                home,
                self.UPDATE_STUBS + self.PACK_STUBS,
                track_pack="on",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(self.PACK_DOWNLOAD, self.steps(home))
            steps = [step for step in self.steps(home) if not step.startswith("download")]
            self.assertEqual(steps, ["verify-file TmSunrise.exe", "save-links", "pack"])

    def test_a_failed_overlay_stops_the_import(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "TmSunriseSetup.exe"
            source.touch()
            result = self.run_import(
                "tm-sunrise-extreme",
                source,
                home,
                self.UPDATE_STUBS + 'apply_overlay() { die "overlay failed"; }; ',
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("overlay failed", result.stderr)
            self.assertNotIn("nx", self.steps(home))
            self.assertNotIn("game files are installed", result.stdout)

    def test_a_retail_title_without_updates_downloads_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "Setup.exe"
            source.touch()
            result = self.run_import(PLAIN, source, home, self.UPDATE_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.steps(home), [f"setup {source}"])

    INNO_STUBS = (
        'step() { printf "%s\\n" "$*" >>"$HOME/steps"; }; '
        'run_wine() { if test "$#" = 1; then step run-wine "$1"; return; fi; '
        'step setup "${1##*/}" "$2" "${!#}"; '
        'mkdir -p "$(dirname "$GAME_EXE")"; touch "$GAME_EXE"; }; '
        'wait_inno_setup() { wait "$1"; step wait "${2##*/}" "$4"; }; '
        "stop_prefix_processes() { step stop; }; "
        "ensure_title_icon() { :; }; "
    )

    def test_a_retail_inno_setup_is_watched_until_it_finishes(self):
        # Its helper can spin after the last page under Rosetta, so the log decides.
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "Setup.exe"
            source.write_bytes(b"MZ" + b"\0" * 4096 + b'<assemblyIdentity name="JR.Inno.Setup"/>')
            result = self.run_import(PLAIN, source, home, self.INNO_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                self.steps(home),
                [
                    "setup Setup.exe /SP- /DIR=C:\\Program Files (x86)\\TrackMania",
                    "wait trackmania-mac-install.log 3600",
                    "stop",
                ],
            )

    INNO_MARKER = b"MZ" + b"\0" * 4096 + b'<assemblyIdentity name="JR.Inno.Setup"/>'
    # setup_patch is replaced by $HOME/patch-mode: ok writes the copy, other
    # exits 3 (not the pinned setup), fail exits 1; other modules run for real.
    PATCH_STUBS = (
        'eval "real_python() $(declare -f trackmania_mac_python | tail -n +2)"; '
        "trackmania_mac_python() { "
        'if test "$2" != trackmania_mac.install.setup_patch; then real_python "$@"; return; fi; '
        'case "$(cat "$HOME/patch-mode")" in '
        'ok) step patch "$4"; cp "$4" "$5";; '
        'other) step patch-other; echo "error: not the pinned setup" >&2; return 3;; '
        '*) step patch-failed; echo "error: boom" >&2; return 1;; esac; }; '
        'run_interactive_installer() { step interactive "$1"; '
        'mkdir -p "$(dirname "$GAME_EXE")"; touch "$GAME_EXE"; TRACKMANIA_MAC_INSTALLER_PID=0; }; '
        'run_released_installer() { step silent "$1"; '
        'mkdir -p "$(dirname "$GAME_EXE")"; touch "$GAME_EXE"; TRACKMANIA_MAC_INSTALLER_PID=0; }; '
    )

    def staging(self, home):
        return home / "Cache/games/tm-sunrise-extreme/TmSunriseSetup.inner"

    def patched_import(self, home, mode, extra=""):
        (home / "patch-mode").write_text(mode)
        source = home / "TmSunriseSetup.exe"
        source.write_bytes(self.INNO_MARKER)
        result = self.run_import(
            "tm-sunrise-extreme", source, home, self.UPDATE_STUBS + self.PATCH_STUBS + extra
        )
        return source, result

    def test_the_pinned_disc_setup_runs_silently_as_a_patched_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source, result = self.patched_import(home, "ok")
            self.assertEqual(result.returncode, 0, result.stderr)
            copy = self.staging(home) / "TmSunriseSetup.exe"
            steps = self.steps(home)
            self.assertIn(f"patch {source}", steps)
            self.assertIn(f"silent {copy}", steps)
            self.assertFalse([step for step in steps if step.startswith("interactive")])
            self.assertIn("known disc setup silently", result.stdout)
            # The copy is gone once the setup ends; the disc setup is unchanged.
            self.assertFalse(self.staging(home).exists())
            self.assertEqual(source.read_bytes(), self.INNO_MARKER)

    def test_another_disc_setup_runs_unchanged(self):
        for mode, stream, message in (
            ("other", "stdout", "not the disc setup the hub knows"),
            ("fail", "stderr", "boom"),
        ):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                source, result = self.patched_import(home, mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(message, getattr(result, stream))
                self.assertIn(f"interactive {source}", self.steps(home))
                self.assertFalse(self.staging(home).exists())
                if mode == "other":
                    self.assertNotIn("error:", result.stderr)
                else:
                    self.assertIn("unchanged", result.stderr)

    def test_a_failed_patched_setup_removes_its_copy_and_unmounts_the_disc(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "patch-mode").write_text("ok")
            image = home / "TM-Sunrise.iso"
            image.touch()
            marker = self.INNO_MARKER.decode("latin-1")
            hdiutil = (
                'hdiutil() { case "$1" in '
                'attach) step attach; mkdir -p "${@: -2:1}"; '
                "printf %s '" + marker.replace("\0", "") + "' "
                '>"${@: -2:1}/TmSunriseSetup.exe";; '
                'detach) step detach; rm -rf -- "$2";; esac; }; '
            )
            result = self.run_import(
                "tm-sunrise-extreme",
                image,
                home,
                self.UPDATE_STUBS
                + self.PATCH_STUBS
                + hdiutil
                + 'wait_inno_setup() { step wait; die "setup failed"; }; ',
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("setup failed", result.stderr)
            steps = self.steps(home)
            self.assertTrue(any(step.startswith("patch ") for step in steps), steps)
            self.assertEqual(steps[-1], "detach")
            self.assertFalse(self.staging(home).exists())
            self.assertEqual(list((home / "Cache").glob("import-mount.*")), [])

    def test_another_retail_setup_runs_directly(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "Setup.exe"
            source.write_bytes(b"MZ" + b"\0" * 4096)
            result = self.run_import(PLAIN, source, home, self.INNO_STUBS)
            self.assertNotEqual(result.returncode, 0)  # the stub installs nothing
            self.assertEqual(self.steps(home), [f"run-wine {source}"])

    def disc_folder(self, home, *names):
        disc = home / "Disc Copy"
        disc.mkdir()
        for name in names:
            (disc / name).touch()
        return disc

    def test_a_disc_folder_runs_its_setup_program(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            disc = self.disc_folder(home, "CdAutoRun.exe", "Setup.exe", "TrackMania.ico")
            result = self.run_import(PLAIN, disc, home, self.UPDATE_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.steps(home), ["setup {}".format(disc / "Setup.exe")])

    def test_a_disc_folder_needs_exactly_one_setup_program(self):
        for names, message in (
            (("CdAutoRun.exe",), "No setup program"),
            (("Setup.exe", "TmSetup.EXE"), "More than one setup program"),
        ):
            with self.subTest(names=names), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                disc = self.disc_folder(home, *names)
                result = self.run_import(PLAIN, disc, home, self.UPDATE_STUBS)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.steps(home), [])

    def test_a_disc_folder_ignores_a_symlinked_setup(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            disc = self.disc_folder(home)
            (home / "elsewhere.exe").touch()
            (disc / "Setup.exe").symlink_to(home / "elsewhere.exe")
            result = self.run_import(PLAIN, disc, home, self.UPDATE_STUBS)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("No setup program", result.stderr)

    def test_a_steam_folder_with_links_or_unreadable_folders_says_why(self):
        def links(folder):
            # Enough output to outrun a reader that stops after ten lines.
            for number in range(3000):
                (folder / f"a link with a long enough name {number}").symlink_to("x")

        for label, prepare, message in (
            ("links", links, "Refusing a source that contains symlinks:"),
            ("unreadable", lambda folder: folder.chmod(0), "Cannot read every folder in"),
        ):
            with self.subTest(label), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                source = home / "Turbo"
                (source / "data").mkdir(parents=True)
                prepare(source / "data")
                self.addCleanup(lambda path=source / "data": path.exists() and path.chmod(0o700))
                result = self.run_import("tm-turbo", source, home, "")
                (source / "data").chmod(0o700)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertLess(len(result.stderr.splitlines()), 13)

    # attach makes the mount point hold a setup program; detach records itself.
    HDIUTIL_STUB = (
        'hdiutil() { case "$1" in '
        'attach) step attach "${@: -1}"; mkdir -p "${@: -2:1}"; '
        'touch "${@: -2:1}/Setup.exe";; '
        'detach) step detach; rm -rf -- "$2";; esac; }; '
    )

    def test_a_disc_image_is_mounted_for_the_whole_import(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            image = home / "TM-Original.iso"
            image.touch()
            result = self.run_import(PLAIN, image, home, self.UPDATE_STUBS + self.HDIUTIL_STUB)
            self.assertEqual(result.returncode, 0, result.stderr)
            steps = self.steps(home)
            self.assertEqual(steps[0], f"attach {image}")
            self.assertRegex(steps[1], r"^setup .*/import-mount\.\w+/Setup\.exe$")
            self.assertEqual(steps[2:], ["detach"])
            self.assertEqual(list((home / "Cache").glob("import-mount.*")), [])

    def test_a_failed_setup_still_unmounts_the_disc_image(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            image = home / "TM-Original.iso"
            image.touch()
            result = self.run_import(
                PLAIN,
                image,
                home,
                self.UPDATE_STUBS + self.HDIUTIL_STUB + "run_wine() { return 1; }; ",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("retail installer failed", result.stderr)
            self.assertEqual(self.steps(home)[-1], "detach")
            self.assertEqual(list((home / "Cache").glob("import-mount.*")), [])

    # The game archive's check and unpack are recorded instead of run: the check
    # fails when $HOME/check-fails exists; the unpack creates the game
    # executable, or fails when $HOME/unpack-fails exists.
    ARCHIVE_STUBS = (
        'eval "real_$(declare -f trackmania_mac_python)"; '
        "trackmania_mac_python() { "
        'if test "$2" = trackmania_mac.install.game_archive; then '
        'if test "$3" = check; then '
        'step check "${4##*/}" "${5#"$TRACKMANIA_MAC_PREFIX"/}"; '
        'test ! -f "$HOME/check-fails" || return 1; return 0; fi; '
        'step unpack "${4##*/}" "${5#"$TRACKMANIA_MAC_PREFIX"/}"; '
        'test ! -f "$HOME/unpack-fails" || return 1; touch "$GAME_EXE"; return 0; fi; '
        'real_trackmania_mac_python "$@"; }; '
    )
    ARCHIVE_PACK_DOWNLOAD = (
        "download TrackMania%20Original%20Exchange%20tracks.zip "
        "d4ab3249425bf728aaefa933aeb3f11aa861eebd28d6d8ec7556e85f432ed33b 100777607"
    )
    ARCHIVE_DOWNLOAD = (
        "download TrackMania_Win_EN_Win10-Community-Repack.zip "
        "123d63fc4e68c631314c3782ec4e7b030e07dc4260f2e0ff5c73cbc874cf214a 428723317"
    )
    # The download writes the cached file.
    DOWNLOAD_STUBS = (
        'download_verified() { step download "${1##*/}" "$3" "$4"; '
        'mkdir -p "$(dirname "$2")"; touch "$2"; }; '
    )

    def archive_game(self, home):
        return (
            home / "Games With Spaces/tm-original/prefix/drive_c/"
            "Program Files (x86)/TrackMania Original/TMORIGINAL.EXE"
        )

    def run_archive_import(self, home, track_pack=None, source=None, stubs=""):
        if source is None:
            source = home / "Repack.zip"
            source.write_bytes(b"PK")
        (home / "Games With Spaces/tm-original/prefix/drive_c").mkdir(parents=True, exist_ok=True)
        return self.run_import(
            "tm-original",
            source,
            home,
            self.UPDATE_STUBS + self.PACK_STUBS + self.ARCHIVE_STUBS + stubs,
            track_pack=track_pack,
            shipped=True,
        )

    def cached_archive(self, home):
        return home / "Cache/games/tm-original/TrackMania_Win_EN_Win10-Community-Repack.zip"

    def test_the_downloaded_archive_comes_first_and_goes_after_the_import(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = self.run_archive_import(
                home, track_pack="on", source="--download", stubs=self.DOWNLOAD_STUBS
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            game = "drive_c/Program Files (x86)/TrackMania Original"
            self.assertEqual(
                self.steps(home)[:4],
                [
                    self.ARCHIVE_DOWNLOAD,
                    "check TrackMania_Win_EN_Win10-Community-Repack.zip " + game,
                    self.ARCHIVE_PACK_DOWNLOAD,
                    "unpack TrackMania_Win_EN_Win10-Community-Repack.zip " + game,
                ],
            )
            self.assertEqual(self.steps(home)[-1], "pack")
            self.assertFalse(self.cached_archive(home).exists())
            self.assertIn("Removed the downloaded game archive", result.stdout)

    def test_a_failed_archive_import_keeps_the_downloaded_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "unpack-fails").touch()
            result = self.run_archive_import(home, source="--download", stubs=self.DOWNLOAD_STUBS)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.steps(home)[0], self.ARCHIVE_DOWNLOAD)
            self.assertTrue(self.cached_archive(home).exists())
            self.assertNotIn("Removed the downloaded", result.stdout)

    def test_an_installed_archive_game_needs_no_download(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            game = self.archive_game(home)
            game.parent.mkdir(parents=True)
            game.touch()
            (home / "pinned").touch()
            result = self.run_archive_import(home, source="--download", stubs=self.DOWNLOAD_STUBS)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.steps(home), ["verify-file TMORIGINAL.EXE", "save-links"])
            self.assertIn("the game archive is not needed", result.stdout)
            self.assertFalse(self.cached_archive(home).exists())

    def test_another_build_is_refused_before_the_archive_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            game = self.archive_game(home)
            game.parent.mkdir(parents=True)
            game.touch()
            result = self.run_archive_import(home, source="--download", stubs=self.DOWNLOAD_STUBS)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Another build of TrackMania Original", result.stderr)
            self.assertEqual(self.steps(home), ["verify-file TMORIGINAL.EXE"])

    def test_an_archive_is_unpacked_then_flagged_and_linked(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = self.run_archive_import(home, track_pack="on")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                self.steps(home),
                [
                    "check Repack.zip drive_c/Program Files (x86)/TrackMania Original",
                    self.ARCHIVE_PACK_DOWNLOAD,
                    "unpack Repack.zip drive_c/Program Files (x86)/TrackMania Original",
                    "nx",
                    "exe-patch",
                    "verify-game",
                    "save-links",
                    "pack",
                ],
            )
            self.assertTrue(self.archive_game(home).is_file())
            # The seed runs for real: a settings file of our own, with no key.
            settings = self.archive_game(home).parent / "Default.SystemConfig.Gbx"
            self.assertTrue(settings.read_bytes().startswith(b"GBX\x06\x00TUUE"))
            self.assertNotIn(b"b005012", settings.read_bytes())
            self.assertIn("game files are installed", result.stdout)

    def test_an_archive_import_without_the_pack_downloads_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = self.run_archive_import(home)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(any(step.startswith("download") for step in self.steps(home)))
            self.assertNotIn("pack", self.steps(home))

    def test_a_wrong_archive_is_refused_before_the_track_pack_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "check-fails").touch()
            result = self.run_archive_import(home, track_pack="on")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Could not install TrackMania Original", result.stderr)
            self.assertEqual(
                self.steps(home),
                ["check Repack.zip drive_c/Program Files (x86)/TrackMania Original"],
            )

    def test_a_failed_archive_unpack_stops_the_import(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "unpack-fails").touch()
            result = self.run_archive_import(home)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Could not install TrackMania Original", result.stderr)
            self.assertNotIn("nx", self.steps(home))
            self.assertNotIn("game files are installed", result.stdout)

    def test_an_installed_archive_game_is_not_unpacked_again(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            game = self.archive_game(home)
            game.parent.mkdir(parents=True)
            game.touch()
            (home / "pinned").touch()
            result = self.run_archive_import(home)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.steps(home), ["verify-file TMORIGINAL.EXE", "save-links"])
            self.assertIn("1.5.2 is already installed", result.stdout)

    def test_an_archive_game_that_lacks_only_the_nx_flag_sets_only_the_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            game = self.archive_game(home)
            game.parent.mkdir(parents=True)
            game.touch()
            (home / "nx-pending").touch()
            result = self.run_archive_import(home)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                self.steps(home),
                ["verify-file TMORIGINAL.EXE", "nx", "exe-patch", "verify-game", "save-links"],
            )
            self.assertIn("Finishing", result.stdout)

    def test_another_build_in_the_game_folder_is_refused_before_any_download(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            game = self.archive_game(home)
            game.parent.mkdir(parents=True)
            game.touch()
            result = self.run_archive_import(home, track_pack="on")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Another build of TrackMania Original", result.stderr)
            self.assertEqual(self.steps(home), ["verify-file TMORIGINAL.EXE"])

    def test_an_archive_title_takes_only_a_file(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            folder = home / "Repack"
            folder.mkdir()
            result = self.run_archive_import(home, source=folder)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("installs from its game archive file", result.stderr)
            self.assertEqual(self.steps(home), [])

    def test_steam_copy_titles_take_only_a_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "setup.exe"
            source.touch()
            result = self.run_import(
                "tm-turbo", source, home, 'run_wine() { touch "$HOME/wine-ran"; }'
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("imports from its Steam game folder", result.stderr)
            self.assertFalse((home / "wine-ran").exists())

    def steam_fixture(self, home):
        source = home / "Steam Game"
        source.mkdir()
        (source / "TrackmaniaTurbo.exe").write_text("exe")
        prefix = home / "Games With Spaces/tm-turbo/prefix"
        (prefix / "drive_c").mkdir(parents=True)
        return source, prefix

    def test_steam_copy_is_staged_and_moved_into_place(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source, prefix = self.steam_fixture(home)
            result = self.run_import("tm-turbo", source, home, "")
            self.assertEqual(result.returncode, 0, result.stderr)
            game = prefix / "drive_c/Program Files (x86)/TrackMania Turbo"
            self.assertEqual((game / "TrackmaniaTurbo.exe").read_text(), "exe")
            self.assertEqual(list(prefix.glob(".import-staging.*")), [])

    def test_steam_copy_refuses_symlink_in_source_or_destination_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source, prefix = self.steam_fixture(home)
            (source / "link").symlink_to("/etc/hosts")
            result = self.run_import("tm-turbo", source, home, "")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("symlinks:\n", result.stderr)
            (source / "link").unlink()

            outside = home / "outside"
            outside.mkdir()
            (prefix / "drive_c/Program Files (x86)").symlink_to(outside)
            result = self.run_import("tm-turbo", source, home, "")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("symlink", result.stderr)
            self.assertEqual(list(outside.iterdir()), [])
            self.assertEqual(list(prefix.glob(".import-staging.*")), [])


if __name__ == "__main__":
    unittest.main()
