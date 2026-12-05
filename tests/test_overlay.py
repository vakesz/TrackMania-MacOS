import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import stat
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from hang_guard import SUBPROCESS_TIMEOUT

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/python"))

from trackmania_mac.install import overlay  # noqa: E402

EXE = "Game.exe"


def _info(name, kind=tarfile.REGTYPE, data=b"", mode=0o644, link=""):
    info = tarfile.TarInfo(name)
    info.type = kind
    info.mode = mode
    info.size = len(data) if kind == tarfile.REGTYPE else 0
    info.linkname = link
    return info, (io.BytesIO(data) if kind == tarfile.REGTYPE else None)


def file_entry(name, data=b"x", mode=0o644):
    return _info(name, data=data, mode=mode)


def dir_entry(name, mode=0o755):
    return _info(name, kind=tarfile.DIRTYPE, mode=mode)


class OverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-overlay-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.game = self.root / "Program Files" / "Game"
        self.game.mkdir(parents=True)

    def archive(self, entries, name="overlay.tar.gz"):
        path = self.root / name
        with tarfile.open(path, "w:gz") as tar:
            for info, data in entries:
                tar.addfile(info, data)
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def standard(self):
        return [
            file_entry(EXE, b"new exe"),
            dir_entry("GameData"),
            file_entry("GameData/Track.Gbx", b"track"),
            file_entry("Resource/Media/a.dds", b"texture"),
        ]

    def apply(self, entries, remove=(), last=EXE, sha=None):
        path, digest = self.archive(entries)
        overlay.apply(str(path), sha or digest, str(self.game), last, remove)

    def staging_left(self):
        return [p.name for p in self.game.parent.iterdir() if p.name.startswith(".trackmania")]

    def test_merges_over_an_existing_game_folder(self):
        (self.game / EXE).write_bytes(b"old exe")
        (self.game / "GameData").mkdir()
        (self.game / "GameData" / "Track.Gbx").write_bytes(b"")
        (self.game / "GameData" / "Keep.Gbx").write_bytes(b"keep")
        (self.game / "tmn.dat").write_bytes(b"loader")
        self.apply(self.standard(), remove=["tmn.dat", "missing.dll"])
        self.assertEqual((self.game / EXE).read_bytes(), b"new exe")
        self.assertEqual((self.game / "GameData" / "Track.Gbx").read_bytes(), b"track")
        self.assertEqual((self.game / "GameData" / "Keep.Gbx").read_bytes(), b"keep")
        self.assertEqual((self.game / "Resource/Media/a.dds").read_bytes(), b"texture")
        self.assertFalse((self.game / "tmn.dat").exists())
        self.assertEqual((self.game / EXE).stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.staging_left(), [])

    def test_replaces_a_symlinked_file_without_following_it(self):
        outside = self.root / "outside.txt"
        outside.write_bytes(b"outside")
        (self.game / EXE).symlink_to(outside)
        self.apply(self.standard())
        self.assertFalse((self.game / EXE).is_symlink())
        self.assertEqual((self.game / EXE).read_bytes(), b"new exe")
        self.assertEqual(outside.read_bytes(), b"outside")

    def test_refuses_unsafe_archive_entries(self):
        cases = {
            "symlink": [_info("link", kind=tarfile.SYMTYPE, link="/etc/passwd")],
            "hardlink": [file_entry("a"), _info("b", kind=tarfile.LNKTYPE, link="a")],
            "fifo": [_info("pipe", kind=tarfile.FIFOTYPE)],
            "device": [_info("dev", kind=tarfile.CHRTYPE)],
            "absolute": [file_entry("/abs.txt")],
            "parent": [file_entry("../escape.txt")],
            "nested parent": [file_entry("GameData/../../escape.txt")],
            "backslash": [file_entry("a\\b.txt")],
            "dot": [file_entry("./a.txt")],
            "control": [file_entry("a\nb.txt")],
            "duplicate": [file_entry("a.txt"), file_entry("a.txt")],
            "case collision": [file_entry("GameData/a.txt"), file_entry("gamedata/b.txt")],
            "through a file": [file_entry("a"), file_entry("a/b")],
            "file before its folder entry": [file_entry("a/b"), file_entry("a")],
            "setuid": [file_entry("a", mode=0o4755)],
        }
        for label, entries in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                self.apply(self.standard() + entries)
            self.assertFalse((self.game / EXE).exists(), label)
            self.assertEqual(self.staging_left(), [], label)
        self.assertEqual(list(self.game.iterdir()), [])
        self.assertFalse((self.root / "escape.txt").exists())

    def test_refuses_python_files_in_any_case(self):
        for name in (
            "trackmania_mac/session/supervisor.py",
            "json.py",
            "Lib/x.PYC",
            "a.Pyo",
            "site.pth",
            "deep/x.PTH",
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Python files"):
                self.apply(self.standard() + [file_entry(name)])
        self.assertEqual(list(self.game.iterdir()), [])
        self.apply(self.standard() + [file_entry("Scripts/readme.python.txt")])

    def test_refuses_an_archive_that_unpacks_too_large(self):
        def bomb():
            return [file_entry(EXE, b"\0" * (64 * 1024))]

        with self.assertRaisesRegex(ValueError, "times its own size"):
            self.apply(bomb())
        with mock.patch.object(overlay, "MAX_UNPACK_RATIO", 1_000_000):
            self.apply(bomb())
        self.assertEqual(overlay.MAX_UNPACK_RATIO, 16)

    def test_refuses_an_archive_with_too_many_entries(self):
        self.assertEqual(overlay.MAX_ENTRIES, 1_000_000)
        with (
            mock.patch.object(overlay, "MAX_ENTRIES", 3),
            self.assertRaisesRegex(ValueError, "more than 3 entries"),
        ):
            self.apply(self.standard())
        with mock.patch.object(overlay, "MAX_ENTRIES", 4):
            self.apply(self.standard())

    def test_obsolete_files_are_removed_only_after_the_last_file_is_in(self):
        (self.game / EXE).write_bytes(b"old exe")
        (self.game / "tmn.dat").write_bytes(b"loader")
        real_replace = os.replace

        def replace(source, target):
            if Path(target).name == EXE:
                raise OSError("disk full")
            real_replace(source, target)

        with mock.patch.object(overlay.os, "replace", replace), self.assertRaises(OSError):
            self.apply(self.standard(), remove=["tmn.dat"])
        self.assertTrue((self.game / "tmn.dat").exists())
        self.assertEqual((self.game / EXE).read_bytes(), b"old exe")
        self.apply(self.standard(), remove=["tmn.dat"])
        self.assertFalse((self.game / "tmn.dat").exists())
        self.assertEqual((self.game / EXE).read_bytes(), b"new exe")

    def test_refuses_a_digest_mismatch(self):
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.apply(self.standard(), sha="0" * 64)
        with self.assertRaisesRegex(ValueError, "Invalid overlay SHA-256"):
            self.apply(self.standard(), sha="A" * 64)
        self.assertEqual(list(self.game.iterdir()), [])

    def test_refuses_to_merge_through_a_symlinked_folder(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.game / "GameData").symlink_to(elsewhere)
        with self.assertRaisesRegex(ValueError, "Not a plain folder"):
            self.apply(self.standard())
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertFalse((self.game / EXE).exists())

    def test_refuses_a_folder_where_a_file_goes_and_the_reverse(self):
        (self.game / EXE).mkdir()
        with self.assertRaisesRegex(ValueError, "in the way"):
            self.apply(self.standard())
        (self.game / EXE).rmdir()
        (self.game / "GameData").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "Not a plain folder"):
            self.apply(self.standard())

    def test_refuses_a_symlinked_game_folder(self):
        real = self.root / "real"
        real.mkdir()
        link = self.root / "link"
        link.symlink_to(real)
        path, digest = self.archive(self.standard())
        with self.assertRaisesRegex(ValueError, "not a plain folder"):
            overlay.apply(str(path), digest, str(link), EXE)

    def test_the_last_file_must_be_in_the_archive_and_moves_last(self):
        with self.assertRaisesRegex(ValueError, "does not contain Other.exe"):
            self.apply(self.standard(), last="Other.exe")
        with self.assertRaisesRegex(ValueError, "does not contain GameData"):
            self.apply(self.standard(), last="GameData")
        (self.game / EXE).write_bytes(b"old exe")
        moved = []
        real_replace = os.replace

        def replace(source, target):
            moved.append(Path(target).name)
            if len(moved) == 2:
                raise OSError("disk full")
            real_replace(source, target)

        with mock.patch.object(overlay.os, "replace", replace), self.assertRaises(OSError):
            self.apply(self.standard())
        self.assertEqual((self.game / EXE).read_bytes(), b"old exe")
        self.assertNotIn(EXE, moved)
        self.assertEqual(self.staging_left(), [])
        moved.clear()
        with mock.patch.object(overlay.os, "replace", lambda s, t: moved.append(Path(t).name)):
            self.apply(list(reversed(self.standard())))
        self.assertEqual(moved[-1], EXE)

    def test_remove_names_are_checked(self):
        (self.game / "old").mkdir()
        with self.assertRaisesRegex(ValueError, "Refusing to remove a folder"):
            self.apply(self.standard(), remove=["old"])
        # Checked before anything moves, though removal itself comes last.
        self.assertFalse((self.game / EXE).exists())
        with self.assertRaisesRegex(ValueError, "contains GAME.EXE"):
            self.apply(self.standard(), remove=["GAME.EXE"])
        for name in ("a/b", "..", ""):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.apply(self.standard(), remove=[name])
        self.assertTrue((self.game / "old").is_dir())

    def test_sweeps_a_staging_folder_a_killed_run_left(self):
        stale = self.game.parent / (overlay.STAGING_PREFIX + "abc123")
        (stale / "GameData").mkdir(parents=True)
        other = self.game.parent / ".trackmania-mac-other"
        other.mkdir()
        self.apply(self.standard())
        self.assertFalse(stale.exists())
        self.assertTrue(other.is_dir())

    def zip_archive(self, entries, name="overlay.zip"):
        """entries: (name, data or None for a folder, Unix mode or None, compression)."""
        path = self.root / name
        with zipfile.ZipFile(path, "w") as archive:
            for entry_name, data, mode, method in entries:
                info = zipfile.ZipInfo(entry_name)
                info.compress_type = method
                if mode is not None:
                    info.create_system = overlay.ZIP_UNIX
                    info.external_attr = mode << 16
                archive.writestr(info, b"" if data is None else data)
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def zip_standard(self, root="Windows 10 patch"):
        deflate = zipfile.ZIP_DEFLATED
        return [
            (root + "/", None, stat.S_IFDIR | 0o755, zipfile.ZIP_STORED),
            (root + "/readme.txt", b"read me", stat.S_IFREG | 0o644, deflate),
            (root + "/d3d9.dll", b"proxy", stat.S_IFREG | 0o644, deflate),
            (root + "/" + EXE, b"new exe", stat.S_IFREG | 0o644, deflate),
            (root + "/GameData/", None, stat.S_IFDIR | 0o755, zipfile.ZIP_STORED),
            (root + "/GameData/Track.Gbx", b"track", None, deflate),
        ]

    def apply_zip(self, entries, root="Windows 10 patch", skip=("d3d9.dll", "readme.txt"), **kw):
        path, digest = self.zip_archive(entries)
        overlay.apply(str(path), digest, str(self.game), EXE, kw.get("remove", ()), [root], skip)

    def test_unpacks_a_zip_from_its_root_folder_without_the_skipped_files(self):
        (self.game / "tms.dat").write_bytes(b"protected")
        self.apply_zip(self.zip_standard(), remove=["tms.dat"])
        self.assertEqual((self.game / EXE).read_bytes(), b"new exe")
        self.assertEqual((self.game / "GameData/Track.Gbx").read_bytes(), b"track")
        for name in ("d3d9.dll", "readme.txt", "Windows 10 patch", "tms.dat"):
            self.assertFalse((self.game / name).exists(), name)
        self.assertEqual(stat.S_IMODE((self.game / EXE).stat().st_mode), overlay.FILE_MODE)
        self.assertEqual(self.staging_left(), [])

    def test_a_tar_also_takes_a_root_folder_and_skipped_files(self):
        entries = [
            dir_entry("top"),
            file_entry("top/" + EXE, b"new exe"),
            file_entry("top/d3d9.dll", b"proxy"),
        ]
        path, digest = self.archive(entries)
        overlay.apply(str(path), digest, str(self.game), EXE, (), ["top"], ["d3d9.dll"])
        self.assertEqual(sorted(os.listdir(self.game)), [EXE])

    def test_the_format_is_told_by_content_not_by_name(self):
        path, digest = self.zip_archive(self.zip_standard(root="r"), name="overlay.tar.gz")
        overlay.apply(str(path), digest, str(self.game), EXE, (), ["r"], ["d3d9.dll"])
        self.assertTrue((self.game / "readme.txt").is_file())

    def test_refuses_unsafe_zip_entries(self):
        good = self.zip_standard()
        root = "Windows 10 patch/"
        deflate = zipfile.ZIP_DEFLATED
        cases = {
            "files or folders": [(root + "link", b"/etc", stat.S_IFLNK | 0o777, deflate)],
            "files or folders ": [(root + "fifo", b"", stat.S_IFIFO | 0o644, deflate)],
            "files or folders  ": [(root + "x", b"", stat.S_IFDIR | 0o755, deflate)],
            "permissions": [(root + "s.exe", b"x", stat.S_IFREG | 0o4755, deflate)],
            "Unsupported overlay compression": [(root + "b.dat", b"x", None, zipfile.ZIP_BZIP2)],
            "Python files": [(root + "skip.PY", b"x", None, deflate)],
            "outside Windows 10 patch": [("other.txt", b"x", None, deflate)],
            "Unsafe overlay path": [(root + "../x", b"x", None, deflate)],
        }
        for message, extra in cases.items():
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message.strip()):
                    self.apply_zip(good + extra)
                self.assertEqual(os.listdir(self.game), [])

    def test_refuses_an_encrypted_zip_entry(self):
        path, _ = self.zip_archive(self.zip_standard())
        data = bytearray(path.read_bytes())
        # Set the encryption flag of the first entry in its central directory record.
        central = data.index(b"PK\x01\x02")
        data[central + 8] |= 0x1
        path.write_bytes(bytes(data))
        digest = hashlib.sha256(bytes(data)).hexdigest()
        with self.assertRaisesRegex(ValueError, "encrypted"):
            overlay.apply(str(path), digest, str(self.game), EXE, (), ["Windows 10 patch"], ())

    def test_skipped_files_must_be_in_the_archive_and_never_the_last_file(self):
        with self.assertRaisesRegex(ValueError, "should skip"):
            self.apply_zip(self.zip_standard(), skip=["missing.dll"])
        with self.assertRaisesRegex(ValueError, "should skip"):
            self.apply_zip(self.zip_standard(), skip=["GameData"])
        with self.assertRaisesRegex(ValueError, "cannot skip"):
            self.apply_zip(self.zip_standard(), skip=[EXE])
        self.assertEqual(os.listdir(self.game), [])

    def test_a_corrupt_zip_entry_writes_nothing(self):
        stored = [entry[:3] + (zipfile.ZIP_STORED,) for entry in self.zip_standard()]
        path, _ = self.zip_archive(stored)
        data = path.read_bytes().replace(b"new exe", b"bad exe")
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        with self.assertRaises(zipfile.BadZipFile):
            overlay.apply(str(path), digest, str(self.game), EXE, (), ["Windows 10 patch"], ())
        self.assertEqual(os.listdir(self.game), [])
        self.assertEqual(self.staging_left(), [])

    def test_a_zip_counts_toward_the_size_and_entry_limits(self):
        big = [("Windows 10 patch/big.bin", b"\0" * 100000, None, zipfile.ZIP_DEFLATED)]
        with self.assertRaisesRegex(ValueError, "times its own size"):
            self.apply_zip(self.zip_standard() + big)
        with mock.patch.object(overlay, "MAX_ENTRIES", 3), self.assertRaises(ValueError):
            self.apply_zip(self.zip_standard())

    def two_roots(self, *extra):
        return [
            dir_entry("Build"),
            file_entry("Build/" + EXE, b"new exe"),
            file_entry("Build/d3d9.dll", b"proxy"),
            dir_entry("Fix"),
            dir_entry("Fix/GameData"),
            file_entry("Fix/GameData/Sky.dds", b"sky"),
            *extra,
        ]

    def apply_roots(self, entries, roots=("Build", "Fix"), skip=("d3d9.dll",)):
        path, digest = self.archive(entries)
        overlay.apply(str(path), digest, str(self.game), EXE, (), roots, skip)

    def test_several_root_folders_unpack_side_by_side(self):
        (self.game / "GameData").mkdir()
        (self.game / "GameData/Old.dds").write_bytes(b"old")
        self.apply_roots(
            self.two_roots(dir_entry("Build/GameData"), file_entry("Build/GameData/A.dds", b"a"))
        )
        self.assertEqual(sorted(os.listdir(self.game)), [EXE, "GameData"])
        self.assertEqual((self.game / EXE).read_bytes(), b"new exe")
        self.assertEqual(
            sorted(os.listdir(self.game / "GameData")), ["A.dds", "Old.dds", "Sky.dds"]
        )
        self.assertEqual(self.staging_left(), [])

    def test_several_roots_never_supply_the_same_file(self):
        for extra, pattern in (
            ([file_entry("Fix/" + EXE, b"other")], "Colliding overlay paths"),
            ([file_entry("Build/gamedata/x.dds")], "Colliding overlay paths"),
            ([file_entry("Build/GameData", b"file")], "Colliding overlay paths"),
            ([file_entry("Other/x.dds")], "outside Build and Fix"),
        ):
            with self.subTest(name=extra[0][0].name), self.assertRaisesRegex(ValueError, pattern):
                self.apply_roots(self.two_roots(*extra))
            self.assertFalse((self.game / EXE).exists())
        for roots in (("Build", "build"), ("Build", "Build/GameData"), ("Fix/GameData", "Fix")):
            with self.subTest(roots=roots), self.assertRaisesRegex(ValueError, "must differ"):
                self.apply_roots(self.two_roots(), roots=roots)

    def repack(self, top="Repack"):
        """A zip whose game folder sits one folder down, beside a readme."""
        deflate = zipfile.ZIP_DEFLATED
        game = top + "/Game"
        return [
            (top + "/", None, None, zipfile.ZIP_STORED),
            (top + "/Read me.txt", b"read me", None, deflate),
            (game + "/", None, None, zipfile.ZIP_STORED),
            (game + "/" + EXE, b"new exe", None, deflate),
            (game + "/GameData/", None, None, zipfile.ZIP_STORED),
            (game + "/GameData/Track.Gbx", b"track", None, deflate),
            (game + "/GameData/Profiles/", None, None, zipfile.ZIP_STORED),
            (game + "/GameData/Profiles/Bob.Profile.Gbx", b"bob", None, deflate),
            (game + "/GameData/Custom/", None, None, zipfile.ZIP_STORED),
            (game + "/GameData/Custom/Music/", None, None, zipfile.ZIP_STORED),
        ]

    def apply_repack(self, entries, **kw):
        path, digest = self.zip_archive(entries)
        options = dict(
            roots=["Repack/Game"],
            skip=["GameData/Profiles/Bob.Profile.Gbx"],
            ignore=["Repack/Read me.txt"],
            keep_out=["GameData/Profiles", "GameData/Custom"],
        )
        options.update(kw)
        overlay.apply(str(path), digest, str(self.game), EXE, **options)

    def test_folders_above_the_root_and_ignored_files_write_nothing(self):
        self.apply_repack(self.repack())
        self.assertEqual(sorted(os.listdir(self.game)), [EXE, "GameData"])
        # The save folders are linked after the unpack, never written by it.
        self.assertEqual(os.listdir(self.game / "GameData"), ["Track.Gbx"])

    def test_ignored_files_must_be_outside_the_root_and_in_the_archive(self):
        with self.assertRaisesRegex(ValueError, "outside Repack/Game: Repack/Read me.txt"):
            self.apply_repack(self.repack(), ignore=[])
        with self.assertRaisesRegex(ValueError, "should leave out"):
            self.apply_repack(self.repack(), ignore=["Repack/Read me.txt", "Repack/other.txt"])
        # A folder above the root holds no file that is not ignored.
        extra = [("Repack/Old/notes.txt", b"x", None, zipfile.ZIP_DEFLATED)]
        with self.assertRaisesRegex(ValueError, "outside Repack/Game"):
            self.apply_repack(self.repack() + extra)
        self.assertEqual(os.listdir(self.game), [])

    def test_a_file_in_a_kept_out_folder_is_refused_unless_skipped(self):
        with self.assertRaisesRegex(ValueError, "file in a save folder: GameData/Profiles/Bob"):
            self.apply_repack(self.repack(), skip=[])
        # Any case: the volume does not tell the spellings apart.
        with self.assertRaisesRegex(ValueError, "file in a save folder"):
            self.apply_repack(self.repack(), skip=[], keep_out=["gamedata/profiles"])
        self.assertEqual(os.listdir(self.game), [])

    def test_takes_an_open_file_and_reads_it_from_the_start(self):
        path, digest = self.zip_archive(self.zip_standard())
        with path.open("rb") as stream:
            stream.read(10)
            overlay.apply(stream, digest, str(self.game), EXE, (), ["Windows 10 patch"], ())
            self.assertFalse(stream.closed)
        self.assertEqual((self.game / EXE).read_bytes(), b"new exe")

    def test_a_label_names_the_archive_in_errors(self):
        path, _ = self.zip_archive(self.repack())
        with self.assertRaisesRegex(ValueError, "^Game archive SHA-256 mismatch$"):
            overlay.apply(str(path), "0" * 64, str(self.game), EXE, label="Game archive")
        with self.assertRaisesRegex(ValueError, "^Game archive entry outside Repack/Game"):
            self.apply_repack(self.repack(), ignore=[], label="Game archive")
        with self.assertRaisesRegex(ValueError, "^The game archive does not contain Other.exe"):
            path, digest = self.zip_archive(self.repack())
            overlay.apply(
                str(path),
                digest,
                str(self.game),
                "Other.exe",
                roots=["Repack/Game"],
                ignore=["Repack/Read me.txt"],
                label="Game archive",
            )

    def test_command_line_takes_several_roots(self):
        path, digest = self.archive(self.two_roots())
        command = [
            sys.executable,
            "-m",
            "trackmania_mac.install.overlay",
            "apply",
            str(path),
            digest,
            str(self.game),
            "--last",
            EXE,
            "--root",
            "Build",
            "--root",
            "Fix",
            "--skip",
            "d3d9.dll",
        ]
        env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src/python")}
        result = subprocess.run(
            command, env=env, capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.game / "GameData/Sky.dds").is_file())

    def test_command_line_reports_errors(self):
        path, digest = self.archive(self.standard())
        command = [
            sys.executable,
            "-m",
            "trackmania_mac.install.overlay",
            "apply",
            str(path),
            digest,
            str(self.game),
            "--last",
            EXE,
            "--remove",
            "tmn.dat",
        ]
        env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src/python")}
        ok = subprocess.run(
            command, env=env, capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual((self.game / EXE).read_bytes(), b"new exe")
        bad = subprocess.run(
            command[:5] + ["0" * 64] + command[6:],
            env=env,
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        self.assertEqual(bad.returncode, 1)
        self.assertIn("error: Overlay archive SHA-256 mismatch", bad.stderr)


if __name__ == "__main__":
    unittest.main()
