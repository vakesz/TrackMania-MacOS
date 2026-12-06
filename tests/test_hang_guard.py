from __future__ import annotations

import ast
import unittest
from pathlib import Path

from hang_guard import SUBPROCESS_TIMEOUT

TESTS = Path(__file__).resolve().parent
# Calls that start or wait on a real subprocess. Mocks, sockets and futures
# take a timeout too, but those do not run on the shared CI runner's clock.
SUBPROCESS_CALLS = (".run", ".communicate", ".wait", ".check_output", ".check_call", ".call")


def short_limits(name: str, source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source, name)):
        values = []
        if isinstance(node, ast.Call):
            func = ast.unparse(node.func)
            if func.startswith("mock.") or not (
                func.endswith(SUBPROCESS_CALLS) or func in ("run", "self.shell")
            ):
                continue
            values = [k.value for k in node.keywords if k.arg == "timeout"]
        elif isinstance(node, ast.FunctionDef) and not node.name.startswith("_fake"):
            pairs = zip(reversed(node.args.args), reversed(node.args.defaults), strict=False)
            values = [default for arg, default in pairs if arg.arg == "timeout"]
        for value in values:
            if isinstance(value, ast.Constant) and value.value < SUBPROCESS_TIMEOUT:
                found.append((value.lineno, f"{name}:{value.lineno}: timeout={value.value}"))
    return [line for _, line in sorted(found)]


CLOCKS = ("monotonic", "perf_counter", "time.time")
UPPER_BOUNDS = {"assertLess": 0, "assertLessEqual": 0, "assertGreater": 1, "assertGreaterEqual": 1}


def _reads_clock(node: ast.AST) -> bool:
    for part in ast.walk(node):
        if isinstance(part, ast.Call) and ast.unparse(part.func).endswith(CLOCKS):
            return True
        if isinstance(part, ast.Name) and part.id == "elapsed":
            return True
    return False


def wallclock_upper_bounds(name: str, source: str) -> list[str]:
    """Asserts that a measured duration stays under a limit.

    Those fail on an oversubscribed runner although nothing is wrong. Assert on
    a marker, a return code or an order instead. Lower bounds are fine: a real
    wait cannot end early.
    """
    found = []
    for node in ast.walk(ast.parse(source, name)):
        if not isinstance(node, ast.Call):
            continue
        method = ast.unparse(node.func).rsplit(".", 1)[-1]
        if method in UPPER_BOUNDS and len(node.args) > UPPER_BOUNDS[method]:
            if _reads_clock(node.args[UPPER_BOUNDS[method]]):
                found.append(f"{name}:{node.lineno}: {ast.unparse(node)[:60]}")
        elif method in ("assertTrue", "assertFalse") and node.args:
            test = node.args[0]
            if isinstance(test, ast.Compare) and _reads_clock(test):
                found.append(f"{name}:{node.lineno}: {ast.unparse(node)[:60]}")
    return sorted(found)


class HangGuardTests(unittest.TestCase):
    def test_subprocess_limits_use_the_shared_hang_guard(self):
        found = [
            line
            for path in sorted(TESTS.glob("test_*.py"))
            for line in short_limits(path.name, path.read_text())
        ]
        self.assertEqual(
            found,
            [],
            "use hang_guard.SUBPROCESS_TIMEOUT: CI oversubscribes its runner, so a "
            "short literal limit fails healthy commands",
        )

    def test_no_wall_clock_upper_bounds(self):
        found = [
            line
            for path in sorted(TESTS.glob("test_*.py"))
            for line in wallclock_upper_bounds(path.name, path.read_text())
        ]
        self.assertEqual(
            found,
            [],
            "a duration limit fails healthy runs on a loaded runner: wait for a marker "
            "(helpers.wait_for) and assert on results, not on elapsed time",
        )

    def test_detects_clock_upper_bounds_only(self):
        source = (
            "self.assertLess(time.monotonic() - started, 4)\n"
            "self.assertLessEqual(elapsed, 30)\n"
            "self.assertGreater(2, time.perf_counter() - t)\n"
            "self.assertTrue(time.monotonic() - t < 3)\n"
            "self.assertGreaterEqual(time.monotonic() - started, 0.9)\n"
            "self.assertLess(early, settled)\n"
        )
        self.assertEqual(
            [line.split(":")[1] for line in wallclock_upper_bounds("probe.py", source)],
            ["1", "2", "3", "4"],
        )

    def test_detects_short_literals_in_calls_and_defaults(self):
        source = (
            "import subprocess\n"
            "subprocess.run(['true'], timeout=15)\n"
            "def shell(command, timeout=8):\n"
            "    pass\n"
            "mock.call.process.wait(timeout=1)\n"
        )
        self.assertEqual(
            short_limits("probe.py", source), ["probe.py:2: timeout=15", "probe.py:3: timeout=8"]
        )


if __name__ == "__main__":
    unittest.main()
