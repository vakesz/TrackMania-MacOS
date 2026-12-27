"""Local TLS fixture checks. No Wine, installed roots, or external endpoints."""

from contextlib import contextmanager
import json
from pathlib import Path
import runpy
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import warnings
from urllib.parse import urlsplit
from hang_guard import SUBPROCESS_TIMEOUT


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "src/python/trackmania_mac/probes/tls_test_server.py"
TLS = runpy.run_path(str(SERVER))
FIXTURES = TLS["FIXTURES"]


@contextmanager
def connect(url, context):
    address = urlsplit(url)
    assert address.hostname == "127.0.0.1"
    with socket.create_connection((address.hostname, address.port), timeout=3) as connection:
        with context.wrap_socket(connection, server_hostname=address.hostname) as secured:
            yield secured


def trust(certificate=None):
    # Do not inherit system roots, SSL_CERT_FILE, or SSL_CERT_DIR.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if certificate is not None:
        context.load_verify_locations(cafile=str(certificate))
    return context


class TLSFixtures(unittest.TestCase):
    def test_independent_rejections_with_valid_chain_control(self):
        context = trust(FIXTURES / "ca.pem")
        self.assertEqual(context.cert_store_stats()["x509_ca"], 1)
        with TLS["serve"]() as urls:
            # The trusted control must work before any negative counts as evidence.
            with connect(urls["valid"], context) as connection:
                self.assertEqual(
                    connection.getpeercert()["subjectAltName"],
                    (("IP Address", "127.0.0.1"), ("DNS", "127.0.0.1")),
                )
                connection.sendall(
                    b"HEAD / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
                )
                self.assertIn(b" 200 ", connection.recv(4096).split(b"\r\n")[0])
            for case, code in (("untrusted", 20), ("expired", 10), ("hostname", 64)):
                with self.subTest(case=case):
                    with self.assertRaises(ssl.SSLCertVerificationError) as caught:
                        with connect(urls[case], context):
                            self.fail("invalid certificate accepted")
                    self.assertEqual(
                        caught.exception.verify_code, code, caught.exception.verify_message
                    )


class LegacyTLS10Server(unittest.TestCase):
    """The TLS 1.0 mode must stay TLS 1.0 only, or the account regression test proves nothing."""

    @staticmethod
    def legacy_client(version):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        # The fixture is untrusted and expired, like the real account servers.
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            context.minimum_version = context.maximum_version = version
        context.set_ciphers("ALL:@SECLEVEL=0")
        return context

    def test_tls10_only_accepts_tls10_and_refuses_tls12(self):
        try:
            server = TLS["serve_legacy_tls10"]()
            url, handshakes = server.__enter__()
        except TLS["TLS10Unavailable"] as error:
            self.skipTest(str(error))
        try:
            try:
                tls10 = self.legacy_client(ssl.TLSVersion.TLSv1)
            except (ValueError, ssl.SSLError) as error:
                self.skipTest(f"local client cannot speak TLS 1.0: {error}")
            with connect(url, tls10) as connection:
                self.assertEqual(connection.version(), "TLSv1")
                self.assertIn(connection.cipher()[0], TLS["LEGACY_TLS10_CIPHERS"].split(":"))
                connection.sendall(b"HEAD / HTTP/1.0\r\n\r\n")
                self.assertIn(b" 200 ", connection.recv(4096).split(b"\r\n")[0])
            self.assertEqual([version for version, _ in handshakes], ["TLSv1"])
            with self.assertRaises(ssl.SSLError):
                with connect(url, self.legacy_client(ssl.TLSVersion.TLSv1_2)):
                    self.fail("TLS 1.2 handshake accepted by TLS 1.0 only server")
            self.assertEqual(len(handshakes), 1)
        finally:
            server.__exit__(None, None, None)
        with self.assertRaises(ConnectionRefusedError):
            with socket.create_connection(("127.0.0.1", urlsplit(url).port), timeout=1):
                self.fail("server still listening")


class NetworkProbe(unittest.TestCase):
    def test_runtime_prefix_ownership_checks(self):
        check = runpy.run_path(str(ROOT / "tests/test_network_runtime.py"))["check_owned_prefix"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            prefix = root / "prefix-i686"
            prefix.mkdir()
            identity = (prefix.stat().st_dev, prefix.stat().st_ino)
            check(root, prefix, identity)
            for parent, path, owner in (
                (root, prefix, (0, 0)),
                (root.parent, prefix, identity),
                (root, root / "game-prefix", identity),
            ):
                with self.assertRaises(AssertionError):
                    check(parent, path, owner)
            moved = root / "moved"
            prefix.rename(moved)
            prefix.symlink_to(moved, target_is_directory=True)
            with self.assertRaises(AssertionError):
                check(root, prefix, identity)

    def test_runtime_cleanup_is_prefix_scoped_and_retains_failed_cleanup(self):
        runtime = runpy.run_path(str(ROOT / "tests/test_network_runtime.py"))
        cleanup = runtime["cleanup_prefixes"]
        for failure in (None, "wait", "ownership", "kill"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                prefix = root / "prefix-i686"
                prefix.mkdir()
                home = root / "home-i686"
                home.mkdir()
                env = runtime["fixture_environment"](Path("/runtime"), home, prefix, "a" * 64)
                identity = (prefix.stat().st_dev, prefix.stat().st_ino)
                owned = [(prefix, (0, 0) if failure == "ownership" else identity, env)]
                root_identity = (root.stat().st_dev, root.stat().st_ino)
                with mock.patch.dict(cleanup.__globals__, run=mock.Mock()) as globals_:
                    run = globals_["run"]
                    run.side_effect = (
                        [AssertionError("kill timed out"), (0, "")]
                        if failure == "kill"
                        else [(1, ""), (1 if failure == "wait" else 0, "")]
                    )
                    if failure is None:
                        cleanup(Path("/runtime"), root, root_identity, owned)
                        self.assertFalse(root.exists())
                    else:
                        with self.assertRaisesRegex(AssertionError, "scratch retained"):
                            cleanup(Path("/runtime"), root, root_identity, owned)
                        self.assertTrue(prefix.is_dir())
                    self.assertEqual(run.call_count, 0 if failure == "ownership" else 2)
                    if run.called:
                        self.assertEqual(
                            run.call_args_list,
                            [
                                mock.call(
                                    [Path("/runtime/bin/wineserver"), option],
                                    env,
                                    timeout=SUBPROCESS_TIMEOUT,
                                )
                                for option in ("-k", "-w")
                            ],
                        )

    def test_smoke_forwards_local_arguments_without_trust_mutations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in (
                "src/shell/tools/probes",
                "src/shell/lib",
                "src/python/trackmania_mac/probes",
                "bin",
                "prefix",
            ):
                (root / name).mkdir(parents=True)
            for script in ("setup.sh", "smoke-network.sh"):
                shutil.copyfile(
                    ROOT / "src/shell/tools/probes" / script,
                    root / "src/shell/tools/probes" / script,
                )
            (root / "prefix/system.reg").touch()
            (root / "src/shell/lib/common.sh").write_text(
                'have() { command -v "$1" >/dev/null; }\n'
                'die() { printf "%s\\n" "$*" >&2; exit 1; }\n'
                "check_python() { :; }\n"
                'wine_binary() { printf "%s\\n" "$FAKE_WINE"; }\n'
                "configure_translation() { :; }\n"
                'trackmania_mac_python() { PYTHONPATH="'
                + str(root / "src/python")
                + '" python3 "$@"; }\n',
                encoding="ascii",
            )
            stub = root / "bin/stub"
            stub.write_text(
                "#!" + sys.executable + "\n"
                "import json, os, sys\n"
                "with open(os.environ['CALLS'], 'a') as log:\n"
                "    log.write(json.dumps([os.path.basename(sys.argv[0]), sys.argv[1:], "
                "os.getenv('WINEPREFIX')]) + '\\n')\n",
                encoding="utf-8",
            )
            stub.chmod(0o755)
            for name in ("wine", "i686-w64-mingw32-gcc", "x86_64-w64-mingw32-gcc"):
                (root / "bin" / name).symlink_to(stub)
            # Stub the process runner, not Wine itself in a real prefix.
            (root / "src/python/trackmania_mac/probes/probe_runner.py").write_text(
                "import subprocess, sys\nraise SystemExit(subprocess.call(sys.argv[2:]))\n",
                encoding="ascii",
            )
            (root / "src/python/trackmania_mac/__init__.py").write_text("", encoding="ascii")
            (root / "src/python/trackmania_mac/probes/__init__.py").write_text("", encoding="ascii")
            (root / "bin/python3").symlink_to(sys.executable)
            log = root / "calls.jsonl"
            env = {
                "PATH": str(root / "bin") + ":/usr/bin:/bin",
                "HOME": directory,
                "TMPDIR": directory,
                "CALLS": str(log),
                "FAKE_WINE": str(root / "bin/wine"),
                "TRACKMANIA_MAC_PREFIX": str(root / "prefix"),
                "WINEPREFIX": "/must-not-use",
            }
            local = ["--local", "https://127.0.0.1:12345/", "https://127.0.0.1:12346/", "expired"]
            for args in ([], ["--async", *local]):
                with self.subTest(args=args):
                    log.write_text("")
                    result = subprocess.run(
                        ["/bin/bash", str(root / "src/shell/tools/probes/smoke-network.sh"), *args],
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=SUBPROCESS_TIMEOUT,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    calls = [json.loads(line) for line in log.read_text().splitlines()]
                    self.assertEqual(
                        [call[0] for call in calls],
                        ["i686-w64-mingw32-gcc", "wine", "x86_64-w64-mingw32-gcc", "wine"],
                    )
                    for _, argv, prefix in (call for call in calls if call[0] == "wine"):
                        self.assertEqual(argv[1:], args)
                        self.assertEqual(prefix, str(root / "prefix"))
                    self.assertEqual(
                        list((root / "prefix").iterdir()), [root / "prefix/system.reg"]
                    )
                    self.assertEqual(list(root.glob("trackmania-mac-network.*")), [])

    def test_invalid_arguments_fail_before_any_runtime_dependency(self):
        good = "https://127.0.0.1:12345/"
        cases = [["--async"], ["--unknown"], ["--local", good, good, "invalid"]]
        for bad in (
            "https://example.com/",
            "http://127.0.0.1:12345/",
            "https://localhost:12345/",
            good + "?query",
            good + "#fragment",
            "https://user@127.0.0.1:12345/",
        ):
            cases.extend((["--local", bad, good, "expired"], ["--local", good, bad, "expired"]))
        cases += [["--async", *args] for args in cases]
        with tempfile.TemporaryDirectory() as directory:
            for args in cases:
                with self.subTest(args=args):
                    result = subprocess.run(
                        ["/bin/bash", str(ROOT / "src/shell/tools/probes/smoke-network.sh"), *args],
                        env={"PATH": directory, "HOME": directory},
                        capture_output=True,
                        text=True,
                        timeout=SUBPROCESS_TIMEOUT,
                    )
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertNotIn("Missing", result.stderr)


if __name__ == "__main__":
    unittest.main()
