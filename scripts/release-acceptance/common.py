"""What the release acceptance scripts share: results, releases, the browser."""

from __future__ import annotations

import json
import re
import secrets
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
BROWSER_FILES = ("browser.ts", "package.json", "package-lock.json")
CODE = re.compile(r"(code=)[A-Za-z0-9-]+")
SETUP_LINK = r"https://localhost:{port}/setup#code=[A-Za-z0-9-]+"


class Report:
    """The checks made on one system. Nothing it prints holds a setup code."""

    def __init__(self, system: str):
        self.system = system
        self.results: list[tuple[bool, str]] = []
        # One throwaway password for every product; it is never printed.
        self.password = f"{secrets.token_urlsafe(18)}-Aa1"

    def check(self, ok: bool, what: str, detail: str = "") -> bool:
        detail = CODE.sub(r"\1REDACTED", detail.strip())
        self.results.append((ok, what))
        print(f"{'PASS' if ok else 'FAIL'}  {self.system}: {what}" + (f"\n      {detail}" if detail and not ok else ""), flush=True)
        return ok

    def compare(self, before: set[str], after: set[str], when: str) -> None:
        diff = [f"left behind: {x}" for x in sorted(after - before)] + [f"missing: {x}" for x in sorted(before - after)]
        self.check(not diff, f"{when}, the system is as it was before the install", "\n      ".join(diff[:30]))

    def finish(self) -> int:
        failed = sum(not ok for ok, _ in self.results)
        print(f"\n{self.system}: {len(self.results) - failed} passed, {failed} failed\n")
        return failed


def browser_result(run: subprocess.CompletedProcess[str]) -> dict[str, object]:
    """browser.ts's answer: the last line it printed."""
    try:
        return json.loads(run.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return {"ok": False, "error": (run.stdout + run.stderr)[-600:]}


def last_two_releases(repo: str, chosen: str | None) -> tuple[str, str]:
    """The release before the one under test, and the one under test."""
    run = subprocess.run(["gh", "release", "list", "-R", f"MustardSeedNetworks/{repo}", "--exclude-drafts", "--exclude-pre-releases",
                          "-L", "3", "--json", "tagName", "-q", ".[].tagName"], check=True, capture_output=True, text=True)
    published = run.stdout.split()
    new = chosen or published[0]
    return next(tag for tag in published if tag != new), new


def download(repo: str, tag: str, patterns: list[str], into: Path) -> None:
    if into.is_dir() and any(into.iterdir()):
        return
    into.mkdir(parents=True, exist_ok=True)
    args = [arg for pattern in patterns for arg in ("-p", pattern)]
    subprocess.run(["gh", "release", "download", tag, "-R", f"MustardSeedNetworks/{repo}", "-D", str(into), *args], check=True)


def pairs(values: list[str]) -> dict[str, str]:
    """PRODUCT=VALUE arguments."""
    return dict(value.split("=", 1) for value in values)
