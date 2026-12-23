#!/usr/bin/env python3
"""Fetches a release that is still a draft, and the two before it, for the gate.

    fetch.py --repo stem --tag v0.55.0 --into DIR

DIR becomes a directory of releases, as `update --source` takes one, and what the
acceptance scripts read with --releases. Needs a gh signed in with write access
to the repository: GitHub shows a draft to nobody else.

As the output `assets` it gives GitHub Actions the release's files, each with its
digest. The action publish-tested-release publishes only that list.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

from common import download, last_releases

# The installers a gate runs, with everything the products check them by. It does
# not install the release's other files: the packages for arm64 on Linux and
# Windows, the .tar.gz archives and the SBOMs. Those are only listed.
LINUX = ["*_amd64.deb*", "*_all.deb*", "*.x86_64.rpm*", "*.noarch.rpm*", "checksums.txt*"]
PATTERNS = [*LINUX, "*-darwin-arm64.pkg*", "*-windows-amd64.msi*",
            "*-windows-amd64.zip*",  # what an updater without .msi support installs
            "*-slsa-provenance*"]


def assets(repo: str, tag: str) -> str:
    """The release's files with their digests, one a line."""
    listed = subprocess.run(["gh", "release", "view", tag, "-R", f"MustardSeedNetworks/{repo}", "--json", "assets",
                             "--jq", '[.assets[] | "\\(.name) \\(.digest)"] | sort | .[]'], check=True, capture_output=True, text=True).stdout.strip()
    if not listed or not all(re.fullmatch(r"\S+ sha256:[0-9a-f]{64}", line) for line in listed.splitlines()):
        raise SystemExit(f"::error::{repo} {tag} has no files, or one without a digest:\n{listed}")
    return listed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", help="the release to test (default: the latest one published)")
    parser.add_argument("--into", type=Path, required=True)
    args = parser.parse_args()
    previous, new, older = last_releases(args.repo, args.tag, before=2)
    listed = {tag: assets(args.repo, tag) for tag in (previous, older, new)}
    # Only the Linux run starts from the older one.
    for tag, patterns in ((previous, PATTERNS), (older, LINUX), (new, PATTERNS)):
        download(args.repo, tag, patterns, args.into / tag)
        print(tag, *sorted(path.name for path in (args.into / tag).iterdir()), sep="\n  ")
        digests = dict(line.split(" ") for line in listed[tag].splitlines())
        changed = [path.name for path in (args.into / tag).iterdir()
                   if digests.get(path.name) != "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()]
        if changed:
            print(f"::error::not the files GitHub lists for {tag}:", *sorted(changed))
            return 1
    print("not installed by the gate:", *sorted(digests.keys() - {path.name for path in (args.into / new).iterdir()}), sep="\n  ")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print("assets<<END-OF-ASSETS", listed[new], "END-OF-ASSETS", sep="\n", file=out)
    for name, tag in (("previous", previous), ("latest", new), ("older", older)):
        (args.into / name).write_text(tag + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
