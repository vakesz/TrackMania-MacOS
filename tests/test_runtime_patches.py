"""Runtime inputs for Ubisoft Connect and Trackmania (2020): the DXVK components and probes."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from trackmania_mac.build import runtime_builder

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "patches"
SOURCES = json.loads((ROOT / "config/sources.json").read_text())


class DxvkComponentTests(unittest.TestCase):
    def test_dxvk_components_share_the_d9vk_pin(self):
        # Same upstream as d3d9.dll, so the d3d11/dxgi patches never need a rebase of their own.
        for name in ("dxvk-x32", "dxvk-x64"):
            with self.subTest(name=name):
                self.assertEqual(SOURCES[name], SOURCES["d9vk"])

    def test_the_builder_builds_exactly_these_components(self):
        self.assertEqual(
            {component for _, component, _ in runtime_builder.DXVK_BUILDS}, {"dxvk-x32", "dxvk-x64"}
        )

    def test_the_32_bit_build_has_only_the_shared_first_patch(self):
        # The 32-bit DLLs are what passed Ubisoft's sign-in; they get 0001 and nothing else.
        x32 = sorted(path.name for path in (PATCHES / "dxvk-x32").glob("*.patch"))
        self.assertEqual(x32, ["0001-dxgi-copy-the-whole-adapter-description.patch"])
        self.assertEqual(
            (PATCHES / "dxvk-x32" / x32[0]).read_bytes(),
            (PATCHES / "dxvk-x64" / x32[0]).read_bytes(),
        )

    def test_the_stand_in_shader_source_sits_beside_its_patch(self):
        self.assertTrue((PATCHES / "dxvk-x64/standin-shaders.c").is_file())
        self.assertIn(
            "patches/dxvk-x64/standin-shaders.c",
            next((PATCHES / "dxvk-x64").glob("0003-*.patch")).read_text(),
        )

    def test_d3d9_patches_stay_out_of_the_dxvk_components(self):
        d9vk = {path.read_bytes() for path in (PATCHES / "d9vk").glob("*.patch")}
        for name in ("dxvk-x32", "dxvk-x64"):
            with self.subTest(name=name):
                self.assertFalse(d9vk & {p.read_bytes() for p in (PATCHES / name).glob("*.patch")})


class OffSwitchTests(unittest.TestCase):
    def test_each_wine_fast_path_names_its_off_switch(self):
        # lib/common.sh sets these for titles without the wine-fast-paths component.
        for number, switch in (
            ("0013", "WINE_WOW64_FAR_JMP"),
            ("0016", "WINEVULKAN_NO_BATCH"),
            ("0017", "WINE_QPC_NO_TSC"),
            ("0018", "WINE_MSGWAIT_ASK_SERVER"),
        ):
            with self.subTest(switch=switch):
                (patch,) = (PATCHES / "wine").glob(f"{number}-*.patch")
                header, _, body = patch.read_text().partition("\ndiff --git ")
                self.assertIn(switch, header)
                self.assertIn(f'"{switch}"', body)


MINGW = {arch: shutil.which(f"{arch}-w64-mingw32-gcc") for arch in ("i686", "x86_64")}


@unittest.skipUnless(all(MINGW.values()), "needs mingw-w64 (i686 and x86_64)")
class ProbeCompileTests(unittest.TestCase):
    """smoke-connect.sh builds these with -Werror; catch a broken probe before a smoke run."""

    def compile(self, arch: str, flags: tuple[str, ...], source: str, *extra: str) -> None:
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                [
                    str(MINGW[arch]),
                    *flags,
                    str(ROOT / source),
                    "-o",
                    str(Path(folder) / "probe.exe"),
                    *extra,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_probes_compile_cleanly(self):
        for arch, source, extra in (
            ("x86_64", "tests/qpc-counter.c", ()),
            ("i686", "tests/message-wait.c", ()),
            ("x86_64", "tests/message-wait.c", ()),
            ("x86_64", "tests/vulkan-batch-draw.c", ("-ld3d11",)),
            ("i686", "tests/dxgi-adapter.c", ("-municode", "-ldxgi", "-ldxguid")),
        ):
            with self.subTest(arch=arch, source=source):
                self.compile(arch, ("-O2", "-Wall", "-Wextra", "-Werror"), source, *extra)

    def test_connect_idle_compiles_with_the_build_flags(self):
        self.compile("x86_64", runtime_builder.CONNECT_IDLE_CFLAGS, "src/c/connect-idle.c")


if __name__ == "__main__":
    unittest.main()
