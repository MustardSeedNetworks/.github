"""What the release acceptance scripts share: results, releases, the browser."""

from __future__ import annotations

import json
import re
import secrets
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
BROWSER_FILES = ("browser.ts", "package.json", "package-lock.json")
CODE = re.compile(r"(code=)[A-Za-z0-9-]+")
# A product reuses the list of its siblings this long (roots fleet.SiblingsTTL).
SIBLINGS_TTL = 31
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


def releases_in(folder: Path) -> tuple[str, str]:
    """The same two, from a folder that fetch.py filled."""
    new = (folder / "latest").read_text(encoding="utf-8").strip()
    return next(path.name for path in folder.iterdir() if path.is_dir() and path.name != new), new


def download(repo: str, tag: str, patterns: list[str], into: Path) -> None:
    if into.is_dir() and any(into.iterdir()):
        return
    into.mkdir(parents=True, exist_ok=True)
    args = [arg for pattern in patterns for arg in ("-p", pattern)]
    subprocess.run(["gh", "release", "download", tag, "-R", f"MustardSeedNetworks/{repo}", "-D", str(into), *args], check=True)


def pairs(values: list[str]) -> dict[str, str]:
    """PRODUCT=VALUE arguments."""
    return dict(value.split("=", 1) for value in values)


def packages_under_test(name: str, repo: str, tags: tuple[str, str], run_id: str | None, pattern: str, artifact: str,
                        work: Path) -> tuple[Path, Path]:
    """The package to upgrade from and the one under test: two releases, or the
    latest release and what the release dry run run_id built."""
    found = []
    for tag in tags[1:] if run_id else tags:
        into = work / "packages" / name / tag
        download(repo, tag, [pattern], into)
        found.append(next(into.glob(pattern)))
    if run_id:
        into = work / "packages" / name / run_id
        subprocess.run(["gh", "run", "download", run_id, "-R", f"MustardSeedNetworks/{repo}", "-p", artifact, "-D", str(into)], check=True)
        found.append(next(path for path in into.rglob("*") if path.suffix == Path(pattern).suffix))
    print(f"{name}: {found[0].name} -> {found[1].name}", flush=True)
    return found[0], found[1]


def fetched_packages(name: str, folder: Path, pattern: str) -> tuple[Path, Path]:
    """packages_under_test, from a folder that fetch.py filled."""
    old, new = (next((folder / tag).glob(pattern)) for tag in releases_in(folder))
    print(f"{name}: {old.name} -> {new.name}", flush=True)
    return old, new


def prepare_browser(work: Path) -> Path:
    """A directory with browser.ts, its locked Playwright and Chromium."""
    browser = work / "browser"
    browser.mkdir(parents=True, exist_ok=True)
    for name in BROWSER_FILES:
        (browser / name).write_bytes((HERE / name).read_bytes())
    # npm and npx are .cmd files on Windows, which only which() resolves.
    subprocess.run([str(shutil.which("npm")), "ci", "--silent"], cwd=browser, check=True)
    subprocess.run([str(shutil.which("npx")), "--no", "playwright", "install", "chromium"], cwd=browser, check=True, stdout=subprocess.DEVNULL)
    return browser
