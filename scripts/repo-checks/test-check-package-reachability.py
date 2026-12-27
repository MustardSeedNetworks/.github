#!/usr/bin/env python3
"""Self-tests for the package-reachability repo check."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")
MODULE = "example.test/product"


class PackageReachabilityTest(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.write("go.mod", f"module {MODULE}\n\ngo 1.24\n")
        self.write("scripts/package-reachability-baseline.txt", "")
        self.write("cmd/app/main.go", self.go("main", "store") + "func main() {}\n")
        self.write("store/store.go", self.go("store"))

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    @staticmethod
    def go(package: str, *imports: str) -> str:
        lines = [f'import _ "{MODULE}/{name}"\n' for name in imports]
        return f"package {package}\n\n" + "".join(lines)

    def check(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(RUN), "package-reachability"],
            cwd=self.root,
            env={**os.environ, "GOWORK": "off", "GOFLAGS": ""},
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_unreachable(self, *packages: str) -> None:
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for package in packages:
            self.assertIn(f"\n  {package}\n", result.stdout)

    def assert_passes(self, helpers: int) -> None:
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"{helpers} test helpers", result.stdout)

    def test_a_package_that_the_program_uses_passes(self) -> None:
        self.assert_passes(helpers=0)

    def test_a_package_that_nothing_uses_fails(self) -> None:
        self.write("lost/lost.go", self.go("lost"))
        self.assert_unreachable("lost")

    def test_a_helper_that_only_tests_import_passes(self) -> None:
        self.write("storetest/helper.go", self.go("storetest"))
        for package in ("store", "store_test"):
            with self.subTest(package=package):
                self.write("store/store_test.go", self.go(package, "storetest"))
                self.assert_passes(helpers=1)

    def test_a_helper_that_only_a_windows_test_imports_passes(self) -> None:
        self.write("storetest/helper.go", self.go("storetest"))
        self.write("store/store_windows_test.go", self.go("store", "storetest"))
        self.assert_passes(helpers=1)

    def test_a_helper_that_a_program_file_also_imports_fails(self) -> None:
        self.write("storetest/helper.go", self.go("storetest"))
        self.write("store/store_test.go", self.go("store", "storetest"))
        self.write("lost/lost.go", self.go("lost", "storetest"))
        self.assert_unreachable("lost", "storetest")

    def test_a_helper_that_only_its_own_tests_import_fails(self) -> None:
        self.write("storetest/helper.go", self.go("storetest"))
        self.assert_unreachable("storetest")
        self.write("storetest/helper_test.go", self.go("storetest_test", "storetest"))
        self.assert_unreachable("storetest")

    def test_a_package_without_the_name_of_a_helper_fails(self) -> None:
        self.write("fixtures/fixtures.go", self.go("fixtures"))
        self.write("store/store_test.go", self.go("store", "fixtures"))
        self.assert_unreachable("fixtures")

    def test_a_listed_package_still_passes(self) -> None:
        self.write("lost/lost.go", self.go("lost"))
        self.write("scripts/package-reachability-baseline.txt", "lost   # reason\n")
        self.assert_passes(helpers=0)


if __name__ == "__main__":
    unittest.main()
