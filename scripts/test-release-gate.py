#!/usr/bin/env python3
"""Self-test for the release gate's judgement: what it blocks, what it only
lists, and that a check that did not run is a failure. No product is installed."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "release-acceptance"))

import fetch
import linux
import macos
import product_program
import saved_files
import systems
import windows
from common import (
    Crasher,
    Report,
    by_hand,
    is_version,
    last_releases,
    packages_under_test,
    releases_in,
    the_package,
    version_in,
)

SETTINGS = "stem: 0.54.0 updates itself to 0.55.0 from Settings"


def report(old: str = "v0.54.0", system: str = "Windows", others: set[str] | None = None) -> Report:
    return Report(system, {"stem": (old, "v0.55.0")}, others)


def result(run: Report, required: list[str]) -> tuple[int, str]:
    """The faults, and what is printed and put on the run's summary page."""
    out = io.StringIO()
    with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out):
        page = Path(folder) / "summary"
        page.touch()
        with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(page)}):
            failed = run.finish(required)
        out.write(page.read_text(encoding="utf-8"))
    return failed, out.getvalue()


class Judgement(unittest.TestCase):
    def setUp(self) -> None:
        silent = contextlib.redirect_stdout(io.StringIO())
        silent.__enter__()
        self.addCleanup(silent.__exit__, None, None, None)

    def test_known_fault_is_listed_with_its_issue(self) -> None:
        run = report()
        run.check(True, "stem: install the previous release")
        run.check(False, SETTINGS, "0.54.0 runs")
        failed, out = result(run, [SETTINGS])
        self.assertEqual(failed, 0)
        self.assertIn("1 listed only", out)

    def test_the_summary_says_why_a_check_is_only_listed(self) -> None:
        run = report()
        run.check(False, SETTINGS, "0.54.0 runs")
        self.assertIn(f"- {SETTINGS} (MustardSeedNetworks/stem#2630: its Install button starts nothing on Windows)", result(run, [])[1])

    def test_an_update_that_rpm_refuses_counts_from_the_first_updater_that_can(self) -> None:
        stem, refused = [p for p in linux.PRODUCTS if p.name == "stem"], "0.58.0 runs\nstem update: package stem does not verify: no signature"
        first = systems.UNSIGNED["stem"]
        for old, said, failed in (("v0.58.0", refused, 0), ("v0.58.0", "0.58.0 runs\nanother fault", 1), (f"v{first}", refused, 1)):
            run = systems.Updating(systems.UPDATES[-1], stem, Path(), {"stem": (old, "v9.0.0")})
            run.check(False, f"stem: {old[1:]} updates itself to 9.0.0", said)
            self.assertEqual(result(run, [])[0], failed, (old, said))

    def test_known_fault_expires_with_the_old_release(self) -> None:
        run = report(old="v0.54.1")
        run.check(False, SETTINGS.replace("0.54.0", "0.54.1"), "0.54.1 runs")
        self.assertEqual(result(run, [])[0], 1)

    def test_another_failure_of_a_known_check_counts(self) -> None:
        # The service's log and the updater's output follow the first line, and can say anything.
        for system, detail in (("Windows", "nothing runs"), ("Windows", "nothing runs\n0.54.0 runs"), ("Windows", "10.54.0 runs"), ("macOS", "0.54.0 runs")):
            run = report(system=system)
            run.check(False, SETTINGS, detail)
            self.assertEqual(result(run, [])[0], 1, (system, detail))

    def test_a_cut_off_update_is_excused_only_without_a_mark(self) -> None:
        said = "level=INFO msg=due\nstem update: there is no update to roll back"
        for first, failed in (("0.55.0 runs, update marks before the power cut: none", 0),
                              ("0.55.0 runs, update marks before the power cut: /var/lib/.stem-update-A/attempt.json", 1), ("0.55.0 runs", 1)):
            run = report(system="ubuntu")
            run.check(False, "stem: an update that was cut off is rolled back to 0.54.0", f"{first}\n{said}")
            self.assertEqual(result(run, [])[0], failed, first)

    def test_a_certificate_is_kept_only_when_both_are_known(self) -> None:
        for was, now, failures in (("a", "a", 0), ("a", "b", 1), ("a", "", 1), ("", "", 1)):
            run = report()
            run.kept_certificate("stem", "0.54.0", was, now)
            self.assertEqual(result(run, [])[0], failures, (was, now))

    def test_every_upgrade_requires_the_same_certificate(self) -> None:
        kept = ": the upgrade from v1.0.0 keeps the certificate after the computer's name has changed"
        for product in ("seed", "stem", "niac", "trellis"):
            versions = {product: ("v1.0.0", "v1.1.0")}
            for script in (windows, macos):
                one = [p for p in script.PRODUCTS if p.name == product]
                names = windows.required(one, versions, set(), True) if script is windows else macos.required(one, versions, True)
                self.assertIn(product + kept, names)
            names = linux.required("ubuntu", [p for p in linux.PRODUCTS if p.name == product], {product: ("v1.0.0", "v1.1.0", "v0.9.0")}, True)
            self.assertIn(product + kept, names)
            self.assertIn(product + kept.replace("v1.0.0", "v0.9.0"), names)

    def test_a_required_check_that_did_not_run_fails(self) -> None:
        run = report()
        run.check(True, "stem: sign-in works after a restart")
        self.assertEqual(result(run, ["stem: sign-in works after a restart"])[0], 0)
        run = report()
        run.check(True, "stem: sign-in works after a restart")
        self.assertEqual(result(run, ["stem: sign-in works after a restart"] * 2)[0], 1)

    def test_no_check_at_all_fails(self) -> None:
        self.assertEqual(result(report(), [])[0], 1)

    def test_another_product_is_listed(self) -> None:
        run = report(others={"seed"})
        run.check(True, "stem: uninstall")
        run.check(False, "seed: uninstall")
        self.assertEqual(result(run, ["seed: an uninstall keeps its data"])[0], 0)

    def test_versions_are_compared_whole(self) -> None:
        self.assertTrue(is_version("0.76.1", "v0.76.1"))
        for running in ("0.76.10", "10.76.1", "", "0.76"):
            self.assertFalse(is_version(running, "v0.76.1"), running)
        self.assertTrue(is_version("0.0.0-dryrun-699c1026", "0.0.0-dryrun-699c102"))
        self.assertEqual(version_in(Path("stem-0.55.0-darwin-arm64.pkg")), "0.55.0")
        self.assertEqual(version_in(Path("niac-0.0.0-dryrun-699c102-windows-amd64.msi")), "0.0.0-dryrun-699c102")

    def test_the_new_release_is_stopped_and_the_old_one_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            program, stopped = Path(work) / "program", []
            program.write_text("old")
            with Crasher(program, lambda: stopped.append(1)):
                time.sleep(0.5)
                self.assertEqual(stopped, [])
                program.write_text("the new one")
                time.sleep(0.5)
            self.assertTrue(stopped)

    def test_linux_upgrades_from_the_two_releases_before(self) -> None:
        stem = [p for p in linux.PRODUCTS if p.name == "stem"]
        for gate in (True, False):
            names = linux.required("fedora", stem, {"stem": ("v0.54.0", "v0.55.0", "v0.53.0")}, gate)
            for start in ("v0.54.0", "v0.53.0"):
                self.assertIn(f"stem: the upgrade from {start} runs v0.55.0", names)

    def test_a_folder_of_releases_says_which_is_which(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            for name, tag in (("previous", "v0.54.0"), ("latest", "v0.55.0"), ("older", "v0.53.0")):
                (Path(folder) / name).write_text(tag + "\n", encoding="utf-8")
                (Path(folder) / tag).mkdir()
            self.assertEqual(releases_in(Path(folder), before=2), ("v0.54.0", "v0.55.0", "v0.53.0"))
            self.assertEqual(releases_in(Path(folder)), ("v0.54.0", "v0.55.0"))
            (Path(folder) / "older").write_text("v0.53.0\nv1.0.0\nv1.2.0\n", encoding="utf-8")
            self.assertEqual(releases_in(Path(folder), before=2), ("v0.54.0", "v0.55.0", "v0.53.0", "v1.0.0", "v1.2.0"))
            self.assertEqual(releases_in(Path(folder)), ("v0.54.0", "v0.55.0", "v1.0.0"))

    def test_the_releases_before_are_found_by_version(self) -> None:
        published = "v0.9.2\nv0.55.0\nv0.54.0\nv0.10.0\nnightly\nv0.9.1\n"
        with mock.patch("common.subprocess.run", return_value=subprocess.CompletedProcess([], 0, published, "")):
            self.assertEqual(last_releases("stem", None, before=2), ("v0.54.0", "v0.55.0", "v0.10.0"))
            self.assertEqual(last_releases("stem", "v0.56.0", before=2), ("v0.55.0", "v0.56.0", "v0.54.0"))
            self.assertEqual(last_releases("stem", "v0.10.0", before=2), ("v0.9.2", "v0.10.0", "v0.9.1"))
            # macOS and Windows start from one release, so they need no second.
            self.assertEqual(last_releases("stem", "v0.9.2"), ("v0.9.1", "v0.9.2"))
            with self.assertRaisesRegex(SystemExit, "stem has 1 published releases before v0.9.2, and this run needs 2"):
                last_releases("stem", "v0.9.2", before=2)
        with mock.patch("common.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                self.assertRaisesRegex(SystemExit, "stem has no published release"):
            last_releases("stem", None)

    def test_a_release_without_the_package_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "checksums.txt").touch()
            with self.assertRaisesRegex(SystemExit, r"no \*-darwin-arm64.pkg in"):
                the_package(Path(folder), "*-darwin-arm64.pkg")

    def test_a_fault_of_the_previous_release_does_not_excuse_the_older_one(self) -> None:
        stem = [p for p in linux.PRODUCTS if p.name == "stem"]
        names = [name for name in linux.required("ubuntu", stem, {"stem": ("v0.54.0", "v0.55.0", "v0.53.0")}, True) if "v0.53.0" in name]
        self.assertEqual(len(names), 11)
        for name in names:
            run = Report("ubuntu", {"stem": ("v0.54.0", "v0.55.0", "v0.53.0")})
            run.check(False, name, "0.55.0 runs, update marks before the power cut: none\nstem update: there is no update to roll back")
            self.assertEqual(result(run, [])[0], 1, name)

    def test_the_update_from_an_address_of_its_own_is_required(self) -> None:
        tags = {p.name: ("v1.0.0", "v1.1.0", "v0.9.0") for p in linux.PRODUCTS}
        for product in linux.PRODUCTS:
            with self.subTest(product.name):
                found = any("address of its own" in name for name in linux.required("fedora", [product], tags, True))
                self.assertEqual(product.name != "seed", found)

    def test_the_install_after_an_undone_update_is_required(self) -> None:
        check = "stem: {} installed by hand after an undone update stays, with its data"
        stem = {module: [p for p in module.PRODUCTS if p.name == "stem"] for module in (linux, windows)}
        self.assertIn(check.format("0.55.0"), linux.required("ubuntu", stem[linux], {"stem": ("v0.54.0", "v0.55.0", "v0.53.0")}, True))
        self.assertIn(check.format("0.55.0"), windows.required(stem[windows], {"stem": ("0.54.0", "0.55.0")}, set(), True))

    def test_every_gate_requires_the_update_checks(self) -> None:
        tags, versions = {"stem": ("v0.54.0", "v0.55.0", "v0.53.0")}, {"stem": ("0.54.0", "0.55.0")}
        stem = {module: [p for p in module.PRODUCTS if p.name == "stem"] for module in (linux, macos, windows)}
        for names in (linux.required("ubuntu", stem[linux], tags, True), linux.required("fedora", stem[linux], tags, True),
                      macos.required(stem[macos], versions, True), windows.required(stem[windows], versions, set(), True)):
            self.assertIn("stem: the update gets as far as starting 0.55.0", names)
            self.assertIn("stem: sign-in works after an update that was undone", names)
            self.assertIn("stem: Install can be pressed in Settings", names)
            self.assertIn("stem: 0.54.0 updates itself to 0.55.0 from Settings", names)


class EveryV1(unittest.TestCase):
    """From v1.0.0 on, a release takes over the data of every earlier one."""

    PUBLISHED = "v0.99.0\nv1.0.0\nv1.1.0\nv1.2.0\nv1.3.0\nv1.4.0\nv1.5.0\nv1.6.0\n"

    def releases(self, chosen: str, before: int, repo: str = "stem") -> tuple[str, ...]:
        with (tempfile.TemporaryDirectory() as folder, mock.patch("common.CHANGED_A_FORMAT", Path(folder) / "list"),
              mock.patch("common.subprocess.run", return_value=subprocess.CompletedProcess([], 0, self.PUBLISHED, ""))):
            (Path(folder) / "list").write_text("# a comment\n\nstem v1.2.0\nstem v1.5.0\nseed v1.1.0\n", encoding="utf-8")
            return last_releases(repo, chosen, before)

    def test_it_starts_from_the_first_the_changed_and_the_last_two(self) -> None:
        for chosen, repo, linux_starts, others in (
            ("v1.6.0", "stem", ("v1.5.0", "v1.4.0", "v1.2.0", "v1.0.0"), ("v1.5.0", "v1.0.0")),
            ("v1.6.0", "seed", ("v1.5.0", "v1.4.0", "v1.1.0", "v1.0.0"), ("v1.5.0", "v1.0.0")),
            ("v1.2.0", "stem", ("v1.1.0", "v1.0.0"), ("v1.1.0", "v1.0.0")),
            ("v1.1.0", "stem", ("v1.0.0", "v0.99.0"), ("v1.0.0",)),
        ):
            with self.subTest(chosen=chosen, repo=repo):
                for before, starts in ((2, linux_starts), (1, others)):
                    previous, new, *rest = self.releases(chosen, before, repo)
                    self.assertEqual((chosen, starts), (new, (previous, *rest)))

    def test_every_start_is_required(self) -> None:
        stem = {module: [p for p in module.PRODUCTS if p.name == "stem"] for module in (linux, macos, windows)}
        for names, starts in (
            (linux.required("ubuntu", stem[linux], {"stem": self.releases("v1.6.0", 2)}, True), ("v1.5.0", "v1.4.0", "v1.2.0", "v1.0.0")),
            (macos.required(stem[macos], {"stem": ("1.5.0", "1.6.0", "1.0.0")}, True), ("1.5.0", "1.0.0")),
            (windows.required(stem[windows], {"stem": ("1.5.0", "1.6.0", "1.0.0")}, set(), True), ("1.5.0", "1.0.0")),
        ):
            for start in starts:
                self.assertEqual(1, names.count(f"stem: what it saved is all there after the upgrade from {start}"))

    def test_a_product_without_a_program_is_red_from_its_first_release_on(self) -> None:
        for old, expected in (("0.99.0", 0), ("1.0.0", 1)):
            self.assertEqual(expected, len([name for name in saved_files.checks_of_files("seed", old, "1.1.0") if "is all there" in name]))

    def test_a_raised_format_has_to_be_in_the_list(self) -> None:
        for why, older, previous, listed, right in (
            ("nothing changed", {"runs": 1}, {"runs": 1}, "", True),
            ("a new kind of file", {"runs": 1}, {"runs": 1, "plans": 1}, "", True),
            ("raised and forgotten", {"runs": 1}, {"runs": 2}, "", False),
            ("raised and listed", {"runs": 1}, {"runs": 2}, "stem v1.3.0\n", True),
            ("another product is listed", {"runs": 1}, {"runs": 2}, "seed v1.3.0\n", False),
            ("nothing was read", {}, {}, "stem v1.3.0\n", False),
        ):
            with self.subTest(why), tempfile.TemporaryDirectory() as folder, mock.patch("common.CHANGED_A_FORMAT", Path(folder) / "list"):
                (Path(folder) / "list").write_text(listed, encoding="utf-8")
                check = mock.Mock()
                saved_files.check_listed(check, "stem", "stem", "v1.3.0", {"v1.2.0": older, "v1.3.0": previous}, "v1.2.0")
                self.assertEqual(right, check.call_args.args[0])
                self.assertEqual([check.call_args.args[1]], [f"stem: {name}" for name in saved_files.listed_checks("stem", "v1.3.0", "v1.2.0")])

    def test_every_line_of_the_list_is_a_release(self) -> None:
        for line in saved_files.CHANGED_A_FORMAT.read_text(encoding="utf-8").splitlines():
            self.assertRegex(line, r"^(#.*|\s*|(seed|stem|niac-go|trellis) v[1-9]\d*\.\d+\.\d+)$")

    def test_the_packages_follow_the_releases(self) -> None:
        def run(command: list[str], **_: object) -> None:
            folder = Path(command[command.index("-D") + 1])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"stem-{folder.name.removeprefix('v')}-darwin-arm64.pkg").touch()

        for tags, build, names in (
            (("v1.5.0", "v1.6.0", "v1.0.0"), None, ["1.5.0", "1.6.0", "1.0.0"]),
            (("v1.5.0", "v1.6.0", "v1.0.0"), "77", ["1.6.0", "77", "1.0.0"]),
            (("v1.0.0", "v1.1.0"), "77", ["1.1.0", "77", "1.0.0"]),
            (("v0.9.0", "v1.0.0"), "77", ["1.0.0", "77"]),
        ):
            with self.subTest(tags=tags, build=build), tempfile.TemporaryDirectory() as work, mock.patch("common.subprocess.run", run), \
                    contextlib.redirect_stdout(io.StringIO()):
                found = packages_under_test("stem", "stem", tags, build, "*-darwin-arm64.pkg", "macos-pkg-dryrun-*", Path(work))
                self.assertEqual([f"stem-{name}-darwin-arm64.pkg" for name in names], [path.name for path in found])


class FilesOfStem(unittest.TestCase):
    AGAIN = ("stem: what it saved is all there after a restart", "stem: what it saved is all there after it is installed again")

    def required(self, old: str, new: str) -> list[list[str]]:
        stem = {module: [p for p in module.PRODUCTS if p.name == "stem"] for module in (linux, macos, windows)}
        return [linux.required("ubuntu", stem[linux], {"stem": (f"v{old}", f"v{new}", "v0.53.0")}, True),
                macos.required(stem[macos], {"stem": (old, new)}, True), windows.required(stem[windows], {"stem": (old, new)}, set(), True)]

    def test_every_update_from_the_first_release_that_keeps_them_is_checked(self) -> None:
        for names in self.required("0.58.0", "0.59.0"):
            self.assertTrue(any(re.fullmatch(r"stem: what it saved is all there after the upgrade from v?0\.58\.0", name) for name in names))
            self.assertIn("stem: what it saved is all there after an update from Settings", names)

    def test_the_first_release_itself_is_restarted_and_installed_again(self) -> None:
        for names in self.required("0.57.0", "0.58.0"):
            self.assertTrue(set(self.AGAIN) <= set(names))
            self.assertNotIn("stem: what it saved is all there after an update from Settings", names)

    def test_a_release_from_before_is_not_checked(self) -> None:
        for names in self.required("0.56.0", "0.57.0"):
            self.assertFalse([name for name in names if "saved is all there" in name])

    def test_what_is_lost_is_named(self) -> None:
        saved = {"the run": "R1", "the link speed": 321}
        for why, answer, said in (
            ("all is there", {"files": saved}, None),
            ("one is gone", {"files": saved | {"the run": None}}, "the run: was R1, is None"),
            ("one is not what it was", {"files": saved | {"the link speed": 10000}}, "the link speed: was 321, is 10000"),
            ("Stem does not answer", {"error": "URLError: refused"}, "URLError: refused"),
        ):
            with self.subTest(why):
                check, answers = mock.Mock(), [{"files": saved}, answer]
                files = saved_files.SavedFiles("stem", check, lambda _, answers=answers: answers.pop(0), linux=False)
                files.save()
                files.look("after a restart")
                ok, _, detail = check.call_args.args
                self.assertEqual(ok, said is None)
                self.assertIn(said or "", detail)

    def test_nothing_saved_is_never_a_pass(self) -> None:
        for answer in ({"files": {"the run": None}}, {"error": "no session"}):
            check = mock.Mock()
            files = saved_files.SavedFiles("stem", check, lambda _, answer=answer: answer, linux=False)
            files.save()
            self.assertFalse(check.call_args.args[0])

    def test_every_product_has_a_whole_program(self) -> None:
        for product in saved_files.KEEPS:
            with self.subTest(product):
                module = importlib.import_module(saved_files.program(product).stem)
                programs = [each for each in vars(module).values() if isinstance(each, type) and issubclass(each, product_program.Program)
                            and each is not product_program.Program]
                self.assertEqual(1, len(programs))
                self.assertLessEqual({"sign_in", "save", "files", "formats"}, set(vars(programs[0])))

    def test_who_has_something_to_resume(self) -> None:
        for product, asked in (("stem", ["pause", "reflect"]), ("niac", ["pause"]), ("trellis", [])):
            with self.subTest(product):
                ask = mock.Mock(return_value={})
                files = saved_files.SavedFiles(product, mock.Mock(), ask, linux=True)
                files.pause()
                files.reflect()
                self.assertEqual(asked, [call.args[0]["do"] for call in ask.call_args_list])
                files.look("after a restart")
                self.assertEqual(saved_files.RESUMES.get(product, ""), ask.call_args.args[0]["resumes"])

    def test_the_formats_seen_while_something_runs_count_too(self) -> None:
        files = saved_files.SavedFiles("niac", mock.Mock(), mock.Mock(return_value={"files": {"the run": 1}, "formats": {"niac.db": 1}}), linux=True)
        files.save()
        files.ask.return_value = {"formats": {"runtime": 2}}
        files.pause()
        self.assertEqual({"niac.db": 1, "runtime": 2}, files.formats)

    def test_the_numbers_in_niacs_files(self) -> None:
        niac = importlib.import_module("niac_program")
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(niac, "DATA", Path(folder)), mock.patch.object(niac, "TOKENS", Path(folder) / "none"):
            for name, content in (("alerts.json", '{"format": 1}'), ("library/profiles/a.json", '{"format": 1}'), ("library/profiles/b.json", '{"format": 4}'),
                                  ("state/active-simulation.json", '{"schemaVersion": 3}'), ("state/runtime/a.1.json", '{"schemaVersion": 2}'),
                                  ("update.json", '{"mode": "off"}')):
                path = Path(folder) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            # An old page of the database stays in it until it is used again.
            (Path(folder) / "niac.db").write_bytes(b'\0about\0format{"format":1}\0runs\0format{\n  "format": 2\n}\xff')
            program = niac.Niac.__new__(niac.Niac)
            program.linux = True
            self.assertEqual({"alerts.json": 1, "profiles": 4, "active-simulation.json": 3, "runtime": 2, "niac.db": 2}, program.formats())

    def test_a_restored_backup_is_not_asked_for_what_it_leaves_out(self) -> None:
        saved = {"the device": "192.0.2.77", "the API token": "T1"}
        for now, passed in (({"the device": "192.0.2.77", "the API token": None}, True), ({"the device": None, "the API token": "T1"}, False)):
            with self.subTest(now):
                check, answers = mock.Mock(), [{"files": saved}, {}, {"files": now}]
                files = saved_files.SavedFiles("stem", check, lambda _, answers=answers: answers.pop(0), linux=True)
                files.save()
                files.pause()
                files.look("after a restore", saved_files.IN_NO_BACKUP["stem"] | {saved_files.RESUMES["stem"]})
                self.assertEqual(passed, check.call_args.args[0])

    def test_a_computer_that_keeps_its_data_restores_nothing(self) -> None:
        product = next(p for p in linux.PRODUCTS if p.name == "stem")
        for why, emptied, restored, passed in (("all is well", 0, 0, True), ("the data stay", 1, 0, False), ("the restore fails", 0, 1, False)):
            with self.subTest(why):
                run = mock.MagicMock(spec=linux.Acceptance)
                run.empty.return_value = subprocess.CompletedProcess([], emptied, "")
                run.while_stopped.return_value = subprocess.CompletedProcess([], restored, "")
                linux.Acceptance.restore(run, product, mock.Mock(), "v1.0.0")
                self.assertEqual([passed, False], [call.args[0] for call in run.check.call_args_list])

    def test_a_restore_elsewhere_says_whose_license_it_is(self) -> None:
        product = next(p for p in linux.PRODUCTS if p.name == "stem")
        for said, passed in (("State restored\n" + saved_files.SAID_ELSEWHERE["stem"] + ", so", True), ("State restored\n", False)):
            with self.subTest(said):
                run = mock.MagicMock(spec=linux.Acceptance)
                run.while_stopped.return_value = run.empty.return_value = subprocess.CompletedProcess([], 0, said)
                linux.Acceptance.restore(run, product, mock.Mock(), "v1.0.0")
                self.assertEqual([True, passed], [call.args[0] for call in run.check.call_args_list])

    def test_a_folder_that_does_not_exist_was_not_emptied(self) -> None:
        product = next(p for p in linux.PRODUCTS if p.name == "stem")
        for why, names, passed in (("both are there", ("data", "settings"), True), ("one has moved", ("data", "moved"), False)):
            with self.subTest(why), tempfile.TemporaryDirectory() as folder:
                for name in ("data", "settings"):
                    (Path(folder) / name).mkdir()
                    (Path(folder) / name / ".kept").touch()
                run = mock.MagicMock(spec=linux.Acceptance)
                run.while_stopped.side_effect = lambda _, script: subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
                with mock.patch.dict(linux.RESTORED, stem=" ".join(f"{folder}/{name}" for name in names)):
                    self.assertEqual(passed, linux.Acceptance.empty(run, product).returncode == 0)
                self.assertFalse((Path(folder) / "data/.kept").exists())

    def test_every_product_with_a_program_restores_a_backup(self) -> None:
        for product in saved_files.KEEPS:
            with self.subTest(product):
                self.assertIn(product, linux.RESTORED)
                self.assertIn(product, saved_files.BACKUPS)
                self.assertIn(product, saved_files.IN_NO_BACKUP)
        names = linux.required("fedora", [p for p in linux.PRODUCTS if p.name == "stem"], {"stem": ("0.59.0", "0.60.0", "0.57.0", "0.58.0")}, False)
        self.assertEqual(["0.59.0", "0.58.0"], [name.split()[1] for name in names if name.endswith("makes a backup")])
        self.assertIn("stem: what it saved is all there after a backup that 0.58.0 made is restored", names)
        for script in (macos, windows):
            stem = [p for p in script.PRODUCTS if p.name == "stem"]
            versions = {"stem": ("0.59.0", "0.60.0", "0.57.0", "0.58.0")}
            names = script.required(stem, versions, True) if script is macos else script.required(stem, versions, set(), True)
            with self.subTest(script.__name__):
                self.assertEqual(["0.59.0"], [name.split()[1] for name in names if name.endswith("makes a backup")])
                self.assertIn(f"stem: {saved_files.NONE_LEFT}", names)

    def test_another_computer_has_to_say_whose_license_it_is(self) -> None:
        for now, passed in (("wrong_device", True), ("2027-01-10", False), (None, False)):
            with self.subTest(now):
                check, answers = mock.Mock(), [{"files": {"the trial": "2027-01-10"}}, {"files": {"the trial": now}}]
                files = saved_files.SavedFiles("stem", check, lambda _, answers=answers: answers.pop(0), linux=True)
                files.save()
                files.look("after a restore", instead=saved_files.ELSEWHERE["stem"])
                self.assertEqual(passed, check.call_args.args[0])

    def test_only_niac_restores_on_its_page(self) -> None:
        for name, wanted in (("niac", 2), ("stem", 0)):
            product, versions = [p for p in linux.PRODUCTS if p.name == name], {name: ("1.0.1", "1.0.2", "1.0.0")}
            names = linux.required("fedora", product, versions, False)
            self.assertEqual(wanted, names.count(f"{name}: {saved_files.FROM_PAGE}"))

    def test_a_backup_is_made_while_the_product_is_stopped(self) -> None:
        for script, stops, starts in ((macos, "bootout system/com.stem", "bootstrap system"), (windows, "Stop-Service Stem", "Start-Service Stem")):
            product, run = next(p for p in script.PRODUCTS if p.name == "stem"), mock.MagicMock(spec=script.Acceptance)
            script.Acceptance.while_stopped(run, product, saved_files.BACKUPS["stem"][0], Path("/b/backup.tar.gz"))
            said = (run.sh if script is macos else run.ps).call_args.args[0]
            with self.subTest(script.__name__):
                self.assertLess(said.index(stops), said.index("backup -o '/b/backup.tar.gz'"))
                self.assertLess(said.index("backup.tar.gz"), said.index(starts))

    def test_a_file_without_a_number_has_none(self) -> None:
        for content, expected in (('{"format": 3}', 3), ('{"format": "deb"}', None), ("[1]", None), ("not JSON", None)):
            with self.subTest(content), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "file"
                path.write_text(content, encoding="utf-8")
                self.assertEqual(expected, product_program.number(path))


GH = """#!/bin/bash
# As gh: `release view` runs its filter on the release's files, `release edit` publishes. Anything else is refused.
case "$*" in
  "release view v1 --repo o/r --json assets --jq "*) [ -e "$STUB/down" ] && exit 1; jq -r "${@: -1}" "$STUB/release.json" ;;
  "release edit v1 --repo o/r --draft=false") touch "$STUB/published" ;;
  *) echo "gh $*: not expected" >&2; exit 2 ;;
esac
"""
STEM, NOTES = {"name": "stem.deb", "digest": "sha256:aa"}, {"name": "notes.txt", "digest": "sha256:bb"}
TESTED = "notes.txt sha256:bb\nstem.deb sha256:aa"


class UpdateFromSettings(unittest.TestCase):
    def update(self, product: windows.Product, updating: list[bool], after: str) -> tuple[list[bool], list[dict[str, str]]]:
        """Runs the update from Settings; returns whether it passed, and what the browser was asked.

        The new version answers at once. After the last look in `updating`, the updater is gone and `after` runs.
        """
        run = mock.MagicMock(spec=windows.Acceptance, usernames={}, password="", browser_dir=Path(),
                             packages={product.name: (Path(), Path())}, versions={product.name: ("1.0.0", "1.0.1")})
        run.browser = lambda *args, **request: windows.Acceptance.browser(run, *args, **request)
        left = list(updating)
        run.updating.side_effect = lambda _: left.pop(0) if left else False
        run.version.side_effect = lambda _: "1.0.1" if left else after
        answer = subprocess.CompletedProcess([], 0, '{"ok": true}', "")
        with (mock.patch("windows.subprocess.run", return_value=answer) as started, mock.patch("windows.shutil.rmtree"),
              mock.patch("windows.time.sleep")):
            windows.Acceptance.update_itself(run, product, Path(), "Settings")
        passed = [call.args[0] for call in run.check.call_args_list if "updates itself" in call.args[1]]
        return passed, [json.loads(call.kwargs["input"]) for call in started.call_args_list if "input" in call.kwargs]

    def test_the_browser_is_told_whose_controls_to_press(self) -> None:
        source = (ROOT / "scripts/release-acceptance/browser.ts").read_text(encoding="utf-8")
        table = source[source.index("const UPDATE_STEPS"):source.index("async function installUpdate")]
        known = set(re.findall(r"^  (\w+): \{$", table, re.MULTILINE))
        self.assertEqual({product.name for product in windows.PRODUCTS}, known)
        for product in windows.PRODUCTS:
            with self.subTest(product.name):
                _, sent = self.update(product, [True], "1.0.1")
                self.assertEqual([("update", product.name)], [(request["mode"], request["product"]) for request in sent])

    def test_linux_and_macos_tell_it_too(self) -> None:
        answer = subprocess.CompletedProcess([], 0, '{"ok": true}', "")
        for script, releases, versions in ((linux, "/releases", ("1.0.0", "1.0.1", "0.9.0")), (macos, Path(), ("1.0.0", "1.0.1"))):
            for product in script.PRODUCTS:
                with self.subTest(f"{script.__name__}: {product.name}"):
                    run = mock.MagicMock(spec=script.Acceptance, usernames={}, password="", browser_dir=Path(), work=Path(), distro="ubuntu",
                                         host="localhost", packages={product.name: (Path(), Path())}, versions={product.name: versions})
                    run.name = "accept-ubuntu"
                    run.browser = lambda *args, run=run, script=script, **request: script.Acceptance.browser(run, *args, **request)
                    run.version.return_value, run.sh.return_value.stdout = "1.0.1", "inactive"
                    if script is macos:
                        run.updating.return_value = False
                    with mock.patch(f"{script.__name__}.subprocess.run", return_value=answer) as started, mock.patch("common.time.sleep"):
                        script.Acceptance.press_install(run, product, releases)
                    sent = [json.loads(call.kwargs["input"]) for call in started.call_args_list if "input" in call.kwargs]
                    self.assertEqual([("update", product.name)], [(request["mode"], request["product"]) for request in sent])
                    self.assertTrue(all(call.args[0] for call in run.check.call_args_list))

    def test_the_updater_has_the_last_word(self) -> None:
        for why, updating, after, passed in (
            ("the new version stays", [True, True], "1.0.1", True),
            ("the updater undoes it", [True, True], "1.0.0", False),
            ("another process undoes it after a gap", [True, False, True], "1.0.0", False),
            ("another process undoes it after 10 seconds", [True, *[False] * 10, True], "1.0.0", False),
            ("the updater never ends", [True] * 400, "1.0.1", False),
        ):
            with self.subTest(why):
                self.assertEqual([passed], self.update(windows.PRODUCTS[0], updating, after)[0])


class RenamedProvenance(unittest.TestCase):
    """The updaters of releases before roots 0.77 look for the provenance under its old name."""

    OLD, NEW = "stem-slsa-provenance.intoto.jsonl", "stem-provenance.intoto.jsonl"

    def test_only_the_first_release_with_the_new_name_is_installed_by_hand(self) -> None:
        for old, new, manual in (([self.OLD], [self.OLD], False), ([self.OLD], [self.NEW], True), ([self.NEW], [self.NEW], False),
                                 ([self.NEW], [self.OLD], False), ([self.OLD], [self.OLD, self.NEW], False), ([self.OLD], [], False),
                                 ([], [self.NEW], False), ([self.OLD], ["seed-provenance.intoto.jsonl"], False)):
            with self.subTest(old=old, new=new), tempfile.TemporaryDirectory() as folder:
                for name, tag, files in (("previous", "v0.55.0", old), ("latest", "v0.56.0", new), ("older", "v0.54.0", [])):
                    (Path(folder) / name).write_text(tag + "\n", encoding="utf-8")
                    (Path(folder) / tag).mkdir()
                    for file in files:
                        (Path(folder) / tag / file).touch()
                self.assertEqual(manual, by_hand(Path(folder)))

    def test_a_release_has_the_name_its_updater_looks_for(self) -> None:
        for repo, roots, files, right in (
            ("stem", "v0.76.1", {self.OLD}, True), ("stem", "v0.76.1", {self.NEW}, False), ("stem", "v0.77.0", {self.NEW, "a.deb"}, True),
            ("stem", "v0.77.0", {self.OLD}, False), ("stem", "v1.0.0", {self.OLD, self.NEW}, False), ("stem", "v0.100.0", {self.NEW}, True),
            ("stem", "v0.77.0", set(), False), ("niac-go", "v0.77.0", {"niac-provenance.intoto.jsonl"}, True),
            ("trellis", "v0.77.0", {"trellisd-provenance.intoto.jsonl"}, True), ("trellis", "v0.77.0", {"trellis-provenance.intoto.jsonl"}, False),
        ):
            with self.subTest(repo=repo, roots=roots, files=files):
                self.assertEqual(right, not fetch.misnamed(repo, f"\tgithub.com/MustardSeedNetworks/roots {roots}\n", files))
        self.assertTrue(fetch.misnamed("stem", "", {self.NEW}))

    def fetched(self, old: str, new: str, roots: str) -> bool | None:
        """Whether the gate then expects a refusal, or None if it stops at the names."""
        names, empty = {"v0.55.0": old, "v0.56.0": new, "v0.54.0": old}, hashlib.sha256().hexdigest()

        def download(_: str, tag: str, __: list[str], into: Path) -> None:
            into.mkdir()
            (into / names[tag]).touch()

        go_mod = subprocess.CompletedProcess([], 0, f"github.com/MustardSeedNetworks/roots {roots}\n", "")
        with (tempfile.TemporaryDirectory() as work, mock.patch("fetch.last_releases", return_value=("v0.55.0", "v0.56.0", "v0.54.0")),
              mock.patch("fetch.subprocess.run", return_value=go_mod), mock.patch("fetch.download", download),
              mock.patch("fetch.assets", lambda _, tag: f"{names[tag]} sha256:{empty}"), mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}),
              mock.patch("sys.argv", ["fetch.py", "--repo", "stem", "--into", work]), contextlib.redirect_stdout(io.StringIO())):
            return None if fetch.main() else by_hand(Path(work))

    def test_a_forgotten_rename_never_passes_as_a_refusal(self) -> None:
        for old, new, roots, expected in (
            (self.OLD, self.OLD, "v0.76.1", False), (self.OLD, self.NEW, "v0.77.0", True), (self.NEW, self.NEW, "v0.77.0", False),
            (self.OLD, self.OLD, "v0.77.0", None), (self.NEW, self.OLD, "v0.77.0", None),  # forgotten
            (self.OLD, self.NEW, "v0.76.1", None), (self.NEW, self.NEW, "v0.76.1", None),  # too early
        ):
            with self.subTest(old=old, new=new, roots=roots):
                self.assertIs(expected, self.fetched(old, new, roots))

    def test_a_refusal_must_leave_everything_as_it_was(self) -> None:
        said, failed = f"open {self.OLD}: no such file", '{"outcome":"failed"}'
        right = ((1, said), ("7", "7"), "0.54.0", "", failed)
        for why, place, value in (
            ("", 0, right[0]), ("it succeeded", 0, (0, said)), ("another reason", 0, (1, "no space left")), ("another process", 1, ("7", "8")),
            ("no process", 1, ("", "")), ("the new release runs", 2, "0.55.0"), ("nothing runs", 2, ""), ("a folder is left", 3, "/var/lib/.stem-update-A"),
            ("no status", 4, ""), ("another status", 4, '{"outcome":"updated"}'),
        ):
            with self.subTest(why), contextlib.redirect_stdout(io.StringIO()):
                run = report()
                run.turned_down("stem", *right[:place], value, *right[place + 1:])
                self.assertEqual(result(run, [])[0], int(bool(why)))

    def test_the_refusal_is_required_instead_of_the_updates(self) -> None:
        tags, versions = {"stem": ("v0.54.0", "v0.55.0", "v0.53.0")}, {"stem": ("0.54.0", "0.55.0")}
        stem = {module: [p for p in module.PRODUCTS if p.name == "stem"] for module in (linux, macos, windows)}
        for names in (linux.required("ubuntu", stem[linux], tags, True, True), macos.required(stem[macos], versions, True, True),
                      windows.required(stem[windows], versions, set(), True, True)):
            self.assertEqual(1, names.count("stem: 0.54.0 refuses 0.55.0, whose provenance has a new name, and is left as it was"))
            self.assertIn("stem: sign-in works after a refused update", names)
            self.assertFalse([name for name in names if "updates itself" in name or "undone" in name])


class Blocked(unittest.TestCase):
    """The rule that keeps Windows from starting the new release."""

    def test_a_program_is_known_by_its_headers_and_the_whole(self) -> None:
        program = bytearray(2048)
        struct.pack_into("<I", program, 0x3C, 128)  # where the PE header is
        struct.pack_into("<H", program, 152, 0x20B)  # 64-bit
        struct.pack_into("<I", program, 152 + 60, 1024)  # the headers' size
        first = windows.program_hashes(bytes(program))
        self.assertEqual([40, 64, 40, 64], [len(digest) for digest in first])
        for why, place, same in (("checksum", 152 + 64, [True] * 4), ("place of a signature", 152 + 144, [True] * 4),
                                 ("headers", 1000, [False] * 4), ("code", 1500, [False, False, True, True])):
            with self.subTest(why):
                changed = bytearray(program)
                changed[place] = 1
                self.assertEqual(same, [one == other for one, other in zip(first, windows.program_hashes(bytes(changed)), strict=True)])

    def test_the_rule_is_for_programs_and_not_for_drivers(self) -> None:
        scenario = '<SigningScenario Value="{}"><ProductSigners><FileRulesRef><FileRuleRef RuleID="{}" /></FileRulesRef></ProductSigners></SigningScenario>'
        allow = f'<P><FileRules><Allow ID="A" /></FileRules><S>{scenario.format(131, "D")}{scenario.format(12, "A")}</S></P>'
        policy = ElementTree.fromstring(windows.deny(allow, ["AB", "CD"]))
        self.assertEqual(["AB", "CD"], [rule.get("Hash") for rule in policy.iter("Deny")])
        rules = {s.get("Value"): [ref.get("RuleID") for ref in s.iter("FileRuleRef")] for s in policy.iter("SigningScenario")}
        self.assertEqual({"131": ["D"], "12": ["A", *(rule.get("ID") for rule in policy.iter("Deny"))]}, rules)


class Publish(unittest.TestCase):
    """publish-tested-release's script, with a gh that accepts only the two commands it should give."""

    def publish(self, tested: str, *files: dict[str, str], down: bool = False) -> bool:
        with tempfile.TemporaryDirectory() as work:
            stub = Path(work)
            (stub / "gh").write_text(GH)
            (stub / "gh").chmod(0o755)
            (stub / "release.json").write_text(json.dumps({"assets": files}))
            if down:
                (stub / "down").touch()
            env = {**os.environ, "PATH": f"{work}:{os.environ['PATH']}", "STUB": work, "TAG": "v1", "GITHUB_REPOSITORY": "o/r", "TESTED": tested}
            run = subprocess.run([str(ROOT / ".github/actions/publish-tested-release/publish.sh")], env=env, capture_output=True, text=True, check=False)
            published = (stub / "published").exists()
            self.assertNotIn("not expected", run.stderr)
            self.assertEqual(run.returncode == 0, published, run.stderr)
            return published

    def test_the_tested_files_are_published(self) -> None:
        self.assertTrue(self.publish(TESTED, STEM, NOTES))

    def test_anything_else_stays_a_draft(self) -> None:
        for why, tested, files in (
            ("no list", "", (STEM, NOTES)),
            ("a blank list", " \r\n ", (STEM, NOTES)),
            ("a blank list and no files", "", ()),
            ("a file added after the test", TESTED, (STEM, NOTES, {"name": "more.deb", "digest": "sha256:cc"})),
            ("a file removed after the test", TESTED, (STEM,)),
            ("a file replaced after the test", TESTED, ({**STEM, "digest": "sha256:cc"}, NOTES)),
            ("a file renamed after the test", TESTED, ({**STEM, "name": "other.deb"}, NOTES)),
            ("a file without a digest", TESTED, ({"name": "stem.deb"}, NOTES)),
            ("CRLF", TESTED.replace("\n", "\r\n"), (STEM, NOTES)),
            ("a trailing space", TESTED + " ", (STEM, NOTES)),
        ):
            with self.subTest(why):
                self.assertFalse(self.publish(tested, *files))

    def test_an_unreadable_release_stays_a_draft(self) -> None:
        self.assertFalse(self.publish(TESTED, STEM, NOTES, down=True))


if __name__ == "__main__":
    unittest.main()
