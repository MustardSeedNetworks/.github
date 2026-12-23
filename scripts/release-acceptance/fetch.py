#!/usr/bin/env python3
"""Fetches a release that is still a draft, and the release before it, for the gate.

    fetch.py --repo stem --tag v0.55.0 --into DIR

DIR becomes a directory of releases, as `update --source` takes one, and what the
acceptance scripts read with --releases. Needs a gh signed in with write access
to the repository: GitHub shows a draft to nobody else.

As the output `assets` it gives GitHub Actions the SHA-256 of what this prints:

    gh release view TAG --json assets --jq '[.assets[] | .name + " " + .digest] | sort | .[]'

The workflow that publishes compares it, so what goes out is what was tested.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

from common import download, last_two_releases

# The installers a gate runs, with everything the products check them by.
PATTERNS = ["*_amd64.deb*", "*_all.deb*", "*.x86_64.rpm*", "*.noarch.rpm*", "*-darwin-arm64.pkg*", "*-windows-amd64.msi*",
            "*-windows-amd64.zip*",  # what an updater without .msi support installs
            "checksums.txt*", "*-slsa-provenance*"]


def assets(repo: str, tag: str) -> str:
    """The release's files with their digests, one a line."""
    return subprocess.run(["gh", "release", "view", tag, "-R", f"MustardSeedNetworks/{repo}", "--json", "assets",
                           "--jq", '[.assets[] | .name + " " + .digest] | sort | .[]'], check=True, capture_output=True, text=True).stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", help="the release to test (default: the latest one published)")
    parser.add_argument("--into", type=Path, required=True)
    args = parser.parse_args()
    old, new = last_two_releases(args.repo, args.tag)
    tested = assets(args.repo, new)
    for tag in (old, new):
        download(args.repo, tag, PATTERNS, args.into / tag)
        print(tag, *sorted(path.name for path in (args.into / tag).iterdir()), sep="\n  ")
    digests = dict(line.split(" ") for line in tested.splitlines())
    changed = [path.name for path in (args.into / new).iterdir()
               if digests.get(path.name) != "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()]
    if changed:
        print("::error::not the files GitHub lists for the release:", *sorted(changed))
        return 1
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as out:
            print(f"assets={hashlib.sha256(tested.encode()).hexdigest()}", file=out)
    (args.into / "latest").write_text(new + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
