#!/usr/bin/env python3
"""Self-test for the cosign-retry action: runs its real steps with a stub
cosign that fails a set number of times."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ACTION = Path(__file__).resolve().parent.parent / ".github/actions/cosign-retry"
STEPS = [
    textwrap.dedent(part.split("\n\n", 1)[0])
    for part in (ACTION / "action.yml").read_text().split("      run: |\n")[1:]
]

STUB = """#!/usr/bin/env bash
echo "$*" >>"$STUB_DIR/calls"
[ "$1" = version ] && { echo "stub cosign"; exit 0; }
left=$(cat "$STUB_DIR/failures")
if [ "$left" -gt 0 ]; then
  echo $((left - 1)) >"$STUB_DIR/failures"
  echo "createLogEntryConflict" >&2
  exit 7
fi
[ "$1" = sign-blob ] && echo "signed $5" >"$4"
exit 0
"""


class CosignRetry(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # A space, as on a macOS path.
        self.dir = Path(tmp.name) / "run ner"
        self.bin = self.dir / "bin"
        self.bin.mkdir(parents=True)
        self.path_file = self.dir / "path"
        self.path_file.touch()
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "RUNNER_TEMP": str(self.dir),
            "GITHUB_ACTION_PATH": str(ACTION),
            "GITHUB_PATH": str(self.path_file),
            "STUB_DIR": str(self.dir),
            "COSIGN_RETRY_PAUSE": "0",
        }
        self.failures(0)

    def failures(self, count: int) -> None:
        (self.dir / "failures").write_text(f"{count}\n")

    def install_stub(self) -> None:
        stub = self.bin / "cosign"
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

    def step(self, script: str) -> subprocess.CompletedProcess[str]:
        """Run one step as the runner does: GITHUB_PATH applies from the next."""
        added = self.path_file.read_text().split("\n")[:-1]
        env = {**self.env, "PATH": ":".join([*reversed(added), self.env["PATH"]])}
        return subprocess.run(("bash", "-c", script), env=env, capture_output=True, text=True, check=False)

    def install(self) -> None:
        self.install_stub()
        for script in STEPS:
            result = self.step(script)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.dir / "calls").unlink()

    def sign(self) -> subprocess.CompletedProcess[str]:
        return self.step('cosign sign-blob --yes --bundle "$STUB_DIR/a b.bundle" "a b.rpm"')

    def calls(self) -> list[str]:
        return (self.dir / "calls").read_text().splitlines()

    def test_signs_once_when_cosign_works(self) -> None:
        self.install()
        result = self.sign()
        self.assertEqual((result.returncode, len(self.calls())), (0, 1))
        self.assertEqual(result.stderr, "")
        self.assertEqual((self.dir / "a b.bundle").read_text(), "signed a b.rpm\n")

    def test_recovers_from_one_failure(self) -> None:
        self.install()
        self.failures(1)
        result = self.sign()
        self.assertEqual((result.returncode, len(self.calls())), (0, 2))
        self.assertIn("::warning::cosign could not sign a b.rpm (try 1 of 3, exit 7)", result.stderr)
        self.assertEqual((self.dir / "a b.bundle").read_text(), "signed a b.rpm\n")

    def test_fails_after_three_tries_with_cosigns_status(self) -> None:
        self.install()
        self.failures(9)
        result = self.sign()
        self.assertEqual((result.returncode, len(self.calls())), (7, 3))
        self.assertIn("::error::cosign could not sign a b.rpm in 3 tries (exit 7)", result.stderr)
        self.assertFalse((self.dir / "a b.bundle").exists())

    def test_other_commands_are_not_retried(self) -> None:
        self.install()
        self.failures(1)
        result = self.step("cosign verify-blob a.rpm")
        self.assertEqual((result.returncode, self.calls()), (7, ["verify-blob a.rpm"]))

    def test_running_the_action_twice_keeps_the_real_cosign(self) -> None:
        self.install()
        for script in STEPS:
            self.assertEqual(self.step(script).returncode, 0)
        self.assertEqual((self.dir / "cosign-retry/real-cosign").read_text(), f"{self.bin}/cosign\n")

    def test_fails_when_cosign_is_not_installed(self) -> None:
        result = self.step(STEPS[0])
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::cosign is not installed", result.stdout)

    def test_fails_when_another_cosign_comes_first(self) -> None:
        self.install_stub()
        self.assertEqual(self.step(STEPS[0]).returncode, 0)
        self.path_file.write_text("")
        result = self.step(STEPS[1])
        self.assertEqual(result.returncode, 1)
        self.assertIn("signing would not be retried", result.stdout)


if __name__ == "__main__":
    unittest.main()
