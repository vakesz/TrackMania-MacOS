"""Moving an install from the folders of earlier releases into ~/Library/TrackManiaMacOS.

Every fixture lives under a temporary HOME in /private/tmp; nothing here touches
the real ~/Games or ~/Library. The saves invariant comes first: whatever fails,
and wherever a run stops, every save file exists exactly once, unchanged and
never copied (same inode), under its old or its new folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import pwd
import shutil as shutil_module
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trackmania_mac import legacy, markers
from trackmania_mac.guard import managed_paths, operation_guard, relocate, uninstall
from trackmania_mac.hub import paths as hub_paths
from trackmania_mac.hub import registry, state
from trackmania_mac.install import connect as connect_module

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "src/shell/cli/trackmania-mac"
TITLES = {title.id: title for title in registry.load_all(ROOT / "config/titles")}
LEGACY_IDS = sorted(title.id for title in TITLES.values() if title.legacy_prefix_subdir)


class Crash(BaseException):
    """The process dies here: nothing after it runs, not even a rollback."""


def quoted(path) -> str:
    """PATH as the wrapper writes it: printf %q in this locale."""
    return subprocess.run(
        ["/bin/bash", "-c", 'printf "%q" "$1"', "_", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def failing_at(original, step, error):
    """ORIGINAL, except that call number STEP (1-based) raises ERROR instead."""
    calls = []

    def wrapper(*arguments):
        calls.append(arguments)
        if len(calls) == step:
            raise error
        return original(*arguments)

    return wrapper


class Legacy:
    """A HOME laid out the way earlier releases left it."""

    def __init__(self, home: Path):
        self.home = home
        self.support = home / "Library/Application Support/TMNF"
        self.cache = home / "Library/Caches/TMNF"
        self.logs = home / "Library/Logs/TMNF"
        self.data = home / "Library/TrackManiaMacOS"

    def root(self, title_id):
        return self.home / "Games" / TITLES[title_id].legacy_prefix_subdir

    def userdata(self, title_id):
        return self.root(title_id) / "UserData"

    def install(self, title_id, saves=True, documents=None):
        title = TITLES[title_id]
        prefix = self.root(title_id) / "prefix"
        profile = prefix / "drive_c/users/player"
        profile.mkdir(parents=True)
        (prefix / ".tmnf-prefix").write_text(title.prefix_marker + "\n")
        (prefix / "system.reg").write_text("WINE REGISTRY Version 2\n")
        dosdevices = prefix / "dosdevices"
        dosdevices.mkdir()
        (dosdevices / "c:").symlink_to("../drive_c")
        (dosdevices / "z:").symlink_to("/")
        userdata = self.userdata(title_id)
        userdata.mkdir(parents=True)
        # setup_documents links the resolved UserData path, absolute.
        target = documents if documents is not None else userdata.resolve()
        (profile / "Documents").symlink_to(target, target_is_directory=True)
        (profile / "My Documents").symlink_to(target, target_is_directory=True)
        game = prefix / "drive_c/Program Files (x86)" / title.game_dir_name / title.game_exe
        game.parent.mkdir(parents=True)
        game.write_bytes(b"MZ")
        if saves:
            for name in title.save_dirs[:2]:
                replay = userdata / name / "Replays/race.Gbx"
                replay.parent.mkdir(parents=True, exist_ok=True)
                replay.write_bytes(os.urandom(64))
            (userdata / title.user_subdir / "Config").mkdir(parents=True, exist_ok=True)
            (userdata / title.user_subdir / "Config/Default.SystemConfig.Gbx").write_text("cfg")
        launcher = self.support / "launchers" / title_id
        (launcher / "config").mkdir(parents=True)
        (launcher / ".tmnf-launcher").touch()
        (launcher / "config/installation.sh").write_text("# settings\n")
        return prefix

    def shared(self):
        (self.support / "runtime/0.4.3/bin").mkdir(parents=True)
        (self.support / "runtime/0.4.3/bin/wine").write_text("wine")
        (self.support / "icons").mkdir()
        (self.support / "icons/tmnf.icns").write_text("icon")
        (self.cache / "games/tmu").mkdir(parents=True)
        (self.cache / "directx_Jun2010_redist.exe").write_text("dx")
        (self.cache / "build/0123/.git").mkdir(parents=True)
        self.logs.mkdir(parents=True)
        (self.logs / "play.log").write_text("log")

    def save_trees(self):
        """Where each title's saves are, old or new, as {title: path}."""
        found = {}
        for title_id in LEGACY_IDS:
            places = [
                path
                for path in (self.userdata(title_id), self.data / "saves" / title_id)
                if os.path.lexists(path)
            ]
            assert len(places) <= 1, places
            if places:
                found[title_id] = places[0]
        return found


def fingerprint(folder: Path) -> dict:
    """Every file below FOLDER: content digest, inode, size and modification time."""
    result = {}
    for directory, _directories, files in os.walk(folder):
        for name in files:
            path = Path(directory) / name
            info = os.lstat(path)
            result[str(path.relative_to(folder))] = (
                hashlib.sha256(path.read_bytes()).hexdigest(),
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
            )
    return result


def tree(folder: Path) -> dict:
    """Name-for-name and byte-for-byte picture of FOLDER, links not followed."""
    result = {}
    for directory, directories, files in os.walk(folder):
        for name in directories + files:
            path = Path(directory) / name
            info = os.lstat(path)
            relative = str(path.relative_to(folder))
            if stat.S_ISLNK(info.st_mode):
                result[relative] = ("link", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                result[relative] = ("dir", stat.S_IMODE(info.st_mode))
            else:
                result[relative] = ("file", path.read_bytes(), stat.S_IMODE(info.st_mode))
    return result


class Base(unittest.TestCase):
    # A home folder name to test with; None uses the temporary folder itself.
    HOME_NAME: str | None = None

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            dir="/private/tmp", prefix="trackmania-mac-relocate-"
        )
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        if self.HOME_NAME:
            self.home = self.home / self.HOME_NAME
            self.home.mkdir()
        self.legacy = Legacy(self.home)
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("TRACKMANIA_MAC_", "TMNF_")) and key != "HOME"
        }
        environment["HOME"] = str(self.home)
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.messages = []

    def migrate(self, **kwargs):
        return relocate.migrate(home=self.home, report=self.messages.append, **kwargs)

    def crash_at(self, step):
        """Run the move until the process dies at rename number STEP (1-based)."""
        dies = failing_at(relocate._move, step, Crash())
        with (
            mock.patch.object(relocate, "_move", dies),
            mock.patch.object(relocate, "_rollback", side_effect=Crash()),
        ):
            with self.assertRaises(Crash):
                self.migrate()

    def clear_home(self):
        for child in list(self.home.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil_module.rmtree(child)
            else:
                child.unlink()

    def install_everything(self):
        for title_id in LEGACY_IDS:
            self.legacy.install(title_id)
        self.legacy.shared()


class SavesAreNeverLostTests(Base):
    """The invariant behind the whole design, through every failure point."""

    def setUp(self):
        super().setUp()
        self.install_everything()
        self.before = {
            title_id: fingerprint(path) for title_id, path in self.legacy.save_trees().items()
        }
        self.assertEqual(sorted(self.before), LEGACY_IDS)
        self.steps = len(relocate.plan(self.home, os.environ, deep=True).moves)
        self.assertGreater(self.steps, len(LEGACY_IDS) * 2)

    def assert_saves_intact(self):
        found = self.legacy.save_trees()
        self.assertEqual(sorted(found), LEGACY_IDS)
        for title_id, path in found.items():
            self.assertEqual(fingerprint(path), self.before[title_id], title_id)

    def assert_old_layout(self):
        for title_id in LEGACY_IDS:
            self.assertTrue(self.legacy.userdata(title_id).is_dir(), title_id)
            self.assertTrue((self.legacy.root(title_id) / "prefix/.tmnf-prefix").is_file())
        self.assertFalse(os.path.lexists(self.legacy.data / relocate.JOURNAL))
        self.assertFalse(os.path.lexists(self.legacy.data / "games"))
        self.assertFalse(os.path.lexists(self.legacy.data / "saves"))

    def assert_new_layout(self):
        for title_id in LEGACY_IDS:
            saves = self.legacy.data / "saves" / title_id
            prefix = self.legacy.data / "games" / title_id / "prefix"
            self.assertTrue(saves.is_dir(), title_id)
            self.assertTrue((prefix / ".tmnf-prefix").is_file(), title_id)
            # Adopted at the move; the earlier name stays for that release's launcher.
            self.assertTrue((prefix / markers.PREFIX).is_file(), title_id)
            documents = prefix / "drive_c/users/player/Documents"
            self.assertEqual(documents.resolve(strict=True), saves.resolve())
        self.assertFalse(os.path.lexists(self.legacy.data / relocate.JOURNAL))
        self.assertFalse(os.path.lexists(self.home / "Games"))

    def test_a_clean_run_moves_every_save_without_copying(self):
        self.assertEqual(self.migrate(), self.steps)
        self.assert_saves_intact()
        self.assert_new_layout()

    def test_a_failure_at_any_step_puts_everything_back(self):
        original = relocate._move
        for failing in range(self.steps):
            with self.subTest(step=failing):
                flaky = failing_at(original, failing + 1, OSError(5, "injected failure"))
                with mock.patch.object(relocate, "_move", flaky):
                    with self.assertRaisesRegex(OSError, "put back"):
                        self.migrate()
                self.assert_saves_intact()
                self.assert_old_layout()

    def test_a_failing_rename_inside_the_kernel_call_is_rolled_back(self):
        original = managed_paths.rename_exclusive
        for failing in range(self.steps):
            with self.subTest(step=failing):
                # Call 1 publishes the journal; rollback renames after the failure pass.
                flaky = failing_at(original, failing + 2, OSError(28, "No space left"))

                with mock.patch.object(managed_paths, "rename_exclusive", flaky):
                    with self.assertRaises(OSError):
                        self.migrate()
                self.assert_saves_intact()
                self.assert_old_layout()

    def test_a_crash_at_any_step_resumes_to_the_new_layout(self):
        original = relocate._move
        for failing in range(self.steps):
            with self.subTest(step=failing):
                # Each round starts from the old layout again.
                self.assertTrue(
                    self.legacy.userdata(LEGACY_IDS[0]).exists(),
                    "the previous round left no old layout",
                )
                dies = failing_at(original, failing + 1, Crash())
                with (
                    mock.patch.object(relocate, "_move", dies),
                    mock.patch.object(relocate, "_rollback", side_effect=Crash()),
                ):
                    with self.assertRaises(Crash):
                        self.migrate()
                self.assertTrue((self.legacy.data / relocate.JOURNAL).is_file())
                self.assert_saves_intact()
                self.assertEqual(relocate.status(self.home)["state"], "pending")
                self.migrate()
                self.assert_saves_intact()
                self.assert_new_layout()
                self.reset()

    def test_a_crash_after_the_moves_finishes_on_the_next_run(self):
        with mock.patch.object(managed_paths, "remap_links", side_effect=Crash()):
            with self.assertRaises(Crash):
                self.migrate()
        self.assert_saves_intact()
        self.assertTrue((self.legacy.data / relocate.JOURNAL).is_file())
        self.migrate()
        self.assert_saves_intact()
        self.assert_new_layout()

    def test_a_resume_that_fails_again_keeps_its_record(self):
        original = relocate._move
        calls = []

        def dies(move, created):
            calls.append(move)
            if len(calls) == 2:
                raise Crash()
            return original(move, created)

        with (
            mock.patch.object(relocate, "_move", dies),
            mock.patch.object(relocate, "_rollback", side_effect=Crash()),
        ):
            with self.assertRaises(Crash):
                self.migrate()
        with mock.patch.object(relocate, "_move", side_effect=OSError(5, "again")):
            with self.assertRaisesRegex(OSError, "stopped again"):
                self.migrate()
        self.assertTrue((self.legacy.data / relocate.JOURNAL).is_file())
        self.assert_saves_intact()
        self.migrate()
        self.assert_saves_intact()
        self.assert_new_layout()

    def test_a_resume_never_acts_on_a_folder_it_did_not_record(self):
        original = relocate._move
        calls = []

        def dies(move, created):
            calls.append(move)
            if len(calls) == 3:
                raise Crash()
            return original(move, created)

        with (
            mock.patch.object(relocate, "_move", dies),
            mock.patch.object(relocate, "_rollback", side_effect=Crash()),
        ):
            with self.assertRaises(Crash):
                self.migrate()
        # Someone replaces a moved saves folder with another folder of the same name.
        journal = json.loads((self.legacy.data / relocate.JOURNAL).read_text())
        moved = next(item for item in journal["moves"][:2] if item["kind"] == "saves")
        target = Path(moved["target"])
        target.rename(target.with_name("elsewhere"))
        target.mkdir()
        (target / "other").write_text("not ours")
        picture = tree(self.home)
        with self.assertRaisesRegex(relocate.Blocked, "no longer at"):
            self.migrate()
        self.assertEqual(tree(self.home), picture)
        self.assertEqual(relocate.status(self.home)["state"], "blocked")

    def test_a_target_created_after_the_check_is_never_replaced(self):
        original = managed_paths.rename_exclusive
        intruder = self.legacy.data / "saves" / LEGACY_IDS[-1]

        def race(source, target):
            # Another process creates the folder between the check and the rename.
            if Path(target) == intruder:
                intruder.mkdir(parents=True, exist_ok=True)
            return original(source, target)

        with mock.patch.object(managed_paths, "rename_exclusive", race):
            with self.assertRaisesRegex(OSError, "put back"):
                self.migrate()
        self.assertTrue(intruder.is_dir())
        # The rollback could not remove saves/ while the intruder was in it.
        intruder.rmdir()
        intruder.parent.rmdir()
        self.assert_saves_intact()
        self.assert_old_layout()

    def test_rename_exclusive_refuses_an_existing_empty_folder(self):
        source = self.home / "source"
        source.mkdir()
        (source / "save").write_text("keep")
        target = self.home / "target"
        target.mkdir()
        with self.assertRaises(FileExistsError):
            managed_paths.rename_exclusive(source, target)
        self.assertEqual((source / "save").read_text(), "keep")

    def test_a_crash_partway_through_a_rollback_resumes_forward(self):
        original = managed_paths.rename_exclusive
        state = {"moves": 0, "back": 0}

        def flaky(source, target):
            if "TrackManiaMacOS" in str(target) and not str(target).endswith(relocate.JOURNAL):
                state["moves"] += 1
                if state["moves"] == 4:
                    raise OSError(5, "injected failure")
            elif "TrackManiaMacOS" in str(source):
                state["back"] += 1
                if state["back"] == 2:
                    raise Crash()
            return original(source, target)

        with mock.patch.object(managed_paths, "rename_exclusive", flaky):
            with self.assertRaises(Crash):
                self.migrate()
        self.assertTrue((self.legacy.data / relocate.JOURNAL).is_file())
        self.assert_saves_intact()
        self.migrate()
        self.assert_saves_intact()
        self.assert_new_layout()

    def test_a_rollback_that_finds_another_folder_keeps_the_record(self):
        original = relocate._move
        calls = []

        def swap_then_fail(move, created):
            calls.append(move)
            if len(calls) == 2:
                # The first moved folder is replaced by another one of the same name.
                first = calls[0].target
                first.rename(first.with_name(first.name + "-elsewhere"))
                first.mkdir()
                raise OSError(5, "injected failure")
            return original(move, created)

        with mock.patch.object(relocate, "_move", swap_then_fail):
            with self.assertRaisesRegex(OSError, "could not be moved back"):
                self.migrate()
        self.assertTrue((self.legacy.data / relocate.JOURNAL).is_file())

    def test_cleanup_and_remap_failures_never_leave_the_move_pending(self):
        failures = (
            mock.patch.object(
                relocate, "_remove_if_empty", side_effect=PermissionError(1, "locked")
            ),
            mock.patch.object(managed_paths, "remap_links", side_effect=ValueError("bad link")),
        )
        for failure in failures:
            with self.subTest(failure=failure.attribute):
                with failure:
                    self.migrate()
                self.assert_saves_intact()
                self.assertFalse(os.path.lexists(self.legacy.data / relocate.JOURNAL))
                self.assertEqual(relocate.status(self.home)["state"], "none")
                self.assertTrue(any("locked" in m or "bad link" in m for m in self.messages))
                self.reset()

    def test_an_unusable_record_is_refused_before_anything_moves(self):
        titles = self.home / "other-titles"
        shutil_module.copytree(ROOT / "config/titles", titles)
        (titles / "tmnf.json").unlink()
        moved = json.loads((titles / "tmu.json").read_text())
        moved["legacy_prefix_subdir"] = "TMNF/Elsewhere"
        (titles / "tmu.json").write_text(json.dumps(moved))
        self.crash_at(2)
        path = self.legacy.data / relocate.JOURNAL
        original = path.read_text()

        def saves(data):
            return next(item for item in data["moves"] if item["kind"] == "saves")

        changes = {
            "no version": lambda data: data.pop("version"),
            "no moves": lambda data: data.pop("moves"),
            "no roots": lambda data: data.pop("roots"),
            "a root of no title": lambda data: data["roots"][0].__setitem__(0, "/elsewhere"),
            "unknown kind": lambda data: saves(data).update(kind="other"),
            "unknown title": lambda data: saves(data).update(title="other"),
            "no title": lambda data: saves(data).update(title=None),
            "title as a list": lambda data: saves(data).update(title=["tmnf"]),
            "identity as text": lambda data: saves(data).update(identity=["1", "2"]),
            "short identity": lambda data: saves(data).update(identity=[1]),
            "source as a number": lambda data: saves(data).update(source=1),
            "another titles folder": lambda data: None,
        }
        for key in ("kind", "source", "target", "nominal", "title", "identity"):
            changes[f"no {key}"] = lambda data, key=key: saves(data).pop(key)
        for name, change in changes.items():
            with self.subTest(name=name):
                data = json.loads(original)
                change(data)
                path.write_text(json.dumps(data))
                environment = {}
                if name == "another titles folder":
                    environment["TRACKMANIA_MAC_TITLES_DIR"] = str(titles)
                picture = tree(self.home)
                with mock.patch.dict(os.environ, environment):
                    with self.assertRaisesRegex(relocate.Blocked, "cannot be used"):
                        self.migrate()
                    status = relocate.status(self.home)
                self.assertEqual((status["state"], status["partial"]), ("blocked", True))
                self.assertEqual(tree(self.home), picture)
        for text in ("", "[]", "3", '{"version": 1, "moves": 3, "roots": []}'):
            with self.subTest(text=text):
                path.write_text(text)
                self.assertEqual(relocate.status(self.home)["state"], "blocked")
        path.write_text(original)
        self.migrate()
        self.assert_saves_intact()
        self.assert_new_layout()

    def reset(self):
        """Back to a fresh old layout for the next subtest."""
        import shutil

        for child in list(self.home.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        self.install_everything()
        self.before = {
            title_id: fingerprint(path) for title_id, path in self.legacy.save_trees().items()
        }


class MigrationTests(Base):
    def test_nothing_to_move_creates_nothing(self):
        picture = tree(self.home)
        self.assertEqual(relocate.status(self.home)["state"], "none")
        self.assertEqual(self.migrate(), 0)
        self.assertEqual(relocate.main(["pending"]), relocate.NOTHING_TO_MOVE)
        self.assertEqual(tree(self.home), picture)
        self.assertFalse(os.path.lexists(self.legacy.data))

    def test_layout_after_a_full_move(self):
        self.legacy.install("tmnf")
        self.legacy.install("tmu")
        self.legacy.shared()
        (self.home / "Games/TMNF/.prefix.tmnf-operation.lock").write_text("")
        (self.home / "Games/.DS_Store").write_text("")
        self.migrate()
        data = self.legacy.data
        self.assertTrue((data / "games/tmnf/prefix/.tmnf-prefix").is_file())
        self.assertTrue((data / "games/tmu/prefix/.tmnf-prefix").is_file())
        self.assertTrue((data / "saves/tmnf/TmForever/Replays/race.Gbx").is_file())
        self.assertTrue((data / "runtime/0.4.3/bin/wine").is_file())
        self.assertTrue((data / "launchers/tmnf/.tmnf-launcher").is_file())
        self.assertTrue((data / "icons/tmnf.icns").is_file())
        self.assertTrue((data / "cache/directx_Jun2010_redist.exe").is_file())
        self.assertTrue((data / "cache/games/tmu").is_dir())
        self.assertFalse(os.path.lexists(data / "cache/build"))
        self.assertTrue((data / "logs/play.log").is_file())
        for gone in (
            self.home / "Games",
            self.legacy.support,
            self.legacy.cache,
            self.legacy.logs,
        ):
            self.assertFalse(os.path.lexists(gone), gone)
        self.assertTrue((self.home / "Library/Application Support").is_dir())
        # Wine's own links are relative or point at the host root: unchanged.
        dosdevices = data / "games/tmnf/prefix/dosdevices"
        self.assertEqual(os.readlink(dosdevices / "c:"), "../drive_c")
        self.assertEqual(os.readlink(dosdevices / "z:"), "/")
        profile = data / "games/tmnf/prefix/drive_c/users/player"
        self.assertEqual(os.readlink(profile / "Documents"), str(data / "saves/tmnf"))
        self.assertEqual(os.readlink(profile / "My Documents"), str(data / "saves/tmnf"))
        self.assertEqual(relocate.status(self.home)["state"], "none")

    def test_documents_kept_elsewhere_are_left_alone(self):
        documents = self.home / "Documents"
        (documents / "TmForever").mkdir(parents=True)
        (documents / "TmForever/save").write_text("keep")
        self.legacy.install("tmnf", documents=documents)
        self.migrate()
        profile = self.legacy.data / "games/tmnf/prefix/drive_c/users/player"
        self.assertEqual(os.readlink(profile / "Documents"), str(documents))
        self.assertEqual((documents / "TmForever/save").read_text(), "keep")

    def test_other_files_in_an_old_folder_stay_and_keep_it(self):
        self.legacy.install("tmnf")
        (self.home / "Games/TMNF/notes.txt").write_text("mine")
        (self.home / "Games/other").mkdir()
        self.migrate()
        self.assertEqual((self.home / "Games/TMNF/notes.txt").read_text(), "mine")
        self.assertTrue((self.home / "Games/other").is_dir())
        self.assertTrue(any("notes" in m or "Games/TMNF" in m for m in self.messages))

    def test_uninstall_leftovers_move_where_uninstall_looks(self):
        self.legacy.install("tmnf")
        root = self.legacy.root("tmnf")
        (root / ".UserData.tmnf-removing.0123abcd/TmForever").mkdir(parents=True)
        (root / ".UserData.tmnf-removing.0123abcd/TmForever/save").write_text("keep")
        (root / ".prefix.tmnf-removing.89abcdef").mkdir()
        self.migrate()
        data = self.legacy.data
        self.assertEqual(
            (data / "saves/.tmnf.tmnf-removing.0123abcd/TmForever/save").read_text(), "keep"
        )
        self.assertTrue((data / "games/tmnf/.prefix.tmnf-removing.89abcdef").is_dir())

    def test_a_prefix_that_is_not_ours_stays_but_saves_move(self):
        self.legacy.install("tmnf")
        (self.legacy.root("tmnf") / "prefix/.tmnf-prefix").unlink()
        self.migrate()
        self.assertTrue((self.legacy.root("tmnf") / "prefix/system.reg").is_file())
        self.assertTrue((self.legacy.data / "saves/tmnf/TmForever").is_dir())
        self.assertEqual(relocate.status(self.home)["state"], "none")

    def test_a_symlinked_old_root_is_followed_and_the_link_kept(self):
        elsewhere = self.home / "Elsewhere/TMNF"
        self.legacy.install("tmnf")
        elsewhere.parent.mkdir()
        (self.home / "Games/TMNF").rename(elsewhere)
        (self.home / "Games/TMNF").symlink_to(elsewhere, target_is_directory=True)
        self.migrate()
        self.assertTrue((self.legacy.data / "saves/tmnf/TmForever/Replays/race.Gbx").is_file())
        self.assertTrue((self.home / "Games/TMNF").is_symlink())
        profile = self.legacy.data / "games/tmnf/prefix/drive_c/users/player"
        self.assertEqual(
            (profile / "Documents").resolve(), (self.legacy.data / "saves/tmnf").resolve()
        )
        self.assertEqual(relocate.status(self.home)["state"], "none")

    # What a user may have linked: the folder, and the title installed.
    LINKED = {
        "title root": ("Games/TMNF", "tmnf"),
        "root of another title": ("Games/TMNF", "tmu"),
        "support": ("Library/Application Support/TMNF", "tmnf"),
        "cache": ("Library/Caches/TMNF", "tmnf"),
        "logs": ("Library/Logs/TMNF", "tmnf"),
    }

    def linked_install(self, folder, title_id):
        """An old install whose FOLDER is a link; returns (link, what it leads to)."""
        self.clear_home()
        self.legacy.install(title_id)
        self.legacy.shared()
        link, elsewhere = self.home / folder, self.home / "Elsewhere/old"
        elsewhere.parent.mkdir()
        link.rename(elsewhere)
        link.symlink_to(elsewhere, target_is_directory=True)
        return link, elsewhere

    def test_a_link_to_an_old_folder_never_dangles_after_the_move(self):
        for name, arguments in self.LINKED.items():
            with self.subTest(name=name):
                link, elsewhere = self.linked_install(*arguments)
                self.migrate()
                self.assertTrue(link.is_symlink())
                self.assertTrue(elsewhere.is_dir())
                self.assertTrue((self.legacy.data / "logs/play.log").is_file())
                self.assertTrue((self.legacy.data / "cache/directx_Jun2010_redist.exe").is_file())
                self.assertEqual(relocate.status(self.home)["state"], "none")
                self.assertEqual(self.migrate(), 0)

    def test_a_link_an_earlier_version_left_dangling_does_not_block(self):
        for name, (folder, title_id) in self.LINKED.items():
            with self.subTest(name=name):
                link, elsewhere = self.linked_install(folder, title_id)
                self.migrate()
                if elsewhere.is_dir():
                    shutil_module.rmtree(elsewhere)  # As that version did, once it was empty.
                self.assertFalse(link.exists())
                self.assertEqual(relocate.status(self.home)["state"], "none")
                # An uninstall leaves the title root, so the block does not come back.
                shutil_module.rmtree(self.legacy.data / "games" / title_id / "prefix")
                shutil_module.rmtree(self.legacy.data / "saves" / title_id)
                self.assertEqual(relocate.status(self.home)["state"], "none")
                self.assertTrue(link.is_symlink())

    def test_a_link_to_a_missing_disk_or_folder_still_blocks(self):
        for name, (folder, title_id) in self.LINKED.items():
            for target in (
                Path("/Volumes/Unplugged trackmania-mac disk/TMNF"),
                Path("/Volumes/Unplugged trackmania-mac disk"),
                self.home / "Unplugged/TMNF",
            ):
                with self.subTest(name=name, target=target):
                    link, _ = self.linked_install(folder, title_id)
                    self.migrate()
                    link.unlink()
                    link.symlink_to(target)
                    picture = tree(self.home)
                    status = relocate.status(self.home)
                    self.assertEqual(status["state"], "blocked")
                    self.assertIn("Reconnect the disk", status["reason"])
                    with self.assertRaises(relocate.Blocked):
                        self.migrate()
                    self.assertEqual(tree(self.home), picture)
        # The folder above it exists, but nothing was ever moved.
        self.clear_home()
        (self.home / "Games").mkdir()
        (self.home / "Games/TMNF").symlink_to(self.home / "gone")
        self.assertEqual(relocate.status(self.home)["state"], "blocked")

    def test_our_old_app_lock_does_not_keep_a_merged_cache(self):
        self.legacy.install("tmnf")
        self.legacy.shared()
        (self.legacy.cache / relocate.LEGACY_APP_LOCK).touch()
        (self.legacy.data / "cache").mkdir(parents=True)
        (self.legacy.data / "cache/other").write_text("new")
        self.migrate()
        self.assertFalse(os.path.lexists(self.legacy.cache))
        self.assertFalse(any("Caches/TMNF (kept" in line for line in self.messages))

    def test_custom_support_and_cache_stay_put(self):
        self.legacy.install("tmnf")
        self.legacy.shared()
        environ = dict(
            os.environ, TRACKMANIA_MAC_SUPPORT="/elsewhere", TRACKMANIA_MAC_CACHE="/cache"
        )
        relocate.migrate(home=self.home, environ=environ, report=self.messages.append)
        self.assertTrue((self.legacy.support / "runtime/0.4.3/bin/wine").is_file())
        self.assertTrue((self.legacy.cache / "directx_Jun2010_redist.exe").is_file())
        self.assertTrue((self.legacy.data / "saves/tmnf").is_dir())
        self.assertTrue((self.legacy.data / "logs/play.log").is_file())

    def test_only_the_new_caches_own_build_folder_is_removed(self):
        self.legacy.install("tmnf")
        self.legacy.shared()
        (self.legacy.cache / "games/build/keep").mkdir(parents=True)
        # A merged cache: each child moves on its own, games/ among them.
        (self.legacy.data / "cache").mkdir(parents=True)
        (self.legacy.data / "cache/other").write_text("new")
        self.migrate()
        cache = self.legacy.data / "cache"
        self.assertTrue((cache / "games/build/keep").is_dir())
        self.assertFalse(os.path.lexists(cache / "build"))
        self.assertEqual((cache / "other").read_text(), "new")

    def test_a_build_folder_only_in_the_new_cache_is_left_alone(self):
        self.legacy.install("tmnf")
        (self.legacy.data / "cache/build/0123/.git").mkdir(parents=True)
        self.migrate()
        self.assertTrue((self.legacy.data / "cache/build/0123/.git").is_dir())

    def test_the_shared_launcher_of_the_first_releases_is_not_moved(self):
        self.legacy.install("tmnf")
        self.legacy.shared()
        (self.legacy.support / "launcher").mkdir()
        (self.legacy.support / "launcher/.tmnf-launcher").touch()
        self.migrate()
        data = self.legacy.data
        self.assertTrue((data / "launchers/tmnf/.tmnf-launcher").is_file())
        self.assertTrue((data / "runtime/0.4.3/bin/wine").is_file())
        self.assertFalse(os.path.lexists(data / "launcher"))
        self.assertTrue((self.legacy.support / "launcher/.tmnf-launcher").is_file())

    def test_shared_folders_merge_without_overwriting(self):
        self.legacy.install("tmnf")
        self.legacy.shared()
        (self.legacy.data / "logs").mkdir(parents=True)
        (self.legacy.data / "logs/play.log").write_text("new")
        (self.legacy.data / "runtime/0.5.0").mkdir(parents=True)
        self.migrate()
        self.assertEqual((self.legacy.data / "logs/play.log").read_text(), "new")
        self.assertEqual((self.legacy.logs / "play.log").read_text(), "log")
        self.assertTrue((self.legacy.data / "runtime/0.4.3/bin/wine").is_file())
        self.assertEqual(relocate.status(self.home)["state"], "none")


class FirstReleaseTests(Base):
    """v0.1.0 to v0.3.0 marked the prefix .mactmnf-prefix, empty before v0.3.0."""

    def setUp(self):
        super().setUp()
        self.install()

    def install(self, text="tmnf:1\n"):
        self.clear_home()
        self.prefix = self.legacy.install("tmnf")
        shutil_module.rmtree(self.legacy.support)
        (self.prefix / ".tmnf-prefix").unlink()
        (self.prefix / legacy.FIRST_PREFIX_MARKER).write_text(text)
        (self.prefix.parent / ".prefix.mactmnf-operation.lock").touch()
        self.identity = relocate._identity(self.prefix)
        self.saves = fingerprint(self.legacy.userdata("tmnf"))
        self.new = self.legacy.data / "games/tmnf/prefix"
        self.messages.clear()

    def assert_moved(self, text="tmnf:1\n"):
        self.assertEqual(relocate._identity(self.new), self.identity)
        self.assertEqual((self.new / markers.PREFIX).read_text(), "tmnf:1\n")
        self.assertEqual((self.new / legacy.FIRST_PREFIX_MARKER).read_text(), text)
        saves = self.legacy.data / "saves/tmnf"
        self.assertEqual(fingerprint(saves), self.saves)
        documents = self.new / "drive_c/users/player/Documents"
        self.assertEqual(documents.resolve(strict=True), saves)
        self.assertFalse(os.path.lexists(self.home / "Games"))
        self.assertTrue(any("Choose Install in the hub" in line for line in self.messages))
        self.assertTrue(state._prefix_ready(TITLES["tmnf"], self.new).ready)
        self.assertEqual(relocate.status(self.home)["state"], "none")

    def test_the_prefix_moves_with_its_saves(self):
        for text in ("", "tmnf:1\n"):
            with self.subTest(text=text):
                self.install(text)
                self.migrate()
                self.assert_moved(text)

    def test_a_prefix_left_behind_when_its_saves_moved_follows_them(self):
        target = self.legacy.data / "saves/tmnf"
        target.parent.mkdir(parents=True)
        self.legacy.userdata("tmnf").rename(target)
        self.migrate()
        self.assert_moved()

    def test_a_kill_between_the_marker_and_the_rename_is_finished(self):
        self.crash_at(1)
        self.assertEqual((self.prefix / markers.PREFIX).read_text(), "tmnf:1\n")
        self.assertEqual((self.prefix / legacy.FIRST_PREFIX_MARKER).read_text(), "tmnf:1\n")
        self.assertEqual(relocate.status(self.home)["state"], "pending")
        self.migrate()
        self.assert_moved()

    def test_a_rollback_takes_the_new_marker_away(self):
        picture = tree(self.home / "Games")
        dies = failing_at(relocate._move, 2, OSError(5, "injected failure"))
        with mock.patch.object(relocate, "_move", dies):
            with self.assertRaisesRegex(OSError, "put back"):
                self.migrate()
        self.assertEqual(
            {k: v for k, v in tree(self.home / "Games").items() if "lock" not in k},
            {k: v for k, v in picture.items() if "lock" not in k},
        )
        self.migrate()
        self.assert_moved()

    def test_a_failed_rollback_keeps_both_markers_and_the_record(self):
        original = managed_paths.rename_exclusive

        def flaky(source, target):
            # The saves cannot move, and then the prefix cannot go back.
            if Path(source) in (self.legacy.userdata("tmnf"), self.new):
                raise OSError(5, "injected failure")
            return original(source, target)

        with mock.patch.object(managed_paths, "rename_exclusive", flaky):
            with self.assertRaisesRegex(OSError, "could not be moved back"):
                self.migrate()
        self.assertTrue((self.legacy.data / relocate.JOURNAL).is_file())
        for name in (legacy.FIRST_PREFIX_MARKER, markers.PREFIX):
            self.assertEqual((self.new / name).read_text(), "tmnf:1\n")
        self.assertEqual(fingerprint(self.legacy.userdata("tmnf")), self.saves)
        self.migrate()
        self.assert_moved()

    def test_what_is_not_safely_its_prefix_stays_and_never_blocks(self):
        def occupied():
            (self.new / "drive_c").mkdir(parents=True)

        for name, change in {
            "setup not finished": (self.prefix / legacy.FIRST_INITIALIZING_MARKER).touch,
            "another marker text": lambda: (self.prefix / legacy.FIRST_PREFIX_MARKER).write_text(
                "tmu:1\n"
            ),
            "never set up": (self.prefix / "system.reg").unlink,
            "the hub has a prefix": occupied,
        }.items():
            with self.subTest(name=name):
                self.install()
                change()
                self.migrate()
                self.assertEqual(relocate._identity(self.prefix), self.identity)
                self.assertFalse(os.path.lexists(self.prefix / markers.PREFIX))
                self.assertTrue(any(f"Kept {self.prefix} (kept" in m for m in self.messages))
                self.assertEqual(relocate.status(self.home)["state"], "none")


class BlockedTests(Base):
    def setUp(self):
        super().setUp()
        self.legacy.install("tmnf")
        self.legacy.install("tmu")
        self.legacy.shared()

    def assert_blocked(self, pattern, exception=relocate.Blocked):
        picture = tree(self.home)
        with self.assertRaisesRegex(exception, pattern):
            self.migrate()
        self.assertEqual(tree(self.home), picture)
        moving = relocate.status(self.home)
        self.assertEqual(moving["state"], "blocked")
        self.assertRegex(moving["reason"], pattern)
        self.assertEqual(relocate.main(["pending"]), 0)

    def test_both_old_and_new_saves(self):
        (self.legacy.data / "saves/tmu/TrackMania").mkdir(parents=True)
        self.assert_blocked("Both .* exist")

    def test_an_empty_new_folder_is_not_in_the_way(self):
        (self.legacy.data / "saves/tmu").mkdir(parents=True)
        self.migrate()
        self.assertTrue((self.legacy.data / "saves/tmu/TrackMania").is_dir())

    def test_case_variant_target_counts_as_existing(self):
        probe = self.home / "CaseProbe"
        probe.mkdir()
        if not os.path.exists(self.home / "caseprobe"):
            self.skipTest("case-sensitive volume")
        (self.home / "Library/trackmaniamacos/SAVES/TMNF/x").mkdir(parents=True)
        self.assert_blocked("Both .* exist")

    def test_another_volume(self):
        original = relocate._device

        def device(path):
            return original(path) + (1 if "TrackManiaMacOS" in str(path) else 0)

        with mock.patch.object(relocate, "_device", device):
            picture = tree(self.home)
            with self.assertRaisesRegex(relocate.Blocked, "different disk.*never copies"):
                self.migrate()
            self.assertEqual(tree(self.home), picture)

    def test_a_symlinked_saves_folder(self):
        userdata = self.legacy.userdata("tmu")
        userdata.rename(self.home / "MySaves")
        userdata.symlink_to(self.home / "MySaves", target_is_directory=True)
        self.assert_blocked("link or not a folder")

    def test_a_running_game(self):
        with mock.patch.object(
            operation_guard, "check_inactive", side_effect=operation_guard.Busy("Wine is active")
        ):
            picture = tree(self.home)
            with self.assertRaisesRegex(relocate.Busy, "running"):
                self.migrate()
            self.assertEqual(tree(self.home) | {}, picture | {})
            self.assertEqual(relocate.status(self.home)["state"], "blocked")
        self.assertTrue(self.legacy.userdata("tmnf").is_dir())

    def test_a_held_operation_lock(self):
        fd = operation_guard.acquire(self.legacy.root("tmu") / "prefix")
        self.addCleanup(os.close, fd)
        with self.assertRaisesRegex(relocate.Busy, "running"):
            self.migrate()
        self.assertTrue(self.legacy.userdata("tmu").is_dir())
        self.assertFalse(os.path.lexists(self.legacy.data / relocate.JOURNAL))

    def test_control_characters(self):
        (self.legacy.root("tmnf") / ".UserData.tmnf-removing.0123abcd").mkdir()
        bad = self.legacy.data / "saves"
        bad.mkdir(parents=True)
        os.rename(self.legacy.root("tmnf") / ".UserData.tmnf-removing.0123abcd", bad / "x")
        home = self.home / "bad\x01home"
        home.mkdir()
        with mock.patch.dict(os.environ, HOME=str(home)):
            moving = relocate.status(home)
        # Nothing old exists there; a control character in HOME itself blocks.
        self.assertEqual(moving["state"], "blocked")
        self.assertIn("control characters", moving["reason"])


class RelinkCommandTests(Base):
    def test_each_title_gets_the_map_and_the_app_lock(self):
        self.legacy.install("tmnf")
        self.legacy.shared()
        out = self.home / "relink.jsonl"
        script = (
            "import json, os, sys\n"
            "from trackmania_mac.guard import operation_guard\n"
            "operation_guard.app_held()\n"
            "with open(sys.argv[1], 'a') as f:\n"
            "    f.write(json.dumps([os.environ['TRACKMANIA_MAC_TITLE'], "
            "os.environ['TRACKMANIA_MAC_RELOCATION_MAP']]) + '\\n')\n"
        )
        os.environ["PYTHONPATH"] = str(ROOT / "src/python")
        self.migrate(relink=[sys.executable, "-c", script, str(out)])
        calls = [json.loads(line) for line in out.read_text().splitlines()]
        self.assertEqual(sorted(call[0] for call in calls), sorted(TITLES))
        mapping = calls[0][1].splitlines()
        old_launchers = str(self.legacy.support / "launchers")
        self.assertIn(
            "prefix\t{}\t{}".format(old_launchers, self.legacy.data / "launchers"), mapping
        )
        self.assertIn(
            "exact\t{}\t{}".format(self.home / "Games/TMNF", self.legacy.data / "games/tmnf"),
            mapping,
        )
        self.assertIn(f"exact\t{self.legacy.support}\t{self.legacy.data}", mapping)
        self.assertIn("set\tCACHE\t{}".format(self.legacy.data / "cache"), mapping)


class RemapLinksTests(Base):
    def test_only_links_into_moved_folders_change(self):
        prefix = self.home / "prefix"
        profile = prefix / "drive_c/users/player"
        profile.mkdir(parents=True)
        (prefix / "dosdevices").mkdir()
        (prefix / "dosdevices/d:").symlink_to("/Volumes/CD")
        (profile / "Documents").symlink_to("/old/UserData")
        (profile / "Desktop").symlink_to("/old/userdata/Desktop")
        (profile / "Music").mkdir()
        (profile / ".Videos.tmnf-relink.0123abcd").symlink_to("/stale")
        changed = managed_paths.remap_links(prefix, [("/old/UserData", "/new/saves")])
        self.assertEqual(sorted(path.name for path in changed), ["Desktop", "Documents"])
        self.assertEqual(os.readlink(profile / "Documents"), "/new/saves")
        self.assertEqual(os.readlink(profile / "Desktop"), "/new/saves/Desktop")
        self.assertEqual(os.readlink(prefix / "dosdevices/d:"), "/Volumes/CD")
        self.assertTrue((profile / "Music").is_dir())
        self.assertFalse(os.path.lexists(profile / ".Videos.tmnf-relink.0123abcd"))


class SnapshotReadOnlyTests(Base):
    """`trackmania-mac hub snapshot` changes nothing under HOME, whatever the migration state."""

    def snapshot(self):
        environment = dict(os.environ, HOME=str(self.home), PATH="/usr/bin:/bin")
        result = subprocess.run(
            ["/bin/bash", str(CLI), "hub", "snapshot"],
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(result.stdout)

    def assert_read_only(self, state):
        picture = tree(self.home)
        payload = self.snapshot()
        self.assertEqual(tree(self.home), picture)
        self.assertEqual(payload["schema"], 3)
        self.assertEqual(payload["migration"]["state"], state)
        self.assertTrue(all(title["actions"] == [] for title in payload["titles"]))
        return payload

    def test_pending(self):
        self.legacy.install("tmnf")
        self.legacy.shared()
        payload = self.assert_read_only("pending")
        self.assertEqual(payload["migration"]["to"], str(self.legacy.data))
        self.assertFalse(payload["migration"]["partial"])
        self.assertIn(str(self.home / "Games/TMNF"), payload["migration"]["from"])
        self.assertIn(str(self.legacy.support), payload["migration"]["from"])

    def test_blocked(self):
        self.legacy.install("tmnf")
        (self.legacy.data / "saves/tmnf/TmForever").mkdir(parents=True)
        payload = self.assert_read_only("blocked")
        self.assertIn("Both", payload["migration"]["reason"])

    def test_interrupted(self):
        self.legacy.install("tmnf")
        with (
            mock.patch.object(relocate, "_rollback", side_effect=Crash()),
            mock.patch.object(relocate, "_move", side_effect=Crash()),
        ):
            with self.assertRaises(Crash):
                self.migrate()
        self.assert_read_only("pending")


class ShellAutoMigrationTests(Base):
    """Title commands move old files first, unless a location was given explicitly."""

    def run_cli(self, *arguments, **extra):
        environment = dict(os.environ, HOME=str(self.home), PATH="/usr/bin:/bin", **extra)
        return subprocess.run(
            ["/bin/bash", str(CLI), *arguments],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_title_locations_skip_it(self):
        self.legacy.install("tmnf")
        for name in ("TRACKMANIA_MAC_ROOT", "TRACKMANIA_MAC_PREFIX", "TRACKMANIA_MAC_USERDATA"):
            with self.subTest(name=name):
                result = self.run_cli("doctor", **{name: str(self.home / "custom")})
                self.assertNotIn("Moving your TrackMania files", result.stdout)
                self.assertTrue(self.legacy.userdata("tmnf").is_dir())
                self.assertFalse(os.path.lexists(self.legacy.data / "saves"))

    def test_a_custom_cache_or_support_still_moves_the_titles_first(self):
        for name in ("TRACKMANIA_MAC_CACHE", "TRACKMANIA_MAC_SUPPORT"):
            with self.subTest(name=name):
                self.legacy.install("tmnf")
                self.legacy.shared()
                custom = self.home / "custom"
                result = self.run_cli("doctor", **{name: str(custom)})
                self.assertIn("Moving your TrackMania files", result.stdout, result.stderr)
                self.assertTrue((self.legacy.data / "saves/tmnf/TmForever").is_dir())
                # The overridden shared folder is the user's and stays where it is.
                stays = self.legacy.cache if name == "TRACKMANIA_MAC_CACHE" else self.legacy.support
                self.assertTrue(stays.is_dir())
                import shutil

                for child in list(self.home.iterdir()):
                    shutil.rmtree(child) if child.is_dir() else child.unlink()

    def test_a_blocked_move_refuses_the_command(self):
        self.legacy.install("tmnf")
        (self.legacy.data / "saves/tmnf/TmForever").mkdir(parents=True)
        (self.legacy.data / "saves/tmnf/TmForever/fresh").write_text("new")
        picture = tree(self.home)
        for extra in ({}, {"TRACKMANIA_MAC_CACHE": str(self.home / "custom")}):
            with self.subTest(extra=extra):
                result = self.run_cli("setup", **extra)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(relocate.NOT_MOVED, result.stderr)
                self.assertIn("nothing was removed", result.stderr)
                self.assertEqual(tree(self.home), picture)
        self.assertFalse(os.path.lexists(self.legacy.data / "games/tmnf/prefix"))

    def test_a_partly_done_move_says_the_apps_may_not_work(self):
        self.legacy.install("tmnf")
        self.legacy.install("tmu")
        original = relocate._move
        dies = failing_at(original, 3, Crash())
        with (
            mock.patch.object(relocate, "_move", dies),
            mock.patch.object(relocate, "_rollback", side_effect=Crash()),
        ):
            with self.assertRaises(Crash):
                relocate.migrate(home=self.home, report=lambda line: None)
        # A moved folder goes missing: the unfinished move is blocked.
        journal = json.loads((self.legacy.data / relocate.JOURNAL).read_text())
        moved = Path(journal["moves"][0]["target"])
        moved.rename(moved.with_name(moved.name + "-elsewhere"))
        self.assertTrue(relocate.status(self.home)["partial"])
        result = self.run_cli("doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(relocate.PARTLY_MOVED, result.stderr)
        self.assertNotIn("keep working", result.stderr)

    def test_no_old_files_creates_nothing(self):
        result = self.run_cli("doctor")
        self.assertNotIn("Moving your TrackMania files", result.stdout)
        self.assertFalse(os.path.lexists(self.legacy.data / "saves"))
        self.assertFalse(os.path.lexists(self.legacy.data / relocate.JOURNAL))

    def test_old_files_move_before_the_command(self):
        self.legacy.install("tmnf")
        result = self.run_cli("doctor")
        self.assertIn("Moving your TrackMania files", result.stdout, result.stderr)
        self.assertTrue((self.legacy.data / "saves/tmnf/TmForever").is_dir())
        self.assertFalse(os.path.lexists(self.home / "Games"))

    def test_hub_run_refuses_while_files_wait(self):
        self.legacy.install("tmnf")
        result = self.run_cli("hub", "run", "tmnf", "doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("earlier release", result.stderr)
        self.assertTrue(self.legacy.userdata("tmnf").is_dir())

    def test_hub_migrate_moves_everything(self):
        self.legacy.install("tmnf")
        result = self.run_cli("hub", "migrate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.legacy.data / "saves/tmnf/TmForever").is_dir())
        self.assertEqual(relocate.status(self.home)["state"], "none")


class PathsTests(Base):
    def test_defaults_live_in_one_folder(self):
        title = TITLES["tmu"]
        paths = hub_paths.compute(title)
        data = self.home / "Library/TrackManiaMacOS"
        self.assertEqual(paths.root, data / "games/tmu")
        self.assertEqual(paths.prefix, data / "games/tmu/prefix")
        self.assertEqual(paths.userdata, data / "saves/tmu")
        self.assertEqual(paths.support, data)
        self.assertEqual(paths.cache, data / "cache")
        self.assertEqual(hub_paths.log_dir(), data / "logs")
        self.assertEqual(paths.launcher, data / "launchers/tmu")
        self.assertEqual(paths.icon, data / "icons/tmu.icns")


if __name__ == "__main__":
    unittest.main()


OLD_RELEASE = r"""
set -eu
home="$1" apps="$2"
support="${home}/Library/Application Support/TMNF"
launcher="${support}/launchers/tmnf"
package="${3:-tmnf}" cli="${4:-tmnf}" dialect="${5:-TMNF_}"
mkdir -p "${launcher}/config" "${launcher}/src/python/${package}/app" "${launcher}/src/shell/cli"
touch "${launcher}/.tmnf-launcher" "${launcher}/src/python/${package}/app/launch.py" "${launcher}/src/shell/cli/${cli}"
printf '0.4.3\n' >"${launcher}/VERSION"
TRACKMANIA_MAC_TITLE=tmnf TRACKMANIA_MAC_ROOT="${home}/Games/TMNF" TRACKMANIA_MAC_PREFIX="${home}/Games/TMNF/prefix"
TRACKMANIA_MAC_USERDATA="${home}/Games/TMNF/UserData" TRACKMANIA_MAC_SUPPORT="$support"
TRACKMANIA_MAC_RUNTIME="${support}/runtime/0.4.3" TRACKMANIA_MAC_LAUNCHER="$launcher"
TRACKMANIA_MAC_APP="${apps}/TrackMania Nations Forever.app" TRACKMANIA_MAC_SETTINGS_APP="${apps}/TrackMania Settings.app"
TRACKMANIA_MAC_WINDOW_SIZE=fullscreen TRACKMANIA_MAC_AUDIO=on TRACKMANIA_MAC_X87=on TRACKMANIA_MAC_RENDERER=d9vk
for setting in TRACKMANIA_MAC_TITLE TRACKMANIA_MAC_ROOT TRACKMANIA_MAC_PREFIX TRACKMANIA_MAC_USERDATA TRACKMANIA_MAC_SUPPORT TRACKMANIA_MAC_RUNTIME TRACKMANIA_MAC_LAUNCHER \
  TRACKMANIA_MAC_APP TRACKMANIA_MAC_SETTINGS_APP TRACKMANIA_MAC_WINDOW_SIZE TRACKMANIA_MAC_AUDIO TRACKMANIA_MAC_X87 TRACKMANIA_MAC_RENDERER; do
  name="${dialect}${setting#TRACKMANIA_MAC_}"
  printf 'if test -z "${%s:-}"; then export %s=%q; fi\n' "$name" "$name" "${!setting}"
done >"${launcher}/config/installation.sh"
for pair in "TrackMania Nations Forever.app:play:local.tmnf.game" "TrackMania Settings.app:configure:local.tmnf.settings"; do
  IFS=: read -r name action identifier <<<"$pair"
  contents="${apps}/${name}/Contents"
  mkdir -p "${contents}/MacOS" "${contents}/Resources"
  printf '<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleExecutable</key><string>TMNF</string><key>CFBundleIdentifier</key><string>%s</string></dict></plist>\n' \
    "$identifier" >"${contents}/Info.plist"
  printf 'icon' >"${contents}/Resources/AppIcon.icns"
  touch "${contents}/.tmnf-app"
  {
    printf '#!/bin/bash\n'
    printf 'python_bin=%q\n' "${launcher}/python/bin/python3"
    printf 'PYTHONPATH=%q "$python_bin" -m %s.app.launch %q %q %q\n' "${launcher}/src/python" "$package" \
      "${launcher}/src/shell/cli/${cli}" "$action" "${home}/Library/Logs/TMNF/${action}.log"
  } >"${contents}/MacOS/TMNF"
  chmod +x "${contents}/MacOS/TMNF"
done
"""


class ShellRelinkTests(Base):
    """trackmania-mac migrate points apps and a launcher from an earlier release at the new folders."""

    # The Python package, CLI and setting prefix an installed launcher carries:
    # v0.4.x's by default.
    LAYOUT = ("tmnf", "tmnf", "TMNF_")
    # The locale the earlier release wrote its settings in (C quotes non-ASCII as $'...').
    OLD_LOCALE: str | None = None

    def setUp(self):
        super().setUp()
        self.apps = self.home / "Applications"
        self.apps.mkdir()
        self.legacy.install("tmnf")
        self.legacy.shared()
        environment = dict(os.environ, LC_ALL=self.OLD_LOCALE) if self.OLD_LOCALE else None
        subprocess.run(
            ["/bin/bash", "-c", OLD_RELEASE, "_", str(self.home), str(self.apps), *self.LAYOUT],
            check=True,
            env=environment,
        )

    def run_migrate(self, path="/usr/bin:/bin"):
        environment = dict(
            os.environ,
            HOME=str(self.home),
            PATH=path,
            TRACKMANIA_MAC_APPS_DIR=str(self.apps),
        )
        return subprocess.run(
            ["/bin/bash", str(CLI), "migrate"],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    SETTINGS = ("ROOT", "PREFIX", "USERDATA", "SUPPORT", "RUNTIME", "LAUNCHER", "APP")
    SETTINGS += ("WINDOW_SIZE", "CACHE")

    def recorded(self):
        config = self.legacy.data / "launchers/tmnf/config/installation.sh"
        script = '. "$1"; for n in "${@:2}"; do printf "%s=%s\\n" "$n" "${!n-}"; done'
        names = [self.LAYOUT[2] + name for name in self.SETTINGS]
        result = subprocess.run(
            ["/usr/bin/env", "-i", "/bin/bash", "-c", script, "_", str(config), *names],
            capture_output=True,
            text=True,
            check=True,
        )
        return dict(line.split("=", 1) for line in result.stdout.splitlines())

    def test_launcher_config_and_wrappers_follow_the_move(self):
        result = self.run_migrate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = self.legacy.data
        self.assertEqual(
            self.recorded(),
            {
                self.LAYOUT[2] + "ROOT": str(data / "games/tmnf"),
                self.LAYOUT[2] + "PREFIX": str(data / "games/tmnf/prefix"),
                self.LAYOUT[2] + "USERDATA": str(data / "saves/tmnf"),
                self.LAYOUT[2] + "SUPPORT": str(data),
                self.LAYOUT[2] + "RUNTIME": str(data / "runtime/0.4.3"),
                self.LAYOUT[2] + "LAUNCHER": str(data / "launchers/tmnf"),
                self.LAYOUT[2] + "APP": str(self.apps / "TrackMania Nations Forever.app"),
                self.LAYOUT[2] + "WINDOW_SIZE": "fullscreen",
                self.LAYOUT[2] + "CACHE": str(data / "cache"),
            },
        )
        # The Settings app of the earlier release is removed: the hub opens the launcher now.
        self.assertFalse(os.path.lexists(self.apps / "TrackMania Settings.app"))
        for name, log in (("TrackMania Nations Forever.app", "play.log"),):
            contents = self.apps / name / "Contents"
            # The executable is renamed and the plist names it; the old one is gone.
            wrapper = (contents / "MacOS" / markers.WRAPPER_EXECUTABLE).read_text()
            self.assertFalse(os.path.lexists(contents / "MacOS" / legacy.WRAPPER_EXECUTABLE))
            self.assertIn(
                f"<string>{markers.WRAPPER_EXECUTABLE}</string>",
                (contents / "Info.plist").read_text(),
            )
            self.assertIn(quoted(str(data / "launchers/tmnf/python/bin/python3")), wrapper)
            self.assertIn(quoted(str(data / "logs" / log)), wrapper)
            self.assertNotIn("Application Support", wrapper)
            self.assertNotIn("Library/Logs", wrapper)
            self.assertEqual((contents / "Resources/AppIcon.icns").read_text(), "icon")
            package, cli, _dialect = self.LAYOUT
            # The launcher keeps its own code until Update: its own module and CLI.
            self.assertIn(f"-m {package}.app.launch ", wrapper)
            self.assertIn(quoted(str(data / "launchers/tmnf/src/shell/cli" / cli)), wrapper)
            self.assertIn("<string>0.4.3</string>", (contents / "Info.plist").read_text())
            # Converted at the relink: this release's bundle identifier and marker only.
            wanted = TITLES["tmnf"].bundle_id_game
            self.assertIn(f"<string>{wanted}</string>", (contents / "Info.plist").read_text())
            self.assertTrue((contents / markers.APP).is_file())
            self.assertFalse(os.path.lexists(contents / legacy.MARKERS["APP"]))
        # A second run has nothing left to do.
        self.assertEqual(relocate.status(self.home)["state"], "none")

    def test_an_interrupted_marker_conversion_leaves_the_app_ours(self):
        # The relink stops right after writing the new marker, before removing the old.
        fake = self.home / "fake-bin"
        fake.mkdir()
        (fake / "rm").write_text(
            '#!/bin/bash\nfor a in "$@"; do case "$a" in */{}) exit 1 ;; esac; done\n'
            'exec /bin/rm "$@"\n'.format(legacy.MARKERS["APP"])
        )
        (fake / "rm").chmod(0o755)
        result = self.run_migrate(path=f"{fake}:/usr/bin:/bin")
        self.assertEqual(result.returncode, 0, result.stderr)
        contents = self.apps / "TrackMania Nations Forever.app/Contents"
        self.assertTrue((contents / markers.APP).is_file())
        self.assertTrue((contents / legacy.MARKERS["APP"]).is_file())
        app = self.apps / "TrackMania Nations Forever.app"
        entry = uninstall.app_entry(str(app), TITLES["tmnf"], "game-app")
        self.assertEqual(entry.verb, "remove", entry)
        self.assertTrue(state._app_ready(app))

    def interrupted(self, command, match):
        """Run the migration with COMMAND failing on an argument ending in MATCH."""
        fake = self.home / "fake-bin"
        fake.mkdir()
        (fake / command).write_text(
            f'#!/bin/bash\nfor a in "$@"; do case "$a" in */{match}) exit 1 ;; esac; done\n'
            f'exec /bin/{command} "$@"\n'
        )
        (fake / command).chmod(0o755)
        result = self.run_migrate(path=f"{fake}:/usr/bin:/bin")
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.apps / "TrackMania Nations Forever.app/Contents"

    def assert_launchable(self, contents):
        """The plist names an executable that exists, and the app is still ours."""
        named = plistlib.loads((contents / "Info.plist").read_bytes())["CFBundleExecutable"]
        self.assertTrue((contents / "MacOS" / named).is_file(), named)
        self.assertEqual(uninstall.wrapper_executable(contents), contents / "MacOS" / named)
        self.assertTrue(state._app_ready(contents.parent))
        return named

    def test_stopped_before_the_plist_is_replaced_the_old_executable_still_runs(self):
        contents = self.interrupted("mv", "Info.plist")
        self.assertEqual(self.assert_launchable(contents), legacy.WRAPPER_EXECUTABLE)
        self.assertTrue((contents / "MacOS" / markers.WRAPPER_EXECUTABLE).is_file())

    def test_stopped_before_the_old_executable_is_removed_the_new_one_runs(self):
        contents = self.interrupted("rm", "MacOS/" + legacy.WRAPPER_EXECUTABLE)
        self.assertEqual(self.assert_launchable(contents), markers.WRAPPER_EXECUTABLE)
        self.assertTrue((contents / "MacOS" / legacy.WRAPPER_EXECUTABLE).is_file())

    def test_renamed_wrappers_are_relinked_at_their_names(self):
        # The app-name file (trackmania_mac.app.names) names the wrappers relink-apps updates.
        root = self.legacy.data / "games/tmnf"
        root.mkdir(parents=True)
        (root / "app-name").write_text("Mine\n")
        for old, new in (
            ("TrackMania Nations Forever.app", "Mine.app"),
            ("TrackMania Settings.app", "Mine Settings.app"),
        ):
            (self.apps / old).rename(self.apps / new)
        result = self.run_migrate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        contents = self.apps / "Mine.app/Contents"
        wrapper = (contents / "MacOS" / markers.WRAPPER_EXECUTABLE).read_text()
        self.assertIn(quoted(str(self.legacy.data / "logs/play.log")), wrapper)
        info = plistlib.loads((contents / "Info.plist").read_bytes())
        self.assertEqual(info["CFBundleName"], "Mine")
        # The Settings app at its renamed place is removed too.
        self.assertFalse(os.path.lexists(self.apps / "Mine Settings.app"))

    def test_a_wrapper_using_another_launcher_is_left_alone(self):
        app = "TrackMania Nations Forever.app"
        wrapper = self.apps / app / "Contents/MacOS" / legacy.WRAPPER_EXECUTABLE
        wrapper.write_text("#!/bin/bash\npython_bin=/elsewhere/python3\n")
        result = self.run_migrate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(wrapper.read_text(), "#!/bin/bash\npython_bin=/elsewhere/python3\n")
        self.assertIn("uses another launcher", result.stderr)


class RelinkVariant:
    """Mixin for ShellRelinkTests variants: only what depends on the home spelling or the launcher layout runs again.

    A variant inherits every ShellRelinkTests case; this mixin comes first. The ones set to None below do
    not read the home folder's spelling, the old locale or the LAYOUT: a launcher
    that points elsewhere, the two interrupted-relink orders and the marker
    conversion behave the same in every variant, so the base class covers them.
    What stays is the recorded config (quoted by the old locale, named by the
    layout) and the renamed wrappers (paths with spaces and non-ASCII names).
    """

    test_a_wrapper_using_another_launcher_is_left_alone = None  # type: ignore[assignment]
    test_an_interrupted_marker_conversion_leaves_the_app_ours = None  # type: ignore[assignment]
    test_stopped_before_the_plist_is_replaced_the_old_executable_still_runs = None  # type: ignore[assignment]
    test_stopped_before_the_old_executable_is_removed_the_new_one_runs = None  # type: ignore[assignment]


class InjectedSettingsTests(RelinkVariant, ShellRelinkTests):
    def test_a_setting_line_carrying_a_command_is_never_run(self):
        config = self.legacy.support / "launchers/tmnf/config/installation.sh"
        marker = self.home / "injected"
        line = 'if test -z "${{TMNF_ROOT:-}}"; then export TMNF_ROOT=/x; touch {}; fi\n'
        with config.open("a") as stream:
            stream.write(line.format(marker))
        before = config.read_text()
        result = self.run_migrate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(marker))
        moved = self.legacy.data / "launchers/tmnf/config/installation.sh"
        self.assertEqual(moved.read_text(), before)
        self.assertIn("not in the expected form", result.stderr)

    test_launcher_config_and_wrappers_follow_the_move = None  # type: ignore[assignment]
    test_renamed_wrappers_are_relinked_at_their_names = None  # type: ignore[assignment]


class NonAsciiHomeRelinkTests(RelinkVariant, ShellRelinkTests):
    """A home folder name outside ASCII, with settings quoted as $'...' by a C locale."""

    HOME_NAME = "zo\u00eb caf\u00e9"
    OLD_LOCALE = "C"


class NewLayoutRelinkTests(RelinkVariant, ShellRelinkTests):
    """A launcher that already carries this release's package and CLI."""

    LAYOUT = ("trackmania_mac", CLI.name, "TRACKMANIA_MAC_")


class Upstream:
    """A HOME with a Trackmania2020-MacOS install at its default places (bin/tm2020)."""

    def __init__(self, home: Path):
        self.home = home
        self.root = home / "Games/TM2020"
        self.prefix = self.root / "prefix"
        self.support = home / "Library/Application Support/Trackmania2020"
        self.cache = home / "Library/Caches/Trackmania2020"
        self.applications = home / "SystemApplications"
        self.app = self.applications / "Trackmania 2020.app"
        self.user = pwd.getpwuid(os.getuid()).pw_name
        self.profile = self.prefix / "drive_c/users" / self.user
        self.data = home / "Library/TrackManiaMacOS"
        self.new_prefix = self.data / "games/tm-2020/prefix"
        self.saves = self.data / "saves/tm-2020"

    def install(self, app=True):
        connect_dir = self.prefix / "drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher"
        connect_dir.mkdir(parents=True)
        (connect_dir / "UbisoftConnect.exe").write_bytes(b"MZ connect")
        (self.prefix / "system.reg").write_text("WINE REGISTRY Version 2\n")
        (self.prefix / "user.reg").write_text("WINE REGISTRY Version 2\n")
        dosdevices = self.prefix / "dosdevices"
        dosdevices.mkdir()
        (dosdevices / "c:").symlink_to("../drive_c")
        (dosdevices / "z:").symlink_to("/")
        sign_in = self.profile / "AppData/Local/Ubisoft Game Launcher/settings.yml"
        sign_in.parent.mkdir(parents=True)
        sign_in.write_text("signed in\n")
        # Wine links the profile's folders to the account's own.
        for name, host in (
            ("Documents", "Documents"),
            ("Desktop", "Desktop"),
            ("Downloads", "Downloads"),
            ("Music", "Music"),
            ("Pictures", "Pictures"),
            ("Videos", "Movies"),
        ):
            (self.home / host).mkdir(exist_ok=True)
            (self.profile / name).symlink_to(self.home / host, target_is_directory=True)
        (self.root / "dxvk-cache").mkdir()
        (self.root / "dxvk-cache/Trackmania.dxvk-cache").write_bytes(b"state")
        (self.root / "dxvk-cache/UplayWebCore.dxvk-cache").write_bytes(b"state")
        (self.root / "logs").mkdir()
        for name in ("install.log", "connect.log", "start.log", "session.tsv"):
            (self.root / "logs" / name).write_text("log\n")
        # What its tools/build-runtime.sh installs (and its release archive holds).
        runtime = self.support / "runtime/0.3.0"
        for folder in ("bin", "lib/wine", "lib/dxvk/x64", "share/wine", "libexec", "licenses"):
            (runtime / folder).mkdir(parents=True)
        (runtime / "bin/wine").write_text("wine")
        (runtime / "build-info.txt").write_text("Trackmania2020-MacOS runtime 0.3.0\n")
        (runtime / "sources.json").write_text("{}")
        (self.support / "runtime/0.4.0.partial/bin").mkdir(parents=True)
        (self.support / "launcher/bin").mkdir(parents=True)
        (self.support / "launcher/bin/tm2020").write_text("#!/bin/bash\n")
        (self.support / "launcher/config").mkdir()
        (self.support / "launcher/config/dxvk.conf").write_text("dxgi.customVendorId = 1002\n")
        (self.support / "launcher/VERSION").write_text("0.3.0\n")
        self.cache.mkdir(parents=True)
        # Left by its install.sh run from GitHub when the run was cut short.
        (self.cache / "source-v0.3.0/bin").mkdir(parents=True)
        (self.cache / "source-v0.3.0/install.sh").write_text("#!/bin/bash\n")
        (self.cache / "UbisoftConnectInstaller.exe").write_bytes(b"MZ")
        (self.cache / "trackmania2020-macos-0.3.0-runtime.tar.xz").write_bytes(b"xz")
        documents = self.home / "Documents"
        (documents / "Trackmania/Replays").mkdir(parents=True)
        (documents / "Trackmania/Replays/race.Replay.Gbx").write_bytes(os.urandom(64))
        (documents / "Trackmania/Config").mkdir()
        (documents / "Trackmania/Config/User.Profile.Gbx").write_text("profile")
        if app:
            self.write_app(self.app)

    def write_app(self, app, identifier="local.trackmania2020-macos.connect", root=None):
        (app / "Contents/MacOS").mkdir(parents=True)
        (app / "Contents/Resources").mkdir()
        (app / "Contents/Resources/AppIcon.icns").write_bytes(b"icns")
        with (app / "Contents/Info.plist").open("wb") as stream:
            plistlib.dump(
                {"CFBundleExecutable": "tm2020", "CFBundleIdentifier": identifier}, stream
            )
        root = self.root if root is None else root
        script = app / "Contents/MacOS/tm2020"
        script.write_text(
            "#!/bin/bash\n"
            f"export TM2020_ROOT={quoted(root)} TM2020_SUPPORT={quoted(self.support)}\n"
            f"tm2020={quoted(self.support / 'launcher/bin/tm2020')}\n"
        )
        script.chmod(0o755)


class PortTests(Base):
    """A Trackmania2020-MacOS install becomes the hub's Trackmania (2020)."""

    def setUp(self):
        super().setUp()
        self.port = Upstream(self.home)
        self.port.install()
        apps = mock.patch.object(
            relocate,
            "_port_app_dirs",
            lambda home: (self.port.applications, home / "Applications"),
        )
        apps.start()
        self.addCleanup(apps.stop)
        self.prefix_identity = relocate._identity(self.port.prefix)
        self.sign_in = (self.port.profile / "AppData").relative_to(self.port.prefix)

    def assert_moved(self):
        port = self.port
        self.assertEqual(relocate._identity(port.new_prefix), self.prefix_identity)
        self.assertFalse(os.path.lexists(port.prefix))
        self.assertEqual((port.new_prefix / markers.PREFIX).read_text(), "tm-2020:1\n")
        self.assertTrue(
            (port.new_prefix / self.sign_in / "Local/Ubisoft Game Launcher/settings.yml").is_file()
        )
        self.assertFalse(os.path.lexists(port.data / relocate.JOURNAL))

    def test_it_waits_to_move(self):
        status = relocate.status(self.home)
        self.assertEqual(status["state"], "pending")
        self.assertEqual(
            status["from"], [str(self.port.root), str(self.port.support), str(self.port.cache)]
        )

    def test_a_full_move(self):
        port = self.port
        documents = fingerprint(self.home / "Documents/Trackmania")
        self.assertEqual(self.migrate(), 1)
        self.assert_moved()
        profile = port.new_prefix / "drive_c/users" / port.user
        self.assertEqual(os.readlink(profile / "Documents"), str(port.saves))
        for name in ("Desktop", "Downloads", "Music", "Pictures", "Videos"):
            self.assertFalse((profile / name).is_symlink(), name)
            self.assertEqual(list((profile / name).iterdir()), [], name)
        # Copied, never moved: the original stays exactly as it was.
        self.assertEqual(fingerprint(self.home / "Documents/Trackmania"), documents)
        self.assertEqual(
            {name: value[0] for name, value in fingerprint(port.saves / "Trackmania").items()},
            {name: value[0] for name, value in documents.items()},
        )
        self.assertTrue((port.data / "games/tm-2020" / markers.DOCUMENTS_IMPORTED).is_file())
        self.assertEqual(
            os.readlink(profile / "OpenplanetNext"), str(port.saves / "OpenplanetNext")
        )
        self.assertEqual((port.new_prefix / "Trackmania.dxvk-cache").read_bytes(), b"state")
        for gone in (port.app, port.root, port.support, port.cache):
            self.assertFalse(os.path.lexists(gone), gone)
        # ~/Games is the user's folder: it stays, even empty.
        self.assertEqual(list((self.home / "Games").iterdir()), [])
        self.assertEqual(relocate.status(self.home)["state"], "none")
        self.assertFalse(any(line.startswith("Kept") for line in self.messages), self.messages)
        self.assertFalse(any("warning" in line for line in self.messages), self.messages)

    def test_unexpected_files_are_kept_and_listed(self):
        port = self.port
        strays = [
            port.root / "notes.txt",
            port.root / "logs/crash.dmp",
            port.root / "dxvk-cache/readme.txt",
            port.support / "runtime/custom/wine",
            port.support / "launcher/extra.sh",
            port.cache / "Trackmania.iso",
            port.app / "Contents/Resources/Other.icns",
        ]
        for path in strays:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("mine")
        self.migrate()
        self.assert_moved()
        for path in strays:
            self.assertTrue(path.is_file(), path)
        kept = "\n".join(line for line in self.messages if line.startswith("Kept"))
        for path in (
            *strays[:3],
            port.support / "runtime/custom",
            port.support / "launcher",
            port.cache / "Trackmania.iso",
            port.app,
        ):
            self.assertIn(f"Kept {path} (", kept)
        # What was expected beside them is gone all the same.
        self.assertFalse(os.path.lexists(port.root / "logs/connect.log"))
        self.assertFalse(os.path.lexists(port.support / "runtime/0.3.0"))
        self.assertFalse(os.path.lexists(port.cache / "UbisoftConnectInstaller.exe"))
        self.assertTrue((port.app / "Contents/MacOS/tm2020").is_file())

    def test_folders_with_names_its_project_never_writes_are_kept_whole(self):
        port = self.port
        strays = {
            # A runtime folder with bin/wine but something else beside it.
            port.support / "runtime/0.3.0/notes.txt": port.support / "runtime/0.3.0",
            # An unfinished runtime holding something no runtime has.
            port.support / "runtime/0.4.0.partial/Documents/mine.txt": (
                port.support / "runtime/0.4.0.partial"
            ),
            # The launcher's config folder with more than the upstream file.
            port.support / "launcher/config/secrets.txt": port.support / "launcher",
            port.support / "launcher.partial/config/other.conf": port.support / "launcher.partial",
            # A source-v folder that is not a copy of the repository.
            port.cache / "source-v0.3.0/photos/me.jpg": port.cache / "source-v0.3.0",
        }
        for path in strays:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("mine")
        self.migrate()
        self.assert_moved()
        kept = "\n".join(line for line in self.messages if line.startswith("Kept"))
        for path, folder in strays.items():
            self.assertTrue(path.is_file(), path)
            self.assertIn(f"Kept {folder} (", kept)
        self.assertTrue((port.support / "launcher/bin/tm2020").is_file())
        self.assertTrue((port.support / "runtime/0.3.0/bin/wine").is_file())
        self.assertTrue((self.home / "Games").is_dir())

    def test_a_launcher_whose_config_is_a_link_is_kept(self):
        port = self.port
        outside = self.home / "Elsewhere"
        outside.mkdir()
        (outside / "dxvk.conf").write_text("mine")
        (port.support / "launcher/config/dxvk.conf").unlink()
        (port.support / "launcher/config").rmdir()
        (port.support / "launcher/config").symlink_to(outside, target_is_directory=True)
        self.migrate()
        self.assert_moved()
        self.assertTrue((port.support / "launcher/bin/tm2020").is_file())
        self.assertEqual((outside / "dxvk.conf").read_text(), "mine")

    def test_an_app_of_another_install_stays(self):
        port = self.port
        import shutil

        for identifier, root in (
            ("com.example.other", None),
            ("local.trackmania2020-macos.connect", self.home / "Elsewhere/TM2020"),
        ):
            with self.subTest(identifier=identifier, root=root):
                shutil.rmtree(port.app)
                port.write_app(port.app, identifier, root)
                if os.path.lexists(port.new_prefix):
                    self.assertEqual(relocate.status(self.home)["state"], "none")
                else:
                    self.migrate()
                self.assertTrue((port.app / "Contents/Info.plist").is_file())
                self.assertTrue(any(str(port.app) in line for line in self.messages))
        # The app in ~/Applications is found as well.
        home_app = self.home / "Applications/Trackmania 2020.app"
        port.write_app(home_app)
        relocate._finish_port(self.home, legacy.PORTS[0], port.new_prefix, [], self.messages.append)
        self.assertFalse(os.path.lexists(home_app))

    def test_it_stays_when_the_hub_already_has_an_install(self):
        (self.port.new_prefix / "drive_c").mkdir(parents=True)
        picture = tree(self.home)
        self.assertEqual(relocate.status(self.home)["state"], "none")
        self.assertEqual(self.migrate(), 0)
        self.assertEqual(tree(self.home), picture)
        kept = relocate.plan(self.home, os.environ).kept
        self.assertTrue(any("already exists" in line for line in kept), kept)

    def test_it_stays_without_its_evidence_or_with_another_marker(self):
        connect = self.port.prefix / connect_module.CONNECT_DIR / "UbisoftConnect.exe"
        connect.unlink()
        self.assertEqual(relocate.status(self.home)["state"], "none")
        connect.write_bytes(b"MZ")
        (self.port.prefix / markers.PREFIX).write_text("tmnf:1\n")
        self.assertEqual(relocate.status(self.home)["state"], "none")
        self.assertEqual(self.migrate(), 0)
        self.assertTrue(self.port.prefix.is_dir())
        kept = relocate.plan(self.home, os.environ).kept
        self.assertTrue(any("another ownership marker" in line for line in kept), kept)

    def test_our_own_marker_is_accepted_and_kept(self):
        (self.port.prefix / markers.PREFIX).write_text("tm-2020:1\n")
        self.migrate()
        self.assert_moved()

    def test_another_volume_keeps_it_without_blocking_anything(self):
        real = relocate._device

        def device(path):
            return real(path) + (1 if str(path).startswith(str(self.port.data)) else 0)

        with mock.patch.object(relocate, "_device", device):
            plan = relocate.plan(self.home, os.environ)
        self.assertEqual(plan.blocked, [])
        self.assertNotIn("port-prefix", {move.kind for move in plan.moves})
        self.assertTrue(any("different disk" in line for line in plan.kept))

    def test_a_running_connect(self):
        with mock.patch.object(
            operation_guard, "check_inactive", side_effect=operation_guard.Busy("Wine is active")
        ):
            picture = tree(self.home)
            with self.assertRaisesRegex(relocate.Busy, "running"):
                self.migrate()
            self.assertEqual(tree(self.home), picture)
            status = relocate.status(self.home)
        self.assertEqual((status["state"], status["reason"]), ("blocked", relocate.BUSY))

    def test_a_failure_puts_it_back_without_the_marker(self):
        before = {name: tree(self.port.prefix.parent / name) for name in ("prefix", "logs")}
        with mock.patch.object(relocate, "_move", side_effect=OSError(5, "injected failure")):
            with self.assertRaisesRegex(OSError, "put back"):
                self.migrate()
        for name, picture in before.items():
            self.assertEqual(tree(self.port.prefix.parent / name), picture, name)
        self.assertEqual(relocate._identity(self.port.prefix), self.prefix_identity)
        self.assertFalse(os.path.lexists(self.port.prefix / markers.PREFIX))
        self.assertFalse(os.path.lexists(self.port.data / relocate.JOURNAL))
        self.assertFalse(os.path.lexists(self.port.data / "games"))
        self.assertTrue(self.port.app.is_dir())

    def test_a_crash_resumes_to_the_new_layout(self):
        for crash in ("before", "after"):
            with self.subTest(crash=crash):
                if crash == "before":
                    patch = mock.patch.object(relocate, "_move", side_effect=Crash())
                else:
                    patch = mock.patch.object(relocate, "_finish_port", side_effect=Crash())
                with patch, mock.patch.object(relocate, "_rollback", side_effect=Crash()):
                    with self.assertRaises(Crash):
                        self.migrate()
                self.assertTrue((self.port.data / relocate.JOURNAL).is_file())
                # The marker is written before the rename, so the prefix is ours either way.
                prefix = self.port.prefix if crash == "before" else self.port.new_prefix
                self.assertEqual((prefix / markers.PREFIX).read_text(), "tm-2020:1\n")
                status = relocate.status(self.home)
                self.assertEqual((status["state"], status["partial"]), ("pending", True))
                self.migrate()
                self.assert_moved()
                self.assertFalse(os.path.lexists(self.port.root))
                self.reset()

    def reset(self):
        import shutil

        for child in list(self.home.iterdir()):
            shutil.rmtree(child)
        self.port.install()
        self.prefix_identity = relocate._identity(self.port.prefix)

    def test_a_record_of_v0_10_0_resumes(self):
        """Its journal also holds ports and shared folders, and may name a user's link."""
        port, old = self.port, self.legacy
        old.install("tmnf")
        old.shared()
        real_logs = self.home / "Elsewhere/logs"
        real_logs.parent.mkdir()
        old.logs.rename(real_logs)
        old.logs.symlink_to(real_logs, target_is_directory=True)
        saves = fingerprint(old.userdata("tmnf"))
        moves = []
        for kind, source, target, nominal, title in (
            ("prefix", old.root("tmnf") / "prefix", old.data / "games/tmnf/prefix", None, "tmnf"),
            ("saves", old.userdata("tmnf"), old.data / "saves/tmnf", None, "tmnf"),
            ("cache", old.cache, old.data / "cache", None, None),
            ("logs", real_logs, old.data / "logs", old.logs, None),
            ("port-prefix", port.prefix, port.new_prefix, None, "tm-2020"),
        ):
            moves.append(
                {
                    "kind": kind,
                    "source": str(source),
                    "target": str(target),
                    "nominal": str(nominal or source),
                    "title": title,
                    "identity": list(relocate._identity(source)),
                }
            )
        root = str(old.root("tmnf"))
        journal = {
            "version": 1,
            "moves": moves,
            "roots": [[root, root]],
            "cache": [str(old.cache), str(old.cache)],
            "logs": [str(old.logs), str(real_logs)],
            "ports": [{"title": "tm-2020", "marker": True}],
        }
        # It died after the first rename.
        (old.data / "games/tmnf").mkdir(parents=True)
        (old.root("tmnf") / "prefix").rename(old.data / "games/tmnf/prefix")
        (old.data / relocate.JOURNAL).write_text(json.dumps(journal))
        self.assertEqual(relocate.status(self.home)["state"], "pending")
        self.assertEqual(self.migrate(), 4)
        self.assert_moved()
        self.assertEqual(fingerprint(old.data / "saves/tmnf"), saves)
        self.assertEqual((old.data / "logs/play.log").read_text(), "log")
        self.assertTrue((old.data / "cache/directx_Jun2010_redist.exe").is_file())
        # The support folder was not in that record, so it still waits.
        self.assertEqual(relocate.status(self.home)["from"], [str(old.support)])
        self.migrate()
        self.assertEqual(relocate.status(self.home)["state"], "none")

    def test_connect_data_under_another_windows_user_is_reported(self):
        other = self.port.prefix / "drive_c/users/someone"
        self.port.profile.rename(other)
        self.migrate()
        self.assertTrue(
            any(
                "Windows user someone; you may have to sign in again" in line
                for line in self.messages
            ),
            self.messages,
        )
        self.assertTrue((self.port.new_prefix / "drive_c/users/someone").is_dir())

    def test_a_failed_documents_copy_says_what_to_copy(self):
        with mock.patch.object(shutil_module, "copytree", side_effect=OSError(13, "denied")):
            self.migrate()
        self.assert_moved()
        expected = (
            f"warning: copy {self.home / 'Documents/Trackmania'} to "
            f"{self.port.saves / 'Trackmania'} yourself"
        )
        self.assertTrue(any(line.startswith(expected) for line in self.messages), self.messages)
        self.assertTrue((self.home / "Documents/Trackmania/Config/User.Profile.Gbx").is_file())

    def test_it_moves_together_with_an_earlier_release(self):
        self.legacy.install("tmnf")
        self.legacy.shared()
        self.migrate()
        self.assert_moved()
        self.assertTrue((self.port.data / "saves/tmnf").is_dir())
        self.assertFalse(os.path.lexists(self.home / "Games"))

    def test_the_snapshot_lists_it_and_changes_nothing(self):
        picture = tree(self.home)
        payload = SnapshotReadOnlyTests.snapshot(self)  # type: ignore[arg-type]
        self.assertEqual(tree(self.home), picture)
        self.assertEqual(payload["migration"]["state"], "pending")
        self.assertIn(str(self.port.root), payload["migration"]["from"])


class AdoptPortProfileTests(Base):
    def test_only_links_to_the_account_folders_change(self):
        port = Upstream(self.home)
        port.install(app=False)
        (port.prefix / markers.PREFIX).write_text("tm-2020:1\n")
        elsewhere = self.home / "Elsewhere"
        elsewhere.mkdir()
        (port.profile / "Music").unlink()
        (port.profile / "Music").symlink_to(elsewhere)
        (port.profile / "Pictures").unlink()
        (port.profile / "Pictures").mkdir()
        (port.profile / "Pictures/photo.png").write_bytes(b"png")
        changed = managed_paths.adopt_port_profile(
            port.prefix, port.saves, self.home, title="tm-2020"
        )
        names = sorted(path.name for path in changed)
        self.assertEqual(names, ["Desktop", "Documents", "Downloads", "Videos"])
        self.assertEqual(os.readlink(port.profile / "Music"), str(elsewhere))
        self.assertTrue((port.profile / "Pictures/photo.png").is_file())
        # The host folders themselves are never touched.
        self.assertTrue((self.home / "Documents/Trackmania").is_dir())
        self.assertEqual(
            managed_paths.adopt_port_profile(port.prefix, port.saves, self.home, title="tm-2020"),
            [],
        )
        with self.assertRaises(ValueError):
            managed_paths.adopt_port_profile(port.prefix, port.saves, self.home, title="tmnf")
