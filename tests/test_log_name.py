"""Log names: hub.paths.log_name and title_log_name in common.sh agree."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from trackmania_mac.guard import uninstall
from trackmania_mac.hub import paths as hub_paths
from trackmania_mac.hub import registry
from hang_guard import SUBPROCESS_TIMEOUT

ROOT = Path(__file__).resolve().parents[1]


def shell_log_name(title_id, action, home):
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TRACKMANIA_MAC_", "TMNF_"))
    }
    environment["HOME"] = home
    return subprocess.run(
        [
            "bash",
            "-euc",
            '. src/shell/lib/common.sh && title_log_name "$1" "$2"',
            "log-name",
            title_id,
            action,
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT,
    )


class LogNameTests(unittest.TestCase):
    def test_tmnf_keeps_the_plain_names(self):
        self.assertEqual(hub_paths.log_name("tmnf", "play"), "play.log")
        self.assertEqual(hub_paths.log_name("tmnf", "configure"), "configure.log")

    def test_other_titles_prefix_their_id(self):
        self.assertEqual(hub_paths.log_name("tmu", "play"), "tmu-play.log")
        self.assertEqual(hub_paths.log_name("tmu", "configure"), "tmu-configure.log")

    def test_uninstall_removes_each_log_and_its_backups(self):
        self.assertEqual(
            uninstall.log_names("tmu"),
            {
                name + suffix
                for name in ("tmu-play.log", "tmu-configure.log", "tmu-connect.log")
                for suffix in ("", ".1", ".2", ".3")
            },
        )

    def test_the_shell_uses_the_same_names(self):
        with tempfile.TemporaryDirectory(prefix="trackmania-mac-log-name-") as home:
            for title in registry.load_all():
                for action in (*hub_paths.LOG_ACTIONS, hub_paths.CONNECT_LOG_ACTION):
                    with self.subTest(title=title.id, action=action):
                        result = shell_log_name(title.id, action, home)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(
                            result.stdout.strip(), hub_paths.log_name(title.id, action)
                        )


if __name__ == "__main__":
    unittest.main()
