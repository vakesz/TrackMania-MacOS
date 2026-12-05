import hashlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from hang_guard import SUBPROCESS_TIMEOUT

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/python"))

from trackmania_mac.hub import registry  # noqa: E402
from trackmania_mac.install import game_archive  # noqa: E402

TOP = "Trackmania Original Windows 10"
GAME = TOP + "/TrackMania Original"


class GameArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-archive-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.game = self.root / "Program Files (x86)" / "TrackMania Original"
        self.game.mkdir(parents=True)

    def repack(self, extra=()):
        """A small zip laid out like the TrackMania Original community repack."""
        path = self.root / "Repack.zip"
        entries = [
            (TOP + "/", None),
            (TOP + "/READFIRST.txt", b"dgVoodoo note"),
            (GAME + "/", None),
            (GAME + "/TMORIGINAL.EXE", b"exe"),
            (GAME + "/TmOriginalLauncher.exe", b"launcher"),
            (GAME + "/d3d9.dll", b"wrapper"),
            (GAME + "/Default.SystemConfig.Gbx", b"someone's key"),
            (GAME + "/tmo.01.dat", b"protected"),
            (GAME + "/GameData/", None),
            (GAME + "/GameData/Cache/checksum.txt", b"sums"),
            (GAME + "/GameData/Profiles/", None),
            (GAME + "/GameData/Profiles/BOB.Profile.Gbx", b"bob"),
            (GAME + "/GameData/Custom/", None),
            (GAME + "/GameData/Custom/ChallengeMusics/", None),
        ] + list(extra)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in entries:
                archive.writestr(name, b"" if data is None else data)
        return path

    def title(self, path, **changes):
        """The shipped TrackMania Original entry, pinned to PATH, with CHANGES."""
        title = registry.get("tm-original")
        spec = title.source_archive._replace(
            skip=(
                "d3d9.dll",
                "Default.SystemConfig.Gbx",
                "tmo.01.dat",
                "GameData/Profiles/BOB.Profile.Gbx",
            )
        )
        data = path.read_bytes()
        values = dict(
            source_sha256=hashlib.sha256(data).hexdigest(),
            source_size=len(data),
            source_archive=spec,
        )
        values.update(changes)
        return title._replace(**values)

    def test_unpacks_the_game_folder_without_the_left_out_files(self):
        path = self.repack()
        game_archive.apply(str(path), str(self.game), self.title(path))
        self.assertEqual(
            sorted(os.listdir(self.game)), ["GameData", "TMORIGINAL.EXE", "TmOriginalLauncher.exe"]
        )
        # Save folders are linked by the import afterwards, never unpacked.
        self.assertEqual(os.listdir(self.game / "GameData"), ["Cache"])
        self.assertEqual((self.game / "TMORIGINAL.EXE").read_bytes(), b"exe")

    def test_names_a_file_of_the_wrong_size_before_hashing_it(self):
        path = self.repack()
        title = self.title(path, source_size=path.stat().st_size + 1)
        with self.assertRaisesRegex(
            ValueError, "not the TrackMania Original archive the hub knows"
        ):
            game_archive.apply(str(path), str(self.game), title)
        self.assertEqual(os.listdir(self.game), [])

    def test_refuses_another_archive_of_the_same_size(self):
        path = self.repack()
        title = self.title(path, source_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "^Game archive SHA-256 mismatch$"):
            game_archive.apply(str(path), str(self.game), title)
        self.assertEqual(os.listdir(self.game), [])

    def test_refuses_a_save_file_that_is_not_skipped(self):
        path = self.repack([(GAME + "/GameData/Scores/BOB.Scores.Gbx", b"bob")])
        with self.assertRaisesRegex(ValueError, "file in a save folder: GameData/Scores"):
            game_archive.apply(str(path), str(self.game), self.title(path))
        self.assertEqual(os.listdir(self.game), [])

    def test_refuses_a_folder_and_a_title_of_another_kind(self):
        path = self.repack()
        with self.assertRaisesRegex(ValueError, "not a folder"):
            game_archive.apply(str(self.root), str(self.game), self.title(path))
        with self.assertRaisesRegex(ValueError, "not installed from a game archive"):
            game_archive.apply(str(path), str(self.game), registry.get("tm-sunrise-extreme"))

    def test_refuses_a_game_folder_that_holds_a_left_out_file(self):
        path = self.repack()
        # A stopped earlier attempt or another build left a file the archive
        # leaves out, under any spelling.
        for leftover in ("D3D9.DLL", "tmo.01.dat"):
            with self.subTest(leftover=leftover):
                (self.game / leftover).write_bytes(b"left over")
                with self.assertRaisesRegex(ValueError, "Uninstall TrackMania Original"):
                    game_archive.apply(str(path), str(self.game), self.title(path))
                self.assertEqual(os.listdir(self.game), [leftover])
                (self.game / leftover).unlink()
        # The player's own files in a save folder are theirs, never checked.
        profiles = self.game / "GameData/Profiles"
        profiles.mkdir(parents=True)
        (profiles / "bob.profile.gbx").write_bytes(b"mine")
        game_archive.check_clean(str(self.game), self.title(path))

    def test_checks_and_unpacks_the_file_it_opened(self):
        path = self.repack()
        title = self.title(path)
        with mock.patch.object(
            game_archive.overlay, "apply", wraps=game_archive.overlay.apply
        ) as unpack:
            game_archive.apply(str(path), str(self.game), title)
        # The unpack gets the open file that was checked, not the path again.
        stream = unpack.call_args.args[0]
        self.assertIsInstance(stream, io.BufferedReader)
        self.assertTrue(stream.closed)
        self.assertTrue((self.game / "TMORIGINAL.EXE").is_file())

    def test_refuses_a_fifo_without_waiting_for_a_writer(self):
        path = self.repack()
        fifo = self.root / "Repack.fifo"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ValueError, "special file"):
            game_archive.apply(str(fifo), str(self.game), self.title(path))

    def test_check_refuses_a_wrong_file_before_any_hashing(self):
        path = self.repack()
        title = self.title(path)
        game_archive.check(str(path), str(self.game), title)
        wrong = self.title(path, source_size=path.stat().st_size + 1)
        with self.assertRaisesRegex(ValueError, "not the TrackMania Original archive"):
            game_archive.check(str(path), str(self.game), wrong)
        # Only the size is checked here: the hash is the unpack's job.
        game_archive.check(str(path), str(self.game), self.title(path, source_sha256="0" * 64))
        with self.assertRaisesRegex(ValueError, "not a folder"):
            game_archive.check(str(self.root), str(self.game), title)
        fifo = self.root / "Repack.fifo"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ValueError, "special file"):
            game_archive.check(str(fifo), str(self.game), title)
        with self.assertRaisesRegex(ValueError, "not installed from a game archive"):
            game_archive.check(str(path), str(self.game), registry.get("tm-sunrise-extreme"))
        self.assertEqual(os.listdir(self.game), [])

    def test_check_accepts_a_game_folder_that_does_not_exist_yet(self):
        path = self.repack()
        game_archive.check(str(path), str(self.root / "No" / "Such" / "Folder"), self.title(path))

    def test_check_refuses_a_game_folder_that_holds_a_left_out_file(self):
        path = self.repack()
        (self.game / "D3D9.DLL").write_bytes(b"left over")
        with self.assertRaisesRegex(ValueError, "Uninstall TrackMania Original"):
            game_archive.check(str(path), str(self.game), self.title(path))

    def test_command_line_checks_without_unpacking(self):
        path = self.repack()
        env = dict(
            os.environ,
            PYTHONPATH=str(ROOT / "src/python"),
            TRACKMANIA_MAC_TITLE="tm-original",
        )
        env.pop("TRACKMANIA_MAC_TITLES_DIR", None)
        result = subprocess.run(
            [sys.executable, "-m", "trackmania_mac.install.game_archive", "check"]
            + [str(path), str(self.game)],
            env=env,
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        # The shipped title pins another file, so the size check refuses this one.
        self.assertEqual(result.returncode, 1)
        self.assertIn("error: This is not the TrackMania Original archive", result.stderr)
        self.assertEqual(os.listdir(self.game), [])

    def test_command_line_reads_the_title_and_reports_errors(self):
        path = self.repack()
        env = dict(
            os.environ,
            PYTHONPATH=str(ROOT / "src/python"),
            TRACKMANIA_MAC_TITLE="tm-original",
        )
        env.pop("TRACKMANIA_MAC_TITLES_DIR", None)
        result = subprocess.run(
            [sys.executable, "-m", "trackmania_mac.install.game_archive", "apply"]
            + [str(path), str(self.game)],
            env=env,
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("error: This is not the TrackMania Original archive", result.stderr)
        self.assertEqual(os.listdir(self.game), [])


if __name__ == "__main__":
    unittest.main()
