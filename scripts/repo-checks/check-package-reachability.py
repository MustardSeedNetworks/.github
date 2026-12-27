#!/usr/bin/env python3
"""Fail when a package of this module is reachable from no program.

staticcheck's unused checks (U1000 and friends) cannot answer this. They find
unused identifiers within a package that is being compiled; a package nobody
imports still looks fully used from inside its own tests. That gap is not
theoretical: stem carried 2,800 lines across two packages that no program
reached, past a weekly dead-code job that reported success every time.

Every package counts, not just the ones under internal/: trellis keeps most of
its library code in core/ and roots in pkg/.

The imports come from the files themselves and not from `go list`, which only
sees the files of one system and one set of build tags. A package wired only
under //go:build linux, or a helper only an //go:build integration test uses,
would look dead on a developer's Mac.

Two kinds of packages are no finding:
  - a test helper: its name ends in "test", a test file of another package
    imports it, and no program file does
  - a package that has only test files: nothing can import it

Run from the root of the module. Packages that were unreachable when a repo
adopted this gate are in its scripts/package-reachability-baseline.txt, each
with a note. They are debt, not permission: the list may shrink and must not
grow.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath

BASELINE = Path(os.environ.get("BASELINE_FILE", "scripts/package-reachability-baseline.txt"))

SKIP = re.compile(r"(?:\s|;|//[^\n]*|/\*.*?\*/)+", re.DOTALL)
PACKAGE = re.compile(r"package\s+(\w+)")
IMPORT = re.compile(r"import\b")
SPEC = re.compile(r"(?:[\w.]+\s*)?(?:\"([^\"\n]+)\"|`([^`]+)`)")


def header(text: str) -> tuple[str, list[str]]:
    """The package name and the imports of a Go file, which come before all else."""

    pos = 0

    def take(pattern: re.Pattern[str]) -> re.Match[str] | None:
        nonlocal pos
        if gap := SKIP.match(text, pos):
            pos = gap.end()
        if found := pattern.match(text, pos):
            pos = found.end()
        return found

    package = take(PACKAGE)
    if not package:
        return "", []
    imports = []
    while take(IMPORT):
        group = take(re.compile(r"\("))
        while spec := take(SPEC):
            imports.append(spec[1] or spec[2])
            if not group:
                break
        if group:
            take(re.compile(r"\)"))
    return package[1], imports


def go_files() -> list[PurePosixPath]:
    """The module's Go files, without the ones the go command passes over."""

    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\0")
    paths = {PurePosixPath(name) for name in listed if name}
    nested = {path.parent for path in paths if path.name == "go.mod"} - {PurePosixPath(".")}
    return sorted(
        path
        for path in paths
        if path.suffix == ".go"
        and not any(part.startswith(("_", ".")) or part in ("testdata", "vendor") for part in path.parts)
        and not nested.intersection(path.parents)
        and Path(path).is_file()
    )


def unreachable(module: str) -> tuple[set[str], set[str]]:
    """The packages no program reaches, and the test helpers among them."""

    libraries: set[str] = set()
    by_program: dict[str, set[str]] = defaultdict(set)
    by_test: dict[str, set[str]] = defaultdict(set)
    uses: dict[str, set[str]] = defaultdict(set)
    reached: set[str] = set()
    for path in go_files():
        name, imports = header(Path(path).read_text(encoding="utf-8"))
        own = path.parent.as_posix()
        local = {
            "." if item == module else item.removeprefix(f"{module}/")
            for item in imports
            if item == module or item.startswith(f"{module}/")
        } - {own}
        is_test = path.name.endswith("_test.go")
        for item in local:
            (by_test if is_test else by_program)[item].add(own)
        if is_test:
            continue
        if name == "main":
            reached |= local
        else:
            libraries.add(own)
            uses[own] |= local

    pending = list(reached)
    while pending:
        fresh = uses[pending.pop()] - reached
        reached |= fresh
        pending.extend(fresh)

    lost = libraries - reached
    helpers = {
        package
        for package in lost
        if package.endswith("test") and by_test[package] and not by_program[package]
    }
    return lost, helpers


def baselined() -> set[str]:
    if not BASELINE.is_file():
        return set()
    lines = BASELINE.read_text(encoding="utf-8").splitlines()
    return {line.split()[0] for line in lines if line.strip() and not line.lstrip().startswith("#")}


def main() -> int:
    module = re.search(r"^module\s+(\S+)", Path("go.mod").read_text(encoding="utf-8"), re.MULTILINE)
    if not module:
        print("::error::go.mod names no module")
        return 1
    lost, helpers = unreachable(module[1])
    known = baselined()
    new = sorted(lost - helpers - known)
    if not new:
        listed = len((lost - helpers) & known)
        print(f"✓ no new unreachable packages ({listed} baselined, {len(helpers)} test helpers)")
        return 0

    print(f"::error::{len(new)} package(s) are reachable from no program\n")
    for package in new:
        print(f"  {package}")
    print(f"""
No program can reach these, so they are not in anything shipped. Wire them up
or delete them. A helper that only tests import needs a name that ends in
"test", and no program file may import it.
{BASELINE} holds what was there before this gate and may not grow.

Before deleting: check for consumers Go tooling cannot see. A frontend
importing a directory inside a Go package is invisible to go build, and
stem's locales sat inside a dead package for exactly that reason.""")
    return 1


if __name__ == "__main__":
    sys.exit(main())
