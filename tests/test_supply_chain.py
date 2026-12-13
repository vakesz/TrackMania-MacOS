from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [
    p
    for p in sorted((ROOT / "src").rglob("*"))
    if p.is_file()
    and "swift" not in p.relative_to(ROOT / "src").parts
    and p.suffix not in (".pyc", ".png", ".svg")
]
SHELL_CURL = re.compile(r"(?<![\w./-])curl\s+(?![\s]|-q\s)")
# A Python command list starts with "curl", "/usr/bin/curl" or a CURL constant.
PYTHON_CURL_START = r"""(?:['"](?:/usr/bin/)?curl['"]|\bCURL)\s*,"""
PYTHON_CURL = re.compile(PYTHON_CURL_START + r"""\s*(?!\s|['"]-q['"])""")


class CurlIgnoresUserConfig(unittest.TestCase):
    """curl reads ~/.curlrc unless -q is its first argument."""

    def test_every_curl_invocation_starts_with_q(self):
        invocations = 0
        offenders = []
        for path in SOURCES:
            try:
                lines = path.read_text().splitlines()
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(lines, 1):
                if line.lstrip().startswith("#"):
                    continue
                if path.suffix == ".py":
                    invocations += len(re.findall(PYTHON_CURL_START, line))
                    bad = PYTHON_CURL.search(line)
                else:
                    invocations += len(re.findall(r"(?<![\w./-])curl\s+-", line))
                    bad = SHELL_CURL.search(line)
                if bad:
                    offenders.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
        self.assertGreaterEqual(invocations, 3)
        self.assertEqual(offenders, [])


class UnpinnedDownloads(unittest.TestCase):
    """Labelled exception to pinning: Ubisoft Connect's and Openplanet's installers.

    The vendors publish only their latest build, so no hash can be pinned. Trust is
    https plus the host allow-list plus, where the vendor signs (Ubisoft), an
    Authenticode signature from the expected publisher chained to a pinned root.
    Openplanet's installer is not signed: https and the allow-list alone.
    """

    def setUp(self):
        import sys

        sys.path.insert(0, str(ROOT / "src/python"))
        from trackmania_mac.install import authenticode, connect, unpinned

        self.authenticode, self.connect, self.unpinned = authenticode, connect, unpinned

    def test_only_the_two_vendor_installers_are_unpinned(self):
        unpinned = self.unpinned
        self.assertEqual(set(unpinned.SOURCES), {"ubisoft-connect", "openplanet"})
        self.assertEqual(
            unpinned.ALLOWED_HOSTS, {"static3.cdn.ubi.com", "cdn.openplanet.dev", "openplanet.dev"}
        )
        # Each download may come from its own host only.
        self.assertEqual(
            {kind: (source.host, source.version_host) for kind, source in unpinned.SOURCES.items()},
            {
                "ubisoft-connect": ("static3.cdn.ubi.com", None),
                "openplanet": ("cdn.openplanet.dev", "openplanet.dev"),
            },
        )
        self.assertEqual(
            unpinned.SOURCES["ubisoft-connect"].publishers, {"UBISOFT ENTERTAINMENT INC."}
        )
        # The labelled exception: Openplanet's installer carries no signature.
        self.assertIsNone(unpinned.SOURCES["openplanet"].publishers)
        for source in unpinned.SOURCES.values():
            for url in filter(None, (source.url, source.version_page)):
                with self.subTest(url=url):
                    self.assertTrue(url.startswith("https://"))
                    self.assertIn(url.split("/")[2], (source.host, source.version_host))
        # openplanet.dev serves only the version page, which is parsed, never run.
        self.assertTrue(
            unpinned.SOURCES["openplanet"].url.startswith("https://cdn.openplanet.dev/")
        )

    def test_the_python_downloads_run_the_system_curl(self):
        # By absolute path: a curl earlier in PATH is never run.
        self.assertEqual(self.unpinned.CURL, "/usr/bin/curl")
        self.assertEqual(self.connect.CURL, "/usr/bin/curl")
        for module in (self.unpinned, self.connect):
            text = Path(module.__file__).read_text()
            with self.subTest(module=module.__name__):
                self.assertNotRegex(text, r"""['"]curl['"]\s*,""")
                self.assertRegex(text, r"""\[\s*CURL\s*,\s*['"]-q['"]""")

    def test_only_the_connect_flows_fetch_unpinned_files(self):
        allowed = {
            "src/shell/lib/install/connect.sh",
            "src/shell/lib/commands/connect.sh",
            "src/python/trackmania_mac/install/unpinned.py",
        }
        users = {
            str(path.relative_to(ROOT))
            for path in SOURCES
            if path.suffix in (".sh", ".py", "")
            and re.search(r"fetch_unpinned|unpinned\.fetch|unpinned fetch", path.read_text())
        }
        self.assertLessEqual(users, allowed)
        self.assertIn("src/shell/lib/install/connect.sh", users)

    def test_the_download_check_is_the_only_plain_http_address(self):
        text = (ROOT / "src/python/trackmania_mac/install/connect.py").read_text()
        self.assertEqual(re.findall(r"http://[^\s\"']+", text), [self.connect.DOWNLOAD_CHECK_URL])
        # Only the headers are kept; the body is never saved or run.
        self.assertIn("--max-filesize", text)

    def test_the_pinned_root_is_shipped_with_the_launcher(self):
        payload = (ROOT / "src/shell/lib/apps/payload.sh").read_text()
        self.assertIn("config/trust/", payload)
        self.assertTrue(self.authenticode.DEFAULT_ROOT.is_file())


WORKFLOW = ROOT / ".github/workflows/release-hub.yml"


def release_jobs():
    """Split the release workflow into {job name: text}, comments removed."""
    lines = [
        re.sub(r"\s+#.*$", "", line)
        for line in WORKFLOW.read_text().splitlines()
        if not line.lstrip().startswith("#")
    ]
    jobs, name = {}, None
    in_jobs = False
    for line in lines:
        if re.match(r"^jobs:\s*$", line):
            in_jobs = True
        elif in_jobs and re.match(r"^\S", line):
            in_jobs = False
        match = re.match(r"^  ([\w-]+):\s*$", line) if in_jobs else None
        if match:
            name = match.group(1)
            jobs[name] = []
        elif in_jobs and name:
            jobs[name].append(line)
    return {key: "\n".join(value) for key, value in jobs.items()}


class ReleaseWorkflowSeparation(unittest.TestCase):
    """Build, sign and publish stay in separate jobs with separate privileges."""

    @classmethod
    def setUpClass(cls):
        cls.jobs = release_jobs()
        cls.text = "\n".join(cls.jobs.values())

    def test_three_jobs(self):
        self.assertEqual(set(self.jobs), {"build", "sign", "publish"})

    def test_only_publish_can_write(self):
        for name, body in self.jobs.items():
            with self.subTest(job=name):
                self.assertIn("permissions:", body)
                self.assertEqual("contents: write" in body, name == "publish")

    def test_build_has_no_secrets_or_environment(self):
        build = self.jobs["build"]
        self.assertNotIn("secrets.", build)
        self.assertNotIn("environment:", build)
        self.assertIn("package-app.sh build-unsigned", build)

    def test_sign_is_gated_and_builds_nothing(self):
        sign = self.jobs["sign"]
        self.assertIn("environment: release", sign)
        self.assertIn("package-app.sh sign", sign)
        for forbidden in (
            "swift ",
            "setup-uv",
            "uv python",
            "uv run",
            "uv sync",
            "make ",
            "build-unsigned",
            "package-app.sh appbundle",
            "package-app.sh zip",
            "package-app.sh all",
            "pip ",
            "brew ",
        ):
            self.assertNotIn(forbidden, sign)
        self.assertIn("needs.build.outputs.app_sha256", sign)

    def test_publish_runs_no_repository_code_and_never_clobbers(self):
        publish = self.jobs["publish"]
        self.assertIn("startsWith(github.ref, 'refs/tags/v')", publish)
        self.assertNotIn("actions/checkout", publish)
        self.assertNotIn("secrets.", publish)
        self.assertIn("gh release upload", publish)
        self.assertNotIn("--clobber", self.text)

    def test_actions_are_pinned_and_credentials_not_persisted(self):
        uses = re.findall(r"uses:\s*(\S+)", self.text)
        self.assertTrue(uses)
        for action in uses:
            self.assertRegex(action, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
        self.assertEqual(
            self.text.count("persist-credentials: false"), self.text.count("actions/checkout@")
        )

    def test_no_event_payload_is_interpolated(self):
        self.assertNotIn("github.event.", self.text)


class WorkflowPinning(unittest.TestCase):
    """Every workflow pins actions and credentials the way the release one does."""

    def test_all_workflows_pin_actions_and_do_not_persist_credentials(self):
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            with self.subTest(workflow=path.name):
                text = path.read_text()
                uses = re.findall(r"uses:\s*(\S+)", text)
                self.assertTrue(uses)
                for action in uses:
                    self.assertRegex(action, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
                self.assertEqual(
                    text.count("persist-credentials: false"),
                    text.count("actions/checkout@"),
                )
                self.assertIn("contents: read", text.split("jobs:")[0])

    def test_release_jobs_have_timeouts(self):
        for name, body in release_jobs().items():
            with self.subTest(job=name):
                self.assertIn("timeout-minutes:", body)


if __name__ == "__main__":
    unittest.main()
