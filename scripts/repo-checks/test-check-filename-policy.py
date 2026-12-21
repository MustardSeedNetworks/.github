#!/usr/bin/env python3
"""Self-tests for the filename-policy repo check."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")


class FilenamePolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(self, path: str, *, track: bool = True) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("package x\n", encoding="utf-8")
        if track:
            subprocess.run(["git", "add", "--force", path], cwd=self.root, check=True)

    def check(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(RUN), "filename-policy"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_monolith_prefixes_inside_internal_api_pass(self) -> None:
        self.write("internal/api/handlers_health.go")
        self.write("internal/api/jobs_scan.go")
        self.assertEqual(self.check().returncode, 0)

    def test_eponymous_package_file_passes(self) -> None:
        self.write("internal/platform/jobs/jobs_test.go")
        self.write("cmd/handlers/handlers_main.go")
        self.assertEqual(self.check().returncode, 0)

    def test_prefix_outside_internal_api_fails(self) -> None:
        self.write("internal/health/handlers_health_api.go")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("internal/health/handlers_health_api.go", result.stdout)

    def test_untracked_file_is_caught_before_commit(self) -> None:
        self.write("internal/scan/jobs_scan.go", track=False)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("internal/scan/jobs_scan.go", result.stdout)

    def test_ignored_and_vendored_files_are_skipped(self) -> None:
        (self.root / ".gitignore").write_text(".cache/\n", encoding="utf-8")
        self.write(".cache/go/pkg/mod/x/handlers_x.go", track=False)
        self.write("vendor/example.com/x/handlers_x.go")
        self.assertEqual(self.check().returncode, 0)


if __name__ == "__main__":
    unittest.main()
