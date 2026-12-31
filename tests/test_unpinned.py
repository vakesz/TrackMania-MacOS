"""install/unpinned.py: vendor installers that cannot be pinned to a hash."""

from __future__ import annotations

import dataclasses
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/python"))

from trackmania_mac import markers  # noqa: E402
from trackmania_mac.install import authenticode, connect, unpinned  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/authenticode"
VERSION_PAGE = """
<div class="column">
<h1 class="title">
\t\t1.29.5\t\t<small class="has-text-grey">for Trackmania</small>
</h1>
<h1 class="title">
\t\t1.29.14\t\t<small class="has-text-grey">for Trackmania</small>
</h1>
<h1 class="title">1.3.0 <small>for Trackmania</small></h1>
<p>OpenplanetNext_9.9.9.exe is not a heading</p>
"""
# Writes FAKE_CURL_FILE to --output, prints FAKE_CURL_EFFECTIVE (else the URL) like
# --write-out %{url_effective}, logs its arguments and exits FAKE_CURL_STATUS.
FAKE_CURL = """#!/bin/bash
printf '%s\\n' "$*" >>"$FAKE_CURL_LOG"
output=""
while test "$#" -gt 1; do
  test "$1" = --output && output="$2"
  shift
done
test -z "${FAKE_CURL_HANG:-}" || exec sleep 3600
test -z "${FAKE_CURL_FILE:-}" || cat "$FAKE_CURL_FILE" >"$output"
printf '%s' "${FAKE_CURL_EFFECTIVE:-$1}"
exit "${FAKE_CURL_STATUS:-0}"
"""


class VersionPage(unittest.TestCase):
    def test_the_highest_heading_version_wins(self):
        self.assertEqual(unpinned.latest_version(VERSION_PAGE), "1.29.14")

    def test_no_heading_means_no_version(self):
        self.assertIsNone(unpinned.latest_version("<p>OpenplanetNext_1.2.3.exe</p>"))
        self.assertIsNone(unpinned.latest_version(""))

    def test_versions_must_look_like_versions(self):
        for bad in (None, "1", "1.2.3.4.5", "../1.2", "1.2;rm"):
            with self.subTest(version=bad), self.assertRaises(unpinned.DownloadError):
                unpinned.source_url("openplanet", bad)
        self.assertEqual(
            unpinned.source_url("openplanet", "1.29.14"),
            "https://cdn.openplanet.dev/builds/next/OpenplanetNext_1.29.14.exe",
        )


class OpenplanetPlan(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        self.prefix = Path(temporary.name) / "prefix"
        self.game = self.prefix / "drive_c/game"
        self.game.mkdir(parents=True)

    def plan(self, latest="1.29.14", force=False):
        return unpinned.openplanet_plan(
            self.prefix, self.game, "Trackmania.exe", force=force, latest=lambda: latest
        )

    def install(self, version):
        (self.game / "Trackmania.exe").write_bytes(b"MZ game")
        (self.game / connect.OPENPLANET_DLL).write_bytes(b"dll")
        connect.record_openplanet(self.prefix, self.game, version, game_exe="Trackmania.exe")

    def test_no_game_is_a_skip(self):
        self.assertEqual(self.plan()[0], "skip")

    def test_missing_openplanet_installs_the_latest(self):
        (self.game / "Trackmania.exe").write_bytes(b"MZ game")
        self.assertEqual(self.plan(), ("install", "1.29.14"))

    def test_a_network_failure_is_a_skip_never_an_error(self):
        (self.game / "Trackmania.exe").write_bytes(b"MZ game")
        action, reason = self.plan(latest=None)
        self.assertEqual(action, "skip")
        self.assertIn("could not be read", reason)
        self.assertEqual(self.plan(latest=None, force=True)[0], "skip")

    def test_a_failed_version_check_is_retried_only_when_an_install_is_due(self):
        self.install("1.29.14")
        latest = mock.Mock(side_effect=[None, "1.30.0"])
        plan = unpinned.openplanet_plan(self.prefix, self.game, "Trackmania.exe", latest=latest)
        self.assertEqual((plan[0], latest.call_count), ("skip", 1))
        (self.prefix / markers.OPENPLANET).unlink()
        latest = mock.Mock(side_effect=[None, "1.30.0"])
        plan = unpinned.openplanet_plan(self.prefix, self.game, "Trackmania.exe", latest=latest)
        self.assertEqual(plan, ("install", "1.30.0"))

    def test_current_newer_and_game_updates(self):
        self.install("1.29.14")
        self.assertEqual(self.plan(), ("current", "1.29.14"))
        self.assertEqual(self.plan(latest="1.29.5"), ("current", "1.29.14"))
        self.assertEqual(self.plan(latest="1.30.0"), ("install", "1.30.0"))
        self.assertEqual(self.plan(force=True), ("install", "1.29.14"))
        # Connect updated the game: Openplanet is installed again for it.
        (self.game / "Trackmania.exe").write_bytes(b"MZ newer game")
        self.assertEqual(self.plan(), ("install", "1.29.14"))
        (self.prefix / markers.OPENPLANET).unlink()
        self.assertEqual(self.plan(), ("install", "1.29.14"))


class Fetch(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        tools = self.folder / "bin"
        tools.mkdir()
        curl = tools / "curl"
        curl.write_text(FAKE_CURL)
        curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
        self.log = self.folder / "curl.log"
        self.env = {
            "FAKE_CURL_LOG": str(self.log),
            "FAKE_CURL_FILE": str(FIXTURES / "good.bin"),
        }
        self.dest = self.folder / "cache/games/tm-2020" / unpinned.CONNECT_INSTALLER_FILE
        # The synthetic signer stands in for Ubisoft, and its root for the pinned one.
        source = unpinned.SOURCES["ubisoft-connect"]
        test_source = dataclasses.replace(source, publishers=frozenset({"Example Publisher Ltd"}))
        patches = [
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(unpinned, "CURL", str(curl)),
            mock.patch.dict(unpinned.SOURCES, {"ubisoft-connect": test_source}),
            mock.patch.object(
                authenticode.verify, "__kwdefaults__", {"anchors": (FIXTURES / "root.cer",)}
            ),
        ]  # fmt: skip
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def leftovers(self):
        return sorted(p.name for p in self.dest.parent.iterdir() if ".partial." in p.name)

    @unittest.skipUnless(os.access(authenticode.SECURITY, os.X_OK), "needs /usr/bin/security")
    def test_a_signed_download_lands_in_place(self):
        trust = unpinned.fetch("ubisoft-connect", self.dest)
        self.assertEqual(trust, "signed by Example Publisher Ltd")
        self.assertEqual(self.dest.read_bytes(), (FIXTURES / "good.bin").read_bytes())
        self.assertEqual(self.leftovers(), [])
        arguments = self.log.read_text().split()
        self.assertEqual(arguments[0], "-q")
        for flag in (
            "--fail",
            "--proto",
            "=https",
            "--proto-redir",
            "--max-redirs",
            "--max-filesize",
        ):
            self.assertIn(flag, arguments)
        # A cached file that still verifies is used without a download.
        self.log.unlink()
        self.assertTrue(unpinned.fetch("ubisoft-connect", self.dest).startswith("cached"))
        self.assertFalse(self.log.exists())

    @unittest.skipUnless(os.access(authenticode.SECURITY, os.X_OK), "needs /usr/bin/security")
    def test_a_failed_signature_keeps_the_file_for_a_look(self):
        os.environ["FAKE_CURL_FILE"] = str(FIXTURES / "wrong-publisher.bin")
        with self.assertRaisesRegex(unpinned.SignatureError, "Someone Else"):
            unpinned.fetch("ubisoft-connect", self.dest)
        self.assertEqual(self.dest.read_bytes(), (FIXTURES / "wrong-publisher.bin").read_bytes())
        self.assertEqual(self.leftovers(), [])
        # The next fetch downloads again instead of trusting the kept file.
        os.environ["FAKE_CURL_FILE"] = str(FIXTURES / "good.bin")
        self.assertEqual(
            unpinned.fetch("ubisoft-connect", self.dest), "signed by Example Publisher Ltd"
        )

    def test_a_redirect_to_another_host_is_refused(self):
        os.environ["FAKE_CURL_EFFECTIVE"] = "https://evil.example/UbisoftConnectInstaller.exe"
        with self.assertRaisesRegex(unpinned.DownloadError, "evil.example"):
            unpinned.fetch("ubisoft-connect", self.dest)
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.leftovers(), [])

    def test_each_source_takes_only_its_own_host(self):
        cases = {
            # The Openplanet installer never comes from the version page's host, nor
            # Connect from Openplanet's CDN, even though both are allowed elsewhere.
            "openplanet": "https://openplanet.dev/OpenplanetNext_1.29.14.exe",
            "ubisoft-connect": "https://cdn.openplanet.dev/UbisoftConnectInstaller.exe",
        }
        for kind, effective in cases.items():
            os.environ["FAKE_CURL_EFFECTIVE"] = effective
            dest = self.dest.with_name(f"{kind}.exe")
            with self.subTest(kind), self.assertRaisesRegex(unpinned.DownloadError, "refused"):
                unpinned.fetch(kind, dest, "1.29.14" if kind == "openplanet" else None)
            self.assertFalse(dest.exists())
        os.environ["FAKE_CURL_EFFECTIVE"] = "https://cdn.openplanet.dev/download/next"
        os.environ["FAKE_CURL_FILE"] = str(self.folder / "page.html")
        (self.folder / "page.html").write_text(VERSION_PAGE)
        self.assertIsNone(unpinned.fetch_latest_version())
        os.environ["FAKE_CURL_EFFECTIVE"] = "https://openplanet.dev/download/next"
        self.assertEqual(unpinned.fetch_latest_version(), "1.29.14")

    def test_every_download_has_a_time_limit_and_fails_when_it_stalls(self):
        os.environ["FAKE_CURL_FILE"] = str(self.folder / "page.html")
        (self.folder / "page.html").write_text(VERSION_PAGE)
        unpinned.fetch_latest_version()
        page = self.log.read_text().split()
        self.log.unlink()
        os.environ["FAKE_CURL_FILE"] = str(FIXTURES / "good.bin")
        unpinned.fetch("openplanet", self.dest.with_name("op.exe"), "1.29.14")
        openplanet = self.log.read_text().split()
        self.log.unlink()
        with mock.patch.object(unpinned, "verify", lambda kind, path: "checked"):
            unpinned.fetch("ubisoft-connect", self.dest)
        ubisoft = self.log.read_text().split()
        for arguments, seconds in ((page, "5"), (openplanet, "120"), (ubisoft, "1800")):
            with self.subTest(seconds=seconds):
                self.assertEqual(arguments[0], "-q")
                self.assertEqual(arguments[arguments.index("--max-time") + 1], seconds)
                self.assertEqual(arguments[arguments.index("--speed-limit") + 1], "1024")
                self.assertEqual(arguments[arguments.index("--speed-time") + 1], "60")

    def test_the_time_limit_covers_every_attempt(self):
        # Like a server that never answers: curl alone would start its limit again per retry.
        os.environ["FAKE_CURL_HANG"] = "1"
        source = dataclasses.replace(unpinned.SOURCES["openplanet"], max_seconds=1)
        with (
            mock.patch.dict(unpinned.SOURCES, {"openplanet": source}),
            self.assertRaisesRegex(unpinned.DownloadError, "took over 1 seconds"),
        ):
            unpinned.fetch("openplanet", self.dest, "1.29.14")
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.leftovers(), [])

    def test_a_curl_failure_leaves_nothing(self):
        os.environ["FAKE_CURL_STATUS"] = "22"
        with self.assertRaisesRegex(unpinned.DownloadError, "curl exit 22"):
            unpinned.fetch("ubisoft-connect", self.dest)
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.leftovers(), [])

    def test_openplanet_is_unsigned_but_must_be_a_windows_program(self):
        dest = self.dest.with_name(unpinned.OPENPLANET_INSTALLER_FILE)
        trust = unpinned.fetch("openplanet", dest, "1.29.14")
        self.assertIn("not signed", trust)
        self.assertIn("OpenplanetNext_1.29.14.exe", self.log.read_text())
        script = self.folder / "script.sh"
        script.write_text("#!/bin/sh\n")
        os.environ["FAKE_CURL_FILE"] = str(script)
        with self.assertRaises(unpinned.SignatureError):
            unpinned.fetch("openplanet", dest, "1.29.14")

    def test_the_command_line_names_a_failed_signature_in_one_sentence(self):
        os.environ["FAKE_CURL_FILE"] = str(FIXTURES / "sha1.bin")
        with mock.patch("sys.stderr") as stderr:
            status = unpinned.main(["fetch", "ubisoft-connect", str(self.dest)])
        self.assertEqual(status, 3)
        text = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn(
            "the downloaded Ubisoft Connect installer's signature could not be verified", text
        )
        self.assertIn(str(self.dest), text)


if __name__ == "__main__":
    unittest.main()
