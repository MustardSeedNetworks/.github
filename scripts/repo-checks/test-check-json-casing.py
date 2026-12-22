#!/usr/bin/env python3
"""Self-tests for the json-casing repo check."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")


class JsonCasingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.write("scripts/json-casing-dirs.txt", "# wire types\ninternal/api\n")
        self.write("internal/api/ok.go", 'type T struct { A int `json:"camelCase"` }\n')

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def check(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(RUN), "json-casing"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_camel_case_passes(self) -> None:
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_snake_case_fails_at_any_depth(self) -> None:
        for path in ("internal/api/bad.go", "internal/api/v2/bad.go"):
            with self.subTest(path=path):
                self.write(
                    path, 'type T struct { A int `json:"snake_case,omitempty"` }\n'
                )
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"{path}:1:", result.stdout)
                (self.root / path).unlink()

    def test_marked_adapter_and_tests_and_other_packages_pass(self) -> None:
        tag = 'type T struct { A int `json:"snake_case"` }\n'
        self.write(
            "internal/api/a.go", "// json-wire:external-adapter — iperf3\n" + tag
        )
        self.write("internal/api/a_test.go", tag)
        self.write("internal/config/c.go", tag)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_marked_adapter_does_not_excuse_another_file(self) -> None:
        tag = 'type T struct { A int `json:"snake_case"` }\n'
        self.write(
            "internal/api/a.go", "// json-wire:external-adapter — iperf3\n" + tag
        )
        self.write("internal/api/b.go", tag)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("a.go", result.stdout)

    def test_a_scan_of_nothing_fails(self) -> None:
        for listing in ("internal/gone\n", "# nothing\n"):
            with self.subTest(listing=listing):
                self.write("scripts/json-casing-dirs.txt", listing)
                self.assertEqual(self.check().returncode, 1)
        (self.root / "scripts/json-casing-dirs.txt").unlink()
        self.assertEqual(self.check().returncode, 1)


if __name__ == "__main__":
    unittest.main()
