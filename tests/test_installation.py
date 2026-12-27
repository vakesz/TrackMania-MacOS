import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from trackmania_mac.guard.managed_paths import (
    check_layout,
    check_prefix,
    check_uninstall,
    record_profile_baseline,
    safe_path,
    setup_documents,
)
from trackmania_mac.install import modloader
from trackmania_mac.install import version as project_version
from trackmania_mac.install.hashing import sha256_file
from trackmania_mac.install.runtime_manifest import EXECUTABLES, REQUIRED_FILES, verify_runtime
from hang_guard import SUBPROCESS_TIMEOUT


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_D3DX9 = ("d3dx9_30", "d3dx9_31", "d3dx9_43")


def set_title_pins(project, title_id, **pins):
    """Point a copied project's registry entry at fixture payloads."""
    path = Path(project) / "config/titles" / f"{title_id}.json"
    data = json.loads(path.read_text())
    data.update(pins)
    path.write_text(json.dumps(data))


class InstallationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-installation-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.prefix = self.home / "game/prefix"
        self.runtime = self.home / "runtime"
        self.log = self.home / "wine.log"
        tools = self.home / "tools"
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        self.env = dict(
            PATH=str(tools) + os.pathsep + os.environ["PATH"],
            HOME=str(self.home),
            TMPDIR=str(self.home),
            TRACKMANIA_MAC_ROOT=str(self.home / "game"),
            TRACKMANIA_MAC_PREFIX=str(self.prefix),
            TRACKMANIA_MAC_RUNTIME=str(self.runtime),
            TRACKMANIA_MAC_SUPPORT=str(self.home / "support"),
            TRACKMANIA_MAC_APPS_DIR=str(self.home / "apps"),
            TRACKMANIA_MAC_CACHE=str(self.home / "cache"),
            TRACKMANIA_MAC_X87="off",
            TEST_LOG=str(self.log),
        )
        for name in REQUIRED_FILES + EXECUTABLES + ("licenses/COPYING",):
            path = self.runtime / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/bash\nexit 0\n" if name in EXECUTABLES else "fake " + name)
            if name in EXECUTABLES:
                path.chmod(0o755)
        wine = self.runtime / "bin/wine"
        wine.write_text("""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
with open(os.environ['TEST_LOG'], 'a') as log:
    log.write(json.dumps(dict(binary=Path(sys.argv[0]).name, args=args,
                              prefix=os.environ.get('WINEPREFIX'))) + '\\n')
if args == ['--version']:
    print('wine-test')
elif args and args[0].endswith('cmd.exe'):
    print('Microsoft Windows fixture')
elif args and Path(args[0]).name == 'trackmania-mac-session.exe':
    options = args[1:args.index('--')]
    result = Path(options[options.index('--result') + 1])
    temporary = result.with_suffix('.tmp')
    temporary.write_text(json.dumps(dict(state='exited', exit_code=0, cleanup=True)))
    temporary.chmod(0o600)
    temporary.replace(result)
""")
        shutil.copy2(wine, self.runtime / "bin/wineserver")
        version = project_version.read(ROOT)
        (self.runtime / ".trackmania-mac-runtime").write_text(version + "\n")
        (self.runtime / "SHA256SUMS").write_text(
            "".join(
                f"{sha256_file(path)}  {path.relative_to(self.runtime)}\n"
                for path in sorted(self.runtime.rglob("*"))
                if path.is_file()
            )
        )
        verify_runtime(self.runtime, version)
        patcher = mock.patch.dict(os.environ, HOME=str(self.home))
        patcher.start()
        self.addCleanup(patcher.stop)

    def shell(self, command, cwd=ROOT, timeout=SUBPROCESS_TIMEOUT, **overrides):
        self.log.unlink(missing_ok=True)
        return subprocess.run(
            ["/bin/bash", "-euc", command],
            cwd=cwd,
            env=dict(self.env, **overrides),
            text=True,
            capture_output=True,
            timeout=timeout,
        )

    def modded_fixture(self):
        pins_key_by_constant = {
            "TMLOADER_EXE_SHA256": "tmloader_exe_sha256",
            "TMCOMP_DLL_SHA256": "tmcomp_dll_sha256",
            "TMFOREVER_EXE_SHA256": "tmforever_exe_sha256",
            "COREMOD_DLL_SHA256": "coremod_dll_sha256",
        }
        project = self.home / "fixture project"
        project.mkdir()
        for name in ("src", "config"):
            shutil.copytree(ROOT / name, project / name)
        shutil.copy2(ROOT / "pyproject.toml", project / "pyproject.toml")
        result = self.shell(
            '. ./src/shell/lib/common.sh; printf "%s\\n" "$GAME_EXE" "$TMLOADER_EXE" '
            '"$TMCOMP_DLL" "$TMLOADER_GAME_EXE" "$TMLOADER_COREMOD_DLL"',
            cwd=project,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        game, loader, patch, target, coremod = map(Path, result.stdout.splitlines())
        pins_file = project / "config/pins.json"
        pins = json.loads(pins_file.read_text())
        # Only this copy accepts fake payloads. Pin the base game too so update
        # repairs the profile without downloading the official installer.
        for constant, path in (
            ("TRACKMANIA_MAC_TITLE_GAME_EXE_SHA256", game),
            ("TMLOADER_EXE_SHA256", loader),
            ("TMCOMP_DLL_SHA256", patch),
            ("TMFOREVER_EXE_SHA256", target),
            ("COREMOD_DLL_SHA256", coremod),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fake pinned " + constant)
            if constant in pins_key_by_constant:
                pins[pins_key_by_constant[constant]] = sha256_file(path)
        set_title_pins(project, "tmnf", game_exe_sha256=sha256_file(game))
        pins_file.write_text(json.dumps(pins))
        (game.parent / "TmForeverLauncher.exe").touch()
        (self.prefix / ".trackmania-mac-prefix").write_text("tmnf:1\n")
        (self.prefix / "system.reg").touch()
        for directory in ("syswow64", "system32"):
            (self.prefix / "drive_c/windows" / directory).mkdir(parents=True)
        shutil.copy2(
            self.runtime / "lib/d9vk/d3d9.dll", self.prefix / "drive_c/windows/syswow64/d3d9.dll"
        )
        result = self.shell(
            ". ./src/shell/cli/install.sh; configure_competition_patch; "
            'printf "%s\\n" "$DIRECTX_SHA256" >"$DIRECTX_MARKER"',
            cwd=project,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.log.exists())
        return project, game, loader, patch, target, coremod

    def owned_prefix(self):
        self.prefix.mkdir(parents=True)
        (self.prefix / ".trackmania-mac-prefix").write_text("tmnf:1\n")

    def guard(self, command, paths, **overrides):
        return self.shell(
            f". ./src/shell/lib/common.sh; PYTHONPATH=src/python python3 -m trackmania_mac.guard.managed_paths {command} {paths}",
            **overrides,
        )

    def test_prefix_layout_matches_the_two_separate_checks(self):
        everything = '"$TRACKMANIA_MAC_PREFIX" "$TRACKMANIA_MAC_RUNTIME" "$TRACKMANIA_MAC_LAUNCHER" "$TRACKMANIA_MAC_USERDATA"'
        inside = {"TRACKMANIA_MAC_USERDATA": str(self.prefix / "UserData")}
        for name, create, overrides in (
            ("missing prefix", False, {}),
            # Both checks would fail: the prefix message alone wins, status 1.
            ("missing prefix and overlapping layout", False, inside),
            ("overlapping layout", True, inside),
            ("valid", True, {}),
        ):
            with self.subTest(name):
                if create and not self.prefix.exists():
                    self.owned_prefix()
                combined = self.guard("prefix-layout", everything, **overrides)
                prefix = self.guard("prefix", '"$TRACKMANIA_MAC_PREFIX"', **overrides)
                layout = self.guard("layout", everything, **overrides)
                if prefix.returncode != 0:
                    expected = (prefix.returncode, prefix.stderr)
                elif layout.returncode != 0:
                    expected = (3, layout.stderr)
                else:
                    expected = (0, "")
                self.assertEqual((combined.returncode, combined.stderr), expected)
                self.assertEqual(combined.returncode == 0, name == "valid")

    def test_require_owned_managed_layout_keeps_each_message(self):
        run = ". ./src/shell/lib/common.sh; require_owned_managed_layout; echo ok"
        result = self.shell(run)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Wine prefix is missing", result.stderr)
        self.assertIn("error: A managed Wine prefix is required.", result.stderr)
        self.assertNotIn("Unsafe installation layout", result.stderr)
        self.owned_prefix()
        result = self.shell(run)
        self.assertEqual((result.returncode, result.stdout), (0, "ok\n"), result.stderr)
        result = self.shell(run, TRACKMANIA_MAC_USERDATA=str(self.prefix / "UserData"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Managed paths overlap", result.stderr)
        self.assertIn("error: Unsafe installation layout.", result.stderr)
        self.assertNotIn("managed Wine prefix is required", result.stderr)
        self.assertNotIn("ok", result.stdout)

    def test_unowned_prefix_is_refused_before_a_lock_file_is_created(self):
        self.prefix.mkdir(parents=True)
        (self.prefix / "stranger").write_text("not ours")
        result = self.shell("./src/shell/cli/trackmania-mac play")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("error: A managed Wine prefix is required.", result.stderr)
        self.assertEqual([path.name for path in self.prefix.iterdir()], ["stranger"])
        self.assertEqual([path.name for path in self.prefix.parent.iterdir()], ["prefix"])
        self.assertFalse(self.log.exists())

    def test_play_python_starts(self):
        project, *_ = self.modded_fixture()
        shim = self.home / "pyshim"
        starts = self.home / "starts.log"
        shim.write_text(
            f'#!/bin/bash\nprintf "%s\\n" "$*" >>{starts}\nexec {sys.executable} "$@"\n'
        )
        shim.chmod(0o755)
        result = self.shell(
            "./src/shell/cli/trackmania-mac play", cwd=project, TRACKMANIA_MAC_PYTHON=str(shim)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        # The interpreter's own version check (-c) is not a module start.
        lines = [line for line in starts.read_text().splitlines() if line.startswith("-m ")]
        modules = [line.split()[1] for line in lines]
        # The entry point and the process it re-enters under the lock each check
        # the prefix and layout once; the four pinned files share one hashing start.
        self.assertEqual(modules.count("trackmania_mac.install.hashing"), 1)
        commands = [line.split()[2] for line in lines if "managed_paths" in line]
        self.assertLessEqual(len(commands), 4)
        self.assertLessEqual(set(commands), {"prefix", "prefix-layout"})
        # A generous cap: it only catches a start per file or per check.
        self.assertLessEqual(len(modules), 20)

    def test_protected_and_ambiguous_paths(self):
        for value in (
            "/",
            str(self.home),
            str(self.home) + "///",
            "/private/tmp/",
            "relative",
            str(self.home / "a/../b"),
            str(self.home) + "/./b",
            str(self.home) + "/bad\nname",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                safe_path(value)
        self.assertEqual(safe_path(str(self.prefix) + "//"), self.prefix)

    def test_trailing_slash_cannot_hide_a_final_symlink(self):
        alias = self.home / "alias"
        alias.symlink_to(self.home, target_is_directory=True)
        with self.assertRaises(ValueError):
            safe_path(str(alias) + "/")

    def test_symlinks_and_physical_overlap(self):
        alias = self.home / "alias"
        alias.symlink_to(self.home, target_is_directory=True)
        with self.assertRaises(ValueError):
            safe_path(str(alias))
        with self.assertRaises(ValueError):
            check_layout([str(self.prefix), str(alias / "game/prefix/saves")])
        check_layout([str(self.prefix), str(self.runtime), str(self.home / "game/saves")])

    def test_home_ancestors_are_protected_even_inside_temporary_root(self):
        nested_home = self.home / "nested-home"
        nested_home.mkdir()
        with mock.patch.dict(os.environ, HOME=str(nested_home)):
            with self.assertRaises(ValueError):
                safe_path(str(self.home))

    def test_installer_can_be_sourced_after_common(self):
        result = self.shell(
            ". src/shell/lib/common.sh; . ./src/shell/cli/install.sh; declare -F initialize_prefix"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.prefix.exists())
        self.assertFalse(self.log.exists())

    def test_installed_game_app_runs_without_checkout(self):
        project, _, _, _, _, _ = self.modded_fixture()
        # The wrapper fails closed without the launcher's own Python, so the
        # installed payload needs one (the packaged hub bundles a real tree).
        bundled = project / "python/bin/python3"
        bundled.parent.mkdir(parents=True)
        bundled.symlink_to(sys.executable)
        result = self.shell("./src/shell/cli/trackmania-mac app", cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = self.home / "apps/TrackMania Nations Forever.app/Contents/MacOS/TrackManiaMac"
        # Keep the generated launcher intact apart from the OS alert adapter.
        # A regression must fail the test, not open a modal dialog on this Mac.
        alert = self.home / "alert"
        alert.write_text("#!/bin/bash\nexit 0\n")
        alert.chmod(0o755)
        entry.write_text(entry.read_text().replace("/usr/bin/osascript", str(alert)))
        project.rename(self.home / "checkout moved away")
        env = {
            "PATH": self.env["PATH"],
            "HOME": str(self.home),
            "TEST_LOG": str(self.log),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        result = subprocess.run(
            ["/bin/bash", str(entry)],
            env=env,
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.home / "Library/TrackManiaMacOS/logs/play.log"
        self.assertIn("target status 0x00000000", log.read_text())
        self.assertIn("exit status=0", log.read_text())
        self.assertFalse(project.exists())

    def test_existing_unmanaged_directory_is_never_claimed(self):
        self.prefix.mkdir(parents=True)
        personal = self.prefix / "personal.txt"
        personal.write_text("keep")
        result = self.shell(". ./src/shell/cli/install.sh; initialize_prefix")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(personal.read_text(), "keep")
        self.assertFalse((self.prefix / ".trackmania-mac-prefix").exists())
        self.assertFalse(self.log.exists())

    def test_marker_requires_known_identity_or_legacy_layout(self):
        self.prefix.mkdir(parents=True)
        marker = self.prefix / ".trackmania-mac-prefix"
        marker.write_text("")
        with self.assertRaises(ValueError):
            check_prefix(str(self.prefix))
        (self.prefix / "system.reg").touch()
        check_prefix(str(self.prefix))
        marker.write_text("another-game:1\n")
        with self.assertRaises(ValueError):
            check_prefix(str(self.prefix))
        marker.write_text("tmnf:1\n")
        check_prefix(str(self.prefix))
        marker.unlink()
        marker.symlink_to(self.prefix / "system.reg")
        with self.assertRaises(ValueError):
            check_prefix(str(self.prefix))

    def test_new_prefix_must_be_absent_or_empty(self):
        check_prefix(str(self.prefix), creating=True)
        self.prefix.mkdir(parents=True)
        check_prefix(str(self.prefix), creating=True)
        (self.prefix / ".hidden").touch()
        with self.assertRaises(ValueError):
            check_prefix(str(self.prefix), creating=True)

    def test_doctor_does_not_initialize_missing_prefix(self):
        result = self.shell("./src/shell/cli/trackmania-mac doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WoW64 probe skipped", result.stderr)
        self.assertFalse(self.prefix.exists())
        self.assertEqual(json.loads(self.log.read_text())["args"], ["--version"])

    def test_doctor_rejects_missing_session_helper_without_running_wine(self):
        (self.runtime / "libexec/trackmania-mac-session.exe").unlink()
        result = self.shell("./src/shell/cli/trackmania-mac doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Wine runtime is missing, incomplete", result.stderr)
        self.assertFalse(self.log.exists())

    def test_doctor_validates_effective_translator(self):
        good = self.runtime / "bin/sidecar"
        good.write_text("#!/bin/bash\nexit 0\n")
        good.chmod(0o755)
        result = self.shell(
            "./src/shell/cli/trackmania-mac doctor",
            TRACKMANIA_MAC_X87="on",
            TRACKMANIA_MAC_SIDECAR=str(good),
            ROSETTA_X87_PATH=str(self.home / "missing"),
        )
        self.assertIn("x87sidecar is missing", result.stderr)
        self.assertNotIn("x87sidecar: compatible", result.stdout)

    def test_doctor_reports_unsupported_rosetta_without_failing_it(self):
        unsupported = self.runtime / "bin/sidecar"
        unsupported.write_text("#!/bin/bash\nexit 1\n")
        unsupported.chmod(0o755)
        results = {}
        for name, sidecar in (("unsupported", unsupported), ("missing", self.home / "missing")):
            results[name] = self.shell(
                "./src/shell/cli/trackmania-mac doctor",
                TRACKMANIA_MAC_X87="on",
                TRACKMANIA_MAC_SIDECAR=str(sidecar),
            )
        self.assertIn("x87 acceleration needs macOS 15.4 or later", results["unsupported"].stderr)
        self.assertNotIn("x87sidecar is missing", results["unsupported"].stderr)
        # The missing sidecar adds one failure the unsupported one does not.
        counts = [
            int(re.search(r"(\d+) check\(s\) failed", results[name].stderr).group(1))
            for name in ("unsupported", "missing")
        ]
        self.assertEqual(counts[1], counts[0] + 1)

    def test_invalid_launch_options_fail_before_wine(self):
        cases = [
            ("TRACKMANIA_MAC_WINDOW_SIZE", value)
            for value in (
                "0x720",
                "1280x0",
                "1280x720junk",
                " 1280x720",
                "-1x720",
                "1280xx720",
                "65536x720",
                "720x65536",
                "999999999999999999999x720",
            )
        ]
        cases += [
            ("TRACKMANIA_MAC_AUDIO", "invalid"),
            ("TRACKMANIA_MAC_X87", "invalid"),
            ("TRACKMANIA_MAC_RENDERER", "invalid"),
            ("TRACKMANIA_MAC_OPENAL", "invalid"),
            ("TRACKMANIA_MAC_DIAG", "invalid"),
        ]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                result = self.shell("./src/shell/cli/trackmania-mac configure", **{key: value})
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.log.exists())

    def openal_fixture(self, archive_dll=b"fake OpenAL Soft library"):
        """A project copy pinned to fake Creative and OpenAL Soft payloads, archive cached."""
        project = self.home / "openal project"
        project.mkdir()
        for name in ("src", "config"):
            shutil.copytree(ROOT / name, project / name)
        shutil.copy2(ROOT / "pyproject.toml", project / "pyproject.toml")
        result = self.shell(
            '. ./src/shell/lib/common.sh; printf "%s\\n" "$GAME_OPENAL" "$OPENAL_SOFT_ARCHIVE" '
            '"$OPENAL_SOFT_VERSION"',
            cwd=project,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        game_openal, archive, version = result.stdout.splitlines()
        game_openal, archive = Path(game_openal), Path(archive)
        game_openal.parent.mkdir(parents=True)
        game_openal.write_bytes(b"fake Creative OpenAL router")
        archive.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr(f"openal-soft-{version}-bin/bin/Win32/soft_oal.dll", archive_dll)
            zf.writestr(f"openal-soft-{version}-bin/COPYING", "fake LGPL text")
            zf.writestr(
                f"openal-soft-{version}-bin/alsoft-config/alsoft-config.exe", "not installed"
            )
        # Only this copy accepts the fake payloads.
        dll = self.home / "payload-soft_oal.dll"
        dll.write_bytes(b"fake OpenAL Soft library")
        pins_file = project / "config/pins.json"
        pins = json.loads(pins_file.read_text())
        pins.update(
            openal_soft_sha256=sha256_file(archive), openal_soft_dll_sha256=sha256_file(dll)
        )
        pins_file.write_text(json.dumps(pins))
        set_title_pins(project, "tmnf", creative_openal_sha256=sha256_file(game_openal))
        return project, game_openal

    def test_openal_soft_replaces_and_restores_creative(self):
        project, game_openal = self.openal_fixture()
        result = self.shell(
            ". ./src/shell/cli/install.sh; install_openal; game_openal", cwd=project
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "soft")
        self.assertEqual(game_openal.read_bytes(), b"fake OpenAL Soft library")
        self.assertEqual(
            (game_openal.parent / "OpenAL32.creative.dll").read_bytes(),
            b"fake Creative OpenAL router",
        )
        self.assertEqual(
            (game_openal.parent / "OpenAL32.COPYING.txt").read_text(), "fake LGPL text"
        )
        self.assertFalse((game_openal.parent / "alsoft-config.exe").exists())

        result = self.shell(". ./src/shell/cli/install.sh; install_openal", cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already installed", result.stdout)

        result = self.shell(
            ". ./src/shell/cli/install.sh; install_openal; game_openal",
            cwd=project,
            TRACKMANIA_MAC_OPENAL="creative",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "creative")
        self.assertEqual(game_openal.read_bytes(), b"fake Creative OpenAL router")
        self.assertFalse((game_openal.parent / "OpenAL32.COPYING.txt").exists())

        # The choice is remembered: a later install or update keeps Creative OpenAL.
        result = self.shell(
            ". ./src/shell/cli/install.sh; install_openal; game_openal; openal_is_current",
            cwd=project,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Using the game", result.stdout)
        self.assertEqual(result.stdout.splitlines()[-1], "creative")
        result = self.shell(
            ". ./src/shell/cli/install.sh; install_openal; game_openal",
            cwd=project,
            TRACKMANIA_MAC_OPENAL="soft",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "soft")
        self.assertFalse(self.log.exists())  # no Wine process is needed

    def test_openal_needs_a_creative_pin(self):
        # Other titles ship their own OpenAL32.dll, whose checksum is not pinned.
        result = self.shell(
            ". ./src/shell/lib/common.sh; openal_is_current; ! title_has openal",
            TRACKMANIA_MAC_TITLE="tm-canyon",
            TRACKMANIA_MAC_OPENAL="creative",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_openal_leaves_an_unknown_library_alone(self):
        project, game_openal = self.openal_fixture()
        game_openal.write_bytes(b"a library the user installed")
        result = self.shell(". ./src/shell/cli/install.sh; install_openal", cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Leaving", result.stderr)
        self.assertEqual(game_openal.read_bytes(), b"a library the user installed")

    def test_openal_rejects_an_unverified_library(self):
        project, game_openal = self.openal_fixture(archive_dll=b"a tampered library")
        result = self.shell(". ./src/shell/cli/install.sh; install_openal", cwd=project)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("verification failed", result.stderr)
        self.assertEqual(game_openal.read_bytes(), b"fake Creative OpenAL router")
        self.assertFalse((game_openal.parent / "OpenAL32.creative.dll").exists())

    def directx_prefix_fixture(self):
        """Runtime Wine-owned d3dx9 DLLs, plus the native copies DXSETUP leaves in the prefix."""
        self.prefix.mkdir(parents=True)
        for arch, directory in (("i386", "syswow64"), ("x86_64", "system32")):
            source = self.runtime / (f"lib/wine/{arch}-windows")
            source.mkdir(parents=True, exist_ok=True)
            dest = self.prefix / "drive_c/windows" / directory
            dest.mkdir(parents=True)
            for dll in RUNTIME_D3DX9:
                (source / (dll + ".dll")).write_text(arch + dll)
                (dest / (dll + ".dll")).write_text("native")
            # A native compiler the runtime does not manage must stay as DXSETUP left it.
            (dest / "d3dx9_36.dll").write_text("native")

    def test_reused_directx_repairs_all_compilers_without_wine(self):
        self.directx_prefix_fixture()
        result = self.shell(
            '. ./src/shell/cli/install.sh; printf "%s\\n" "$DIRECTX_SHA256" >"$DIRECTX_MARKER"; install_directx_runtime'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.log.exists())
        for arch, directory in (("i386", "syswow64"), ("x86_64", "system32")):
            for dll in RUNTIME_D3DX9:
                self.assertEqual(
                    (self.prefix / "drive_c/windows" / directory / (dll + ".dll")).read_text(),
                    arch + dll,
                )
            self.assertEqual(
                (self.prefix / "drive_c/windows" / directory / "d3dx9_36.dll").read_text(),
                "native",
            )

    def test_directx_repair_fails_when_the_runtime_lacks_a_compiler(self):
        self.directx_prefix_fixture()
        (self.runtime / "lib/wine/i386-windows/d3dx9_31.dll").unlink()
        result = self.shell(
            '. ./src/shell/cli/install.sh; printf "%s\\n" "$DIRECTX_SHA256" >"$DIRECTX_MARKER"; install_directx_runtime'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("The runtime is missing", result.stderr)
        self.assertIn("d3dx9_31.dll", result.stderr)

    def test_manifest_and_shell_list_the_same_d3dx9_compilers(self):
        result = self.shell(
            '. ./src/shell/lib/common.sh; printf "%s\\n" "${RUNTIME_D3DX9_DLLS[@]}"'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        shell_names = result.stdout.split()
        manifest = {
            Path(name).stem
            for name in REQUIRED_FILES
            if Path(name).name.startswith("d3dx9_") and "i386-windows" in name
        }
        self.assertEqual(set(shell_names), manifest)
        self.assertEqual(tuple(shell_names), RUNTIME_D3DX9)

    def modloader_install_fixture(self, extra_coremod_entries=()):
        """A copied project whose pins accept a fake TMLoader bundle and product zips.

        Every zip is already in the cache under its pinned name, so nothing is downloaded.
        """
        project = self.home / "modloader project"
        project.mkdir()
        for name in ("src", "config"):
            shutil.copytree(ROOT / name, project / name)
        shutil.copy2(ROOT / "pyproject.toml", project / "pyproject.toml")
        pins_file = project / "config/pins.json"
        pins = json.loads(pins_file.read_text())
        cache = self.home / "cache"
        cache.mkdir(exist_ok=True)

        def sha(data):
            return hashlib.sha256(data).hexdigest()

        def write_zip(path, entries):
            with zipfile.ZipFile(path, "w") as zf:
                for name, data in entries:
                    zf.writestr(name, data)
            return sha256_file(path)

        # The bundle carries its own, older mod database; none of it may be installed.
        stale = "database/TmForever/products/"
        bundle = cache / "TMLoader-{}.zip".format(pins["tmloader_bundle_version"])
        pins["tmloader_exe_sha256"] = sha(b"fake TMLoader")
        pins["tmloader_sha256"] = write_zip(
            bundle,
            [
                ("TMLoader.exe", b"fake TMLoader"),
                ("sciter.dll", b"fake sciter"),
                ("ShimRun.exe", b"fake ShimRun"),
                ("ui/layouts/default/index.html", b"<html>"),
                (stale + "Competition Patch/1.5.3/TMCompPatch.dll", b"old patch"),
                (stale + "CoreMod/1.0.9/CoreMod.dll", b"old coremod"),
                (stale + "TMInterface/2.2.0/description.yaml", b"executable: x\n"),
            ],
        )
        payloads = {
            "tmcomp": [("TMCompPatch.dll", b"fake patch 2")],
            "coremod": [
                ("CoreMod.dll", b"fake coremod"),
                ("d3dx9_43.dll", b"fake d3dx9_43"),
                ("ModLoader.dll", b"fake ModLoader"),
                *extra_coremod_entries,
            ],
            "tmforever": [("TmForever.exe", b"fake modded game")],
        }
        for product in modloader.PRODUCTS:
            entries = payloads[product.pin]
            pins[f"{product.pin}_{product.main_sha_key}"] = sha(entries[0][1])
            pins[f"{product.pin}_sha256"] = write_zip(
                cache / modloader.archive_name(product, pins), entries
            )
        pins_file.write_text(json.dumps(pins))
        (self.prefix / ".trackmania-mac-prefix").parent.mkdir(parents=True, exist_ok=True)
        (self.prefix / ".trackmania-mac-prefix").write_text("tmnf:1\n")
        # An install from an earlier release: Competition Patch 1.5.3 and CoreMod 1.0.9.
        loader = self.prefix / modloader.PREFIX_DIR
        old = loader / "database/TmForever/products/Competition Patch/1.5.3/TMCompPatch.dll"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"old patch")
        (loader / "TMLoader.exe").write_bytes(b"fake TMLoader")
        return project, pins, loader

    def test_competition_patch_installs_only_the_pinned_products(self):
        project, pins, loader = self.modloader_install_fixture()
        command = (
            ". ./src/shell/cli/install.sh; install_competition_patch; competition_patch_is_ready"
        )
        result = self.shell(command, cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Downloading", result.stdout)
        self.assertFalse(self.log.exists())  # no Wine process is needed
        products = loader / modloader.PRODUCTS_DIR
        self.assertEqual(
            sorted(
                str(path.relative_to(products)) for path in products.glob("*/*") if path.is_dir()
            ),
            sorted(
                f"{product.id}/{modloader.version(product, pins)}" for product in modloader.PRODUCTS
            ),
        )
        for relpath, text in modloader.description_files(pins):
            self.assertEqual((loader / relpath).read_bytes(), text.encode(), relpath)
        for name in ("sciter.dll", "ShimRun.exe", "ui/layouts/default/index.html"):
            self.assertTrue((loader / name).is_file(), name)
        coremod = loader / modloader.product_dir(modloader.PRODUCTS[1], pins)
        self.assertEqual((coremod / "d3dx9_43.dll").read_bytes(), b"fake d3dx9_43")
        profile = (loader / modloader.config_files()[1]).read_text()
        self.assertIn("  version: {}\n".format(pins["tmforever_version"]), profile)
        self.assertEqual(list(self.home.joinpath("cache").glob("tmloader-extract.*")), [])

        result = self.shell(command, cwd=project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already installed", result.stdout)

    def test_unsafe_path_in_a_product_zip_keeps_the_previous_modloader(self):
        project, _, loader = self.modloader_install_fixture(
            extra_coremod_entries=[("../escaped.dll", b"x")]
        )
        before = sorted(path for path in loader.rglob("*"))
        result = self.shell(". ./src/shell/cli/install.sh; install_competition_patch", cwd=project)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe path in ModLoader archive", result.stderr)
        self.assertEqual(sorted(path for path in loader.rglob("*")), before)
        self.assertEqual(list(self.home.rglob("escaped.dll")), [])

    def test_modloader_profile_points_at_the_titles_own_game_directory(self):
        for title, directory in (("tmnf", "TmNationsForever"), ("tmu", "TmUnitedForever")):
            with self.subTest(title=title):
                result = self.shell(
                    ". ./src/shell/cli/install.sh; configure_competition_patch; "
                    'cat "$TMLOADER_DIR/database/TmForever/products/TmForever/settings.yaml"',
                    TRACKMANIA_MAC_TITLE=title,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, f'install: "C:/Program Files (x86)/{directory}"\n')
                self.assertNotIn(
                    "TmNationsForever" if title == "tmu" else "TmUnited", result.stdout
                )

    def seed_command(self, call="seed_system_config"):
        return ". ./src/shell/cli/install.sh; " + call

    def test_seed_system_config_uses_the_titles_user_subdir_and_never_overwrites(self):
        userdata = self.home / "userdata"
        config = userdata / "TrackMania/Config/Default.SystemConfig.Gbx"
        result = self.shell(
            self.seed_command(), TRACKMANIA_MAC_TITLE="tmu", TRACKMANIA_MAC_USERDATA=str(userdata)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            config.read_bytes(), (self.runtime / "config/Default.SystemConfig.Gbx").read_bytes()
        )
        self.assertFalse((userdata / "TmForever").exists())
        config.write_text("personal settings")
        result = self.shell(
            self.seed_command(), TRACKMANIA_MAC_TITLE="tmu", TRACKMANIA_MAC_USERDATA=str(userdata)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.read_text(), "personal settings")
        config.unlink()
        elsewhere = self.home / "elsewhere"
        config.symlink_to(elsewhere)
        result = self.shell(
            self.seed_command(), TRACKMANIA_MAC_TITLE="tmu", TRACKMANIA_MAC_USERDATA=str(userdata)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(config.is_symlink())
        self.assertFalse(elsewhere.exists())

    def test_seed_system_config_is_only_for_forever_titles(self):
        # The runtime's file is in TmForever's format; other engines must not get it.
        for title in ("tm-canyon", "tm-turbo", "tm-original"):
            with self.subTest(title=title):
                userdata = self.home / ("userdata-" + title)
                result = self.shell(
                    self.seed_command(),
                    TRACKMANIA_MAC_TITLE=title,
                    TRACKMANIA_MAC_USERDATA=str(userdata),
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(userdata.exists())
        userdata = self.home / "userdata-tmnf"
        result = self.shell(
            self.seed_command(), TRACKMANIA_MAC_TITLE="tmnf", TRACKMANIA_MAC_USERDATA=str(userdata)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((userdata / "TmForever/Config/Default.SystemConfig.Gbx").is_file())

    def test_seed_system_config_refuses_an_empty_user_subdir(self):
        result = self.shell(
            self.seed_command('TRACKMANIA_MAC_TITLE_USER_SUBDIR=""; seed_system_config'),
            TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("user_subdir", result.stderr)
        self.assertFalse((self.home / "userdata").exists())

    def test_initialized_prefix_linked_to_userdata_is_seeded_on_repair(self):
        userdata = self.home / "userdata"
        userdata.mkdir()
        self.prefix.mkdir(parents=True)
        (self.prefix / ".trackmania-mac-prefix").write_text("tmu:1\n")
        (self.prefix / "system.reg").touch()
        profile = self.prefix / "drive_c/users/player"
        profile.mkdir(parents=True)
        (profile / "Documents").symlink_to(userdata, target_is_directory=True)
        result = self.shell(
            ". ./src/shell/cli/install.sh; run_wine() { return 0; }; initialize_prefix",
            TRACKMANIA_MAC_TITLE="tmu",
            TRACKMANIA_MAC_USERDATA=str(userdata),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((userdata / "TrackMania/Config/Default.SystemConfig.Gbx").is_file())

    # main up to DirectX, with the platform steps stubbed: install_game leaves
    # saves in the game folder as the game would, STUB_BLOCKED=1 adds a file
    # where a save folder goes.
    INSTALL_UNTIL_DIRECTX = """. ./src/shell/cli/install.sh
validate_launch_options() { :; }; migrate_legacy_install() { :; }
guard_prefix_operation() { :; }; require_macos() { :; }; install_rosetta() { :; }
install_wine_runtime() { :; }; initialize_prefix() { :; }; ensure_title_icon() { :; }
install_game() {
  mkdir -p "$GAME_DIR/GameData/Profiles/Player" "$GAME_DIR/GameData/Tracks/Replays"
  printf profile >"$GAME_DIR/GameData/Profiles/Player/profile.gbx"
  test -z "${STUB_BLOCKED:-}" || printf x >"$GAME_DIR/GameData/Tracks/Replays/Autosaves"
}
install_directx_runtime() { echo reached-directx; exit 0; }
main"""

    def test_install_links_game_folder_saves_and_never_fails_on_them(self):
        userdata = self.home / "game/UserData"
        game = self.prefix / "drive_c/Program Files (x86)/TmNationsESWC"
        kept = userdata / "TmNationsESWC/GameData"
        for blocked in ("", "1"):
            with self.subTest(blocked=blocked):
                shutil.rmtree(self.home / "game", ignore_errors=True)
                self.prefix.mkdir(parents=True)
                (self.prefix / ".trackmania-mac-prefix").write_text("tmn-eswc:1\n")
                userdata.mkdir()
                result = self.shell(
                    self.INSTALL_UNTIL_DIRECTX,
                    TRACKMANIA_MAC_TITLE="tmn-eswc",
                    STUB_BLOCKED=blocked,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("reached-directx", result.stdout)
                self.assertEqual(os.readlink(game / "GameData/Profiles"), str(kept / "Profiles"))
                self.assertEqual((kept / "Profiles/Player/profile.gbx").read_text(), "profile")
                if blocked:
                    self.assertIn("Autosaves is not a folder", result.stderr)
                    self.assertIn("not linked to the saves folder yet", result.stderr)
                    self.assertTrue((game / "GameData/Tracks/Replays/Autosaves").is_file())
                else:
                    self.assertNotIn("warning", result.stderr)
                    self.assertTrue((game / "GameData/Tracks/Replays/Autosaves").is_symlink())

    # Shell functions replace the network, archive tool and Wine; every call is
    # appended to TEST_LOG as one line. Run with STUB_NO_DXSETUP=1 for an archive
    # without the installer, STUB_DXSETUP_FAIL=1 for an installer that exits non-zero.
    FRESH_DIRECTX = """. ./src/shell/cli/install.sh
download_verified() { printf 'download|%s|%s|%s\\n' "$1" "$2" "$3" >>"$TEST_LOG"; mkdir -p "$(dirname "$2")"; : >"$2"; }
bsdtar() {
  printf 'bsdtar|%s\\n' "$*" >>"$TEST_LOG"
  test -n "${STUB_NO_DXSETUP:-}" || : >"${@: -1}/DXSETUP.exe"
}
run_wine() {
  printf 'run_wine|%s|%s\\n' "${WINEDLLOVERRIDES-unset}" "$*" >>"$TEST_LOG"
  case "$1" in */DXSETUP.exe) test -z "${STUB_DXSETUP_FAIL:-}" || return 7 ;; esac
}
install_directx_runtime"""

    def fresh_directx_calls(self):
        return (
            [line.split("|") for line in self.log.read_text().splitlines()]
            if self.log.exists()
            else []
        )

    def test_fresh_directx_install_runs_silently_without_mono_then_restores_wine_dlls(self):
        self.directx_prefix_fixture()
        marker = self.prefix / ".trackmania-mac-directx-jun2010"
        result = self.shell(self.FRESH_DIRECTX)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.fresh_directx_calls()
        self.assertEqual([call[0] for call in calls], ["download", "bsdtar", "run_wine"])
        pins = json.loads((ROOT / "config/pins.json").read_text())
        self.assertEqual(calls[0][1], pins["directx_url"])
        self.assertEqual(calls[0][3], pins["directx_sha256"])
        setup = calls[2]
        self.assertTrue(setup[2].startswith(str(self.home / "cache/directx-extract.")), setup)
        self.assertTrue(setup[2].endswith("/DXSETUP.exe /silent"), setup)
        self.assertEqual(setup[1], "mscoree=")
        self.assertEqual(marker.read_text(), pins["directx_sha256"] + "\n")
        # Wine's own d3dx9 replaces whatever DXSETUP left behind.
        for arch, directory in (("i386", "syswow64"), ("x86_64", "system32")):
            for dll in RUNTIME_D3DX9:
                self.assertEqual(
                    (self.prefix / "drive_c/windows" / directory / (dll + ".dll")).read_text(),
                    arch + dll,
                )
            self.assertEqual(
                (self.prefix / "drive_c/windows" / directory / "d3dx9_36.dll").read_text(),
                "native",
            )
        self.assertEqual(list((self.home / "cache").glob("directx-extract.*")), [])
        # The marker now makes a second run a no-op for Wine.
        result = self.shell(self.FRESH_DIRECTX)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.fresh_directx_calls(), [])

    def test_only_32_bit_titles_skip_the_64_bit_directx_cabinets(self):
        self.directx_prefix_fixture()
        # The real bsdtar on a small archive; the stub DXSETUP lists what it got.
        command = """. ./src/shell/cli/install.sh
download_verified() { :; }
run_wine() { case "$1" in */DXSETUP.exe) ls "$(dirname "$1")" >"$TEST_LOG" ;; esac; }
install_directx_runtime"""
        archive = self.home / "cache/directx_Jun2010_redist.exe"
        archive.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(archive, "w") as stream:
            for name in ("DXSETUP.exe", "Jun2010_XACT_x64.cab", "Jun2010_XACT_x86.cab"):
                stream.writestr(name, name)
        half = ["DXSETUP.exe", "Jun2010_XACT_x86.cab"]
        for title, expected in (
            ("tmnf", half),
            ("tmu", half),
            ("tmn-eswc", half),
            ("tm-sunrise-extreme", half),
            ("tm-original", half),
            ("tm-turbo", ["DXSETUP.exe", "Jun2010_XACT_x64.cab", "Jun2010_XACT_x86.cab"]),
            ("tm-stadium", ["DXSETUP.exe", "Jun2010_XACT_x64.cab", "Jun2010_XACT_x86.cab"]),
        ):
            with self.subTest(title):
                (self.prefix / ".trackmania-mac-directx-jun2010").unlink(missing_ok=True)
                result = self.shell(command, TRACKMANIA_MAC_TITLE=title)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(sorted(self.log.read_text().split()), expected)

    def test_directx_archive_without_installer_dies_before_marker_or_wine(self):
        self.directx_prefix_fixture()
        result = self.shell(self.FRESH_DIRECTX, STUB_NO_DXSETUP="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DirectX archive did not contain DXSETUP.exe", result.stderr)
        self.assertFalse((self.prefix / ".trackmania-mac-directx-jun2010").exists())
        self.assertEqual([call[0] for call in self.fresh_directx_calls()], ["download", "bsdtar"])
        self.assertEqual(list((self.home / "cache").glob("directx-extract.*")), [])

    def test_failing_directx_setup_leaves_no_marker_and_skips_the_restore(self):
        self.directx_prefix_fixture()
        result = self.shell(self.FRESH_DIRECTX, STUB_DXSETUP_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.prefix / ".trackmania-mac-directx-jun2010").exists())
        calls = self.fresh_directx_calls()
        self.assertEqual([call[0] for call in calls], ["download", "bsdtar", "run_wine"])
        self.assertTrue(calls[-1][2].endswith("/DXSETUP.exe /silent"))
        # DXSETUP's native copies stay: only a completed install restores Wine's.
        self.assertEqual(
            (self.prefix / "drive_c/windows/system32/d3dx9_43.dll").read_text(), "native"
        )
        self.assertEqual(list((self.home / "cache").glob("directx-extract.*")), [])

    # What wineserver writes after configure_connect_prefix's six `reg add`s.
    CONNECT_USER_REG = (
        "WINE REGISTRY Version 2\n"
        ";; All keys relative to \\\\User\\\\S-1-5-21-0-0-0-1000\n\n"
        "#arch=win64\n\n"
        "[Software\\\\Wine\\\\AppDefaults\\\\Trackmania.exe\\\\DllOverrides] 1798330396\n"
        '#time=1dd959711fe9b52\n"d3d11"="native"\n"dxgi"="native"\n\n'
        "[Software\\\\Wine\\\\AppDefaults\\\\UplayWebCore.exe\\\\DllOverrides] 1798330395\n"
        '#time=1dd95971120dc4a\n"d3d11"="native"\n"dxgi"="native"\n\n'
        "[Software\\\\Wine\\\\Direct3D] 1798330392\n"
        '#time=1dd95970fce7898\n"renderer"="gl"\n\n'
        "[Software\\\\Wine\\\\WineDbg] 1798330393\n"
        '#time=1dd959710463964\n"ShowCrashDialog"=dword:00000000\n\n'
        "[Volatile Environment] 1798329765\n"
        '#time=1dd95959a273d10\n"HOMEDRIVE"="C:"\n'
    )

    def connect_writes(self, user_reg):
        """The (key, value) pairs one configure_connect_prefix writes over USER_REG."""
        self.prefix.mkdir(parents=True, exist_ok=True)
        registry = self.prefix / "user.reg"
        registry.unlink(missing_ok=True)
        if user_reg is not None:
            registry.write_text(user_reg)
        result = self.shell(
            ". ./src/shell/cli/install.sh; configure_connect_prefix", TRACKMANIA_MAC_TITLE="tm-2020"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        written = [json.loads(call)["args"] for call in calls]
        for args in written:
            self.assertEqual(args[:2], ["reg", "add"])
        return [(args[2].rsplit("\\Wine\\", 1)[1], args[4]) for args in written]

    def test_connect_settings_in_place_start_no_wine(self):
        self.assertEqual(self.connect_writes(self.CONNECT_USER_REG), [])
        # Registry names ignore case, and a real registry has thousands of keys.
        self.assertEqual(
            self.connect_writes(self.CONNECT_USER_REG.replace("Direct3D", "direct3d")), []
        )
        self.assertEqual(
            self.connect_writes(self.CONNECT_USER_REG.replace('"renderer"', '"Renderer"')), []
        )
        other = "".join(
            f'[Software\\\\Classes\\\\Key{n}] 1\n"renderer"="no"\n\n' for n in range(5000)
        )
        self.assertEqual(
            self.connect_writes(self.CONNECT_USER_REG.replace("[Volatile", other + "[Volatile")), []
        )

    def test_connect_settings_the_user_changed_stay(self):
        for old, new in (
            ('"renderer"="gl"', '"renderer"="vulkan"'),
            ('"renderer"="gl"', '"renderer"=""'),
            ('"renderer"="gl"', '"renderer"="a \\"b\\" C:\\\\x"'),
            ('"renderer"="gl"', '"renderer"="C:\\\\"'),
            ('ShowCrashDialog"=dword:00000000', 'ShowCrashDialog"=dword:00000001'),
        ):
            with self.subTest(new=new):
                self.assertIn(old, self.CONNECT_USER_REG)
                self.assertEqual(self.connect_writes(self.CONNECT_USER_REG.replace(old, new)), [])

    def test_connect_settings_missing_or_unusable_are_written(self):
        overrides = [
            (f"AppDefaults\\{exe}\\DllOverrides", dll)
            for exe in ("UplayWebCore.exe", "Trackmania.exe")
            for dll in ("d3d11", "dxgi")
        ]
        everything = [("Direct3D", "renderer"), ("WineDbg", "ShowCrashDialog"), *overrides]
        registry = self.CONNECT_USER_REG
        for name, text, expected in (
            ("no file", None, everything),
            ("empty file", "", everything),
            ("deleted value", registry.replace('"renderer"="gl"\n', ""), everything[:1]),
            ("other type", registry.replace('"gl"', "dword:00000001"), everything[:1]),
            ("other type", registry.replace("dword:00000000", '"0"'), everything[1:2]),
            ("cut inside a value", registry.split('gl"')[0], everything[:2]),
            (
                "cut after an escaped quote",
                registry.split('gl"')[0] + 'gl\\"',
                everything[:2],
            ),
            ("ends in an escaped quote", registry.replace('"gl"', '"gl\\"'), everything[:1]),
            (
                "cut before a key",
                registry.split("[Software\\\\Wine\\\\Direct3D]")[0],
                everything[:2],
            ),
            (
                "value under a longer key",
                registry.replace("Wine\\\\Direct3D]", "Wine\\\\Direct3D\\\\Sub]"),
                everything[:1],
            ),
        ):
            with self.subTest(name):
                self.assertEqual(self.connect_writes(text), expected)
        (self.prefix / "user.reg").write_text(registry)
        (self.prefix / "user.reg").chmod(0)
        result = self.shell(
            ". ./src/shell/cli/install.sh; configure_connect_prefix", TRACKMANIA_MAC_TITLE="tm-2020"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.log.read_text().splitlines()), len(everything))

    def test_connect_setting_that_cannot_be_written_stops_play(self):
        self.prefix.mkdir(parents=True)
        result = self.shell(
            ". ./src/shell/cli/install.sh; connect_wine() { return 5; }; "
            "configure_connect_prefix; echo carried-on",
            TRACKMANIA_MAC_TITLE="tm-2020",
        )
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertNotIn("carried-on", result.stdout)

    def test_connect_doctor_tells_set_from_missing_settings(self):
        self.prefix.mkdir(parents=True)
        (self.prefix / "system.reg").touch()
        command = (
            ". ./src/shell/cli/install.sh; . ./src/shell/lib/commands/connect.sh; "
            "connect_python() { :; }; doctor_connect || true"
        )
        for text, note in (
            (self.CONNECT_USER_REG, "set"),
            (self.CONNECT_USER_REG.replace('"renderer"="gl"\n', ""), "set at the next Play"),
        ):
            with self.subTest(note):
                (self.prefix / "user.reg").write_text(text)
                result = self.shell(command, TRACKMANIA_MAC_TITLE="tm-2020")
                self.assertIn(
                    f"Wine settings for Connect and the game: {note}\n",
                    result.stdout,
                    result.stderr,
                )

    def test_mod_readiness_is_distinct_from_payload(self):
        project, _, loader, _, target, _ = self.modded_fixture()
        for yaml in (
            target.parent.parent / "settings.yaml",
            loader.parent / "database/TmForever/profiles/competition.yaml",
        ):
            with self.subTest(yaml=yaml):
                original = yaml.read_text()
                yaml.unlink()
                result = self.shell(
                    ". ./src/shell/lib/common.sh; competition_patch_is_current; "
                    "! competition_patch_is_ready",
                    cwd=project,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.log.exists())
                # Play's refusal on a patch that is not ready is test_corrupt_mod_payload's.
                result = self.shell("./src/shell/cli/trackmania-mac update", cwd=project)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(yaml.read_text(), original)
                self.assertNotIn("Downloading", result.stdout)
                result = self.shell(
                    ". ./src/shell/lib/common.sh; competition_patch_is_ready", cwd=project
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_modded_play_watches_exact_compatibility_executable(self):
        project, game, loader, _, target, _ = self.modded_fixture()
        result = self.shell(
            './src/shell/cli/trackmania-mac play /test-argument "argument with spaces" ""',
            cwd=project,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        helpers = [
            call
            for call in calls
            if call["args"][0] == str(self.runtime / "libexec/trackmania-mac-session.exe")
        ]
        self.assertEqual(len(helpers), 1)
        args = helpers[0]["args"]
        options = args[1 : args.index("--")]
        self.assertEqual(
            [options[index + 1] for index, option in enumerate(options) if option == "--watch"],
            [str(target)],
        )
        self.assertNotEqual(target, game)
        self.assertEqual(
            args[args.index("--") + 1 :],
            [
                str(loader),
                "run",
                "TmForever",
                "competition",
                "/test-argument",
                "argument with spaces",
                "",
            ],
        )
        self.assertEqual(
            [call["args"] for call in calls if call["binary"] == "wineserver"], [["-k"], ["-w"]]
        )
        self.assertTrue(all(call["prefix"] == str(self.prefix) for call in calls))

    def test_corrupt_mod_payload_fails_before_wine(self):
        project, _, *payloads = self.modded_fixture()
        for payload in payloads:
            with self.subTest(payload=payload):
                original = payload.read_bytes()
                payload.write_bytes(original + b"corrupt")
                result = self.shell("./src/shell/cli/trackmania-mac play", cwd=project)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "Competition Patch is missing, outdated, or unconfigured", result.stderr
                )
                self.assertFalse(self.log.exists())
                payload.write_bytes(original)

    def test_missing_session_helper_fails_before_play_registry_work(self):
        project, *_ = self.modded_fixture()
        (self.runtime / "libexec/trackmania-mac-session.exe").unlink()
        for command in ("play", "play-vanilla"):
            with self.subTest(command=command):
                result = self.shell("./src/shell/cli/trackmania-mac " + command, cwd=project)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("runtime has no session supervisor", result.stderr)
                self.assertFalse(self.log.exists())

    def test_uninstall_refuses_nested_userdata(self):
        self.prefix.mkdir(parents=True)
        (self.prefix / ".trackmania-mac-prefix").write_text("tmnf:1\n")
        saves = self.prefix / "saved-data"
        saves.mkdir()
        (saves / "replay").write_text("keep")
        result = self.shell(
            "./src/shell/cli/trackmania-mac uninstall --yes", TRACKMANIA_MAC_USERDATA=str(saves)
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((saves / "replay").read_text(), "keep")

    def documents_fixture(self, user="player"):
        documents = self.prefix / "drive_c/users" / user / "Documents"
        documents.mkdir(parents=True)
        (self.prefix / ".trackmania-mac-prefix").write_text("tmnf:1\n")
        return documents

    def test_uninstall_checks_all_profiles_and_is_read_only(self):
        self.documents_fixture()
        documents = self.documents_fixture("second")
        config = documents / "TmForever/Config/settings"
        config.parent.mkdir(parents=True)
        config.write_text("keep")
        with self.assertRaisesRegex(ValueError, "Back up"):
            check_uninstall(self.prefix, self.home / "userdata")
        self.assertEqual(config.read_text(), "keep")
        result = self.shell(
            'PYTHONPATH=src/python python3 -m trackmania_mac.guard.managed_paths uninstall "$TRACKMANIA_MAC_PREFIX" "$HOME/userdata"'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_uninstall_outside_documents_and_alias_back_inside(self):
        documents = self.documents_fixture()
        documents.rmdir()
        outside = self.home / "personal-documents"
        (outside / "TmForever/Replays").mkdir(parents=True)
        replay = outside / "TmForever/Replays/race"
        replay.write_text("keep")
        documents.symlink_to(outside)
        check_uninstall(self.prefix, self.home / "userdata")
        internal = self.prefix / "old-saves"
        internal.mkdir()
        (internal / "settings").write_text("keep")
        (outside / "TmForever/Config").symlink_to(internal)
        with self.assertRaisesRegex(ValueError, "Back up"):
            check_uninstall(self.prefix, self.home / "userdata")
        self.assertEqual(replay.read_text(), "keep")
        self.assertEqual(documents.readlink(), outside)

    def test_uninstall_compares_folders_by_identity_not_spelling(self):
        documents = self.documents_fixture()
        documents.rmdir()
        saves = self.prefix / "saves"
        (saves / "TmForever").mkdir(parents=True)
        (saves / "TmForever/a").write_text("keep")
        respelled = self.home / "GAME/Prefix/saves"
        if not respelled.is_dir():
            self.skipTest("this volume is case-sensitive")
        documents.symlink_to(respelled)
        with self.assertRaisesRegex(ValueError, "overlap"):
            check_uninstall(self.prefix, respelled)
        with self.assertRaisesRegex(ValueError, "Back up"):
            check_uninstall(self.prefix, self.home / "userdata")
        # A save folder of an outside Documents that leads back in, spelled another way.
        documents.unlink()
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "TmForever").symlink_to(respelled / "TmForever")
        documents.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "Back up"):
            check_uninstall(self.prefix, self.home / "userdata")

    def test_layout_compares_missing_folders_as_the_volume_would(self):
        real = self.home / "real"
        real.mkdir()
        (self.home / "link").symlink_to(real)
        (self.home / "dangling").symlink_to(self.home / "real/later")
        for left, right in (
            ("New/prefix", "new/PREFIX/saves"),
            ("Sp\u00e4t/prefix", "Spa\u0308t/prefix/saves"),
            ("real/new", "link/NEW/saves"),
            ("real/later/new", "dangling/new/saves"),
        ):
            for pair in ((left, right), (right, left)):
                with self.subTest(pair=pair):
                    with self.assertRaisesRegex(ValueError, "overlap"):
                        check_layout([str(self.home / path) for path in pair])
        check_layout([str(self.home / name) for name in ("New/prefix", "new/prefix2", "link/x")])

    def test_uninstall_refuses_what_it_cannot_look_at(self):
        documents = self.documents_fixture()
        documents.rmdir()
        outside = self.home / "outside"
        outside.mkdir()
        documents.symlink_to(outside)
        check_uninstall(self.prefix, self.home / "userdata")
        for folder in (outside, documents.parent):
            with self.subTest(folder=folder):
                folder.chmod(0o600)
                self.addCleanup(folder.chmod, 0o755)
                with self.assertRaises(PermissionError):
                    check_uninstall(self.prefix, self.home / "userdata")
                folder.chmod(0o755)
        locked = self.home / "locked"
        locked.mkdir()
        locked.chmod(0o600)
        self.addCleanup(locked.chmod, 0o755)
        with self.assertRaises(PermissionError):
            check_layout([str(self.prefix), str(locked / "saves")])

    def test_uninstall_internal_alias_and_my_documents(self):
        documents = self.documents_fixture()
        (documents / "TmForever").mkdir()
        (documents / "TmForever/replay").write_text("keep")
        alias = self.home / "alias"
        alias.symlink_to(documents)
        legacy = self.prefix / "drive_c/Documents and Settings/legacy"
        legacy.mkdir(parents=True)
        (legacy / "My Documents").symlink_to(alias)
        with self.assertRaises(ValueError):
            check_uninstall(self.prefix, self.home / "userdata")

    SHELL_FOLDERS = (
        "Software\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Explorer\\\\Shell Folders"
    )
    USER_SHELL_FOLDERS = SHELL_FOLDERS.replace("Shell Folders", "User Shell Folders")

    def write_user_reg(self, shell=None, user_shell=None, header=True):
        """Write a user.reg in Wine's real format; values are raw text after "Personal"=."""
        lines = [
            "WINE REGISTRY Version 2",
            ";; All keys relative to \\\\User\\\\S-1-5-21-0-0-0-1000",
            "",
            "#arch=win64",
            "",
        ]
        for section, value in ((self.SHELL_FOLDERS, shell), (self.USER_SHELL_FOLDERS, user_shell)):
            if value is None:
                continue
            lines += [
                f"[{section}] 1700000000",
                "#time=1dc00000deadbeef",
                '"Desktop"=' + self.reg_string("C:\\users\\player\\Desktop"),
                '"Personal"=' + value,
                "",
            ]
        (self.prefix / "user.reg").write_text("\n".join(lines if header else lines[5:]))

    @staticmethod
    def reg_string(path, expand=False):
        return ("str(2):" if expand else "") + '"' + path.replace("\\", "\\\\") + '"'

    def test_uninstall_checks_personal_redirected_inside_prefix(self):
        self.documents_fixture()
        saves = self.prefix / "drive_c/MySaves"
        saves.mkdir()
        self.write_user_reg(shell=self.reg_string("C:\\MySaves"))
        check_uninstall(self.prefix, self.home / "userdata")
        (saves / "TmForever").mkdir()
        (saves / "TmForever/replay").write_text("keep")
        for registry in (
            {"shell": self.reg_string("C:\\mysaves")},  # Windows names ignore case
            {"user_shell": self.reg_string("C:\\MySaves\\", expand=True)},
        ):
            with self.subTest(registry=registry):
                self.write_user_reg(**registry)
                with self.assertRaisesRegex(ValueError, "Back up"):
                    check_uninstall(self.prefix, self.home / "userdata")
                self.assertEqual((saves / "TmForever/replay").read_text(), "keep")

    def test_uninstall_allows_empty_redirect_inside_prefix(self):
        self.documents_fixture()
        (self.prefix / "drive_c/MySaves/Nested").mkdir(parents=True)
        self.write_user_reg(shell=self.reg_string("C:\\MySaves"))
        self.assertEqual(check_uninstall(self.prefix, self.home / "userdata"), self.prefix)

    def test_uninstall_ignores_redirect_to_missing_location(self):
        self.documents_fixture()
        self.write_user_reg(
            shell=self.reg_string("C:\\Gone\\Saves"),
            user_shell=self.reg_string("D:\\Saves", expand=True),
        )
        self.assertEqual(check_uninstall(self.prefix, self.home / "userdata"), self.prefix)

    def test_uninstall_redirect_outside_prefix_and_alias_back_inside(self):
        self.documents_fixture()
        outside = self.home / "elsewhere"
        (outside / "TmForever").mkdir(parents=True)
        (outside / "TmForever/replay").write_text("keep")
        (self.prefix / "dosdevices").mkdir()
        (self.prefix / "dosdevices/e:").symlink_to(outside)
        self.write_user_reg(shell=self.reg_string("E:\\"))
        check_uninstall(self.prefix, self.home / "userdata")
        internal = self.prefix / "drive_c/old-saves"
        internal.mkdir()
        (internal / "settings").write_text("keep")
        (outside / "Config").symlink_to(internal)
        with self.assertRaisesRegex(ValueError, "Back up"):
            check_uninstall(self.prefix, self.home / "userdata")
        self.assertEqual((outside / "TmForever/replay").read_text(), "keep")
        self.assertEqual((internal / "settings").read_text(), "keep")

    def test_uninstall_expands_userprofile_for_each_profile(self):
        self.documents_fixture()
        second = self.documents_fixture("second").parent
        (second / "Saved Games").mkdir()
        (second / "Saved Games/replay").write_text("keep")
        self.write_user_reg(
            shell=self.reg_string("C:\\users\\player\\Documents"),
            user_shell=self.reg_string("%userprofile%\\Saved Games", expand=True),
        )
        with self.assertRaisesRegex(ValueError, "Back up"):
            check_uninstall(self.prefix, self.home / "userdata")
        self.assertEqual((second / "Saved Games/replay").read_text(), "keep")

    def test_uninstall_maps_other_drive_letters_through_dosdevices(self):
        self.documents_fixture()
        target = self.prefix / "drive_c/Games/saves"
        target.mkdir(parents=True)
        (target / "replay").write_text("keep")
        (self.prefix / "dosdevices").mkdir()
        (self.prefix / "dosdevices/d:").symlink_to("../drive_c/Games")
        self.write_user_reg(shell=self.reg_string("D:\\saves"))
        with self.assertRaisesRegex(ValueError, "Back up"):
            check_uninstall(self.prefix, self.home / "userdata")
        self.assertEqual((target / "replay").read_text(), "keep")

    def test_uninstall_reads_wine_escapes_and_hex_values(self):
        self.documents_fixture()
        saves = self.prefix / "drive_c/Sp\u00e4\u00e9"
        saves.mkdir()
        (saves / "replay").write_text("keep")
        text = "C:\\\\Sp\\xe4\\xe9"  # as Wine writes it: \\ for a backslash, \xe4 for a-umlaut
        hexed = ",".join(f"{byte:02x}" for byte in "C:\\Sp\u00e4\u00e9\0".encode("utf-16-le"))
        for value in (
            '"' + text + '"',
            'str(2):"' + text + '"',
            "hex(2):" + hexed[:30] + "\\\n  " + hexed[30:],
        ):
            with self.subTest(value=value):
                self.write_user_reg(shell=value)
                with self.assertRaisesRegex(ValueError, "Back up"):
                    check_uninstall(self.prefix, self.home / "userdata")

    def test_uninstall_without_user_reg_is_allowed(self):
        self.documents_fixture()
        self.assertFalse((self.prefix / "user.reg").exists())
        self.assertEqual(check_uninstall(self.prefix, self.home / "userdata"), self.prefix)
        self.write_user_reg()  # no Personal value anywhere is the Wine default too
        self.assertEqual(check_uninstall(self.prefix, self.home / "userdata"), self.prefix)

    def test_uninstall_refuses_unreadable_personal_value(self):
        self.documents_fixture()
        keep = self.prefix / "drive_c/MySaves/replay"
        keep.parent.mkdir()
        keep.write_text("keep")
        bad_values = [
            '"C:\\\\Saves',
            "dword:00000001",
            "hex:43,00",
            'str(2):"%APPDATA%\\\\Saves"',
            '"\\\\\\\\server\\\\share\\\\Saves"',
            '"Saves"',
            '"C:Saves"',
            '"C:\\\\..\\\\Saves"',
            '"C:\\\\Saves\\\\"junk',
            '"C:\\\\Saves\\\\\\xzz"',
            '"%USERPROFILE%x%USERPROFILE%"',
        ]
        for section in ("shell", "user_shell"):
            for value in bad_values:
                with self.subTest(section=section, value=value):
                    self.write_user_reg(**{section: value})
                    with self.assertRaisesRegex(ValueError, "back up your saves manually"):
                        check_uninstall(self.prefix, self.home / "userdata")
        self.write_user_reg(shell=self.reg_string("C:\\Documents"))
        with open(self.prefix / "user.reg", "a") as stream:
            stream.write(
                "\n[Other\\\\Key] 1700000000\ngarbage\n"
            )  # other sections are not interpreted
        check_uninstall(self.prefix, self.home / "userdata")
        (self.prefix / "user.reg").write_bytes(
            b"[Software\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Explorer"
            b'\\\\Shell Folders]\n"Personal"="\xff\xfe\\x"\n'
        )
        with self.assertRaisesRegex(ValueError, "back up your saves manually"):
            check_uninstall(self.prefix, self.home / "userdata")
        (self.prefix / "user.reg").unlink()
        (self.prefix / "user.reg").mkdir()
        with self.assertRaisesRegex(ValueError, "back up your saves manually"):
            check_uninstall(self.prefix, self.home / "userdata")
        self.assertEqual(keep.read_text(), "keep")
        (self.prefix / "user.reg").rmdir()
        self.write_user_reg(shell='"C:\\\\Saves')
        result = self.shell(
            'PYTHONPATH=src/python python3 -m trackmania_mac.guard.managed_paths uninstall "$TRACKMANIA_MAC_PREFIX" "$HOME/userdata"'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("back up your saves manually", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_save_checks_fail_closed_for_broken_and_cyclic_links(self):
        documents = self.documents_fixture()
        documents.rmdir()
        for target in (self.home / "missing", documents):
            with self.subTest(target=target):
                documents.symlink_to(target)
                for check in (check_uninstall, setup_documents):
                    with self.assertRaises((ValueError, OSError, RuntimeError)):
                        check(self.prefix, self.home / "userdata")
                self.assertTrue(documents.is_symlink())
                documents.unlink()

    def test_empty_documents_setup_and_retry_preserve_settings(self):
        documents = self.documents_fixture()
        (documents.parent / "My Documents").symlink_to(documents)
        (documents.parent / "Desktop").mkdir()
        userdata = self.home / "userdata"
        boot = self.home / "fake-wineboot"
        boot.write_text('#!/bin/bash\ntouch "$WINEPREFIX/system.reg"\n')
        boot.chmod(0o755)
        command = (
            '. ./src/shell/cli/install.sh; wine_binary() { printf "%s" "$TRACKMANIA_MAC_RUNTIME/bin/wine"; }; '
            'wineboot_binary() { printf "%s" "$HOME/fake-wineboot"; }; initialize_prefix'
        )
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(userdata))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(documents.resolve(), userdata)
        settings = userdata / "TmForever/Config/Default.SystemConfig.Gbx"
        settings.write_text("personal settings")
        (self.prefix / ".trackmania-mac-initializing").touch()
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(userdata))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(settings.read_text(), "personal settings")
        self.assertFalse((self.prefix / ".trackmania-mac-initializing").exists())
        self.assertFalse(self.log.exists())

    def fresh_wineboot_fixture(self):
        for name in ("Documents", "Desktop", "Downloads", "Music", "Pictures", "Movies"):
            folder = self.home / name
            folder.mkdir()
            (folder / "personal").write_text("host " + name)
        boot = self.home / "fake-wineboot"
        boot.write_text("""#!/usr/bin/env python3
import os
from pathlib import Path
prefix = Path(os.environ['WINEPREFIX'])
profile = prefix / 'drive_c/users/player'
profile.mkdir(parents=True, exist_ok=True)
for name in ('Documents', 'Desktop', 'Downloads', 'Music', 'Pictures', 'Videos'):
    path = profile / name
    if not os.path.lexists(path):
        path.symlink_to(Path.home() / ('Movies' if name == 'Videos' else name))
alias = profile / 'My Documents'
if not os.path.lexists(alias):
    alias.symlink_to(profile / 'Documents')
(prefix / 'system.reg').touch()
raise SystemExit(int(os.environ.get('BOOT_EXIT', '0')))
""")
        boot.chmod(0o755)
        return (
            '. ./src/shell/cli/install.sh; wine_binary() { printf "%s" "$TRACKMANIA_MAC_RUNTIME/bin/wine"; }; '
            'wineboot_binary() { printf "%s" "$HOME/fake-wineboot"; }; initialize_prefix'
        )

    def assert_fresh_profile_is_private(self):
        profile = self.prefix / "drive_c/users/player"
        userdata = self.home / "userdata"
        self.assertEqual((profile / "Documents").resolve(), userdata)
        self.assertEqual((profile / "My Documents").resolve(), userdata)
        for name in ("Desktop", "Downloads", "Music", "Pictures", "Videos"):
            self.assertTrue((profile / name).is_dir())
            self.assertFalse((profile / name).is_symlink())
        for name in ("Documents", "Desktop", "Downloads", "Music", "Pictures", "Movies"):
            self.assertEqual((self.home / name / "personal").read_text(), "host " + name)
        self.assertFalse((self.home / "Documents/TmForever").exists())
        self.assertFalse((self.prefix / ".trackmania-mac-initializing").exists())
        self.assertFalse((self.prefix / ".trackmania-mac-profile-baseline").exists())

    def test_fresh_wine_default_links_redirect_without_touching_host_data(self):
        command = self.fresh_wineboot_fixture()
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_fresh_profile_is_private()
        self.assertEqual(
            (self.home / "userdata/TmForever/Config/Default.SystemConfig.Gbx").read_bytes(),
            (self.runtime / "config/Default.SystemConfig.Gbx").read_bytes(),
        )
        self.assertFalse(self.log.exists())

    def test_retry_after_wineboot_preserves_provenance_and_existing_userdata(self):
        command = self.fresh_wineboot_fixture()
        userdata = self.home / "userdata"
        settings = userdata / "TmForever/Config/Default.SystemConfig.Gbx"
        settings.parent.mkdir(parents=True)
        settings.write_text("my settings")
        replay = userdata / "TmForever/replay"
        replay.write_text("my race")
        interrupted = command.replace(
            "; initialize_prefix",
            '; trackmania_mac_python() { for arg in "$@"; do'
            ' if test "$arg" = setup-documents; then return 1; fi; done;'
            'PYTHONPATH="$TRACKMANIA_MAC_PYTHONPATH" "$TRACKMANIA_MAC_PYTHON" "$@"; }; initialize_prefix',
        )
        result = self.shell(interrupted, TRACKMANIA_MAC_USERDATA=str(userdata))
        self.assertNotEqual(result.returncode, 0)
        baseline = self.prefix / ".trackmania-mac-profile-baseline"
        self.assertEqual(json.loads(baseline.read_text())["profiles"], [])
        self.assertTrue((self.prefix / "drive_c/users/player/Documents").is_symlink())
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(userdata))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_fresh_profile_is_private()
        self.assertEqual(settings.read_text(), "my settings")
        self.assertEqual(replay.read_text(), "my race")

    def test_preexisting_host_default_links_are_not_claimed_by_wineboot(self):
        command = self.fresh_wineboot_fixture()
        documents = self.documents_fixture()
        documents.rmdir()
        documents.symlink_to(self.home / "Documents")
        desktop = documents.parent / "Desktop"
        desktop.symlink_to(self.home / "Desktop")
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Back up", result.stderr)
        self.assertEqual(documents.readlink(), self.home / "Documents")
        self.assertEqual(desktop.readlink(), self.home / "Desktop")
        self.assertFalse((self.home / "userdata").exists())

    def test_custom_links_added_during_interruption_are_preserved(self):
        command = self.fresh_wineboot_fixture()
        result = self.shell(
            command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"), BOOT_EXIT="1"
        )
        self.assertNotEqual(result.returncode, 0)
        profile = self.prefix / "drive_c/users/player"
        custom = self.home / "custom"
        custom.mkdir()
        (custom / "personal").write_text("keep")
        (profile / "Documents").unlink()
        (profile / "Documents").symlink_to(custom)
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((profile / "Documents").readlink(), custom)
        self.assertEqual((custom / "personal").read_text(), "keep")
        self.assertFalse((self.home / "userdata").exists())

    def test_fresh_setup_preserves_custom_and_internal_media_links(self):
        command = self.fresh_wineboot_fixture()
        result = self.shell(
            command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"), BOOT_EXIT="1"
        )
        self.assertNotEqual(result.returncode, 0)
        profile = self.prefix / "drive_c/users/player"
        for name, target in (
            ("Desktop", self.home / "custom-desktop"),
            ("Music", self.prefix / "music"),
        ):
            target.mkdir()
            (target / "personal").write_text("keep")
            (profile / name).unlink()
            (profile / name).symlink_to(target)
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"))
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("Desktop", "Music"):
            self.assertTrue((profile / name).is_symlink())
            self.assertEqual((profile / name / "personal").read_text(), "keep")

    def test_preexisting_media_links_survive_with_configured_userdata(self):
        command = self.fresh_wineboot_fixture()
        documents = self.documents_fixture()
        documents.rmdir()
        userdata = self.home / "userdata"
        userdata.mkdir()
        documents.symlink_to(userdata)
        desktop = documents.parent / "Desktop"
        desktop.symlink_to(self.home / "Desktop")
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(userdata))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(desktop.readlink(), self.home / "Desktop")
        self.assertEqual((desktop / "personal").read_text(), "host Desktop")

    def test_fresh_account_home_defaults_can_be_broken_without_opening_targets(self):
        self.prefix.mkdir(parents=True)
        (self.prefix / ".trackmania-mac-prefix").write_text("tmnf:1\n")
        account_home = self.home / "account-home-not-created"
        with mock.patch(
            "trackmania_mac.guard.managed_paths.pwd.getpwuid",
            return_value=mock.Mock(pw_dir=str(account_home)),
        ):
            record_profile_baseline(self.prefix)
        documents = self.documents_fixture()
        documents.rmdir()
        documents.symlink_to(account_home / "Documents")
        (documents.parent / "My Documents").symlink_to("Documents")
        for name in ("Desktop", "Downloads", "Music", "Pictures", "Videos"):
            (documents.parent / name).symlink_to(account_home / name)
        setup_documents(self.prefix, self.home / "userdata")
        self.assertEqual(documents.readlink(), self.home / "userdata")
        self.assertEqual((documents.parent / "My Documents").resolve(), self.home / "userdata")
        for name in ("Desktop", "Downloads", "Music", "Pictures", "Videos"):
            self.assertTrue((documents.parent / name).is_dir())
            self.assertFalse((documents.parent / name).is_symlink())
        self.assertFalse(account_home.exists())

    def test_preexisting_broken_default_link_is_not_authorized_by_baseline(self):
        documents = self.documents_fixture()
        documents.rmdir()
        documents.symlink_to(self.home / "Documents")
        record_profile_baseline(self.prefix)
        with self.assertRaises((ValueError, OSError, RuntimeError)):
            setup_documents(self.prefix, self.home / "userdata")
        self.assertEqual(documents.readlink(), self.home / "Documents")
        self.assertFalse((self.home / "userdata").exists())

    def test_invalid_provenance_cannot_authorize_default_link_replacement(self):
        command = self.fresh_wineboot_fixture()
        result = self.shell(
            command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"), BOOT_EXIT="1"
        )
        self.assertNotEqual(result.returncode, 0)
        baseline = self.prefix / ".trackmania-mac-profile-baseline"
        baseline.write_text("{broken")
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            (self.prefix / "drive_c/users/player/Documents").readlink(), self.home / "Documents"
        )
        self.assertFalse((self.home / "userdata").exists())
        baseline.unlink()
        baseline.symlink_to(self.home / "Documents/personal")
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.home / "Documents/personal").read_text(), "host Documents")

    def test_nonempty_documents_leaves_initialization_incomplete(self):
        documents = self.documents_fixture()
        (documents / "replay").write_text("keep")
        result = self.shell(
            ". ./src/shell/cli/install.sh; wine_binary() { printf /fake; }; "
            "wineboot_binary() { printf /usr/bin/true; }; initialize_prefix",
            TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Back up", result.stderr)
        self.assertTrue((self.prefix / ".trackmania-mac-initializing").exists())
        self.assertFalse((self.home / "userdata").exists())
        self.assertEqual((documents / "replay").read_text(), "keep")

    def test_uninstall_cli_requires_owned_disjoint_paths(self):
        self.prefix.mkdir(parents=True)
        with self.assertRaises(ValueError):
            check_uninstall(self.prefix, self.home / "userdata")
        (self.prefix / ".trackmania-mac-prefix").write_text("tmnf:1\n")
        with self.assertRaises(ValueError):
            check_uninstall(self.prefix, self.prefix / "userdata")
        result = self.shell(
            'PYTHONPATH=src/python python3 -m trackmania_mac.guard.managed_paths uninstall "$TRACKMANIA_MAC_PREFIX" "$HOME/userdata"'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(self.prefix))
        self.assertEqual(result.stderr, "")

    def test_nonempty_documents_preflight_does_not_change_other_profiles(self):
        empty = self.documents_fixture("first")
        documents = self.documents_fixture("second")
        (documents / "personal").write_text("keep")
        with self.assertRaisesRegex(ValueError, "Back up"):
            setup_documents(self.prefix, self.home / "userdata")
        self.assertFalse(empty.is_symlink())
        self.assertFalse((self.home / "userdata").exists())
        self.assertEqual((documents / "personal").read_text(), "keep")

    def test_setup_preserves_outside_documents(self):
        documents = self.documents_fixture()
        documents.rmdir()
        outside = self.home / "personal"
        outside.mkdir()
        documents.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "preserved"):
            setup_documents(self.prefix, self.home / "userdata")
        self.assertEqual(documents.readlink(), outside)
        self.assertFalse((self.home / "userdata").exists())

    def test_documents_link_failure_restores_empty_directory(self):
        documents = self.documents_fixture()
        with mock.patch.object(Path, "symlink_to", side_effect=OSError("fixture failure")):
            with self.assertRaises(OSError):
                setup_documents(self.prefix, self.home / "userdata")
        self.assertTrue(documents.is_dir())
        self.assertFalse(documents.is_symlink())

    def test_initialization_marker_failure_does_not_claim_prefix(self):
        result = self.shell(
            ". ./src/shell/cli/install.sh; wine_binary() { printf /fake; }; "
            "wineboot_binary() { printf /fake; }; touch() { return 1; }; initialize_prefix"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.prefix / ".trackmania-mac-prefix").exists())
        self.assertFalse(self.log.exists())

    def test_ownership_marker_write_failure_rolls_back_initializing_marker(self):
        result = self.shell(
            ". ./src/shell/cli/install.sh; wine_binary() { builtin printf /fake; }; "
            "wineboot_binary() { builtin printf /fake; }; "
            "printf() { return 1; }; initialize_prefix"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.prefix / ".trackmania-mac-prefix").exists())
        self.assertFalse((self.prefix / ".trackmania-mac-initializing").exists())
        self.assertFalse(self.log.exists())

    def test_uninstall_rejects_broken_save_link_in_outside_documents(self):
        documents = self.documents_fixture()
        documents.rmdir()
        outside = self.home / "outside"
        (outside / "TmForever").mkdir(parents=True)
        (outside / "TmForever/Replays").symlink_to(self.home / "missing")
        documents.symlink_to(outside)
        with self.assertRaises((ValueError, OSError, RuntimeError)):
            check_uninstall(self.prefix, self.home / "userdata")
        self.assertTrue((outside / "TmForever/Replays").is_symlink())

    def test_fresh_prefix_creation_writes_ownership_marker_before_wineboot(self):
        command = self.fresh_wineboot_fixture()
        # The fake wineboot reports what it found at the moment Wine would run.
        boot = self.home / "fake-wineboot"
        boot.write_text(
            boot.read_text().replace(
                "(prefix / 'system.reg').touch()",
                "(prefix / 'marker-at-boot').write_text((prefix / '.trackmania-mac-prefix').read_text())\n"
                "(prefix / 'system.reg').touch()",
            )
        )
        result = self.shell(
            command,
            TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"),
            TRACKMANIA_MAC_TITLE="tmnf",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.prefix / ".trackmania-mac-prefix").read_text(), "tmnf:1\n")
        self.assertEqual((self.prefix / "marker-at-boot").read_text(), "tmnf:1\n")
        check_prefix(str(self.prefix))
        self.assertFalse((self.prefix / ".trackmania-mac-initializing").exists())

    def test_nonempty_unmanaged_directory_is_refused_before_wineboot_runs(self):
        command = self.fresh_wineboot_fixture()
        self.prefix.mkdir(parents=True)
        (self.prefix / "personal.txt").write_text("keep")
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Choose an empty prefix or a managed TrackMania Mac installation", result.stderr
        )
        self.assertEqual(sorted(path.name for path in self.prefix.iterdir()), ["personal.txt"])
        self.assertFalse((self.home / "userdata").exists())

    def test_prefix_with_system_reg_but_no_marker_is_refused_untouched(self):
        command = self.fresh_wineboot_fixture()
        self.prefix.mkdir(parents=True)
        (self.prefix / "system.reg").write_text("someone else's registry")
        result = self.shell(command, TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("error:", result.stderr)
        self.assertFalse((self.prefix / ".trackmania-mac-prefix").exists())
        self.assertEqual(sorted(path.name for path in self.prefix.iterdir()), ["system.reg"])
        self.assertEqual((self.prefix / "system.reg").read_text(), "someone else's registry")
        self.assertFalse(self.log.exists())

    def test_failed_wineboot_keeps_retry_marker_without_seeding(self):
        result = self.shell(
            ". ./src/shell/cli/install.sh; wine_binary() { printf /fake; }; "
            "wineboot_binary() { printf /usr/bin/false; }; initialize_prefix",
            TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.prefix / ".trackmania-mac-initializing").is_file())
        self.assertFalse((self.home / "userdata").exists())

    def test_initialized_prefix_keeps_legacy_documents_arrangement(self):
        documents = self.documents_fixture()
        (documents / "personal").write_text("keep")
        (self.prefix / "system.reg").touch()
        result = self.shell(
            ". ./src/shell/cli/install.sh; run_wine() { return 0; }; initialize_prefix",
            TRACKMANIA_MAC_USERDATA=str(self.home / "userdata"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(documents.is_symlink())
        self.assertFalse((self.home / "userdata").exists())

    def test_installer_runtime_flag_is_validated_before_mutation(self):
        for label, arguments, message in (
            ("unknown command", "unsupported", "Unknown installation command"),
            ("bad value", "--runtime=bogus", "Invalid TRACKMANIA_MAC_RUNTIME_SOURCE"),
            (
                "bad spaced value",
                "--runtime bogus directx",
                "Invalid TRACKMANIA_MAC_RUNTIME_SOURCE",
            ),
            ("missing value", "--runtime", "--runtime needs"),
            ("empty value", "--runtime=", "Invalid TRACKMANIA_MAC_RUNTIME_SOURCE"),
            (
                "invalid with help",
                "--runtime=bogus --help",
                "Invalid TRACKMANIA_MAC_RUNTIME_SOURCE",
            ),
            ("twice", "--runtime=build --runtime=auto", "only once"),
            ("flag after command", "setup --runtime=build", "Too many arguments"),
            (
                "unknown command after flag",
                "--runtime=download unsupported",
                "Unknown installation command",
            ),
        ):
            with self.subTest(label):
                result = self.shell("./src/shell/cli/install.sh " + arguments)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.prefix.exists())
                self.assertFalse(self.log.exists())

    def test_installer_runtime_flag_overrides_the_environment(self):
        # The archive conflict is only reported for build, so build came from the flag.
        for arguments in ("--runtime=build setup", "--runtime build setup"):
            with self.subTest(arguments):
                result = self.shell(
                    "./src/shell/cli/install.sh " + arguments,
                    TRACKMANIA_MAC_RUNTIME_SOURCE="download",
                    TRACKMANIA_MAC_RUNTIME_ARCHIVE="/nonexistent",
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "cannot be combined with TRACKMANIA_MAC_RUNTIME_SOURCE=build", result.stderr
                )
        result = self.shell(
            "./src/shell/cli/install.sh unsupported", TRACKMANIA_MAC_RUNTIME_SOURCE=""
        )
        self.assertIn("Invalid TRACKMANIA_MAC_RUNTIME_SOURCE", result.stderr)
        result = self.shell(
            "./src/shell/cli/install.sh --runtime=auto unsupported",
            TRACKMANIA_MAC_RUNTIME_SOURCE="bogus",
        )
        self.assertIn("Unknown installation command", result.stderr)

    def test_installer_help_lists_the_runtime_flag(self):
        result = self.shell("./src/shell/cli/install.sh --help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--runtime=auto|download|build", result.stdout)

    def make_dry_run(self, *arguments):
        return subprocess.run(
            ["make", "-n", *arguments], cwd=ROOT, text=True, capture_output=True, check=False
        )

    def test_makefile_passes_the_runtime_choice_to_install_and_setup(self):
        for target in ("install", "setup"):
            with self.subTest(target):
                result = self.make_dry_run(target, "RUNTIME=build")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("TRACKMANIA_MAC_RUNTIME_SOURCE='build' ./src/shell/", result.stdout)
        with self.subTest("no runtime given"):
            self.assertNotIn("TRACKMANIA_MAC_RUNTIME_SOURCE", self.make_dry_run("install").stdout)
        for value in ("bogus", "auto build", "$(shell id)"):
            with self.subTest(value):
                result = self.make_dry_run("install", "RUNTIME=" + value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("RUNTIME must be", result.stderr)

    def test_app_identity_is_exact_and_preflight_preserves_launcher(self):
        contents = self.home / "apps/TrackMania Nations Forever.app/Contents"
        contents.mkdir(parents=True)
        plist = contents / "Info.plist"
        original = (
            '<?xml version="1.0"?><plist version="1.0"><dict>'
            "<key>CFBundleIdentifier</key><string>local-tmnf-launcher</string>"
            "</dict></plist>"
        )
        plist.write_text(original)
        support = self.home / "support/launcher"
        support.mkdir(parents=True)
        (support / ".trackmania-mac-launcher").touch()
        (support / "keep").write_text("installed launcher")
        result = self.shell("./src/shell/cli/trackmania-mac app")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(plist.read_text(), original)
        self.assertEqual((support / "keep").read_text(), "installed launcher")

    def test_app_destinations_cannot_alias_or_overlap(self):
        apps = self.home / "apps"
        apps.mkdir()
        alias = self.home / "apps-alias"
        alias.symlink_to(apps, target_is_directory=True)
        app = apps / "Game.app"
        for launcher in (str(app) + "/", str(alias / "Game.app"), str(app / "launcher")):
            with self.subTest(launcher=launcher):
                result = self.shell(
                    "./src/shell/cli/trackmania-mac app",
                    TRACKMANIA_MAC_APP=str(app),
                    TRACKMANIA_MAC_LAUNCHER=launcher,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("non-overlapping", result.stderr)
                self.assertFalse(app.exists())
