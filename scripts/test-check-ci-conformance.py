#!/usr/bin/env python3
"""Self-tests for the CI conformance gate's build-contract checks.

Every rule here exists because the fleet found the gap by hand first, and
each is the kind that looks green: a workflow that pins Node twice, a
govulncheck that reports instead of blocking, a binary whose /__version says
"unknown", a concurrency group that silently drops main runs.

A gate that cannot fail is the defect these rules are about, so each case
asserts the check FIRES on a violating fixture and stays quiet on the
compliant one -- not merely that the script runs.

The checker derives paths from the working directory, so each case builds a
throwaway repo tree and runs there.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).with_name("check-ci-conformance.py")
SPEC = importlib.util.spec_from_file_location("conformance", CHECKER)
CONFORMANCE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CONFORMANCE)

# A ci.yml that satisfies every rule below. Cases mutate one thing at a time,
# so a failure names exactly which rule moved.
GOOD_CI = """\
name: CI

on:
  push:
    branches: [main]
  pull_request:
  merge_group:

concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}${{ github.ref == 'refs/heads/main' && format('-{0}', github.sha) || '' }}
  cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}

jobs:
  backend:
    runs-on: ubuntu-latest
    steps:
      - uses: MustardSeedNetworks/.github/.github/actions/setup-go@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa # v1.15.0
      - uses: MustardSeedNetworks/.github/.github/actions/setup-node@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa # v1.15.0
      - name: Compile check
        run: go build ./...
      - name: Cross-compile check
        run: go build -trimpath -o /dev/null ./cmd/x/
      - name: Build
        run: |
          go build -trimpath \\
            -ldflags="-X example.com/x/internal/version.Version=${VERSION}" \\
            -o x ./cmd/x
      - name: Run govulncheck
        run: govulncheck ./...

  ci-complete:
    needs:
      - backend
    if: always()
    steps:
      - run: echo done
"""


class ConformanceChecks(unittest.TestCase):
    def run_checker(self, ci: str, status_definitions: str = "",
                    locales_alias: str | None = None,
                    locales_dir: str = "internal/i18n/locales",
                    extra_workflows: dict[str, str] | None = None) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text(ci)
            for name, body in (extra_workflows or {}).items():
                (root / ".github/workflows" / name).write_text(body)
            # The unrelated checks (CODEOWNERS, governance scripts, advisory
            # list) are not under test here; give them what they need so the
            # only findings are the ones each case is about.
            (root / ".github/CODEOWNERS").write_text("* @owner\n")
            (root / ".github/ci-advisory-jobs.txt").write_text("# none\n")
            (root / "scripts").mkdir()
            (root / "scripts/check-banned-vocabulary.py").write_text("")
            (root / "scripts/check-file-size.sh").write_text("")
            (root / "scripts/check-output-escaping.sh").write_text("")
            if status_definitions:
                (root / "ui/src").mkdir(parents=True)
                (root / "ui/src/state.ts").write_text(status_definitions)
            if locales_alias is not None:
                (root / "ui").mkdir(parents=True, exist_ok=True)
                (root / "ui/vite.config.ts").write_text(
                    "export default {\n"
                    "  resolve: { alias: [\n"
                    f"    {{ find: '@locales', replacement: '{locales_alias}' }},\n"
                    "  ] },\n"
                    "};\n")
                (root / locales_dir / "en").mkdir(parents=True, exist_ok=True)
            p = subprocess.run([sys.executable, str(CHECKER)], cwd=root,
                               capture_output=True, text=True)
            return p.returncode, p.stdout + p.stderr

    def assertFires(self, ci: str, needle: str) -> None:
        code, out = self.run_checker(ci)
        self.assertNotEqual(code, 0, f"expected a finding for {needle!r}:\n{out}")
        self.assertIn(needle, out)

    def assertQuiet(self, ci: str, needle: str) -> None:
        _, out = self.run_checker(ci)
        self.assertNotIn(needle, out)

    def test_good_fixture_is_clean_on_these_rules(self) -> None:
        """The compliant fixture must trip none of the four rules.

        Without this, every case below could pass because the checker reports
        everything always.
        """
        _, out = self.run_checker(GOOD_CI)
        for needle in ("stock actions/setup-", "hardcodes node-version",
                       "continue-on-error", "without -ldflags",
                       "not keyed by github.sha", "tool-pins.txt", "local setup-", "local copy"):
            self.assertNotIn(needle, out, f"good fixture tripped {needle!r}:\n{out}")

    def test_stock_setup_action_is_rejected(self) -> None:
        ci = GOOD_CI.replace("- uses: MustardSeedNetworks/.github/.github/actions/setup-go@",
                             "- uses: actions/setup-go@")
        self.assertFires(ci, "stock actions/setup-go")

    def test_hardcoded_node_version_is_rejected(self) -> None:
        node = "      - uses: MustardSeedNetworks/.github/.github/actions/setup-node@"
        ci = GOOD_CI.replace(node, "      - with:\n          node-version: 26.8.1\n        uses: "
                             + node.split("uses: ", 1)[1])
        self.assertFires(ci, "hardcodes node-version")

    def test_local_setup_action_is_rejected_in_any_workflow(self) -> None:
        code, out = self.run_checker(GOOD_CI, extra_workflows={
            "release.yml": "jobs:\n  r:\n    steps:\n      - uses: ./.github/actions/setup-go\n",
        })
        self.assertNotEqual(code, 0)
        self.assertIn("release.yml:4: uses the local setup-go", out)

    def test_stock_setup_outside_ci_is_allowed(self) -> None:
        _, out = self.run_checker(GOOD_CI, extra_workflows={
            "release.yml": "jobs:\n  r:\n    steps:\n"
                           "      - uses: actions/setup-go@" + "c" * 40 + " # v7.1.0\n",
        })
        self.assertNotIn("release.yml:4", out)

    def test_local_setup_copy_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text(GOOD_CI)
            (root / ".github/actions/setup-node").mkdir(parents=True)
            (root / ".github/actions/setup-node/action.yml").write_text("runs:\n  using: composite\n")
            p = subprocess.run([sys.executable, str(CHECKER)], cwd=root,
                               capture_output=True, text=True)
            self.assertIn(".github/actions/setup-node: local copy; delete it", p.stdout)

    def test_action_off_the_fleet_major_is_rejected(self) -> None:
        code, out = self.run_checker(GOOD_CI, extra_workflows={
            "labels.yml": "jobs:\n  l:\n    steps:\n      - uses: crazy-max/ghaction-github-labeler@"
                          + "c" * 40 + " # v6.0.0\n",
        })
        self.assertNotEqual(code, 0)
        self.assertIn("labels.yml:4: crazy-max/ghaction-github-labeler is pinned at v6; "
                      "the fleet pins v7", out)

    def test_action_on_the_fleet_major_and_unlisted_actions_pass(self) -> None:
        _, out = self.run_checker(GOOD_CI, extra_workflows={
            "labels.yml": "jobs:\n  l:\n    steps:\n"
                          "      - uses: crazy-max/ghaction-github-labeler@" + "c" * 40 + " # v7.1.0\n"
                          "      - uses: github/codeql-action/init@" + "c" * 40 + " # v4.31.0\n"
                          "      - uses: example/unlisted@" + "c" * 40 + " # v1.0.0\n",
        })
        self.assertNotIn("tool-pins.txt", out)

    def test_advisory_govulncheck_is_rejected(self) -> None:
        ci = GOOD_CI.replace("      - name: Run govulncheck\n",
                             "      - name: Run govulncheck\n        continue-on-error: true\n")
        self.assertFires(ci, "govulncheck runs continue-on-error")

    def test_build_without_ldflags_is_rejected(self) -> None:
        ci = GOOD_CI.replace(
            '          go build -trimpath \\\n'
            '            -ldflags="-X example.com/x/internal/version.Version=${VERSION}" \\\n'
            '            -o x ./cmd/x\n',
            "          go build -trimpath -o x ./cmd/x\n")
        self.assertFires(ci, "without -ldflags")

    def test_compile_checks_are_not_builds(self) -> None:
        """`go build ./...` and `-o /dev/null` produce nothing to ship.

        The first version of this rule flagged both, plus every real build --
        because it read one line at a time and every build in the fleet puts
        -ldflags on the line after `go build -trimpath \\`. It reported four
        violations per repo, all false.
        """
        self.assertQuiet(GOOD_CI, "without -ldflags")

    def test_push_trigger_on_codeql_is_rejected(self) -> None:
        code, out = self.run_checker(GOOD_CI, extra_workflows={
            "codeql.yml": "name: CodeQL\non:\n  push:\n    branches: [main]\n"
                          "  schedule:\n    - cron: '0 6 * * 1'\njobs:\n  analyze:\n    runs-on: ubuntu-latest\n    steps: []\n",
        })
        self.assertNotEqual(code, 0, out)
        self.assertIn("codeql.yml: push trigger", out)

    def test_weekly_codeql_without_push_is_accepted(self) -> None:
        _, out = self.run_checker(GOOD_CI, extra_workflows={
            "codeql.yml": "name: CodeQL\non:\n  pull_request:\n    branches: [main]\n"
                          "  schedule:\n    - cron: '0 6 * * 1'\njobs:\n  analyze:\n    runs-on: ubuntu-latest\n    steps: []\n",
        })
        self.assertNotIn("codeql.yml: push trigger", out)

    def test_subdaily_release_please_cron_is_rejected(self) -> None:
        code, out = self.run_checker(GOOD_CI, extra_workflows={
            "release-please.yml": "name: Release Please\non:\n  schedule:\n    - cron: '07 */3 * * *'\n"
                                  "jobs:\n  release:\n    runs-on: ubuntu-latest\n    steps: []\n",
        })
        self.assertNotEqual(code, 0, out)
        self.assertIn("more often than daily", out)

    def test_daily_release_please_cron_is_accepted(self) -> None:
        _, out = self.run_checker(GOOD_CI, extra_workflows={
            "release-please.yml": "name: Release Please\non:\n  schedule:\n    - cron: '07 7 * * *'\n"
                                  "jobs:\n  release:\n    runs-on: ubuntu-latest\n    steps: []\n",
        })
        self.assertNotIn("more often than daily", out)

    def test_main_concurrency_must_key_on_sha(self) -> None:
        ci = GOOD_CI.replace(
            "  group: ${{ github.workflow }}-${{ github.ref }}${{ github.ref == 'refs/heads/main' && format('-{0}', github.sha) || '' }}",
            "  group: ${{ github.workflow }}-${{ github.ref }}")
        self.assertFires(ci, "not keyed by github.sha")

    def test_rollup_accepts_only_the_two_approved_vocabularies(self) -> None:
        for members in (
            "'ok' | 'warn' | 'crit' | 'unknown'",
            "'ok' | 'warn' | 'crit' | 'unknown' | 'idle'",
        ):
            with self.subTest(members=members):
                _, out = self.run_checker(
                    GOOD_CI,
                    f"export type RollupState = {members};\n"
                    "export type RecordState = RollupState;\n",
                )
                self.assertNotIn("fleet vocabulary", out)

    def test_rollup_rejects_missing_or_unapproved_states(self) -> None:
        for members in (
            "'ok' | 'warn' | 'crit' | 'idle'",
            "'ok' | 'warn' | 'crit' | 'unknown' | 'idle' | 'busy'",
            "'ok' | 'warn' | 'crit' | 'unknown' | 'loading'",
            "'ok' | 'warn' | 'crit' | 'unknown' | 'info'",
            "'ok' | 'warn' | 'crit' | 'unknown' | 'idle' | 'idle'",
            "string",
        ):
            with self.subTest(members=members):
                code, out = self.run_checker(
                    GOOD_CI, f"export type RollupState = {members};\n"
                )
                self.assertNotEqual(code, 0)
                self.assertIn("`RollupState` has drifted", out)

    def test_card_status_keeps_its_existing_vocabulary(self) -> None:
        definition = (
            "export type Status = 'success' | 'warning' | 'error' | 'unknown' | 'loading'"
        )
        _, out = self.run_checker(GOOD_CI, definition + ";\n")
        self.assertNotIn("fleet vocabulary", out)
        code, out = self.run_checker(GOOD_CI, definition + " | 'idle';\n")
        self.assertNotEqual(code, 0)
        self.assertIn("`Status` has drifted", out)

    def test_record_state_remains_an_alias(self) -> None:
        code, out = self.run_checker(
            GOOD_CI, "export type RecordState = RollupState | 'idle';\n"
        )
        self.assertNotEqual(code, 0)
        self.assertIn("`RecordState` has drifted", out)


    def run_checker_with_vite(self, vite: str) -> tuple[int, str]:
        """Run the checker over a minimal repo whose vite config is `vite`."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text(GOOD_CI)
            (root / ".github/CODEOWNERS").write_text("* @owner\n")
            (root / ".github/ci-advisory-jobs.txt").write_text("# none\n")
            (root / "scripts").mkdir()
            (root / "scripts/check-banned-vocabulary.py").write_text("")
            (root / "scripts/check-file-size.sh").write_text("")
            (root / "scripts/check-output-escaping.sh").write_text("")
            (root / "ui").mkdir(parents=True)
            (root / "internal/i18n/locales/en").mkdir(parents=True)
            (root / "ui/vite.config.ts").write_text(vite)
            p = subprocess.run([sys.executable, str(CHECKER)], cwd=root,
                               capture_output=True, text=True)
            return p.returncode, p.stdout + p.stderr

    def test_canonical_locales_alias_is_accepted(self) -> None:
        _, out = self.run_checker(
            GOOD_CI, locales_alias="../internal/i18n/locales")
        self.assertNotIn("@locales alias", out)

    def test_frontend_locales_alias_is_rejected(self) -> None:
        code, out = self.run_checker(GOOD_CI, locales_alias="./locales")
        self.assertNotEqual(code, 0, out)
        self.assertIn("@locales alias does not resolve to "
                      "internal/i18n/locales/", out)

    def test_repo_without_a_locales_alias_is_not_forced_to_have_one(self) -> None:
        """A repo with no i18n must not be failed into adopting it.

        The rule pins where translations live, not whether a product has any.
        """
        _, out = self.run_checker(GOOD_CI)
        self.assertNotIn("@locales alias", out)

    def test_a_commented_out_alias_is_not_a_violation(self) -> None:
        """A doc comment showing the old path must not fail the repo.

        The relocation leaves comments behind that quote `'@locales': './locales'`
        as the thing that changed; reading those as live config would fail a
        repo for describing its own history correctly.
        """
        _, out = self.run_checker_with_vite(
            "export default {\n"
            "  resolve: { alias: [\n"
            "    // was: { find: '@locales', replacement: './locales' }\n"
            "    { find: '@locales', "
            "replacement: '../internal/i18n/locales' },\n"
            "  ] },\n"
            "};\n")
        self.assertNotIn("@locales alias", out)

    def test_a_regex_find_with_the_target_on_the_next_line_is_read(self) -> None:
        """seed writes the alias as a regex `find:` over two lines.

        Matching only a quoted `'@locales'` key skipped that file outright, so
        seed passed for appearing to have no alias at all -- the rule was
        vacuous in one of the four repos it gates.
        """
        _, out = self.run_checker_with_vite(
            "export default {\n"
            "  resolve: { alias: [\n"
            "    {\n"
            "      find: /^@locales\\//,\n"
            "      replacement: fileURLToPath("
            "new URL('../internal/i18n/locales/', import.meta.url)),\n"
            "    },\n"
            "  ] },\n"
            "};\n")
        self.assertNotIn("@locales alias", out)

    def test_a_regex_find_pointing_at_the_frontend_is_rejected(self) -> None:
        code, out = self.run_checker_with_vite(
            "export default {\n"
            "  resolve: { alias: [\n"
            "    {\n"
            "      find: /^@locales\\//,\n"
            "      replacement: fileURLToPath("
            "new URL('./locales/', import.meta.url)),\n"
            "    },\n"
            "  ] },\n"
            "};\n")
        self.assertNotEqual(code, 0, out)
        self.assertIn("@locales alias does not resolve to "
                      "internal/i18n/locales/", out)


    def run_without_local_script(self, script: str, workflow: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text(GOOD_CI + workflow)
            (root / ".github/CODEOWNERS").write_text("* @owner\n")
            (root / ".github/ci-advisory-jobs.txt").write_text("# none\n")
            (root / "scripts").mkdir()
            for name in ("check-banned-vocabulary.py", "check-file-size.sh",
                         "check-output-escaping.sh"):
                if name != script:
                    (root / "scripts" / name).write_text("")
            p = subprocess.run([sys.executable, str(CHECKER)], cwd=root,
                               capture_output=True, text=True)
            return p.stdout + p.stderr

    SHARED_STEP = (
        "      - uses: MustardSeedNetworks/.github/.github/actions/repo-checks@"
        + "a" * 40 + " # v1.15.0\n"
        "        with:\n"
        "          checks: %s\n")

    def test_vocabulary_gate_may_run_from_the_shared_action(self) -> None:
        out = self.run_without_local_script(
            "check-banned-vocabulary.py",
            self.SHARED_STEP % "banned-vocabulary tsconfig-flags")
        self.assertNotIn("check-banned-vocabulary", out)

    def test_no_local_script_and_no_shared_run_is_rejected(self) -> None:
        out = self.run_without_local_script(
            "check-banned-vocabulary.py",
            self.SHARED_STEP % "component-variants")
        self.assertIn("missing required governance script "
                      "scripts/check-banned-vocabulary.py", out)

    def test_escaping_gate_may_run_from_the_shared_action(self) -> None:
        out = self.run_without_local_script(
            "check-output-escaping.sh",
            self.SHARED_STEP % "banned-vocabulary output-escaping")
        self.assertNotIn("check-output-escaping", out)

    def test_file_size_gate_may_run_from_a_folded_list(self) -> None:
        folded = (">-\n            banned-vocabulary\n            file-size npm-deps\n"
                  "      - uses: actions/checkout@" + "b" * 40 + "\n")
        out = self.run_without_local_script("check-file-size.sh", self.SHARED_STEP % folded)
        self.assertNotIn("check-file-size", out)

    def test_file_size_gate_is_required(self) -> None:
        out = self.run_without_local_script(
            "check-file-size.sh", self.SHARED_STEP % "banned-vocabulary")
        self.assertIn("missing required governance script "
                      "scripts/check-file-size.sh", out)

    def test_escaping_gate_is_required(self) -> None:
        out = self.run_without_local_script(
            "check-output-escaping.sh",
            self.SHARED_STEP % "banned-vocabulary")
        self.assertIn("missing required governance script "
                      "scripts/check-output-escaping.sh", out)

    SHA_A = "a" * 40
    SHA_B = "b" * 40

    def shared_ref(self, target: str, ref: str, comment: str) -> str:
        return ("name: Shared\non:\n  pull_request:\njobs:\n  call:\n"
                f"    uses: MustardSeedNetworks/.github/{target}@{ref}{comment}\n")

    def test_one_released_policy_commit_is_accepted(self) -> None:
        _, out = self.run_checker(GOOD_CI, extra_workflows={
            "a.yml": self.shared_ref(".github/workflows/codeql-alert-gate.yml", self.SHA_A, " # v1.15.0"),
            "b.yml": self.shared_ref(".github/workflows/ci-e2e.yml", self.SHA_A, "  # v1.15.0"),
        })
        self.assertNotIn("MustardSeedNetworks/.github", out)

    def test_two_policy_commits_are_rejected(self) -> None:
        code, out = self.run_checker(GOOD_CI, extra_workflows={
            "a.yml": self.shared_ref(".github/workflows/codeql-alert-gate.yml", self.SHA_A, " # v1.15.0"),
            "b.yml": self.shared_ref(".github/workflows/ci-e2e.yml", self.SHA_B, " # v1.16.0"),
        })
        self.assertNotEqual(code, 0)
        self.assertIn("pinned at 2 different commits", out)

    def test_untagged_policy_pin_is_rejected(self) -> None:
        code, out = self.run_checker(GOOD_CI, extra_workflows={
            "a.yml": self.shared_ref(".github/workflows/codeql-alert-gate.yml", self.SHA_A,
                                     " # .github#391, untagged"),
        })
        self.assertNotEqual(code, 0)
        self.assertIn("has no `# vX.Y.Z` comment", out)

    def test_policy_pin_by_tag_or_branch_is_rejected(self) -> None:
        for ref in ("v1.15.0", "main"):
            with self.subTest(ref=ref):
                code, out = self.run_checker(GOOD_CI, extra_workflows={
                    "a.yml": self.shared_ref(".github/workflows/codeql-alert-gate.yml", ref, ""),
                })
                self.assertNotEqual(code, 0)
                self.assertIn("is not a 40-hex commit SHA", out)

    def test_composite_action_pins_count_toward_one_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text(
                GOOD_CI + "      - uses: MustardSeedNetworks/.github/.github/actions/"
                f"repo-checks@{self.SHA_A} # v1.15.0\n")
            action = root / ".github/actions/setup/action.yml"
            action.parent.mkdir(parents=True)
            action.write_text(
                "runs:\n  using: composite\n  steps:\n"
                f"    - uses: MustardSeedNetworks/.github/.github/actions/apt-install@{self.SHA_B} # v1.14.0\n")
            p = subprocess.run([sys.executable, str(CHECKER)], cwd=root,
                               capture_output=True, text=True)
            self.assertIn("pinned at 2 different commits", p.stdout)
            self.assertIn(".github/actions/setup/action.yml:4", p.stdout)


    # The end of a real release.yml, shortened.
    RELEASE = """\
name: Release
on:
  push:
    tags: ['v*']
jobs:
  provenance:
    runs-on: ubuntu-latest
    steps:
      - run: gh release upload "$TAG" x
  # The gate.
  acceptance:
    if: ${{ !cancelled() && needs.provenance.result == 'success' }}
    needs: [provenance]
    uses: MustardSeedNetworks/.github/.github/workflows/release-gate.yml@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa # v1.15.0
    with:
      product: x
  publish-release:
    if: ${{ !cancelled() && needs.acceptance.result == 'success' }}
    needs: [acceptance]
    runs-on: ubuntu-latest
    steps:
      - uses: MustardSeedNetworks/.github/.github/actions/publish-tested-release@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa # v1.15.0
        with:
          assets: ${{ needs.acceptance.outputs.assets }}
"""
    PUBLISH_IF = "    if: ${{ !cancelled() && needs.acceptance.result == 'success' }}\n"

    def release_findings(self, release: str, **others: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/release.yml").write_text(release)
            for name, body in others.items():
                path = root / {"goreleaser": ".goreleaser.yml", "please": ".github/release-please-config.json",
                               "other": ".github/workflows/other.yml"}[name]
                path.write_text(body)
            return CONFORMANCE.release_gate(root)

    def test_release_through_the_gate_is_accepted(self) -> None:
        drafts = {"goreleaser": "release:\n  draft: true\n", "please": '{"draft": true}'}
        self.assertEqual(self.release_findings(self.RELEASE, **drafts), [])
        block = self.RELEASE.replace("needs: [acceptance]", "needs:\n      - provenance\n      - acceptance")
        self.assertEqual(self.release_findings(block), [])
        # Without a condition a job runs only when what it needs has passed.
        self.assertEqual(self.release_findings(self.RELEASE.replace(self.PUBLISH_IF, "")), [])
        comment = self.RELEASE + "          # gh release edit --draft=false would skip the comparison\n"
        self.assertEqual(self.release_findings(comment), [])

    def test_release_around_the_gate_is_rejected(self) -> None:
        r = self.RELEASE
        by_hand = "jobs:\n  a:\n    steps:\n      - run: gh release edit v1 --draft=false\n"
        cases = {
            "no gate": (r.replace("release-gate.yml", "other.yml"), {}, "0 jobs run the shared release gate"),
            "no shared publisher": (r.replace("publish-tested-release", "repo-checks"), {}, "0 publish with"),
            "publishes by itself": (r, {"other": by_hand}, "other.yml:4: publishes a release by itself"),
            "does not need the gate": (r.replace("needs: [acceptance]", "needs: [provenance]"), {}, "without needing 'acceptance'"),
            "after a failed gate": (r.replace(self.PUBLISH_IF, "    if: ${{ always() }}\n"), {}, "after a failed release gate"),
            "or": (r.replace("acceptance.result == 'success' }}", "acceptance.result == 'success' || inputs.x }}"), {},
                   "after a failed release gate"),
            "other files": (r.replace("needs.acceptance.outputs.assets", "needs.provenance.outputs.assets"), {},
                            "does not publish the files that 'acceptance' tested"),
            "goreleaser publishes": (r, {"goreleaser": "release:\n  draft: false\n"}, ".goreleaser.yml: a release has to start"),
            "release-please publishes": (r, {"please": "{}"}, "release-please-config.json: a release has to start"),
        }
        for name, (release, others, want) in cases.items():
            with self.subTest(name):
                found = self.release_findings(release, **others)
                self.assertEqual(len(found), 1, found)
                self.assertIn(want, found[0])

    def msi_findings(self, *jobs: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text("on: push\njobs:\n" + "".join(jobs))
            return CONFORMANCE.msi_parts(root)

    def test_every_part_of_the_installer_check_runs(self) -> None:
        def job(name: str, matrix: str, part: str = "          part: ${{ matrix.part }}\n") -> str:
            return (f"  {name}:\n    strategy:\n      matrix:\n{matrix}    steps:\n      - name: Check\n"
                    f"        uses: {CONFORMANCE.MSI_SMOKE}{'a' * 40} # v1.0.0\n        with:\n          msi: a.msi\n{part}")
        both = "        part: [install, unfinished]\n"
        nightly = ("        part: ${{ fromJSON(github.event_name == 'schedule' && '[\"install\",\"unfinished\",\"never\"]'"
                   " || '[\"install\",\"unfinished\"]') }}\n")
        block = "        part:\n          - install\n          - unfinished\n          - never\n"
        never = job("never", "", "          part: never\n")
        for name, jobs in {"undivided": [job("a", "", "")], "nightly": [job("a", nightly)], "block": [job("a", block)],
                           "own job": [job("a", both), never], "not used": ["  a:\n    steps:\n      - run: x\n"]}.items():
            with self.subTest(name):
                self.assertEqual(self.msi_findings(*jobs), [])
        for name, jobs, want in (("two of three", [job("a", both)], "'never'"),
                                 ("in a comment", [job("a", both + "        # part: never\n")], "'never'"),
                                 ("one", [never, job("a", "        part: [install]\n")], "'unfinished'")):
            with self.subTest(name):
                found = self.msi_findings(*jobs)
                self.assertEqual(len(found), 1, found)
                self.assertIn(want, found[0])

    def test_the_nightly_schedules_follow_the_start_hour(self) -> None:
        def findings(with_hour: str, *crons: str) -> list[str]:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / ".github/workflows/nightly-start.yml"
                path.parent.mkdir(parents=True)
                path.write_text(
                    "on:\n  push:\n    branches: [main]\n  schedule:\n" + "".join(f"    - cron: '{c}'\n" for c in crons)
                    + "permissions: {}\njobs:\n  start:\n    uses: MustardSeedNetworks/.github/.github/workflows/"
                    + f"nightly-start.yml@{'a' * 40} # v1.0.0\n{with_hour}")
                return CONFORMANCE.nightly_hour(Path(tmp))
        def named(hour: str) -> str:
            return f"    with:\n      start-hour: {hour}\n"
        for hour, crons in (("'8'", ("13 8 * * *", "13 14 * * *")), ("12", ("13 18 * * *", "13 12 * * *")),
                            ("'20' # UTC", ("13 20 * * *", "13 2 * * *"))):
            with self.subTest(hour=hour):
                self.assertEqual(findings(named(hour), *crons), [])
        both = ("13 8 * * *", "13 14 * * *")
        for name, given, crons, want in (
            ("no hour", "", both, "no start-hour"), ("commented out", "    with:\n      # start-hour: '8'\n", both, "no start-hour"),
            ("no such hour", named("'24'"), both, "no start-hour"), ("moved without the schedules", named("'10'"), both, "10:13 and 16:13"),
            ("one schedule", named("'8'"), both[:1], "8:13 and 14:13"), ("every hour", named("'8'"), (*both, "13 * * * *"), "8:13 and 14:13"),
        ):
            with self.subTest(name):
                found = findings(given, *crons)
                self.assertEqual(len(found), 1, found)
                self.assertIn(want, found[0])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(CONFORMANCE.nightly_hour(Path(tmp)), [])

    def go_test_findings(self, jobs: str, files: dict[str, str], check: str = "windows_only_tests") -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in {".github/workflows/ci.yml": "on: push\njobs:\n" + jobs, **files}.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            return getattr(CONFORMANCE, check)(root)

    def test_a_windows_only_test_runs_on_windows(self) -> None:
        def job(command: str, runner: str = "windows-latest") -> str:
            return f"  a:\n    runs-on: {runner}\n    steps:\n      - run: |\n          {command}\n"

        shared = ("  a:\n    uses: x/ci-backend.yml@v1\n    with:\n      windows-test-command: |\n"
                  "        go test ./b\n        go test ./x/y -run 'Closed'\n      test-command: {}\n")
        test = {"x/y/a_windows_test.go": "package y\n\nfunc TestClosed(t *testing.T) {}\n"}
        tagged = {"x/y/a_test.go": "//go:build windows\n\npackage y\n\nfunc TestClosed(t *testing.T) {}\n"}
        helper = {"x/y/a_windows_test.go": "package y\n\nfunc help() {}\n"}
        either = {"x/y/a_test.go": "//go:build windows || linux\n\npackage y\n\nfunc TestClosed(t *testing.T) {}\n"}
        for name, jobs, files in (("package", job("go test ./x/y"), test), ("tree", job("go test -v ./x/..."), test),
                                  ("pattern", job("go test ./x/y -run '^(TestOpen|TestClosed)$'"), test),
                                  ("two lines", job("go test -v \\\n            ./x/y"), test),
                                  ("compiled", job("go test -c -o y.exe ./x/y"), test),
                                  ("shared job", shared.format("go test ./..."), test),
                                  ("tag", job("go test ./x/y"), tagged), ("helper", job("go test ./x/y -run Z"), helper),
                                  ("other systems too", job("go test ./b"), either)):
            with self.subTest(name):
                self.assertEqual(self.go_test_findings(jobs, files), [])
        for name, jobs, files in (("other package", job("go test ./x"), test), ("name alike", job("go test ./x/yz/..."), test),
                                  ("pattern", job("go test ./x/y -run '^TestOpen$'"), test),
                                  ("linux", job("go test ./...", "ubuntu-latest"), test),
                                  ("commented out", job("# go test ./x/y"), test),
                                  ("shared job", shared.format("go test ./...").replace("Closed", "Open"), test),
                                  ("tag", job("go test ./b"), tagged), ("helper", job("go test ./b"), helper)):
            with self.subTest(name):
                self.assertEqual(len(self.go_test_findings(jobs, files)), 1)

    def test_every_name_in_a_run_list_matches_a_test(self) -> None:
        def job(command: str, runner: str = "windows-latest") -> str:
            return f"  a:\n    runs-on: {runner}\n    steps:\n      - run: |\n          {command}\n"

        files = {"x/a_test.go": "package x\n\nfunc TestOpen(t *testing.T) {}\nfunc TestClosed(t *testing.T) {}\n",
                 "x/b_unix_test.go": "//go:build !windows\n\npackage x\n\nfunc TestMode(t *testing.T) {}\n",
                 "y/a_test.go": "package y\n\nfunc TestOther(t *testing.T) {}\n"}
        for command, runner in (("go test ./x -run 'Open|Closed'", "windows-latest"),
                                ("go test ./x -run '^Test(Open|Closed)$'", "windows-latest"),
                                ("go test ./x ./y -run 'Open|Other'", "ubuntu-latest"),
                                ("go test ./... -run '^(TestOther|TestC.*)$'", "windows-latest"),
                                ("go test ./x -run Mode", "ubuntu-latest"), ("go test ./x -run '^$'", "ubuntu-latest"),
                                ("go test ./x -run \"$NAMES\"", "ubuntu-latest"), ("go test ./x", "windows-latest"),
                                ("go test ./y ./z && A=1 go test ./x -run 'Open|Closed'", "ubuntu-latest"),
                                ("# go test ./x -run Gone", "windows-latest")):
            with self.subTest(command):
                self.assertEqual(self.go_test_findings(job(command, runner), files, "dead_test_names"), [])
        for command, runner, want in (("go test ./x -run 'Open|Gone'", "ubuntu-latest", ["'Gone'"]),
                                      ("go test ./x -run '^(TestOpen|TestGone)$'", "windows-latest", ["'^TestGone$'"]),
                                      ("go test ./x ./y -run 'Open'", "windows-latest", ["./y on Windows: runs no test"]),
                                      ("go test ./x -run 'Open|Mode'", "windows-latest", ["'Mode'"])):
            with self.subTest(command):
                found = self.go_test_findings(job(command, runner), files, "dead_test_names")
                self.assertEqual(len(found), len(want), found)
                for text, part in zip(found, want):
                    self.assertIn(part, text)
        shared = ("  a:\n    uses: x/ci-backend.yml@v1\n    with:\n      windows-test-command: go test ./x -run Mode\n"
                  "      test-command: go test ./x -run Mode\n")
        self.assertEqual(len(self.go_test_findings(shared, files, "dead_test_names")), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
