#!/usr/bin/env python3
"""Self-test for the release gate's judgement: what it blocks, what it only
lists, and that a check that did not run is a failure. No product is installed."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "release-acceptance"))

import linux
import macos
import windows
from common import Crasher, Report, is_version, version_in

SETTINGS = "stem: 0.54.0 updates itself to 0.55.0 from Settings"


def report(old: str = "v0.54.0", system: str = "Windows", others: set[str] | None = None) -> Report:
    return Report(system, {"stem": (old, "v0.55.0")}, others)


def result(run: Report, required: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        failed = run.finish(required)
    return failed, out.getvalue()


class Judgement(unittest.TestCase):
    def setUp(self) -> None:
        silent = contextlib.redirect_stdout(io.StringIO())
        silent.__enter__()
        self.addCleanup(silent.__exit__, None, None, None)

    def test_known_fault_is_listed_with_its_issue(self) -> None:
        run = report()
        run.check(True, "stem: install the previous release")
        run.check(False, SETTINGS, "0.54.0 runs")
        failed, out = result(run, [SETTINGS])
        self.assertEqual(failed, 0)
        self.assertIn("1 listed only", out)

    def test_known_fault_expires_with_the_old_release(self) -> None:
        run = report(old="v0.54.1")
        run.check(False, SETTINGS.replace("0.54.0", "0.54.1"), "0.54.1 runs")
        self.assertEqual(result(run, [])[0], 1)

    def test_another_failure_of_a_known_check_counts(self) -> None:
        for system, detail in (("Windows", "nothing runs"), ("macOS", "0.54.0 runs")):
            run = report(system=system)
            run.check(False, SETTINGS, detail)
            self.assertEqual(result(run, [])[0], 1, (system, detail))

    def test_a_required_check_that_did_not_run_fails(self) -> None:
        run = report()
        run.check(True, "stem: sign-in works after a restart")
        self.assertEqual(result(run, ["stem: sign-in works after a restart"])[0], 0)
        run = report()
        run.check(True, "stem: sign-in works after a restart")
        self.assertEqual(result(run, ["stem: sign-in works after a restart"] * 2)[0], 1)

    def test_no_check_at_all_fails(self) -> None:
        self.assertEqual(result(report(), [])[0], 1)

    def test_another_product_is_listed(self) -> None:
        run = report(others={"seed"})
        run.check(True, "stem: uninstall")
        run.check(False, "seed: uninstall")
        self.assertEqual(result(run, ["seed: an uninstall keeps its data"])[0], 0)

    def test_versions_are_compared_whole(self) -> None:
        self.assertTrue(is_version("0.76.1", "v0.76.1"))
        for running in ("0.76.10", "10.76.1", "", "0.76"):
            self.assertFalse(is_version(running, "v0.76.1"), running)
        self.assertTrue(is_version("0.0.0-dryrun-699c1026", "0.0.0-dryrun-699c102"))
        self.assertEqual(version_in(Path("stem-0.55.0-darwin-arm64.pkg")), "0.55.0")
        self.assertEqual(version_in(Path("niac-0.0.0-dryrun-699c102-windows-amd64.msi")), "0.0.0-dryrun-699c102")

    def test_the_new_release_is_stopped_and_the_old_one_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            program, stopped = Path(work) / "program", []
            program.write_text("old")
            with Crasher(program, lambda: stopped.append(1)):
                time.sleep(0.5)
                self.assertEqual(stopped, [])
                program.write_text("the new one")
                time.sleep(0.5)
            self.assertTrue(stopped)

    def test_every_gate_requires_the_update_checks(self) -> None:
        tags, versions = {"stem": ("v0.54.0", "v0.55.0")}, {"stem": ("0.54.0", "0.55.0")}
        stem = {module: [p for p in module.PRODUCTS if p.name == "stem"] for module in (linux, macos, windows)}
        for names in (linux.required("ubuntu", stem[linux], tags, True), linux.required("fedora", stem[linux], tags, True),
                      macos.required(stem[macos], versions, True), windows.required(stem[windows], versions, set(), True)):
            self.assertIn("stem: the update gets as far as starting 0.55.0", names)
            self.assertIn("stem: sign-in works after an update that was undone", names)


class Publish(unittest.TestCase):
    """The action's own script, with a gh that lists one file."""

    def publish(self, tested: str) -> tuple[int, bool]:
        action = (ROOT / ".github/actions/publish-tested-release/action.yml").read_text()
        script = textwrap.dedent(action.partition("run: |\n")[2])
        with tempfile.TemporaryDirectory() as work:
            gh = Path(work) / "gh"
            gh.write_text(f'#!/bin/sh\n[ "$2" = view ] && echo "stem.deb sha256:aa" || touch {work}/published\n')
            gh.chmod(0o755)
            env = {**os.environ, "PATH": f"{work}:{os.environ['PATH']}", "TAG": "v1", "GITHUB_REPOSITORY": "o/r", "TESTED": tested}
            run = subprocess.run(["bash", "-c", script], env=env, capture_output=True, check=False)
            return run.returncode, (Path(work) / "published").exists()

    def test_only_the_tested_files_are_published(self) -> None:
        self.assertEqual(self.publish("stem.deb sha256:aa"), (0, True))
        for tested in ("", " \n", "stem.deb sha256:bb", "other.deb sha256:aa", "stem.deb sha256:aa\nmore.deb sha256:aa"):
            self.assertEqual(self.publish(tested), (1, False), tested)


if __name__ == "__main__":
    unittest.main()
