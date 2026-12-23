#!/usr/bin/env python3
"""The reusable product-CI workflows are the contract product repos pin.

These checks are what a review of the YAML would otherwise have to re-do by
hand: the aggregator does not use always(), a cancelled result still fails the
gate when the job does run, every action is pinned, and the input names the
headers advertise are the ones the files declare.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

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

    def run_full_suite(self, result: str, event: str, open_issue: str = "", api: str = "true", nightly: str = "false", ref: str = "refs/heads/main") -> list[str]:
        """The action's own script against a fake gh. Returns the gh calls it made."""
        text = (ROOT / ".github" / "actions" / "full-suite" / "action.yml").read_text()
        script = textwrap.dedent(text[text.index("      run: |\n") + len("      run: |\n"):])
        with tempfile.TemporaryDirectory() as tmp:
            gh, log = Path(tmp) / "gh", Path(tmp) / "log"
            gh.write_text(f'#!/bin/sh\necho "$*" >> {log}\n[ "$1" != api ] || {api}\n[ "$2" != list ] || echo "{open_issue}"\n')
            (Path(tmp) / "sleep").symlink_to("/usr/bin/true")
            gh.chmod(0o755)
            env = {
                **os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "RESULT": result, "TITLE": "T", "NIGHTLY": nightly,
                "GITHUB_EVENT_NAME": event, "GITHUB_REF": ref, "GITHUB_SERVER_URL": "https://x", "GITHUB_REPOSITORY": "o/r",
                "GITHUB_RUN_ID": "1", "GITHUB_SHA": "abc",
            }
            subprocess.run(["bash", "-c", script], env=env, check=True, capture_output=True)
            return log.read_text().splitlines()

    def test_full_suite_marks_only_a_success_as_passed(self) -> None:
        for result, state in (("success", "success"), ("failure", "failure"), ("cancelled", "failure"), ("", "failure")):
            with self.subTest(result=result):
                calls = self.run_full_suite(result, "merge_group")
                self.assertEqual(len(calls), 1, calls)
                self.assertIn(f"statuses/abc -f state={state} -f context=Full Suite", calls[0])

    def test_a_nightly_failure_opens_one_issue_and_a_pass_closes_it(self) -> None:
        for result, issue, want in (
            ("failure", "", "issue create"), ("failure", "7", "issue comment 7"), ("success", "7", "issue close 7"),
        ):
            with self.subTest(result=result, issue=issue):
                self.assertIn(want, self.run_full_suite(result, "schedule", issue)[-1])
        self.assertIn("issue list --state open --author app/github-actions", self.run_full_suite("success", "schedule")[-1])

    def test_only_a_nightly_dispatch_opens_the_issue(self) -> None:
        self.assertIn("issue create", self.run_full_suite("failure", "workflow_dispatch", nightly="true")[-1])
        self.assertEqual(len(self.run_full_suite("failure", "workflow_dispatch")), 1)
        for result in ("success", "failure"):
            self.assertEqual(len(self.run_full_suite(result, "workflow_dispatch", "7", nightly="true", ref="refs/heads/x")), 1)

    def run_nightly_start(self, now: str, listed: list[str]) -> tuple[int, list[str]]:
        """The workflow's own script. `listed` is what each look for tonight's run finds, the last one repeating."""
        text = (WORKFLOWS / "nightly-start.yml").read_text()
        script = textwrap.dedent(text[text.index("        run: |\n") + len("        run: |\n"):])
        with tempfile.TemporaryDirectory() as tmp:
            bin_, log = Path(tmp), Path(tmp) / "log"
            looks = "".join(f'[ "$n" != {i} ] || {{ echo "{url}"; exit; }}\n' for i, url in enumerate(listed, 1))
            (bin_ / "gh").write_text(
                f'#!/bin/sh\necho "$*" >> {log}\n[ "$1" = api ] || exit 0\nn=$(grep -c "^api" {log})\n{looks}echo "{listed[-1]}"\n')
            # Fixes the clock, and answers `-d @N` as GNU date does.
            (bin_ / "date").write_text(
                "#!/usr/bin/env python3\nimport sys, datetime as d\n"
                f"n = d.datetime.fromisoformat('{now}+00:00')\n"
                "a = sys.argv\nt = d.datetime.fromtimestamp(int(a[a.index('-d') + 1][1:]), d.timezone.utc) if '-d' in a else n\n"
                "print(int(t.timestamp()) if a[-1] == '+%s' else t.strftime(a[-1][1:]))\n")
            for name in ("gh", "date"):
                (bin_ / name).chmod(0o755)
            (bin_ / "sleep").symlink_to("/usr/bin/true")
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "GH_REPO": "o/r"}
            code = subprocess.run(["bash", "-c", script], env=env, capture_output=True).returncode
            return code, log.read_text().splitlines()

    def test_the_nightly_run_starts_once_a_night(self) -> None:
        for now, since in (("2026-12-23T08:00:01", "2026-12-23"), ("2026-12-24T07:59:59", "2026-12-23"), ("2026-12-24T18:00:00", "2026-12-24")):
            with self.subTest(now=now):
                code, calls = self.run_nightly_start(now, ["https://run"])
                self.assertEqual((code, len(calls)), (0, 1), calls)
                self.assertIn(f"created=>={since}T08:00:00Z", calls[0])
                self.assertIn("actor=github-actions[bot]", calls[0])
        code, calls = self.run_nightly_start("2026-12-23T09:00:00", ["", "", "https://run"])
        self.assertEqual(code, 0)
        self.assertEqual([c for c in calls if c.startswith("workflow")], ["workflow run ci.yml --ref main -f full=true -f nightly=true"])
        # Dispatched but never listed: red, or every merge would start another.
        self.assertEqual(self.run_nightly_start("2026-12-23T09:00:00", [""])[0], 1)

    def test_a_failed_status_post_neither_fails_the_queue_nor_hides_the_issue(self) -> None:
        self.assertEqual(len(self.run_full_suite("success", "merge_group", api="exit 1")), 3)
        self.assertIn("issue create", self.run_full_suite("failure", "schedule", api="exit 1")[-1])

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
    """The visual gate costs a queued PR one job and a pull request nothing (UI-C-GATE-2)."""

    def test_runs_everywhere_but_on_a_pull_request(self) -> None:
        text = (WORKFLOWS / "ui-visual.yml").read_text()
        self.assertIn(
            "if: ${{ github.event_name != 'pull_request' }}",
            text,
        )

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
