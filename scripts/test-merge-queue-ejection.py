#!/usr/bin/env python3
"""Fixture runs of the shared merge-queue ejection stop (support plan G-17).

trellis#731 re-entered the merge queue 294 times because nothing counted its
failed-checks ejections. Each case runs the workflow step's real script against
a stand-in `gh` that serves a fixture timeline and records every call, so the
stop must fire on the second failure, stay quiet on the first and on every
removal that is not a check failure, and restart its count only after its own
comment or, on a PR a person opened, after a push.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "merge-queue-ejection.yml"
STEP = "      - name: Stop a PR that keeps failing in the merge queue\n"
MARKER = "<!-- merge-queue-ejection -->"
QUEUE_REF = "refs/heads/gh-readonly-queue/main/pr-731-0123456789abcdef0123456789abcdef01234567"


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


SCRIPT = step_script()

# Serves the two reads the step makes and logs everything else it runs.
FAKE_GH = """\
#!/usr/bin/env python3
import json, os, sys
fixtures = os.environ["FAKE_GH_DIR"]
args = sys.argv[1:]
query = next((a[len("query="):] for a in args if a.startswith("query=")), "")
if args[:2] == ["api", "graphql"] and "--paginate" in args:
    for node in json.load(open(os.path.join(fixtures, "timeline.json"))):
        print(json.dumps(node))
elif args[:2] == ["api", "graphql"] and "isInMergeQueue" in query:
    print(open(os.path.join(fixtures, "pr.json")).read())
else:
    refuse = os.environ.get("FAKE_GH_REFUSE")
    if refuse and refuse in query:
        print("GraphQL: Resource not accessible by integration", file=sys.stderr)
        sys.exit(1)
    with open(os.path.join(fixtures, "calls.jsonl"), "a") as fh:
        fh.write(json.dumps(args) + "\\n")
    with open(os.path.join(fixtures, "tokens.jsonl"), "a") as fh:
        fh.write(json.dumps(os.environ.get("GH_TOKEN")) + "\\n")
"""


def removed(minute: int, reason: str) -> dict:
    return {"__typename": "RemovedFromMergeQueueEvent",
            "createdAt": f"2026-10-07T14:{minute:02d}:00Z", "reason": reason}


def comment(minute: int, login: str, body: str = MARKER) -> dict:
    return {"__typename": "IssueComment", "createdAt": f"2026-10-07T14:{minute:02d}:00Z",
            "body": body, "author": {"login": login}}


def commit(minute: int) -> dict:
    return {"__typename": "PullRequestCommit",
            "commit": {"committedDate": f"2026-10-07T14:{minute:02d}:00Z"}}


def force_push(minute: int) -> dict:
    return {"__typename": "HeadRefForcePushedEvent", "createdAt": f"2026-10-07T14:{minute:02d}:00Z"}


def pr(author: str = "renovate", queued: bool = False, armed: bool = True) -> dict:
    return {"id": "PR_kwDO731", "isInMergeQueue": queued,
            "autoMergeRequest": {"enabledAt": "2026-10-06T10:58:55Z"} if armed else None,
            "author": {"login": author, "__typename": "User" if author == "krisarmstrong" else "Bot"}}


class MergeQueueEjection(unittest.TestCase):
    def run_step(self, timeline: list[dict], state: dict, head_ref: str = QUEUE_REF,
                 refuse: str = "") -> tuple[int, str, list[list[str]]]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            gh = root / "bin" / "gh"
            gh.write_text(FAKE_GH)
            gh.chmod(0o755)
            (root / "timeline.json").write_text(json.dumps(timeline))
            (root / "pr.json").write_text(json.dumps(state))
            work = root / "work"
            work.mkdir()
            env = dict(os.environ, PATH=f"{root / 'bin'}:{os.environ['PATH']}",
                       FAKE_GH_DIR=str(root), REPO="MustardSeedNetworks/trellis", HEAD_REF=head_ref,
                       GH_TOKEN="job-token", APP_TOKEN="app-token", FAKE_GH_REFUSE=refuse)
            # GitHub's `bash -e {0}` shell, which the step runs under.
            proc = subprocess.run(["bash", "-e", "-c", SCRIPT], cwd=work, env=env,
                                  capture_output=True, text=True)
            log = root / "calls.jsonl"
            calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            tokens = root / "tokens.jsonl"
            self.tokens = [json.loads(line) for line in tokens.read_text().splitlines()] if tokens.exists() else []
            return proc.returncode, proc.stdout + proc.stderr, calls

    @staticmethod
    def mutations(calls: list[list[str]]) -> list[str]:
        return [a.split("{")[1].split("(")[0].strip()
                for call in calls for a in call if a.startswith("query=mutation")]

    @staticmethod
    def comments(calls: list[list[str]]) -> list[str]:
        return [call[call.index("--body") + 1] for call in calls if call[:2] == ["pr", "comment"]]

    def test_first_failure_is_retried(self) -> None:
        code, out, calls = self.run_step([removed(1, "failed_checks")], pr())
        self.assertEqual(code, 0, out)
        self.assertIn("1 failed-checks ejection(s)", out)
        self.assertEqual(calls, [])

    def test_second_failure_stops_a_renovate_pr(self) -> None:
        code, out, calls = self.run_step([removed(1, "failed_checks"), removed(9, "failed_checks")], pr())
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mutations(calls), ["disablePullRequestAutoMerge"])
        self.assertIn(["pr", "edit", "731", "--repo", "MustardSeedNetworks/trellis",
                       "--add-label", "stop-updating"], calls)
        self.assertTrue(any(c[:3] == ["label", "create", "stop-updating"] for c in calls), calls)
        [body] = self.comments(calls)
        self.assertTrue(body.startswith(MARKER), body)
        self.assertIn("remove `stop-updating`", body)

    def test_a_pr_already_back_in_the_queue_is_dequeued(self) -> None:
        code, out, calls = self.run_step([removed(1, "failed_checks"), removed(9, "failed_checks")],
                                         pr(queued=True, armed=False))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mutations(calls), ["dequeuePullRequest"])

    def test_an_armed_pr_back_in_the_queue_is_disarmed_before_the_dequeue(self) -> None:
        # Disarming first stops the re-entry even if the dequeue is refused.
        code, out, calls = self.run_step([removed(1, "failed_checks"), removed(9, "failed_checks")],
                                         pr(queued=True, armed=True))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mutations(calls), ["disablePullRequestAutoMerge", "dequeuePullRequest"])

    def test_mutations_run_as_the_app_and_the_rest_as_the_job(self) -> None:
        # The job's GITHUB_TOKEN is refused dequeuePullRequest (niac-go run 49385828296).
        code, out, calls = self.run_step([removed(1, "failed_checks"), removed(9, "failed_checks")],
                                         pr(queued=True, armed=True))
        self.assertEqual(code, 0, out)
        for call, token in zip(calls, self.tokens, strict=True):
            mutation = any(a.startswith("query=mutation") for a in call)
            self.assertEqual(token, "app-token" if mutation else "job-token", call)

    def test_the_label_is_added_before_any_mutation(self) -> None:
        code, out, calls = self.run_step([removed(1, "failed_checks"), removed(9, "failed_checks")],
                                         pr(queued=True, armed=True))
        self.assertEqual(code, 0, out)
        label = calls.index(["pr", "edit", "731", "--repo", "MustardSeedNetworks/trellis",
                             "--add-label", "stop-updating"])
        first_mutation = next(i for i, c in enumerate(calls) if any(a.startswith("query=mutation") for a in c))
        self.assertLess(label, first_mutation, calls)

    def test_a_refused_dequeue_still_disarms_labels_comments_and_fails(self) -> None:
        # niac-go run 49385828296: the refused dequeue used to abort everything after it.
        code, out, calls = self.run_step([removed(1, "failed_checks"), removed(9, "failed_checks")],
                                         pr(queued=True, armed=True), refuse="dequeuePullRequest")
        self.assertNotEqual(code, 0, out)
        self.assertIn("refused dequeuePullRequest", out)
        self.assertEqual(self.mutations(calls), ["disablePullRequestAutoMerge"])
        self.assertIn(["pr", "edit", "731", "--repo", "MustardSeedNetworks/trellis",
                       "--add-label", "stop-updating"], calls)
        self.assertEqual(len(self.comments(calls)), 1)

    def test_a_refused_disarm_still_dequeues_and_fails(self) -> None:
        code, out, calls = self.run_step([removed(1, "failed_checks"), removed(9, "failed_checks")],
                                         pr(queued=True, armed=True), refuse="disablePullRequestAutoMerge")
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.mutations(calls), ["dequeuePullRequest"])

    def test_a_human_pr_is_disarmed_without_the_renovate_label(self) -> None:
        code, out, calls = self.run_step([removed(1, "failed_checks"), removed(9, "failed_checks")],
                                         pr(author="krisarmstrong"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mutations(calls), ["disablePullRequestAutoMerge"])
        self.assertFalse(any("stop-updating" in c for call in calls for c in call[:-1]), calls)
        [body] = self.comments(calls)
        self.assertNotIn("stop-updating", body)
        self.assertIn("gh pr merge --auto", body)

    def test_only_check_failures_count(self) -> None:
        timeline = [removed(1, "merge_conflict"), removed(2, "checks_timed_out"),
                    removed(3, "failed_checks")]
        code, out, calls = self.run_step(timeline, pr())
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, [])

    def test_the_count_restarts_after_its_own_stop(self) -> None:
        timeline = [removed(1, "failed_checks"), removed(2, "failed_checks"),
                    comment(3, "github-actions"), removed(4, "failed_checks")]
        code, out, calls = self.run_step(timeline, pr())
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, [])

    def test_a_persons_push_restarts_the_count(self) -> None:
        # niac-go#3687: two ejections, then the fix, then removed again on entry.
        for push in (commit(10), force_push(10)):
            code, out, calls = self.run_step(
                [commit(0), removed(1, "failed_checks"), removed(9, "failed_checks"), push],
                pr(author="krisarmstrong", queued=True))
            self.assertEqual(code, 0, out)
            self.assertIn("0 failed-checks ejection(s) since the last stop or push", out)
            self.assertEqual(calls, [])

    def test_two_failures_after_a_persons_push_stop_the_pr(self) -> None:
        timeline = [removed(1, "failed_checks"), commit(2), removed(3, "failed_checks"),
                    removed(9, "failed_checks")]
        code, out, calls = self.run_step(timeline, pr(author="krisarmstrong"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mutations(calls), ["disablePullRequestAutoMerge"])
        self.assertIn("2 times", self.comments(calls)[0])

    def test_a_rebase_dated_before_the_failures_restarts_the_count(self) -> None:
        # The commit keeps an old date; only the force-push event is new.
        timeline = [removed(3, "failed_checks"), removed(9, "failed_checks"), commit(2), force_push(12)]
        code, out, calls = self.run_step(timeline, pr(author="krisarmstrong"))
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, [])

    def test_a_bots_push_does_not_restart_the_count(self) -> None:
        timeline = [removed(1, "failed_checks"), removed(9, "failed_checks"), commit(10), force_push(11)]
        for author in ("renovate", "msn-ci-bot"):
            code, out, calls = self.run_step(timeline, pr(author=author))
            self.assertEqual(code, 0, out)
            self.assertEqual(self.mutations(calls), ["disablePullRequestAutoMerge"])

    def test_a_marker_from_anyone_else_does_not_restart_it(self) -> None:
        timeline = [removed(1, "failed_checks"), comment(2, "krisarmstrong"),
                    removed(4, "failed_checks")]
        code, out, calls = self.run_step(timeline, pr())
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mutations(calls), ["disablePullRequestAutoMerge"])

    def test_the_timeline_is_read_in_time_order(self) -> None:
        timeline = [removed(4, "failed_checks"), comment(3, "github-actions"),
                    removed(1, "failed_checks"), removed(2, "failed_checks")]
        code, out, calls = self.run_step(timeline, pr())
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, [])

    def test_the_pr_number_comes_from_the_queue_branch(self) -> None:
        timeline = [removed(1, "failed_checks"), removed(9, "failed_checks")]
        code, out, calls = self.run_step(timeline, pr(), "gh-readonly-queue/main/pr-731-abc123")
        self.assertEqual(code, 0, out)
        self.assertIn("#731:", out)

    def test_a_ref_that_is_not_a_queue_branch_is_ignored(self) -> None:
        for ref in ("", "refs/heads/main", "refs/heads/gh-readonly-queue/main/pr--abc", "refs/heads/feat/pr-x-1"):
            code, out, calls = self.run_step([removed(1, "failed_checks"), removed(9, "failed_checks")],
                                             pr(), ref)
            self.assertEqual(code, 0, out)
            self.assertIn("nothing to count", out)
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
