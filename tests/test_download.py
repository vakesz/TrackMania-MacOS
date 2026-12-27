from pathlib import Path
import contextlib
import hashlib
import http.server
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from hang_guard import SUBPROCESS_TIMEOUT
from helpers import wait_for

ROOT = Path(__file__).resolve().parents[1]
BODY = b"installer bytes"


class DownloadVerified(unittest.TestCase):
    """download_verified with a stub curl that records its arguments."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-download-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "bin").mkdir()
        curl = self.root / "bin/curl"
        curl.write_text(
            "#!/bin/bash\n"
            'printf "%s\\n" "$@" >"$ARGS_FILE"\n'
            'while test "$#" -gt 0; do\n'
            '  if test "$1" = --output; then printf "%s" "$BODY" >"$2"; fi\n'
            "  shift\ndone\n"
        )
        curl.chmod(0o755)

    def download(self, *extra):
        destination = self.root / "cache" / "installer.exe"
        result = subprocess.run(
            [
                "/bin/bash",
                "-euc",
                '. src/shell/lib/common.sh; download_verified "$@"',
                "fixture",
                "https://example.invalid/installer.exe",
                str(destination),
                hashlib.sha256(BODY).hexdigest(),
                *extra,
            ],
            cwd=ROOT,
            env={
                "PATH": "{}:/usr/bin:/bin".format(self.root / "bin"),
                "HOME": str(self.root),
                "ARGS_FILE": str(self.root / "args"),
                "BODY": BODY.decode(),
            },
            text=True,
            capture_output=True,
        )
        arguments = (
            (self.root / "args").read_text().splitlines() if (self.root / "args").exists() else []
        )
        return result, arguments

    def test_size_limit_is_passed_to_curl_and_q_stays_first(self):
        result, arguments = self.download("1211926014")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(arguments[0], "-q")
        self.assertEqual(arguments[arguments.index("--max-filesize") + 1], "1211926014")

    def test_no_size_limit_when_the_size_is_unknown(self):
        for extra in ((), ("",)):
            with self.subTest(extra=extra):
                result, arguments = self.download(*extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(arguments[0], "-q")
                self.assertNotIn("--max-filesize", arguments)

    def test_invalid_size_limit_is_rejected_before_downloading(self):
        result, arguments = self.download("12abc")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid download size limit", result.stderr)
        self.assertEqual(arguments, [])


class ResumeServer(http.server.ThreadingHTTPServer):
    """Serves one body; can drop connections, ignore Range, stall or answer 404."""

    daemon_threads = True

    def __init__(self, body, *, drop_at=0, drops=10**9, ranges=True, stall_at=0, missing=False):
        super().__init__(("127.0.0.1", 0), ResumeHandler)
        self.body, self.drop_at, self.drops = body, drop_at, drops
        self.ranges, self.stall_at, self.missing = ranges, stall_at, missing
        self.starts: list[int] = []
        self.release = threading.Event()


class ResumeHandler(http.server.BaseHTTPRequestHandler):
    server: ResumeServer

    def log_message(self, *args):
        pass

    def do_GET(self):
        server, size = self.server, len(self.server.body)
        wanted = self.headers.get("Range") if server.ranges else None
        start = int(wanted.split("=")[1].split("-")[0]) if wanted else 0
        server.starts.append(start)
        if server.missing or start >= size:
            self.send_error(404 if server.missing else 416)
            return
        self.send_response(206 if wanted else 200)
        if wanted:
            self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
        self.send_header("Content-Length", str(size - start))
        self.end_headers()
        part = server.body[start:]
        if server.drop_at and server.drops > 0:
            server.drops -= 1
            part = part[: server.drop_at]
        with contextlib.suppress(OSError):
            if server.stall_at and len(server.starts) == 1:
                self.wfile.write(part[: server.stall_at])
                server.release.wait(SUBPROCESS_TIMEOUT)
                part = part[server.stall_at :]
            self.wfile.write(part)


@unittest.skipUnless(sys.platform == "darwin", "uses the system curl and BSD stat")
class ResumeDownloads(unittest.TestCase):
    """download_verified with the system curl and a local server."""

    MIB = 1024 * 1024
    BODY = os.urandom(5 * MIB)
    SHA = hashlib.sha256(BODY).hexdigest()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-resume-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.dest = self.cache / "game.exe"
        self.partial = self.cache / f"game.exe.partial.{self.SHA[:6]}"

    def serve(self, **options):
        server = ResumeServer(self.BODY, **options)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.release.set)
        return server

    def start(self, server, *extra, prelude="", suffix=" || exit 5", python=sys.executable):
        # The waits between attempts are recorded, not slept. Like the callers that
        # use "|| die", the suffix turns errexit off inside download_verified.
        script = (
            '. src/shell/lib/common.sh; sleep() { echo "slept $1"; }; '
            + prelude
            + 'download_verified "$@"'
            + suffix
        )
        return subprocess.Popen(
            ["/bin/bash", "-euc", script, "fixture"]
            + [f"http://127.0.0.1:{server.server_address[1]}/f", str(self.dest), self.SHA, *extra],
            cwd=ROOT,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(self.root),
                "TRACKMANIA_MAC_PYTHON": python,
            },
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

    def finish(self, child):
        out, err = child.communicate(timeout=SUBPROCESS_TIMEOUT)
        return subprocess.CompletedProcess(child.args, child.returncode, out, err)

    def download(self, server, *extra, **options):
        return self.finish(self.start(server, *extra, **options))

    def assert_published(self, result, left=()):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.dest.read_bytes(), self.BODY)
        self.assertEqual(self.names(), sorted(["game.exe", *left]))

    def names(self):
        return sorted(os.listdir(self.cache))

    def test_a_server_that_always_drops_is_resumed_to_the_end(self):
        # More drops than the attempts allowed without progress.
        server = self.serve(drop_at=self.MIB)
        self.assert_published(self.download(server))
        self.assertEqual(server.starts, [n * self.MIB for n in range(5)])

    def test_small_parts_do_not_count_as_progress_but_are_kept(self):
        server = self.serve(drop_at=1000)
        result = self.download(server)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(server.starts, [0, 1000, 2000, 3000])
        self.assertEqual(result.stdout.split("slept ")[1:], ["1\n", "2\n", "4\n"])
        self.assertEqual(self.partial.read_bytes(), self.BODY[:4000])

    def test_an_http_error_stops_after_four_attempts(self):
        server = self.serve(missing=True)
        result = self.download(server)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Download failed", result.stderr)
        self.assertEqual(len(server.starts), 4)
        self.assertEqual(self.names(), [])

    def test_a_server_without_ranges_starts_over(self):
        self.partial.write_bytes(self.BODY[: self.MIB])
        self.assert_published(self.download(self.serve(ranges=False)))

    def test_older_curl_reports_a_server_without_ranges_as_too_large(self):
        # curl 8.7 (macOS 14 and 15) compares the whole file with the rest of the limit.
        older = 'curl() { local code=0; command curl "$@" || code=$?; test "$code" != 33 || code=63; return "$code"; }; '
        self.partial.write_bytes(self.BODY[: self.MIB])
        server = self.serve(ranges=False)
        self.assert_published(self.download(server, str(len(self.BODY)), prelude=older))
        self.assertEqual(len(server.starts), 2)

    def test_older_curl_reports_a_complete_file_as_an_error(self):
        older = (
            'curl() { local code; code="$(command curl "$@" --write-out "%{http_code}")" || return; '
            'printf "%s" "$code"; test "$code" != 416 || return 22; }; '
        )
        for held in (self.BODY, bytes(len(self.BODY))):
            with self.subTest(damaged=held != self.BODY):
                self.dest.unlink(missing_ok=True)
                self.partial.write_bytes(held)
                self.assert_published(self.download(self.serve(), prelude=older))

    def test_a_part_that_cannot_be_kept_from_the_sweep_is_not_claimed(self):
        self.partial.write_bytes(self.BODY[: self.MIB])
        os.utime(self.partial, (time.time() - 24 * 60 * 60,) * 2)
        server = self.serve()
        self.assert_published(self.download(server, prelude="touch() { return 1; }; "))
        self.assertEqual(server.starts, [0])

    def test_an_unwritable_folder_is_an_error(self):
        self.cache.chmod(0o500)
        self.addCleanup(self.cache.chmod, 0o700)
        server = self.serve()
        result = self.download(server)
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertIn("Cannot stage download", result.stderr)
        self.assertEqual(server.starts, [])

    def test_a_part_that_disappears_is_an_error(self):
        server = self.serve(drop_at=2 * self.MIB)
        result = self.download(server, prelude=f'sleep() {{ rm -f "{self.partial}"; }}; ')
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertIn("Cannot stage download", result.stderr)
        self.assertEqual(self.names(), [])

    def test_a_part_that_cannot_be_emptied_never_loops_or_is_published(self):
        # Truncation fails on a file made read-only after the claim.
        server = self.serve()
        self.partial.write_bytes(bytes(len(self.BODY)))
        lock = f'touch() {{ command touch "$@" && chmod 400 "{self.partial}"; }}; '
        result = self.download(server, prelude=lock)
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertLessEqual(len(server.starts), 6)
        self.assertFalse(self.dest.exists())

    def test_a_server_without_ranges_that_always_drops_is_given_up(self):
        server = self.serve(ranges=False, drop_at=2 * self.MIB)
        self.assertNotEqual(self.download(server).returncode, 0)
        self.assertLessEqual(len(server.starts), 6)

    def test_a_damaged_resume_file_is_downloaded_again(self):
        for size in (self.MIB, len(self.BODY), len(self.BODY) + 1):
            with self.subTest(size=size):
                self.dest.unlink(missing_ok=True)
                self.partial.write_bytes(bytes(size))
                self.assert_published(self.download(self.serve()))

    def test_a_complete_resume_file_is_published(self):
        self.partial.write_bytes(self.BODY)
        self.assert_published(self.download(self.serve()))

    def test_a_wrong_file_is_never_published(self):
        server = self.serve()
        server.body = bytes(len(self.BODY))
        self.partial.write_bytes(self.BODY[: self.MIB])
        result = self.download(server)
        self.assertIn("SHA-256 verification failed", result.stderr)
        self.assertEqual(server.starts, [self.MIB, 0])
        self.assertEqual(self.names(), [])

    def test_the_size_limit_covers_all_parts(self):
        size = len(self.BODY)
        for held in (0, self.MIB):
            with self.subTest(held=held):
                self.partial.write_bytes(self.BODY[:held])
                result = self.download(self.serve(), str(size - 1))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.names(), [])
        self.partial.write_bytes(self.BODY[: self.MIB])
        self.assert_published(self.download(self.serve(), str(size)))

    def test_an_interrupted_download_resumes_in_the_next_run(self):
        for sent in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signal=sent):
                self.dest.unlink(missing_ok=True)
                server = self.serve(stall_at=3 * self.MIB)
                child = self.start(server)
                self.wait_for_bytes(self.partial, self.MIB)
                os.killpg(child.pid, sent)
                self.finish(child)
                self.assertEqual(self.names(), [self.partial.name])
                self.assert_published(self.download(server))
                self.assertGreaterEqual(server.starts[1], self.MIB)

    def wait_for_bytes(self, path, size):
        wait_for(lambda: path.exists() and path.stat().st_size >= size, what=f"{size} bytes")

    def test_a_second_caller_never_shares_the_resume_file(self):
        server = self.serve(stall_at=2 * self.MIB)
        first = self.start(server)
        self.wait_for_bytes(self.partial, self.MIB)
        self.assert_published(self.download(server), left=[self.partial.name])
        self.assertEqual(server.starts, [0, 0])
        server.release.set()
        self.assert_published(self.finish(first))

    def test_a_link_at_the_resume_path_is_not_followed(self):
        victim = self.root / "victim"
        for content in (b"precious", None):
            with self.subTest(content=content):
                self.dest.unlink(missing_ok=True)
                self.partial.unlink(missing_ok=True)
                victim.unlink(missing_ok=True)
                if content:
                    victim.write_bytes(content)
                self.partial.symlink_to(victim)
                self.assert_published(self.download(self.serve()), left=[self.partial.name])
                self.assertTrue(self.partial.is_symlink())
                self.assertEqual(
                    victim.read_bytes() if content else victim.exists(), content or False
                )

    def test_without_a_lock_a_private_file_is_used(self):
        self.partial.write_bytes(self.BODY[: self.MIB])
        broken = self.root / "python"
        broken.write_text(
            '#!/bin/bash\ncase "$*" in *flock*) echo broken >&2; exit 1 ;; esac\n'
            f'exec "{sys.executable}" "$@"\n'
        )
        broken.chmod(0o755)
        for options in (
            {"python": str(broken)},
            {"prelude": "python_is_usable() { return 1; }; "},
        ):
            with self.subTest(options=options):
                self.dest.unlink(missing_ok=True)
                server = self.serve(drop_at=3 * self.MIB, drops=1)
                self.assert_published(self.download(server, **options), left=[self.partial.name])
                # Drops within the run still resume.
                self.assertEqual(server.starts, [0, 3 * self.MIB])
                self.assertEqual(self.partial.stat().st_size, self.MIB)

    def test_publishing_leaves_the_next_callers_resume_file_alone(self):
        # Another caller takes the free name as soon as the file has been renamed.
        prelude = f'mv() {{ command mv "$@" && : >"{self.partial}"; }}; '
        result = self.download(self.serve(), prelude=prelude)
        self.assert_published(result, left=[self.partial.name])

    def test_a_file_that_cannot_be_published_is_an_error(self):
        # Callers use "download_verified ... || die", which turns errexit off inside it.
        self.dest.write_bytes(b"stale")
        result = self.download(
            self.serve(), prelude="mv() { return 1; }; ", suffix=" || { echo refused; exit 7; }"
        )
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertIn("refused", result.stdout)
        self.assertIn("Cannot replace", result.stderr)
        self.assertEqual(self.dest.read_bytes(), b"stale")
        # The complete part stays for the next run.
        self.assertEqual(self.partial.read_bytes(), self.BODY)
        self.assert_published(self.download(self.serve()))

    def test_the_sweep_spares_files_that_can_still_be_resumed(self):
        day = 24 * 60 * 60
        changed_pin = self.cache / "game.exe.partial.000000"
        recent = self.cache / "other.zip.partial.0a1b2c"
        abandoned = self.cache / "older.zip.partial.0a1b2c"
        for path, age in (
            (self.partial, 8 * day),
            (changed_pin, day),
            (recent, 6 * day),
            (abandoned, 8 * day),
        ):
            path.write_bytes(self.BODY[: self.MIB])
            os.utime(path, (time.time() - age,) * 2)
        server = self.serve()
        self.assert_published(self.download(server), left=[recent.name])
        self.assertEqual(server.starts, [self.MIB])


class InnoStaging(unittest.TestCase):
    """The unpacked inner installer must not outlive the install, success or not."""

    def run_install(self, wait_stub):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-inno-")
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name).resolve()
        staging = home / "cache" / "setup.inner"
        script = (
            ". src/shell/lib/common.sh; . src/shell/lib/install/game.sh; "
            "download_pinned_installer() { :; }; "
            '_cache_installer_path() { printf "%s\\n" "$HOME/cache/setup.exe"; }; '
            'unpack_inner_inno() { mkdir -p "$HOME/cache/setup.inner"; '
            'printf "%s\\n" "$HOME/cache/setup.inner/setup.exe"; }; '
            "run_released_installer() { TRACKMANIA_MAC_INSTALLER_PID=0; }; "
            + wait_stub
            + " verify_installed_game() { :; }; say() { :; }; "
            + ""
            + 'install_pinned_inno_game online-retail; echo "after install"'
        )
        result = subprocess.run(
            ["/bin/bash", "-euc", script],
            cwd=ROOT,
            env={"PATH": "/usr/bin:/bin", "HOME": str(home), "TRACKMANIA_MAC_TITLE": "tmu"},
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        return result, staging

    def test_staging_is_removed_after_a_successful_install(self):
        result, staging = self.run_install("wait_inno_setup() { :; };")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("after install", result.stdout)
        self.assertFalse(staging.exists())

    def test_staging_is_removed_when_setup_fails(self):
        result, staging = self.run_install('wait_inno_setup() { die "setup failed"; };')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("setup failed", result.stderr)
        self.assertNotIn("after install", result.stdout)
        self.assertFalse(staging.exists())

    def test_only_inner_directories_are_removed(self):
        with tempfile.TemporaryDirectory(prefix="trackmania-mac-inno-") as directory:
            keep = Path(directory).resolve() / "cache"
            keep.mkdir()
            subprocess.run(
                [
                    "/bin/bash",
                    "-euc",
                    ". src/shell/lib/common.sh; . src/shell/lib/install/game.sh; "
                    'remove_inno_staging "$1"',
                    "fixture",
                    str(keep),
                ],
                cwd=ROOT,
                env={"PATH": "/usr/bin:/bin", "HOME": directory, "TRACKMANIA_MAC_TITLE": "tmu"},
                check=True,
            )
            self.assertTrue(keep.is_dir())


class StopInstallerTree(unittest.TestCase):
    """wait_inno_setup must not block on an installer that survives wineserver -k."""

    def run_wait(self, installer_body, max_wait=""):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-wait-")
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name).resolve()
        log = home / "install.log"
        stop = home / "stop"
        server = home / "wineserver"
        server.write_text(f"#!/bin/sh\ntouch '{stop}'\n")
        server.chmod(0o755)
        pidfile = home / "pids"
        script = (
            ". src/shell/lib/common.sh; . src/shell/lib/install/game.sh; "
            "wine_binary() { echo wine; }; "
            f'wineserver_binary() {{ echo "{server}"; }}; '
            'without_operation_lock() { "$@"; }; say() { :; }; '
            f'LOG="{log}"; PIDS="{pidfile}"; STOP="{stop}"; '
            "( " + installer_body + " ) & "
            # Defined after the fork, so the installer body keeps the real
            # sleep. The waits count logical seconds, so only their real pause
            # shrinks: at most 0.3 s, and none once the installer has exited.
            "pid=$!; sleep() { for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do "
            'kill -0 "$pid" 2>/dev/null || return 0; command sleep 0.02; done; }; '
            f'wait_inno_setup "$pid" "$LOG" Test {max_wait}; echo "returned $?"'
        )
        self.addCleanup(self.reap, pidfile)
        result = subprocess.run(
            ["/bin/bash", "-euc", script],
            cwd=ROOT,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(home),
                "TRACKMANIA_MAC_TITLE": "tmu",
                "TRACKMANIA_MAC_INSTALL_KILL_GRACE": "1",
            },
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        return result, pidfile

    @staticmethod
    def reap(pidfile):
        if not pidfile.exists():
            return
        for pid in pidfile.read_text().split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass

    @staticmethod
    def alive(pid):
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        return True

    def test_stubborn_installer_tree_is_killed_after_the_grace_period(self):
        body = (
            'printf "Installation process succeeded.\\nDeinitializing Setup.\\n" > "$LOG"; '
            "( trap '' TERM; exec sleep 120 ) & "
            'echo "$(sh -c "echo \\$PPID") $!" > "$PIDS"; '
            "trap '' TERM; while :; do sleep 1; done"
        )
        result, pidfile = self.run_wait(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("returned 0", result.stdout)
        self.assertIn("Stopping the installer processes that did not exit", result.stderr)
        pids = pidfile.read_text().split()
        self.assertEqual(len(pids), 2)
        for pid in pids:
            self.assertFalse(self.alive(pid), f"process {pid} survived")

    def test_installer_that_exits_after_wineserver_kill_needs_no_sigkill(self):
        body = (
            'printf "Installation process succeeded.\\nDeinitializing Setup.\\n" > "$LOG"; '
            'while [ ! -e "$STOP" ]; do sleep 0.2; done'
        )
        result, _ = self.run_wait(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("returned 0", result.stdout)
        self.assertNotIn("Stopping the installer processes", result.stderr)

    def test_cancelled_setup_that_lingers_is_stopped_and_reported(self):
        body = (
            'printf "Got EAbort exception.\\nDeinitializing Setup.\\nLog closed.\\n" > "$LOG"; '
            'while [ ! -e "$STOP" ]; do sleep 0.2; done'
        )
        result, _ = self.run_wait(body)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("returned", result.stdout)
        self.assertIn("Test setup was cancelled or stopped early", result.stderr)

    def test_a_longer_limit_can_be_given(self):
        body = 'while [ ! -e "$STOP" ]; do sleep 0.2; done'
        result, _ = self.run_wait(body, max_wait="2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Test installation timed out", result.stderr)


class InteractiveSetup(unittest.TestCase):
    """A setup the user clicks through keeps /DIR and /LOG but drops the silent switches."""

    def test_interactive_flags(self):
        script = (
            ". src/shell/lib/common.sh; . src/shell/lib/install/game.sh; "
            'run_wine() { printf "%s\\n" "$@"; }; '
            'TRACKMANIA_MAC_INNO_DIR="C:\\Games\\Here" run_interactive_installer /x/setup.exe Test; '
            'wait "$TRACKMANIA_MAC_INSTALLER_PID"'
        )
        result = subprocess.run(
            ["/bin/bash", "-euc", script],
            cwd=ROOT,
            env={"PATH": "/usr/bin:/bin", "HOME": "/tmp", "TRACKMANIA_MAC_TITLE": "tmn-eswc"},
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        notice, *arguments = result.stdout.splitlines()
        self.assertTrue(notice.startswith("The Test setup opens in its own window."), notice)
        self.assertEqual(
            arguments,
            [
                "/x/setup.exe",
                "/SP-",
                "/NORESTART",
                "/LOG=C:\\trackmania-mac-install.log",
                "/DIR=C:\\Games\\Here",
            ],
        )


UPDATES_DONE = "trackmania-mac-updates.done"
UPDATE_SHA = "8f42e6b0f9058360ce497363cbcbc022fd9d4385a84606db9b0d65a2abcdb5f7"
FINAL_SHA = "822def6627f020035ef0819cf9f85493e952a2efb450d23770b330311ad8109d"


class LayeredInstall(unittest.TestCase):
    """tmn-eswc: downloads first, the guided setup, its updates, then the overlay."""

    def run_install(self, extra_stubs=""):
        temporary = tempfile.TemporaryDirectory(prefix="trackmania-mac-layered-")
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name).resolve()
        script = (
            ". src/shell/lib/common.sh; . src/shell/lib/install/game.sh; "
            'step() { printf "%s\\n" "$*" >>"$HOME/steps"; }; '
            "download_pinned_installer() { step download-installer; }; "
            'download_verified() { step download "${2##*/}" "$3" "$4"; }; '
            'write_patched_setup() { step patch-setup "${1##*/}"; mkdir -p "$2"; printf "%s\\n" "$2/${1##*/}"; }; '
            'remove_inno_staging() { step remove-copy "${1##*/}"; rm -rf "$1"; }; '
            'run_interactive_installer() { step interactive "$(basename "${1%/*}")/${1##*/}" "$TRACKMANIA_MAC_INNO_DIR"; '
            'TRACKMANIA_MAC_INSTALLER_PID=0; mkdir -p "${GAME_EXE%/*}"; : >"$GAME_EXE"; }; '
            'run_released_installer() { step silent "${1##*/}"; TRACKMANIA_MAC_INSTALLER_PID=0; }; '
            'wait_inno_setup() { step wait "$3" "${4:-default}"; }; '
            "stop_prefix_wine() { step stop-installer-tree; }; "
            "stop_prefix_processes() { step stop; }; "
            'verify_file() { step verify-file "${1##*/}"; }; '
            'trackmania_mac_python() { step overlay "${@:3}"; test "$3" != stage; }; '
            'verify_installed_game() { step verify "$2"; }; '
            'mkdir -p "$TRACKMANIA_MAC_PREFIX/drive_c"; ' + extra_stubs + "install_game"
        )
        result = subprocess.run(
            ["/bin/bash", "-euc", script],
            cwd=ROOT,
            env={"PATH": "/usr/bin:/bin", "HOME": str(home), "TRACKMANIA_MAC_TITLE": "tmn-eswc"},
            text=True,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
        steps = home / "steps"
        return result, (steps.read_text().splitlines() if steps.exists() else []), home

    def test_steps_run_in_order(self):
        result, steps, home = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        cache = home / "Library/TrackManiaMacOS/cache/games/tmn-eswc"
        game_dir = (
            home / "Library/TrackManiaMacOS/games/tmn-eswc/prefix/drive_c/Program Files (x86)"
        ) / "TmNationsESWC"
        self.assertEqual(
            steps,
            [
                "download-installer",
                "download tmnationseswc_175_to_179_setup.exe "
                "8f42e6b0f9058360ce497363cbcbc022fd9d4385a84606db9b0d65a2abcdb5f7 19194902",
                "download Win10Patch.tar.gz "
                "b2ec4f34a0fc1009175792f9f2e3130bdf242379235a1ad4c50019117ebb7460 67468269",
                "patch-setup TmNationsESWC_Setup.exe",
                "interactive TmNationsESWC_Setup.inner/TmNationsESWC_Setup.exe "
                "C:\\Program Files (x86)\\TmNationsESWC",
                "wait TrackMania Nations ESWC 3600",
                "stop",
                "remove-copy TmNationsESWC_Setup.inner",
                "verify-file tmnationseswc_175_to_179_setup.exe",
                "silent tmnationseswc_175_to_179_setup.exe",
                "wait TrackMania Nations ESWC update tmnationseswc_175_to_179_setup.exe default",
                "overlay apply {} b2ec4f34a0fc1009175792f9f2e3130bdf242379235a1ad4c50019117ebb7460 "
                "{} --last TmNationsESWC.exe --remove tmn.exe --remove tmn.dll --remove tmn.dat".format(
                    cache / "Win10Patch.tar.gz", game_dir
                ),
                f"overlay nx-compat {game_dir} TmNationsESWC.exe binkw32.dll unicows.dll",
                f"overlay apply {game_dir}",
                "overlay seed {} {}".format(game_dir, ROOT / "config/game-settings.json"),
                "verify " + FINAL_SHA,
            ],
        )
        done = home / "Library/TrackManiaMacOS/games/tmn-eswc/prefix/drive_c" / UPDATES_DONE
        self.assertEqual(done.read_text(), UPDATE_SHA + "\n")
        self.assertIn("Adding the TrackMania Nations ESWC 1.8.0 game files", result.stdout)
        self.assertIn("Marking the game files as compatible with memory protection", result.stdout)
        self.assertIn("Patching the TrackMania Nations ESWC game executable", result.stdout)

    def test_a_settings_seed_that_fails_only_warns(self):
        result, steps, _ = self.run_install(
            'trackmania_mac_python() { step overlay "${@:3}"; '
            'test "$3" != stage && test "$3" != seed; }; '
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not write the default settings", result.stderr)
        self.assertEqual(steps[-1].split(" ", 1)[0], "verify")

    def test_a_setup_that_installed_elsewhere_stops_before_the_updates(self):
        result, steps, _ = self.run_install(
            "run_interactive_installer() { step interactive; TRACKMANIA_MAC_INSTALLER_PID=0; }; "
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("setup closed without installing into", result.stderr)
        self.assertIn("keep the suggested folder", result.stderr)
        self.assertEqual(steps[-2:], ["stop", "remove-copy TmNationsESWC_Setup.inner"])

    def test_a_changed_update_download_stops_before_it_runs(self):
        result, steps, _ = self.run_install(
            'verify_file() { step verify-file "${1##*/}"; return 1; }; '
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "The downloaded TrackMania Nations ESWC update tmnationseswc_175_to_179_setup.exe "
            "no longer matches its pinned checksum. Run install again to download it again.",
            result.stderr,
        )
        self.assertNotIn("silent tmnationseswc_175_to_179_setup.exe", steps)

    def test_a_partial_install_is_finished_without_the_setup(self):
        prepare = 'mkdir -p "${GAME_EXE%/*}"; : >"$GAME_EXE"; '
        result, steps, _ = self.run_install(
            prepare + 'verify_file() { step verify-file "${1##*/}"; test "$1" != "$GAME_EXE"; }; '
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Finishing the TMN 1.8.0 installation at", result.stdout)
        self.assertEqual(
            [step.split(" ", 1)[0] for step in steps],
            [
                "verify-file",
                "overlay",
                "download",
                "download",
                "verify-file",
                "silent",
                "wait",
                "overlay",
                "overlay",
                "overlay",
                "overlay",
                "verify",
            ],
        )
        self.assertEqual(steps[-2].split(" ", 2)[:2], ["overlay", "seed"])
        self.assertNotIn("download-installer", steps)
        self.assertFalse(any(step.startswith("interactive") for step in steps))

    def finish(self, stage):
        """An install whose executable is at STAGE (exe_patch stage prints it)."""
        prepare = 'mkdir -p "${GAME_EXE%/*}"; : >"$GAME_EXE"; '
        return self.run_install(
            prepare
            + 'verify_file() { step verify-file "${1##*/}"; test "$1" != "$GAME_EXE"; }; '
            + 'trackmania_mac_python() { step overlay "${@:3}"; '
            + 'if test "$3" = stage; then echo '
            + stage
            + "; fi; }; "
        )

    def test_an_install_without_the_flag_or_the_patch_gets_the_last_steps(self):
        for stage in ("nx", "patch"):
            with self.subTest(stage=stage):
                result, steps, _ = self.finish(stage)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Finishing the TMN 1.8.0 installation at", result.stdout)
                self.assertEqual(
                    [step.split(" ", 2)[:2] for step in steps],
                    [
                        ["verify-file", "TmNationsESWC.exe"],
                        ["overlay", "stage"],
                        ["overlay", "nx-compat"],
                        ["overlay", "apply"],
                        ["overlay", "seed"],
                        ["verify", FINAL_SHA],
                    ],
                )

    def test_an_unknown_executable_gets_every_step_after_the_setup(self):
        result, steps, _ = self.finish("unknown")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("silent tmnationseswc_175_to_179_setup.exe", steps)
        self.assertTrue(
            any(step.startswith("overlay apply /") and "--last" in step for step in steps)
        )

    def test_an_update_already_recorded_is_not_run_again(self):
        prepare = (
            'mkdir -p "${GAME_EXE%/*}"; : >"$GAME_EXE"; '
            'printf "%s\\n" other '
            + UPDATE_SHA
            + ' >"$TRACKMANIA_MAC_PREFIX/drive_c/'
            + UPDATES_DONE
            + '"; '
        )
        result, steps, home = self.run_install(
            prepare + 'verify_file() { step verify-file "${1##*/}"; test "$1" != "$GAME_EXE"; }; '
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "update tmnationseswc_175_to_179_setup.exe is already installed", result.stdout
        )
        kinds = [step.split(" ", 1)[0] for step in steps]
        self.assertNotIn("silent", kinds)
        self.assertNotIn("wait", kinds)
        self.assertIn("overlay", kinds)
        done = home / "Library/TrackManiaMacOS/games/tmn-eswc/prefix/drive_c" / UPDATES_DONE
        self.assertEqual(done.read_text().split(), ["other", UPDATE_SHA])

    RECORDED = f'echo {UPDATE_SHA} >"$TRACKMANIA_MAC_PREFIX/drive_c/{UPDATES_DONE}"; '

    def done_file(self, home):
        return home / "Library/TrackManiaMacOS/games/tmn-eswc/prefix/drive_c" / UPDATES_DONE

    def test_a_setup_run_again_repeats_the_updates(self):
        present = 'mkdir -p "${GAME_EXE%/*}"; : >"$GAME_EXE"; TRACKMANIA_MAC_REINSTALL=1; '
        for label, extra in (("game folder gone", ""), ("reinstall", present)):
            with self.subTest(label):
                result, steps, home = self.run_install(self.RECORDED + extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("silent tmnationseswc_175_to_179_setup.exe", steps)
                self.assertEqual(self.done_file(home).read_text(), UPDATE_SHA + "\n")

    def test_a_failure_before_the_setup_keeps_the_update_record(self):
        for label, failing in (
            ("download", "download_verified() { return 1; }; "),
            ("setup patch", "write_patched_setup() { return 1; }; "),
        ):
            with self.subTest(label):
                result, _, home = self.run_install(self.RECORDED + failing)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.done_file(home).read_text(), UPDATE_SHA + "\n")

    def test_a_stopped_setup_runs_again_before_the_updates(self):
        # The first run stops after the setup wrote the executable, before its
        # log says it succeeded. The updates of the install before are still recorded.
        stopped = (
            'wait_inno_setup() { if test ! -e "$HOME/stopped"; then : >"$HOME/stopped"; exit 1; fi; }; '
            "(install_game) || echo stopped; "
        )
        result, steps, _ = self.run_install(self.RECORDED + stopped)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("stopped", result.stdout)
        kinds = [step.split(" ", 1)[0] for step in steps]
        self.assertEqual(
            [kind for kind in kinds if kind in ("interactive", "silent")],
            ["interactive", "interactive", "silent"],
        )

    def test_a_failed_update_is_not_recorded(self):
        result, _, home = self.run_install(
            'wait_inno_setup() { step wait "$3"; case "$3" in *update*) return 1 ;; esac; }; '
        )
        self.assertNotEqual(result.returncode, 0)
        done = home / "Library/TrackManiaMacOS/games/tmn-eswc/prefix/drive_c" / UPDATES_DONE
        self.assertFalse(done.exists())

    def test_a_partial_install_after_a_failed_setup_runs_the_setup_again(self):
        # The setup's log does not record success, so the base install is redone.
        prepare = (
            'mkdir -p "${GAME_EXE%/*}"; : >"$GAME_EXE"; '
            'printf "Got EAbort exception.\\n" '
            '>"$TRACKMANIA_MAC_PREFIX/drive_c/trackmania-mac-install.log"; '
        )
        result, steps, _ = self.run_install(prepare)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("download-installer", steps)
        self.assertTrue(any(step.startswith("interactive") for step in steps))

    def test_a_failed_overlay_stops_the_install(self):
        result, steps, _ = self.run_install("trackmania_mac_python() { return 1; }; ")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not add the TrackMania Nations ESWC game files.", result.stderr)
        self.assertNotIn("verify", [step.split(" ", 1)[0] for step in steps])

    def test_a_failed_nx_compat_step_stops_the_install(self):
        result, steps, _ = self.run_install(
            'trackmania_mac_python() { case "$2" in *pe_flags) return 1 ;; esac; }; '
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not update the TrackMania Nations ESWC game files.", result.stderr)
        self.assertNotIn("verify", [step.split(" ", 1)[0] for step in steps])


if __name__ == "__main__":
    unittest.main()


class FinishPending(unittest.TestCase):
    def test_a_missing_executable_is_not_pending_and_asks_nothing(self):
        with tempfile.TemporaryDirectory(prefix="trackmania-mac-pending-") as home:
            result = subprocess.run(
                [
                    "/bin/bash",
                    "-euc",
                    ". src/shell/lib/common.sh; "
                    'trackmania_mac_python() { echo "asked $*" >&2; return 1; }; '
                    "if game_exe_finish_pending; then echo pending; else echo not pending; fi",
                ],
                cwd=ROOT,
                env={"PATH": "/usr/bin:/bin", "HOME": home, "TRACKMANIA_MAC_TITLE": "tmn-eswc"},
                text=True,
                capture_output=True,
                timeout=SUBPROCESS_TIMEOUT,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((result.stdout, result.stderr), ("not pending\n", ""))


class UpdateStages(unittest.TestCase):
    """update: a pinned build that only lacks its last install steps is finished, not reinstalled."""

    def run_update(self, pending):
        with tempfile.TemporaryDirectory(prefix="trackmania-mac-update-") as home:
            script = (
                ". src/shell/lib/common.sh; . src/shell/lib/commands/maintain.sh; "
                "ensure_title_icon() { :; }; verify_file() { return 1; }; "
                "directx_is_current() { :; }; openal_is_current() { :; }; "
                f"game_exe_finish_pending() {{ return {0 if pending else 1}; }}; "
                'exec() { printf "install reinstall=%s\\n" "${TRACKMANIA_MAC_REINSTALL:-0}"; exit 0; }; '
                'mkdir -p "${GAME_EXE%/*}"; : >"$GAME_EXE"; update_game'
            )
            return subprocess.run(
                ["/bin/bash", "-euc", script],
                cwd=ROOT,
                env={"PATH": "/usr/bin:/bin", "HOME": home, "TRACKMANIA_MAC_TITLE": "tmn-eswc"},
                text=True,
                capture_output=True,
                timeout=SUBPROCESS_TIMEOUT,
            )

    def test_a_pending_build_is_finished_by_install(self):
        result = self.run_update(pending=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["install reinstall=0"])

    def test_any_other_executable_is_reinstalled(self):
        result = self.run_update(pending=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "install reinstall=1")
