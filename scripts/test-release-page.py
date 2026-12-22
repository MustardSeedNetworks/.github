#!/usr/bin/env python3
"""Self-test for release-page.py, on the throwaway repository the
check-release-notes.py self-test builds."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fixture", HERE / "repo-checks" / "test-check-release-notes.py")
assert spec is not None and spec.loader is not None
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)

SECTION = """## [0.2.0](https://github.com/o/r/compare/v0.1.0...v0.2.0) (2026-01-01)


### ⚠ BREAKING CHANGES

* enter the license key again

### Bug Fixes

* move the license file (#2)

## [0.1.0](https://github.com/o/r/compare/v0.0.1...v0.1.0) (2025-01-01)

### Features

* the old release
"""


class ReleasePage(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = fixture.Repo()
        self.addCleanup(self.repo.close)

    def note(self, name: str, text: str) -> None:
        path = self.repo.root / "docs" / "upgrade-notes" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def page(self, tag: str = "v0.2.0") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            (sys.executable, str(HERE / "release-page.py"), tag),
            cwd=self.repo.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_breaking_changes_come_first_and_other_versions_stay_out(self) -> None:
        self.repo.commit("fix!: move the license file (#2)\n\nBREAKING CHANGE: enter the license key again")
        self.repo.changelog(SECTION)
        result = self.page()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("### ⚠ BREAKING CHANGES\n"), result.stdout)
        self.assertNotIn("the old release", result.stdout)
        self.assertTrue(result.stdout.endswith("compare/v0.1.0...v0.2.0\n"), result.stdout)

    def test_only_this_versions_upgrade_notes_are_on_top(self) -> None:
        self.note("old.md", "Do the old thing.\n")
        self.repo.commit("fix: something (#5)")
        self.repo.git("tag", "v0.1.1")
        self.note("license.md", "- Enter the key once.\n")
        self.note("README.md", "How to write one.\n")
        self.repo.commit("fix!: enter the license key again (#2)")
        self.repo.changelog(SECTION)
        result = self.page()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(
            result.stdout.startswith("## Before you upgrade\n\n- Enter the key once.\n\n### ⚠"), result.stdout
        )
        self.assertNotIn("old thing", result.stdout)
        self.assertNotIn("How to write", result.stdout)

    def test_a_hidden_breaking_change_writes_no_page(self) -> None:
        self.repo.commit("fix!: refuse to start without a database (#2)")
        self.repo.changelog(SECTION)
        result = self.page()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("refuse to start without a database", result.stderr)

    def test_a_version_without_a_section_writes_no_page(self) -> None:
        self.repo.commit("fix: something (#2)")
        self.repo.git("tag", "v0.2.0")
        self.repo.commit("docs: a changelog (#3)")
        (self.repo.root / "CHANGELOG.md").write_text("# Changelog\n")
        self.repo.commit("docs: no section (#4)")
        self.repo.git("tag", "v0.3.0")
        result = self.page("v0.3.0")
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("no section", result.stderr)


if __name__ == "__main__":
    unittest.main()
