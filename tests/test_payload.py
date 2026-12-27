import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENV = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


class BuildRevisionRecord(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-payload-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        shutil.copytree(ROOT / "src", self.project / "src", ignore=ignore)
        shutil.copytree(ROOT / "config", self.project / "config")
        shutil.copy2(ROOT / "pyproject.toml", self.project / "pyproject.toml")

    def git(self, *arguments):
        return subprocess.run(
            [
                "git",
                "-C",
                str(self.project),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                *arguments,
            ],
            env=ENV,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

    def stage(self, project=None, name="staged", env=ENV, before=""):
        destination = self.root / name
        result = subprocess.run(
            [
                "/bin/bash",
                "-euc",
                before + '. "$1"; stage_launcher_payload "$2" "$3"',
                "fixture",
                str(ROOT / "src/shell/lib/apps/payload.sh"),
                str(project or self.project),
                str(destination),
            ],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return destination / "config/build-revision"

    def bundled_python(self):
        binary = self.project / "python/bin/python3"
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        (binary.parent / "python").symlink_to("python3")

    def assert_python_copied(self, name, mode):
        binary = self.root / name / "python/bin/python3"
        self.assertEqual(binary.read_text(), "#!/bin/sh\n")
        self.assertEqual(binary.stat().st_mode & 0o777, mode)
        self.assertEqual((binary.parent / "python").readlink(), Path("python3"))

    def test_bundled_python_keeps_the_modes_the_umask_allows(self):
        self.bundled_python()
        for umask, mode in (("022", 0o755), ("077", 0o700)):
            with self.subTest(umask=umask):
                self.stage(name=umask, before=f"umask {umask}; ")
                self.assert_python_copied(umask, mode)

    def test_bundled_python_is_copied_where_it_cannot_be_cloned(self):
        # cp -c before macOS 27 fails across volumes after making the folders.
        self.bundled_python()
        cp = self.root / "bin/cp"
        cp.parent.mkdir()
        cp.write_text(
            '#!/bin/sh\nif test "$1" = -cR; then\n'
            '  mkdir -p "$3/python/bin"; ln -s python3 "$3/python/bin/python"; exit 1\n'
            'fi\nexec /bin/cp "$@"\n'
        )
        cp.chmod(0o755)
        env = dict(ENV, PATH=f"{cp.parent}:{ENV['PATH']}")
        self.stage(name="copied", env=env, before="umask 022; ")
        self.assert_python_copied("copied", 0o755)
        self.assertFalse((self.root / "copied/python/python").exists())

    def commit(self):
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def test_clean_and_dirty_trees_record_their_commit(self):
        revision = self.commit()
        self.assertRegex(revision, r"^[0-9a-f]{40}$")
        self.assertEqual(self.stage().read_text(), revision + "\nclean\n")
        (self.project / "pyproject.toml").write_text('[project]\nversion = "9.9.9"\n')
        self.assertEqual(self.stage(name="dirty").read_text(), revision + "\ndirty\n")

    def test_the_staged_hub_runs_without_the_checkout(self):
        # Only some packages ship; a hub import of any other fails here.
        self.commit()
        staged = self.stage().parents[1]
        home = self.root / "home"
        home.mkdir()
        result = subprocess.run(
            [str(staged / "src/shell/cli/trackmania-mac"), "hub", "snapshot"],
            cwd=staged,
            env={**ENV, "HOME": str(home), "TRACKMANIA_MAC_PYTHON": sys.executable},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["titles"])

    def test_game_settings_and_pinned_roots_are_staged(self):
        # install seeds title settings from game-settings.json, and install/authenticode.py
        # finds its root under config/trust, in launchers and the hub.
        self.commit()
        config = self.stage().parent
        self.assertEqual(
            (config / "game-settings.json").read_bytes(),
            (self.project / "config/game-settings.json").read_bytes(),
        )
        staged = config / "trust"
        sources = sorted((ROOT / "config/trust").glob("*.cer"))
        self.assertTrue(sources)
        self.assertEqual(sorted(p.name for p in staged.iterdir()), [p.name for p in sources])
        for source in sources:
            self.assertEqual((staged / source.name).read_bytes(), source.read_bytes())
        again = self.stage(project=staged.parents[1], name="again").parent / "trust"
        self.assertEqual(sorted(p.name for p in again.iterdir()), [p.name for p in sources])

    def test_game_exe_patches_are_staged_for_install(self):
        outside = self.root / "outside"
        (outside / "folder").mkdir(parents=True)
        (outside / "patch.json").write_text("{}")
        (outside / "folder/patch.json").write_text("{}")
        patches = self.project / "config/exe-patches"
        (patches / "tmn-eswc/linked.json").symlink_to(outside / "patch.json")
        (patches / "linked-folder").symlink_to(outside / "folder")
        self.commit()
        staged = self.stage().parent / "exe-patches"
        self.assertFalse((staged / "tmn-eswc/linked.json").exists())
        self.assertFalse((staged / "linked-folder").exists())
        (patches / "tmn-eswc/linked.json").unlink()
        (patches / "linked-folder").unlink()
        sources = sorted(
            path.relative_to(self.project / "config/exe-patches")
            for path in (self.project / "config/exe-patches").rglob("*.json")
        )
        self.assertTrue(sources)
        for relative in sources:
            source = self.project / "config/exe-patches" / relative
            self.assertEqual((staged / relative).read_bytes(), source.read_bytes())

    def test_a_staged_payload_passes_its_record_on(self):
        self.commit()
        first = self.stage()
        again = self.stage(project=first.parents[1], name="again")
        self.assertEqual(again.read_text(), first.read_text())

    def test_a_parent_repository_is_never_consulted(self):
        parent = self.root / "parent"
        parent.mkdir()
        subprocess.run(["git", "-C", str(parent), "init", "-q"], env=ENV, check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(parent),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "x",
            ],
            env=ENV,
            check=True,
            capture_output=True,
        )
        nested = parent / "project"
        shutil.move(str(self.project), str(nested))
        self.assertFalse(self.stage(project=nested).exists())

    def test_a_stale_record_in_a_checkout_is_recomputed(self):
        revision = self.commit()
        (self.project / "config/build-revision").write_text(revision + "\nclean\n")
        # The record itself is untracked, so the tree is dirty and says so.
        self.assertEqual(self.stage().read_text(), revision + "\ndirty\n")
        (self.project / "config/build-revision").write_text("b" * 40 + "\nclean\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "record")
        self.assertEqual(
            self.stage(name="again").read_text(), self.git("rev-parse", "HEAD") + "\nclean\n"
        )

    def test_a_tree_without_git_or_a_pin_records_neither(self):
        record = self.stage()
        self.assertTrue(record.parent.is_dir())
        self.assertFalse(record.exists())
        self.assertFalse((record.parent / "runtime-pin").exists())

    def test_pin_is_copied_with_the_payload_and_restaged_from_it(self):
        (self.project / "config/runtime-pin").write_text("1.2.3 " + "a" * 64 + "\n")
        first = self.stage().parent / "runtime-pin"
        self.assertEqual(first.read_text(), "1.2.3 " + "a" * 64 + "\n")
        second = self.stage(project=first.parent.parent, name="restaged").parent / "runtime-pin"
        self.assertEqual(second.read_text(), first.read_text())

    def test_release_assets_digests_are_copied_and_restaged(self):
        source = self.project / "config/release-assets.sha256"
        source.write_text("a" * 64 + "  trackmania-mac-1.2.3-runtime.tar.xz\n")
        first = self.stage().parent / "release-assets.sha256"
        self.assertEqual(first.read_text(), source.read_text())
        second = self.stage(project=first.parent.parent, name="restaged").parent
        self.assertEqual((second / "release-assets.sha256").read_text(), source.read_text())

    def test_missing_release_assets_means_none_is_staged(self):
        (self.project / "config/release-assets.sha256").unlink()
        self.assertFalse((self.stage().parent / "release-assets.sha256").exists())


class PayloadBytecode(unittest.TestCase):
    """compile_payload_sources, with this interpreter as the payload's Python."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-payload-")
        self.addCleanup(temporary.cleanup)
        self.payload = Path(temporary.name).resolve() / "payload"
        self.package = self.payload / "src/python/fixture"
        self.package.mkdir(parents=True)
        self.source = self.package / "__init__.py"
        self.source.write_text("VALUE = 'first'\n")
        python = self.payload / "python/bin/python3"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        self.cached = self.package / f"__pycache__/__init__.{sys.implementation.cache_tag}.pyc"

    def compile(self, mode="checked-hash"):
        return subprocess.run(
            [
                "/bin/bash",
                "-euc",
                '. "$1"; compile_payload_sources "$2" "$3"',
                "fixture",
                str(ROOT / "src/shell/lib/apps/payload.sh"),
                str(self.payload),
                mode,
            ],
            # A prefix in the environment must not send the files elsewhere.
            env=dict(ENV, PYTHONPYCACHEPREFIX=str(self.payload / "elsewhere")),
            text=True,
            capture_output=True,
            check=False,
        )

    def value(self, *options):
        return subprocess.run(
            [sys.executable, *options, "-c", "import fixture; print(fixture.VALUE)"],
            env=dict(ENV, PYTHONPATH=str(self.package.parent)),
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

    def test_bytecode_records_no_build_path_and_its_mode(self):
        for mode, flags in (("unchecked-hash", 0b01), ("checked-hash", 0b11)):
            with self.subTest(mode=mode):
                shutil.rmtree(self.cached.parent, ignore_errors=True)
                result = self.compile(mode)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                bytecode = self.cached.read_bytes()
                self.assertEqual(int.from_bytes(bytecode[4:8], "little"), flags)
                self.assertNotIn(str(self.payload).encode(), bytecode)
                self.assertFalse((self.payload / "elsewhere").exists())

    def test_an_edited_source_is_never_ignored(self):
        self.assertEqual(self.compile().returncode, 0)
        stamp = self.source.stat()
        # Same size and timestamp: only the source hash can tell them apart.
        self.source.write_text("VALUE = 'other'\n")
        os.utime(self.source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(self.value("-B"), "other")

    def test_a_missing_or_foreign_cache_falls_back_to_the_source(self):
        self.assertEqual(self.value("-B"), "first")
        self.assertEqual(self.compile().returncode, 0)
        self.cached.write_bytes(b"not this Python's bytecode")
        self.assertEqual(self.value("-B"), "first")

    def test_a_source_that_does_not_compile_is_reported(self):
        self.source.write_text("def (\n")
        self.assertNotEqual(self.compile().returncode, 0)


if __name__ == "__main__":
    unittest.main()
