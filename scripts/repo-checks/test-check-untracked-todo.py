#!/usr/bin/env python3
"""Self-tests for the untracked-todo repo check."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")


class UntrackedTodoTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(self, path: str, text: str, *, track: bool = True) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        if track:
            subprocess.run(["git", "add", "--force", path], cwd=self.root, check=True)

    def check(self, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(RUN), "untracked-todo"],
            cwd=cwd or self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_real_markers_fail(self) -> None:
        for marker in (
            "// TODO: wire the shutdown path",
            "// FIXME the retry budget is guessed",
            "//HACK: works around a driver bug",
            "/* XXX this allocation is unbounded */",
            "/*\n * TODO: continuation form\n */",
            "x := 1 // TODO",
            "// TODO(kris): an owner is not an issue",
        ):
            with self.subTest(marker=marker):
                self.write("p.go", f"package p\n\n{marker}\n")
                result = self.check()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("p.go:", result.stdout)

    def test_marker_naming_its_issue_passes(self) -> None:
        self.write("p.go", "package p\n\n// TODO(#387): drop after the rename\n")
        self.write("ui/a.tsx", "/* FIXME(#12) */\n")
        self.assertEqual(self.check().returncode, 0)

    def test_placeholders_and_context_todo_pass(self) -> None:
        self.write(
            "p.go",
            'package p\n\nconst key = "XXXX-XXXX-XXXX-XXXX"\n\n'
            "// Social Security Numbers (US) - XXX-XX-XXXX format\n"
            "// XXXX-XXXX is the key format\n"
            "var ctx = context.TODO()\n",
        )
        self.write(
            "a.tsx", 'export const F = () => <input placeholder="XXXX-XXXX" />;\n'
        )
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_untracked_file_is_caught_before_commit(self) -> None:
        self.write("new.ts", "// TODO: later\n", track=False)
        self.assertEqual(self.check().returncode, 1)

    def test_ignored_and_vendored_files_are_skipped(self) -> None:
        self.write(".gitignore", "storybook-static/\n")
        self.write("storybook-static/a.js", "// TODO: theirs\n", track=False)
        self.write("vendor/example.com/x/x.go", "// TODO: theirs\n")
        self.write("ui/node_modules/x/x.js", "// TODO: theirs\n")
        self.assertEqual(self.check().returncode, 0)

    def test_failed_scan_is_not_a_pass(self) -> None:
        with tempfile.TemporaryDirectory() as outside:
            self.assertNotEqual(self.check(Path(outside)).returncode, 0)


if __name__ == "__main__":
    unittest.main()
