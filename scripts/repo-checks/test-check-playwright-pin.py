#!/usr/bin/env python3
"""Self-tests for the Playwright npm/container pin gate."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).with_name("check-playwright-pin.py")
_spec = importlib.util.spec_from_file_location("check_playwright_pin", CHECKER)
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

DIGEST = "@sha256:" + "a" * 64


def repo(root: Path, npm: str | None, *images: str) -> Path:
    (root / "ui").mkdir()
    packages: dict[str, object] = {"": {"name": "ui"}}
    if npm:
        for name in ("@playwright/test", "playwright", "playwright-core"):
            packages[f"node_modules/{name}"] = {"version": npm}
    (root / "ui" / "package-lock.json").write_text(json.dumps({"packages": packages}))
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    for i, image in enumerate(images):
        (workflows / f"w{i}.yml").write_text(
            f"jobs:\n  e2e:\n    with:\n      playwright-image: mcr.microsoft.com/playwright:v{image}-noble{DIGEST}\n")
    return root


class PlaywrightPin(unittest.TestCase):
    def problems(self, npm: str | None, *images: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            return check.problems(repo(Path(tmp), npm, *images))

    def test_matching_versions_pass(self) -> None:
        self.assertEqual(self.problems("1.65.2", "1.65.2"), [])

    def test_npm_bumped_without_the_image_fails(self) -> None:
        # stem#2259's Renovate commit d9f0f211: npm 1.65.2, image still v1.65.1.
        [*found] = self.problems("1.65.2", "1.65.1")
        self.assertTrue(found)
        self.assertIn("@playwright/test 1.65.2", found[0])
        self.assertIn("v1.65.1", found[0])

    def test_image_bumped_without_npm_fails(self) -> None:
        self.assertTrue(self.problems("1.65.1", "1.65.2"))

    def test_two_different_images_fail(self) -> None:
        found = self.problems("1.65.2", "1.65.2", "1.64.1")
        self.assertTrue(any("more than one Playwright image" in p for p in found), found)

    def test_locked_playwright_with_no_image_fails(self) -> None:
        self.assertTrue(self.problems("1.65.2"))

    def test_a_repo_without_playwright_passes(self) -> None:
        self.assertEqual(self.problems(None), [])

    def test_a_repo_without_a_ui_lockfile_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(check.problems(Path(tmp)), [])


class PreCommitHook(unittest.TestCase):
    """Products run this checker as the `playwright-pin` hook in
    .pre-commit-hooks.yaml. pre-commit execs a `language: script` entry
    directly, so a lost executable bit breaks every product's pre-push."""

    def test_the_hook_entry_is_this_checker_and_executable(self) -> None:
        manifest = CHECKER.parents[2] / ".pre-commit-hooks.yaml"
        entry = re.search(r"^\s*entry:\s*(\S+)", manifest.read_text(), re.M)
        assert entry is not None
        target = CHECKER.parents[2] / entry.group(1)
        self.assertEqual(target.resolve(), CHECKER.resolve())
        self.assertTrue(os.access(target, os.X_OK), f"{target} is not executable")


if __name__ == "__main__":
    unittest.main()
