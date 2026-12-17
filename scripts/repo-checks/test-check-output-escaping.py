#!/usr/bin/env python3
"""Self-tests for the fleet output-escaping gate."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).with_name("check-output-escaping.py")
# Concatenated so this file does not contain the banned token either.
INNER_HTML = "dangerously" + "SetInnerHTML"
ALLOWLIST = "scripts/output-escaping-allowlist.txt"


class OutputEscapingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(self, path: str, content: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def run_checker(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["python3", str(CHECKER), "--root", str(self.root)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_clean_repo_passes_without_an_allowlist(self) -> None:
        self.write("internal/api/ok.go", 'fmt.Fprintf(w, ": heartbeat\\n\\n")\n')
        self.write("ui/src/App.tsx", "export const App = () => <p>{text}</p>;\n")
        result = self.run_checker()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_interpolating_fprintf_fails_for_every_writer_name(self) -> None:
        for writer in ("w", "rw", "res", "resp", "writer"):
            with self.subTest(writer=writer):
                self.write("cmd/d/h.go", f'fmt.Fprintf({writer}, "hi %s", name)\n')
                result = self.run_checker()
                self.assertEqual(1, result.returncode, result.stdout)
                self.assertIn("cmd/d/h.go:1:", result.stdout)

    def test_other_writers_and_test_files_are_not_scanned(self) -> None:
        self.write("internal/a.go", 'fmt.Fprintf(os.Stdout, "%s", v)\n')
        self.write("internal/a_test.go", 'fmt.Fprintf(w, "%s", v)\n')
        self.assertEqual(0, self.run_checker().returncode)

    def test_untracked_file_is_scanned(self) -> None:
        # Not `git add`ed: the gate must see what the developer just wrote.
        self.write("internal/api/new.go", 'fmt.Fprintf(w, "%v", v)\n')
        self.assertEqual(1, self.run_checker().returncode)

    def test_ignored_file_is_not_scanned(self) -> None:
        self.write(".gitignore", "build/\n")
        self.write("build/gen.go", 'fmt.Fprintf(w, "%v", v)\n')
        self.assertEqual(0, self.run_checker().returncode)

    def test_allowlist_excuses_fprintf(self) -> None:
        self.write("internal/help/display.go", 'fmt.Fprintf(w, "%s\\n", s)\n')
        self.write(ALLOWLIST, "internal/help/*.go | CLI help to stdout\n")
        result = self.run_checker()
        self.assertEqual(0, result.returncode, result.stdout)

    def test_stale_allowlist_entry_fails(self) -> None:
        self.write(ALLOWLIST, "internal/gone.go | removed long ago\n")
        result = self.run_checker()
        self.assertEqual(1, result.returncode, result.stdout)
        self.assertIn("internal/gone.go", result.stdout)

    def test_allowlist_entry_needs_a_reason(self) -> None:
        self.write(ALLOWLIST, "internal/help/display.go\n")
        result = self.run_checker()
        self.assertEqual(2, result.returncode)
        self.assertIn("pattern | reason", result.stderr)

    def test_inner_html_fails_in_ui_src(self) -> None:
        self.write("ui/src/Bad.tsx", f"<div {INNER_HTML}={{{{ __html: x }}}} />\n")
        result = self.run_checker()
        self.assertEqual(1, result.returncode, result.stdout)
        self.assertIn("ui/src/Bad.tsx:1:", result.stdout)

    def test_inner_html_fails_in_root_src_of_a_ui_repo(self) -> None:
        self.write("package.json", "{}\n")
        self.write("src/Bad.ts", f"el.{INNER_HTML} = x;\n")
        self.assertEqual(1, self.run_checker().returncode)

    def test_inner_html_in_tests_and_stories_is_exempt(self) -> None:
        for name in ("A.test.tsx", "A.spec.ts", "A.stories.tsx"):
            self.write(f"ui/src/{name}", f"<div {INNER_HTML}={{{{ __html: x }}}} />\n")
        self.assertEqual(0, self.run_checker().returncode)

    def test_allowlist_never_excuses_inner_html(self) -> None:
        self.write("ui/src/Bad.tsx", f"<div {INNER_HTML}={{{{ __html: x }}}} />\n")
        self.write("internal/x.go", 'fmt.Fprintf(w, "%s", v)\n')
        self.write(ALLOWLIST, "* | everything\n")
        result = self.run_checker()
        self.assertEqual(1, result.returncode, result.stdout)
        self.assertIn("ui/src/Bad.tsx", result.stdout)


if __name__ == "__main__":
    unittest.main()
