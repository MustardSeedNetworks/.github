#!/usr/bin/env python3
"""Self-tests for the file-size repo check."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")
LIMITS = {"MAX_GO_LINES": "3", "MAX_TEST_LINES": "4", "MAX_TS_LINES": "2"}


class FileSizeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(self, path: str, lines: int) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n" * lines, encoding="utf-8")

    def baseline(self, text: str) -> None:
        self.write("scripts/file-size-baseline.txt", 0)
        (self.root / "scripts/file-size-baseline.txt").write_text(
            text, encoding="utf-8"
        )

    def check(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(RUN), "file-size"],
            cwd=self.root,
            env={**os.environ, **LIMITS},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_files_within_their_limits_pass(self) -> None:
        self.write("main.go", 3)
        self.write("main_test.go", 4)
        self.write("ui/src/app.ts", 2)
        self.assertEqual(self.check().returncode, 0)

    def test_a_tracked_executable_fails(self) -> None:
        for kind, head in (
            ("Mach-O", b"\xcf\xfa\xed\xfe\x0c\0\0\1"),
            ("ELF", b"\x7fELF\2\1\1\0"),
            ("PE", b"MZ\x90\0\3\0\0\0"),
        ):
            with self.subTest(kind=kind):
                self.setUp()
                (self.root / "cmd").mkdir()
                (self.root / "cmd/daemon").write_bytes(head)
                self.assertEqual(self.check().returncode, 0, "untracked build output is fine")
                subprocess.run(
                    ["git", "add", "--force", "cmd/daemon"], cwd=self.root, check=True
                )
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn("cmd/daemon", result.stdout)

    def test_text_that_starts_with_mz_passes(self) -> None:
        (self.root / "notes.txt").write_text("MZ is the DOS header.\n", encoding="utf-8")
        subprocess.run(["git", "add", "--force", "notes.txt"], cwd=self.root, check=True)
        self.assertEqual(self.check().returncode, 0)

    def test_each_type_has_its_own_limit(self) -> None:
        for path, lines in (("main.go", 4), ("main_test.go", 5), ("ui/src/app.tsx", 3)):
            with self.subTest(path=path):
                self.setUp()
                self.write(path, lines)
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn(path, result.stdout)

    def test_generated_code_is_not_counted(self) -> None:
        self.write("gen/api.go", 50)
        self.write("ui/src/gen/api.ts", 50)
        self.write("ui/src/api.generated.ts", 50)
        self.assertEqual(self.check().returncode, 0)

    def test_baseline_grants_a_maximum_that_may_shrink_but_not_grow(self) -> None:
        self.write("big.go", 5)
        self.baseline("big.go 5\n")
        self.assertEqual(self.check().returncode, 0)
        self.write("big.go", 6)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("grew past its baselined maximum of 5", result.stdout)

    def test_invalid_baselines_are_refused(self) -> None:
        self.write("big.go", 5)
        for text in (
            "big.go five\n",
            "missing.go 9\n",
            "README.md 9\n",
            "big.go 5\nbig.go 5\n",
        ):
            with self.subTest(baseline=text):
                self.baseline(text)
                self.assertEqual(self.check().returncode, 1)


if __name__ == "__main__":
    unittest.main()
