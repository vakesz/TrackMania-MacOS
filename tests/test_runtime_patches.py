"""Runtime inputs for Ubisoft Connect and Trackmania (2020): the DXVK components and probes."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

from hang_guard import SUBPROCESS_TIMEOUT
from trackmania_mac.build import runtime_builder

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "patches"
SOURCES = json.loads((ROOT / "config/sources.json").read_text())


class DxvkComponentTests(unittest.TestCase):
    def test_dxvk_components_share_the_d9vk_pin_and_not_its_patches(self):
        # Same upstream as d3d9.dll, so the d3d11/dxgi patches never need a rebase of their own.
        d9vk = {path.read_bytes() for path in (PATCHES / "d9vk").glob("*.patch")}
        for name in ("dxvk-x32", "dxvk-x64"):
            with self.subTest(name=name):
                self.assertEqual(SOURCES[name], SOURCES["d9vk"])
                self.assertFalse(d9vk & {p.read_bytes() for p in (PATCHES / name).glob("*.patch")})

    def test_the_32_bit_build_has_only_the_shared_first_patch(self):
        # The 32-bit DLLs are what passed Ubisoft's sign-in; they get 0001 and nothing else.
        x32 = sorted(path.name for path in (PATCHES / "dxvk-x32").glob("*.patch"))
        self.assertEqual(len(x32), 1)
        self.assertTrue(x32[0].startswith("0001-"), x32)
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

    def test_the_shared_font_order_is_on_for_every_title(self):
        # Its header says why the old behaviour is preserved; the switch is for comparing.
        switch = "WINE_FONTS_FROM_DESCRIPTORS"
        (patch,) = (PATCHES / "wine").glob("0020-*.patch")
        header, _, body = patch.read_text().partition("\ndiff --git ")
        self.assertIn("The old behaviour is preserved", header)
        self.assertIn(switch, header)
        self.assertIn(f'"{switch}"', body)
        self.assertNotIn(switch, (ROOT / "src/shell/lib/common.sh").read_text())


class DeferredCompileTests(unittest.TestCase):
    def test_play_sets_the_variable_that_the_moltenvk_patch_reads(self):
        (patch,) = (PATCHES / "moltenvk").glob("0003-*.patch")
        self.assertIn('mvkGetEnvVarNumber("MVK_DEFER_PIPELINE_COMPILES", 0)', patch.read_text())
        play = (ROOT / "src/shell/lib/commands/play.sh").read_text()
        self.assertIn('"MVK_DEFER_PIPELINE_COMPILES=${MVK_DEFER_PIPELINE_COMPILES:-1}"', play)


class MslVersionTests(unittest.TestCase):
    def test_play_sets_the_variable_that_the_moltenvk_patch_reads(self):
        (patch,) = (PATCHES / "moltenvk").glob("0002-*.patch")
        self.assertIn('mvkGetEnvVarNumber("MVK_MAX_MSL_VERSION"', patch.read_text())
        # Without this a damaged or blocked Metal cache leaves the capped version with no shaders.
        self.assertIn("raiseMSLVersion(mtlCompileOptions)", patch.read_text())
        play = (ROOT / "src/shell/lib/commands/play.sh").read_text()
        self.assertIn('"MVK_MAX_MSL_VERSION=${MVK_MAX_MSL_VERSION:-30000}"', play)


MINGW = {arch: shutil.which(f"{arch}-w64-mingw32-gcc") for arch in ("i686", "x86_64")}


@unittest.skipUnless(all(MINGW.values()), "needs mingw-w64 (i686 and x86_64)")
class ProbeCompileTests(unittest.TestCase):
    """The smoke probes build these with -Werror; catch a broken probe before a smoke run."""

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
                timeout=SUBPROCESS_TIMEOUT,
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_probes_compile_cleanly(self):
        for arch, source, extra in (
            ("x86_64", "tests/qpc-counter.c", ()),
            ("i686", "tests/message-wait.c", ()),
            ("x86_64", "tests/message-wait.c", ()),
            ("x86_64", "tests/vulkan-batch-draw.c", ("-ld3d11",)),
            ("i686", "tests/d3d9-shader-draw.c", ("-ld3d9",)),
            ("i686", "tests/d3d9-parallel-compile.c", ("-ld3d9",)),
            ("x86_64", "tests/font-faces.c", ("-lgdi32",)),
            ("i686", "tests/display-devices.c", ("-lopengl32", "-lgdi32")),
            ("x86_64", "tests/display-devices.c", ("-lopengl32", "-lgdi32")),
            ("i686", "tests/dxgi-adapter.c", ("-municode", "-ldxgi", "-ldxguid")),
        ):
            with self.subTest(arch=arch, source=source):
                self.compile(arch, ("-O2", "-Wall", "-Wextra", "-Werror"), source, *extra)

    def test_connect_idle_compiles_with_the_build_flags(self):
        self.compile("x86_64", runtime_builder.CONNECT_IDLE_CFLAGS, "src/c/connect-idle.c")


def _run(command, cwd=None):
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)


def _must_run(command, cwd=None):
    result = _run(command, cwd=cwd)
    if result.returncode:
        raise AssertionError(f"{' '.join(map(str, command))} failed:\n{result.stderr}")
    return result.stdout.strip()


def _fetch_git(spec, dest):
    dest.mkdir(parents=True)
    _must_run(["git", "init", "-q", str(dest)])
    fetched = None
    for attempt in (1, 2, 3):
        fetched = _run(["git", "fetch", "--depth=1", spec["git"], spec["revision"]], cwd=dest)
        if not fetched.returncode:
            break
        if attempt < 3:
            time.sleep(5)
    if fetched.returncode:
        raise AssertionError(
            f"fetching {spec['git']} at {spec['revision']} failed:\n{fetched.stderr}"
        )
    _must_run(["git", "checkout", "-q", "--detach", "FETCH_HEAD"], cwd=dest)
    if _must_run(["git", "rev-parse", "HEAD"], cwd=dest) != spec["revision"]:
        raise AssertionError(f"wrong source revision fetched for {spec['git']}")
    if spec.get("submodules"):
        _must_run(["git", "submodule", "update", "--init", "--recursive", "--depth=1"], cwd=dest)


def _reset(work, revision, submodules):
    _must_run(["git", "reset", "--hard", "-q", revision], cwd=work)
    _must_run(["git", "clean", "-fdq"], cwd=work)
    if submodules:
        _must_run(["git", "submodule", "update", "--init", "--recursive", "--depth=1"], cwd=work)


def _apply_component(name, work, revision_label):
    # Pristine tree, plain --check then apply, mirroring runtime_builder.apply_patches
    # without its already-applied skip: a dirty tree must not false-pass here.
    for patch in sorted((PATCHES / name).glob("*.patch")):
        for command in (["git", "apply", "--check"], ["git", "apply"]):
            result = _run([*command, str(patch)], cwd=work)
            if result.returncode:
                raise AssertionError(
                    f"{name}: {patch.name} does not apply to {revision_label}:\n{result.stderr}"
                )


def _fetch_archive(name, spec, folder):
    archive = folder / f"{name}.tar.gz"
    _must_run(
        [
            "curl",
            "-q",
            "--fail",
            "--location",
            "--retry",
            "3",
            "--output",
            str(archive),
            spec["url"],
        ]
    )
    digest = hashlib.sha256()
    with archive.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    if digest.hexdigest() != spec["sha256"]:
        raise AssertionError(f"SHA-256 verification failed for {name}")
    dest = folder / name
    dest.mkdir()
    with tarfile.open(archive) as tar:
        tar.extractall(dest, filter="data")
    children = list(dest.iterdir())
    if len(children) != 1 or not children[0].is_dir():
        raise AssertionError(f"Unexpected source archive layout: {name}")
    work = folder / f"{name}-work"
    children[0].rename(work)
    return work


@unittest.skipUnless(
    os.environ.get("RUNTIME_PATCHES_REQUIRED") == "1",
    "fetches pinned sources: set RUNTIME_PATCHES_REQUIRED=1 (the CI patch-apply job does)",
)
class PatchApplyTests(unittest.TestCase):
    """Every patch applies, in sorted order, to its pinned source in config/sources.json."""

    def test_every_patch_applies_to_its_pinned_source(self):
        if shutil.which("git") is None or shutil.which("curl") is None:
            self.fail("git and curl are required when RUNTIME_PATCHES_REQUIRED=1")
        patched = [name for name in sorted(SOURCES) if (PATCHES / name).is_dir()]
        self.assertEqual(
            set(patched), {"wine", "d9vk", "dxvk-x32", "dxvk-x64", "moltenvk", "x87sidecar"}
        )
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            git_groups = {}
            for name in patched:
                if name == "x87sidecar":
                    continue  # test_x87_patch.py already applies these in CI.
                spec = SOURCES[name]
                if "git" in spec:
                    git_groups.setdefault((spec["git"], spec["revision"]), []).append(name)
                else:
                    with self.subTest(component=name):
                        work = _fetch_archive(name, spec, root)
                        _apply_component(name, work, spec["sha256"][:12])
            for (_url, revision), names in git_groups.items():
                with self.subTest(components=",".join(names)):
                    spec = SOURCES[names[0]]
                    work = root / names[0]
                    _fetch_git(spec, work)
                    for index, name in enumerate(names):
                        with self.subTest(component=name):
                            if index:
                                _reset(work, revision, bool(spec.get("submodules")))
                            _apply_component(name, work, revision)


if __name__ == "__main__":
    unittest.main()
