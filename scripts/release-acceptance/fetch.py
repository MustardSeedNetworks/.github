#!/usr/bin/env python3
"""Fetches a release that is still a draft, and those it is updated from, for the gate.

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

from common import FIRST, NEW_PROVENANCE, OLD_PROVENANCE, download, last_releases

# The installers a gate runs, with everything the products check them by. It does
# not install the release's other files: the packages for arm64 on Linux and
# Windows, the .tar.gz archives and the SBOMs. Those are only listed.
LINUX = ["*_amd64.deb*", "*_all.deb*", "*.x86_64.rpm*", "*.noarch.rpm*", "checksums.txt*"]
PATTERNS = [*LINUX, "*-darwin-arm64.pkg*", "*-windows-amd64.msi*",
            "*-windows-amd64.zip*",  # what an updater without .msi support installs
            "*-provenance.intoto.jsonl*"]  # the old name, <product>-slsa-provenance, and the new one


def assets(repo: str, tag: str) -> str:
    """The release's files with their digests, one a line."""
    listed = subprocess.run(["gh", "release", "view", tag, "-R", f"MustardSeedNetworks/{repo}", "--json", "assets",
                             "--jq", '[.assets[] | "\\(.name) \\(.digest)"] | sort | .[]'], check=True, capture_output=True, text=True).stdout.strip()
    if not listed or not all(re.fullmatch(r"\S+ sha256:[0-9a-f]{64}", line) for line in listed.splitlines()):
        raise SystemExit(f"::error::{repo} {tag} has no files, or one without a digest:\n{listed}")
    return listed


def misnamed(repo: str, go_mod: str, files: set[str]) -> str:
    """What is wrong with the name of the release's provenance: the updater built into it looks for one name, and so does the release after it."""
    roots = re.search(r"MustardSeedNetworks/roots v(\d+)\.(\d+)", go_mod)
    if not roots:
        return "its go.mod names no version of roots"
    product = {"niac-go": "niac", "trellis": "trellisd"}.get(repo, repo)
    names = [product + OLD_PROVENANCE, product + NEW_PROVENANCE]
    if (int(roots[1]), int(roots[2])) >= (0, 77):
        names.reverse()
    wanted, other = names
    found = sorted(name for name in files if name.endswith(".intoto.jsonl"))
    return "" if found == [wanted] else f"with roots {roots[1]}.{roots[2]} its provenance must be {wanted}, and not {other}; it has {', '.join(found) or 'none'}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", help="the release to test (default: the latest one published)")
    parser.add_argument("--into", type=Path, required=True)
    args = parser.parse_args()
    previous, new, *older = last_releases(args.repo, args.tag, before=2)
    listed = {tag: assets(args.repo, tag) for tag in (previous, *older, new)}
    go_mod = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw", f"repos/MustardSeedNetworks/{args.repo}/contents/go.mod?ref={new}"],
                            check=True, capture_output=True, text=True).stdout
    if wrong := misnamed(args.repo, go_mod, {line.split(" ")[0] for line in listed[new].splitlines()}):
        print(f"::error::{args.repo} {new}: {wrong}")
        return 1
    # Only the Linux run starts from the older ones, all three from the first.
    for tag, patterns in ((previous, PATTERNS), *((tag, PATTERNS if tag == FIRST else LINUX) for tag in older), (new, PATTERNS)):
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
    for name, tag in (("previous", previous), ("latest", new), ("older", "\n".join(older))):
        (args.into / name).write_text(tag + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
