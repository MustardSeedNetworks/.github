#!/usr/bin/env python3
"""The Playwright npm packages and the E2E container image move together.

The E2E container ships the browser binaries one Playwright release expects,
and the shared ci-e2e workflow refuses a mismatch before any test runs. That
refusal only fires where E2E runs: in the merge queue, and on a PR carrying
`full-ci`. A Renovate group commit that bumped `@playwright/test` without the
image (stem#2259, d9f0f211) passed light PR CI, entered the queue, and failed
every E2E shard there and every PR stacked behind it; stem#2063, niac-go#3080
and trellis#1029 did the same about 200 times each (support plan G-25).

This reads the same two facts from files, with no browser and no npm install,
so the mismatch fails on the PR: the version npm resolved for each Playwright
package in the lockfile, and the vX.Y.Z tag of every Playwright image a
workflow names. Run it from the root of the repository being checked.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

LOCKFILE = Path("ui") / "package-lock.json"
WORKFLOWS = Path(".github") / "workflows"
PACKAGES = ("@playwright/test", "playwright", "playwright-core")
IMAGE = re.compile(r"mcr\.microsoft\.com/playwright:v(\d+\.\d+\.\d+)")


def locked_versions(lockfile: Path) -> dict[str, str]:
    packages = json.loads(lockfile.read_text())["packages"]
    return {name: packages[f"node_modules/{name}"]["version"]
            for name in PACKAGES if f"node_modules/{name}" in packages}


def image_tags(workflows: Path) -> dict[str, set[str]]:
    tags: dict[str, set[str]] = {}
    for path in sorted(workflows.glob("*.y*ml")):
        for tag in IMAGE.findall(path.read_text()):
            tags.setdefault(tag, set()).add(path.name)
    return tags


def problems(root: Path) -> list[str]:
    lockfile = root / LOCKFILE
    if not lockfile.exists():
        return []
    locked = locked_versions(lockfile)
    tags = image_tags(root / WORKFLOWS)
    if not locked and not tags:
        return []
    found = []
    if not tags:
        found.append(f"{LOCKFILE} locks Playwright but no workflow names a "
                     "mcr.microsoft.com/playwright:vX.Y.Z image")
    if len(tags) > 1:
        where = "; ".join(f"v{t} in {', '.join(sorted(f))}" for t, f in sorted(tags.items()))
        found.append(f"workflows name more than one Playwright image: {where}")
    for name, version in sorted(locked.items()):
        for tag, files in sorted(tags.items()):
            if version != tag:
                found.append(f"{name} {version} (in {LOCKFILE}) does not match the "
                             f"container image v{tag} (in {', '.join(sorted(files))}): "
                             "bump playwright-image together with @playwright/test")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path("."))
    found = problems(parser.parse_args().root)
    for problem in found:
        print(f"::error::{problem}")
    if found:
        return 1
    print("Playwright packages match the E2E container image")
    return 0


if __name__ == "__main__":
    sys.exit(main())
