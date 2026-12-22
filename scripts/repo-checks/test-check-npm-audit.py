#!/usr/bin/env python3
"""Self-tests for the npm-audit repo check, driven by a stub npm on PATH."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")

OUTAGE = {"error": {"summary": "audit endpoint returned an error"}}


def report(high: int = 0, critical: int = 0, **packages: str) -> dict:
    return {
        "metadata": {
            "vulnerabilities": {
                "high": high,
                "critical": critical,
                "total": high + critical,
            }
        },
        "vulnerabilities": {
            name: {"severity": severity, "range": "<1.0.0"}
            for name, severity in packages.items()
        },
    }


class NpmAuditTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        base = Path(self.temp_dir.name)
        self.root = base / "repo"
        self.stub = base / "stub"
        self.stub.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.lock("ui")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def lock(self, directory: str) -> None:
        target = self.root / directory / "package-lock.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)

    def check(
        self, *replies: object
    ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        """Run the check; npm's nth call prints the nth reply, then the last."""
        for old in self.stub.iterdir():
            old.unlink()
        for number, reply in enumerate(replies, 1):
            text = reply if isinstance(reply, str) else json.dumps(reply)
            (self.stub / f"reply-{number}").write_text(text, encoding="utf-8")
        npm = self.stub / "npm"
        npm.write_text(
            "#!/usr/bin/env bash\n"
            'here=$(dirname "$0")\n'
            'basename "$PWD" >>"$here/calls"\n'
            'n=$(wc -l <"$here/calls" | tr -d " ")\n'
            f'[ "$n" -le {len(replies)} ] || n={len(replies)}\n'
            'cat "$here/reply-$n"\n'
            "exit 1\n",
            encoding="utf-8",
        )
        npm.chmod(0o755)
        result = subprocess.run(
            ["bash", str(RUN), "npm-audit"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
            env={
                **os.environ,
                "PATH": f"{self.stub}{os.pathsep}{os.environ['PATH']}",
                "NPM_AUDIT_RETRY_DELAY": "0",
            },
        )
        calls = self.stub / "calls"
        return result, calls.read_text().split() if calls.exists() else []

    def test_clean_audit_passes_without_a_retry(self) -> None:
        result, calls = self.check(report())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["ui"])

    def test_high_and_critical_findings_fail_without_a_retry(self) -> None:
        for reply in (report(high=1, foo="high"), report(critical=1, foo="critical")):
            with self.subTest(reply=reply):
                result, calls = self.check(reply)
                self.assertEqual(result.returncode, 1)
                self.assertIn("foo <1.0.0", result.stdout)
                self.assertEqual(calls, ["ui"])

    def test_outage_is_retried(self) -> None:
        result, calls = self.check(OUTAGE, report())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 2)

    def test_sustained_outage_fails(self) -> None:
        result, calls = self.check(OUTAGE)
        self.assertEqual(result.returncode, 1)
        self.assertIn("did not run", result.stdout)
        self.assertEqual(len(calls), 3)

    def test_finding_that_reads_like_an_outage_is_a_finding(self) -> None:
        result, calls = self.check(report(high=1, **{"network-error": "high"}))
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("did not run", result.stdout)
        self.assertEqual(len(calls), 1)

    def test_unreadable_output_fails_closed(self) -> None:
        for reply in ("", "not json", "{}"):
            with self.subTest(reply=reply):
                self.assertEqual(self.check(reply)[0].returncode, 1)

    def test_every_lockfile_is_audited(self) -> None:
        self.lock(".")
        result, calls = self.check(report(high=1, foo="high"), report())
        self.assertEqual(
            result.returncode, 1, "a clean second lockfile must not hide the first"
        )
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
