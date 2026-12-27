#!/usr/bin/env python3
"""Fail on a Go test that skips itself and has no job that runs it.

A test that needs root, a device or another system skips itself, and that looks
like a pass. If every job lacks what it needs, it runs nowhere and nobody
notices. scripts/skipped-tests.txt says where each such test does run:

    # package      test                          job
    ./cmd/seed     TestSetupAsRoot               iperf3
    ./internal/x   TestTable/as_another_user     iperf3
    ./internal/y   TestNeedsTheVendorCard        none: no runner has the card
    ./internal/z   *                             none: the package drives real radios

A job pipes its tests through the check, which prints them as `go test -v` does,
or names the files that `go test -json` wrote:

    go test -json ./... | ./scripts/shared-check.sh skipped-tests -- --job backend

A plain sh forgets the exit code before a pipe. Where one runs the command, this
tells the check of a `go test` that ended without a word:

    { go test -json ./... || echo '{"Action":"fail","Package":"go test"}'; } | …

It is red for a test that skipped and is not listed, for a listed test that did
not pass in the job its line names, and for a line that names a job no workflow
gives to this check. A failed test is red here too, so a pipe cannot hide it, and so is a package that
started and never ended.

Not covered: tests behind a build tag that no job sets, Vitest and Playwright.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path

LIST = Path("scripts/skipped-tests.txt")
NAMED_JOB = re.compile(r"\bskipped-tests\s+--\s[^\n|;&]*?--job[ =]([\w.-]+)")

Test = tuple[str, str]


def read_list(path: Path) -> tuple[dict[Test, list[str]], list[str]]:
    """The jobs each listed test runs in, none for a test that runs nowhere."""
    jobs: dict[Test, list[str]] = {}
    nowhere: set[Test] = set()
    wrong: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        fields = line.split(maxsplit=2)
        if not fields or fields[0].startswith("#"):
            continue
        where = f"{path}:{number}"
        if len(fields) != 3:
            wrong.append(f"{where}: a line needs a package, a test and a job")
            continue
        package, test, job = fields
        named = jobs.setdefault((package, test), [])
        if re.match(r"none\b", job):
            nowhere.add((package, test))
            if not re.fullmatch(r"none: *\S.*", job):
                wrong.append(f"{where}: `none` needs its reason, as in `none: no runner has the card`")
        elif test == "*":
            wrong.append(f"{where}: a whole package can only be `none:` with a reason")
        elif len(job.split()) != 1:
            wrong.append(f"{where}: one line names one job")
        else:
            named.append(job)
    wrong += [f"{path}: {test} is both `none` and in a job" for package, test in sorted(nowhere) if jobs[package, test]]
    return jobs, wrong


def module_of(root: Path) -> str:
    found = re.search(r"^module\s+(\S+)", (root / "go.mod").read_text(encoding="utf-8"), re.M)
    if not found:
        sys.exit("go.mod names no module")
    return found.group(1)


def read_events(lines: Iterable[str], module: str, echo: bool) -> tuple[dict[Test, set[str]], list[str]]:
    """What became of each test, and what failed."""
    results: dict[Test, set[str]] = {}
    failed: list[str] = []
    running: set[str] = set()
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            event = None
        if not isinstance(event, dict):
            if echo:
                sys.stdout.write(line)
            continue
        action, test = event.get("Action"), event.get("Test")
        if echo and "Output" in event:
            sys.stdout.write(event["Output"])
        package = event.get("Package") or event.get("ImportPath", "")
        if package == module:
            package = "."
        elif package.startswith(module + "/"):
            package = "./" + package.removeprefix(module + "/")
        if action == "start":
            running.add(package)
        elif not test and action in ("pass", "skip", "fail"):
            running.discard(package)
        if action in ("fail", "build-fail"):
            failed.append(f"{package} {test or ''}".rstrip())
        if test and action in ("pass", "skip", "fail"):
            results.setdefault((package, test), set()).add(action)
    failed += [f"{package} was cut off, so it" for package in sorted(running)]
    return results, failed


def jobs_with_the_check(root: Path) -> set[str]:
    return {
        job
        for path in (root / ".github/workflows").glob("*.y*ml")
        for job in NAMED_JOB.findall(path.read_text(encoding="utf-8"))
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--job", required=True, help="the name the list gives this job")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("events", nargs="*", type=Path, help="files of `go test -json`; standard input when none")
    args = parser.parse_args()

    # Windows would read and write its own code page.
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8", errors="replace")

    listed, problems = read_list(args.root / LIST)
    known = jobs_with_the_check(args.root)
    problems += [
        f"{package} {test}: no workflow gives the job {job} to this check, so nobody would see it skip there"
        for (package, test), jobs in listed.items()
        for job in jobs
        if job not in known
    ]

    module = module_of(args.root)
    results: dict[Test, set[str]] = {}
    failed: list[str] = []
    for source in args.events or [None]:
        if source is None:
            found, broken = read_events(sys.stdin, module, echo=True)
        else:
            with source.open(encoding="utf-8", errors="replace") as lines:
                found, broken = read_events(lines, module, echo=False)
        failed += broken
        for name, actions in found.items():
            results.setdefault(name, set()).update(actions)
    if not results:
        problems.append("no test result was read; the tests have to run with -json")
    problems += [f"{name} failed" for name in failed]

    for (package, test), actions in sorted(results.items()):
        if actions == {"skip"} and (package, test) not in listed and (package, "*") not in listed:
            problems.append(f"{package} {test} skipped itself; name the job that runs it in {LIST}")
    for (package, test), jobs in listed.items():
        actions = results.get((package, test), set())
        if args.job in jobs and not actions & {"pass", "fail"}:
            state = "skipped itself" if actions else "did not run"
            problems.append(f"{package} {test} {state} in {args.job}, the job that has to run it")

    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        skipped = sum(actions == {"skip"} for actions in results.values())
        print(f"✓ skipped-tests: {len(results)} results, {skipped} skipped, each with its job or reason")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
