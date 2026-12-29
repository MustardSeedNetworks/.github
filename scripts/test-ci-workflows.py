#!/usr/bin/env python3
"""The reusable product-CI workflows are the contract product repos pin.

These checks are what a review of the YAML would otherwise have to re-do by
hand: the aggregator does not use always(), a cancelled result still fails the
gate when the job does run, every action is pinned, and the input names the
headers advertise are the ones the files declare.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"

NEW = {
    "ci-changes.yml": {
        "filters",
        "full",
        "queue-filters",
    },
    "ci-backend.yml": {
        "enabled",
        "go-cache",
        "go-version-file",
        "node-version-file",
        "npm-version",
        "setup-node",
        "ui-artifact",
        "ui-artifact-path",
        "ui-dir",
        "ui-install",
        "golangci-lint-version",
        "golangci-lint-args",
        "lint-cross",
        "skip-native-on-pull-request",
        "windows-on-pull-request",
        "cgo-enabled-windows",
        "fetch-depth",
        "native-fetch-depth",
        "timeout-minutes",
        "pre-command",
        "build-command",
        "vet-command",
        "windows-vet-command",
        "extra-command",
        "test-command",
        "coverage-command",
        "tidy-command",
        "darwin-build-command",
        "darwin-vet-command",
        "darwin-test-command",
        "windows-build-command",
        "windows-vet-only-command",
        "windows-test-command",
    },
    "ci-race.yml": {
        "enabled",
        "go-cache",
        "go-version-file",
        "ui-artifact",
        "ui-artifact-path",
        "pre-command",
        "test-command",
        "skip-network-tests",
        "timeout-minutes",
    },
    "ci-frontend.yml": {
        "enabled",
        "ui-dir",
        "node-version-file",
        "npm-version",
        "install-command",
        "check-lockfile",
        "typecheck-command",
        "lint-command",
        "test-command",
        "extra-command",
        "timeout-minutes",
    },
    "ci-go-cache.yml": {
        "go-version-file",
        "race-command",
        "backend-command",
    },
    "ci-cache-warm.yml": {
        "apt-packages",
        "go-command",
        "workspace-go-cache",
        "ui-dir",
    },
    "ci-storybook.yml": {
        "enabled",
        "ui-dir",
        "node-version-file",
        "npm-version",
        "install-command",
        "playwright-image",
        "playwright-container-options",
        "test-command",
        "contract-command",
        "timeout-minutes",
    },
    "ci-e2e.yml": {
        "enabled",
        "skip-drafts",
        "backend-result",
        "frontend-result",
        "playwright-image",
        "playwright-container-options",
        "browsers",
        "run-shards",
        "shards",
        "shard-count",
        "ui-dir",
        "node-version-file",
        "npm-version",
        "ui-artifact",
        "ui-artifact-path",
        "fetch-depth",
        "build-daemon",
        "go-version-file",
        "daemon-runner",
        "static-libpcap",
        "static-libpcap-command",
        "require-static-libpcap",
        "daemon-build-command",
        "daemon-binary",
        "daemon-artifact",
        "daemon-extra-files",
        "prepare-command",
        "test-command",
        "run-smoke",
        "smoke-command",
        "report-path",
        "flake-report",
        "flake-budget",
        "server-log",
        "timeout-minutes",
    },
    "ci-complete.yml": {"results"},
    "ui-visual.yml": {
        "ui-dir",
        "node-version-file",
        "npm-version",
        "install-command",
        "playwright-image",
        "playwright-container-options",
        "build-command",
        "test-command",
        "update-snapshots",
        "update-command",
        "snapshot-dir",
        "report-dir",
        "timeout-minutes",
    },
}

SHA = re.compile(r"^[0-9a-f]{40}$")
USES = re.compile(r"^\s*(?:-\s*)?uses:\s*(?P<ref>\S+)")
INPUT_KEY = re.compile(r"^      ([a-z][a-z0-9-]*):\s*$")


def workflow_inputs(text: str) -> set[str]:
    """Keys directly under workflow_call.inputs. Descriptions are nested deeper."""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line == "    inputs:":
            start = i + 1
            break
    if start is None:
        return set()
    keys = set()
    for line in lines[start:]:
        if line.startswith("    ") and not line.startswith("      "):
            break
        m = INPUT_KEY.match(line)
        if m:
            keys.add(m.group(1))
    return keys


def complete_script() -> str:
    text = (WORKFLOWS / "ci-complete.yml").read_text()
    match = re.search(r"python3 - <<'PY'\n(.*)\n {10}PY\n", text, re.S)
    if not match:
        raise AssertionError("ci-complete.yml has no inline checker")
    return textwrap.dedent(match.group(1))


def run_complete(results: object) -> tuple[int, str]:
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "check.py"
        script.write_text(complete_script())
        proc = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            env={**os.environ, "RESULTS": json.dumps(results)},
            check=False,
        )
    return proc.returncode, proc.stdout + proc.stderr


class ReusableWorkflows(unittest.TestCase):
    def test_each_workflow_is_workflow_call_with_the_declared_inputs(self) -> None:
        for name, want in NEW.items():
            text = (WORKFLOWS / name).read_text()
            self.assertIn("workflow_call:", text, name)
            self.assertIn("\npermissions: {}\n", text, name)
            self.assertEqual(workflow_inputs(text), want, name)

    def test_actions_are_sha_pinned_in_this_repo(self) -> None:
        """A relative uses: ./ in a called workflow resolves in the caller.

        stem#1792 had to copy apt-install and flake-budget for that reason.
        The shared workflows pin the copies that live here.
        """
        shared = re.compile(
            r"^MustardSeedNetworks/\.github/\.github/actions/(?P<action>[a-z0-9-]+)@(?P<sha>[0-9a-f]{40})$"
        )
        needs_apt = {"ci-e2e.yml"}
        for name in NEW:
            actions = set()
            for lineno, line in enumerate((WORKFLOWS / name).read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                match = USES.match(line)
                if not match:
                    continue
                ref = match.group("ref")
                self.assertFalse(
                    ref.startswith("./"),
                    f"{name}:{lineno}: {ref} resolves in the caller",
                )
                _, _, version = ref.partition("@")
                self.assertTrue(
                    SHA.match(version),
                    f"{name}:{lineno}: {ref} is not a 40-hex pin",
                )
                shared_match = shared.match(ref)
                if shared_match:
                    actions.add(shared_match.group("action"))
            if name in needs_apt:
                self.assertIn("apt-install", actions, name)
            if name == "ci-e2e.yml":
                self.assertIn("flake-budget", actions, name)

    def test_no_job_or_step_uses_always(self) -> None:
        """always() is how a cancelled run posted a red CI Complete."""
        for name in NEW:
            for lineno, line in enumerate((WORKFLOWS / name).read_text().splitlines(), 1):
                code = line.split("#", 1)[0]
                self.assertNotIn(
                    "always()",
                    code,
                    f"{name}:{lineno} uses always()",
                )

    def test_called_workflows_never_save_a_cache_from_a_pull_request(self) -> None:
        """Caches are per ref, so a PR's save dies when the PR merges.

        license-check.yml's stock setup-go (cache: true) and setup-node
        (cache: npm) left 43 such caches, 6.7 GB, in seed alone (G-58).
        A called workflow either uses the fleet composites, which save on
        the default branch only, or turns the stock action's cache off.
        """
        for path in sorted(WORKFLOWS.glob("*.yml")):
            text = path.read_text()
            if "workflow_call:" not in text:
                continue
            lines = text.splitlines()
            for i, line in enumerate(lines):
                m = re.search(r"uses: actions/setup-(go|node)@", line.split("#", 1)[0])
                if not m:
                    continue
                indent = len(line) - len(line.lstrip(" -"))
                block = []
                for nxt in lines[i + 1:]:
                    if nxt.strip() and len(nxt) - len(nxt.lstrip(" ")) <= indent - 2:
                        break
                    if nxt.lstrip().startswith("- "):
                        break
                    block.append(nxt.strip())
                where = f"{path.name}:{i + 1}"
                if m.group(1) == "go":
                    self.assertIn("cache: false", block, f"{where}: stock setup-go caches on every ref")
                else:
                    self.assertIn("package-manager-cache: false", block, f"{where}: stock setup-node caches on every ref")
                    self.assertFalse(
                        any(b.startswith("cache:") and b not in ("cache: ''", 'cache: ""') for b in block),
                        f"{where}: stock setup-node caches on every ref",
                    )

    def test_license_check_restores_without_saving(self) -> None:
        text = (WORKFLOWS / "license-check.yml").read_text()
        self.assertRegex(text, r"actions/setup-go@[0-9a-f]{40}[^\n]*\n\s+with:\n\s+save: 'false'")
        self.assertIn("MustardSeedNetworks/.github/.github/actions/setup-node@", text)

    def test_cache_warm_skips_the_build_on_an_exact_hit(self) -> None:
        text = (WORKFLOWS / "ci-cache-warm.yml").read_text()
        self.assertIn("if: steps.go.outputs.cache-hit != 'true'", text)
        self.assertIn("steps.node.outputs.cache-hit != 'true'", text)
        self.assertNotIn("save: 'false'", text)

    def test_the_container_go_cache_is_saved_and_restored_under_one_key(self) -> None:
        """A key built differently on one side never matches, and fails silently as a cold build."""
        texts = {n: (WORKFLOWS / n).read_text() for n in ("ci-backend.yml", "ci-race.yml", "ci-go-cache.yml")}
        scripts, images = set(), set()
        for text in texts.values():
            step = text[text.index("- name: Key the Go build cache"):]
            scripts.add(step[step.index("run: |"):step.index("GITHUB_OUTPUT")])
            images.add(re.search(r"image: (ghcr\.io/mustardseednetworks/ci-linux\S+)", text).group(1))
        self.assertEqual(len(scripts), 1)
        self.assertEqual(len(images), 1)
        env = "${{ steps.go-cache-key.outputs.env }}-${{ hashFiles('**/go.sum') }}-"
        self.assertIn(f"key: ci-linux-go-${{{{ matrix.kind }}}}-{env}", texts["ci-go-cache.yml"])
        for name, kind in (("ci-backend.yml", "backend"), ("ci-race.yml", "race")):
            self.assertIn(f"key: ci-linux-go-{kind}-{env}", texts[name])
            self.assertIn("GOFLAGS: ${{ inputs.go-cache && '-count=1' || '' }}", texts[name])
            self.assertNotIn("actions/cache/save@", texts[name])
            self.assertNotIn("uses: actions/cache@", texts[name])

    def test_the_container_go_cache_is_saved_only_after_ci_passed(self) -> None:
        text = (WORKFLOWS / "ci-go-cache.yml").read_text()
        save = text[text.index("\n  save:\n"):text.index("\n  prune:\n")]
        self.assertIn("needs: tested", save)
        self.assertNotIn("cache/restore", save)
        self.assertNotIn("restore-keys", text)

    def run_script(self, path: Path, env: dict[str, str], answers: dict[str, object], tools: dict[str, str] | None = None):
        """A step's own script against a fake gh. Returns the exit code, the gh calls and the job outputs.

        `answers` maps the start of an API path to GitHub's answer, on which the script's own --jq runs. A list
        in a tuple holds one answer per call, the last one repeating. An API path without an answer fails.
        """
        text = path.read_text()
        lines = text[text.rindex("run: |\n") + len("run: |\n"):]
        with tempfile.TemporaryDirectory() as tmp:
            log, out, data = (Path(tmp) / n for n in ("log", "out", "data"))
            out.touch()
            log.touch()
            data.write_text(json.dumps({k: list(v) if isinstance(v, tuple) else [v] for k, v in answers.items()}))
            fake = textwrap.dedent(f"""\
                #!{sys.executable}
                import json, subprocess, sys
                args = sys.argv[1:]
                calls = open({str(log)!r}).read().splitlines()
                open({str(log)!r}, "a").write(json.dumps(args) + "\\n")
                if args[0] != "api":
                    sys.exit()
                path = next(a for a in args if a.startswith("repos/"))
                answers = json.load(open({str(data)!r}))
                key = next((k for k in answers if path.startswith("repos/o/r/" + k)), None)
                if key is None:
                    sys.exit(1)
                seen = sum(any(a.startswith("repos/o/r/" + key) for a in json.loads(c)) for c in calls)
                answer = answers[key][min(seen, len(answers[key]) - 1)]
                if "--jq" in args:
                    sys.exit(subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=json.dumps(answer), text=True).returncode)
                """)
            for name, body in {"gh": fake, "sleep": "#!/bin/sh\n", **(tools or {})}.items():
                (Path(tmp) / name).write_text(body)
                (Path(tmp) / name).chmod(0o755)
            run = subprocess.run(
                ["bash", "-c", textwrap.dedent(lines)], capture_output=True, text=True,
                env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "GH_REPO": "o/r", "GITHUB_OUTPUT": str(out), **env},
            )
            return run.returncode, [json.loads(c) for c in log.read_text().splitlines()], out.read_text()

    def test_full_suite_marks_only_a_success_as_passed(self) -> None:
        action = ROOT / ".github" / "actions" / "full-suite" / "action.yml"
        env = {"GITHUB_SERVER_URL": "https://x", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "1", "GITHUB_SHA": "abc"}
        for result, state in (("success", "success"), ("failure", "failure"), ("cancelled", "failure"), ("", "failure")):
            with self.subTest(result=result):
                code, calls, _ = self.run_script(action, {**env, "RESULT": result}, {"statuses/abc": {}})
                self.assertEqual((code, len(calls)), (0, 1), calls)
                self.assertIn(f"state={state}", calls[0])
        # In the queue a failed post must not eject a PR that passed.
        code, calls, _ = self.run_script(action, {**env, "RESULT": "success"}, {})
        self.assertEqual((code, len(calls)), (0, 3), calls)

    def run_nightly_start(self, now: str, *looks: list[tuple[str, str | None]], title: str = "Nightly full suite", created: str = "08:30:00", hour: str = "8"):
        """`looks` is what each look for tonight's run finds, as (status, conclusion)."""
        runs = [{"workflow_runs": [
            {"display_title": title, "status": s, "conclusion": c, "html_url": "https://run", "created_at": f"2026-12-23T{created}Z"} for s, c in look]} for look in looks]
        # Fixes the clock, and answers `-d @N` as GNU date does.
        clock = (
            f"#!{sys.executable}\nimport sys, datetime as d\nn = d.datetime.fromisoformat('{now}+00:00')\na = sys.argv\n"
            "t = d.datetime.fromtimestamp(int(a[a.index('-d') + 1][1:]), d.timezone.utc) if '-d' in a else n\n"
            "print(int(t.timestamp()) if a[-1] == '+%s' else t.strftime(a[-1][1:]))\n")
        code, calls, out = self.run_script(
            WORKFLOWS / "nightly-start.yml", {"START_HOUR": hour}, {"actions/workflows/ci.yml/runs": tuple(runs)}, {"date": clock})
        started = [c for c in calls if c[0] == "workflow"]
        return code, calls, started, "missing=true" in out

    def test_the_nightly_run_starts_once_a_night(self) -> None:
        running = ("in_progress", None)
        for now, since in (("2026-12-23T08:00:01", "23"), ("2026-12-24T07:59:59", "23"), ("2026-12-24T18:00:00", "24")):
            with self.subTest(now=now):
                code, calls, started, _ = self.run_nightly_start(now, [running])
                self.assertEqual((code, started), (0, []))
                self.assertIn(f"created=>=2026-12-{since}T08:00:00Z", calls[0])
                self.assertIn("actor=github-actions[bot]", calls[0])
        dispatch = [["workflow", "run", "ci.yml", "--ref", "main", "-f", "nightly=true"]]
        self.assertEqual(self.run_nightly_start("2026-12-23T09:00:00", [], [], [running])[::2], (0, dispatch))
        # Dispatched but never listed: red.
        self.assertEqual(self.run_nightly_start("2026-12-23T09:00:00", [])[0], 1)

    def test_each_repo_has_its_own_start_hour(self) -> None:
        passed = [("completed", "success")]
        # Also written with a zero, which bash alone reads as octal.
        for hour in ("0", "08", "8", "09", "9", "10", "11", "12", "23"):
            h = int(hour)
            for now, day in ((f"2026-12-23T{h:02}:00:00", 23), (f"2026-12-23T{h:02}:59:59", 23),
                             # After midnight UTC it is still the night of the day before.
                             ("2026-12-24T00:00:00", 23 if h else 24), (f"2026-12-24T{h:02}:00:00", 24)):
                with self.subTest(hour=hour, now=now):
                    code, calls, started, missing = self.run_nightly_start(now, passed, hour=hour)
                    # The night's run passed, so a later merge starts no second one.
                    self.assertEqual((code, started, missing), (0, [], False))
                    self.assertIn(f"created=>=2026-12-{day}T{h:02}:00:00Z", calls[0])
            just_before = dt.datetime(2026, 12, 24, h) - dt.timedelta(seconds=1)
            with self.subTest(hour=hour, now="a second before the next night"):
                calls = self.run_nightly_start(just_before.isoformat(), passed, hour=hour)[1]
                self.assertIn(f"created=>=2026-12-23T{h:02}:00:00Z", calls[0])

    def test_a_later_start_hour_moves_the_report_of_a_missing_night(self) -> None:
        queued = [("queued", None)]
        for now, missing in (("2026-12-23T17:59:59", False), ("2026-12-23T18:00:00", True), ("2026-12-24T00:30:00", True)):
            with self.subTest(now=now):
                _, _, started, reported = self.run_nightly_start(now, [], queued, hour="12")
                self.assertEqual((len(started), reported), (1, missing))

    def test_without_a_valid_start_hour_the_night_is_red_and_reported(self) -> None:
        for hour in ("", " ", "24", "-1", "8.5", "008", "eight", "8 9", "8\n9"):
            with self.subTest(hour=hour):
                self.assertEqual(self.run_nightly_start("2026-12-23T09:00:00", [], hour=hour), (1, [], [], True))
        text = (WORKFLOWS / "nightly-start.yml").read_text()
        self.assertIn("START_HOUR: ${{ inputs.start-hour }}", text)
        self.assertRegex(text, r"start-hour:\n(?:\s+#.*\n)*\s+description: .*\n\s+type: string\n\s+default: ''\n")

    def test_only_a_run_that_can_report_counts_as_tonights(self) -> None:
        for status, conclusion, again in (
            ("queued", None, False), ("in_progress", None, False), ("completed", "success", False), ("completed", "failure", False),
            ("completed", "cancelled", True), ("completed", "skipped", True), ("completed", "timed_out", True),
            ("completed", "startup_failure", True),
        ):
            with self.subTest(status=status, conclusion=conclusion):
                started = self.run_nightly_start("2026-12-23T09:00:00", [(status, conclusion)], [("queued", None)])[2]
                self.assertEqual(bool(started), again)
        # Another bot's dispatch of ci.yml on main is not the nightly run.
        self.assertTrue(self.run_nightly_start("2026-12-23T09:00:00", [("in_progress", None)], title="CI")[2])

    def test_a_night_is_missing_without_a_run_or_with_one_that_never_ends(self) -> None:
        running, queued = [("in_progress", None)], [("queued", None)]
        for name, now, look, created, missing in (
            ("no run yet, before 14:00", "23T13:59:59", [], "", False),
            ("no run by 14:00", "23T14:00:00", [], "", True),
            ("only a cancelled run", "23T14:00:00", [("completed", "cancelled")], "08:30:00", True),
            ("only a timed-out run, next morning", "24T07:00:00", [("completed", "timed_out")], "08:30:00", True),
            ("passed", "23T20:00:00", [("completed", "success")], "08:30:00", False),
            ("failed", "23T20:00:00", [("completed", "failure")], "08:30:00", False),
            ("started late and healthy", "23T14:10:00", running, "13:50:00", False),
            ("running just under six hours", "23T19:49:59", running, "13:50:00", False),
            ("running for six hours", "23T19:50:00", running, "13:50:00", True),
            ("queued for six hours", "23T19:50:00", queued, "13:50:00", True),
        ):
            with self.subTest(name):
                self.assertEqual(self.run_nightly_start(f"2026-12-{now}", look, queued, created=created)[3], missing)

    TESTED, FAILED, NEWER = "a" * 40, "b" * 40, "c" * 40

    def run_nightly_issue(self, result: str, body: str | None = None, comments: list[dict] | None = None, **env: str) -> list[list[str]]:
        """What the script does to the issue. `body` is the open issue's, None when there is none."""
        bot = {"login": "github-actions[bot]"}
        title = "Nightly full suite failed on main"
        issues = [{"number": 5, "title": title, "user": {"login": "stranger"}}]
        if body is not None:
            issues.append({"number": 7, "title": title, "user": bot})
        code, calls, _ = self.run_script(WORKFLOWS / "nightly-issue.yml", {
            "RESULT": result, "FULL": "true", "EVENT": "workflow_dispatch", "REF": "refs/heads/main",
            "STARTED_BY": "github-actions[bot]", "NIGHTLY": "true", "SHA": self.TESTED, "URL": "https://run", "TITLE": title, **env,
        }, {
            "issues?": issues, "issues/7/comments": comments or [], "issues/7": {"body": body},
            f"compare/{self.TESTED}...{self.TESTED}": {"status": "identical"},
            f"compare/{self.FAILED}...{self.TESTED}": {"status": "ahead"},
            f"compare/{self.NEWER}...{self.TESTED}": {"status": "behind"},
        })
        self.assertEqual(code, 0)
        return [c for c in calls if c[0] == "issue"]

    def test_a_nightly_run_that_did_not_pass_opens_one_issue(self) -> None:
        for result in ("failure", "cancelled", "skipped", "timed_out", ""):
            with self.subTest(result=result):
                for body, want in ((None, ["create"]), ("x", ["comment", "7"])):
                    (call,) = self.run_nightly_issue(result, body)
                    self.assertEqual(call[1:1 + len(want)], want)
                    self.assertIn(f"\nFailed commit: {self.TESTED}", call[-1])
        # A pass that skipped jobs is not a pass.
        self.assertEqual(self.run_nightly_issue("success", FULL="false")[0][1], "create")
        self.assertEqual(self.run_nightly_issue("success"), [])

    def test_a_pass_closes_the_issue_only_if_it_contains_every_failed_commit(self) -> None:
        bot = lambda sha: {"user": {"login": "github-actions[bot]"}, "body": f"x\r\n\r\nFailed commit: {sha}"}  # noqa: E731
        for name, body, comments, closes in (
            ("ancestor", f"x\n\nFailed commit: {self.FAILED}", [], True),
            ("same commit", f"x\n\nFailed commit: {self.TESTED}", [], True),
            ("newer failure", f"x\n\nFailed commit: {self.NEWER}", [], False),
            ("newer failure in a comment", f"x\n\nFailed commit: {self.FAILED}", [bot(self.NEWER)], False),
            ("a stranger's comment", "x", [{**bot(self.NEWER), "user": {"login": "stranger"}}], True),
            ("no full run last night", "No full run last night", [], True),
        ):
            with self.subTest(name):
                calls = self.run_nightly_issue("success", body, comments)
                self.assertEqual([c[1:3] for c in calls], [["close", "7"]] if closes else [])
                if closes:
                    self.assertIn(f"Tested commit: {self.TESTED}", calls[0][-1])

    def test_only_the_nightly_run_changes_the_issue(self) -> None:
        for env in ({"STARTED_BY": "person"}, {"NIGHTLY": "false"}, {"REF": "refs/heads/x"}, {"EVENT": "merge_group"}, {"EVENT": "schedule"}):
            for result in ("success", "failure"):
                with self.subTest(env=env, result=result):
                    self.assertEqual(self.run_nightly_issue(result, "x", **env), [])

    def test_a_missing_night_opens_the_issue_once(self) -> None:
        person = {"STARTED_BY": "person", "NIGHTLY": ""}
        for event in ("push", "schedule"):
            self.assertIn("No full run last night", self.run_nightly_issue("missing", EVENT=event, **person)[0][-1])
            self.assertEqual(self.run_nightly_issue("missing", "x", EVENT=event, **person), [])
        self.assertEqual(self.run_nightly_issue("missing", EVENT="push", REF="refs/heads/x", **person), [])
        self.assertEqual(self.run_nightly_issue("missing", EVENT="pull_request", **person), [])

    def test_a_nightly_run_is_always_full(self) -> None:
        self.assertIn("FULL: ${{ inputs.full || github.event.inputs.nightly == 'true' }}", (WORKFLOWS / "ci-changes.yml").read_text())

    def test_aggregator_condition_is_not_cancelled(self) -> None:
        text = (WORKFLOWS / "ci-complete.yml").read_text()
        self.assertIn("if: ${{ !cancelled() }}", text)
        # The caller example in the header carries the same condition, so a
        # repo that copies it does not skip the aggregator on a failed need.
        self.assertGreaterEqual(text.count("if: ${{ !cancelled() }}"), 2)

    def test_e2e_shards_chromium_and_webkit(self) -> None:
        text = (WORKFLOWS / "ci-e2e.yml").read_text()
        self.assertIn('["chromium", "webkit"]', text)
        self.assertIn("matrix.browser", text)
        self.assertIn("matrix.shard", text)

    def test_e2e_shards_run_unless_the_caller_asks_for_smoke_only(self) -> None:
        text = (WORKFLOWS / "ci-e2e.yml").read_text()
        declared = text[text.index("      run-shards:\n"):text.index("      run-smoke:\n")]
        self.assertIn("default: true", declared)
        shards = text[text.index("\n  e2e:\n"):text.index("\n  smoke:\n")]
        smoke = text[text.index("\n  smoke:\n"):]
        self.assertIn("inputs.enabled && inputs.run-shards && !cancelled()", shards)
        self.assertNotIn("run-shards", smoke)

    def test_backend_covers_darwin_and_windows(self) -> None:
        text = (WORKFLOWS / "ci-backend.yml").read_text()
        self.assertIn("runs-on: macos-latest", text)
        self.assertIn("runs-on: windows-latest", text)
        # G-68: both cross trees lint on Linux without cgo.
        self.assertIn("goos: [darwin, windows]", text)
        self.assertIn("GOOS: ${{ matrix.goos }}", text)
        self.assertIn('CGO_ENABLED: "0"', text)

    def test_a_pull_request_can_start_the_windows_job_alone(self) -> None:
        text = (WORKFLOWS / "ci-backend.yml").read_text()
        darwin, windows = text.split("  backend-darwin:\n")[1].split("  backend-windows:\n")
        self.assertNotIn("inputs.windows-on-pull-request", darwin)
        self.assertIn("inputs.windows-on-pull-request ||", windows)

    def test_changes_reads_the_pinned_script(self) -> None:
        text = (WORKFLOWS / "ci-changes.yml").read_text()
        self.assertIn("job_workflow_sha", text)
        self.assertIn(".ci-changes/scripts/ci-changes.py", text)
        self.assertIn("id-token: write", text)

    def test_aggregator_passes_success_and_skipped_only(self) -> None:
        code, out = run_complete({
            "backend": {"result": "success"},
            "e2e": {"result": "skipped"},
        })
        self.assertEqual(code, 0, out)

    def test_aggregator_fails_on_failure(self) -> None:
        code, out = run_complete({"backend": {"result": "failure"}})
        self.assertNotEqual(code, 0, out)
        self.assertIn("failed or were cancelled", out)

    def test_aggregator_fails_on_a_cancelled_result(self) -> None:
        """If the job runs and a need was cancelled, that is still a red gate."""
        code, out = run_complete({"backend": {"result": "cancelled"}})
        self.assertNotEqual(code, 0, out)
        self.assertIn("cancelled", out)

    def test_aggregator_rejects_an_empty_payload(self) -> None:
        code, out = run_complete({})
        self.assertNotEqual(code, 0, out)

    def test_every_sarif_upload_skips_merge_group_without_swallowing_errors(self) -> None:
        """The queue branch is deleted before upload-sarif runs.

        A missing ref fails the step, which fails CI Complete and drops the
        PR. The scan and the finding gate still run. continue-on-error would
        also hide a broken upload on pull_request, so the step is skipped
        instead, and only on a merge-queue event or ref.
        """
        roots = [WORKFLOWS, ROOT / ".github" / "actions"]
        found: list[str] = []
        for root in roots:
            for path in sorted(root.rglob("*.yml")):
                lines = path.read_text().splitlines()
                for index, line in enumerate(lines):
                    code = line.split("#", 1)[0]
                    if "github/codeql-action/upload-sarif@" not in code:
                        continue
                    rel = path.relative_to(ROOT).as_posix()
                    found.append(f"{rel}:{index + 1}")
                    # Comments may name the defect; only the step's code counts.
                    window = "\n".join(
                        line.split("#", 1)[0]
                        for line in lines[max(0, index - 20): index + 1]
                    )
                    self.assertIn(
                        "github.event_name != 'merge_group'",
                        window,
                        f"{rel}:{index + 1} still uploads on merge_group",
                    )
                    self.assertIn(
                        "refs/heads/gh-readonly-queue/",
                        window,
                        f"{rel}:{index + 1} still uploads a deleted queue ref",
                    )
                    self.assertIn("success()", window, f"{rel}:{index + 1}")
                    self.assertNotIn(
                        "continue-on-error",
                        window,
                        f"{rel}:{index + 1} swallows upload failures",
                    )


class UiVisualCost(unittest.TestCase):
    """The visual gate is one job, on a pull request only when the caller lets it (UI-C-GATE-2)."""

    def test_the_caller_decides_when_it_runs(self) -> None:
        jobs = (WORKFLOWS / "ui-visual.yml").read_text().split("\njobs:\n")[1]
        self.assertEqual(re.findall(r"^  (\S+):$", jobs, re.M), ["ui-visual"])
        self.assertNotRegex(jobs, r"(?m)^    if:")

    def test_baselines_are_written_only_on_dispatch(self) -> None:
        text = (WORKFLOWS / "ui-visual.yml").read_text()
        update = "inputs.update-snapshots && github.event_name == 'workflow_dispatch'"
        self.assertEqual(text.count(f"if: ${{{{ {update} }}}}"), 2)
        self.assertIn(f"if: ${{{{ !({update}) }}}}", text)

    def test_a_redraw_replaces_every_baseline(self) -> None:
        text = (WORKFLOWS / "ui-visual.yml").read_text()
        self.assertIn("default: npm run test:ui-visual -- --update-snapshots=all\n", text)


class PhoneWidthArtifact(unittest.TestCase):
    """A caller that already built the UI must not build it again (G-31)."""

    def test_artifact_replaces_the_build(self) -> None:
        text = (WORKFLOWS / "phone-width.yml").read_text()
        self.assertTrue({"ui-artifact", "ui-artifact-path"} <= workflow_inputs(text))
        download = text.index("- name: Download the built UI")
        build = text.index("- name: Build the UI")
        self.assertLess(download, build)
        self.assertIn("if: ${{ inputs.ui-artifact != '' }}", text[download:build])
        self.assertIn("if: ${{ inputs.ui-artifact == '' }}",
                      text[build:text.index("- name:", build + 1)])


class CompositeActionPaths(unittest.TestCase):
    """Release jobs run in a `container:`, where `${{ github.action_path }}`
    still expands to the runner's host path and the action's own files are
    not found (repo-checks release-go, trellis release run 50525846210). The $GITHUB_ACTION_PATH
    environment variable is the path inside the container."""

    def test_no_composite_uses_the_action_path_expression(self) -> None:
        for action in sorted((ROOT / ".github" / "actions").glob("*/action.yml")):
            with self.subTest(action=action.parent.name):
                self.assertNotRegex(action.read_text(encoding="utf-8"),
                                    r"\$\{\{\s*github\.action_path\s*\}\}")


class WindowsMsiParts(unittest.TestCase):
    """The installer check's parts have to add up to the whole check."""

    def test_the_parts_cover_every_scenario(self) -> None:
        script = (ROOT / ".github/actions/windows-msi-smoke/smoke.ps1").read_text(encoding="utf-8")
        known = re.search(r"PART -notin 'all', (.*)\) \{ throw", script)
        assert known
        parts = re.findall(r"'(\w+)'", known.group(1))
        # What runs lies in the blocks; besides them only $msi is set, and failures end it.
        body = script.partition("$before = Get-HostState\n")[2]
        block = re.compile(r"^if \(\$env:PART -in 'all', '(\w+)'\) \{\n.*?^\}\n", re.M | re.S)
        self.assertEqual(sorted(block.findall(body)), sorted(parts))
        rest = [line for line in block.sub("", body).splitlines() if line and not line.startswith("#")]
        self.assertEqual(rest[:1], ["$msi = $lastMsi"])
        self.assertEqual([line.partition(" {")[0] for line in rest[1:]], ["if ($script:failures)"])

        spec = importlib.util.spec_from_file_location("conformance", ROOT / "scripts/check-ci-conformance.py")
        assert spec and spec.loader
        conformance = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(conformance)
        self.assertEqual(sorted(conformance.MSI_PARTS), sorted(parts))

        matrix = re.search(r"^        part: \[(.*)\]$", (WORKFLOWS / "ci.yml").read_text(encoding="utf-8"), re.M)
        assert matrix
        self.assertLessEqual(set(parts), set(matrix.group(1).split(", ")))


class WindowsMsiOrder(unittest.TestCase):
    """What the installer's steps rely on that ran before them, or did not yet."""

    # Windows Installer's own numbers. WiX puts an action next to the one it names.
    STANDARD = {"InstallInitialize": 1500, "ProcessComponents": 1600, "StopServices": 1900, "DeleteServices": 2000,
                "RemoveFiles": 3500, "InstallFiles": 4000, "InstallServices": 5800, "MsiConfigureServices": 5850,
                "StartServices": 5900, "InstallFinalize": 6600}

    def setUp(self) -> None:
        text = (ROOT / ".github/actions/windows-msi/product.wxs").read_text(encoding="utf-8")
        self.defined = dict(re.findall(r"<\?define (\w+) = (.*?) \?>", text))
        sequence = re.search(r"<InstallExecuteSequence>.*</InstallExecuteSequence>", text, re.S)
        assert sequence
        self.conditions: dict[str, str] = {}
        places: dict[str, tuple[str, float]] = {}
        self.suppressed: list[str] = []
        for element in ElementTree.fromstring(re.sub(r"<\?.*?\?>", "", sequence.group())):
            name = element.get("Action", element.tag)
            if element.get("Suppress") == "yes":
                self.suppressed.append(name)
                continue
            self.conditions[name] = element.get("Condition", "")
            places[name] = (element.get("After") or element.get("Before", ""), 1 if element.get("After") else -1)
        self.at: dict[str, float] = {name: float(number) for name, number in self.STANDARD.items()}
        while rest := {name: place for name, place in places.items() if name not in self.at}:
            ready = {name: place for name, place in rest.items() if place[0] in self.at}
            self.assertTrue(ready, f"nothing to put these beside: {sorted(rest)}")
            for name, (beside, side) in ready.items():
                self.at[name] = self.at[beside] + side * 0.01

    def assert_order(self, *names: str) -> None:
        for before, after in zip(names, names[1:]):
            self.assertLess(self.at[before], self.at[after], f"{before} has to run before {after}")

    def test_an_uninstall_asks_before_it_changes_anything(self) -> None:
        self.assert_order("PlaceToRemove", "FindProgramToRemove", "ResumeTasksOnUndo", "CheckUpdate", "StopServices",
                          "StopPrograms", "UntrustUndoneOnUndo", "Untrust", "WaitForFiles", "DeleteServices", "RemoveTasks", "RemoveFiles")

    def test_an_uninstall_releases_its_files_before_anything_slow(self) -> None:
        # Cut off before that, it would leave files that no later uninstall removes.
        early = [name for name, at in self.at.items() if at < self.at["ProcessComponents"] and name in self.conditions]
        self.assertIn("InstallExecute", early)
        for name in early:
            if not name.endswith(("OnUndo", "AtEnd")):
                self.assertIn(self.conditions[name].split(" AND ")[0], ("$(var.Installing)", "NOT Installed"), name)

    def test_an_install_stops_beside_an_older_version_before_it_changes_anything(self) -> None:
        # InstallInitialize undoes an upgrade that was cut off, which can bring that version back.
        self.assert_order("InstallInitialize", "ReadInstalledVersions", "CheckUndone", "DropOnUndo", "Place")

    def test_windows_installer_does_not_take_a_link_for_an_empty_folder(self) -> None:
        self.assertEqual(self.suppressed, ["RemoveFolders"])

    def test_what_cannot_be_undone_comes_last(self) -> None:
        self.assert_order("DeleteServices", "RemoveTasks", "RemoveFiles", "StartServices", "PurgeUpdater", "PurgeData",
                          "InstallFinalize", "Report")

    def test_the_settings_are_noted_before_the_older_version_goes(self) -> None:
        # In a rollback the steps run from the end, so the folder that they need goes last.
        self.assert_order("DropOnUndo", "Place", "FindProgram", "UndoServiceOnUndo", "UndoResumedOnUndo", "KeepService", "InstallExecute", "StopServices")
        self.assert_order("MsiConfigureServices", "UnwriteServiceOnUndo", "WriteService", "StartServices", "StartService", "TrustCert",
                          "SettleService", "InstallFinalize")
        self.assert_order("ForgetServiceAtEnd", "FinishInstallAtEnd")
        self.assert_order("DiscardSettingsAtEnd", "FinishAtEnd")
        self.assert_order("FinishInstallAtEnd", "WelcomeAtEnd")
        text = (ROOT / ".github/actions/windows-msi/product.wxs").read_text(encoding="utf-8")
        self.assertIn('<MajorUpgrade Schedule="afterInstallExecute"', text)

    def test_the_folders_are_checked_while_the_service_runs(self) -> None:
        self.assert_order("Place", "CheckFolders", "ForgetServiceAtEnd", "KeepService", "InstallExecute", "StopServices")
        # Never in an uninstall, and never on the way back of a failed install.
        # The updater has looked before it stopped the service.
        self.assertEqual(self.conditions["CheckFolders"], '$(var.Installing) AND UPDATER <> "1"')
        text = (ROOT / ".github/actions/windows-msi/product.wxs").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'<CustomAction [^>]*ExeCommand="CheckFolders" Execute="(\w+)"', text), ["deferred"])
        self.assertNotIn("CheckFoldersOnUndo", text)

    def test_a_resumed_install_leaves_what_the_one_before_it_needs_to_be_undone(self) -> None:
        for name in ("DropOnUndo", "UndoServiceOnUndo"):
            self.assertTrue(self.conditions[name].startswith("NOT RESUME"), name)
        self.assertTrue(self.conditions["UndoResumedOnUndo"].startswith("RESUME AND"))

    def test_an_upgrade_does_not_take_the_older_version_for_an_uninstall(self) -> None:
        self.assertIn("AND NOT UPGRADINGPRODUCTCODE", self.defined["Uninstalling"])
        for name in ("CheckUpdate", "Untrust", "RemoveTasks", "DiscardSettingsAtEnd", "PurgeUpdater", "PurgeData", "Report"):
            self.assertIn("$(var.Uninstalling)", self.conditions[name], name)
        for name in ("PurgeUpdater", "PurgeData"):
            self.assertIn('PURGE = "1"', self.conditions[name], name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
