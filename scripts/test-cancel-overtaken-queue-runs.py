#!/usr/bin/env python3
"""Fixture runs of the shared stop for overtaken queue runs (support plan G-87).

Each case runs the workflow step's real script against a stand-in `gh` that
applies the script's own filter with jq and records what it cancels.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "cancel-overtaken-queue-runs.yml"
BASE = "0123456789abcdef0123456789abcdef01234567"
OTHER = "89abcdef0123456789abcdef0123456789abcdef"
ME = {"id": 500, "workflow_id": 7, "run_number": 50}

FAKE_GH = """\
#!/usr/bin/env python3
import json, os, subprocess, sys
args, folder = sys.argv[1:], os.environ["FAKE_GH_DIR"]
if "POST" in args:
    with open(os.path.join(folder, "calls"), "a") as fh:
        fh.write(args[-1] + "\\n")
    sys.exit(int(os.environ.get("FAKE_GH_REFUSE", "0")))
name = {"repos/o/r/actions/runs/500": "me.json",
        "repos/o/r/actions/workflows/7/runs?event=merge_group&per_page=100": "runs.json"}[args[1]]
sys.exit(subprocess.run(["jq", "-r", args[args.index("--jq") + 1], os.path.join(folder, name)]).returncode)
"""


def step_script() -> str:
    """The step's `run: |` block, exactly as the runner receives it."""
    _, _, body = WORKFLOW.read_text().partition("        run: |\n")
    return textwrap.dedent(body)


def queued(run_id: int, number: int, pr: int = 12, **fields: str) -> dict:
    return {"id": run_id, "run_number": number, "event": "merge_group", "status": "in_progress",
            "head_branch": f"gh-readonly-queue/main/pr-{pr}-{OTHER}", **fields}


class CancelOvertakenQueueRuns(unittest.TestCase):
    def cancelled(self, *runs: dict, ref: str = f"refs/heads/gh-readonly-queue/main/pr-12-{BASE}",
                  refuse: bool = False, status: int = 0) -> list[int]:
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            (tmp / "gh").write_text(FAKE_GH)
            (tmp / "gh").chmod(0o755)
            (tmp / "me.json").write_text(json.dumps(ME))
            (tmp / "runs.json").write_text(json.dumps({"workflow_runs": list(runs)}))
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "FAKE_GH_DIR": folder,
                   "FAKE_GH_REFUSE": str(int(refuse)), "REPO": "o/r", "HEAD_REF": ref, "RUN_ID": "500"}
            done = subprocess.run(["bash", "-c", step_script()], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, status, done.stdout + done.stderr)
            calls = tmp / "calls"
            return [int(line.split("/")[-2]) for line in calls.read_text().splitlines()] if calls.exists() else []

    def test_older_unfinished_runs_of_the_same_pr_are_cancelled(self) -> None:
        self.assertEqual(self.cancelled(queued(500, 50), queued(490, 49), queued(480, 48, status="queued")), [490, 480])

    def test_every_other_run_is_left_alone(self) -> None:
        self.assertEqual(self.cancelled(
            queued(510, 51),
            queued(490, 49, status="completed"),
            queued(480, 48, pr=1),
            queued(470, 47, pr=123),
            queued(460, 46, event="pull_request"),
            queued(450, 45, head_branch="main"),
        ), [])

    def test_a_refused_cancellation_does_not_stop_the_others(self) -> None:
        self.assertEqual(self.cancelled(queued(490, 49), queued(480, 48), refuse=True), [490, 480])

    def test_only_a_queue_branch_of_main_is_accepted(self) -> None:
        for ref in ("refs/heads/main", "refs/heads/gh-readonly-queue/main/pr-0-" + BASE,
                    "refs/heads/gh-readonly-queue/main/pr-12-short", f"refs/heads/x/gh-readonly-queue/main/pr-12-{BASE}",
                    f"refs/heads/gh-readonly-queue/main/pr-12-{BASE}\n", "refs/heads/gh-readonly-queue/main/pr-$(id)-" + BASE):
            with self.subTest(ref=ref):
                self.assertEqual(self.cancelled(queued(490, 49), ref=ref, status=1), [])

    def test_the_job_can_only_cancel_runs_and_never_fails_the_queue(self) -> None:
        text = WORKFLOW.read_text()
        self.assertIn("\npermissions: {}\n", text)
        self.assertIn("    continue-on-error: true\n    permissions:\n      actions: write\n    steps:\n", text)
        self.assertNotIn("        uses:", text)
        self.assertNotIn("${{", step_script())


if __name__ == "__main__":
    unittest.main()
