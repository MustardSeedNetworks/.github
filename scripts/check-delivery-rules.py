#!/usr/bin/env python3
"""check-delivery-rules.py — hold a pull request to the delivery rules (G-75).

Agreed with the owner on 2026-12-22 (DELIVERY.md in msn-plans):

1. At most 3 open pull requests of ours per repo. A new one fails while 3 older
   ones are open; an older one never fails because a newer one was opened. Bot
   PRs, which include release PRs, do not count. PRs from before the rules do.
   The labels `security` and `data-loss` exempt.
2. Over 400 changed lines warns. Over 1,500 fails without a line that says why:
       Size: <reason>
   Generated files, locks, screenshots and golden files do not count.
3. A change to a file in policy/sensitive-paths/<repo>.txt needs a line naming
   who else read it:
       Second reader: <who>, verdict: merge
   That is a statement, not proof: every session uses the owner's account, so
   the only name this can refuse is the account's own. A file where only the
   version of our own shared CI pins changed needs no reader, if each new pin
   is the commit of the release it names, and that release is newer. Other actions' pins do need one;
   Renovate, a bot, normally moves them.

The PR is read from GitHub rather than from the event, so re-running the job
sees a new label or a PR that has closed since. Its text is only ever matched
as data. The lists come with this script, so a PR cannot change its own.

Usage: check-delivery-rules.py OWNER/REPO NUMBER   (needs gh and GH_TOKEN)
"""

from __future__ import annotations

import fnmatch
import functools
import itertools
import json
import re
import subprocess
import sys
from pathlib import Path

MAX_OPEN = 3
WARN_LINES = 400
MAX_LINES = 1500
# PRs opened before the rules applied (midnight in Denver) are left alone.
RULES_START = "2026-12-23T07:00:00Z"
EXEMPT_LABELS = {"security", "data-loss"}

LISTS = Path(__file__).resolve().parent.parent / "policy" / "sensitive-paths"

# `*` also matches `/`.
NOT_COUNTED = (
    "*.lock", "*.sum", "*package-lock.json",
    "*.png", "*.jpg", "*.gif", "*.webp", "*.svg", "*.pcap", "*.pcapng", "*.snap",
    "*/generated/*", "*/gen/*", "*.gen.*", "*_generated.*", "*.pb.go", "*_pb.ts", "*openapi.yaml", "*openapi.json",
    "*/testdata/*", "*/golden/*", "*.golden", "*__screenshots__*", "*__snapshots__*",
)  # fmt: skip
TESTS = ("*_test.go", "*.test.ts", "*.test.tsx", "*.spec.ts", "*.stories.tsx")

SIZE = re.compile(r"^size:[ \t]*(\S.*)$", re.IGNORECASE | re.MULTILINE)
SECOND_READER = re.compile(r"^second reader:[ \t]*(\S.*?),[ \t]*verdict:[ \t]*merge\.?[ \t]*\r?$", re.IGNORECASE | re.MULTILINE)
SHARED_PIN = re.compile(
    r"(?P<line> *(?:- )?uses: MustardSeedNetworks/\.github/[\w./-]+)@(?P<sha>[0-9a-f]{40}) # v(?P<version>[0-9]+\.[0-9]+\.[0-9]+)"
)
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
SELF = {"me", "myself", "self", "author", "the author"}


def matches(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def not_counted(path: str) -> bool:
    return matches(f"/{path}", NOT_COUNTED)


@functools.cache
def release_commit(version: str) -> str:
    path = f"repos/MustardSeedNetworks/.github/commits/tags/{version}"
    return subprocess.run(("gh", "api", path, "--jq", ".sha"), capture_output=True, text=True, check=False).stdout.strip()


def is_newer_pin(old: str, new: str) -> bool:
    before, after = SHARED_PIN.fullmatch(old), SHARED_PIN.fullmatch(new)
    if not before or not after or before["line"] != after["line"]:
        return False
    was, now = ([int(part) for part in pin["version"].split(".")] for pin in (before, after))
    return now > was and release_commit(f"v{after['version']}") == after["sha"]


def only_moves_shared_pins(file: dict) -> bool:
    # GitHub leaves the patch out when it is too large, and such a file needs a reader.
    # Not splitlines(): it also breaks on characters that would hide the rest of a line.
    lines = file.get("patch", "").split("\n")
    blocks = [(sign, [line[1:] for line in block]) for sign, block in itertools.groupby(lines, lambda line: line[:1])]
    if file.get("status") != "modified" or not any(sign == "-" for sign, _ in blocks):
        return False
    # Each removed block must be answered, right below it, by the same pins moved.
    for index, (sign, block) in enumerate(blocks):
        after = blocks[index + 1] if index + 1 < len(blocks) else ("", [])
        before = blocks[index - 1][0] if index else ""
        if sign == "+" and before != "-":
            return False
        if sign == "-" and (after[0] != "+" or len(after[1]) != len(block) or not all(map(is_newer_pin, block, after[1]))):
            return False
    return True


def is_ours(pull: dict) -> bool:
    # Release PRs come from a bot too. The branch name proves nothing: anyone can pick it.
    return pull["user"]["type"] != "Bot"


def sensitive_patterns(repo: str) -> list[str]:
    text = (LISTS / f"{repo.split('/')[-1]}.txt").read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line and not line.startswith("#")]


def check_open(pull: dict, open_pulls: list[dict]) -> list[str]:
    if EXEMPT_LABELS & {label["name"] for label in pull["labels"]}:
        return []
    older = [other for other in open_pulls if is_ours(other) and other["number"] < pull["number"]]
    if len(older) < MAX_OPEN:
        return []
    names = "\n".join(f"  #{other['number']} {other['title']}" for other in older)
    return [
        f"{len(older)} older pull requests are open; the limit is {MAX_OPEN} in all.\n{names}\n"
        "Merge or close enough of them, then re-run this job. A security or data-loss fix\n"
        "takes the label `security` or `data-loss` instead."
    ]


def check_size(body: str, files: list[dict]) -> tuple[list[str], list[str]]:
    lines = sum(f["changes"] for f in files if not not_counted(f["filename"]))
    if lines <= WARN_LINES:
        return [], []
    if lines <= MAX_LINES:
        return [], [f"{lines} changed lines; aim for under {WARN_LINES}."]
    if SIZE.search(body):
        return [], [f"{lines} changed lines, with a reason given."]
    return [
        f"{lines} changed lines, over {MAX_LINES}. Split the change, or add a line to the\n"
        "PR text saying why it is this big:  Size: <reason>"
    ], []


def check_reader(pull: dict, body: str, files: list[dict], patterns: list[str]) -> list[str]:
    touched = sorted(
        name
        for f in files
        if not only_moves_shared_pins(f)
        for name in {f["filename"], f.get("previous_filename", f["filename"])}
        if matches(name, patterns) and not not_counted(name) and not matches(name, TESTS)
    )
    if not touched:
        return []
    author = pull["user"]["login"].lower()
    readers = [name.strip() for name in SECOND_READER.findall(body)]
    if any(name.lower().lstrip("@") not in SELF | {author} for name in readers):
        return []
    shown = "\n".join(f"  {name}" for name in touched[:10])
    more = f"\n  and {len(touched) - 10} more" if len(touched) > 10 else ""
    problem = "the author cannot be the second reader" if readers else "no second reader is named"
    return [
        f"This changes sensitive files and {problem}:\n{shown}{more}\n"
        "Have someone else review it, then add a line to the PR text:\n"
        "  Second reader: <who>, verdict: merge"
    ]


def review(pull: dict, open_pulls: list[dict], files: list[dict], patterns: list[str]) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for one pull request."""
    if not is_ours(pull) or pull["created_at"] < RULES_START:
        return [], []
    if pull["changed_files"] > len(files):
        # GitHub lists at most 3,000 files and does not say it stopped.
        return [f"{pull['changed_files']} changed files, more than GitHub lists ({len(files)}). Split the change."], []
    body = COMMENT.sub("", pull["body"] or "")
    size_errors, warnings = check_size(body, files)
    return check_open(pull, open_pulls) + size_errors + check_reader(pull, body, files, patterns), warnings


def get(path: str) -> list[dict]:
    """Every item of a paginated list."""
    out = subprocess.run(
        ("gh", "api", "--paginate", "--slurp", path), capture_output=True, text=True, check=True
    ).stdout
    return [item for page in json.loads(out) for item in page]


def annotation(level: str, message: str) -> str:
    # A title is text someone else wrote: escaped, it cannot start a workflow command.
    escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::{level} title=Delivery rules::{escaped}"


def main() -> int:
    if len(sys.argv) != 3 or not sys.argv[2].isdigit():
        print("usage: check-delivery-rules.py OWNER/REPO NUMBER", file=sys.stderr)
        return 2
    repo, number = sys.argv[1], sys.argv[2]
    try:
        shown = subprocess.run(
            ("gh", "api", f"repos/{repo}/pulls/{number}"), capture_output=True, text=True, check=True
        ).stdout
        errors, warnings = review(
            json.loads(shown),
            get(f"repos/{repo}/pulls?state=open&per_page=100"),
            get(f"repos/{repo}/pulls/{number}/files?per_page=100"),
            sensitive_patterns(repo),
        )
    except subprocess.CalledProcessError as error:
        print(annotation("error", f"cannot read the pull request: {error.stderr.strip()}"))
        return 2
    except FileNotFoundError as error:
        print(annotation("error", f"{error.filename} is missing: every repo needs a list of its sensitive files."))
        return 2
    for message in warnings:
        print(annotation("warning", message))
    for message in errors:
        print(annotation("error", message))
    if not errors:
        print("The delivery rules hold.")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
