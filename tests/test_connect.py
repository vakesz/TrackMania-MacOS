"""trackmania_mac.install.connect: the game folder Connect records, the Wine
profile, Openplanet's folder and state, and the Documents copy of a migration."""

from __future__ import annotations

import errno
import json
import os
import pwd
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/python"))

from trackmania_mac import markers  # noqa: E402
from trackmania_mac.install import connect  # noqa: E402

GAME_ID = 5595
DEFAULT = "drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher/games/Trackmania"


def system_reg(install_dir: str, game_id: int = GAME_ID) -> str:
    """A Wine system.reg with Connect's Installs key, escaped as Wine writes it."""
    escaped = install_dir.replace("\\", "\\\\")
    return (
        "WINE REGISTRY Version 2\n"
        ";; All keys relative to \\\\Machine\n\n"
        "[Software\\\\Wow6432Node\\\\Ubisoft\\\\Launcher] 1793599000\n"
        '"InstallDir"="C:\\\\elsewhere\\\\"\n\n'
        f"[Software\\\\Wow6432Node\\\\Ubisoft\\\\Launcher\\\\Installs\\\\{game_id}] 1793599005\n"
        "#time=1dc0000000000000\n"
        f'"InstallDir"="{escaped}"\n'
        '"Language"="en-US"\n\n'
    )


class WineLineTests(unittest.TestCase):
    def test_only_the_unquoted_arguments_are_escaped_for_cmd(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            (Path(folder) / "prefix/drive_c").mkdir(parents=True)
            script = (
                ". src/shell/lib/common.sh; . src/shell/lib/install/connect.sh; "
                'connect_wine_bounded() { cat "$TRACKMANIA_MAC_PREFIX/drive_c/trackmania-mac-run.bat"; }; '
                'connect_wine_line 1 "$TRACKMANIA_MAC_PREFIX/drive_c/A & B^2 100%/x.exe" '
                "'/D=C:\\A & B^2 100%'"
            )
            result = subprocess.run(
                ["/bin/bash", "-euc", script],
                cwd=ROOT,
                env={
                    "PATH": "/usr/bin:/bin",
                    "HOME": folder,
                    "TRACKMANIA_MAC_PREFIX": f"{folder}/prefix",
                    "TRACKMANIA_MAC_TITLE": "tm-2020",
                },
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines()[1],
            '"C:\\A & B^2 100%%\\x.exe" /D=C:\\A ^& B^^2 100%%',
        )


class GameDirTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(folder.cleanup)
        self.prefix = Path(folder.name) / "prefix"
        (self.prefix / "drive_c").mkdir(parents=True)

    def game_dir(self, install_dir=None, game_id=GAME_ID):
        if install_dir is not None:
            (self.prefix / "system.reg").write_text(system_reg(install_dir, game_id))
        return connect.game_dir(self.prefix, GAME_ID, "Trackmania")

    def test_default_folder_without_a_record(self):
        self.assertEqual(self.game_dir(), (self.prefix / DEFAULT, None))
        self.assertEqual(self.game_dir("C:/Games/Other/", game_id=1), (self.prefix / DEFAULT, None))
        (self.prefix / "system.reg").write_bytes(b"\xff\xfe not a registry [")
        self.assertEqual(connect.game_dir(self.prefix, GAME_ID, "Trackmania")[1], None)

    def record(self, header, value="C:/Games/Here", newline="\n"):
        """game_dir of a registry holding HEADER, between two other sections."""
        lines = [
            "WINE REGISTRY Version 2",
            "[Software\\\\Before] 1",
            header,
            f'"InstallDir"="{value}"',
        ]
        text = newline.join([*lines, "[Software\\\\After] 1", '"InstallDir"="C:/Games/No"', ""])
        (self.prefix / "system.reg").write_bytes(text.encode())
        return connect.game_dir(self.prefix, GAME_ID, "Trackmania")[0]

    def test_the_section_is_found_however_its_header_is_written(self):
        header = f"[Software\\\\Wow6432Node\\\\Ubisoft\\\\Launcher\\\\Installs\\\\{GAME_ID}] 1"
        found = self.prefix / "drive_c/Games/Here"
        for written in (
            header,
            header.upper(),
            header.replace("Ubisoft", "\\x0055bisoft"),
            header.replace("Ubisoft", "\\125bisoft"),
            header.replace("Ubisoft", "Ubi\\soft"),
            header.replace("Ubisoft", "Ubi\u017foft"),
            header.replace(str(GAME_ID), "\\x0035595"),
        ):
            for newline in ("\n", "\r\n"):
                with self.subTest(header=written, newline=newline):
                    self.assertEqual(self.record(written, newline=newline), found)
        for written in (
            header.replace(str(GAME_ID), f"{GAME_ID}0"),
            header.replace(str(GAME_ID), f"{GAME_ID}\\\\Sub"),
            header.replace(str(GAME_ID), f"{GAME_ID}\\]"),
        ):
            with self.subTest(header=written):
                self.assertEqual(self.record(written), self.prefix / DEFAULT)

    def test_the_last_matching_section_wins(self):
        text = system_reg("C:/Games/Old") + system_reg("C:/Games/New").upper().replace(
            "C:/GAMES/NEW", "C:/Games/New"
        )
        (self.prefix / "system.reg").write_text(text)
        self.assertEqual(self.game_dir(), (self.prefix / "drive_c/Games/New", None))

    def test_a_malformed_header_anywhere_is_not_read_past(self):
        good = system_reg("C:/Games/Here")
        for bad in ("[Software\\\\Trunc", "[Software\\]", "[Software\\xZZ] 1", "[\\xd800] 1"):
            with self.subTest(header=bad):
                (self.prefix / "system.reg").write_text(good + bad)
                self.assertEqual(self.game_dir(), (self.prefix / DEFAULT, None))

    def test_either_slash_and_any_case(self):
        expected = self.prefix / "drive_c/users/me/Games/Trackmania"
        for value in (
            "C:/users/me/Games/Trackmania/",
            "c:\\users\\me\\Games\\Trackmania",
            "C:\\users/me//Games\\Trackmania\\",
        ):
            with self.subTest(value=value):
                self.assertEqual(self.game_dir(value), (expected, None))
        # Wine finds an existing folder whatever the case.
        real = self.prefix / "drive_c/Program Files (x86)/Ubisoft/Games/Trackmania"
        real.mkdir(parents=True)
        location, problem = self.game_dir("C:/program files (x86)/ubisoft/games/TRACKMANIA")
        self.assertIsNone(problem)
        self.assertTrue(os.path.samefile(location, real))

    def test_a_location_outside_the_prefix_is_not_used(self):
        for value in ("Z:/Users/me/Games/Trackmania", "D:\\Games", "C:/../../etc", "C:/a\x01b"):
            with self.subTest(value=value):
                location, problem = self.game_dir(value)
                self.assertEqual(location, self.prefix / DEFAULT)
                self.assertIn("outside the Wine prefix", problem)
        with tempfile.TemporaryDirectory(dir="/private/tmp") as outside:
            (self.prefix / "drive_c/Games").symlink_to(outside)
            location, problem = self.game_dir("C:/Games/Trackmania")
            self.assertEqual(location, self.prefix / DEFAULT)
            self.assertIn("C:/Games/Trackmania", problem)

    def test_command_line(self):
        out = mock.patch("sys.stdout", new_callable=lambda: __import__("io").StringIO())
        with out as stdout:
            self.assertEqual(
                connect.main(["game-dir", str(self.prefix), str(GAME_ID), "Trackmania"]), 0
            )
        self.assertEqual(stdout.getvalue().strip(), str(self.prefix / DEFAULT))
        self.game_dir("Z:/x")
        with mock.patch("sys.stderr", new_callable=lambda: __import__("io").StringIO()) as err:
            self.assertEqual(
                connect.main(["game-dir", str(self.prefix), str(GAME_ID), "Trackmania"]), 1
            )
        self.assertTrue(err.getvalue().startswith("error: "))
        with mock.patch("sys.stderr"):
            self.assertEqual(connect.main(["game-dir", str(self.prefix), "x", "T"]), 2)


class ProfileTests(unittest.TestCase):
    def test_profile_is_the_account_name_unless_user_names_another(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            prefix = Path(folder)
            name = pwd.getpwuid(os.getuid()).pw_name
            with mock.patch.dict(os.environ, USER="someone"):
                self.assertEqual(connect.profile_dir(prefix), prefix / "drive_c/users" / name)
                (prefix / "drive_c/users/someone").mkdir(parents=True)
                self.assertEqual(connect.profile_dir(prefix), prefix / "drive_c/users/someone")
            with mock.patch.dict(os.environ, USER=".."):
                self.assertEqual(connect.profile_dir(prefix), prefix / "drive_c/users" / name)


class OpenplanetFolderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.prefix = base / "prefix"
        self.userdata = base / "saves"
        self.profile = connect.profile_dir(self.prefix)
        self.profile.mkdir(parents=True)
        self.lines: list[str] = []

    def link(self):
        connect.link_openplanet_folder(self.prefix, self.userdata, self.lines.append)
        return self.profile / connect.OPENPLANET_FOLDER

    def test_links_a_missing_folder_into_the_saves(self):
        link = self.link()
        self.assertEqual(os.readlink(link), str(self.userdata / "OpenplanetNext"))
        self.assertTrue((self.userdata / "OpenplanetNext").is_dir())
        self.link()
        self.assertEqual(self.lines, [])

    def test_a_deleted_target_is_created_again(self):
        self.link()
        (self.userdata / "OpenplanetNext").rmdir()
        self.assertTrue(self.link().is_dir())
        self.assertEqual(self.lines, [])

    def test_moves_a_real_folder_once_and_never_overwrites(self):
        real = self.profile / "OpenplanetNext"
        (real / "Plugins").mkdir(parents=True)
        (real / "Plugins/a.op").write_text("a")
        link = self.link()
        self.assertTrue(link.is_symlink())
        self.assertEqual((self.userdata / "OpenplanetNext/Plugins/a.op").read_text(), "a")
        link.unlink()
        real.mkdir()
        self.link()
        self.assertFalse(real.is_symlink())
        self.assertIn("already exists", self.lines[-1])

    def test_a_link_elsewhere_is_kept(self):
        (self.profile / "OpenplanetNext").symlink_to("/nowhere")
        self.assertEqual(os.readlink(self.link()), "/nowhere")
        self.assertIn("links elsewhere", self.lines[-1])

    def test_without_a_profile_nothing_happens(self):
        self.profile.rmdir()
        self.link()
        self.assertFalse(os.path.lexists(self.profile))
        self.assertIn("is missing", self.lines[-1])


class ImportDocumentsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.home = base / "home"
        self.userdata = base / "saves"
        self.root = base / "root"
        self.lines: list[str] = []

    def run_import(self):
        return connect.import_documents(self.home, self.userdata, self.root, self.lines.append)

    def test_copies_existing_folders_once_and_keeps_the_source(self):
        source = self.home / "Documents/Trackmania/Replays"
        source.mkdir(parents=True)
        (source / "r.Gbx").write_text("r")
        (self.home / "Documents/Trackmania/link").symlink_to("/etc")
        self.assertEqual(self.run_import(), ["Trackmania"])
        self.assertEqual((self.userdata / "Trackmania/Replays/r.Gbx").read_text(), "r")
        self.assertTrue((self.userdata / "Trackmania/link").is_symlink())
        self.assertEqual((source / "r.Gbx").read_text(), "r")
        self.assertTrue((self.root / markers.DOCUMENTS_IMPORTED).is_file())
        self.assertEqual(
            [p.name for p in self.userdata.iterdir() if p.name.startswith(".")],
            [],
        )
        # The marker makes it once per title root.
        (self.home / "Documents/OpenplanetNext").mkdir()
        self.assertEqual(self.run_import(), [])
        self.assertFalse((self.userdata / "OpenplanetNext").exists())

    def test_nothing_to_copy_still_writes_the_marker(self):
        self.assertEqual(self.run_import(), [])
        self.assertTrue((self.root / markers.DOCUMENTS_IMPORTED).is_file())
        self.assertFalse(self.userdata.exists())

    def test_never_overwrites_and_skips_links(self):
        (self.home / "Documents/Trackmania").mkdir(parents=True)
        (self.home / "Documents/OpenplanetNext").symlink_to(self.home)
        (self.userdata / "Trackmania").mkdir(parents=True)
        (self.userdata / "Trackmania/mine").write_text("keep")
        self.assertEqual(self.run_import(), [])
        self.assertEqual((self.userdata / "Trackmania/mine").read_text(), "keep")
        self.assertFalse(os.path.lexists(self.userdata / "OpenplanetNext"))
        self.assertIn("Kept", self.lines[0])

    def test_a_failed_copy_leaves_no_staging_and_no_marker(self):
        (self.home / "Documents/Trackmania").mkdir(parents=True)
        with mock.patch.object(connect.shutil, "disk_usage", return_value=mock.Mock(free=0)):
            self.assertEqual(self.run_import(), [])
        self.assertIn("not enough free space", self.lines[-1])
        self.assertEqual(list(self.userdata.iterdir()), [])
        self.assertFalse(os.path.lexists(self.root / markers.DOCUMENTS_IMPORTED))

    def test_denied_documents_access_leaves_no_marker(self):
        denied = PermissionError(errno.EPERM, "Operation not permitted")
        real_lstat = Path.lstat

        def lstat(path):
            if path.parent == self.home / "Documents":
                raise denied
            return real_lstat(path)

        with mock.patch.object(Path, "lstat", lstat):
            self.assertEqual(self.run_import(), [])
        self.assertTrue(all("Operation not permitted" in line for line in self.lines))
        self.assertFalse(os.path.lexists(self.root / markers.DOCUMENTS_IMPORTED))


class OpenplanetStateTests(unittest.TestCase):
    def test_marker_follows_the_game_executable(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            prefix = Path(folder) / "prefix"
            game = prefix / "game"
            game.mkdir(parents=True)
            exe = game / "Trackmania.exe"
            exe.write_bytes(b"MZ one")

            def state():
                return connect.openplanet_state(prefix, game, game_exe="Trackmania.exe")

            self.assertEqual(state(), {"status": "missing", "version": None})
            connect.record_openplanet(prefix, game, "1.29.14", game_exe="Trackmania.exe")
            record = json.loads((prefix / markers.OPENPLANET).read_text())
            self.assertEqual(record["exe_size"], 6)
            self.assertEqual(state()["status"], "missing")  # no Openplanet.dll yet
            (game / connect.OPENPLANET_DLL).write_bytes(b"dll")
            self.assertEqual(state(), {"status": "current", "version": "1.29.14"})
            # Touched but unchanged: the hash decides.
            os.utime(exe, ns=(1, 1))
            self.assertEqual(state()["status"], "current")
            exe.write_bytes(b"MZ two")
            self.assertEqual(state(), {"status": "stale", "version": "1.29.14"})
            (prefix / markers.OPENPLANET).write_text("{")
            self.assertEqual(state()["status"], "missing")

    def test_a_failed_marker_write_leaves_no_staging_file(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            prefix = Path(folder)
            (prefix / "Trackmania.exe").write_bytes(b"MZ")
            with (
                mock.patch.object(connect.os, "replace", side_effect=OSError("disk full")),
                self.assertRaisesRegex(OSError, "disk full"),
            ):
                connect.record_openplanet(prefix, prefix, "1.29.14", game_exe="Trackmania.exe")
            self.assertEqual(os.listdir(prefix), ["Trackmania.exe"])

    def test_choice_defaults_to_on(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            root = Path(folder)
            self.assertTrue(connect.openplanet_enabled(root))
            choice = root / markers.OPENPLANET_CHOICE
            choice.write_text("off\n")
            self.assertFalse(connect.openplanet_enabled(root))
            choice.write_text("on\n")
            self.assertTrue(connect.openplanet_enabled(root))
            choice.unlink()
            choice.symlink_to(root / "elsewhere")
            self.assertTrue(connect.openplanet_enabled(root))


def make_profile(prefix: Path, name: str | None = None) -> Path:
    profile = prefix / "drive_c/users" / (name or pwd.getpwuid(os.getuid()).pw_name)
    profile.mkdir(parents=True)
    return profile


class SoftwareCompositingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        self.prefix = Path(temporary.name) / "prefix"
        self.profile = make_profile(self.prefix)
        self.state = self.profile / connect.LOCAL_STATE_DIR / connect.LOCAL_STATE
        self.lines: list[str] = []

    def run_edit(self):
        with mock.patch.dict(os.environ, {"USER": ""}):
            return connect.software_compositing(self.prefix, self.lines.append)

    def test_a_missing_file_is_created_with_the_setting(self):
        self.assertTrue(self.run_edit())
        self.assertEqual(
            json.loads(self.state.read_text()), {"hardware_acceleration_mode": {"enabled": False}}
        )
        self.assertFalse(self.run_edit())

    def test_other_settings_are_kept(self):
        self.state.parent.mkdir(parents=True)
        self.state.write_text(json.dumps({"a": 1, "hardware_acceleration_mode": {"enabled": True}}))
        self.assertTrue(self.run_edit())
        self.assertEqual(
            json.loads(self.state.read_text()),
            {"a": 1, "hardware_acceleration_mode": {"enabled": False}},
        )
        self.assertEqual(list(self.state.parent.iterdir()), [self.state])

    def test_malformed_or_deeply_nested_json_is_replaced_with_a_warning(self):
        self.state.parent.mkdir(parents=True)
        for text in (
            "{oops",
            "[" * 200_000 + "]" * 200_000,
            '{"a": ' * 200_000 + "1" + "}" * 200_000,
        ):
            self.state.write_text(text)
            self.lines.clear()
            with self.subTest(text=text[:4]):
                self.assertTrue(self.run_edit())
                self.assertEqual(
                    json.loads(self.state.read_text()),
                    {"hardware_acceleration_mode": {"enabled": False}},
                )
                self.assertEqual(len(self.lines), 1)

    def test_links_are_never_followed(self):
        outside = self.prefix.parent / "outside"
        outside.mkdir()
        target = outside / "Local State"
        target.write_text("{}")
        self.state.parent.mkdir(parents=True)
        self.state.symlink_to(target)
        with self.assertRaises(OSError):
            self.run_edit()
        self.assertEqual(target.read_text(), "{}")
        self.state.unlink()
        folder = self.profile / "AppData/Local/Ubisoft Game Launcher/cache"
        (folder / "http2").rmdir()
        (folder / "http2").symlink_to(outside)
        with self.assertRaises(OSError):
            self.run_edit()
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["Local State"])

    def test_a_missing_profile_is_an_error(self):
        with self.assertRaises(OSError):
            connect.software_compositing(self.prefix / "nothing", self.lines.append)


class ProfileNoteTests(unittest.TestCase):
    def test_only_one_other_user_with_connect_data_is_reported(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            prefix = Path(folder) / "prefix"
            mine = make_profile(prefix)
            with mock.patch.dict(os.environ, {"USER": ""}):
                self.assertIsNone(connect.profile_user_note(prefix))
                other = make_profile(prefix, "someone")
                (other / connect.CONNECT_PROFILE_DATA).mkdir(parents=True)
                note = connect.profile_user_note(prefix)
                self.assertIn("Windows user someone", note)
                (mine / connect.CONNECT_PROFILE_DATA).mkdir(parents=True)
                self.assertIsNone(connect.profile_user_note(prefix))


class CheckDownloadTests(unittest.TestCase):
    def test_answers_are_classified(self):
        cases = {
            "": "NO ANSWER",
            "HTTP/1.1 200 OK\r\nServer: AkamaiGHost\r\n\r\nbody": "OPEN",
            "HTTP/1.1 403 Forbidden\r\n\r\n<h1>Application Control Violation</h1>": "BLOCKED",
            "HTTP/1.1 200 OK\r\nServer: nginx\r\n\r\nServer: akamai": "UNKNOWN",
        }
        for response, status in cases.items():
            with self.subTest(status=status):
                self.assertEqual(connect._download_status(response)[0], status)

    def test_a_missing_curl_reads_as_no_answer(self):
        with mock.patch.object(connect, "CURL", "/nonexistent/curl"):
            status, _ = connect.check_download()
        self.assertEqual(status, "NO ANSWER")

    def test_control_characters_in_the_server_name_are_dropped(self):
        response = "HTTP/1.1 200 OK\r\nServer: evil\x1b[2J\x07\x9bname\r\n\r\n"
        status, text = connect._download_status(response)
        self.assertEqual(status, "UNKNOWN")
        self.assertIn("(server: evil[2Jname)", text)
        self.assertFalse(any(ord(char) < 32 or 0x7F <= ord(char) <= 0x9F for char in text))
        # Nothing but control characters: no server detail at all.
        self.assertNotIn(
            "server:", connect._download_status("HTTP/1.1 200 OK\r\nServer: \x1b\x07\r\n\r\n")[1]
        )


class SessionTests(unittest.TestCase):
    def hold(self, path):
        """A separate process holding an exclusive flock on PATH until stdin closes."""
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl, os, sys; fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600);"
             "fcntl.flock(fd, fcntl.LOCK_EX); print('held', flush=True); sys.stdin.read()",
             str(path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )  # fmt: skip
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.stdin.close)
        self.assertEqual(holder.stdout.readline(), "held\n")
        return holder

    def test_only_a_held_session_lock_counts(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            root = Path(folder)
            record = root / markers.CONNECT_SESSION
            lock = root / (markers.CONNECT_SESSION + ".lock")
            self.assertFalse(connect.session_alive(root))
            # A stale record naming a live, unrelated process (a reused pid) is not a session.
            record.write_text(f"{os.getpid()}\n")
            self.assertFalse(connect.session_alive(root))
            lock.touch()
            self.assertFalse(connect.session_alive(root))
            holder = self.hold(lock)
            self.assertTrue(connect.session_alive(root))
            # The pid in the record does not matter, only the lock.
            record.write_text("abc")
            self.assertTrue(connect.session_alive(root))
            holder.stdin.close()
            holder.wait()
            self.assertFalse(connect.session_alive(root))
            # A link in place of the lock is never followed.
            lock.unlink()
            other = root / "other.lock"
            self.hold(other)
            lock.symlink_to(other)
            self.assertFalse(connect.session_alive(root))


if __name__ == "__main__":
    unittest.main()
