"""The D9VK config the Frame rate preset writes (session/dxvk_config.py)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from trackmania_mac.session import dxvk_config

ROOT = Path(__file__).resolve().parents[1]
BASE = (ROOT / "config/dxvk.conf").read_text()


def sections(text: str):
    """Option lines by the section they apply to ("" before the first section)."""
    found: dict = {"": []}
    current = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            current = line
            found[current] = []
        elif line and not line.startswith("#"):
            found[current].append(line)
    return found


class RenderTests(unittest.TestCase):
    def test_game_leaves_the_base_file_as_it_is(self):
        self.assertEqual(dxvk_config.render(BASE, "game"), BASE)

    def test_options_are_global_and_the_sections_keep_theirs(self):
        expected = {
            "display": ["d3d9.presentInterval = 1"],
            "60": ["d3d9.presentInterval = 1", "d3d9.maxFrameRate = 60"],
            "unlimited": ["d3d9.presentInterval = 0"],
        }
        base = sections(BASE)
        for frame_rate, options in expected.items():
            with self.subTest(frame_rate):
                rendered = sections(dxvk_config.render(BASE, frame_rate))
                self.assertEqual(rendered[""], base[""] + options)
                self.assertEqual(
                    {k: v for k, v in rendered.items() if k}, {k: v for k, v in base.items() if k}
                )

    def test_connect_and_trackmania_sections(self):
        # Only Connect's browser reports another GPU, and it never skips draws (sign-in check).
        found = sections(BASE)
        self.assertEqual(
            found["[UplayWebCore.exe]"],
            [
                "dxgi.customVendorId = 1002",
                "dxgi.customDeviceId = 73bf",
                'dxgi.customDeviceDesc = "AMD Radeon RX 6800 XT"',
                "dxvk.enableStateCache = False",
                "dxvk.enableAsync = False",
            ],
        )
        self.assertEqual(found["[Trackmania.exe]"], ["dxvk.enableAsync = True"])
        spoofs = [k for k, v in found.items() if any(o.startswith("dxgi.custom") for o in v)]
        self.assertEqual(spoofs, ["[UplayWebCore.exe]"])

    def test_a_file_without_sections_or_final_newline(self):
        self.assertEqual(
            dxvk_config.render("a = 1", "unlimited"),
            "a = 1\n" + dxvk_config.HEADER.format("unlimited") + "\nd3d9.presentInterval = 0\n\n",
        )

    def test_unknown_values_are_refused(self):
        for value in ("", "120", "vsync", "Game"):
            with self.subTest(value), self.assertRaises(ValueError):
                dxvk_config.render(BASE, value)

    def test_write_replaces_the_output_atomically(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "dxvk.conf"
            out.write_text("old")
            self.assertEqual(
                dxvk_config.main(["write", str(ROOT / "config/dxvk.conf"), str(out), "60"]), 0
            )
            self.assertEqual(out.read_text(), dxvk_config.render(BASE, "60"))
            self.assertEqual(os.listdir(folder), ["dxvk.conf"])
            self.assertEqual(
                dxvk_config.main(["write", str(Path(folder) / "missing"), str(out), "60"]), 1
            )
            self.assertEqual(out.read_text(), dxvk_config.render(BASE, "60"))


if __name__ == "__main__":
    unittest.main()
