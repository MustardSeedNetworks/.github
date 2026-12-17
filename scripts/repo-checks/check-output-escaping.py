#!/usr/bin/env python3
"""Output-escaping gate: no raw HTML injection in the UI, no raw format strings
in HTTP responses.

Two rules, the union of the four per-product copies this replaced (G-42):

1. No React inner-HTML injection prop in UI app code (ui/src, or src in a
   repo whose root is the UI). Tests and stories are exempt.
2. No value-interpolating fmt.Fprintf (%s/%v/%q/%d) to a writer named like a
   handler's http.ResponseWriter (w, rw, res, resp, writer), in any non-test Go
   file. HTTP responses go through the JSON encoder or html/template, so
   auto-escaping is never bypassed.

Rule 2 is textual, so it also matches CLI and file output written to an
io.Writer named w. Those files, and audited wire formats such as SSE frames,
are listed in the calling repo's scripts/output-escaping-allowlist.txt as
`pattern | reason`. An entry that matches nothing fails, so the list shrinks
when the code it excused goes away. The allow-list never applies to rule 1.

Run from the root of the repository being checked.
"""

from __future__ import annotations

import argparse
import fnmatch
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# Built by concatenation so this file does not contain the banned token.
INNER_HTML = "dangerously" + "SetInnerHTML"
UI_EXEMPT = re.compile(r"\.(test|spec|stories)\.tsx?$")
HTTP_FPRINTF = re.compile(r"fmt\.Fprintf\((w|rw|res|resp|writer),[^)]*%[svqd]")


@dataclass(frozen=True)
class Config:
    root: Path
    allowlist: Path


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    text: str


def parse_args() -> Config:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--allowlist", type=Path)
    args = parser.parse_args()
    root = (args.root or Path.cwd()).resolve()
    allowlist = args.allowlist or root / "scripts/output-escaping-allowlist.txt"
    return Config(root, allowlist.resolve())


def load_allowlist(path: Path) -> list[str]:
    """Allow-list patterns; a repo with nothing to excuse has no file."""
    if not path.exists():
        return []
    patterns: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        entry = raw.strip()
        if not entry or entry.startswith("#"):
            continue
        parts = [part.strip() for part in entry.split("|", 1)]
        if len(parts) != 2 or not all(parts):
            raise ValueError(f"allow-list entry needs 'pattern | reason': {entry}")
        patterns.append(parts[0])
    return patterns


def candidate_files(root: Path) -> list[str]:
    """Tracked plus untracked-but-not-ignored files, as banned-vocabulary reads."""
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        check=True,
        capture_output=True,
    )
    return sorted(item.decode() for item in result.stdout.split(b"\0") if item)


def ui_dir(root: Path) -> str | None:
    if (root / "ui/src").is_dir():
        return "ui/src/"
    if (root / "src").is_dir() and (root / "package.json").is_file():
        return "src/"
    return None


def matching_lines(path: Path, pattern: re.Pattern[str]) -> list[tuple[int, str]]:
    if path.is_symlink() or not path.is_file():
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    return [
        (number, line.strip())
        for number, line in enumerate(text.splitlines(), start=1)
        if pattern.search(line)
    ]


def scan(root: Path, candidates: list[str]) -> tuple[list[Finding], list[Finding]]:
    ui = ui_dir(root)
    inner_html = re.compile(re.escape(INNER_HTML))
    html: list[Finding] = []
    fprintf: list[Finding] = []
    for relative in candidates:
        if ui and relative.startswith(ui) and relative.endswith((".ts", ".tsx")):
            if not UI_EXEMPT.search(relative):
                html.extend(
                    Finding(relative, n, t)
                    for n, t in matching_lines(root / relative, inner_html)
                )
        elif relative.endswith(".go") and not relative.endswith("_test.go"):
            fprintf.extend(
                Finding(relative, n, t)
                for n, t in matching_lines(root / relative, HTTP_FPRINTF)
            )
    return html, fprintf


def allowed(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def report(heading: str, findings: list[Finding], advice: str) -> None:
    print(heading)
    for f in findings:
        print(f"  {f.path}:{f.line}: {f.text}")
    print(advice)


def main() -> int:
    config = parse_args()
    try:
        patterns = load_allowlist(config.allowlist)
        html, fprintf = scan(config.root, candidate_files(config.root))
    except (OSError, subprocess.CalledProcessError, UnicodeError, ValueError) as error:
        print(f"output-escaping checker error: {error}", file=sys.stderr)
        return 2

    unexcused = [f for f in fprintf if not allowed(f.path, patterns)]
    stale = [p for p in patterns if not any(fnmatch.fnmatchcase(f.path, p) for f in fprintf)]

    if html:
        report(
            f"[XSS] raw {INNER_HTML} in UI app code:",
            html,
            "Render plain text/JSX. If HTML is unavoidable, sanitize it with a vetted "
            "sanitizer and justify it in review.",
        )
    if unexcused:
        report(
            "[XSS] value-interpolating fmt.Fprintf to a response writer:",
            unexcused,
            "Use json.NewEncoder(w).Encode(...) or html/template. If the file writes "
            "CLI output or an audited wire format, add it to "
            "scripts/output-escaping-allowlist.txt with the reason.",
        )
    if stale:
        print("allow-list entries that match no Fprintf site (remove them):")
        for pattern in stale:
            print(f"  {pattern}")

    if html or unexcused or stale:
        print("output-escaping check failed")
        return 1
    print("output-escaping check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
