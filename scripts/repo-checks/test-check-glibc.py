#!/usr/bin/env python3
"""Self-tests for check-glibc.sh. A stand-in for readelf prints what the file holds."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).with_name("check-glibc.sh")
READELF = '#!/bin/sh\nfor file; do :; done\ntail -n +2 "$file"\n'


class GlibcTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "dist").mkdir()
        readelf = self.root / "tools" / "readelf"
        readelf.parent.mkdir()
        readelf.write_text(READELF)
        readelf.chmod(0o755)

    def program(self, name: str, *versions: str) -> None:
        needs = "".join(f"  0x0010:   Name: GLIBC_{version}  Flags: none  Version: 4\n" for version in versions)
        (self.root / "dist" / name).write_bytes(b"\x7fELF\n" + needs.encode())

    def check(self) -> subprocess.CompletedProcess[str]:
        env = os.environ | {"PATH": f"{self.root / 'tools'}:{os.environ['PATH']}"}
        return subprocess.run(["bash", str(CHECK), "dist"], cwd=self.root, env=env, capture_output=True, text=True, check=False)

    def test_what_the_oldest_system_has_passes(self) -> None:
        self.program("seed", "2.2.5", "2.38", "2.4")
        self.program("limit", "2.39")
        self.program("trellisd")
        result = self.check()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("dist/seed: glibc 2.38\n", result.stdout)
        self.assertIn("dist/trellisd: glibc not used\n", result.stdout)

    def test_a_newer_need_fails_and_names_the_program(self) -> None:
        self.program("seed", "2.38")
        self.program("stem", "2.34", "2.40", "2.5")
        result = self.check()
        self.assertEqual(1, result.returncode)
        self.assertIn("dist/stem needs glibc 2.40", result.stderr)
        self.assertNotIn("dist/seed needs", result.stderr)

    def test_no_program_at_all_fails(self) -> None:
        (self.root / "dist" / "seed.exe").write_bytes(b"MZ GLIBC_2.99")
        result = self.check()
        self.assertEqual(1, result.returncode)
        self.assertIn("no Linux programs found", result.stderr)


if __name__ == "__main__":
    unittest.main()
