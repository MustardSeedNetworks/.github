#!/usr/bin/env python3
"""Fixture run of ci-backend.yml's cross-GOOS package list (support plan G-68).

The lint-cross job lints GOOS=darwin and GOOS=windows on Linux with
CGO_ENABLED=0, so it must leave out exactly the packages that cannot be
type-checked there: any package that, with its tests under the lint config's
build tags, does not build without cgo, whether the cgo is its own, a module
package it imports, or a dependency outside the module (niac-go's tests import
gopacket/pcap). The step's real script runs against a small module that has
one of each.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci-backend.yml"
STEP = "      - name: List the packages that build without cgo\n"

FILES = {
    "go.mod": "module example.com/m\n\ngo 1.22\n\nrequire example.com/ext v0.0.0\n\nreplace example.com/ext => ./ext\n",
    "ext/go.mod": "module example.com/ext\n\ngo 1.22\n",
    "ext/ext.go": 'package ext\n\nimport "C"\n\nfunc F() {}\n',
    "clean/c.go": "package clean\n\nfunc C() {}\n",
    "cgoonly/a.go": "package cgoonly\n\nfunc G() int { return h() }\n",
    "cgoonly/a_cgo.go": 'package cgoonly\n\nimport "C"\n\nfunc h() int { return 1 }\n',
    "usesa/u.go": 'package usesa\n\nimport "example.com/m/cgoonly"\n\nvar _ = cgoonly.G\n',
    "usesext/u.go": 'package usesext\n\nimport "example.com/ext"\n\nvar _ = ext.F\n',
    "testext/t.go": "package testext\n",
    "testext/t_test.go": 'package testext_test\n\nimport "example.com/ext"\n\nvar _ = ext.F\n',
    "tagged/x.go": "package tagged\n",
    "tagged/x_test.go": '//go:build integration\n\npackage tagged\n\nimport "example.com/ext"\n\nvar _ = ext.F\n',
    ".golangci.yml": "version: \"2\"\nrun:\n  build-tags:\n    - integration\n",
}

# Stands in for the runner's yq; the expression only reads run.build-tags.
FAKE_YQ = "#!/bin/sh\necho integration\n"


def step_script() -> str:
    """The step's `run: |` block, exactly as the runner receives it."""
    lines = WORKFLOW.read_text().splitlines(keepends=True)
    start = lines.index(STEP)
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    body = []
    for line in lines[run + 1:]:
        if line.strip() and not line.startswith(" " * 10):
            break
        body.append(line)
    return textwrap.dedent("".join(body))


class LintCrossPackages(unittest.TestCase):
    def test_only_packages_that_build_without_cgo_are_linted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module = root / "m"
            for name, body in FILES.items():
                path = module / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body)
            (root / "bin").mkdir()
            yq = root / "bin" / "yq"
            yq.write_text(FAKE_YQ)
            yq.chmod(0o755)
            output = root / "output"
            output.touch()
            env = dict(os.environ, PATH=f"{root / 'bin'}:{os.environ['PATH']}", GOOS="darwin",
                       CGO_ENABLED="0", GOFLAGS="", GOWORK="off", GOTOOLCHAIN="local",
                       RUNNER_TEMP=str(root), GITHUB_OUTPUT=str(output))
            proc = subprocess.run(["bash", "-e", "-c", step_script()], cwd=module, env=env,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(output.read_text(), "list=./clean\n", proc.stdout)
            for skipped in ("cgoonly", "usesa", "usesext", "testext", "tagged"):
                self.assertIn(f"example.com/m/{skipped}\n", proc.stdout)
            self.assertIn("left out as needing cgo: 5", proc.stdout)


if __name__ == "__main__":
    unittest.main()
