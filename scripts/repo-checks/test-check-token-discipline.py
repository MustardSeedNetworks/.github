#!/usr/bin/env python3
"""Self-tests for the token-discipline repo check."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")

INDEX = """@import "tailwindcss";
@import "@mustardseednetworks/ui-shared/theme.css";
@import "./theme/product-seed.css";
"""
THEME = """:root {
  --seed-500: #4caf50;
  --color-text-muted: #333;
  --color-status-error: #c00;
  /* --color-status-danger: #c00; */
}
"""


class TokenDisciplineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.write("ui/src/index.css", INDEX)
        self.write("ui/src/theme/product-seed.css", THEME)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def check(self, *args: str) -> subprocess.CompletedProcess[str]:
        command = ["bash", str(RUN), "token-discipline"]
        if args:
            command += ["--", *args]
        return subprocess.run(
            command, cwd=self.root, capture_output=True, text=True, check=False
        )

    def assert_passes(self) -> None:
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_fails(self, text: str) -> None:
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(text, result.stdout)

    def test_each_rule_fires(self) -> None:
        for rule, line in (
            ("raw-palette", 'c = "bg-gray-100"'),
            ("bare-white-black", 'c = "hover:text-white"'),
            ("bare-white-black", 'c = "bg-black/50"'),
            ("color-var", 'c = "text-[var(--color-status-error)]"'),
            ("raw-hex", 'c = "#4caf50"'),
            ("raw-hex", 'c = "#abc"'),
            ("rgb-hsl", 'c = "rgba(0, 0, 0, 0.5)"'),
            ("dark-variant", 'c = "text-text-muted dark:text-status-error"'),
            ("opacity-dim", 'c = "disabled:opacity-50"'),
            ("opacity-dim", 'c = "opacity-5"'),
            ("undefined-token", 'c = "bg-status-danger"'),
        ):
            with self.subTest(line=line):
                self.write("ui/src/a.tsx", f"const {line};\n")
                self.assert_fails(f"::error::{rule}:")
                self.assertIn("ui/src/a.tsx:1:", self.check().stdout)

    def test_tokens_and_lookalikes_pass(self) -> None:
        self.write(
            "ui/src/a.tsx",
            "// was bg-gray-100, see #889\n"
            "/* text-white\n * #4caf50\n */\n"
            'const a = "text-text-muted border-status-error/20 text-sm border-2";\n'
            'const b = "opacity-0 group-hover:opacity-100 fixes #889";\n'
            'const c = "text-current/40"; // rgba(0,0,0)\n',
        )
        self.assert_passes()

    def test_a_url_does_not_start_a_comment(self) -> None:
        self.write(
            "ui/src/a.ts", 'const u = "https://x.example"; const c = "bg-gray-100";\n'
        )
        self.assert_fails("raw-palette")

    def test_line_numbers_survive_a_block_comment(self) -> None:
        self.write("ui/src/a.ts", '/* one\n two */\nconst c = "bg-gray-100";\n')
        self.assert_fails("ui/src/a.ts:3:")

    def test_stylesheets_may_hold_colours_only_in_the_theme(self) -> None:
        self.write("ui/src/card.css", ".card {\n  color: #c00;\n}\n")
        self.assert_fails("ui/src/card.css:2:")

    def test_tests_and_stories_are_skipped(self) -> None:
        for name in ("a.test.tsx", "a.spec.ts", "a.stories.tsx", "a.mock.ts"):
            self.write(f"ui/src/{name}", 'const c = "bg-gray-100";\n')
        self.assert_passes()

    def test_theme_imports_are_required(self) -> None:
        for line in INDEX.splitlines()[1:]:
            with self.subTest(missing=line):
                self.write("ui/src/index.css", INDEX.replace(line, ""))
                self.assert_fails("does not import")

    def test_exclusion_covers_its_rule_and_file_only(self) -> None:
        exclusions = "scripts/token-discipline-exclusions.txt"
        self.write("ui/src/wire.ts", 'const c = "bg-orange-500";\n')
        self.write(exclusions, "# header\nraw-palette wire.ts  # T568B wire colours\n")
        self.assert_passes()
        self.write("ui/src/wire.ts", 'const c = "bg-orange-500 text-white";\n')
        self.assert_fails("bare-white-black")
        self.write("ui/src/other.ts", 'const c = "bg-orange-500";\n')
        self.assert_fails("ui/src/other.ts:1:")

    def test_stale_or_malformed_exclusion_fails(self) -> None:
        for line, message in (
            ("raw-palette gone.ts  # was a palette", "matches nothing"),
            ("raw-palette wire.ts", "want `<rule> <path>"),
            ("no-such-rule wire.ts  # why", "want `<rule> <path>"),
        ):
            with self.subTest(line=line):
                self.write("scripts/token-discipline-exclusions.txt", line + "\n")
                self.assert_fails(message)

    def test_advice_never_fails(self) -> None:
        self.write(
            "ui/src/a.tsx", 'const c = "gap-2 bg-gray-100";\nconst d = "gap-1.5";\n'
        )
        result = self.check("--advise")
        self.assertEqual(result.returncode, 0)
        self.assertIn("1 could use gap-tight", result.stdout)

    def test_wrong_directory_is_not_a_pass(self) -> None:
        (self.root / "ui/src/index.css").unlink()
        self.assert_fails("run from the repo root")


if __name__ == "__main__":
    unittest.main()
