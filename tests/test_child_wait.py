"""The wait shared by the session's host processes, and the loops built on it.

Where a wake-up is expected, the safety timeout is raised far above the hang
guard, so a lost event fails the test instead of being hidden by the next check.
"""

import errno
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from trackmania_mac.guard import child_wait
from trackmania_mac.guard import operation_guard as guard
from trackmania_mac.guard.child_wait import ChildWait
from hang_guard import SUBPROCESS_TIMEOUT
from helpers import wait_for

SOURCES = Path(__file__).resolve().parents[1] / "src/python"
SAFETY = 10 * SUBPROCESS_TIMEOUT
# Runs a module's main() with the raised timeout.
DRIVER = f"""
import importlib, sys
from trackmania_mac.guard import child_wait
child_wait.MAX_WAIT = {SAFETY}
sys.exit(importlib.import_module(sys.argv[1]).main(sys.argv[2:]))
"""


def sleeper(seconds=600):
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])


def descriptors():
    return len(os.listdir("/dev/fd"))


class ChildWaitTests(unittest.TestCase):
    def child(self, seconds=600):
        process = sleeper(seconds)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def finishes(self, action):
        """Run ACTION, which must not wait for the raised safety timeout."""
        thread = threading.Thread(target=action, daemon=True)
        thread.start()
        thread.join(SUBPROCESS_TIMEOUT)
        self.assertFalse(thread.is_alive(), "an event was lost")

    def until_ended(self, waiter, process):
        def loop():
            while process.poll() is None:
                waiter.wait()

        self.finishes(loop)

    def test_child_exit_and_kill_end_the_wait(self):
        with mock.patch.object(child_wait, "MAX_WAIT", SAFETY):
            for name, seconds, status in (("exit", 0.3, 0), ("kill", 600, -signal.SIGKILL)):
                with self.subTest(name):
                    process = self.child(seconds)
                    with ChildWait(process.pid) as waiter:
                        if status:
                            process.kill()
                        self.until_ended(waiter, process)
                    self.assertEqual(process.returncode, status)

    def test_child_that_ended_before_the_wait_was_created(self):
        process = self.child(0)
        # Observe the exit without reaping it.
        state = ["/bin/ps", "-o", "stat=", "-p", str(process.pid)]
        wait_for(lambda: subprocess.check_output(state).startswith(b"Z"), what="a zombie")
        with (
            mock.patch.object(child_wait, "MAX_WAIT", SAFETY),
            ChildWait(process.pid) as waiter,
        ):
            self.finishes(waiter.wait)
            self.assertEqual(process.poll(), 0)

    def test_directory_change_before_and_during_the_wait(self):
        with (
            tempfile.TemporaryDirectory() as name,
            mock.patch.object(child_wait, "MAX_WAIT", SAFETY),
        ):
            result = Path(name) / "result"
            with ChildWait(self.child().pid, name) as waiter:
                result.touch()
                self.finishes(waiter.wait)
                writer = subprocess.Popen(
                    [
                        "/bin/sh",
                        "-c",
                        'sleep 0.3; echo new >"$1.tmp"; mv "$1.tmp" "$1"',
                        "-",
                        str(result),
                    ]
                )

                def until_written():
                    while not result.read_text():
                        waiter.wait()

                self.finishes(until_written)
                writer.wait()

    def test_wait_without_an_event_ends_after_the_safety_timeout(self):
        with ChildWait(self.child().pid) as waiter:
            started = time.monotonic()
            waiter.wait()
            self.assertGreaterEqual(time.monotonic() - started, child_wait.MAX_WAIT * 0.9)

    def test_a_limit_shortens_the_wait(self):
        with (
            mock.patch.object(child_wait, "MAX_WAIT", SAFETY),
            ChildWait(self.child().pid) as waiter,
        ):
            for limit in (0.05, 0, -1):
                self.finishes(lambda limit=limit: waiter.wait(limit))

    def test_falls_back_to_short_sleeps_when_the_kernel_queue_fails(self):
        process = self.child(0.3)
        failure = OSError(errno.EMFILE, "Too many open files")
        before = descriptors()
        broken = mock.Mock()
        broken.control.side_effect = failure
        for queue in (mock.Mock(side_effect=failure), mock.Mock(return_value=broken)):
            with mock.patch.object(select, "kqueue", queue), ChildWait(process.pid, "/") as waiter:
                self.until_ended(waiter, process)
        broken.close.assert_called_once_with()
        with ChildWait(self.child().pid, "/nonexistent") as waiter:
            waiter.wait()
        self.assertEqual(descriptors(), before)

    def test_descriptors_are_released_and_never_inherited(self):
        process = self.child()
        before = descriptors()
        for _ in range(200):
            ChildWait(process.pid, "/").close()
        self.assertEqual(descriptors(), before)
        with ChildWait(process.pid, "/") as waiter:
            for fd in (waiter._queue.fileno(), waiter._directory):
                self.assertFalse(os.get_inheritable(fd))
        waiter.close()  # A second close does nothing.

    def test_signal_between_the_check_and_the_wait(self):
        # In its own process: a test worker has other threads that can take the signal.
        code = f"""
import os, signal, subprocess, sys, time
from trackmania_mac.guard import child_wait
child_wait.MAX_WAIT = {SAFETY}
seen = []
for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(signum, lambda number, frame: seen.append(number))
child = subprocess.Popen(["/bin/sleep", "600"])
try:
    with child_wait.ChildWait(child.pid) as waiter:
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            assert signum not in seen
            os.kill(os.getpid(), signum)
            waiter.wait()
            assert signum in seen
finally:
    child.kill()
    child.wait()
"""
        subprocess.run(
            [sys.executable, "-c", code],
            env=dict(os.environ, PYTHONPATH=str(SOURCES)),
            check=True,
            timeout=SUBPROCESS_TIMEOUT,
        )


class LoopTests(unittest.TestCase):
    """The app launcher and the operation guard, each as its own process."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="trackmania-mac-child-wait-", dir="/private/tmp"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.env = dict(
            os.environ,
            HOME=str(self.home),
            PYTHONPATH=str(SOURCES),
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.env.pop(guard.TOKEN, None)
        self.pid = self.root / "pid"

    def start(self, module, body):
        """Run MODULE around a Python child that writes its PID, then runs BODY."""
        self.pid.unlink(missing_ok=True)
        script = self.root / "child"
        script.write_text(
            f"#!{sys.executable}\nimport os, pathlib, signal, sys, time\n"
            "count = pathlib.Path(sys.argv[0]).with_name('signals')\n"
            "def note(*_):\n    with count.open('a') as stream: stream.write('x')\n"
            f"{body.partition('---')[0]}\n"
            "ready = pathlib.Path(sys.argv[0]).with_name('pid')\n"
            "ready.with_suffix('.tmp').write_text(str(os.getpid()))\n"
            "ready.with_suffix('.tmp').rename(ready)\n"
            f"{body.partition('---')[2]}\n"
        )
        script.chmod(0o700)
        arguments = {
            "trackmania_mac.app.launch": [str(script), "play", str(self.home / "logs/play.log")],
            "trackmania_mac.guard.operation_guard": ["run", str(self.root / "prefix"), str(script)],
        }[module]
        process = subprocess.Popen(
            [sys.executable, "-c", DRIVER, module, *arguments],
            env=self.env,
            stdout=subprocess.DEVNULL,
        )
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        wait_for(self.pid, process=process)
        # Let the loop reach its wait; the exit is prompt either way.
        time.sleep(0.3)
        return process, int(self.pid.read_text())

    MODULES = ("trackmania_mac.app.launch", "trackmania_mac.guard.operation_guard")

    def test_child_exit_and_kill_are_seen_at_once(self):
        for module in self.MODULES:
            for signum, status in ((signal.SIGUSR1, 7), (signal.SIGKILL, 137)):
                with self.subTest(module=module, signum=signum):
                    process, child = self.start(
                        module,
                        "signal.signal(signal.SIGUSR1, lambda *_: os._exit(7))---time.sleep(600)",
                    )
                    os.kill(child, signum)
                    self.assertEqual(process.wait(timeout=SUBPROCESS_TIMEOUT), status)

    def test_stop_signals_reach_the_child_at_once(self):
        for module in self.MODULES:
            for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                with self.subTest(module=module, signum=signum):
                    process, child = self.start(
                        module,
                        f"signal.signal({int(signum)}, lambda *_: os._exit(0))---time.sleep(600)",
                    )
                    process.send_signal(signum)
                    self.assertEqual(process.wait(timeout=SUBPROCESS_TIMEOUT), 128 + signum)
                    with self.assertRaises(ProcessLookupError):
                        os.kill(child, 0)

    def test_repeated_signals_are_forwarded_once(self):
        for module in self.MODULES:
            with self.subTest(module=module):
                count = self.root / "signals"
                release = self.root / "release"
                for path in (count, release):
                    path.unlink(missing_ok=True)
                process, _child = self.start(
                    module,
                    "signal.signal(signal.SIGTERM, note); signal.signal(signal.SIGHUP, note)---"
                    "while not count.with_name('release').exists(): time.sleep(0.01)",
                )
                process.send_signal(signal.SIGTERM)
                # Python runs handlers of signals pending together in number order.
                wait_for(count, process=process)
                for _ in range(200):
                    process.send_signal(signal.SIGHUP)
                    time.sleep(0.001)
                release.touch()
                self.assertEqual(process.wait(timeout=SUBPROCESS_TIMEOUT), 143)
                self.assertEqual(count.read_text(), "x")


if __name__ == "__main__":
    unittest.main()
