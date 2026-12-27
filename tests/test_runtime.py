import concurrent.futures
import errno
import hashlib
import importlib.util
import io
import lzma
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

from trackmania_mac.install import version as project_version

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "runtime_manifest", ROOT / "src/python/trackmania_mac/install/runtime_manifest.py"
)
runtime_manifest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime_manifest)


class RuntimeInstall(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="trackmania-mac-release-test-", dir="/private/tmp"
        )
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.bundle = self.root / "runtime"
        for directory in (
            "bin",
            "lib/d9vk",
            "lib/wine/i386-windows",
            "lib/wine/x86_64-windows",
            "libexec",
            "config",
            "licenses",
        ):
            (self.bundle / directory).mkdir(parents=True)
        for name in ("wine", "wineserver", "x87sidecar"):
            executable = self.bundle / "bin" / name
            executable.write_text("#!/bin/bash\nexit 0\n")
            executable.chmod(0o755)
        (self.bundle / "bin/wineboot").symlink_to("wine")
        self.version = project_version.read(ROOT)
        (self.bundle / ".trackmania-mac-runtime").write_text(self.version + "\n")
        for name in runtime_manifest.REQUIRED_FILES + ("licenses/fixture.txt",):
            if name == ".trackmania-mac-runtime":
                continue
            path = self.bundle / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        (self.bundle / "lib/wine/current").symlink_to("i386-windows", target_is_directory=True)
        (self.bundle / "bin/wine-link").symlink_to("wine")
        self.write_manifest()
        self.archive = self.root / "runtime.tar.xz"
        self.serve = self.root / "serve"
        self.serve.mkdir()
        self.stub_log = self.root / "stub.log"
        self.destination = self.home / "support with spaces and 'quotes/runtime"
        commands = self.root / "commands"
        commands.mkdir()
        (commands / "python3").symlink_to(sys.executable)
        curl = commands / "curl"
        curl.write_text(
            '#!/bin/bash\nprintf "Unexpected fixture network request\\n" >&2\nexit 97\n'
        )
        curl.chmod(0o755)
        # Deliberately do not inherit HOME, TRACKMANIA_MAC_*, Wine, Python, or shell settings.
        self.env = {
            "HOME": str(self.home),
            "PATH": str(commands) + ":/usr/bin:/bin:/usr/sbin:/sbin",
            "LC_ALL": "C",
            "TMPDIR": str(self.root),
            "PYTHONDONTWRITEBYTECODE": "1",
            "TRACKMANIA_MAC_RUNTIME": str(self.destination),
            "TRACKMANIA_MAC_CACHE": str(self.home / "cache"),
            "TRACKMANIA_MAC_APPS_DIR": str(self.home / "Applications"),
        }
        self.project = self.root / "project"
        (self.project / "src/shell/lib/install").mkdir(parents=True)
        (self.project / "src/python/trackmania_mac/install").mkdir(parents=True)
        (self.project / "src/python/trackmania_mac/guard").mkdir(parents=True)
        for package in (
            "src/python/trackmania_mac",
            "src/python/trackmania_mac/install",
            "src/python/trackmania_mac/guard",
        ):
            (self.project / package / "__init__.py").write_text("")
        shutil.copy2(
            ROOT / "src/shell/lib/install/runtime.sh",
            self.project / "src/shell/lib/install/runtime.sh",
        )
        shutil.copy2(
            ROOT / "src/python/trackmania_mac/install/runtime_manifest.py",
            self.project / "src/python/trackmania_mac/install/runtime_manifest.py",
        )
        shutil.copy2(
            ROOT / "src/python/trackmania_mac/guard/managed_paths.py",
            self.project / "src/python/trackmania_mac/guard/managed_paths.py",
        )
        for module in ("legacy.py", "markers.py"):
            shutil.copy2(
                ROOT / "src/python/trackmania_mac" / module,
                self.project / "src/python/trackmania_mac" / module,
            )

    def write_manifest(self, root=None):
        root = root or self.bundle
        manifest = "".join(
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root)}\n"
            for p in sorted(root.rglob("*"))
            if p.is_file() and not p.is_symlink() and p.name != "SHA256SUMS"
        )
        (root / "SHA256SUMS").write_text(manifest)

    def package(self, extras=()):
        with tarfile.open(self.archive, "w:xz") as tar:
            tar.add(self.bundle, arcname="runtime")
            for member in extras:
                tar.addfile(member, io.BytesIO(b"x" * member.size) if member.isreg() else None)

    def install(
        self,
        checksum=None,
        explicit=True,
        conditional=False,
        umask="022",
        extra_env=None,
        after_source="",
    ):
        env = dict(self.env)
        env.update(extra_env or {})
        if explicit:
            env.update(
                TRACKMANIA_MAC_RUNTIME_ARCHIVE=str(self.archive),
                TRACKMANIA_MAC_RUNTIME_SHA256=checksum
                if checksum is not None
                else hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            )
        return subprocess.run(
            [
                "bash",
                "-euc",
                'umask "$2"; . src/shell/lib/common.sh; TRACKMANIA_MAC_PROJECT_DIR="$1"; '
                '. "$TRACKMANIA_MAC_PROJECT_DIR/src/shell/lib/install/runtime.sh"; '
                + after_source
                + (
                    "if install_wine_runtime; then exit 0; else exit 1; fi"
                    if conditional
                    else "install_wine_runtime"
                ),
                "fixture",
                str(self.project),
                umask,
            ],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def assert_clean(self):
        self.assertEqual(list(self.destination.parent.glob(".runtime-install.*")), [])
        self.assertEqual(list(self.home.rglob("*.partial*")), [])

    def assert_rejected(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse(os.path.lexists(self.destination))
        self.assert_clean()

    def test_verified_archive_installs_and_reuses_identical_runtime(self):
        self.package()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        before = self.destination.stat().st_ino
        self.assertEqual((self.destination / "lib/d9vk/d3d9.dll").read_bytes(), b"fixture")
        self.assertTrue((self.destination / "bin/wine-link").is_symlink())
        self.assertEqual(os.readlink(self.destination / "bin/wineboot"), "wine")
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.destination.stat().st_ino, before)
        self.assertFalse((self.destination / "runtime").exists())
        self.assert_clean()

    def test_wrong_archive_checksum_leaves_no_install(self):
        self.package()
        self.assert_rejected(self.install("0" * 64))

    def test_corrupted_archive_is_rejected_against_the_published_checksum(self):
        self.package()
        published = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        data = bytearray(self.archive.read_bytes())
        data[len(data) // 2] ^= 0xFF
        self.archive.write_bytes(bytes(data))
        result = self.install(published)
        self.assert_rejected(result)
        self.assertIn("SHA-256 mismatch", result.stderr)

    def test_archive_digest_must_be_hex(self):
        self.package()
        for digest in ("g" * 64, "a" * 63, "", "a" * 64 + "\n", "-" * 64):
            with self.subTest(digest=digest):
                self.assert_rejected(self.install(digest))

    def test_uppercase_archive_digest_is_accepted(self):
        self.package()
        result = self.install(hashlib.sha256(self.archive.read_bytes()).hexdigest().upper())
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_changed_member_fails_file_manifest(self):
        (self.bundle / "lib/d9vk/d3d9.dll").write_bytes(b"corrupt")
        self.package()
        self.assert_rejected(self.install())

    def test_required_manifest_entry_cannot_be_omitted(self):
        path = self.bundle / "SHA256SUMS"
        path.write_text(
            "".join(
                line
                for line in path.read_text().splitlines(True)
                if not line.endswith("  lib/wine/x86_64-windows/wineboot.exe\n")
            )
        )
        self.package()
        self.assert_rejected(self.install())

    def test_unlisted_extra_file_is_rejected(self):
        (self.bundle / "extra").write_text("not in manifest")
        self.package()
        self.assert_rejected(self.install())

    def test_missing_listed_file_is_named_missing_with_antivirus_note(self):
        # A quarantined file is listed in SHA256SUMS but absent on disk.
        path = self.bundle / "SHA256SUMS"
        path.write_text(path.read_text() + "0" * 64 + "  lib/wine/i386-windows/quarantined.dll\n")
        with self.assertRaises(ValueError) as caught:
            runtime_manifest.verify_runtime(self.bundle, self.version)
        message = str(caught.exception)
        self.assertIn("missing=['lib/wine/i386-windows/quarantined.dll']", message)
        self.assertIn("unexpected=[]", message)
        self.assertIn("Antivirus or cleaner software may have removed it", message)
        self.package()
        result = self.install()
        self.assert_rejected(result)
        self.assertIn("antivirus software may have removed it", result.stderr)
        self.assertIn("exclude ", result.stderr)
        self.assertIn(" from scanning and install again.", result.stderr)

    def test_extra_unlisted_file_is_named_unexpected_without_antivirus_note(self):
        (self.bundle / "extra").write_text("not in manifest")
        with self.assertRaises(ValueError) as caught:
            runtime_manifest.verify_runtime(self.bundle, self.version)
        message = str(caught.exception)
        self.assertIn("missing=[]", message)
        self.assertIn("unexpected=['extra']", message)
        self.assertNotIn("Antivirus", message)

    def test_missing_and_extra_files_get_no_antivirus_note(self):
        (self.bundle / "extra").write_text("not in manifest")
        path = self.bundle / "SHA256SUMS"
        path.write_text(path.read_text() + "0" * 64 + "  quarantined.dll\n")
        with self.assertRaises(ValueError) as caught:
            runtime_manifest.verify_runtime(self.bundle, self.version)
        message = str(caught.exception)
        self.assertIn("missing=['quarantined.dll']", message)
        self.assertIn("unexpected=['extra']", message)
        self.assertNotIn("Antivirus", message)

    def test_a_missing_required_file_is_refused_even_with_a_complete_manifest(self):
        # End to end for one file; verify_runtime itself is checked for all of them.
        name = "lib/wine/x86_64-windows/wineboot.exe"
        (self.bundle / name).unlink()
        self.write_manifest()
        self.package()
        result = self.install()
        self.assert_rejected(result)
        self.assertIn("Missing required runtime file: " + name, result.stderr)

    def test_verify_runtime_needs_every_required_file(self):
        runtime_manifest.verify_runtime(self.bundle, self.version)
        for name in runtime_manifest.REQUIRED_FILES + runtime_manifest.EXECUTABLES:
            with self.subTest(name=name):
                path = self.bundle / name
                target = os.readlink(path) if path.is_symlink() else None
                content, mode = path.read_bytes(), path.stat().st_mode
                path.unlink()
                try:
                    self.write_manifest()
                    with self.assertRaises(ValueError):
                        runtime_manifest.verify_runtime(self.bundle, self.version)
                finally:
                    if target is not None:
                        path.symlink_to(target)
                    else:
                        path.write_bytes(content)
                        path.chmod(mode)
        self.write_manifest()

    def test_binary_must_be_executable(self):
        (self.bundle / "bin/wineboot").chmod(0o644)
        self.package()
        self.assert_rejected(self.install())

    def test_session_pe_helper_does_not_need_unix_execute_permissions(self):
        helper = self.bundle / "libexec/trackmania-mac-session.exe"
        helper.chmod(0o644)
        self.assertFalse(os.access(helper, os.X_OK))
        self.package()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.destination / "libexec/trackmania-mac-session.exe"
        self.assertEqual(installed.read_bytes(), b"fixture")
        self.assertFalse(os.access(installed, os.X_OK))

    def test_manifest_digest_names_and_duplicates_are_strict(self):
        path = self.bundle / "SHA256SUMS"
        original = path.read_text()
        for manifest in (
            "z" * 64 + original[64:],
            original + original.splitlines(True)[0],
            original + "0" * 64 + "  ../escape\n",
            original + "0" * 64 + "  /absolute\n",
            original + "0" * 64 + "  bin/../wine\n",
            original + "0" * 64 + "  missing\n",
        ):
            with self.subTest(manifest=manifest[-100:]):
                path.write_text(manifest)
                with self.assertRaises(ValueError):
                    runtime_manifest.verify_runtime(self.bundle, self.version)

    def test_shipped_manifest_and_shasum_binary_format_are_accepted(self):
        (self.bundle / "licenses/name with spaces.txt").write_text("fixture")
        self.write_manifest()
        path = self.bundle / "SHA256SUMS"
        path.write_text(
            "".join(
                line[:64].upper() + " *./" + line[66:] for line in path.read_text().splitlines(True)
            )
        )
        self.package()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_archive_refused(self, members):
        """extract_archive raises before it writes anything, whatever the members."""
        self.package(members)
        staging = Path(tempfile.mkdtemp(dir=self.root))
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            runtime_manifest.extract_archive(self.archive, staging, digest)
        self.assertEqual(list(staging.iterdir()), [])
        self.assertFalse((self.root / "escape").exists())

    def test_a_refused_archive_installs_nothing(self):
        # End to end for two members; the tables below call extract_archive directly.
        escaping = tarfile.TarInfo("runtime/../../escape")
        escaping.size = 1
        link = tarfile.TarInfo("runtime/link")
        link.type, link.linkname = tarfile.SYMTYPE, "../../escape"
        dangling = tarfile.TarInfo("runtime/dangling")
        dangling.type, dangling.linkname = tarfile.SYMTYPE, "missing"
        for member in (escaping, link, dangling):
            with self.subTest(name=member.name):
                self.package([member])
                self.assert_rejected(self.install())

    def test_archive_unsafe_members_are_refused(self):
        def named(name, kind=None, link="", size=1):
            member = tarfile.TarInfo(name)
            member.size = size
            if kind is not None:
                member.type, member.linkname, member.size = kind, link, 0
            return member

        for name in (
            "runtime/../../escape",
            "/runtime/escape",
            "../escape",
            "other/file",
            "runtime/./extra",
            "runtime//extra",
            "runtime/extra\nfile",
            "runtime/extra\\file",
            "runtime/bin/wine",
            "runtime/BIN/extra",
        ):
            with self.subTest(name=name):
                self.assert_archive_refused([named(name)])
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
            for target in (
                "/tmp/outside",
                "../../escape",
                "../runtime/bin/wine",
                "runtime/../../escape",
                "bad\nname",
                "bad\\name",
                "missing",
            ):
                if (kind, target) == (tarfile.SYMTYPE, "missing"):
                    continue  # extracts; the runtime check refuses it (see the end to end test)
                with self.subTest(kind=kind, target=target):
                    self.assert_archive_refused([named("runtime/link", kind, target)])
        for kind, name in (
            (tarfile.FIFOTYPE, "runtime/fifo"),
            (tarfile.CHRTYPE, "runtime/device"),
            (tarfile.SYMTYPE, "runtime"),
        ):
            with self.subTest(kind=kind):
                self.assert_archive_refused([named(name, kind, "licenses")])
        for link_target in (str(self.root / "unrelated"), "licenses"):
            with self.subTest(through=link_target):
                self.assert_archive_refused(
                    [
                        named("runtime/link", tarfile.SYMTYPE, link_target),
                        named("runtime/link/keep"),
                    ]
                )

    def assert_extract_fails(self, error, message):
        """extract_archive raises error and leaves staging empty."""
        staging = Path(tempfile.mkdtemp(dir=self.root))
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        with self.assertRaisesRegex(error, message):
            runtime_manifest.extract_archive(self.archive, staging, digest)
        self.assertEqual(list(staging.iterdir()), [])

    def test_xz_archive_is_decompressed_once_and_the_temporary_tar_is_gone(self):
        self.package()
        staging = Path(tempfile.mkdtemp(dir=self.root))
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        with mock.patch.object(runtime_manifest.lzma, "open", wraps=lzma.open) as opened:
            runtime_manifest.extract_archive(self.archive, staging, digest)
        opened.assert_called_once()
        self.assertEqual([path.name for path in staging.iterdir()], ["runtime"])

    def test_damaged_xz_archive_with_a_matching_checksum_is_refused(self):
        self.package()
        data = self.archive.read_bytes()
        middle = len(data) // 2
        for label, damaged in (
            ("truncated", data[:middle]),
            ("corrupt", data[:middle] + bytes(64) + data[middle + 64 :]),
        ):
            with self.subTest(label):
                self.archive.write_bytes(damaged)
                self.assert_extract_fails(ValueError, "Damaged runtime archive")
                result = self.install()
                self.assert_rejected(result)
                self.assertIn("error: Damaged runtime archive", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_archive_that_unpacks_beyond_the_limit_is_refused(self):
        self.package()
        with mock.patch.object(runtime_manifest, "MAX_TAR_BYTES", 1024):
            self.assert_extract_fails(ValueError, "too large")

    def test_interrupted_or_failed_decompression_leaves_staging_empty(self):
        self.package()
        for error in (KeyboardInterrupt("stop"), OSError(errno.ENOSPC, "No space left")):
            with self.subTest(type(error).__name__):
                with mock.patch.object(runtime_manifest.lzma, "open", side_effect=error):
                    self.assert_extract_fails(type(error), str(error.args[-1]))

    def test_internal_hard_links_are_supported(self):
        os.link(self.bundle / "bin/wine", self.bundle / "bin/wine-hardlink")
        self.write_manifest()
        self.package()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.destination / "bin/wine").stat().st_ino,
            (self.destination / "bin/wine-hardlink").stat().st_ino,
        )

    def test_symlink_cycles_are_rejected(self):
        (self.bundle / "cycle-a").symlink_to("cycle-b")
        (self.bundle / "cycle-b").symlink_to("cycle-a")
        self.package()
        self.assert_rejected(self.install())

    def test_symlink_chain_cannot_escape_and_reenter_root(self):
        (self.bundle / "licenses/up").symlink_to("..")
        (self.bundle / "licenses/roundtrip").symlink_to("up/../runtime/bin/wine")
        self.package()
        self.assert_rejected(self.install())

    def test_safe_relative_symlink_chain_is_supported(self):
        (self.bundle / "licenses/wine").symlink_to("../bin/wine-link")
        self.package()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_archive_inaccessible_directories_are_rejected_and_cleaned(self):
        member = tarfile.TarInfo("runtime/inaccessible")
        member.type, member.mode = tarfile.DIRTYPE, 0o000
        self.package([member])
        self.assert_rejected(self.install())

    def test_invalid_archive_does_not_run_probes_in_a_shell_conditional(self):
        (self.bundle / "bin/wine").write_text("#!/bin/bash\nexit 98\n")
        self.package()
        result = self.install(conditional=True)
        self.assert_rejected(result)
        self.assertIn("SHA-256 mismatch", result.stderr)
        self.assertNotIn("probe failed", result.stderr)

    def test_damaged_existing_runtime_is_never_repaired_or_removed(self):
        self.package()
        self.assertEqual(self.install().returncode, 0)
        path = self.destination / "lib/d9vk/d3d9.dll"
        path.write_bytes(b"damaged")
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                self.assertNotEqual(self.install(explicit=explicit).returncode, 0)
                self.assertEqual(path.read_bytes(), b"damaged")
                self.assert_clean()

    def test_different_verified_archive_cannot_replace_runtime(self):
        self.package()
        self.assertEqual(self.install().returncode, 0)
        (self.bundle / "lib/d9vk/d3d9.dll").write_bytes(b"new version")
        self.write_manifest()
        self.package()
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual((self.destination / "lib/d9vk/d3d9.dll").read_bytes(), b"fixture")
        self.assert_clean()

    def test_explicit_archive_detects_changed_internal_link(self):
        self.package()
        self.assertEqual(self.install().returncode, 0)
        path = self.destination / "bin/wine-link"
        path.unlink()
        path.symlink_to("wineserver")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(os.readlink(path), "wineserver")
        self.assert_clean()

    def test_installed_external_link_is_rejected_without_archive(self):
        self.package()
        self.assertEqual(self.install().returncode, 0)
        path = self.destination / "bin/wine-link"
        path.unlink()
        path.symlink_to(self.bundle / "bin/wine")
        self.assertNotEqual(self.install(explicit=False).returncode, 0)
        self.assert_clean()

    def test_existing_nonowned_directory_is_preserved(self):
        self.package()
        self.destination.mkdir(parents=True)
        (self.destination / "keep").write_text("mine")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual((self.destination / "keep").read_text(), "mine")
        self.assert_clean()

    def test_existing_root_symlink_is_rejected(self):
        self.package()
        self.destination.parent.mkdir(parents=True)
        for target in (self.bundle, self.root / "missing"):
            with self.subTest(target=target):
                self.destination.symlink_to(target)
                self.assertNotEqual(self.install().returncode, 0)
                self.assertTrue(self.destination.is_symlink())
                self.assert_clean()
                self.destination.unlink()

    def test_existing_runtime_is_verified_without_archive(self):
        self.package()
        self.assertEqual(self.install().returncode, 0)
        self.archive.unlink()
        result = self.install(explicit=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clean()

    def test_local_build_is_verified_and_copied_with_links(self):
        built = self.project / ".build/release/runtime"
        shutil.copytree(self.bundle, built, symlinks=True)
        result = self.install(explicit=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.destination / "bin/wine-link").is_symlink())
        self.assert_clean()

    def test_local_install_preserves_modes_for_archive_reuse_under_restrictive_umask(self):
        built = self.project / ".build/release/runtime"
        shutil.copytree(self.bundle, built, symlinks=True)
        self.package()
        result = self.install(explicit=False, umask="077")
        self.assertEqual(result.returncode, 0, result.stderr)
        before = self.destination.stat().st_ino
        result = self.install(umask="077")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.destination.stat().st_ino, before)
        self.assertEqual(
            runtime_manifest.verify_runtime(self.destination, self.version),
            runtime_manifest.verify_runtime(self.bundle, self.version),
        )
        self.assert_clean()

    def test_release_checksum_fetch_has_connection_and_stall_timeouts(self):
        curl = self.root / "commands/curl"
        curl.write_text('#!/bin/bash\nprintf "%s\\n" "$@" >"$HOME/curl-arguments"\nexit 97\n')
        self.assert_rejected(
            self.install(explicit=False, extra_env={"TRACKMANIA_MAC_RUNTIME_ALLOW_UNPINNED": "1"})
        )
        arguments = (self.home / "curl-arguments").read_text().splitlines()
        for option, value in (
            ("--connect-timeout", "20"),
            ("--speed-limit", "1024"),
            ("--speed-time", "60"),
        ):
            with self.subTest(option=option):
                self.assertIn(option, arguments)
                self.assertEqual(arguments[arguments.index(option) + 1], value)
        self.assertTrue(arguments[-1].endswith(".tar.xz.sha256"))

    def test_damaged_local_build_is_rejected_without_downloading(self):
        built = self.project / ".build/release/runtime"
        shutil.copytree(self.bundle, built, symlinks=True)
        (built / "lib/d9vk/d3d9.dll").write_bytes(b"damaged")
        self.assert_rejected(self.install(explicit=False))

    def test_unsupported_rosetta_warns_and_installs(self):
        (self.bundle / "bin/x87sidecar").write_text(
            '#!/bin/bash\necho "sidecar $*" >>"$STUB_LOG"\nexit 1\n'
        )
        self.write_manifest()
        self.package()
        result = self.install(extra_env={"STUB_LOG": str(self.stub_log)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("x87 acceleration needs macOS 15.4 or later", result.stderr)
        self.assertEqual(self.stub_log.read_text(), "sidecar --probe\n")
        self.assertTrue((self.destination / "bin/x87sidecar").is_file())

    def test_x87_off_skips_the_sidecar_probe(self):
        (self.bundle / "bin/x87sidecar").write_text(
            '#!/bin/bash\necho "sidecar $*" >>"$STUB_LOG"\nexit 1\n'
        )
        self.write_manifest()
        self.package()
        result = self.install(
            extra_env={"STUB_LOG": str(self.stub_log), "TRACKMANIA_MAC_X87": "off"}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("x87sidecar", result.stderr)
        self.assertFalse(self.stub_log.exists())

    def test_probe_failure_cleans_only_its_own_staging_directory(self):
        (self.bundle / "bin/wine").write_text("#!/bin/bash\nexit 1\n")
        self.write_manifest()
        self.package()
        other = self.destination.parent / ".runtime-install.other"
        other.mkdir(parents=True)
        (other / "keep").write_text("another install")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.destination.parent.glob(".runtime-install.*")), [other])
        self.assertEqual((other / "keep").read_text(), "another install")

    BUILD_STUB = (
        '#!/bin/bash\ntest -z "${BUILD_FAIL:-}" || exit 3\nproject="$(cd "$(dirname "$0")/../../.." && pwd)"\n'
        'echo "build $project path=$(command -v brew || echo nobrew)" >>"$STUB_LOG"\n'
        'rm -rf "$project/.build/release/runtime"; mkdir -p "$project/.build/release"\n'
        'cp -pRP "$FIXTURE_BUNDLE" "$project/.build/release/runtime"\n'
    )

    def source_env(self, mode, **extra):
        curl = self.root / "commands/curl"
        curl.write_text(
            '#!/bin/bash\nout=\nurl=\nwhile test "$#" -gt 0; do\n'
            '  case "$1" in\n'
            '    --output) out="$2"; shift ;;\n'
            "    --retry|--continue-at|--connect-timeout|--speed-limit|--speed-time|--max-filesize) shift ;;\n"
            "    --*) ;;\n"
            '    *) url="$1" ;;\n'
            "  esac\n  shift\ndone\n"
            'echo "curl $url" >>"$STUB_LOG"\n'
            'cp "$SERVE_DIR/$(basename "$url")" "$out" || exit 22\n'
        )
        curl.chmod(0o755)
        env = dict(
            TRACKMANIA_MAC_RUNTIME_SOURCE=mode,
            STUB_LOG=str(self.stub_log),
            SERVE_DIR=str(self.serve),
            FIXTURE_BUNDLE=str(self.bundle),
            STUB_GIT=str(self.root / "git-stub"),
            STUB_BUILD_SCRIPT=str(self.root / "build-stub.sh"),
        )
        env.update(extra)
        return env

    def stub_lines(self):
        return self.stub_log.read_text().splitlines() if self.stub_log.exists() else []

    def serve_runtime(self):
        self.package()
        name = f"trackmania-mac-{self.version}-runtime.tar.xz"
        shutil.copy2(self.archive, self.serve / name)
        (self.serve / (name + ".sha256")).write_text(
            hashlib.sha256(self.archive.read_bytes()).hexdigest() + "  " + name + "\n"
        )

    def test_invalid_runtime_source_is_rejected_before_mutation(self):
        env = self.source_env("bogus")
        self.package()
        result = self.install(extra_env=env, explicit=False)
        self.assert_rejected(result)
        self.assertIn("Invalid TRACKMANIA_MAC_RUNTIME_SOURCE", result.stderr)
        self.assertFalse((self.home / "cache").exists())
        self.assertEqual(self.stub_lines(), [])

    def test_download_mode_ignores_a_local_build(self):
        built = self.project / ".build/release/runtime"
        shutil.copytree(self.bundle, built, symlinks=True)
        (built / "lib/d9vk/d3d9.dll").write_bytes(b"damaged")
        env = self.source_env("download", TRACKMANIA_MAC_RUNTIME_ALLOW_UNPINNED="1")
        self.serve_runtime()
        result = self.install(extra_env=env, explicit=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.stub_lines()), 2)
        self.assertTrue(all("-runtime.tar.xz" in line for line in self.stub_lines()))
        self.assert_clean()

    def write_pin(self, version=None, digest=None, text=None):
        digest = digest or hashlib.sha256(self.archive.read_bytes()).hexdigest()
        (self.project / "config").mkdir(exist_ok=True)
        (self.project / "config/runtime-pin").write_text(
            text if text is not None else f"{version or self.version} {digest}\n"
        )

    def test_matching_pin_supplies_the_expected_checksum_without_warning(self):
        self.serve_runtime()
        self.write_pin(digest=hashlib.sha256(self.archive.read_bytes()).hexdigest().upper())
        result = self.install(extra_env=self.source_env("download"), explicit=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("unpinned", result.stderr)
        self.assertNotIn("pin", result.stderr)
        self.assert_clean()

    def test_pin_that_differs_from_the_release_checksum_is_fatal(self):
        self.serve_runtime()
        self.write_pin(digest="0" * 64)
        result = self.install(extra_env=self.source_env("download"), explicit=False)
        self.assert_rejected(result)
        self.assertIn("differs from the checksum pinned", result.stderr)
        # Only the checksum was fetched; the archive was never downloaded.
        self.assertEqual(len(self.stub_lines()), 1)
        self.assertTrue(self.stub_lines()[0].endswith(".sha256"))

    def test_pin_installs_when_the_release_checksum_is_unreachable(self):
        self.serve_runtime()
        (self.serve / f"trackmania-mac-{self.version}-runtime.tar.xz.sha256").unlink()
        self.write_pin()
        result = self.install(extra_env=self.source_env("download"), explicit=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("unpinned", result.stderr)
        self.assert_clean()

    def test_unpinned_install_needs_the_release_checksum(self):
        self.serve_runtime()
        (self.serve / f"trackmania-mac-{self.version}-runtime.tar.xz.sha256").unlink()
        result = self.install(
            extra_env=self.source_env("download", TRACKMANIA_MAC_RUNTIME_ALLOW_UNPINNED="1"),
            explicit=False,
        )
        self.assert_rejected(result)
        self.assertIn("Cannot download runtime release", result.stderr)

    def write_release_assets(self, digest=None, name=None, extra=""):
        digest = digest or hashlib.sha256(self.archive.read_bytes()).hexdigest()
        name = name or f"trackmania-mac-{self.version}-runtime.tar.xz"
        (self.project / "config").mkdir(exist_ok=True)
        (self.project / "config/release-assets.sha256").write_text(
            "{}  trackmania-mac-{}-source.tar.xz\n{}  {}\n{}".format(
                "1" * 64, self.version, digest, name, extra
            )
        )

    def test_release_assets_entry_wins_over_a_differing_release_checksum(self):
        self.serve_runtime()
        self.write_release_assets(digest="0" * 64)
        result = self.install(extra_env=self.source_env("download"), explicit=False)
        self.assert_rejected(result)
        self.assertIn("differs from the checksum pinned", result.stderr)

    def test_release_assets_entry_installs_without_the_opt_in(self):
        self.serve_runtime()
        self.write_release_assets()
        result = self.install(extra_env=self.source_env("download"), explicit=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("unpinned", result.stderr)
        self.assert_clean()

    def test_runtime_pin_takes_precedence_over_release_assets(self):
        self.serve_runtime()
        self.write_pin(digest="0" * 64)
        self.write_release_assets()
        result = self.install(extra_env=self.source_env("download"), explicit=False)
        self.assert_rejected(result)
        self.assertIn("0" * 64, result.stderr)

    def test_release_assets_entry_must_match_the_archive_name_exactly(self):
        self.serve_runtime()
        self.write_release_assets(name=f"trackmania-mac-{self.version}-runtime.tar.xz.sig")
        result = self.install(extra_env=self.source_env("download"), explicit=False)
        self.assert_rejected(result)
        self.assertIn("No pinned checksum", result.stderr)

    def test_no_pins_and_no_opt_in_refuses_before_any_download(self):
        self.serve_runtime()
        result = self.install(extra_env=self.source_env("download"), explicit=False)
        self.assert_rejected(result)
        self.assertIn("TRACKMANIA_MAC_RUNTIME_ALLOW_UNPINNED=1", result.stderr)
        self.assertEqual(self.stub_lines(), [])

    def test_opt_in_without_a_pin_warns_and_continues(self):
        self.serve_runtime()
        result = self.install(
            extra_env=self.source_env("download", TRACKMANIA_MAC_RUNTIME_ALLOW_UNPINNED="1"),
            explicit=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "warning: The runtime checksum is unpinned and came from the release", result.stderr
        )

    def test_pin_for_another_version_is_ignored_with_a_warning(self):
        self.serve_runtime()
        self.write_pin(version="0.0.0-other", digest="0" * 64)
        result = self.install(
            extra_env=self.source_env("download", TRACKMANIA_MAC_RUNTIME_ALLOW_UNPINNED="1"),
            explicit=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ignoring runtime pin for version 0.0.0-other", result.stderr)
        self.assertIn("unpinned", result.stderr)

    def test_malformed_pin_is_ignored_with_a_warning(self):
        self.serve_runtime()
        self.write_pin(text=f"{self.version} not-a-digest\n")
        result = self.install(
            extra_env=self.source_env("download", TRACKMANIA_MAC_RUNTIME_ALLOW_UNPINNED="1"),
            explicit=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ignoring malformed runtime pin", result.stderr)

    def test_explicit_archive_path_ignores_the_pin(self):
        self.package()
        self.write_pin(digest="0" * 64)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_auto_mode_prefers_a_local_build_without_downloading(self):
        shutil.copytree(self.bundle, self.project / ".build/release/runtime", symlinks=True)
        env = self.source_env("auto")
        result = self.install(extra_env=env, explicit=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.stub_lines(), [])

    def test_explicit_mode_reports_an_already_installed_runtime(self):
        self.package()
        self.assertEqual(self.install().returncode, 0)
        for mode, expected in (
            ("auto", "is installed at"),
            ("download", "already installed at"),
            ("build", "already installed at"),
        ):
            with self.subTest(mode=mode):
                result = self.install(extra_env=self.source_env(mode), explicit=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)
        self.assertEqual(self.stub_lines(), [])

    def test_build_mode_rejects_an_explicit_archive(self):
        env = self.source_env("build")
        self.package()
        self.assert_rejected(self.install(extra_env=env))

    def test_build_in_a_checkout_runs_its_builder_then_installs(self):
        script = self.project / "src/shell/tools/build-runtime.sh"
        script.parent.mkdir(parents=True)
        script.write_text(self.BUILD_STUB)
        result = self.install(extra_env=self.source_env("build"), explicit=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.stub_lines()), 1)
        self.assertIn("build " + str(self.project), self.stub_lines()[0])
        self.assertTrue((self.destination / "bin/wine-link").is_symlink())
        self.assert_clean()

    def test_failed_build_is_not_replaced_by_a_download(self):
        script = self.project / "src/shell/tools/build-runtime.sh"
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/bash\nexit 3\n")
        self.serve_runtime()
        result = self.install(extra_env=self.source_env("build"), explicit=False)
        self.assert_rejected(result)
        self.assertIn("runtime build failed", result.stderr)
        self.assertEqual(self.stub_lines(), [])

    GIT_STUB = r"""#!/bin/bash
dir=.
ALL="$*"
while test "$#" -gt 0; do
  case "$1" in
    -c) shift 2 ;;
    -C) dir="$2"; shift 2 ;;
    *) break ;;
  esac
done
echo "git $* env=$GIT_TERMINAL_PROMPT,$GIT_CONFIG_GLOBAL,$GIT_CONFIG_NOSYSTEM" >>"$STUB_LOG"
echo "argv=$ALL gitdir=${GIT_DIR-unset} params=${GIT_CONFIG_PARAMETERS-unset}" >>"$STUB_LOG.argv"
case "$1" in
  init) mkdir -p "$dir/.git" ;;
  remote) ;;
  fetch) test -z "${FETCH_FAIL:-}" || exit 1 ;;
  checkout)
    mkdir -p "$dir/src/shell/tools"
    cp "$STUB_BUILD_SCRIPT" "$dir/src/shell/tools/build-runtime.sh"
    if test -n "${WRONG_HEAD:-}"; then printf '%s' ffffffffffffffffffffffffffffffffffffffff >"$dir/.git/SHA"
    else printf '%s' "${!#}" >"$dir/.git/SHA"; fi ;;
  rev-parse) cat "$dir/.git/SHA" 2>/dev/null || exit 1 ;;
  status) printf '%s' "${STATUS_OUT:-}" ;;
esac
"""
    REVISION = "a" * 40
    USE_STUB_GIT = 'find_git() { printf %s "$STUB_GIT"; }; '

    def clone_install(self, revision=None, after_source=None, **extra):
        """Build mode in a hub payload: no builder in the project, a stub git and builder."""
        if revision is not None:
            (self.project / "config").mkdir(exist_ok=True)
            (self.project / "config/build-revision").write_text(revision)
        env = self.source_env("build", **extra)
        git = self.root / "git-stub"
        git.write_text(self.GIT_STUB)
        git.chmod(0o755)
        (self.root / "build-stub.sh").write_text(self.BUILD_STUB)
        return self.install(
            extra_env=env,
            explicit=False,
            after_source=self.USE_STUB_GIT if after_source is None else after_source,
        )

    def workspace(self):
        return self.home / "cache/build" / self.REVISION

    def test_hub_build_clones_the_recorded_commit_builds_installs_and_cleans_up(self):
        result = self.clone_install(self.REVISION + "\nclean\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = self.stub_lines()
        self.assertIn(
            "git fetch -q --depth 1 origin " + self.REVISION + " env=0,/dev/null,1", lines
        )
        self.assertTrue(any(line.startswith("build " + str(self.workspace())) for line in lines))
        self.assertTrue((self.destination / "bin/wine-link").is_symlink())
        self.assertFalse(self.workspace().exists())
        self.assertEqual(list((self.home / "cache/build").iterdir()), [])
        self.assertFalse((self.project / ".build").exists())
        self.assert_clean()

    def test_failed_hub_build_keeps_the_workspace_and_a_rerun_resumes(self):
        result = self.clone_install(self.REVISION + "\nclean\n", BUILD_FAIL="1")
        self.assert_rejected(result)
        self.assertIn(str(self.workspace()), result.stderr)
        self.assertTrue(self.workspace().is_dir())
        result = self.clone_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Resuming the build", result.stdout)
        self.assertEqual(sum(line.startswith("git fetch") for line in self.stub_lines()), 1)
        self.assertFalse(self.workspace().exists())

    def test_unusable_build_revision_is_rejected_before_any_fetch(self):
        for label, text, message in (
            ("missing", None, "no build revision"),
            ("short", "abc123\nclean\n", "malformed"),
            ("uppercase", "A" * 40 + "\nclean\n", "malformed"),
            ("no state", self.REVISION + "\n", "malformed"),
            ("extra line", self.REVISION + "\nclean\nmore\n", "malformed"),
            ("dirty", self.REVISION + "\ndirty\n", "uncommitted changes"),
        ):
            with self.subTest(label):
                revision = self.project / "config/build-revision"
                revision.unlink(missing_ok=True)
                result = self.clone_install(text)
                self.assert_rejected(result)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.stub_lines(), [])
                self.assertFalse((self.home / "cache/build").exists())

    def test_existing_workspace_must_be_a_real_directory_at_the_recorded_commit(self):
        other = self.root / "elsewhere"
        other.mkdir()
        wrong = self.workspace()
        wrong.mkdir(parents=True)
        (wrong / ".git").mkdir()
        (wrong / ".git/SHA").write_text("b" * 40)
        result = self.clone_install(self.REVISION + "\nclean\n")
        self.assert_rejected(result)
        self.assertIn("not at commit", result.stderr)
        self.assertTrue((wrong / ".git/SHA").is_file())
        shutil.rmtree(wrong)
        wrong.symlink_to(other)
        result = self.clone_install()
        self.assert_rejected(result)
        self.assertIn("Unexpected build workspace", result.stderr)
        self.assertTrue(wrong.is_symlink())
        self.assertFalse(any(line.startswith(("git fetch", "build")) for line in self.stub_lines()))

    def test_resumed_workspace_must_be_unmodified(self):
        self.workspace().mkdir(parents=True)
        (self.workspace() / ".git").mkdir()
        (self.workspace() / ".git/SHA").write_text(self.REVISION)
        for label, status in (
            ("tracked", " M src/shell/cli/install.sh"),
            ("untracked", "?? stray.c"),
        ):
            with self.subTest(label):
                result = self.clone_install(self.REVISION + "\nclean\n", STATUS_OUT=status)
                self.assert_rejected(result)
                self.assertIn("was modified", result.stderr)
                self.assertTrue(self.workspace().is_dir())
                self.assertFalse(any(line.startswith("build") for line in self.stub_lines()))
                self.stub_log.unlink()

    def test_git_runs_isolated_from_inherited_repository_settings(self):
        env = dict(GIT_DIR="/nonexistent/elsewhere", GIT_CONFIG_PARAMETERS="'core.pager=x'")
        result = self.clone_install(self.REVISION + "\nclean\n", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = Path(str(self.stub_log) + ".argv").read_text().splitlines()
        self.assertTrue(calls)
        for call in calls:
            self.assertIn("-c core.fsmonitor=false -c core.hooksPath=/dev/null", call)
            self.assertIn("-c credential.helper=", call)
            self.assertIn("gitdir=unset params=unset", call)

    def test_stale_clone_directories_are_removed_but_symlinks_are_left(self):
        build = self.home / "cache/build"
        (build / ".clone.crash").mkdir(parents=True)
        (build / ".clone.crash/partial").write_text("x")
        target = self.root / "precious"
        target.mkdir()
        (target / "keep").write_text("x")
        (build / ".clone.link").symlink_to(target)
        result = self.clone_install(self.REVISION + "\nclean\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((build / ".clone.crash").exists())
        self.assertTrue((build / ".clone.link").is_symlink())
        self.assertTrue((target / "keep").is_file())

    def test_wrong_fetched_head_or_failed_fetch_leaves_no_workspace(self):
        for label, extra, message in (
            ("head", dict(WRONG_HEAD="1"), "does not match"),
            ("fetch", dict(FETCH_FAIL="1"), "Was it pushed"),
        ):
            with self.subTest(label):
                result = self.clone_install(self.REVISION + "\nclean\n", **extra)
                self.assert_rejected(result)
                self.assertIn(message, result.stderr)
                self.assertEqual(list((self.home / "cache/build").iterdir()), [])
                self.assertFalse(any(line.startswith("build") for line in self.stub_lines()))
                self.stub_log.unlink()

    def test_hub_build_needs_git_and_a_cache_path_without_spaces(self):
        result = self.clone_install(self.REVISION + "\nclean\n", after_source="find_git() { :; }; ")
        self.assert_rejected(result)
        self.assertIn("git is required", result.stderr)
        result = self.clone_install(TRACKMANIA_MAC_CACHE=str(self.home / "cache dir"))
        self.assert_rejected(result)
        self.assertIn("without spaces", result.stderr)
        self.assertEqual(self.stub_lines(), [])

    def test_build_finds_homebrew_outside_a_minimal_path(self):
        brew = self.root / "homebrew/bin"
        brew.mkdir(parents=True)
        (brew / "brew").write_text("#!/bin/bash\nexit 0\n")
        (brew / "brew").chmod(0o755)
        script = self.project / "src/shell/tools/build-runtime.sh"
        script.parent.mkdir(parents=True)
        script.write_text(self.BUILD_STUB)
        override = 'homebrew_bin_dirs() {{ printf "%s\\n" {} {}; }}; '.format(
            self.root / "missing", brew
        )
        result = self.install(
            extra_env=self.source_env("build"), explicit=False, after_source=override
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("path=" + str(brew / "brew"), self.stub_lines()[0])

    def test_empty_runtime_source_is_invalid_not_auto(self):
        result = self.install(extra_env=self.source_env(""), explicit=False)
        self.assert_rejected(result)
        self.assertIn("Invalid TRACKMANIA_MAC_RUNTIME_SOURCE", result.stderr)

    def test_concurrent_identical_installs_do_not_nest_or_replace(self):
        self.package()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: self.install(), range(4)))
        for result in results:
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.destination / "runtime").exists())
        runtime_manifest.verify_runtime(self.destination, self.version)
        self.assert_clean()

    def test_publication_race_preserves_even_an_empty_destination(self):
        self.destination.parent.mkdir(parents=True)

        def race(path):
            self.destination.mkdir()
            return False

        with mock.patch.object(runtime_manifest.os.path, "lexists", side_effect=race):
            with self.assertRaises(ValueError):
                runtime_manifest.publish_runtime(self.bundle, self.destination, self.version)
        self.assertEqual(list(self.destination.iterdir()), [])
        self.assertTrue((self.bundle / "bin/wine").exists())


if __name__ == "__main__":
    unittest.main()
