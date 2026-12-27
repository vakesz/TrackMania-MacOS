import errno
import json
import os
from pathlib import Path
import runpy
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from hang_guard import SUBPROCESS_TIMEOUT


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "src/python/trackmania_mac/probes/probe_runner.py"
# The descendant holds the output pipe open and ignores graceful termination.
TREE = (
    "import subprocess, sys, time; "
    "p = subprocess.Popen([sys.executable, '-c', "
    "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)']); "
    "print(p.pid, flush=True); "
)


class ProbeRunner(unittest.TestCase):
    def test_group_cleanup_precedes_reaping(self):
        main = runpy.run_path(str(RUNNER))["main"]
        killpg, waitpid = os.killpg, os.waitpid
        cleanup = []

        def kill_group(pid, sig):
            cleanup.append(pid)
            return killpg(pid, sig)

        def reap(pid, options):
            self.assertEqual(cleanup, [pid], "leader reaped before group cleanup")
            return waitpid(pid, options)

        for handler in (signal.SIG_DFL, signal.SIG_IGN):
            with self.subTest(sigchld=handler):
                cleanup.clear()
                previous = signal.signal(signal.SIGCHLD, handler)
                try:
                    with (
                        mock.patch.object(
                            sys,
                            "argv",
                            [str(RUNNER), "5", sys.executable, "-c", "raise SystemExit(7)"],
                        ),
                        mock.patch.object(os, "killpg", side_effect=kill_group) as kill,
                        mock.patch.object(os, "waitpid", side_effect=reap) as wait,
                    ):
                        self.assertEqual(main(), 7)
                    kill.assert_called_once_with(cleanup[0], signal.SIGKILL)
                    self.assertTrue(wait.called)
                    self.assertEqual(signal.getsignal(signal.SIGCHLD), handler)
                finally:
                    signal.signal(signal.SIGCHLD, previous)

    def test_exit_before_kqueue_registration_still_cleans_up_before_wait(self):
        main = runpy.run_path(str(RUNNER))["main"]
        calls = mock.Mock()
        calls.process.pid = 12345
        calls.process.wait.return_value = 7
        with (
            mock.patch.object(sys, "argv", [str(RUNNER), "5", "fake-probe"]),
            mock.patch.object(subprocess, "Popen", return_value=calls.process),
            mock.patch.object(select, "kqueue") as kqueue,
            mock.patch.object(os, "killpg", calls.killpg),
        ):
            kqueue.return_value.control.side_effect = ProcessLookupError(errno.ESRCH, "exited")
            self.assertEqual(main(), 7)
        self.assertEqual(
            calls.mock_calls,
            [mock.call.killpg(12345, signal.SIGKILL), mock.call.process.wait(timeout=1)],
        )

    def test_exit_status_output_and_launch_errors(self):
        result = subprocess.run(
            [
                sys.executable,
                str(RUNNER),
                "5",
                sys.executable,
                "-c",
                "import sys; print('probe output'); sys.exit(7)",
            ],
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stdout, "probe output\n")
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, str(RUNNER), "5", directory + "/missing"],
                capture_output=True,
                text=True,
                timeout=SUBPROCESS_TIMEOUT,
            )
        self.assertEqual(result.returncode, 127)
        self.assertIn("cannot run probe", result.stderr)
        for timeout in ("0", "-1", "nan", "inf"):
            with self.subTest(timeout=timeout):
                result = subprocess.run(
                    [sys.executable, str(RUNNER), timeout, sys.executable],
                    capture_output=True,
                    text=True,
                    timeout=SUBPROCESS_TIMEOUT,
                )
                self.assertEqual(result.returncode, 2)

    def test_deadline_kills_descendants_but_not_unrelated_same_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, WINEPREFIX=directory)
            survivor = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"], env=env
            )
            try:
                result = subprocess.run(
                    [
                        sys.executable,
                        str(RUNNER),
                        "1",
                        sys.executable,
                        "-c",
                        TREE + "time.sleep(60)",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=SUBPROCESS_TIMEOUT,
                )
                self.assertEqual(result.returncode, 124)
                self.assertIn("exceeded 1 seconds", result.stderr)
                self.assertTrue(result.stdout.strip().isdigit())
                # communicate() returning also proves the descendant's pipe closed.
                self.assertIsNone(survivor.poll())
            finally:
                survivor.kill()
                survivor.wait(timeout=SUBPROCESS_TIMEOUT)

    def test_success_also_cleans_up_descendants(self):
        result = subprocess.run(
            [sys.executable, str(RUNNER), "5", sys.executable, "-c", TREE],
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.strip().isdigit())

    def test_interruption_cleans_up_descendants(self):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=sig):
                process = subprocess.Popen(
                    [
                        sys.executable,
                        str(RUNNER),
                        "5",
                        sys.executable,
                        "-c",
                        TREE + "time.sleep(60)",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    self.assertTrue(process.stdout.readline().strip().isdigit())
                    process.send_signal(sig)
                    _, error = process.communicate(timeout=SUBPROCESS_TIMEOUT)
                    self.assertEqual(process.returncode, 128 + sig, error)
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.communicate(timeout=SUBPROCESS_TIMEOUT)


class SmokeScripts(unittest.TestCase):
    # A hang guard, not a speed check: one smoke script starts about a hundred
    # short Python processes (stubs and probe runners), which can take well over
    # 15 s on a loaded CI runner running the suite in parallel.
    SCRIPT_TIMEOUT = 120

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="trackmania-mac-probe-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in (
            "src/shell/tools/probes",
            "src/shell/lib",
            "src/python/trackmania_mac/probes",
            "src/python/trackmania_mac/hub",
            "src/python/trackmania_mac/install",
            "config/titles",
            "bin",
            "prefix",
            "home",
            "source/bin",
        ):
            (self.root / name).mkdir(parents=True)
        for script in (ROOT / "src/shell/tools/probes").glob("smoke-*.sh"):
            shutil.copy2(script, self.root / "src/shell/tools/probes" / script.name)
        shutil.copy2(RUNNER, self.root / "src/python/trackmania_mac/probes/probe_runner.py")
        shutil.copy2(
            ROOT / "src/python/trackmania_mac/__init__.py",
            self.root / "src/python/trackmania_mac/__init__.py",
        )
        shutil.copy2(
            ROOT / "src/python/trackmania_mac/probes/__init__.py",
            self.root / "src/python/trackmania_mac/probes/__init__.py",
        )
        # The registry export and the ModLoader layout it includes.
        for module in (
            "legacy.py",
            "hub/__init__.py",
            "hub/registry.py",
            "install/__init__.py",
            "install/modloader.py",
        ):
            shutil.copy2(
                ROOT / "src/python/trackmania_mac" / module,
                self.root / "src/python/trackmania_mac" / module,
            )
        shutil.copy2(ROOT / "config/pins.json", self.root / "config/pins.json")
        shutil.copy2(ROOT / "src/shell/lib/common.sh", self.root / "src/shell/lib/common.sh")
        shutil.copy2(ROOT / "src/shell/lib/titles.sh", self.root / "src/shell/lib/titles.sh")
        shutil.copy2(ROOT / "src/shell/lib/version.sh", self.root / "src/shell/lib/version.sh")
        shutil.copy2(ROOT / "src/shell/lib/legacy.sh", self.root / "src/shell/lib/legacy.sh")
        shutil.copy2(ROOT / "config/titles/tmnf.json", self.root / "config/titles/tmnf.json")
        shutil.copy2(ROOT / "pyproject.toml", self.root / "pyproject.toml")
        (self.root / "prefix/system.reg").touch()
        self.log = self.root / "calls.jsonl"
        stub = self.root / "bin/stub"
        stub.write_text(
            "#!" + sys.executable + "\n"
            "import json, os, sys\n"
            "with open(os.environ['PROBE_LOG'], 'a') as log:\n"
            "    log.write(json.dumps({'name': os.path.basename(sys.argv[0]), "
            "'args': sys.argv[1:], 'prefix': os.getenv('WINEPREFIX'), 'pgid': os.getpgrp(), "
            "'x87': os.getenv('TRACKMANIA_MAC_X87'), 'hook': os.getenv('ROSETTA_X87_PATH'), "
            "'keep_aot': os.getenv('X87_KEEP_AOT'), "
            "'storm_pc24': os.getenv('STORM_PC24'), 'storm_case': os.getenv('STORM_CASE'), "
            "'fma': os.getenv('X87_ENABLE_FMA_CONTRACT'), 'fast_round': os.getenv('X87_FAST_ROUND'), "
            "'ir_disabled': os.getenv('X87_DISABLE_X87_IR'), "
            "'fusions_disabled': os.getenv('X87_DISABLE_ALL_FUSIONS'), "
            "'fpr_limit': os.getenv('X87_FPR_POOL_LIMIT'), 'pc24_runs': os.getenv('X87_PC24_RUNS'), "
            "'error_term': os.getenv('X87_PC24_ERROR_TERM')}) + '\\n')\n"
        )
        stub.chmod(0o755)
        for name in ("wine", "x87sidecar", "i686-w64-mingw32-gcc", "x86_64-w64-mingw32-gcc"):
            (self.root / "bin" / name).symlink_to(stub)
        (self.root / "bin/python3").symlink_to(sys.executable)
        # No inherited installation configuration, live prefix, or Wine binary.
        self.env = {
            "PATH": str(self.root / "bin") + ":/usr/bin:/bin",
            "HOME": str(self.root / "home"),
            "TMPDIR": str(self.root),
            "PROBE_LOG": str(self.log),
            "TRACKMANIA_MAC_ROOT": str(self.root),
            "TRACKMANIA_MAC_PREFIX": str(self.root / "prefix"),
            "TRACKMANIA_MAC_RUNTIME": str(self.root / "absent-runtime"),
            "TRACKMANIA_MAC_WINE": str(self.root / "bin/wine"),
            "TRACKMANIA_MAC_SIDECAR": str(self.root / "bin/x87sidecar"),
            "TRACKMANIA_MAC_X87_SRC": str(self.root / "source"),
            "TRACKMANIA_MAC_X87": "off",
            "TRACKMANIA_MAC_AUDIO": "on",
            "ROSETTA_X87_PATH": "/must-not-use-inherited-hook",
        }

    def test_all_windows_smokes_with_fake_dependencies(self):
        expected = {"audio": 4, "network": 2, "shaders": 12, "sync": 4, "x87": 2}
        for name, calls in expected.items():
            with self.subTest(smoke=name):
                self.log.write_text("")
                result = subprocess.run(
                    [
                        "/bin/bash",
                        str(self.root / "src/shell/tools/probes" / ("smoke-" + name + ".sh")),
                    ],
                    env=self.env,
                    capture_output=True,
                    text=True,
                    timeout=self.SCRIPT_TIMEOUT,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                recorded = [json.loads(line) for line in self.log.read_text().splitlines()]
                wines = [call for call in recorded if call["name"] == "wine"]
                self.assertEqual(len(wines), calls)
                self.assertTrue(
                    all(call["prefix"] == self.env["TRACKMANIA_MAC_PREFIX"] for call in wines)
                )
                self.assertTrue(all(call["pgid"] != os.getpgrp() for call in wines))

    def test_translator_forces_hook_and_reports_source_skip(self):
        self.env["STORM_CASE"] = "must-not-filter-storm"
        for source_present in (False, True):
            with self.subTest(source_present=source_present):
                source = self.root / "source/bin/x87sidecar"
                if source_present:
                    source.symlink_to(self.root / "bin/stub")
                self.log.write_text("")
                result = subprocess.run(
                    ["/bin/bash", str(self.root / "src/shell/tools/probes/smoke-x87sidecar.sh")],
                    env=self.env,
                    capture_output=True,
                    text=True,
                    timeout=self.SCRIPT_TIMEOUT,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual("SKIP: source-only" in result.stdout, not source_present)
                calls = [json.loads(line) for line in self.log.read_text().splitlines()]
                calls, hooks = self.split_hook_runs(calls)
                self.assertEqual(len(hooks), 4)
                probes = [call for call in calls if call["name"] in ("wine", "x87sidecar")]
                self.assertEqual(len(probes), 63 if source_present else 2)
                storms = [
                    call
                    for call in probes
                    if call["args"] and call["args"][-1].endswith("/test_x87_signal_storm")
                ]
                self.assertEqual(len(storms), 6 if source_present else 0)
                # default, general (error-term path off), exact (fast single-precision runs off),
                # direct, unfused, pressure
                for call, settings in zip(
                    storms,
                    [
                        ("0", "0", None, None, None),
                        ("0", "0", None, None, "0"),
                        ("0", "0", None, "0", None),
                        ("1", "0", None, None, None),
                        ("1", "1", None, None, None),
                        ("0", "0", "5", None, None),
                    ],
                    strict=False,
                ):
                    self.assertEqual(call["args"][0], "--cooperative")
                    self.assertEqual(call["storm_pc24"], "1")
                    self.assertIsNone(call["storm_case"])
                    self.assertEqual((call["fma"], call["fast_round"]), ("0", "0"))
                    self.assertEqual(
                        (
                            call["ir_disabled"],
                            call["fusions_disabled"],
                            call["fpr_limit"],
                            call["pc24_runs"],
                            call["error_term"],
                        ),
                        settings,
                    )
                hook = str(source) if source_present else self.env["TRACKMANIA_MAC_SIDECAR"]
                self.assertTrue(
                    all(call["x87"] == "on" and call["hook"] == hook for call in probes)
                )
                self.assertTrue(all(call["pgid"] != os.getpgrp() for call in probes))
                # Saved translations are for Wine only: they would take the x87
                # code of the native probes away from the hook.
                for call in probes:
                    expected = "1" if call["name"] == "wine" else None
                    self.assertEqual(call["keep_aot"], expected)

    @staticmethod
    def split_hook_runs(calls):
        """(other calls, Wine's runs of the program that checks for the x87 hook)."""
        hooks = [
            call for call in calls if call["name"] == "wine" and "/x87-hook-" in call["args"][0]
        ]
        return [call for call in calls if call not in hooks], hooks

    def run_x87_smoke(self, **env):
        self.log.write_text("")
        self.env.pop("ROSETTA_X87_PATH", None)
        self.env.update(env)
        result = subprocess.run(
            ["/bin/bash", str(self.root / "src/shell/tools/probes/smoke-x87.sh")],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=self.SCRIPT_TIMEOUT,
        )
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        others, hooks = self.split_hook_runs(calls)
        return result, [call for call in others if call["name"] == "wine"], hooks

    def test_saved_translations_can_be_turned_off(self):
        result, wines, hooks = self.run_x87_smoke(TRACKMANIA_MAC_X87="on", X87_KEEP_AOT="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call["keep_aot"] for call in wines], ["0", "0"])
        # The hook check is about saved translations, so it always allows them.
        self.assertEqual([call["keep_aot"] for call in hooks], ["1"] * 4)

    def test_hook_check_runs_each_program_twice(self):
        result, _, hooks = self.run_x87_smoke(TRACKMANIA_MAC_X87="on")
        self.assertEqual(result.returncode, 0, result.stderr)
        programs = [call["args"][0] for call in hooks]
        self.assertEqual(programs[0], programs[1])
        self.assertEqual(programs[2], programs[3])
        self.assertEqual(
            [Path(program).name for program in programs[::2]],
            ["x87-hook-i686.exe", "x87-hook-x86_64.exe"],
        )
        self.assertTrue(all(call["hook"] == self.env["TRACKMANIA_MAC_SIDECAR"] for call in hooks))

    def test_unhooked_windows_code_fails_the_smoke(self):
        logged = self.root / "logged/wine"
        logged.parent.mkdir()
        logged.symlink_to(self.root / "bin/stub")
        wine = self.root / "bin/wine"
        wine.unlink()
        # Reports missing hooks in the run PROBE_FAIL_HOOK_RUN counts to.
        wine.write_text(
            f"""#!/bin/bash
"{logged}" "$@"
case "$1" in */x87-hook-*) ;; *) exit 0 ;; esac
runs="$(grep -c '"name": "wine", "args": .*/x87-hook-' "$PROBE_LOG")"
test "$runs" != "$PROBE_FAIL_HOOK_RUN"
"""
        )
        wine.chmod(0o755)
        for run in (1, 2):  # a saved translation shows only in the second run
            with self.subTest(run=run):
                result, _, hooks = self.run_x87_smoke(
                    TRACKMANIA_MAC_X87="on", PROBE_FAIL_HOOK_RUN=str(run)
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ran without x87sidecar", result.stderr)
                self.assertEqual(len(hooks), run)

    def test_hook_check_is_skipped_on_stock_rosetta(self):
        result, wines, hooks = self.run_x87_smoke(TRACKMANIA_MAC_X87="off")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((len(wines), hooks), (2, []))

    def test_missing_compiler_diagnostics_before_wine(self):
        (self.root / "bin/i686-w64-mingw32-gcc").unlink()
        for name in ("audio", "network", "shaders", "sync", "x87"):
            with self.subTest(smoke=name):
                result = subprocess.run(
                    [
                        "/bin/bash",
                        str(self.root / "src/shell/tools/probes" / ("smoke-" + name + ".sh")),
                    ],
                    env=self.env,
                    capture_output=True,
                    text=True,
                    timeout=self.SCRIPT_TIMEOUT,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "Missing i686-w64-mingw32-gcc. Install mingw-w64 to build smoke probes.",
                    result.stderr,
                )
                self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
