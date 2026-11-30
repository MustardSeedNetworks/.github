#!/usr/bin/env python3
"""Self-tests for check-actionable-errors.py.

The fixtures under fixtures/actionable-errors mark each violation with a
trailing `// expect: <rule>` on the line the checker must report. One test
compares the checker's findings to those markers across every fixture, so a
file with no markers (good.tsx, good.go, the skipped test/story/helper files)
is a negative case for every rule, and a bad file is a positive case for each
rule it marks. The rest cover the CLI contract.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).parent
CHECKER = HERE / "check-actionable-errors.py"
FIXTURES = HERE / "fixtures" / "actionable-errors"
EXPECT = re.compile(r"//\s*expect:\s*([a-z0-9-]+)")
ANNOTATION = re.compile(r"^::warning file=(?P<file>[^,]+),line=(?P<line>\d+)::(?P<rule>[a-z0-9-]+): (?P<advice>.+)$")
RULES = {"empty-catch", "opaque-catch", "string-err", "toast-only", "go-5xx-unlogged"}


def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), *args, str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def findings(proc: subprocess.CompletedProcess[str]) -> set[tuple[str, int, str]]:
    found = set()
    for line in proc.stdout.splitlines():
        m = ANNOTATION.match(line)
        if m:
            found.add((m["file"], int(m["line"]), m["rule"]))
    return found


def expected() -> set[tuple[str, int, str]]:
    want = set()
    for file in sorted(FIXTURES.rglob("*")):
        if not file.is_file():
            continue
        rel = file.relative_to(FIXTURES).as_posix()
        for number, text in enumerate(file.read_text().splitlines(), 1):
            m = EXPECT.search(text)
            if m:
                want.add((rel, number, m.group(1)))
    return want


class Fixtures(unittest.TestCase):
    def test_findings_match_the_expect_markers_exactly(self) -> None:
        proc = run(FIXTURES)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(findings(proc), expected())

    def test_every_rule_has_a_positive_fixture(self) -> None:
        self.assertEqual({rule for _, _, rule in expected()}, RULES)

    def test_good_files_are_clean(self) -> None:
        proc = run(FIXTURES)
        clean = {"ui/src/pages/good.tsx", "internal/api/good.go"}
        self.assertEqual({f for f, _, _ in findings(proc)} & clean, set())

    def test_tests_stories_and_helpers_are_skipped(self) -> None:
        reported = {f for f, _, _ in findings(run(FIXTURES))}
        for skipped in (
            "ui/src/pages/bad.test.tsx",
            "ui/src/pages/Card.stories.tsx",
            "ui/src/test/helper.ts",
            "internal/api/bad_test.go",
        ):
            self.assertNotIn(skipped, reported)

    def test_each_annotation_says_what_to_do_instead(self) -> None:
        for line in run(FIXTURES).stdout.splitlines():
            m = ANNOTATION.match(line)
            if m:
                self.assertGreater(len(m["advice"]), 30, line)


class Cli(unittest.TestCase):
    def test_report_only_exits_zero_and_strict_exits_one(self) -> None:
        self.assertEqual(run(FIXTURES).returncode, 0)
        self.assertEqual(run(FIXTURES, "--strict").returncode, 1)

    def test_strict_exits_zero_when_there_is_nothing_to_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ui/src").mkdir(parents=True)
            (root / "ui/src/ok.ts").write_text("export const x = 1;\n")
            proc = run(root, "--strict")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("0 findings", proc.stdout)

    def test_summary_counts_each_rule(self) -> None:
        summary = run(FIXTURES).stdout.strip().splitlines()[-1]
        self.assertRegex(summary, r"^actionable-errors: \d+ findings ")
        for rule in RULES:
            self.assertRegex(summary, rf"{rule}=[1-9]\d*")

    def test_directories_are_configurable_and_missing_ones_skipped(self) -> None:
        proc = run(FIXTURES, "--ui-dir", "no/such/dir", "--go-dir", "internal")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual({r for _, _, r in findings(proc)}, {"go-5xx-unlogged"})
        self.assertIn("skipping", proc.stderr)

    def test_annotation_properties_are_escaped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ui/src").mkdir(parents=True)
            (root / "ui/src/a,b.ts").write_text("try { x(); } catch {}\n")
            proc = run(root)
        self.assertIn("file=ui/src/a%2Cb.ts,line=1::empty-catch:", proc.stdout)


class Lexer(unittest.TestCase):
    """Shapes that fooled a naive brace match or regex."""

    def scan(self, name: str, source: str) -> set[tuple[int, str]]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "ui/src" / name
            target.parent.mkdir(parents=True)
            target.write_text(source)
            return {(line, rule) for _, line, rule in findings(run(root))}

    def test_braces_inside_strings_and_templates_do_not_end_the_body(self) -> None:
        source = "try { x(); } catch (e) {\n  setMessage(`}${e.message}{`);\n  const s = '}';\n}\n"
        self.assertEqual(self.scan("a.ts", source), set())

    def test_a_regex_literal_is_not_code(self) -> None:
        source = "const re = /catch {}/;\nconst t = x / 2; try { y(); } catch {}\n"
        self.assertEqual(self.scan("a.ts", source), {(2, "empty-catch")})

    def test_an_interpolated_error_in_a_nested_template_is_found(self) -> None:
        source = "try { y(); } catch (err) { log(`a ${`b ${err}`}`); }\n"
        self.assertEqual(self.scan("a.ts", source), {(1, "string-err")})

    def test_a_catch_that_uses_the_error_is_not_opaque(self) -> None:
        source = "try { y(); } catch (e) { setFailed(true); report(e); }\n"
        self.assertEqual(self.scan("a.ts", source), set())

    def test_a_catch_with_other_work_is_not_opaque(self) -> None:
        source = "try { y(); } catch (e) { setFailed(true); const e2 = 1; }\n"
        self.assertEqual(self.scan("a.ts", source), set())


if __name__ == "__main__":
    unittest.main()
