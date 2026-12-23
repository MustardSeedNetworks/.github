#!/usr/bin/env python3
"""The path classifier is the changes job. A glob that stops matching lets a
PR skip the suite it should have run, and CI Complete accepts `skipped`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("ci-changes.py")
# Every fleet repo keeps it here, this one included.
RELEASE_MANIFEST = ".github/.release-please-manifest.json"

# The shape seed's ci.yml passes to dorny/paths-filter, comments included.
SEED_FILTERS = """\
backend:
  - '**/*.go'
  - 'go.mod'
  - 'go.sum'
  - 'Makefile'
  - 'mk/**'
  # Embedded migration baseline. A change here must run Go tests.
  - 'internal/database/migrations/**'
  - 'internal/i18n/locales/**'
frontend:
  - 'ui/**'
  - 'internal/i18n/locales/**'
darwin_bridge:
  - 'internal/**/*_darwin.h'
  - '.clang-format'
docs:
  - '**/*.md'
ci_infra:
  - '.github/workflows/**'
  - '.github/actions/**'
  - 'scripts/**'
  - '.golangci.yml'
  - 'biome.json'
"""


def classify(filters: str, files: list[str], event: str = "pull_request", full: str = "", queue: str = "") -> dict[str, str]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input="\n".join(files) + ("\n" if files else ""),
        capture_output=True,
        text=True,
        env={**os.environ, "FILTERS": filters, "EVENT_NAME": event, "FULL": full, "QUEUE_FILTERS": queue},
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr or proc.stdout)
    return json.loads(proc.stdout)


class Classify(unittest.TestCase):
    def test_seed_filters_split_a_mixed_diff(self) -> None:
        got = classify(SEED_FILTERS, [
            "internal/api/server.go",
            "ui/src/App.tsx",
            "README.md",
            "scripts/check-foo.sh",
            "internal/wifi/bridge_darwin.h",
            "internal/database/migrations/001_init.sql",
            "internal/i18n/locales/en.json",
            "mk/lint.mk",
            "go.mod",
        ])
        self.assertEqual(got["backend"], "true")
        self.assertEqual(got["frontend"], "true")
        self.assertEqual(got["docs"], "true")
        self.assertEqual(got["ci_infra"], "true")
        self.assertEqual(got["darwin_bridge"], "true")

    def test_a_docs_only_diff_skips_code_filters(self) -> None:
        got = classify(SEED_FILTERS, ["docs/OPERATIONS.md", "README.md"])
        self.assertEqual(got["docs"], "true")
        self.assertEqual(got["backend"], "false")
        self.assertEqual(got["frontend"], "false")
        self.assertEqual(got["ci_infra"], "false")
        self.assertEqual(got["darwin_bridge"], "false")

    def test_root_go_file_matches_double_star(self) -> None:
        got = classify(SEED_FILTERS, ["main.go"])
        self.assertEqual(got["backend"], "true")
        self.assertEqual(got["frontend"], "false")

    def test_star_does_not_cross_directories(self) -> None:
        got = classify("root:\n  - 'buf*.yaml'\n", ["buf.gen.yaml", "proto/buf.yaml"])
        self.assertEqual(got["root"], "true")
        got = classify("root:\n  - 'buf*.yaml'\n", ["proto/buf.yaml"])
        self.assertEqual(got["root"], "false")

    def test_negation_excludes_a_match(self) -> None:
        filters = "backend:\n  - '**/*.go'\n  - '!internal/vendor/**'\n"
        self.assertEqual(classify(filters, ["internal/vendor/x.go"])["backend"], "false")
        self.assertEqual(classify(filters, ["internal/api/x.go"])["backend"], "true")

    def test_the_queue_the_nightly_run_and_a_full_run_force_every_filter(self) -> None:
        for event, full in (("merge_group", ""), ("schedule", "false"), ("workflow_dispatch", "true")):
            with self.subTest(event=event):
                got = classify(SEED_FILTERS, ["README.md"], event=event, full=full)
                self.assertTrue(all(value == "true" for value in got.values()))
                self.assertEqual(set(got), {"backend", "frontend", "darwin_bridge", "docs", "ci_infra"})

    def test_the_queue_skips_only_named_filters_the_entry_did_not_touch(self) -> None:
        def off(files: list[str], event: str = "merge_group", full: str = "") -> set[str]:
            got = classify(SEED_FILTERS, files, event=event, full=full, queue="docs darwin_bridge")
            return {name for name, value in got.items() if value == "false"}

        self.assertEqual(off(["main.go"]), {"docs", "darwin_bridge"})
        self.assertEqual(off(["README.md"]), {"darwin_bridge"})
        # The commit that ships, a nightly run, a full dispatch and an unreadable diff run everything.
        self.assertEqual(off([RELEASE_MANIFEST, "main.go"]), set())
        self.assertEqual(off(["main.go"], event="schedule"), set())
        self.assertEqual(off(["main.go"], full="true"), set())
        self.assertEqual(off([]), set())

    def test_a_queue_run_that_skipped_a_filter_is_not_the_full_suite(self) -> None:
        import tempfile
        for path, want in (("main.go", "false"), (RELEASE_MANIFEST, "true"), ("README.md", "true")):
            with self.subTest(path=path), tempfile.NamedTemporaryFile("r") as out:
                os.environ["GITHUB_OUTPUT"] = out.name
                try:
                    classify(SEED_FILTERS, [path], event="merge_group", queue="docs")
                finally:
                    del os.environ["GITHUB_OUTPUT"]
                self.assertIn(f"\nfull={want}\n", out.read())

    def test_the_release_manifest_is_where_release_please_writes_it(self) -> None:
        self.assertTrue((SCRIPT.parent.parent / RELEASE_MANIFEST).is_file())

    def test_an_undeclared_queue_filter_fails(self) -> None:
        with self.assertRaisesRegex(AssertionError, "typo is not a declared filter"):
            classify(SEED_FILTERS, ["main.go"], event="merge_group", queue="typo")

    def test_a_run_says_whether_it_was_the_full_suite(self) -> None:
        import tempfile
        for event, full, want in (
            ("merge_group", "", "true"), ("schedule", "", "true"), ("workflow_dispatch", "true", "true"),
            ("workflow_dispatch", "false", "false"), ("pull_request", "", "false"),
        ):
            # A Go-only diff can match every filter of a small map; that is not the full suite.
            with self.subTest(event=event, full=full), tempfile.NamedTemporaryFile("r") as out:
                os.environ["GITHUB_OUTPUT"] = out.name
                try:
                    classify("backend:\n  - '**/*.go'\n", ["main.go"], event=event, full=full)
                finally:
                    del os.environ["GITHUB_OUTPUT"]
                self.assertIn(f"\nfull={want}\n", out.read())

    def test_comments_and_blank_lines_are_not_patterns(self) -> None:
        filters = "docs:\n\n  # - '**/*.go'\n  - '**/*.md'\n"
        got = classify(filters, ["main.go"])
        self.assertEqual(got["docs"], "false")

    def test_a_malformed_filter_fails(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT)],
            input="",
            capture_output=True,
            text=True,
            env={**os.environ, "FILTERS": "not a filter", "EVENT_NAME": "push"},
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("unsupported line", proc.stderr)

    def test_github_output_includes_known_names_and_the_json(self) -> None:
        import tempfile
        fd, name = tempfile.mkstemp()
        os.close(fd)
        out = Path(name)
        try:
            proc = subprocess.run(
                [sys.executable, str(SCRIPT)],
                input="ui/src/App.tsx\n",
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "FILTERS": "frontend:\n  - 'ui/**'\nextra:\n  - 'proto/**'\n",
                    "EVENT_NAME": "pull_request",
                    "GITHUB_OUTPUT": str(out),
                },
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            text = out.read_text()
        finally:
            out.unlink(missing_ok=True)
        self.assertIn("frontend=true", text)
        self.assertIn("backend=\n", text)
        self.assertIn('"extra": "false"', text)
        self.assertIn('"frontend": "true"', text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
