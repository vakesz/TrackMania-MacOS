"""The checks shared by the overlay, track pack and game archive front ends.

Each front end keeps one smoke case that its own wording reaches the user;
every rule of install/archives.py is checked here, once.
"""

import io
import stat
import sys
import tarfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/python"))

from trackmania_mac.install import archives  # noqa: E402


def zip_of(name, data=b"x", *, method=zipfile.ZIP_DEFLATED, mode=None, encrypted=False):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo(name)
        info.compress_type = method
        if mode is not None:
            info.create_system = archives.ZIP_UNIX
            info.external_attr = mode << 16
        archive.writestr(info, data)
    raw = bytearray(buffer.getvalue())
    if encrypted:
        # Set the encryption flag in the central directory record.
        raw[raw.index(b"PK\x01\x02") + 8] |= 0x1
    return zipfile.ZipFile(io.BytesIO(bytes(raw)))


def tar_of(name, kind=tarfile.REGTYPE, link=""):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(name)
        info.type, info.linkname = kind, link
        archive.addfile(info, io.BytesIO(b"") if kind == tarfile.REGTYPE else None)
    return tarfile.open(fileobj=io.BytesIO(buffer.getvalue()))


class ZipEntryTests(unittest.TestCase):
    def test_refused_entries(self):
        S = stat
        cases = {
            "must not be encrypted": zip_of("a", encrypted=True),
            "Unsupported zip compression": zip_of("a", method=zipfile.ZIP_BZIP2),
            "must be files or folders": zip_of("a", mode=S.S_IFLNK | 0o777),
            "must be files or folders ": zip_of("a", mode=S.S_IFIFO | 0o644),
            "must be files or folders  ": zip_of("a", mode=S.S_IFCHR | 0o644),
            "must be files or folders   ": zip_of("a", mode=S.S_IFDIR | 0o755),  # a dir as a file
            "must be files or folders    ": zip_of("a/", mode=S.S_IFREG | 0o644),  # a file as a dir
        }
        for message, archive in cases.items():
            with self.subTest(message):
                with self.assertRaisesRegex(ValueError, message.strip()) as caught:
                    list(archives.zip_entries(archive, "Zip"))
                self.assertRegex(str(caught.exception), r"^(Zip |Unsupported zip)")

    def test_accepted_entries_report_their_kind_size_and_mode(self):
        files = list(archives.zip_entries(zip_of("a/b.txt", b"four", mode=stat.S_IFREG | 0o755)))
        self.assertEqual(
            [(e.name, e.is_dir, e.size, e.mode & 0o777) for e in files],
            [("a/b.txt", False, 4, 0o755)],
        )
        # A folder has no size.
        plain = list(archives.zip_entries(zip_of("d/", b"")))
        self.assertEqual([(e.is_dir, e.size) for e in plain], [(True, 0)])
        stored = list(archives.zip_entries(zip_of("s", method=zipfile.ZIP_STORED)))
        self.assertEqual(stored[0].open().read(), b"x")


class TarEntryTests(unittest.TestCase):
    def test_only_files_and_folders(self):
        for label, kind, link in (
            ("symlink", tarfile.SYMTYPE, "/etc/passwd"),
            ("hardlink", tarfile.LNKTYPE, "a"),
            ("fifo", tarfile.FIFOTYPE, ""),
            ("device", tarfile.CHRTYPE, ""),
        ):
            with self.subTest(label):
                with self.assertRaisesRegex(ValueError, "^Tar entries must be files or folders"):
                    list(archives.tar_entries(tar_of("a", kind, link), "Tar"))
        self.assertEqual([e.name for e in archives.tar_entries(tar_of("a"))], ["a"])
        folder = list(archives.tar_entries(tar_of("d", tarfile.DIRTYPE)))
        self.assertEqual([(e.is_dir, e.size) for e in folder], [(True, 0)])


class MemberNameTests(unittest.TestCase):
    def test_unsafe_names(self):
        for name in (
            "",
            "/",
            "/abs.txt",
            "../escape",
            "a/../../escape",
            "a/./b",
            "./a",
            "a//b",
            "a\\b",
            "a\nb",
            "a\x7fb",
            "a\x00b",
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "^Unsafe pack path") as caught:
                    archives.member_name(name, "pack")
                self.assertNotIn("\n", str(caught.exception))

    def test_safe_names_are_returned_without_a_folder_slash(self):
        self.assertEqual(archives.member_name("a/b.txt"), "a/b.txt")
        self.assertEqual(archives.member_name("GameData/"), "GameData")
        self.assertEqual(archives.member_name("zoë café/ü.Gbx"), "zoë café/ü.Gbx")

    def test_fold_matches_case_and_unicode_normalisation(self):
        self.assertEqual(archives.fold("GameData/A.Gbx"), archives.fold("gamedata/a.gbx"))
        self.assertEqual(archives.fold("café"), archives.fold("café"))
        self.assertNotEqual(archives.fold("a"), archives.fold("b"))


if __name__ == "__main__":
    unittest.main()
