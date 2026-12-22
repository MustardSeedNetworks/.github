#!/usr/bin/env python3
"""Self-tests for the openapi-drift and schema-drift repo checks.

Each runs the real script against a small module whose generator prints fixed
output (Go comes with the runner image).
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")

# Writes "generated" to the -o path: a file, or a.json inside a directory.
GENERATOR = """package main

import (
	"os"
	"path/filepath"
)

func main() {
	out := os.Args[2]
	if %s {
		if err := os.Mkdir(out, 0o755); err != nil {
			panic(err)
		}
		out = filepath.Join(out, "a.json")
	}
	if err := os.WriteFile(out, []byte("generated\\n"), 0o600); err != nil {
		panic(err)
	}
}
"""


class GeneratedDocsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.write("go.mod", "module example.com/p\n\ngo 1.21\n")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def generator(self, name: str, *, directory: bool = False) -> None:
        self.write(f"cmd/{name}/main.go", GENERATOR % str(directory).lower())

    def check(self, name: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(RUN), name],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "GOWORK": "off"},
        )

    def assert_gate(self, check: str, committed: str) -> None:
        self.write(committed, "generated\n")
        result = self.check(check)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.write(committed, "stale\n")
        result = self.check(check)
        self.assertEqual(result.returncode, 1)
        self.assertIn("is stale", result.stdout)

    def test_openapi(self) -> None:
        self.generator("p-openapi")
        self.assert_gate("openapi-drift", "docs/openapi.yaml")

    def test_schema_directory(self) -> None:
        self.generator("p-schema", directory=True)
        self.assert_gate("schema-drift", "docs/schemas/api/a.json")

    def test_schema_file(self) -> None:
        self.generator("p-schema")
        self.assert_gate("schema-drift", "docs/schemas/p.schema.json")

    def test_schema_that_is_no_longer_generated_fails(self) -> None:
        self.generator("p-schema", directory=True)
        self.write("docs/schemas/api/a.json", "generated\n")
        self.write("docs/schemas/api/gone.json", "generated\n")
        self.assertEqual(self.check("schema-drift").returncode, 1)

    def test_missing_or_ambiguous_generator_fails(self) -> None:
        self.write("docs/openapi.yaml", "generated\n")
        self.assertEqual(self.check("openapi-drift").returncode, 1)
        self.generator("p-openapi")
        self.generator("q-openapi")
        self.assertEqual(self.check("openapi-drift").returncode, 1)


if __name__ == "__main__":
    unittest.main()
