#!/usr/bin/env python3
"""Fixture runs of the shared release PR freshness check (support plan G-69).

roots v0.65.3: release PR #581 was cut from 61709e736, and #573 (fix) and
#583 (feat, F-96) sat ahead of it in one merge-queue batch, so the tag shipped
F-96 while CHANGELOG.md left it out. Each case runs the workflow step's real
script against a stand-in `gh` that serves the PR, its head's parent, the
compare range and the release-please config.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "release-pr-freshness.yml"
STEP = "      - name: Fail a release PR built from an older main\n"
QUEUE_REF = "refs/heads/gh-readonly-queue/main/pr-581-0123456789abcdef0123456789abcdef01234567"
BASE = "61709e7362b8a4e0e0f7c1f0a1b2c3d4e5f60718"
SECTIONS = [{"type": t, "section": t} for t in ("feat", "fix", "perf", "refactor", "docs", "chore")]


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

FAKE_GH = """\
#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_GH_DIR"]
path = sys.argv[2]
with open(os.path.join(d, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
if "/pulls/" in path:
    print(open(os.path.join(d, "pr.json")).read())
elif "/commits/" in path:
    print(os.environ["FAKE_BASE"])
elif "/compare/" in path:
    print(open(os.path.join(d, "compare.json")).read())
elif "/contents/" in path:
    print(open(os.path.join(d, "config.b64")).read())
else:
    sys.exit(f"unexpected gh call {sys.argv[1:]}")
"""


def commit(sha: str, message: str) -> dict:
    return {"sha": sha.ljust(40, "0"), "commit": {"message": message}}


def release_pr(branch: str = "release-please--branches--main") -> dict:
    return {"node_id": "PR_kwDO581", "head": {"ref": branch, "sha": "6b7005984".ljust(40, "0")}}


class ReleasePrFreshness(unittest.TestCase):
    def run_step(self, commits: list[dict], pr: dict | None = None, status: str = "ahead",
                 sections: list[dict] | None = SECTIONS,
                 head_ref: str = QUEUE_REF) -> tuple[int, str, list[list[str]], str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            gh = root / "bin" / "gh"
            gh.write_text(FAKE_GH)
            gh.chmod(0o755)
            (root / "pr.json").write_text(json.dumps(pr or release_pr()))
            (root / "compare.json").write_text(json.dumps({"status": status, "commits": commits}))
            config = {"changelog-sections": sections} if sections is not None else {}
            (root / "config.b64").write_text(base64.b64encode(json.dumps(config).encode()).decode())
            output = root / "output"
            output.touch()
            work = root / "work"
            work.mkdir()
            env = dict(os.environ, PATH=f"{root / 'bin'}:{os.environ['PATH']}",
                       FAKE_GH_DIR=str(root), FAKE_BASE=BASE, GITHUB_OUTPUT=str(output),
                       REPO="MustardSeedNetworks/roots", HEAD_REF=head_ref, GROUP_HEAD="c6c7e9193",
                       CONFIG_FILE=".github/release-please-config.json",
                       RELEASE_BRANCH="release-please--branches--main", GH_TOKEN="job-token")
            proc = subprocess.run(["bash", "-e", "-c", SCRIPT], cwd=work, env=env,
                                  capture_output=True, text=True)
            log = root / "calls.jsonl"
            calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            return proc.returncode, proc.stdout + proc.stderr, calls, output.read_text()

    def test_the_roots_v0653_batch_fails(self) -> None:
        code, out, _, output = self.run_step([
            commit("156391e5b", "fix(deps): update frontend dependencies (#573)"),
            commit("747468e15", "feat(passwordchange): add a shared password change (F-96) (#583)"),
            commit("c6c7e9193", "chore: release main (#581)"),
        ])
        self.assertEqual(code, 1, out)
        self.assertIn("misses 2 commit(s)", out)
        self.assertIn("747468e15 feat(passwordchange)", out)
        self.assertIn("node_id=PR_kwDO581", output)

    def test_a_release_at_the_front_of_the_queue_passes(self) -> None:
        code, out, _, _ = self.run_step([commit("c6c7e9193", "chore: release main (#581)")])
        self.assertEqual(code, 0, out)
        self.assertIn("covers every releasable commit", out)

    def test_commits_release_please_ignores_do_not_block(self) -> None:
        # release-please would not refresh the PR for these, so blocking would stall the release.
        code, out, _, _ = self.run_step([
            commit("aaaaaaaaa", "Merge branch 'main' into something"),
            commit("bbbbbbbbb", "build: bump the toolchain image (#590)"),
            commit("c6c7e9193", "chore: release main (#581)"),
        ])
        self.assertEqual(code, 0, out)

    def test_a_breaking_change_in_a_hidden_type_blocks(self) -> None:
        code, out, _, _ = self.run_step([
            commit("aaaaaaaaa", "build!: drop the old toolchain (#590)"),
            commit("bbbbbbbbb", "style: reflow\n\nBREAKING CHANGE: config key renamed (#591)"),
            commit("c6c7e9193", "chore: release main (#581)"),
        ])
        self.assertEqual(code, 1, out)
        self.assertIn("misses 2 commit(s)", out)

    def test_hidden_sections_do_not_block(self) -> None:
        sections = [*SECTIONS, {"type": "test", "section": "Tests", "hidden": True}]
        code, out, _, _ = self.run_step([
            commit("aaaaaaaaa", "test(api): cover the refresh path (#590)"),
            commit("c6c7e9193", "chore: release main (#581)"),
        ], sections=sections)
        self.assertEqual(code, 0, out)

    def test_default_sections_without_config(self) -> None:
        code, out, _, _ = self.run_step([
            commit("aaaaaaaaa", "docs: fix a link (#590)"),
            commit("bbbbbbbbb", "perf(scan): batch the probes (#591)"),
            commit("c6c7e9193", "chore: release main (#581)"),
        ], sections=None)
        self.assertEqual(code, 1, out)
        self.assertIn("misses 1 commit(s)", out)

    def test_a_base_off_main_fails(self) -> None:
        code, out, _, _ = self.run_step([], status="diverged")
        self.assertEqual(code, 1, out)
        self.assertIn("not an ancestor", out)

    def test_other_prs_stop_after_one_read(self) -> None:
        code, out, calls, output = self.run_step([], pr=release_pr("feat/f96-change-password"))
        self.assertEqual(code, 0, out)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(output, "")

    def test_a_ref_without_a_pr_number_is_skipped(self) -> None:
        code, out, calls, _ = self.run_step([], head_ref="refs/heads/gh-readonly-queue/main/other")
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
