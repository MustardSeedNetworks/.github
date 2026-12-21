#!/usr/bin/env python3
"""The product shims must not touch the product repo when a git hook runs them.

A git hook exports GIT_DIR for the repo it runs in. stem's pre-push hook ran
scripts/shared-check.sh for a new pin, and `git -C "$CACHE" init` inside it
re-initialised the stem clone instead of the cache: core.bare became true and
every worktree of that clone stopped working (2026-12-21). Each case builds a
product clone with a linked worktree and a local stand-in for this repository,
then runs the shim from the worktree with the environment a hook gets.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHIMS = {
    # template, action whose pin it reads, script it runs from the cache
    "shared-check": (ROOT / "scripts/repo-checks/shared-check-shim.sh", "repo-checks", "scripts/repo-checks/run.sh"),
    "i18n-validate": (ROOT / "scripts/i18n/validate-shim.sh", "i18n-validate", "scripts/i18n/validate.sh"),
}
# No user or system git config: signing or a global hooksPath would fail the fixture commits.
CLEAN_ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
             "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True, env=env or CLEAN_ENV).stdout.strip()


class ShimsUnderHook(unittest.TestCase):
    def run_shim(self, name: str) -> tuple[subprocess.CompletedProcess[str], Path]:
        shim, action, target = SHIMS[name]
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]

        shared = tmp / "shared"
        (shared / target).parent.mkdir(parents=True)
        (shared / target).write_text("echo shared-ran\n")
        git(shared, "init", "-q")
        git(shared, "add", ".")
        git(shared, *identity, "commit", "-qm", "shared")
        pin = git(shared, "rev-parse", "HEAD")

        product = tmp / "product"
        (product / ".github/workflows").mkdir(parents=True)
        (product / ".github/workflows/ci.yml").write_text(
            f"- uses: MustardSeedNetworks/.github/.github/actions/{action}@{pin} # v0.0.0\n")
        (product / "shim.sh").write_text(shim.read_text())
        git(product, "init", "-q")
        git(product, "add", ".")
        git(product, *identity, "commit", "-qm", "product")
        worktree = tmp / "product-wt"
        git(product, "worktree", "add", "-q", str(worktree), "-b", "topic")

        # What git exports to a hook run from the linked worktree.
        hook_env = dict(CLEAN_ENV, GIT_DIR=git(worktree, "rev-parse", "--absolute-git-dir"),
                        GIT_INDEX_FILE=str(product / ".git/worktrees/product-wt/index"),
                        MSN_SHARED_REPO=str(shared), MSN_SHARED_CACHE=str(tmp / "cache"))
        proc = subprocess.run(["bash", "shim.sh"], cwd=worktree, env=hook_env,
                              capture_output=True, text=True)
        return proc, product

    def check(self, name: str) -> None:
        proc, product = self.run_shim(name)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("shared-ran", proc.stdout)
        config = subprocess.run(["git", "-C", str(product), "config", "--local", "--get", "core.bare"],
                                capture_output=True, text=True, env=CLEAN_ENV).stdout.strip()
        self.assertEqual(config, "false", "the shim re-initialised the product repo")
        self.assertEqual(git(product, "remote"), "", "the shim added a remote to the product repo")

    def test_shared_check_shim(self) -> None:
        self.check("shared-check")

    def test_i18n_validate_shim(self) -> None:
        self.check("i18n-validate")


if __name__ == "__main__":
    unittest.main()
