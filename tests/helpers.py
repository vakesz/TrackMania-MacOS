"""Helpers shared by tests that wait on files or processes.

Waits here end on a marker (a file, a predicate, an exited process), never on
a fixed sleep, and give up only after hang_guard.SUBPROCESS_TIMEOUT.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hang_guard import SUBPROCESS_TIMEOUT
from trackmania_mac.install import system_config

ROOT = Path(__file__).resolve().parents[1]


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


def scratch_checkout(project: Path) -> Path:
    """A copy of the checkout's code and configuration in the new folder PROJECT."""
    project.mkdir()
    for name in ("src", "config"):
        shutil.copytree(ROOT / name, project / name)
    shutil.copy2(ROOT / "pyproject.toml", project / "pyproject.toml")
    return project


# Synthetic stand-in for a registered key: the shape the launcher writes (23
# characters), never a real key.
FAKE_KEY = "TEST0-FAKE0-KEY00-00000"


def sunrise_config(key: str = FAKE_KEY) -> bytes:
    """A text GBX shaped like the one the Sunrise eXtreme launcher writes.

    Chunk 0x0B005012 is ["", "", key, False, 0]: 16 bytes long when the key is
    empty (before registration) and 39 with a 23-character key. A nested node
    and chunks on both sides make the walk follow the lengths."""
    chunk = system_config._chunk
    tokens = ["b005000", "0", "1", "0"]
    tokens += chunk("b005008", ["en"])
    tokens += chunk("b005009", ["", "", "", "", "", ""])
    tokens += chunk("b005012", ["", "", key, "False", "0"])
    display = chunk("b013001", ["800", "600", "0", "1", "0", "0", "False", "True"])
    tokens += chunk("b005020", ["False"] + display + ["facade01"])
    tokens += chunk("b005031", ["False", "", "", "2350", "0", "False", "", "3", "False"])
    tokens += ["facade01", ""]
    return system_config.TEXT_2006_HEADER + "\r\n".join(tokens).encode("ascii")
