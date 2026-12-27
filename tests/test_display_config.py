"""The Resolution preset's change to a game's settings file (install/display_config.py).

Fixtures are shaped like the files the games and their launchers write and live
in temporary folders; nothing touches a real prefix.
"""

from __future__ import annotations

import io
import json
import os
import struct
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from trackmania_mac.build import game_profile
from trackmania_mac.hub import registry
from trackmania_mac.install import display_config, system_config

ROOT = Path(__file__).resolve().parents[1]
NAME = "Default.SystemConfig.Gbx"
SETTINGS = json.loads((ROOT / "config/game-settings.json").read_text())
# Synthetic stand-ins, never real credentials.
FAKE_KEY = "TEST0-FAKE0-KEY00-00000"
FAKE_LOGIN = "fakelogin"
FAKE_PASSWORD = "fakepassword"


def sunrise_text() -> bytes:
    """A text GBX shaped like the Sunrise eXtreme launcher's: a registered key,
    master-server credentials, the display node with three chunks, and chunks on
    both sides of it."""
    chunk = system_config._chunk
    tokens = ["b005000", "0", "1", "0"]
    tokens += chunk("b005008", ["en"])
    tokens += chunk("b005012", [FAKE_LOGIN, FAKE_PASSWORD, FAKE_KEY, "False", "0"])
    display = chunk("b013001", ["800", "600", "0", "1", "0", "0", "False", "False"])
    display += chunk("b013003", ["False", "1", "False", "0", "False", "True"])
    display += chunk("b01300d", system_config.PC3_QUALITY_TOKENS)
    tokens += chunk("b005020", ["False"] + display + ["facade01"])
    tokens += chunk("b005031", ["False", "", "", "2350", "0", "False", "", "3", "False"])
    tokens += ["facade01", ""]
    return system_config.TEXT_2006_HEADER + "\r\n".join(tokens).encode("ascii")


def eswc_seed() -> bytes:
    return system_config.generate("text-2006", SETTINGS)


def _binary_chunk(ident: int, data: bytes) -> bytes:
    return struct.pack("<I", ident) + b"PIKS" + struct.pack("<I", len(data)) + data


def forever_binary() -> bytes:
    """A binary GBX shaped like a Forever SystemConfig the game rewrote: a user
    header, a language chunk with a string before the display node, display
    chunks around 0x0B013001, and chunks after the node."""
    end = struct.pack("<I", 0xFACADE01)
    words = lambda *values: struct.pack("<" + "I" * len(values), *values)  # noqa: E731
    display = _binary_chunk(0x0B013001, words(1280, 720, 2, 1, 0, 0, 0, 0))
    display += _binary_chunk(0x0B013009, words(0, 0, 1, 0))
    display += _binary_chunk(0x0B013010, struct.pack("<f", 1.0))
    display += end
    body = _binary_chunk(0x0B005008, words(2) + b"en")
    body += _binary_chunk(0x0B005020, words(0) + display)
    body += _binary_chunk(0x0B005034, words(1, 1, 0, 1, 6, 0, 0)) + end
    user = words(1, 0x0B005000, 4) + words(7)
    return (
        b"GBX"
        + struct.pack("<H", 6)
        + b"BUUR"
        + words(0x0B005000, len(user))
        + user
        + words(1, 0)
        + body
    )


def tokens_of(data: bytes):
    return data[len(system_config.TEXT_2006_HEADER) :].split(b"\r\n")


class TextTests(unittest.TestCase):
    def test_only_size_fullscreen_and_their_lengths_change(self):
        before = sunrise_text()
        after = display_config.set_display(before, "text-2006", 3024, 1964)
        old, new = tokens_of(before), tokens_of(after)
        self.assertEqual(len(old), len(new))
        changed = [index for index, (a, b) in enumerate(zip(old, new, strict=False)) if a != b]
        display = old.index(b"b013001")
        node = old.index(b"b005020")
        self.assertEqual(changed, [node + 2, display + 2, display + 3, display + 4, display + 10])
        self.assertEqual(new[display + 3 : display + 5], [b"3024", b"1964"])
        self.assertEqual(new[display + 10], b"True")
        self.assertEqual(
            int(new[display + 2]), sum(len(t) + 2 for t in new[display + 3 : display + 11])
        )

    def test_the_key_chunk_stays_byte_for_byte(self):
        before = sunrise_text()
        after = display_config.set_display(before, "text-2006", 3024, 1964)
        start = before.index(b"b005012")
        stop = before.index(b"b005020")
        self.assertEqual(after[start:stop], before[start:stop])
        self.assertEqual(after[:start], before[:start])
        tail = before.index(b"b005031")
        self.assertEqual(after[after.index(b"b005031") :], before[tail:])
        path = Path(tempfile.mkdtemp()) / NAME
        self.addCleanup(lambda: (path.unlink(), path.parent.rmdir()))
        path.write_bytes(after)
        self.assertTrue(system_config.install_key_present(path))

    def test_the_seed_can_be_changed_and_a_second_change_is_stable(self):
        once = display_config.set_display(eswc_seed(), "text-2006", 1512, 982)
        self.assertEqual(display_config.set_display(once, "text-2006", 1512, 982), once)
        back = display_config.set_display(once, "text-2006", 1280, 720)
        self.assertEqual(back, display_config.set_display(eswc_seed(), "text-2006", 1280, 720))

    def test_refuses_anything_it_does_not_fully_understand(self):
        good = sunrise_text()
        cases = {
            "garbage": b"not a settings file",
            "binary": forever_binary(),
            "no end": good[: -len(b"facade01\r\n")],
            "bad length": good.replace(
                b"b013001\r\n1397442896\r\n", b"b013001\r\n1397442896\r\n1", 1
            ),
            "no skip marker": good.replace(b"b013003\r\n1397442896", b"b013003\r\n1397442895", 1),
            "two display nodes": good.replace(b"b005031", b"b005020", 1),
            "no display chunk": good.replace(b"b013001", b"b013002", 1),
            "bad fullscreen": good.replace(
                b"0\r\nFalse\r\nFalse\r\nb013003", b"0\r\nFalse\r\nMaybe\r\nb013003", 1
            ),
            "bad width": good.replace(b"800\r\n600", b"8x0\r\n600", 1),
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(display_config.DisplayConfigError):
                display_config.set_display(data, "text-2006", 1512, 982)

    def test_every_truncation_is_refused(self):
        good = sunrise_text()
        for length in range(len(good)):
            with self.subTest(length), self.assertRaises(display_config.DisplayConfigError):
                display_config.set_display(good[:length], "text-2006", 1512, 982)


class ForeverTests(unittest.TestCase):
    def offsets(self, data: bytes) -> int:
        return data.index(struct.pack("<I", 0x0B013001)) + 12

    def test_only_size_and_fullscreen_change(self):
        for before in (forever_binary(), game_profile.generate(SETTINGS)):
            with self.subTest(len(before)):
                after = display_config.set_display(before, "forever", 3024, 1964)
                first = self.offsets(before)
                self.assertEqual(len(after), len(before))
                changed = {index for index in range(len(before)) if before[index] != after[index]}
                allowed = set(range(first, first + 8)) | set(range(first + 28, first + 32))
                self.assertTrue(changed <= allowed, sorted(changed - allowed))
                self.assertEqual(struct.unpack_from("<8I", after, first)[:2], (3024, 1964))
                self.assertEqual(struct.unpack_from("<I", after, first + 28), (1,))
                self.assertEqual(display_config.set_display(after, "forever", 3024, 1964), after)

    def test_a_compressed_body_is_refused(self):
        data = forever_binary().replace(b"BUUR", b"BUCR", 1)
        with self.assertRaisesRegex(display_config.DisplayConfigError, "compressed"):
            display_config.set_display(data, "forever", 1512, 982)

    def test_refuses_anything_it_does_not_fully_understand(self):
        good = forever_binary()
        node = good.index(struct.pack("<I", 0x0B005020))
        cases = {
            "garbage": b"GBX garbage",
            "text": sunrise_text(),
            "trailing bytes": good + b"\0",
            "external references": good.replace(
                struct.pack("<II", 1, 0) + struct.pack("<I", 0x0B005008),
                struct.pack("<II", 1, 1) + struct.pack("<I", 0x0B005008),
                1,
            ),
            "no skip marker": good[: node + 4] + b"SKIP" + good[node + 8 :],
            "bad fullscreen": good.replace(
                struct.pack("<8I", 1280, 720, 2, 1, 0, 0, 0, 0),
                struct.pack("<8I", 1280, 720, 2, 1, 0, 0, 0, 7),
                1,
            ),
            "no display chunk": good.replace(
                struct.pack("<I", 0x0B013001), struct.pack("<I", 0x0B013002), 1
            ),
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(display_config.DisplayConfigError):
                display_config.set_display(data, "forever", 1512, 982)

    def test_every_truncation_is_refused(self):
        good = forever_binary()
        for length in range(len(good)):
            with self.subTest(length), self.assertRaises(display_config.DisplayConfigError):
                display_config.set_display(good[:length], "forever", 1512, 982)

    def test_size_is_validated(self):
        for size in ((0, 720), (1280, 0), (2**31, 720)):
            with self.subTest(size), self.assertRaises(ValueError):
                display_config.set_display(forever_binary(), "forever", *size)


class ApplyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve() / "game"
        self.folder.mkdir()
        self.path = self.folder / NAME
        self.backup = self.folder / (NAME + display_config.BACKUP_SUFFIX)
        self.found = display_config.Target(self.path, "text-2006")

    def test_writes_atomically_and_backs_up_the_original_once(self):
        original = sunrise_text()
        self.path.write_bytes(original)
        os.chmod(self.path, 0o640)
        self.assertEqual(display_config.apply(self.found, 1512, 982), "written")
        self.assertEqual(self.backup.read_bytes(), original)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o640)
        self.assertEqual(display_config.apply(self.found, 3024, 1964), "written")
        self.assertEqual(self.backup.read_bytes(), original)
        self.assertEqual(sorted(os.listdir(self.folder)), sorted([NAME, self.backup.name]))

    def test_an_existing_backup_is_never_replaced(self):
        self.backup.write_bytes(b"the player's own backup")
        self.path.write_bytes(sunrise_text())
        self.assertEqual(display_config.apply(self.found, 1512, 982), "written")
        self.assertEqual(self.backup.read_bytes(), b"the player's own backup")

    def test_an_unchanged_file_is_not_written(self):
        self.path.write_bytes(display_config.set_display(sunrise_text(), "text-2006", 1512, 982))
        before = os.stat(self.path)
        self.assertEqual(display_config.apply(self.found, 1512, 982), "unchanged")
        self.assertEqual(os.stat(self.path).st_ino, before.st_ino)
        self.assertFalse(self.backup.exists())

    def test_a_missing_file_is_reported(self):
        self.assertEqual(display_config.apply(self.found, 1512, 982), "missing")
        self.assertEqual(os.listdir(self.folder), [])
        self.folder.rmdir()
        self.assertEqual(display_config.apply(self.found, 1512, 982), "missing")
        self.assertFalse(self.folder.exists())

    def test_a_refused_file_is_left_alone_and_not_backed_up(self):
        data = forever_binary().replace(b"BUUR", b"BUCR", 1)
        self.path.write_bytes(data)
        found = display_config.Target(self.path, "forever")
        with self.assertRaisesRegex(
            ValueError, "cannot be changed: the settings file is compressed"
        ):
            display_config.apply(found, 1512, 982)
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(os.listdir(self.folder), [NAME])

    def test_symlinks_are_refused(self):
        real = self.folder / "real.gbx"
        real.write_bytes(sunrise_text())
        self.path.symlink_to(real)
        with self.assertRaises(ValueError):
            display_config.apply(self.found, 1512, 982)
        self.assertEqual(real.read_bytes(), sunrise_text())
        linked = self.folder.parent / "linked"
        linked.symlink_to(self.folder)
        with self.assertRaises(ValueError):
            display_config.apply(display_config.Target(linked / "real.gbx", "text-2006"), 1512, 982)
        self.assertEqual(real.read_bytes(), sunrise_text())

    def test_errors_never_carry_the_file_contents(self):
        data = sunrise_text().replace(b"b013001", b"b013002", 1)
        self.path.write_bytes(data)
        with self.assertRaises(ValueError) as caught:
            display_config.apply(self.found, 1512, 982)
        for secret in (FAKE_KEY, FAKE_LOGIN, FAKE_PASSWORD):
            self.assertNotIn(secret, str(caught.exception))


class TargetTests(unittest.TestCase):
    def test_every_title_maps_to_its_registry_format(self):
        for title in registry.load_all():
            found = display_config.target(title, "/game", "/saves")
            with self.subTest(title.id):
                if title.game_system_config is not None:
                    self.assertEqual(
                        found,
                        display_config.Target(
                            Path("/game") / title.game_system_config.file, "text-2006"
                        ),
                    )
                elif "system-config" in title.components:
                    self.assertEqual(
                        found,
                        display_config.Target(
                            Path("/saves") / title.user_subdir / "Config" / NAME, "forever"
                        ),
                    )
                else:
                    self.assertIsNone(found)
        self.assertEqual(display_config.target(registry.get("tmnf"), "/g", "/s").format, "forever")
        self.assertEqual(
            display_config.target(registry.get("tm-sunrise-extreme"), "/g", "/s").format,
            "text-2006",
        )
        self.assertIsNone(display_config.target(registry.get("tm-turbo"), "/g", "/s"))

    def test_editable_reads_only_the_header(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / NAME
            found = display_config.Target(path, "forever")
            self.assertTrue(display_config.editable(found))
            path.write_bytes(forever_binary())
            self.assertTrue(display_config.editable(found))
            path.write_bytes(forever_binary().replace(b"BUUR", b"BUCR", 1))
            self.assertFalse(display_config.editable(found))
            self.assertFalse(display_config.editable(display_config.Target(path, "text-2006")))


class CommandLineTests(unittest.TestCase):
    def run_main(self, title: str, *args: str):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, {"TRACKMANIA_MAC_TITLE": title}),
            mock.patch.object(
                display_config, "main_display_size", return_value=(1512, 982)
            ) as size,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            status = display_config.main(["apply", *args])
        return status, out.getvalue(), err.getvalue(), size

    def test_apply_uses_the_registry_and_the_display(self):
        with tempfile.TemporaryDirectory() as base:
            game = Path(base) / "game"
            game.mkdir()
            (game / NAME).write_bytes(sunrise_text())
            status, out, err, size = self.run_main(
                "tm-sunrise-extreme", str(game), str(Path(base) / "saves"), "retina"
            )
            self.assertEqual((status, err), (0, ""))
            size.assert_called_once_with(True)
            self.assertIn("1512 x 982, full screen", out)
            self.assertNotIn(FAKE_KEY, out)
            status, out, _, _ = self.run_main(
                "tm-sunrise-extreme", str(game), str(Path(base) / "saves"), "native"
            )
            self.assertEqual(status, 0)
            self.assertIn("Game resolution: 1512 x 982", out)

    def test_a_refused_file_exits_1_without_its_contents(self):
        with tempfile.TemporaryDirectory() as base:
            game = Path(base) / "game"
            game.mkdir()
            (game / NAME).write_bytes(sunrise_text()[:-20])
            status, out, err, _ = self.run_main("tm-sunrise-extreme", str(game), base, "native")
            self.assertEqual(status, 1)
            self.assertTrue(err.startswith("error: "))
            for secret in (FAKE_KEY, FAKE_LOGIN, FAKE_PASSWORD):
                self.assertNotIn(secret, out + err)

    def test_a_title_without_a_known_file_and_a_missing_file_succeed(self):
        with tempfile.TemporaryDirectory() as base:
            status, out, _, size = self.run_main("tm-turbo", base, base, "native")
            self.assertEqual(status, 0)
            self.assertIn("keeps its own resolution", out)
            size.assert_not_called()
            saves = Path(base) / "saves" / "TmForever" / "Config"
            saves.mkdir(parents=True)
            status, out, _, _ = self.run_main("tmnf", base, str(Path(base) / "saves"), "native")
            self.assertEqual(status, 0)
            self.assertIn("no settings file yet", out)


if __name__ == "__main__":
    unittest.main()
