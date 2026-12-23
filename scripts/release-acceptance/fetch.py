#!/usr/bin/env python3
"""Fetches a release that is still a draft, and the release before it, for the gate.

    fetch.py --repo stem --tag v0.55.0 --into DIR

DIR becomes a directory of releases, as `update --source` takes one, and what the
acceptance scripts read with --releases. Needs a gh signed in with write access
to the repository: GitHub shows a draft to nobody else.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from common import download, last_two_releases

# The installers a gate runs, with everything the products check them by.
PATTERNS = ["*_amd64.deb*", "*_all.deb*", "*.x86_64.rpm*", "*.noarch.rpm*", "*-darwin-arm64.pkg*", "*-windows-amd64.msi*",
            "*-windows-amd64.zip*",  # what an updater without .msi support installs
            "checksums.txt*", "*-slsa-provenance*"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", help="the release to test (default: the latest one published)")
    parser.add_argument("--into", type=Path, required=True)
    args = parser.parse_args()
    old, new = last_two_releases(args.repo, args.tag)
    for tag in (old, new):
        download(args.repo, tag, PATTERNS, args.into / tag)
        print(tag, *sorted(path.name for path in (args.into / tag).iterdir()), sep="\n  ")
    (args.into / "latest").write_text(new + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
