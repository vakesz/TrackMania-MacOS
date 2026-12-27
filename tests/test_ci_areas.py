"""Which check.yml jobs a change runs (.github/scripts/ci-areas.sh)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github/scripts/ci-areas.sh"
JOBS = ("scripts", "package", "swift", "c-helpers", "x87", "patch-apply")


def areas(*paths: str) -> set[str]:
    result = subprocess.run(
        [str(SCRIPT)],
        input="".join(path + "\n" for path in paths),
        capture_output=True,
        text=True,
        check=True,
    )
    pairs = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert set(pairs) == set(JOBS), pairs
    return {job for job, value in pairs.items() if value == "true"}


SCRIPTS = {"scripts"}
ALL = set(JOBS)
CASES = (
    # Docs, the website and the GitHub forms run nothing.
    (set(), ("website/index.html", "docs/runtime.md", "docs/images/hub.png", "README.md")),
    (set(), (".github/SECURITY.md", ".github/workflows/pages.yml")),
    (set(), ()),
    ({"scripts", "package", "swift"}, ("src/swift/Sources/TrackManiaHub/HubApp.swift",)),
    (
        {"scripts", "package"},
        (
            "src/shell/tools/package-app.sh",
            "src/shell/lib/apps/payload.sh",
            "assets/titles/tmnf.svg",
            "assets/branding/AppIcon.icon/icon.json",
            "tests/test_hub_package.py",
        ),
    ),
    ({"scripts", "package", "x87"}, ("pyproject.toml",)),
    (
        SCRIPTS,
        (
            "src/python/trackmania_mac/hub/run.py",
            "src/shell/lib/commands/maintain.sh",
            "config/titles/tmu.json",
            "tests/fixtures/notes.md",
            # Other executable patches.
            "src/python/trackmania_mac/build/tmo_version_call_builder.py",
            "config/exe-patches/tm-original/version-call.json",
            # Files that tests read, and unknown files.
            "website/assets/titles/tmnf.svg",
            ".github/ISSUE_TEMPLATE/bug_report.yml",
            ".github/ISSUE_TEMPLATE/feature_request.yml",
            ".gitattributes",
            ".github/workflows/release-hub.yml",
        ),
    ),
    (
        {"scripts", "patch-apply"},
        (
            # The runtime patches and the test that applies them.
            "patches/wine/0013-wow64cpu-rosetta-far-call-return.patch",
            "patches/dxvk-x32/0001-dxgi-copy-the-whole-adapter-description.patch",
            "patches/dxvk-x64/0004-dxvk-fetch-descriptor-sets-in-batches.patch",
            "patches/dxvk-x64/standin-shaders.c",
            "tests/test_runtime_patches.py",
        ),
    ),
    (
        {"scripts", "c-helpers"},
        (
            "src/c/session.c",
            "src/c/connect-idle.c",
            "src/python/trackmania_mac/session/monitor.py",
            "src/c/eswc-sse-particles/entry.s",
            "src/python/trackmania_mac/build/sse_particles_builder.py",
            "config/exe-patches/tmn-eswc/sse-particles.json",
        ),
    ),
    (
        {"scripts", "c-helpers", "patch-apply"},
        ("src/python/trackmania_mac/build/runtime_builder.py",),
    ),
    ({"scripts", "swift"}, ("tests/fixtures/hub/snapshot.json",)),
    (
        {"scripts", "x87", "patch-apply"},
        ("config/sources.json",),
    ),
    (
        {"scripts", "x87"},
        (
            "tests/test_x87_patch.py",
            "patches/x87sidecar/0001-fix.patch",
            "uv.lock",
        ),
    ),
    (
        ALL,
        (
            ".github/workflows/check.yml",
            ".github/scripts/ci-areas.sh",
            ".github/scripts/already-checked.sh",
            "Makefile",
        ),
    ),
)


class CiAreaTests(unittest.TestCase):
    def test_each_path_runs_exactly_its_jobs(self):
        for expected, paths in CASES:
            # Every path alone, except the empty change.
            for path in paths or (None,):
                with self.subTest(path=path):
                    self.assertEqual(areas(*(path,) * bool(path)), expected)

    def test_a_mixed_change_runs_the_union(self):
        self.assertEqual(
            areas("website/index.html", "src/swift/Sources/A.swift"),
            {"scripts", "package", "swift"},
        )
        self.assertEqual(areas("src/c/session.c", "uv.lock"), {"scripts", "c-helpers", "x87"})

    def test_every_check_workflow_job_reads_an_area_output(self):
        workflow = (ROOT / ".github/workflows/check.yml").read_text()
        for job in JOBS:
            with self.subTest(job=job):
                self.assertIn(f"needs.changes.outputs.{job} == 'true'", workflow)

    def test_the_required_check_covers_both_macos_26_jobs(self):
        # The branch rules require `check`, which GitHub counts as passed when skipped.
        workflow = (ROOT / ".github/workflows/check.yml").read_text()
        job = workflow.split("\n  check:\n")[1].split("\n  c-helpers:")[0]
        self.assertIn("needs: [scripts, package]", job)
        self.assertIn("if: ${{ always() }}", job)


MERGED, HEAD, TREE = "a" * 40, "b" * 40, "c" * 40


class AlreadyCheckedTests(unittest.TestCase):
    """already-checked.sh with a stand-in `gh` that answers each API path."""

    def passes(self, **answers: str) -> bool:
        replies = {"pulls": HEAD, "merged": TREE, "head": TREE, "runs": "1"} | answers
        with tempfile.TemporaryDirectory() as folder:
            gh = Path(folder) / "gh"
            gh.write_text(
                f"""#!/bin/bash
case "$2" in
  repos/o/r/commits/{MERGED}/pulls) reply='{replies["pulls"]}' ;;
  repos/o/r/git/commits/{MERGED}) reply='{replies["merged"]}' ;;
  repos/o/r/git/commits/{HEAD}) reply='{replies["head"]}' ;;
  *check.yml/runs*head_sha={HEAD}*event=pull_request*status=success*) reply='{replies["runs"]}' ;;
  *) reply=error ;;
esac
test "$reply" != error || exit 1
printf '%s\\n' "$reply"
"""
            )
            gh.chmod(0o755)
            result = subprocess.run(
                [str(ROOT / ".github/scripts/already-checked.sh"), "o/r", MERGED],
                env={"PATH": f"{folder}:{os.environ['PATH']}"},
                capture_output=True,
                text=True,
                check=False,
            )
        return result.returncode == 0

    def test_only_an_identical_tree_with_a_passed_run_counts(self):
        self.assertTrue(self.passes())
        for answers in (
            {"pulls": ""},  # pushed directly
            {"head": "d" * 40},  # main had moved on
            {"runs": "0"},  # failed, cancelled or never ran
            {"merged": "", "head": ""},
        ):
            with self.subTest(answers):
                self.assertFalse(self.passes(**answers))

    def test_an_api_error_runs_the_checks(self):
        for name in ("pulls", "merged", "head", "runs"):
            with self.subTest(name):
                self.assertFalse(self.passes(**{name: "error"}))


if __name__ == "__main__":
    unittest.main()
