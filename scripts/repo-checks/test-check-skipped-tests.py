#!/usr/bin/env python3
"""Self-tests for the check on Go tests that skip themselves."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).with_name("check-skipped-tests.py")
MODULE = "example.test/product"

WORKFLOW = """\
jobs:
  backend:
    steps:
      - run: go test -json ./... | ./scripts/shared-check.sh skipped-tests -- --job backend
  root:
    steps:
      - run: go test -json ./a | ./scripts/shared-check.sh skipped-tests -- --job root
"""

GO_TEST = """\
package a

import "testing"

func TestTable(t *testing.T) {
	for _, name := range []string{"one", "two", "three"} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			t.Log("--- SKIP: TestNotReally (0.00s)")
			if name == "two" {
				t.Skip("needs root")
			}
		})
	}
}
"""


def events(*results: tuple[str, str, str], package_result: str = "pass") -> str:
    lines = [
        {"Action": action, "Package": f"{MODULE}{package.removeprefix('.')}", "Test": test}
        for package, test, action in results
    ]
    lines.append({"Action": package_result, "Package": f"{MODULE}/a"})
    return "".join(json.dumps(line) + "\n" for line in lines)


class SkippedTestsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.write("go.mod", f"module {MODULE}\n\ngo 1.24\n")
        self.write(".github/workflows/ci.yml", WORKFLOW)
        self.write("scripts/skipped-tests.txt", "# package test job\n./a TestAsRoot root\n")

    def write(self, path: str, content: str) -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def check(self, job: str, stdin: str = "", *files: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["python3", str(CHECKER), "--root", str(self.root), "--job", job, *map(str, files)],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_red(self, result: subprocess.CompletedProcess[str], *expected: str) -> None:
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for text in expected:
            self.assertIn(text, result.stdout)

    def assert_green(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_listed_skip_is_green_where_another_job_runs_it(self) -> None:
        self.assert_green(self.check("backend", events(("./a", "TestAsRoot", "skip"), ("./a", "TestX", "pass"))))

    def test_a_new_skip_is_red(self) -> None:
        result = self.check("backend", events(("./a", "TestNew", "skip")))
        self.assert_red(result, "./a TestNew skipped itself; name the job that runs it")

    def test_a_skip_in_the_root_package_is_seen(self) -> None:
        self.assert_red(self.check("backend", events((".", "TestNew", "skip"))), ". TestNew skipped itself")

    def test_the_named_job_has_to_pass_it(self) -> None:
        self.assert_green(self.check("root", events(("./a", "TestAsRoot", "pass"))))
        skipped = self.check("root", events(("./a", "TestAsRoot", "skip")))
        self.assert_red(skipped, "./a TestAsRoot skipped itself in root, the job that has to run it")
        gone = self.check("root", events(("./a", "TestRenamed", "pass")))
        self.assert_red(gone, "./a TestAsRoot did not run in root, the job that has to run it")

    def test_a_failure_is_red_even_when_the_pipe_hides_it(self) -> None:
        failed = self.check("root", events(("./a", "TestAsRoot", "fail"), package_result="fail"))
        self.assert_red(failed, "./a TestAsRoot failed")
        build = events(("./a", "TestAsRoot", "pass"), package_result="fail")
        self.assert_red(self.check("root", build), "./a failed")

    def test_the_parts_of_a_split_suite_count_together(self) -> None:
        first = self.write("one.json", events(("./a", "TestAsRoot", "skip")))
        second = self.write("two.json", events(("./a", "TestAsRoot", "pass")))
        self.assert_green(self.check("root", "", first, second))
        self.assert_red(self.check("root", "", first), "skipped itself in root")

    def test_a_job_that_does_not_check_cannot_be_named(self) -> None:
        self.write("scripts/skipped-tests.txt", "./a TestAsRoot nightly\n")
        result = self.check("backend", events(("./a", "TestAsRoot", "skip")))
        self.assert_red(result, "no workflow gives the job nightly to this check")

    def test_nowhere_needs_a_reason(self) -> None:
        skip = events(("./a", "TestCard", "skip"))
        self.write("scripts/skipped-tests.txt", "./a TestCard none: no runner has the card\n")
        self.assert_green(self.check("backend", skip))
        for line in ("./a TestCard none", "./a TestCard none:"):
            self.write("scripts/skipped-tests.txt", line + "\n")
            self.assert_red(self.check("backend", skip), "`none` needs its reason")
        self.write("scripts/skipped-tests.txt", "./a TestCard none: no card\n./a TestCard root\n")
        self.assert_red(self.check("backend", skip), "TestCard is both `none` and in a job")

    def test_a_whole_package_needs_a_reason(self) -> None:
        skip = events(("./a", "TestOne", "skip"), ("./a", "TestTwo", "skip"))
        self.write("scripts/skipped-tests.txt", "./a * none: drives real radios\n")
        self.assert_green(self.check("backend", skip))
        self.write("scripts/skipped-tests.txt", "./a * root\n")
        self.assert_red(self.check("backend", skip), "a whole package can only be `none:`")

    def test_no_results_are_red(self) -> None:
        self.assert_red(self.check("backend", "--- PASS: TestX (0.00s)\nok\n"), "no test result was read")

    @unittest.skipUnless(shutil.which("go"), "needs Go")
    def test_parallel_subtests_of_a_real_run(self) -> None:
        self.write("a/a_test.go", GO_TEST)
        self.write("scripts/skipped-tests.txt", "")
        run = subprocess.run(
            ["go", "test", "-json", "./..."], cwd=self.root, capture_output=True, text=True, check=True
        )
        result = self.check("backend", run.stdout)
        self.assert_red(result, "./a TestTable/two skipped itself", "--- SKIP: TestTable/two")
        self.assertEqual(result.stdout.count("::error::"), 1, result.stdout)
        self.write("scripts/skipped-tests.txt", "./a TestTable/two none: an example\n")
        self.assert_green(self.check("backend", run.stdout))


if __name__ == "__main__":
    unittest.main()
