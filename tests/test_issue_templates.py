"""The issue forms list every supported title and no unsupported one."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORMS = ROOT / ".github/ISSUE_TEMPLATE"
TITLES = [json.loads(p.read_text()) for p in sorted((ROOT / "config/titles").glob("*.json"))]
SUPPORTED = [t["name"] for t in TITLES if t["status"] == "supported"]
UNSUPPORTED = [t["name"] for t in TITLES if t["status"] != "supported"]


def title_options(form: str) -> list[str]:
    """The options of the dropdown with id 'title', read line by line."""
    lines = (FORMS / form).read_text().splitlines()
    start = lines.index("    id: title")
    options: list[str] = []
    collecting = False
    for line in lines[start:]:
        if line.strip() == "options:":
            collecting = True
        elif collecting and line.strip().startswith("- "):
            options.append(line.strip()[2:])
        elif collecting:
            break
    return options


class IssueTemplateTests(unittest.TestCase):
    def test_forms_list_every_supported_title(self):
        self.assertTrue(SUPPORTED)
        for form in ("bug_report.yml", "feature_request.yml"):
            options = title_options(form)
            for name in SUPPORTED:
                with self.subTest(form=form, title=name):
                    self.assertIn(name, options)

    def test_forms_list_no_unsupported_title(self):
        for form in ("bug_report.yml", "feature_request.yml"):
            options = title_options(form)
            for name in UNSUPPORTED:
                with self.subTest(form=form, title=name):
                    self.assertNotIn(name, options)

    def test_bug_report_ends_with_other(self):
        self.assertEqual(title_options("bug_report.yml")[-1], "Other")


if __name__ == "__main__":
    unittest.main()
