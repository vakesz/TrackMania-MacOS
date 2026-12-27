"""Runtime TLS checks in disposable prefixes, and their helpers.

Prefixes and HOME directories are always owned scratch directories, never a
caller prefix, and no root is installed in macOS Keychain.
"""

import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from hang_guard import SUBPROCESS_TIMEOUT


ROOT = Path(__file__).resolve().parents[1]
TLS_SERVER = runpy.run_path(str(ROOT / "src/python/trackmania_mac/probes/tls_test_server.py"))


def fixture_environment(runtime, home, prefix):
    # Construct, do not filter, the environment. In particular no inherited Wine
    # overrides, prefix, Rosetta hook, DYLD settings, proxies, or real HOME.
    return {
        "PATH": str(runtime / "bin") + ":/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(home / "tmp"),
        "USER": "trackmania-mac-tls-test",
        "LOGNAME": "trackmania-mac-tls-test",
        "WINEPREFIX": str(prefix),
        "WINESERVER": str(runtime / "bin/wineserver"),
        "WINEARCH": "win64",
        "WINEDEBUG": "-all",
        "WINEDLLOVERRIDES": "mscoree,mshtml=",
    }


def run(command, env, timeout=SUBPROCESS_TIMEOUT):
    # Files avoid inherited pipes keeping communicate() alive after a Wine child
    # exits. Detached processes are stopped by prefix-scoped wineserver cleanup.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", dir=env["HOME"]) as output:
        try:
            result = subprocess.run(
                list(map(str, command)),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                start_new_session=True,
                cwd=env["HOME"],
            )
        except subprocess.TimeoutExpired as error:
            output.seek(0)
            raise AssertionError(
                f"command exceeded {timeout}s: {command}\n{output.read()}"
            ) from error
        output.seek(0)
        return result.returncode, output.read()


def stop_prefix(runtime, env):
    # -k returns 1 when no server is running; -w must succeed before deletion.
    for option, accepted in (("-k", (0, 1)), ("-w", (0,))):
        code, output = run([runtime / "bin/wineserver", option], env)
        if code not in accepted:
            raise AssertionError(f"wineserver {option} exited {code}, scratch retained: {output}")


class LegacyTLS10Account(unittest.TestCase):
    """Account creation in TrackMania Forever needs WinINet to speak TLS 1.0.

    Opt in with TRACKMANIA_MAC_TEST_RUNTIME=/absolute/path/to/runtime. The probe runs
    in a disposable prefix and never touches the game prefix.
    """

    @unittest.skipUnless(
        os.environ.get("TRACKMANIA_MAC_TEST_RUNTIME"), "TRACKMANIA_MAC_TEST_RUNTIME is not set"
    )
    def test_wininet_request_over_tls10_with_game_retry(self):
        runtime = Path(os.environ["TRACKMANIA_MAC_TEST_RUNTIME"]).resolve()
        compiler = shutil.which("i686-w64-mingw32-gcc")
        if compiler is None:
            self.skipTest("i686-w64-mingw32-gcc not found (brew install mingw-w64)")
        try:
            server = TLS_SERVER["serve_legacy_tls10"]()
            url, handshakes = server.__enter__()
        except TLS_SERVER["TLS10Unavailable"] as error:
            self.skipTest(str(error))
        scratch = Path(tempfile.mkdtemp(prefix="trackmania-mac-tls10-")).resolve()
        prefix, home = scratch / "prefix-i686", scratch / "home-i686"
        (home / "tmp").mkdir(parents=True)
        prefix.mkdir()
        env = fixture_environment(runtime, home, prefix)
        try:
            probe = scratch / "inet_legacy.exe"
            subprocess.run(
                [compiler, "-O2", "-Wall", "-Wextra", "-Werror", str(ROOT / "tests/inet_legacy.c")]
                + ["-o", str(probe), "-lwininet"],
                check=True,
                capture_output=True,
                timeout=SUBPROCESS_TIMEOUT,
            )
            code, output = run([runtime / "bin/wine", "wineboot", "--init"], env, timeout=180)
            self.assertEqual(code, 0, output)
            port = url.rsplit(":", 1)[1].rstrip("/")
            code, output = run(
                [runtime / "bin/wine", probe, "127.0.0.1", port], env, timeout=SUBPROCESS_TIMEOUT
            )
            self.assertEqual(code, 0, output)
            self.assertIn("HTTP 200", output)
            # The self-signed fixture must go through the game's retry path.
            self.assertIn("attempt 0 error 12045", output)
            self.assertTrue(handshakes, "server saw no completed TLS handshake")
            for version, cipher in handshakes:
                self.assertEqual(version, "TLSv1", handshakes)
                self.assertIn(cipher, TLS_SERVER["LEGACY_TLS10_CIPHERS"].split(":"))
        finally:
            server.__exit__(None, None, None)
            stop_prefix(runtime, env)
            shutil.rmtree(scratch)


if __name__ == "__main__":
    unittest.main()
