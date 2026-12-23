#!/usr/bin/env python3
"""Self-test for check-delivery-rules.py."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("rules", HERE / "check-delivery-rules.py")
rules = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(rules)

PATTERNS = ["internal/auth/*"]
SENSITIVE = [{"filename": "internal/auth/login.go", "changes": 5}]


def pull(number: int = 10, **changes: object) -> dict:
    return {
        "number": number,
        "title": f"fix: change {number}",
        "user": {"login": "owner", "type": "User"},
        "head": {"ref": "fix/something"},
        "labels": [],
        "body": "",
        "created_at": "2026-12-24T00:00:00Z",
        "changed_files": 0,
    } | changes


def errors(subject: dict, open_pulls: list[dict] | None = None, files: list[dict] | None = None) -> str:
    return "\n".join(rules.review(subject, open_pulls or [], files or [], PATTERNS)[0])


def changed(lines: int, name: str = "main.go") -> list[dict]:
    return [{"filename": name, "changes": lines}]


class OpenPulls(unittest.TestCase):
    def test_a_fourth_fails_and_names_the_others(self) -> None:
        found = errors(pull(), [pull(1), pull(2), pull(3), pull()])
        self.assertIn("#1 fix: change 1", found)
        self.assertIn("#3", found)

    def test_a_third_passes(self) -> None:
        self.assertEqual(errors(pull(), [pull(1), pull(2), pull()]), "")

    def test_an_older_one_does_not_fail_for_a_newer_one(self) -> None:
        self.assertEqual(errors(pull(3), [pull(1), pull(2), pull(3), pull(4), pull(5)]), "")

    def test_bot_pulls_do_not_count(self) -> None:
        bot = pull(3, user={"login": "renovate[bot]", "type": "Bot"})
        self.assertEqual(errors(pull(), [pull(1), pull(2), bot]), "")

    def test_a_release_branch_name_does_not_skip_the_rules(self) -> None:
        named = pull(3, head={"ref": "release-please--x"})
        self.assertIn("second reader", errors(named, files=SENSITIVE))
        self.assertIn("#3", errors(pull(), [pull(1), pull(2), named]))

    def test_an_urgent_label_exempts_from_this_rule_only(self) -> None:
        for label in ("security", "data-loss"):
            urgent = pull(labels=[{"name": label}])
            self.assertEqual(errors(urgent, [pull(1), pull(2), pull(3)]), "")
            self.assertIn("second reader", errors(urgent, files=SENSITIVE))


class Size(unittest.TestCase):
    def test_limits(self) -> None:
        for lines, expected in ((400, (0, 0)), (401, (0, 1)), (1500, (0, 1)), (1501, (1, 0))):
            found, warned = rules.review(pull(), [], changed(lines), PATTERNS)
            self.assertEqual((len(found), len(warned)), expected, lines)

    def test_a_reason_allows_a_big_change(self) -> None:
        self.assertEqual(errors(pull(body="Size: one rename across the tree"), files=changed(5000)), "")
        self.assertIn("5000", errors(pull(body="Size:\n\nnext line"), files=changed(5000)))

    def test_generated_files_do_not_count(self) -> None:
        for name in ("go.sum", "ui/package-lock.json", "ui/src/types/generated/api.ts", "a/testdata/x.json", "testdata/x.json", "e2e/a.png"):
            self.assertEqual(errors(pull(), files=changed(9000, name)), "", name)


    def test_a_change_github_cannot_list_in_full_fails(self) -> None:
        self.assertIn("Split", errors(pull(changed_files=3001), files=changed(1)))


class SecondReader(unittest.TestCase):
    LINE = "Second reader: lane-seed-11, verdict: merge"

    def test_a_sensitive_file_needs_one(self) -> None:
        self.assertIn("internal/auth/login.go", errors(pull(), files=SENSITIVE))
        self.assertEqual(errors(pull(body=f"## Summary\r\n\r\n{self.LINE}\r\n"), files=SENSITIVE), "")

    def test_the_author_cannot_be_the_reader(self) -> None:
        for name in ("owner", "@Owner", "myself"):
            found = errors(pull(body=f"Second reader: {name}, verdict: merge"), files=SENSITIVE)
            self.assertIn("the author cannot", found)

    def test_text_that_is_not_a_verdict_is_refused(self) -> None:
        for body in (f"<!-- {self.LINE} -->", "Second reader: lane-a, verdict: changes", "Second reader: , verdict: merge"):
            self.assertIn("no second reader", errors(pull(body=body), files=SENSITIVE), body)

    def test_moving_a_sensitive_file_away_needs_one(self) -> None:
        moved = [{"filename": "internal/x.go", "previous_filename": "internal/auth/x.go", "changes": 0}]
        self.assertIn("internal/auth/x.go", errors(pull(), files=moved))

    def test_other_files_and_tests_do_not(self) -> None:
        self.assertEqual(errors(pull(), files=changed(5) + changed(5, "internal/auth/login_test.go")), "")


class PinBumps(unittest.TestCase):
    OLD = "      - uses: MustardSeedNetworks/.github/.github/actions/setup-go@" + "a" * 40 + " # v1.35.0"
    NEW = "      - uses: MustardSeedNetworks/.github/.github/actions/setup-go@" + "b" * 40 + " # v1.37.0"

    def setUp(self) -> None:
        releases = {"v1.35.0": "a" * 40, "v1.37.0": "b" * 40}
        patcher = mock.patch.object(rules, "release_commit", lambda version: releases.get(version, ""))
        patcher.start()
        self.addCleanup(patcher.stop)

    def found(self, *lines: str, **changes: object) -> str:
        patch = "\n".join(("@@ -1,3 +1,3 @@", " steps:", *lines))
        return errors(pull(), files=[{"filename": "internal/auth/x.yml", "changes": 2, "status": "modified", "patch": patch} | changes])

    def test_moving_shared_pins_needs_no_reader(self) -> None:
        self.assertEqual(self.found("-" + self.OLD, "+" + self.NEW), "")
        two = ("-" + self.OLD, "-" + self.OLD, "+" + self.NEW, "+" + self.NEW)
        self.assertEqual(self.found(*two, " run: x", "-" + self.OLD, "+" + self.NEW), "")

    def test_anything_else_needs_one(self) -> None:
        other = self.NEW.replace("MustardSeedNetworks/.github/", "someone/")
        for lines in (
            ("-" + self.OLD, "+" + self.NEW, "+        run: echo"),
            ("-" + self.OLD, "+" + self.NEW, "-        if: github.ref_protected"),
            ("-" + self.OLD, "+" + self.NEW.replace("setup-go", "setup-node")),
            ("-" + other, "+" + other.replace("b" * 40, "c" * 40)),
            ("-" + self.OLD, "+" + self.NEW.replace("b" * 40, "main")),
            ("-" + self.OLD, "+" + self.NEW.replace("b" * 40, "d" * 40)),
            ("-" + self.OLD, "+" + self.NEW.replace("v1.37.0", "v9.9.9")),
            ("-" + self.NEW, "+" + self.OLD),
            ("-" + self.OLD, "+" + self.NEW.replace("- uses", "  uses")),
            ("-" + self.OLD, "+  " + self.NEW),
            ("-" + self.OLD, " run: x", "+" + self.NEW),
            ("+" + self.NEW, "-" + self.OLD),
            *(("-" + self.OLD, "+" + self.NEW + hidden + "run: x") for hidden in ("\u2028", "\x0b", "\x85", "\r")),
            ("-" + self.OLD,),
            ("+" + self.NEW,),
        ):
            self.assertIn("second reader", self.found(*lines), lines)

    def test_a_missing_patch_or_a_rename_needs_one(self) -> None:
        self.assertIn("second reader", self.found(patch=""))
        self.assertIn("second reader", self.found("-" + self.OLD, "+" + self.NEW, status="renamed"))


class Skipped(unittest.TestCase):
    def test_bots_and_older_pulls(self) -> None:
        for changes in (
            {"user": {"login": "renovate[bot]", "type": "Bot"}},
            {"created_at": "2026-12-23T06:59:59Z"},
        ):
            subject = pull(**changes)
            self.assertEqual(rules.review(subject, [pull(1), pull(2), pull(3)], SENSITIVE + changed(9000), PATTERNS), ([], []))


class Output(unittest.TestCase):
    def test_a_title_cannot_start_a_workflow_command(self) -> None:
        line = rules.annotation("error", "100%\n::add-mask::x")
        self.assertEqual(line, "::error title=Delivery rules::100%25%0A::add-mask::x")

    def test_every_repo_has_a_list(self) -> None:
        for repo in ("seed", "stem", "niac-go", "trellis", "roots", ".github"):
            self.assertTrue(rules.sensitive_patterns(f"MustardSeedNetworks/{repo}"), repo)


if __name__ == "__main__":
    unittest.main()
