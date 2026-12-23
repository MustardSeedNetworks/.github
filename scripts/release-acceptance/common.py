"""What the release acceptance scripts share: results, releases, the browser."""

from __future__ import annotations

import json
import re
import secrets
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
BROWSER_FILES = ("browser.ts", "package.json", "package-lock.json")
CODE = re.compile(r"(code=)[A-Za-z0-9-]+")
# A product reuses the list of its siblings this long (roots fleet.SiblingsTTL).
SIBLINGS_TTL = 31
SETUP_LINK = r"https://localhost:{port}/setup#code=[A-Za-z0-9-]+"


class Report:
    """The checks made on one system. Nothing it prints holds a setup code."""

    def __init__(self, system: str, others: set[str] | None = None):
        """others: products installed beside the ones under test, whose own faults don't count."""
        self.system = system
        self.others = others or set()
        self.passed = 0
        # What failed, and what failed through another product or the previous release.
        self.failed: list[str] = []
        self.elsewhere: list[str] = []
        # One throwaway password for every product; it is never printed.
        self.password = f"{secrets.token_urlsafe(18)}-Aa1"

    def check(self, ok: bool, what: str, detail: str = "", *, previous: bool = False) -> bool:
        """what starts with the name of the product it is about, if it is about one.

        previous: only the previous release's program did the work, so a fault
        here is one the release under test cannot repair.
        """
        elsewhere = previous or what.partition(":")[0] in self.others
        detail = CODE.sub(r"\1REDACTED", detail.strip())
        if ok:
            self.passed += 1
        else:
            (self.elsewhere if elsewhere else self.failed).append(what)
        word = "PASS" if ok else "NOTE" if elsewhere else "FAIL"
        print(f"{word}  {self.system}: {what}" + (f"\n      {detail}" if detail and not ok else ""), flush=True)
        return ok

    def switchers(self, lists: dict[str, set[str]]) -> None:
        """Checks what each product's app switcher lists, by product name.

        A missing entry is the fault of the product nobody lists, or of the one
        that lists nobody. Otherwise it is both products'.
        """
        for viewer, listed in lists.items():
            for name in lists.keys() - {viewer}:
                unseen = not any(name in seen for other, seen in lists.items() if other != name)
                blamed = [name] if unseen and listed else [viewer] if not listed and not unseen else [viewer, name]
                ok = name in listed
                for owner in [viewer] if ok else blamed:
                    self.check(ok, f"{owner}: the app switcher of {viewer} lists {name}")
            self.check(listed <= lists.keys(), f"{viewer}: its app switcher lists nothing else", ", ".join(sorted(listed - lists.keys())))

    def compare(self, before: set[str], after: set[str], when: str, *, previous: bool = False) -> None:
        diff = [f"left behind: {x}" for x in sorted(after - before)] + [f"missing: {x}" for x in sorted(before - after)]
        self.check(not diff, f"{when}, the system is as it was before the install", "\n      ".join(diff[:30]), previous=previous)

    def finish(self) -> int:
        print(f"\n{self.system}: {self.passed} passed, {len(self.failed)} failed")
        if self.elsewhere:
            print("Not a fault of the release under test:", *self.elsewhere, sep="\n  ")
        print(flush=True)
        return len(self.failed)


class Crasher:
    """Kills a product's service whenever its program is not the one installed now, as if the new release crashed."""

    def __init__(self, program: Path, kill: Callable[[], None]):
        self.program, self.kill = program, kill
        self.size = program.stat().st_size
        self.over = threading.Event()
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def watch(self) -> None:
        while not self.over.wait(0.2):
            try:
                replaced = self.program.stat().st_size != self.size
            except OSError:  # it is being replaced
                continue
            if replaced:
                self.kill()

    def __enter__(self) -> None:
        self.thread.start()

    def __exit__(self, *_: object) -> None:
        self.over.set()
        self.thread.join()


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
