import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from trackmania_mac import legacy
from trackmania_mac.app import launcher_config
from hang_guard import SUBPROCESS_TIMEOUT


ROOT = Path(__file__).resolve().parents[1]
WRAPPERS = ROOT / "src/shell/lib/apps/wrappers.sh"
COMMON = ROOT / "src/shell/lib/common.sh"
VALUES = (
    "/Users/me/Library/TrackManiaMacOS/runtime/0.5.0",
    "/Applications/TrackMania Nations Forever.app",
    'it\'s a "test" $HOME `x` ; & | < > ( ) { } * ? ! [ ]',
    "trailing\\backslash",
    "café über",
    "/Applications/TMU #1.app",
    "/Applications/a~b.app",
    "",
    "1280x720",
)


def _function(path: Path, name: str) -> str:
    """One shell function's source, cut from PATH."""
    lines = path.read_text().splitlines()
    start = lines.index(f"{name}() {{")
    end = lines.index("}", start)
    return "\n".join(lines[start : end + 1])


def shell(script: str, *arguments: str, locale: str = "C") -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/bash", "-c", script, "_", *arguments],
        capture_output=True,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": locale},
        timeout=SUBPROCESS_TIMEOUT,
    )


class WordValueTests(unittest.TestCase):
    def quoted(self, value: str, locale: str) -> str:
        result = shell('printf "%q" "$1"', value, locale=locale)
        self.assertEqual(result.returncode, 0)
        return result.stdout.decode("utf-8")

    def test_decodes_what_printf_q_writes_in_both_locales(self):
        for locale in ("C", "en_US.UTF-8"):
            for value in VALUES:
                with self.subTest(locale=locale, value=value):
                    self.assertEqual(launcher_config.word_value(self.quoted(value, locale)), value)

    def test_agrees_with_the_shell_decoder(self):
        decoder = _function(WRAPPERS, "shell_word_value")
        words = [self.quoted(value, "C") for value in VALUES] + [
            "plain",
            "$(rm -rf ~)",
            "a;b",
            "$'\\001'",
            "$'unterminated",
            "a\\",
            "'single'",
            "$'\\101\\'\\\\'",
            "",
            "a#b",
            "a~b",
            "~",
            "#a",
        ]
        for word in words:
            with self.subTest(word=word):
                result = shell(decoder + '\nshell_word_value "$1"', word)
                try:
                    ours = launcher_config.word_value(word)
                except ValueError:
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.decode("utf-8"), ours + "\n")


class ReadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "installation.sh"

    def write(self, *settings: str) -> None:
        lines = []
        for name, value in (setting.split("=", 1) for setting in settings):
            word = shell('printf "%q" "$1"', value).stdout.decode()
            lines.append(f'if test -z "${{{name}:-}}"; then export {name}={word}; fi')
        self.path.write_text("\n".join(lines) + "\n")

    def test_reads_settings_without_their_prefix(self):
        self.write(
            "TRACKMANIA_MAC_TITLE=tmnf",
            "TRACKMANIA_MAC_APP=/Applications/TrackMania Nations Forever.app",
            "TRACKMANIA_MAC_WINDOW_SIZE=1280x720",
        )
        settings = launcher_config.read(self.path)
        self.assertEqual(settings["TITLE"], "tmnf")
        self.assertEqual(settings["APP"], "/Applications/TrackMania Nations Forever.app")
        self.assertEqual(settings["WINDOW_SIZE"], "1280x720")

    def update(self, *settings: str, locale: str = "C") -> dict[str, str]:
        """The settings after the shell's update_launcher_config KEY VALUE ... on the file."""
        common = COMMON.read_text()
        start = common.index("readonly TRACKMANIA_MAC_LAUNCH_SETTINGS=(")
        functions = [
            f"LEGACY_ENV_PREFIX={legacy.ENV_PREFIX}",
            common[start : common.index(")", start) + 1],
            _function(COMMON, "launch_option_valid"),
            *(
                line
                for line in WRAPPERS.read_text().splitlines()
                if "LAUNCHER_SETTING_LINE='" in line
            ),
            *(
                _function(WRAPPERS, name)
                for name in (
                    "shell_word_value",
                    "launcher_config_settings",
                    "launcher_config_dialect",
                    "update_launcher_config",
                )
            ),
            'publish_file() { mv "$1" "$2"; }',
            'update_launcher_config "$@"',
        ]
        result = shell("\n".join(functions), str(self.path), *settings, locale=locale)
        self.assertEqual(result.returncode, 0, result.stderr)
        return launcher_config.read(self.path)

    def test_a_change_drops_the_other_options_that_are_not_valid(self):
        # The hub cannot send a renderer, or a resolution the title does not support.
        for prefix in launcher_config.DIALECTS:
            with self.subTest(prefix=prefix):
                self.write(
                    f"{prefix}TITLE=tmnf",
                    f"{prefix}RENDERER=bogus",
                    f"{prefix}RESOLUTION=4k",
                    f"{prefix}X87=off",
                    f"{prefix}AUDIO=loud",
                )
                self.assertEqual(
                    self.update("AUDIO", "on"), {"TITLE": "tmnf", "X87": "off", "AUDIO": "on"}
                )

    def test_an_app_path_the_shell_records_can_be_read_and_updated(self):
        for locale in ("C", "en_US.UTF-8"):
            for name in ("TMU #1", "a~b", "\u65e5"):
                with self.subTest(locale=locale, name=name):
                    app = f"/Applications/{name}.app"
                    self.write("TRACKMANIA_MAC_TITLE=tmu")
                    word = shell('printf "%q" "$1"', app, locale=locale).stdout
                    with self.path.open("ab") as stream:
                        setting = b"TRACKMANIA_MAC_APP"
                        stream.write(b'if test -z "${%s:-}"; then ' % setting)
                        stream.write(b"export %s=%s; fi\n" % (setting, word))
                    self.assertEqual(launcher_config.read(self.path)["APP"], app)
                    self.update("AUDIO", "off", locale=locale)
                    settings = self.update("APP", app, locale=locale)
                    self.assertEqual((settings["APP"], settings["AUDIO"]), (app, "off"))

    def test_an_earlier_releases_names_are_read_in_their_own_dialect(self):
        old = legacy.ENV_PREFIX
        self.write(f"{old}TITLE=tmnf", f"{old}RUNTIME=/x/runtime/0.3.0")
        self.assertEqual(launcher_config.read(self.path)["RUNTIME"], "/x/runtime/0.3.0")

    def test_refuses_anything_else(self):
        cases = (
            'if test -z "${TRACKMANIA_MAC_TITLE:-}"; then export TRACKMANIA_MAC_TITLE=tmnf; fi\n'
            "echo surprise\n",
            'if test -z "${TRACKMANIA_MAC_TITLE:-}"; then export TRACKMANIA_MAC_APP=tmnf; fi\n',
            'if test -z "${TRACKMANIA_MAC_TITLE:-}"; then export TRACKMANIA_MAC_TITLE=$(id); fi\n',
            'if test -z "${TRACKMANIA_MAC_AUDIO:-}"; then export TRACKMANIA_MAC_AUDIO=on; fi\n',
            'if test -z "${TRACKMANIA_MAC_TITLE:-}"; then export TRACKMANIA_MAC_TITLE=tmnf; fi\n'
            + f'if test -z "${{{legacy.ENV_PREFIX}AUDIO:-}}"; then export {legacy.ENV_PREFIX}AUDIO=on; fi\n',
        )
        for text in cases:
            with self.subTest(text=text):
                self.path.write_text(text)
                with self.assertRaises(ValueError):
                    launcher_config.read(self.path)

    def test_refuses_a_symlink(self):
        self.write("TRACKMANIA_MAC_TITLE=tmnf")
        link = self.path.with_name("link.sh")
        os.symlink(self.path, link)
        with self.assertRaises(ValueError):
            launcher_config.read(link)


class LaunchOptionTests(unittest.TestCase):
    def test_validity_matches_the_shell(self):
        check = _function(COMMON, "launch_option_valid")
        cases = {
            "WINDOW_SIZE": ("fullscreen", "1280x720", "65535x1", "65536x1", "0x720", "1280", "12x"),
            "AUDIO": ("on", "off", "On", ""),
            "X87": ("on", "off", "yes"),
            "RENDERER": ("d9vk", "wined3d-vulkan", "wined3d-gl", "metal"),
            "RESOLUTION": ("game", "native", "retina", "4k", "Native", ""),
            "FRAME_RATE": ("game", "display", "60", "unlimited", "120", "vsync", ""),
        }
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    result = shell(
                        check + '\nlaunch_option_valid "$1" "$2"', f"TRACKMANIA_MAC_{key}", value
                    )
                    self.assertEqual(
                        launcher_config.valid_launch_option(key, value), result.returncode == 0
                    )


if __name__ == "__main__":
    unittest.main()
