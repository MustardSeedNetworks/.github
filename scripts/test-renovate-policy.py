#!/usr/bin/env python3
"""Structural checks for the fleet Renovate preset.

The soak gate resolves presets and asserts the npm age. These assert the
scheduling and grouping knobs that gate does not look at, so a revert of
`rebaseWhen` or the weekly window fails here instead of on the next
Monday morning.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

WEEKLY = ["* 0-5 * * 1"]
NIGHTLY = ["* 1-4 * * *"]


class RenovatePolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.config = json.loads((ROOT / "default.json").read_text())
        cls.preset = json.loads((ROOT / "presets" / "post-upgrade-generate.json").read_text())

    def test_rebase_only_when_conflicted(self) -> None:
        self.assertEqual(self.config["rebaseWhen"], "conflicted")
        self.assertIn("presets/rebase-when-behind", self.config["description"])

    def test_rebase_behind_is_opt_in_and_does_not_replace_the_default(self) -> None:
        preset = json.loads((ROOT / "presets" / "rebase-when-behind.json").read_text())
        self.assertEqual(preset["rebaseWhen"], "behind-base-branch")
        self.assertNotIn("packageRules", preset)
        self.assertIn("AFTER the fleet preset", preset["description"])
        # The default file is what every repo extends. The opt-in must not
        # have been folded into it.
        self.assertEqual(self.config["rebaseWhen"], "conflicted")

    def test_normal_updates_and_lockfile_maintenance_are_weekly(self) -> None:
        self.assertEqual(self.config["timezone"], "America/New_York")
        self.assertEqual(self.config["schedule"], WEEKLY)
        self.assertEqual(self.config["lockFileMaintenance"]["schedule"], WEEKLY)
        self.assertNotIn("at any time", self.config["schedule"])
        self.assertNotIn("at any time", self.config["lockFileMaintenance"]["schedule"])

    def test_open_branches_change_only_in_their_window(self) -> None:
        self.assertIs(self.config["updateNotScheduled"], False)
        self.assertFalse([r for r in self.config["packageRules"] if "updateNotScheduled" in r])

    def test_vulnerability_updates_are_not_on_the_weekly_schedule(self) -> None:
        self.assertEqual(self.config["vulnerabilityAlerts"]["schedule"], ["at any time"])

    def test_golangci_lint_has_one_pin_per_repo_in_ci_yml(self) -> None:
        managers = [
            m for m in self.config["customManagers"]
            if m.get("depNameTemplate") == "github.com/golangci/golangci-lint/v2"
        ]
        ci = [m for m in managers if any("ci\\.ya?ml$" in f for f in m["managerFilePatterns"])]
        self.assertEqual(len(ci), 1, managers)
        pattern = ci[0]["matchStrings"][0].replace("(?<", "(?P<")
        match = re.search(pattern, "      golangci-lint-version: v2.16.0\n")
        self.assertIsNotNone(match)
        self.assertEqual(match.group("currentValue"), "v2.16.0")
        # The Makefile reads ci.yml's pin. A manager that bumps a Makefile pin
        # is how the two drifted apart.
        for m in managers:
            for f in m["managerFilePatterns"]:
                self.assertNotIn("Makefile", f)
                self.assertNotIn("lint\\.mk", f)

    def test_shared_workflow_pins_are_one_group(self) -> None:
        rules = [
            rule for rule in self.config["packageRules"]
            if rule.get("groupSlug") == "shared-workflows"
        ]
        self.assertEqual(len(rules), 1, rules)
        rule = rules[0]
        self.assertEqual(rule["groupName"], "shared workflows")
        self.assertEqual(rule["matchManagers"], ["github-actions"])
        self.assertIn("MustardSeedNetworks/.github/**", rule["matchPackageNames"])
        # Fleet policy should not wait a week, nor re-run CI on every release.
        self.assertEqual(rule["schedule"], NIGHTLY)
        self.assertEqual(rule["prConcurrentLimit"], 0)
        # Later than the general "github actions" group, so this name wins.
        names = [r.get("groupName") for r in self.config["packageRules"]]
        self.assertLess(names.index("github actions"), names.index("shared workflows"))

    def test_generate_preset_runs_make_on_buf_and_connect(self) -> None:
        rule = self.preset["packageRules"][0]
        tasks = rule["postUpgradeTasks"]
        self.assertEqual(tasks["commands"], ["make generate generate-ts"])
        self.assertEqual(tasks["executionMode"], "branch")
        names = set(rule["matchPackageNames"])
        self.assertIn("github.com/bufbuild/buf/**", names)
        self.assertIn("connectrpc.com/connect/**", names)
        self.assertIn("@connectrpc/**", names)
        self.assertIn("@bufbuild/**", names)
        # allowedPostUpgradeCommands is admin-only. Putting it here is ignored
        # and reads as though the app will run the command.
        self.assertNotIn("allowedPostUpgradeCommands", self.preset)
        self.assertNotIn("allowedPostUpgradeCommands", self.config)


if __name__ == "__main__":
    unittest.main(verbosity=2)
