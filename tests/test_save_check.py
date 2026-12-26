"""The saves check of a keep-saves uninstall, compared with the algorithm it replaced."""

import collections
import os
from pathlib import Path
import random
import socket
import tempfile
import unicodedata
import unittest
from unittest import mock

from trackmania_mac.guard import managed_paths

INSIDE = "drive_c/old-saves"


def reference_check(prefix, max_depth=32, max_entries=200_000):
    """check_prefix_saves as it was: every entry resolved from the root. Do not optimise."""
    entries = 0

    def inspect(path, ancestors=(), depth=0):
        nonlocal entries
        entries += 1
        if entries > max_entries:
            raise RuntimeError(
                f"The save tree is too large to verify safely (>{max_entries}) before removal; "
                "back up user files manually and remove the prefix yourself"
            )
        if depth > max_depth:
            raise RuntimeError(
                f"The save tree nests deeper than {max_depth} levels; back up user files "
                "manually before removal"
            )
        resolved = path.resolve(strict=True)
        if resolved in ancestors:
            raise ValueError(f"Cyclic save location: {str(path)!r}")
        if resolved.is_dir():
            for child in path.iterdir():
                inspect(child, ancestors + (resolved,), depth + 1)
        elif prefix in resolved.parents:
            raise ValueError(f"Back up user files before uninstalling: {str(path)!r}")

    names = managed_paths.save_dir_names()
    checked = set()
    for documents in managed_paths.profile_documents(prefix):
        resolved = documents.resolve(strict=True)
        if resolved in checked:
            continue
        checked.add(resolved)
        if resolved == prefix or prefix in resolved.parents:
            inspect(documents)
        else:
            for name in names:
                if os.path.lexists(documents / name):
                    inspect(documents / name)


def outcome(check, *args):
    try:
        check(*args)
    except (OSError, RuntimeError, ValueError) as error:
        return f"{type(error).__name__}: {error}"
    return "allowed"


class SaveCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-saves-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.make("home")

    def make(self, name, linked=True):
        """A prefix whose Documents is a link to the saves, or a folder holding them."""
        self.prefix = self.base / name / "prefix"
        profile = self.prefix / "drive_c/users/player"
        profile.mkdir(parents=True)
        (self.prefix / INSIDE).mkdir()
        (self.prefix / INSIDE / "replay").write_text("keep")
        if linked:
            userdata = self.base / name / "userdata"
            userdata.mkdir()
            (profile / "Documents").symlink_to(userdata)
        else:
            userdata = profile / "Documents"
            userdata.mkdir()
        self.saves = userdata / "TmForever"
        self.saves.mkdir()

    def check(self, max_depth=32, max_entries=200_000):
        """The outcome, after requiring the same one from the reference."""
        expected = outcome(reference_check, self.prefix, max_depth, max_entries)
        with (
            mock.patch.object(managed_paths, "MAX_SAVE_DEPTH", max_depth),
            mock.patch.object(managed_paths, "MAX_SAVE_ENTRIES", max_entries),
        ):
            self.assertEqual(outcome(managed_paths.check_prefix_saves, self.prefix), expected)
        return expected

    def test_limits_are_unchanged(self):
        self.assertEqual(managed_paths.MAX_SAVE_DEPTH, 32)
        self.assertEqual(managed_paths.MAX_SAVE_ENTRIES, 200_000)

    def test_links(self):
        inside, saves = self.prefix / INSIDE, self.saves
        (saves / "Tracks").mkdir()
        (self.base / "outside").mkdir()
        (self.base / "outside/file").write_text("other")
        (self.base / "back").symlink_to(inside)
        cases = {
            "file in the prefix": (inside / "replay", "Back up"),
            "folder in the prefix": (inside, "Back up"),
            "the prefix itself": (self.prefix, "Back up"),
            "chain into the prefix": (self.base / "back", "Back up"),
            "outside": (self.base / "outside", "allowed"),
            "outside file": (self.base / "outside/file", "allowed"),
            "broken": (self.base / "missing", "FileNotFoundError"),
            "through a file": (self.base / "outside/file/x", "NotADirectoryError"),
            "to itself": ("link", "/link'"),
            "to its own folder": (saves, "Cyclic"),
            "to a parent": (saves.parent, "Cyclic"),
        }
        for name, (target, expected) in cases.items():
            for folder in (saves, saves / "Tracks"):
                link = folder / "link"
                forms = (
                    [target] if name == "to itself" else [target, os.path.relpath(target, folder)]
                )
                for form in forms:
                    with self.subTest(name=name, form=str(form)):
                        link.symlink_to(form)
                        self.addCleanup(link.unlink, missing_ok=True)
                        result = self.check()
                        link.unlink()
                        self.assertIn(expected, result)

    def test_folder_reached_again_below_a_link_is_cyclic(self):
        # The saves are a link to a/b, and a/b/up leads to a: a's plain child b is the repeat.
        nested = self.base / "a/b"
        nested.mkdir(parents=True)
        (nested / "up").symlink_to(self.base / "a")
        self.saves.rmdir()
        self.saves.symlink_to(nested)
        self.assertRegex(self.check(), "Cyclic save location: .*/up/b'")

    def test_saves_in_the_prefix(self):
        self.make("live", linked=False)
        (self.saves / "Tracks").mkdir()
        self.assertEqual(self.check(), "allowed")
        (self.saves / "Tracks/track").write_text("keep")
        self.assertRegex(self.check(), "Back up .*/Tracks/track'")

    def test_fifo_and_socket(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as short:  # a socket path has a short limit
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(f"{short}/s")
            for linked, expected in ((True, "allowed"), (False, "Back up")):
                with self.subTest(linked=linked):
                    self.make(f"special-{linked}", linked)
                    os.mkfifo(self.saves / "fifo")
                    self.assertIn(expected, self.check())
                    (self.saves / "fifo").unlink()
                    os.rename(f"{short}/s", self.saves / "socket")
                    self.assertIn(expected, self.check())
                    os.rename(self.saves / "socket", f"{short}/s")

    def test_unreadable_folder(self):
        locked = self.saves / "locked"
        locked.mkdir()
        (locked / "replay").write_text("keep")
        self.addCleanup(locked.chmod, 0o755)
        # Listing fails on the folder; without search permission it is the file that fails.
        for mode, name in ((0o000, "locked"), (0o300, "locked"), (0o600, "replay")):
            with self.subTest(mode=oct(mode)):
                locked.chmod(mode)
                self.assertRegex(self.check(), f"PermissionError: .*/{name}'")

    def test_depth_limit(self):
        folder = self.saves
        for _ in range(3):
            folder /= "d"
            folder.mkdir()
        for kind in ("folder", "file", "link"):
            with self.subTest(kind=kind):
                entry = folder / "last"  # four levels below the saves folder
                if kind == "folder":
                    entry.mkdir()
                elif kind == "file":
                    entry.write_text("x")
                else:
                    entry.symlink_to("/usr/share/dict")
                deepest = 5 if kind == "link" else 4  # the linked folder has entries of its own
                self.assertEqual(self.check(max_depth=deepest), "allowed")
                self.assertIn("nests deeper than 3 levels", self.check(max_depth=3))
                if entry.is_dir() and not entry.is_symlink():
                    entry.rmdir()
                else:
                    entry.unlink()

    def test_entry_limit(self):
        (self.saves / "folder").mkdir()
        for index in range(4):
            (self.saves / "folder" / str(index)).write_text("x")
        # The saves folder itself, one folder and four files.
        self.assertEqual(self.check(max_entries=6), "allowed")
        self.assertIn("too large to verify safely (>5)", self.check(max_entries=5))
        os.symlink("/usr/share/dict/words", self.saves / "link")
        self.assertEqual(self.check(max_entries=7), "allowed")
        self.assertIn("too large to verify safely (>6)", self.check(max_entries=6))

    def test_names_differing_in_case_or_normalisation(self):
        composed = unicodedata.normalize("NFC", "Spät")
        (self.prefix / "drive_c" / composed).mkdir()
        (self.prefix / "drive_c" / composed / "replay").write_text("keep")
        (self.saves / "TRACKS").mkdir()
        (self.saves / unicodedata.normalize("NFD", "Rücken")).write_text("x")
        self.assertEqual(self.check(), "allowed")
        for target in (
            self.prefix / "DRIVE_C/OLD-SAVES",
            self.prefix / "drive_c" / unicodedata.normalize("NFD", composed),
            self.saves / "tracks",
        ):
            # Whether these exist depends on the volume; the outcome must match either way.
            with self.subTest(target=target):
                (self.saves / "link").symlink_to(target)
                self.check()
                (self.saves / "link").unlink()

    def test_file_swapped_for_a_link_after_the_listing_is_refused(self):
        replay = self.saves / "replay"
        replay.write_text("x")
        real_lstat = os.lstat

        def swap(path, **kwargs):
            if os.fspath(path) == str(replay) and not replay.is_symlink():
                with mock.patch.object(os, "lstat", real_lstat):
                    replay.unlink()
                    replay.symlink_to(self.prefix / INSIDE / "replay")
            return real_lstat(path, **kwargs)

        with mock.patch.object(os, "lstat", swap):
            result = outcome(managed_paths.check_prefix_saves, self.prefix)
        self.assertIn("Back up", result)

    def test_folder_moved_into_the_prefix_during_the_check_is_refused(self):
        # As sync_game_save_links does for a title whose userdata is inside this prefix.
        # The walk names folders through the Documents link, so the patches compare names.
        tracks = self.saves / "Tracks"
        moved = self.prefix / INSIDE / "Tracks"
        real_lstat, real_iterdir = os.lstat, Path.iterdir

        def move():
            tracks.rename(moved)
            tracks.symlink_to(moved)

        def before_the_walk(path, **kwargs):
            info = real_lstat(path, **kwargs)
            if os.fspath(path) == str(tracks) and not moved.exists():
                move()
            return info

        def during_the_walk(folder):
            if folder.name == tracks.name and not moved.exists():
                move()
            return real_iterdir(folder)

        def after_the_listing(folder):
            children = list(real_iterdir(folder))
            if folder.name == tracks.name and not moved.exists():
                move()
            return children

        for patch in (
            mock.patch.object(os, "lstat", before_the_walk),
            mock.patch.object(Path, "iterdir", during_the_walk),
            mock.patch.object(Path, "iterdir", after_the_listing),
        ):
            with self.subTest(patch=patch.attribute):
                tracks.mkdir()
                (tracks / "track").write_text("keep")
                with patch:
                    result = outcome(managed_paths.check_prefix_saves, self.prefix)
                self.assertRegex(result, "changed during the check, try again: .*/Tracks'")
                tracks.unlink()
                (moved / "track").unlink()
                moved.rmdir()

    def test_folder_replaced_by_another_during_the_check_is_refused(self):
        tracks = self.saves / "Tracks"
        tracks.mkdir()
        real_iterdir = Path.iterdir

        def replace(folder):
            children = list(real_iterdir(folder))
            if folder.name == tracks.name:
                tracks.rename(self.prefix / INSIDE / "Tracks")
                tracks.mkdir()
            return children

        with mock.patch.object(Path, "iterdir", replace):
            result = outcome(managed_paths.check_prefix_saves, self.prefix)
        self.assertIn("changed during the check", result)

    def test_plain_files_are_looked_up_once(self):
        folder = self.saves / "Tracks/Replays"
        folder.mkdir(parents=True)
        for index in range(50):
            (folder / str(index)).write_text("x")
        real_lstat = os.lstat
        calls = collections.Counter()

        def count(path, **kwargs):
            calls[os.path.dirname(path)] += 1
            return real_lstat(path, **kwargs)

        with mock.patch.object(os, "lstat", count):
            managed_paths.check_prefix_saves(self.prefix)
        self.assertEqual(calls[str(folder)], 50)
        # A folder is also looked up before and after its walk.
        self.assertEqual(calls[str(folder.parent)], 3)

    def grow(self, rng):
        """Fill the saves with a random tree of folders, files, links and special entries."""
        folders, made = [self.saves], [self.saves]
        names = ["a", "B", "Spät", unicodedata.normalize("NFD", "Rücken"), "x y", "d.e"]
        targets = [self.prefix / INSIDE, self.prefix / INSIDE / "replay", self.base / "missing"]
        targets += [Path("/usr/share/dict"), Path("/etc/hosts")]
        dangerous = rng.random() < 0.6
        locked = []
        for _ in range(rng.randint(3, 25)):
            entry = rng.choice(folders) / f"{rng.choice(names)}{rng.randint(0, 5)}"
            if os.path.lexists(entry):
                continue
            kind = rng.random()
            if kind < 0.4:
                entry.mkdir()
                folders.append(entry)
                if dangerous and rng.random() < 0.05:
                    locked.append(entry)
            elif kind < 0.7:
                entry.write_text("x")
            elif kind < 0.75:
                os.mkfifo(entry)
            elif dangerous:
                target = rng.choice(targets + made)
                entry.symlink_to(
                    os.path.relpath(target, entry.parent) if rng.random() < 0.3 else target
                )
            else:
                entry.symlink_to(rng.choice(targets[-2:]))
            made.append(entry)
        for entry in reversed(locked):  # a folder inside a locked one goes first
            entry.chmod(rng.choice((0o000, 0o300, 0o600)))
        return locked

    def test_generated_trees_have_the_reference_outcome(self):
        seen = collections.Counter()
        for seed in range(200):
            rng = random.Random(seed)
            self.make(f"tree-{seed}", linked=rng.random() < 0.8)
            locked = self.grow(rng)
            try:
                with self.subTest(seed=seed):
                    result = self.check()
                    seen[result.split(":")[0] + (" cyclic" if "Cyclic" in result else "")] += 1
                    self.check(max_depth=rng.randint(1, 4))
                    self.check(max_entries=rng.randint(1, 20))
            finally:
                for entry in locked:
                    entry.chmod(0o755)
        # Without all of these the comparison would prove little.
        for kind in ("allowed", "ValueError", "ValueError cyclic", "FileNotFoundError"):
            self.assertGreater(seen[kind], 5, seen)
        self.assertGreater(seen["PermissionError"], 0, seen)


if __name__ == "__main__":
    unittest.main()
