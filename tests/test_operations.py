import contextlib
import errno
import io
import json
import shutil
import fcntl
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from trackmania_mac.app import launch
from trackmania_mac.guard import operation_guard as guard
from trackmania_mac.guard import storage
from hang_guard import SUBPROCESS_TIMEOUT

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "src/python/trackmania_mac/guard/operation_guard.py"


class Operations(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="trackmania-mac-operation-test-", dir="/private/tmp"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.prefix = self.root / "prefix with spaces and 'quotes"
        self.server_root = self.root / "servers"
        self.server_root.mkdir(mode=0o700)
        patch = mock.patch.object(guard, "WINE_SERVER_ROOT", self.server_root)
        patch.start()
        self.addCleanup(patch.stop)
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        self.env.pop(guard.TOKEN, None)
        self.env.pop(guard.APP_TOKEN, None)
        self.home = self.root / "app-home"
        self.home.mkdir()
        self.env["HOME"] = str(self.home)

    def cli(self, *args, env=None, pass_fds=()):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            env=self.env if env is None else env,
            pass_fds=pass_fds,
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
            check=False,
        )

    def stop(self, process):
        if process.poll() is None:
            process.kill()
        process.wait(timeout=SUBPROCESS_TIMEOUT)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()

    def spawn(self, command, **kwargs):
        process = subprocess.Popen(
            command,
            env=self.env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **kwargs,
        )
        self.addCleanup(self.stop, process)
        return process

    def wait_file(self, path, process):
        deadline = time.monotonic() + 5
        while not path.exists():
            if process.poll() is not None:
                self.fail(f"Process exited early: {process.communicate()}")
            if time.monotonic() > deadline:
                self.fail(f"Timed out waiting for {path}")
            time.sleep(0.01)

    def server_lock(self, prefix=None):
        prefix = prefix or self.prefix
        prefix.mkdir(parents=True, exist_ok=True)
        path = guard.wine_server_lock(prefix)
        path.parent.parent.mkdir(mode=0o700, exist_ok=True)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_bytes(b"untouched server lock\n")
        path.chmod(0o600)
        return path

    def hold_record_lock(self, path, start=0):
        ready = self.root / "record-ready"
        ready.unlink(missing_ok=True)
        process = self.spawn(
            [
                sys.executable,
                "-c",
                (
                    "import fcntl, os, pathlib, sys; "
                    "fd = os.open(sys.argv[1], os.O_RDWR); "
                    "fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, int(sys.argv[3])); "
                    "pathlib.Path(sys.argv[2]).touch(); sys.stdin.read()"
                ),
                str(path),
                str(ready),
                str(start),
            ],
            stdin=subprocess.PIPE,
        )
        self.wait_file(ready, process)
        return process

    def test_missing_prefix_and_server_lock_are_inactive_without_creation(self):
        guard.check_inactive(self.prefix)
        self.assertFalse(self.prefix.exists())
        self.assertEqual(list(self.server_root.iterdir()), [])
        self.prefix.mkdir()
        guard.check_inactive(self.prefix)
        self.assertEqual(list(self.server_root.iterdir()), [])
        path = self.server_lock()
        path.unlink()
        guard.check_inactive(self.prefix)
        self.assertFalse(path.exists())

    def test_layout_uses_prefix_device_and_inode(self):
        self.prefix.mkdir()
        info = self.prefix.stat()
        with mock.patch.object(guard, "WINE_SERVER_ROOT", Path("/tmp")):
            self.assertEqual(
                guard.wine_server_lock(self.prefix),
                Path(f"/tmp/.wine-{os.getuid()}/server-{info.st_dev:x}-{info.st_ino:x}/lock"),
            )

    def test_record_lock_refuses_only_the_selected_prefix(self):
        path = self.server_lock()
        before = path.read_bytes(), path.stat().st_ino
        holder = self.hold_record_lock(path)
        with self.assertRaisesRegex(ValueError, "Wine is active"):
            guard.check_inactive(self.prefix)
        other = self.root / "other" / self.prefix.name
        self.server_lock(other)
        guard.check_inactive(other)
        self.assertIsNone(holder.poll())
        self.assertEqual((path.read_bytes(), path.stat().st_ino), before)
        holder.communicate("", timeout=SUBPROCESS_TIMEOUT)
        guard.check_inactive(self.prefix)
        self.assertEqual((path.read_bytes(), path.stat().st_ino), before)

    def test_probe_locks_only_byte_zero(self):
        path = self.server_lock()
        holder = self.hold_record_lock(path, start=1)
        guard.check_inactive(self.prefix)
        self.assertIsNone(holder.poll())

    def test_active_prefix_prevents_child_and_releases_operation_fd(self):
        self.hold_record_lock(self.server_lock())
        with mock.patch.object(guard.subprocess, "Popen") as spawn:
            with self.assertRaisesRegex(ValueError, "Wine is active"):
                guard.run(self.prefix, [sys.executable, "-c", "pass"])
            spawn.assert_not_called()
        fd = guard.acquire(self.prefix)
        os.close(fd)

    def test_server_lock_symlink_fifo_and_writable_file_fail_closed(self):
        path = self.server_lock()
        target = self.root / "target"
        target.write_bytes(b"do not overwrite")
        for kind in ("symlink", "fifo", "writable", "directory", "hardlink"):
            with self.subTest(kind=kind):
                path.unlink()
                if kind == "symlink":
                    path.symlink_to(target)
                elif kind == "fifo":
                    os.mkfifo(path)
                elif kind == "directory":
                    path.mkdir()
                elif kind == "hardlink":
                    os.link(target, path)
                else:
                    path.write_bytes(b"unsafe")
                    path.chmod(0o666)
                with self.assertRaises((ValueError, OSError)):
                    guard.check_inactive(self.prefix)
                if kind == "directory":
                    path.rmdir()
                    path.touch()
        self.assertEqual(target.read_bytes(), b"do not overwrite")

    def test_server_directories_cannot_be_symlinks_or_public(self):
        path = self.server_lock()
        for directory in (path.parent, path.parent.parent):
            with self.subTest(directory=directory):
                directory.chmod(0o755)
                with self.assertRaisesRegex(ValueError, "Unsafe lock directory"):
                    guard.check_inactive(self.prefix)
                directory.chmod(0o700)
                moved = directory.with_name(directory.name + "-moved")
                directory.rename(moved)
                directory.symlink_to(moved, target_is_directory=True)
                with self.assertRaises(OSError):
                    guard.check_inactive(self.prefix)
                directory.unlink()
                moved.rename(directory)

    def test_wrong_owner_and_unexpected_record_lock_errors_fail_closed(self):
        self.server_lock()
        with mock.patch.object(guard.os, "getuid", return_value=os.getuid() + 1):
            with self.assertRaisesRegex(ValueError, "Unsafe Wine prefix"):
                guard.check_inactive(self.prefix)
            with self.assertRaises(ValueError):
                guard.acquire(self.prefix)
        with (
            mock.patch.object(guard.fcntl, "lockf", side_effect=OSError(errno.ENOLCK, "no locks")),
            self.assertRaises(OSError),
        ):
            guard.check_inactive(self.prefix)

    def test_operation_lock_is_stable_and_never_truncated(self):
        path = guard.operation_lock_path(self.prefix)
        path.write_bytes(b"preserve this")
        path.chmod(0o600)
        inode = path.stat().st_ino
        for _ in range(2):
            result = self.cli("run", self.prefix, sys.executable, "-c", "pass")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(path.stat().st_ino, inode)
            self.assertEqual(path.read_bytes(), b"preserve this")
        self.assertFalse(self.prefix.exists())

    def test_unsafe_operation_lock_and_parent_are_rejected(self):
        path = guard.operation_lock_path(self.prefix)
        target = self.root / "target"
        target.write_bytes(b"preserve this")
        for kind in ("symlink", "fifo", "writable", "hardlink", "directory"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    path.symlink_to(target)
                elif kind == "fifo":
                    os.mkfifo(path)
                elif kind == "hardlink":
                    os.link(target, path)
                elif kind == "directory":
                    path.mkdir()
                else:
                    path.write_bytes(b"unsafe")
                    path.chmod(0o666)
                result = self.cli("run", self.prefix, sys.executable, "-c", "pass")
                self.assertNotEqual(result.returncode, 0)
                if kind == "directory":
                    path.rmdir()
                else:
                    path.unlink()
        self.root.chmod(0o777)
        try:
            with self.assertRaisesRegex(ValueError, "Unsafe lock directory"):
                guard.acquire(self.prefix)
        finally:
            self.root.chmod(0o700)
        self.assertEqual(target.read_bytes(), b"preserve this")

    def test_concurrent_commands_refuse_busy_prefix_but_allow_other_root(self):
        ready = self.root / "operation-ready"
        first = self.spawn(
            [
                sys.executable,
                str(SCRIPT),
                "run",
                str(self.prefix),
                sys.executable,
                "-c",
                (
                    'import os, pathlib, sys; os.close(int(os.environ.pop("TRACKMANIA_MAC_OPERATION_FD"))); '
                    "pathlib.Path(sys.argv[1]).touch(); sys.stdin.read()"
                ),
                str(ready),
            ],
            stdin=subprocess.PIPE,
        )
        self.wait_file(ready, first)
        result = self.cli("run", self.prefix, sys.executable, "-c", 'print("must not run")')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Another operation", result.stderr)
        self.assertEqual(result.stdout, "")
        other = self.root / "other" / self.prefix.name
        other.parent.mkdir()
        result = self.cli("run", other, sys.executable, "-c", "pass")
        self.assertEqual(result.returncode, 0, result.stderr)
        first.communicate("", timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(first.returncode, 0)
        self.assertEqual(self.cli("run", self.prefix, sys.executable, "-c", "pass").returncode, 0)

    def test_an_earlier_releases_lock_holder_blocks_new_operations(self):
        # A relinked launcher of an earlier release locks only the old name.
        self.prefix.parent.mkdir(parents=True, exist_ok=True)
        path = guard.legacy_operation_lock_path(self.prefix)
        self.assertTrue(path.name.endswith(".tmnf-operation.lock"))
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = self.cli("run", self.prefix, sys.executable, "-c", 'print("must not run")')
        self.assertEqual(result.returncode, guard.EXIT_BUSY, result.stderr)
        self.assertIn("Another operation", result.stderr)
        self.assertEqual(result.stdout, "")
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertEqual(self.cli("run", self.prefix, sys.executable, "-c", "pass").returncode, 0)

    def test_a_new_operation_blocks_an_earlier_releases_lock_and_keeps_it_from_the_child(self):
        ready = self.root / "operation-ready"
        # Like a detached wineserver: a grandchild that outlives the operation with
        # every descriptor the child had, apart from the closed operation token.
        script = (
            "import os, pathlib, subprocess, sys; "
            "os.close(int(os.environ.pop('TRACKMANIA_MAC_OPERATION_FD'))); "
            "fds = [int(n) for n in os.listdir('/dev/fd') if int(n) > 2]; "
            "fds = [fd for fd in fds if os.path.exists('/dev/fd/%d' % fd)]; "
            "subprocess.Popen(['/bin/sleep', '5'], pass_fds=fds, start_new_session=True, "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
            "pathlib.Path(sys.argv[1]).touch(); sys.stdin.read()"
        )
        first = self.spawn(
            [
                sys.executable,
                str(SCRIPT),
                "run",
                str(self.prefix),
                sys.executable,
                "-c",
                script,
                str(ready),
            ],
            stdin=subprocess.PIPE,
        )
        self.wait_file(ready, first)
        fd = os.open(guard.legacy_operation_lock_path(self.prefix), os.O_RDWR)
        try:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        first.communicate("", timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(first.returncode, 0)
        # Released with the operation, not held by anything it started.
        fd = os.open(guard.legacy_operation_lock_path(self.prefix), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def hold_prefix(self):
        ready = self.root / "holder-ready"
        holder = self.spawn(
            [
                sys.executable,
                str(SCRIPT),
                "run",
                str(self.prefix),
                sys.executable,
                "-c",
                (
                    'import os, pathlib, sys; os.close(int(os.environ.pop("TRACKMANIA_MAC_OPERATION_FD"))); '
                    "pathlib.Path(sys.argv[1]).touch(); sys.stdin.read()"
                ),
                str(ready),
            ],
            stdin=subprocess.PIPE,
        )
        self.wait_file(ready, holder)
        return holder

    def wait_env(self, seconds):
        return dict(self.env, TRACKMANIA_MAC_LOCK_WAIT=str(seconds))

    def test_opt_in_wait_succeeds_when_holder_releases_in_window(self):
        holder = self.hold_prefix()
        self.env["TRACKMANIA_MAC_LOCK_WAIT"] = "10"
        waiter = self.spawn(
            [sys.executable, str(SCRIPT), "run", str(self.prefix), sys.executable, "-c", "pass"],
            stdin=subprocess.DEVNULL,
        )
        time.sleep(0.6)
        self.assertIsNone(waiter.poll())
        holder.communicate("", timeout=SUBPROCESS_TIMEOUT)
        out, err = waiter.communicate(timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(waiter.returncode, 0, err)
        self.assertEqual(err.count("Waiting for the previous TrackMania session to finish"), 1)

    def test_opt_in_wait_times_out_with_busy_status(self):
        self.hold_prefix()
        started = time.monotonic()
        result = self.cli(
            "run", self.prefix, sys.executable, "-c", 'print("no")', env=self.wait_env(1)
        )
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertGreaterEqual(time.monotonic() - started, 0.9)
        self.assertIn("Another operation is using prefix", result.stderr)
        self.assertEqual(result.stderr.count("Waiting for the previous"), 1)
        self.assertEqual(result.stdout, "")

    def test_no_wait_without_opt_in_and_zero_means_none(self):
        self.hold_prefix()
        for env in (self.env, self.wait_env(0)):
            started = time.monotonic()
            result = self.cli("run", self.prefix, sys.executable, "-c", "pass", env=env)
            self.assertEqual(result.returncode, 75, result.stderr)
            self.assertLess(time.monotonic() - started, 0.9)
            self.assertNotIn("Waiting for", result.stderr)

    def test_wait_also_covers_active_wine_and_shares_one_budget(self):
        self.hold_record_lock(self.server_lock())
        started = time.monotonic()
        with mock.patch.dict(os.environ, {"TRACKMANIA_MAC_LOCK_WAIT": "1"}):
            with self.assertRaises(guard.Busy):
                guard.run(self.prefix, ["/usr/bin/true"], guard.lock_wait_seconds())
        self.assertGreaterEqual(time.monotonic() - started, 0.9)

    def test_lock_wait_value_is_validated(self):
        for value in ("-1", "301", "1.5", "abc", " 5", "1000", "\u0663"):
            result = self.cli("run", self.prefix, "/usr/bin/true", env=self.wait_env(value))
            self.assertEqual(result.returncode, 1, value)
            self.assertIn(
                "TRACKMANIA_MAC_LOCK_WAIT must be an integer from 0 to 300", result.stderr
            )
        self.assertEqual(guard.lock_wait_seconds({"TRACKMANIA_MAC_LOCK_WAIT": "300"}), 300)
        self.assertEqual(guard.lock_wait_seconds({}), 0)

    def test_nested_shell_held_checks_keep_parent_lock(self):
        result = self.cli(
            "run",
            self.prefix,
            "/bin/bash",
            "-eu",
            "-c",
            '"$1" "$2" held "$3"; "$1" "$2" held "$3"; '
            'if "$1" "$2" run "$3" /usr/bin/true; then exit 99; fi',
            "fixture",
            sys.executable,
            SCRIPT,
            self.prefix,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Another operation", result.stderr)

    def test_app_run_borrows_prefix_fd_without_wine_probe(self):
        fd = guard.acquire(self.prefix)
        self.addCleanup(os.close, fd)
        with (
            mock.patch.dict(os.environ, {guard.TOKEN: str(fd), "HOME": str(self.home)}),
            mock.patch.object(guard, "check_inactive", side_effect=AssertionError("Wine probe")),
        ):
            result = guard.app_run(
                self.prefix, [sys.executable, str(SCRIPT), "app-held", str(self.prefix)]
            )
            self.assertEqual(result, 0)
            self.assertEqual(guard.held(self.prefix), fd)
            with self.assertRaisesRegex(ValueError, "Another operation"):
                guard.acquire(self.prefix)

    def test_app_lock_serializes_prefixes_but_not_other_homes(self):
        ready = self.root / "app-ready"
        first = self.spawn(
            [
                sys.executable,
                str(SCRIPT),
                "run",
                str(self.prefix),
                sys.executable,
                str(SCRIPT),
                "app-run",
                str(self.prefix),
                sys.executable,
                "-c",
                "import pathlib, sys; pathlib.Path(sys.argv[1]).touch(); sys.stdin.read()",
                str(ready),
            ],
            stdin=subprocess.PIPE,
        )
        self.wait_file(ready, first)
        other = self.root / "other-prefix"
        command = (
            "run",
            other,
            sys.executable,
            SCRIPT,
            "app-run",
            other,
            sys.executable,
            "-c",
            'print("mutation")',
        )
        result = self.cli(*command)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Another app installation", result.stderr)
        self.assertEqual(result.stdout, "")
        other_home = self.root / "other-home"
        other_home.mkdir()
        result = self.cli(*command, env=dict(self.env, HOME=str(other_home)))
        self.assertEqual(result.returncode, 0, result.stderr)
        first.communicate("", timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(first.returncode, 0)
        path = self.home / "Library/TrackManiaMacOS/.app-install.lock"
        path.write_bytes(b"keep lock contents")
        inode = path.stat().st_ino
        self.assertEqual(self.cli(*command).returncode, 0)
        self.assertEqual(path.stat().st_ino, inode)
        self.assertEqual(path.read_bytes(), b"keep lock contents")

    def test_app_forged_tokens_and_unsafe_paths_fail_closed(self):
        fd = guard.acquire(self.prefix)
        self.addCleanup(os.close, fd)
        env = dict(self.env, **{guard.TOKEN: str(fd)})
        command = ("app-run", self.prefix, sys.executable, "-c", 'print("mutation")')
        self.assertNotEqual(self.cli(*command).returncode, 0)
        self.assertFalse((self.home / "Library").exists())
        self.assertEqual(self.cli(*command, env=env, pass_fds=(fd,)).returncode, 0)
        path = self.home / "Library/TrackManiaMacOS/.app-install.lock"
        unlocked = os.open(path, os.O_RDWR)
        try:
            result = self.cli(
                "app-held",
                self.prefix,
                env=dict(env, **{guard.APP_TOKEN: str(unlocked)}),
                pass_fds=(fd, unlocked),
            )
            self.assertNotEqual(result.returncode, 0)
        finally:
            os.close(unlocked)
        target = self.root / "app-lock-target"
        target.write_text("untouched")
        for kind in ("symlink", "hardlink", "writable", "fifo"):
            with self.subTest(kind=kind):
                path.unlink()
                if kind == "symlink":
                    path.symlink_to(target)
                elif kind == "hardlink":
                    os.link(target, path)
                elif kind == "fifo":
                    os.mkfifo(path)
                else:
                    path.touch(mode=0o666)
                    path.chmod(0o666)
                result = self.cli(*command, env=env, pass_fds=(fd,))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
        path.unlink()
        for directory in (path.parent, path.parent.parent, self.home / "Library"):
            directory.chmod(0o777)
            result = self.cli(*command, env=env, pass_fds=(fd,))
            self.assertNotEqual(result.returncode, 0)
            directory.chmod(0o700)
            moved = directory.with_name(directory.name + "-moved")
            directory.rename(moved)
            directory.symlink_to(moved, target_is_directory=True)
            result = self.cli(*command, env=env, pass_fds=(fd,))
            self.assertNotEqual(result.returncode, 0)
            directory.unlink()
            moved.rename(directory)
        self.assertEqual(target.read_text(), "untouched")

    def test_interrupted_app_run_releases_only_app_lock(self):
        fd = guard.acquire(self.prefix)
        self.addCleanup(os.close, fd)
        self.env[guard.TOKEN] = str(fd)
        ready = self.root / "app-interrupt-ready"
        process = self.spawn(
            [
                sys.executable,
                str(SCRIPT),
                "app-run",
                str(self.prefix),
                sys.executable,
                "-c",
                "import pathlib, sys, time; pathlib.Path(sys.argv[1]).touch(); time.sleep(60)",
                str(ready),
            ],
            pass_fds=(fd,),
        )
        self.wait_file(ready, process)
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(process.returncode, 143, (stdout, stderr))
        self.assertEqual(self.cli("held", self.prefix, pass_fds=(fd,)).returncode, 0)
        with self.assertRaisesRegex(ValueError, "Another operation"):
            guard.acquire(self.prefix)
        result = self.cli(
            "app-run",
            self.prefix,
            sys.executable,
            str(SCRIPT),
            "app-held",
            self.prefix,
            pass_fds=(fd,),
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_outer_interruption_cleans_nested_app_group(self):
        ready = self.root / "nested-app-ready"
        process = self.spawn(
            [
                sys.executable,
                str(SCRIPT),
                "run",
                str(self.prefix),
                sys.executable,
                str(SCRIPT),
                "app-run",
                str(self.prefix),
                sys.executable,
                "-c",
                "import pathlib, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "pathlib.Path(sys.argv[1]).touch(); time.sleep(60)",
                str(ready),
            ]
        )
        self.wait_file(ready, process)
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(process.returncode, 143, (stdout, stderr))
        result = self.cli(
            "run",
            self.prefix,
            sys.executable,
            SCRIPT,
            "app-run",
            self.prefix,
            sys.executable,
            SCRIPT,
            "app-held",
            self.prefix,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_bad_tokens_are_rejected(self):
        for token in (
            None,
            "",
            "no",
            "-1",
            " 3",
            "3\n",
            "0",
            "1",
            "2",
            "999999",
            "99999999999999999999",
            "\u0663",
        ):
            with self.subTest(token=token):
                env = dict(self.env)
                if token is not None:
                    env[guard.TOKEN] = token
                result = self.cli("held", self.prefix, env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("Traceback", result.stderr)

    def test_token_must_be_locked_matching_open_file_description(self):
        fd = guard.acquire(self.prefix)
        self.addCleanup(os.close, fd)
        other = self.root / "other-prefix"
        self.assertNotEqual(
            self.cli(
                "held", other, env=dict(self.env, **{guard.TOKEN: str(fd)}), pass_fds=(fd,)
            ).returncode,
            0,
        )
        separate = os.open(guard.operation_lock_path(self.prefix), os.O_RDWR)
        try:
            result = self.cli(
                "held",
                self.prefix,
                env=dict(self.env, **{guard.TOKEN: str(separate)}),
                pass_fds=(separate,),
            )
            self.assertNotEqual(result.returncode, 0)
        finally:
            os.close(separate)
        fcntl.flock(fd, fcntl.LOCK_UN)
        result = self.cli(
            "held", self.prefix, env=dict(self.env, **{guard.TOKEN: str(fd)}), pass_fds=(fd,)
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not hold a lock", result.stderr)

    def test_replaced_lock_file_invalidates_token(self):
        fd = guard.acquire(self.prefix)
        try:
            path = guard.operation_lock_path(self.prefix)
            path.rename(path.with_name("old-lock"))
            path.touch(mode=0o600)
            result = self.cli(
                "held", self.prefix, env=dict(self.env, **{guard.TOKEN: str(fd)}), pass_fds=(fd,)
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("identity changed", result.stderr)
        finally:
            os.close(fd)

    def test_held_matches_canonical_path_through_parent_alias(self):
        parent = self.root / "real"
        parent.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(parent, target_is_directory=True)
        prefix = parent / self.prefix.name
        fd = guard.acquire(prefix)
        try:
            result = self.cli(
                "held",
                alias / prefix.name,
                env=dict(self.env, **{guard.TOKEN: str(fd)}),
                pass_fds=(fd,),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                guard.operation_lock_path(alias / prefix.name), guard.operation_lock_path(prefix)
            )
        finally:
            os.close(fd)

    def test_unsafe_prefix_and_cli_arguments_are_rejected(self):
        target = self.root / "target-prefix"
        target.mkdir()
        self.prefix.symlink_to(target, target_is_directory=True)
        for prefix in (self.prefix, "relative", str(self.root) + "/../prefix", "/tmp"):
            with self.subTest(prefix=prefix):
                result = self.cli("run", prefix, sys.executable, "-c", "pass")
                self.assertNotEqual(result.returncode, 0)
        self.assertNotEqual(self.cli("run", target).returncode, 0)
        self.assertNotEqual(self.cli("held", target, "extra").returncode, 0)

    def test_file_disappearing_after_open_fails_closed(self):
        path = self.server_lock()
        original = guard._check_identity

        def disappear(fd, name, dir_fd=None):
            if dir_fd is not None:
                path.rename(path.with_name("moved-lock"))
            return original(fd, name, dir_fd)

        with (
            mock.patch.object(guard, "_check_identity", side_effect=disappear),
            self.assertRaisesRegex(ValueError, "Lock file disappeared"),
        ):
            guard.check_inactive(self.prefix)

    def test_normal_and_signal_exit_status_and_spawn_failure(self):
        for code, expected in [
            ("raise SystemExit(37)", 37),
            ("import os, signal; os.kill(os.getpid(), signal.SIGTERM)", 143),
        ]:
            result = self.cli("run", self.prefix, sys.executable, "-c", code)
            self.assertEqual(result.returncode, expected, result.stderr)
        result = self.cli("run", self.prefix, self.root / "nonexistent-command")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.cli("run", self.prefix, sys.executable, "-c", "pass").returncode, 0)

    def test_interruption_forwards_signal_and_kills_only_own_group(self):
        unrelated = self.spawn([sys.executable, "-c", "import time; time.sleep(60)"])
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signum=signum):
                ready = self.root / f"ready-{signum}"
                received = self.root / f"received-{signum}"
                descendant_ready = self.root / f"descendant-{signum}"
                code = (
                    "import os, pathlib, signal, subprocess, sys, time\n"
                    "def received(sig, frame):\n"
                    "    pathlib.Path(sys.argv[2]).write_text(str(sig))\n"
                    "    if sig == signal.SIGTERM: sys.exit(0)\n"
                    "for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):\n"
                    "    signal.signal(sig, received)\n"
                    'subprocess.Popen([sys.executable, "-c", '
                    '"import pathlib, signal, sys, time; "'
                    '"[signal.signal(s, signal.SIG_IGN) for s in "'
                    '"(signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]; "'
                    '"pathlib.Path(sys.argv[1]).touch(); time.sleep(60)", sys.argv[3]])\n'
                    "pathlib.Path(sys.argv[1]).write_text(str(os.getpgrp()))\n"
                    "time.sleep(60)\n"
                )
                process = self.spawn(
                    [
                        sys.executable,
                        str(SCRIPT),
                        "run",
                        str(self.prefix),
                        sys.executable,
                        "-c",
                        code,
                        str(ready),
                        str(received),
                        str(descendant_ready),
                    ]
                )
                self.wait_file(ready, process)
                self.wait_file(descendant_ready, process)
                pgid = int(ready.read_text())
                self.assertNotEqual(pgid, os.getpgrp())
                started = time.monotonic()
                process.send_signal(signum)
                stdout, stderr = process.communicate(timeout=SUBPROCESS_TIMEOUT)
                self.assertEqual(process.returncode, 128 + signum, (stdout, stderr))
                self.assertLess(time.monotonic() - started, 7)
                self.assertEqual(received.read_text(), str(int(signum)))
                self.assertIsNone(unrelated.poll())
                deadline = time.monotonic() + 3
                while True:
                    try:
                        os.killpg(pgid, 0)
                    except ProcessLookupError:
                        break
                    if time.monotonic() > deadline:
                        self.fail("Guarded process group survived interruption")
                    time.sleep(0.01)
                self.assertEqual(
                    self.cli("run", self.prefix, sys.executable, "-c", "pass").returncode, 0
                )

    def test_interruption_after_graceful_leader_exit_returns_signal_status(self):
        ready = self.root / "graceful-ready"
        received = self.root / "graceful-term"
        code = (
            "import pathlib, signal, sys, time\n"
            "def terminate(sig, frame):\n"
            "    pathlib.Path(sys.argv[2]).touch()\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, terminate)\n"
            "pathlib.Path(sys.argv[1]).touch()\n"
            "time.sleep(60)\n"
        )
        for ignore_sigchld in (False, True):
            with self.subTest(ignore_sigchld=ignore_sigchld):
                ready.unlink(missing_ok=True)
                received.unlink(missing_ok=True)
                command = [
                    sys.executable,
                    str(SCRIPT),
                    "run",
                    str(self.prefix),
                    sys.executable,
                    "-c",
                    code,
                    str(ready),
                    str(received),
                ]
                if ignore_sigchld:
                    command = [
                        sys.executable,
                        "-c",
                        (
                            "import os, signal, sys; "
                            "signal.signal(signal.SIGCHLD, signal.SIG_IGN); "
                            "os.execv(sys.argv[1], sys.argv[1:])"
                        ),
                    ] + command
                process = self.spawn(command)
                self.wait_file(ready, process)
                process.send_signal(signal.SIGTERM)
                stdout, stderr = process.communicate(timeout=SUBPROCESS_TIMEOUT)
                self.assertEqual(process.returncode, 143, (stdout, stderr))
                self.assertTrue(received.exists())
                self.assertEqual(
                    self.cli("run", self.prefix, sys.executable, "-c", "pass").returncode, 0
                )

    def test_sigchld_disposition_is_restored_after_exit_and_spawn_failure(self):
        original = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
        try:
            self.assertEqual(
                guard.run(self.prefix, [sys.executable, "-c", "raise SystemExit(37)"]), 37
            )
            self.assertEqual(signal.getsignal(signal.SIGCHLD), signal.SIG_IGN)
            with self.assertRaises(FileNotFoundError):
                guard.run(self.prefix, [str(self.root / "missing-command")])
            self.assertEqual(signal.getsignal(signal.SIGCHLD), signal.SIG_IGN)
        finally:
            signal.signal(signal.SIGCHLD, original)

    def test_group_permission_error_is_not_ignored_for_live_leader(self):
        process = self.spawn(
            [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
        )
        with (
            mock.patch.object(
                guard.os, "killpg", side_effect=PermissionError(errno.EPERM, "denied")
            ),
            self.assertRaises(PermissionError),
        ):
            guard._signal_group(process.pid, signal.SIGTERM)
        self.assertIsNone(process.poll())

    def test_group_permission_error_uses_nonreaping_exit_observation(self):
        pid = 12345
        exited = select.kevent(pid, filter=select.KQ_FILTER_PROC, fflags=select.KQ_NOTE_EXIT)
        missing = select.kevent(
            pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ERROR, data=errno.ESRCH
        )
        for outcome in ([exited], [missing], ProcessLookupError(errno.ESRCH, "exited")):
            with (
                self.subTest(outcome=outcome),
                mock.patch.object(
                    guard.os, "killpg", side_effect=PermissionError(errno.EPERM, "denied")
                ),
                mock.patch.object(guard.select, "kqueue") as kqueue,
            ):
                queue = kqueue.return_value
                if isinstance(outcome, OSError):
                    queue.control.side_effect = outcome
                else:
                    queue.control.return_value = outcome
                guard._signal_group(pid, signal.SIGKILL)
                changes, max_events, timeout = queue.control.call_args[0]
                self.assertEqual((max_events, timeout), (1, 0))
                self.assertEqual(changes[0].ident, pid)
                self.assertEqual(changes[0].filter, select.KQ_FILTER_PROC)
                self.assertEqual(changes[0].fflags, select.KQ_NOTE_EXIT)
                queue.close.assert_called_once_with()

    def test_shell_closes_fd_before_detached_command(self):
        home = self.root / "home"
        home.mkdir()
        env = {
            "HOME": str(home),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LC_ALL": "C",
            "TMPDIR": str(self.root),
            "PYTHONDONTWRITEBYTECODE": "1",
            "TRACKMANIA_MAC_ROOT": str(home / "game"),
            "TRACKMANIA_MAC_PREFIX": str(self.prefix),
            "TRACKMANIA_MAC_CACHE": str(home / "cache"),
            "TRACKMANIA_MAC_SUPPORT": str(home / "support"),
            "TRACKMANIA_MAC_RUNTIME": str(home / "runtime"),
            "TRACKMANIA_MAC_LAUNCHER": str(home / "launcher"),
            "TRACKMANIA_MAC_USERDATA": str(home / "userdata"),
            "TRACKMANIA_MAC_APPS_DIR": str(home / "Applications"),
            "TRACKMANIA_MAC_APP": str(home / "Applications/TrackMania Nations Forever.app"),
            "TRACKMANIA_MAC_SETTINGS_APP": str(home / "Applications/TrackMania Settings.app"),
            "TRACKMANIA_MAC_D9VK_DLL": str(home / "runtime/lib/d9vk/d3d9.dll"),
            "TRACKMANIA_MAC_SIDECAR": str(home / "runtime/bin/x87sidecar"),
        }
        ready = self.root / "detached-ready"
        release = self.root / "detached-release"
        code = (
            "import os, pathlib, sys, time\n"
            'assert "TRACKMANIA_MAC_OPERATION_FD" not in os.environ\n'
            "try: os.fstat(int(sys.argv[3]))\n"
            "except OSError: pass\n"
            'else: raise AssertionError("operation FD is still open")\n'
            "if os.fork(): sys.exit(0)\n"
            "os.setsid()\n"
            "pathlib.Path(sys.argv[1]).touch()\n"
            # Also stop once the test's temp dir is gone or a minute has passed: the
            # release file can be removed with the dir between two polls, and a
            # detached child must never outlive the test.
            "release = pathlib.Path(sys.argv[2])\n"
            "deadline = time.monotonic() + 60\n"
            "while not release.exists() and release.parent.is_dir()"
            " and time.monotonic() < deadline: time.sleep(0.01)"
        )
        self.addCleanup(release.touch)
        result = self.cli(
            "run",
            self.prefix,
            "/bin/bash",
            "-eu",
            "-c",
            '. "$7"; "$1" "$2" held "$TRACKMANIA_MAC_PREFIX"; '
            'without_operation_lock "$1" -c "$4" "$5" "$6" "$TRACKMANIA_MAC_OPERATION_FD" '
            "</dev/null >/dev/null 2>&1; "
            'while [ ! -f "$5" ]; do sleep 0.01; done',
            "fixture",
            sys.executable,
            SCRIPT,
            self.prefix,
            code,
            ready,
            release,
            ROOT / "src/shell/lib/common.sh",
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(ready.exists())
        self.assertFalse(release.exists())
        result = self.cli("run", self.prefix, sys.executable, "-c", "pass", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        release.touch()


HOLDER = """
import mmap, os, signal, sys, time
if sys.argv[2] in ("ignore", "mapped"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if sys.argv[2] == "mapped":
    # Like a Wine client's view of a wineserver tmpmap file: the server unlinks
    # the file as soon as it creates it, and the client only keeps a mapping.
    fd = os.open(sys.argv[1], os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    os.ftruncate(fd, mmap.PAGESIZE)
    os.unlink(sys.argv[1])
    view = mmap.mmap(fd, mmap.PAGESIZE)
    os.close(fd)
else:
    fd = os.open(sys.argv[1], os.O_RDONLY)
print("ready", flush=True)
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    time.sleep(0.05)
"""


# The session keeper `keep` starts: records what it inherited, writes one line
# of output, then runs until the release file exists.
KEEPER = r"""
import json, os, pathlib, stat, sys, time
lock = os.environ.get("TRACKMANIA_MAC_OPERATION_FD")
log_lock = os.environ.get("TRACKMANIA_MAC_LOG_LOCK_FD")
session_lock = os.environ.get("TRACKMANIA_MAC_SESSION_LOCK_FD")
info = {
    "pid": os.getpid(),
    "sid": os.getsid(0),
    "lock_open": lock is not None and stat.S_ISREG(os.fstat(int(lock)).st_mode),
    "log_lock_open": log_lock is not None and stat.S_ISREG(os.fstat(int(log_lock)).st_mode),
    "session_lock_open": session_lock is not None
    and stat.S_ISREG(os.fstat(int(session_lock)).st_mode),
    "stdin_null": os.fstat(0).st_rdev == os.stat("/dev/null").st_rdev,
}
staging = pathlib.Path(sys.argv[1] + ".tmp")
staging.write_text(json.dumps(info))
staging.replace(sys.argv[1])
print("keeper output", flush=True)
deadline = time.monotonic() + 30
while not os.path.exists(sys.argv[2]) and time.monotonic() < deadline:
    time.sleep(0.02)
"""


class SessionKeeper(unittest.TestCase):
    """busy, wine-active and keep: the probes and hand-over a Connect session uses."""

    # Operations' fixture and helpers, without running its tests a second time.
    cli = Operations.cli
    stop = Operations.stop
    spawn = Operations.spawn
    wait_file = Operations.wait_file
    server_lock = Operations.server_lock
    hold_record_lock = Operations.hold_record_lock

    def setUp(self):
        Operations.setUp(self)  # type: ignore[arg-type]
        self.logs = self.root / "logs"
        self.logs.mkdir(mode=0o700)
        self.log = self.logs / "tm-2020-connect.log"
        self.record = self.root / "session"
        self.info = self.root / "keeper.json"
        self.release = self.root / "release"
        self.addCleanup(self.release.touch)

    def keep(self, *extra_env):
        """Run `keep` under a guarded `run`, as play_connect does; return the result."""
        return self.cli(
            "run",
            self.prefix,
            sys.executable,
            SCRIPT,
            "keep",
            self.prefix,
            self.record,
            self.log,
            sys.executable,
            "-c",
            KEEPER,
            self.info,
            self.release,
        )

    def wait_until(self, condition, what):
        deadline = time.monotonic() + 10
        while not condition():
            if time.monotonic() > deadline:
                self.fail(f"Timed out waiting for {what}")
            time.sleep(0.02)

    def log_lock_free(self):
        fd = os.open(f"{self.log}.lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        finally:
            os.close(fd)
        return True

    def test_busy_reports_a_held_lock_without_creating_one(self):
        self.prefix.mkdir()
        self.assertEqual(self.cli("busy", self.prefix).returncode, guard.EXIT_NO)
        self.assertFalse(guard.operation_lock_path(self.prefix).exists())
        ready = self.root / "holding"
        holder = self.spawn(
            [
                sys.executable,
                str(SCRIPT),
                "run",
                str(self.prefix),
                sys.executable,
                "-c",
                "import pathlib, sys; pathlib.Path(sys.argv[1]).touch(); sys.stdin.read()",
                str(ready),
            ],
            stdin=subprocess.PIPE,
        )
        self.wait_file(ready, holder)
        result = self.cli("busy", self.prefix)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        holder.communicate("", timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(self.cli("busy", self.prefix).returncode, guard.EXIT_NO)
        result = self.cli("busy", self.prefix, "extra")
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not accept a command", result.stderr)

    def test_wine_active_reads_the_wine_server_lock(self):
        self.prefix.mkdir()
        self.assertFalse(guard.wine_active(self.prefix))
        path = self.server_lock()
        self.assertFalse(guard.wine_active(self.prefix))
        holder = self.hold_record_lock(path)
        self.assertTrue(guard.wine_active(self.prefix))
        holder.communicate("", timeout=SUBPROCESS_TIMEOUT)
        self.assertFalse(guard.wine_active(self.prefix))
        # The CLI answers no with EXIT_NO (its own process probes /tmp, where
        # this scratch prefix has no server).
        self.assertEqual(self.cli("wine-active", self.prefix).returncode, guard.EXIT_NO)

    def test_keep_hands_its_locks_to_a_detached_keeper_and_returns(self):
        self.prefix.mkdir()
        old = b"x" * launch.ROTATE_BYTES
        self.log.write_bytes(old)
        self.log.chmod(0o600)
        result = self.keep()
        self.assertEqual(result.returncode, 0, result.stderr)
        # keep returned (and so did the guarded run) while the keeper still runs.
        self.wait_until(self.info.exists, "the keeper to start")
        info = json.loads(self.info.read_text())
        self.addCleanup(_kill_quietly, info["pid"])
        self.assertEqual(self.record.read_text(), f"{info['pid']}\n")
        self.assertEqual(info["sid"], info["pid"])  # its own session
        self.assertTrue(info["lock_open"])
        self.assertTrue(info["log_lock_open"])
        self.assertTrue(info["session_lock_open"])
        self.assertTrue(info["stdin_null"])
        self.assertTrue(guard.busy(self.prefix))
        # The session is alive because the keeper holds the record's lock.
        self.assertTrue(guard.session_lock_held(self.record))
        # The record was staged under a fresh name; nothing of it is left beside it.
        self.assertEqual(
            sorted(path.name for path in self.root.iterdir() if "session" in path.name),
            ["session", "session.lock"],
        )
        self.assertFalse(self.log_lock_free())
        # The full log was rotated before the keeper wrote to a fresh one.
        self.assertEqual(Path(f"{self.log}.1").read_bytes(), old)
        self.wait_until(lambda: b"keeper output" in self.log.read_bytes(), "the keeper's output")
        # A second session cannot take the log, and `clean logs` keeps it.
        self.assertNotEqual(self.keep().returncode, 0)
        reports = []
        storage.clean_logs(self.logs, reports.append)
        self.assertTrue(self.log.exists())
        self.assertIn(f"Kept {self.logs.resolve() / self.log.name} (a game is writing it)", reports)
        self.release.touch()
        self.wait_until(lambda: not guard.busy(self.prefix), "the keeper to let the lock go")
        self.assertTrue(self.log_lock_free())
        self.wait_until(lambda: not guard.session_lock_held(self.record), "the session lock")
        storage.clean_logs(self.logs, reports.append)
        self.assertFalse(self.log.exists())
        self.assertFalse(Path(f"{self.log}.1").exists())

    def test_the_record_is_staged_exclusively_and_never_through_a_link(self):
        target = self.root / "elsewhere"
        target.write_text("theirs")
        # A link at the record itself is replaced, not written through.
        self.record.symlink_to(target)
        guard._write_record(self.record, "123\n")
        self.assertFalse(self.record.is_symlink())
        self.assertEqual(self.record.read_text(), "123\n")
        self.assertEqual(target.read_text(), "theirs")
        # A staging name that is taken (even by a link) is skipped, never opened.
        planted = self.root / ".session.0000000000000000"
        planted.symlink_to(target)
        tokens = iter(["0000000000000000", "1111111111111111"])
        with mock.patch.object(guard.secrets, "token_hex", lambda _: next(tokens)):
            guard._write_record(self.record, "456\n")
        self.assertEqual(self.record.read_text(), "456\n")
        self.assertEqual(target.read_text(), "theirs")
        self.assertTrue(planted.is_symlink())
        self.assertFalse((self.root / ".session.1111111111111111").exists())

    def test_keep_needs_the_inherited_lock_and_a_safe_log_folder(self):
        self.prefix.mkdir()
        result = self.cli("keep", self.prefix, self.record, self.log, "/usr/bin/true")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Invalid TRACKMANIA_MAC_OPERATION_FD", result.stderr)
        self.logs.chmod(0o777)
        try:
            result = self.keep()
        finally:
            self.logs.chmod(0o700)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("owned and writable only by the user", result.stderr)
        self.assertFalse(self.record.exists())
        self.assertFalse(self.info.exists())
        result = self.cli(
            "run", self.prefix, sys.executable, SCRIPT, "keep", self.prefix, self.record
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("keep takes PREFIX RECORD LOG COMMAND", result.stderr)


def _kill_quietly(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


@unittest.skipUnless(
    shutil.which("lsof") or os.path.exists("/usr/sbin/lsof"), "lsof is not available"
)
class Reap(unittest.TestCase):
    setUp = Operations.setUp
    stop = Operations.stop
    spawn = Operations.spawn

    def holder(self, path, mode="term"):
        process = self.spawn([sys.executable, "-c", HOLDER, str(path), mode])
        self.assertEqual(process.stdout.readline().strip(), "ready")
        return process

    def server_dir(self):
        self.prefix.mkdir(parents=True, exist_ok=True)
        directory = guard.wine_server_dir(self.prefix)
        # Wine creates both levels private to the user; reap refuses anything else.
        directory.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        directory.parent.chmod(0o700)
        directory.mkdir(mode=0o700)
        return directory

    def reap(self, grace=0.5):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            count = guard.reap(self.prefix, grace=grace)
        return count, out.getvalue()

    def test_stops_holders_including_one_that_ignores_sigterm(self):
        directory = self.server_dir()
        (directory / "lock").touch()
        polite = self.holder(directory)  # holds the directory itself, like services.exe
        stubborn = self.holder(directory / "lock", "ignore")
        count, output = self.reap()
        self.assertEqual(count, 2)
        self.assertEqual(output, "Stopped 2 Wine processes left behind by the installer.\n")
        self.assertEqual(polite.wait(timeout=SUBPROCESS_TIMEOUT), -signal.SIGTERM)
        self.assertEqual(stubborn.wait(timeout=SUBPROCESS_TIMEOUT), -signal.SIGKILL)

    def test_stops_a_holder_that_only_maps_a_deleted_server_file(self):
        # Installer leftovers hold nothing linked in the server directory, only
        # mappings of tmpmap files that wineserver unlinked on creation.
        directory = self.server_dir()
        orphan = self.holder(directory / "tmpmap-0000beef", "mapped")
        count, _ = self.reap()
        self.assertEqual(count, 1)
        self.assertEqual(orphan.wait(timeout=SUBPROCESS_TIMEOUT), -signal.SIGKILL)

    def test_leaves_unrelated_processes_alone(self):
        directory = self.server_dir()
        other = self.root / "other-dir"
        other.mkdir()
        bystander = self.holder(other)
        victim = self.holder(directory)
        count, _ = self.reap()
        self.assertEqual(count, 1)
        victim.wait(timeout=SUBPROCESS_TIMEOUT)
        self.assertIsNone(bystander.poll())

    def test_refuses_a_server_dir_that_is_not_private_or_is_a_symlink(self):
        # /tmp is shared: another user could plant the path to aim reap at a
        # directory our unrelated processes hold open.
        bystander_dir = self.root / "bystander"
        bystander_dir.mkdir()
        bystander = self.holder(bystander_dir)
        self.prefix.mkdir(parents=True, exist_ok=True)
        directory = guard.wine_server_dir(self.prefix)
        directory.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        directory.parent.chmod(0o700)
        directory.symlink_to(bystander_dir)
        with self.assertRaises(OSError):
            self.reap()
        directory.unlink()
        directory.mkdir(mode=0o700)
        directory.parent.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "Unsafe lock directory"):
            self.reap()
        self.assertIsNone(bystander.poll())

    def test_nothing_to_do_prints_nothing(self):
        self.server_dir()
        self.assertEqual(self.reap(), (0, ""))

    def test_missing_server_dir_is_a_noop(self):
        self.prefix.mkdir()
        self.assertEqual(self.reap(), (0, ""))
        shutil.rmtree(self.prefix)
        self.assertEqual(self.reap(), (0, ""))

    def test_cli_exits_zero(self):
        directory = self.server_dir()
        victim = self.holder(directory)
        env = dict(self.env, TRACKMANIA_MAC_TEST_SERVER_ROOT=str(self.server_root))
        code = (
            "import os,sys;from pathlib import Path;"
            "from trackmania_mac.guard import operation_guard as g;"
            "g.WINE_SERVER_ROOT=Path(os.environ['TRACKMANIA_MAC_TEST_SERVER_ROOT']);"
            "g.INTERRUPT_GRACE=0.5;"
            "sys.exit(g.main(['reap',sys.argv[1]]))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(self.prefix)],
            env=dict(env, PYTHONPATH=str(ROOT / "src/python")),
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Stopped 1 Wine processes", result.stdout)
        victim.wait(timeout=SUBPROCESS_TIMEOUT)


if __name__ == "__main__":
    unittest.main()
