"""trackmania_mac.install.modloader: the description.yaml files TMLoader reads."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trackmania_mac.hub import registry
from trackmania_mac.install import modloader


EXPECTED = {
    "database/TmForever/products/Competition Patch/description.yaml": (
        "name: Competition Patch\n"
        "author: donadigo\n"
        "type: modification\n"
        "homepage: 'https://donadigo.com/tmcp'\n"
        "description: Competition Patch for Trackmania Nations and United Forever.\n"
        "icon_link: 'https://donadigo.com/assets/images/icons/cpicon.png'\n"
    ),
    "database/TmForever/products/Competition Patch/2.0.1/description.yaml": (
        "executable: TMCompPatch.dll\n"
        "priority: -2147483648\n"
        "dependencies:\n"
        "- id: CoreMod\n"
        "  version: ^1.0.10\n"
        "changelog: |-\n"
        "  - Fixed issues with Tab and Enter not working\n"
        "  - Fixed some lag\n"
        "  - Fixed multiple instances crashing\n"
    ),
    "database/TmForever/products/CoreMod/description.yaml": (
        "name: CoreMod\n"
        "author: Tomashu\n"
        "type: modification\n"
        "homepage: 'https://tomashu.dev/'\n"
        "description: CoreMod is required by other mods to work properly. "
        "It also fixes some known issues with the original game.\n"
    ),
    "database/TmForever/products/CoreMod/1.0.12/description.yaml": (
        "executable: CoreMod.dll\n"
        "priority: 2000000000\n"
        "dependencies:\n"
        "- id: TmForever\n"
        "changelog: |-\n"
        "  - Prevent accidental clicks on window focus\n"
        "  - Fix some 3D skins not loading\n"
    ),
    "database/TmForever/products/TmForever/description.yaml": (
        "name: TrackMania Modded Forever\n"
        "author: 'Nadeo, modded by Tomashu'\n"
        "type: program\n"
        "external: true\n"
        "homepage: 'https://www.trackmaniaforever.com/'\n"
        "description: TrackMania Forever with modding support for both Nations and United\n"
        "icon_link: 'https://tomashu.pages.dev/modloader/TmForever/TmForever/icon.png'\n"
    ),
    "database/TmForever/products/TmForever/2.12.0-compat/description.yaml": (
        "executable: TmForever.exe\n"
        "dependencies:\n"
        "- id: CoreMod\n"
        "changelog: |-\n"
        "  - Added modding support\n"
        "  - Increased RAM limit to 4GB\n"
        "  - Changed icon\n"
    ),
}


class ModLoaderTests(unittest.TestCase):
    def test_description_files_match_tmloader_index_entries(self):
        self.assertEqual(dict(modloader.description_files(registry.pins())), EXPECTED)

    def test_describe_writes_lf_files_under_the_given_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(modloader.main(["describe", str(root)]), 0)
            for relpath, text in EXPECTED.items():
                data = (root / relpath).read_bytes()
                self.assertNotIn(b"\r", data)
                self.assertEqual(data.decode(), text)

    def test_describe_needs_an_existing_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(modloader.main(["describe", str(Path(directory) / "missing")]), 1)
        self.assertEqual(modloader.main(["describe"]), 2)

    def test_cache_names_and_product_dirs(self):
        pins = registry.pins()
        self.assertEqual(
            [modloader.archive_name(product, pins) for product in modloader.PRODUCTS],
            [
                "ModLoader-CompetitionPatch-{}.zip".format(pins["tmcomp_version"]),
                "ModLoader-CoreMod-{}.zip".format(pins["coremod_version"]),
                "ModLoader-TmForever-{}.zip".format(pins["tmforever_version"]),
            ],
        )
        self.assertEqual(
            modloader.product_dir(modloader.PRODUCTS[0], pins),
            "database/TmForever/products/Competition Patch/{}".format(pins["tmcomp_version"]),
        )

    def test_a_pinned_version_without_a_release_entry_is_refused(self):
        pins = dict(registry.pins(), coremod_version="9.9.9")
        with self.assertRaisesRegex(KeyError, "CoreMod 9.9.9"):
            modloader.description_files(pins)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pins.json"
            path.write_text(json.dumps(pins))
            with mock.patch.object(registry, "pins_path", return_value=path):
                with self.assertRaisesRegex(registry.RegistryError, "no release entry"):
                    registry.pins()

    def test_quoting(self):
        self.assertEqual(modloader._scalar("plain text.", ""), "plain text.")
        self.assertEqual(modloader._scalar("^1.0.10", ""), "^1.0.10")
        self.assertEqual(modloader._scalar("a: b", ""), "'a: b'")
        self.assertEqual(modloader._scalar("it's", ""), "'it''s'")
        self.assertEqual(modloader._scalar("- one", ""), "'- one'")
        self.assertEqual(modloader._scalar("true", ""), "'true'")
        self.assertEqual(modloader._scalar("1.5", ""), "'1.5'")
        self.assertEqual(modloader._scalar(True, ""), "true")


if __name__ == "__main__":
    unittest.main()
