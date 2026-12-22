#!/usr/bin/env python3
"""release-page.py — write a tag's GitHub release page from its changelog.

goreleaser fills a page with a bare commit list, so what breaks and what to do
before upgrading was only in CHANGELOG.md (G-74). The page is instead:

  1. "Before you upgrade": the docs/upgrade-notes/*.md files added or changed
     since the previous tag. A PR whose change needs an operator to act adds
     one. Nothing needs clearing after a release.
  2. release-please's section for the version, breaking changes first.

Exits 1, printing no page, when the version has no section or a breaking
commit is not shown. Run by the release-page action in a clone of the tag:
  python3 release-page.py v1.2.3 > page.md
"""

from __future__ import annotations

import contextlib
import importlib.util
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("notes", HERE / "repo-checks" / "check-release-notes.py")
assert spec is not None and spec.loader is not None
notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notes)

UPGRADE_NOTES = "docs/upgrade-notes"


def upgrade_notes(previous: str, tag: str) -> str:
    """The upgrade notes this version brings, one after another."""
    if not previous:
        return ""
    changed = notes.run(
        "git", "diff", "--name-only", "--diff-filter=AMR", previous, tag, "--", f"{UPGRADE_NOTES}/*.md"
    ).splitlines()
    names = sorted(name for name in changed if Path(name).name != "README.md")
    return "\n\n".join(notes.run("git", "show", f"{tag}:{name}") for name in names)


def page(tag: str) -> str | None:
    known = notes.tags()
    if tag not in known:
        print(f"::error::unknown tag {tag}")
        return None
    older = known[known.index(tag) + 1 :]
    previous = older[0] if older else ""
    section = notes.section_for(tag.removeprefix("v"), notes.run("git", "show", f"{tag}:CHANGELOG.md"))
    if section is None:
        print(f"::error::{tag} has no section in CHANGELOG.md")
        return None
    if unshown := notes.breaking_not_shown(previous, tag, section):
        notes.report_breaking(unshown, f"{tag}'s changelog entry")
        return None

    # The page already has the version as its title; keep the compare link.
    heading, _, body = section.partition("\n")
    parts = [re.sub(r"\n{3,}", "\n\n", body).strip()]
    if before := upgrade_notes(previous, tag):
        parts.insert(0, f"## Before you upgrade\n\n{before}")
    if link := re.search(r"\]\((https://[^)]+/compare/[^)]+)\)", heading):
        parts.append(f"**All changes:** {link.group(1)}")
    return "\n\n".join(parts) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: release-page.py TAG", file=sys.stderr)
        return 2
    with contextlib.redirect_stdout(sys.stderr):
        text = page(argv[0])
    if text is None:
        return 1
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
