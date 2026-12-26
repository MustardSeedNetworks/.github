#!/usr/bin/env python3
"""Self-test for the verified download: runs scripts/fetch-verified.sh and the
copy in gitleaks.yml against a local server that refuses the first requests."""

from __future__ import annotations

import hashlib
import http.server
import io
import os
import subprocess
import tarfile
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/fetch-verified.sh"
WORKFLOW = (ROOT / ".github/workflows/gitleaks.yml").read_text()
INSTALL = textwrap.dedent(
    WORKFLOW.split("name: Install gitleaks\n", 1)[1].split("run: |\n", 1)[1].split("\n\n", 1)[0]
)


def archive() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        tar.addfile(tarfile.TarInfo("gitleaks"))
    return out.getvalue()


BODY = archive()
SHA256 = hashlib.sha256(BODY).hexdigest()


class FetchVerified(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.pauses = self.dir / "pauses"
        self.pauses.touch()
        sleep = self.dir / "sleep"
        sleep.write_text(f'#!/bin/sh\necho "$1" >>"{self.pauses}"\n')
        sleep.chmod(0o755)

        self.refusals: list[int] = []
        self.requests = 0
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                test.requests += 1
                status = test.refusals.pop(0) if test.refusals else 200
                self.send_response(status)
                self.end_headers()
                if status == 200:
                    self.wfile.write(BODY)

            def log_message(self, *_: object) -> None:
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{server.server_port}"

    def fetch(self, copy: str, sha256: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PATH": f"{self.dir}:{os.environ['PATH']}", "RUNNER_TEMP": str(self.dir),
               "GITHUB_ENV": str(self.dir / "env"), "GITLEAKS_VERSION": "1", "GITLEAKS_SHA256": sha256}
        if copy == "script":
            command = [str(SCRIPT), f"{self.base}/tool.tar.gz", sha256, str(self.dir / "tool.tar.gz")]
        else:
            command = ["bash", "-c", INSTALL.replace("https://github.com", self.base)]
        return subprocess.run(command, env=env, capture_output=True, text=True)

    def check(self, refusals: list[int], sha256: str, ok: bool, pauses: list[str], says: str) -> None:
        for copy in ("script", "gitleaks.yml"):
            with self.subTest(copy=copy):
                self.refusals, self.requests = list(refusals), 0
                self.pauses.write_text("")
                run = self.fetch(copy, sha256)
                self.assertEqual(run.returncode == 0, ok, run.stdout + run.stderr)
                self.assertEqual(self.pauses.read_text().split(), pauses)
                self.assertEqual(self.requests, len(pauses) + 1)
                self.assertIn(says, run.stdout)

    def test_a_first_answer_needs_no_retry(self) -> None:
        self.check([], SHA256, True, [], "OK")

    def test_a_refused_download_is_tried_again(self) -> None:
        self.check([403, 503], SHA256, True, ["5", "15"], "OK")

    def test_a_lasting_refusal_fails_clearly(self) -> None:
        self.check([403] * 9, SHA256, False, ["5", "15", "35"], "::error::could not download http")

    def test_a_wrong_checksum_fails_at_once(self) -> None:
        self.check([], "0" * 64, False, [], "FAILED")


if __name__ == "__main__":
    unittest.main()
