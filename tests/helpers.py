"""Helpers shared by tests that wait on files or processes.

Waits here end on a marker (a file, a predicate, an exited process), never on
a fixed sleep, and give up only after hang_guard.SUBPROCESS_TIMEOUT.
"""

from __future__ import annotations

import subprocess
import sys
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hang_guard import SUBPROCESS_TIMEOUT


def wait_for(
    target: Path | Callable[[], Any],
    timeout: float = SUBPROCESS_TIMEOUT,
    interval: float = 0.01,
    what: str | None = None,
    process: subprocess.Popen | None = None,
) -> Any:
    """Wait until TARGET exists (a Path) or returns something truthy (a callable).

    With PROCESS, fail at once if it exits first, showing its output.
    """
    label = what or str(target)
    deadline = time.monotonic() + timeout
    while True:
        value = target.exists() if isinstance(target, Path) else target()
        if value:
            return target if isinstance(target, Path) else value
        if process is not None and process.poll() is not None:
            raise AssertionError(
                f"Process ended while waiting for {label}: {process.communicate()}"
            )
        if time.monotonic() > deadline:
            raise AssertionError(f"Timed out waiting for {label}")
        time.sleep(interval)


def unrelated_sleeper(test_case: unittest.TestCase) -> subprocess.Popen:
    """A process the code under test must never touch; killed when the test ends."""
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(600)"],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def stop() -> None:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=SUBPROCESS_TIMEOUT)

    test_case.addCleanup(stop)
    return process
