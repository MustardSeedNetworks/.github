"""What the release acceptance scripts share: results, releases, the browser."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
BROWSER_FILES = ("browser.ts", "package.json", "package-lock.json")
CODE = re.compile(r"(code=)[A-Za-z0-9-]+")
# A product reuses the list of its siblings this long (roots fleet.SiblingsTTL).
SIBLINGS_TTL = 31
SETUP_LINK = r"https://localhost:{port}/setup#code=[A-Za-z0-9-]+"
DRY_RUN = "0.0.0-dryrun-"
# The computer's name after it was changed, as another network may do.
OTHER_NAME = "other-name"
# Prints the fingerprint of the certificate a port of this computer serves.
FINGERPRINT = "import hashlib, ssl; print(hashlib.sha256(ssl.get_server_certificate(('localhost', {port})).encode()).hexdigest())"
OLD_PROVENANCE, NEW_PROVENANCE = "-slsa-provenance.intoto.jsonl", "-provenance.intoto.jsonl"
# From here on a release takes over the data of every earlier one.
FIRST = "v1.0.0"
CHANGED_A_FORMAT = HERE / "format-releases.txt"

REACHABLE = "opened to other computers, its certificate covers the computer's new name"


class Known(NamedTuple):
    """A fault of a published release that an update from it runs into, and that no later release can repair."""

    product: str
    old: str  # the entry counts only while this is the release updated from
    systems: tuple[str, ...]
    check: str  # its text after the product's name, with {old} and {new}
    # What the failure must say, so that another failure of the same check counts: patterns for whole lines.
    # The first is for the first line, which the script writes. The rest can come from the programs.
    says: tuple[str, ...]
    issue: str
    reason: str

    def explains(self, detail: str) -> bool:
        lines = [line.strip() for line in detail.splitlines()] or [""]
        first, *rest = self.says
        return bool(re.fullmatch(first, lines[0])) and all(any(re.fullmatch(say, line) for line in lines[1:]) for say in rest)


KNOWN = (
    Known("stem", "v0.54.0", ("Windows",), "{old} updates itself to {new} from Settings", (r"0\.54\.0 runs",),
          "MustardSeedNetworks/stem#2630", "its Install button starts nothing on Windows"),
    Known("stem", "v0.54.0", ("ubuntu", "fedora"), "the boot leaves the update's mark alone", ("update marks before the power cut: none",),
          "MustardSeedNetworks/roots#715", "its updater leaves no mark of what it was doing"),
    Known("stem", "v0.54.0", ("ubuntu", "fedora"), "an update that was cut off is rolled back to {old}",
          (r"\S+ runs, update marks before the power cut: none", "stem update: there is no update to roll back"),
          "MustardSeedNetworks/roots#715", "its updater leaves no mark of what it was doing"),
    Known("stem", "v0.54.0", ("macOS",), "an update that does not start is undone, and {old} runs again",
          (r"the update exited 1, nothing runs, launchd started \S+ \d+ times",
           r"stem update: .* and so did restoring 0\.54\.0 \(stop the service: launchctl kill .*: No process to signal\.\); .*"),
          "MustardSeedNetworks/roots#754", "its updater cannot stop a service that has no process, and gives up"),
    Known("stem", "v0.54.0", ("macOS",), "sign-in works after an update that was undone", (r".*net::ERR_CONNECTION_REFUSED at .*",),
          "MustardSeedNetworks/roots#754", "nothing runs after that"),
)


def plain(tag: str) -> str:
    return tag.removeprefix("v")


def is_version(running: str, tag: str) -> bool:
    """Whether a program that reports running is the release tag. A dry run shortens its commit to 7 or 8 characters."""
    running, wanted = plain(running), plain(tag)
    return running == wanted or (wanted.startswith(DRY_RUN) and running.startswith(wanted))


def since(firsts: dict[str, str], product: str, release: str) -> bool:
    """Whether the release is the product's first in this table, or a later one. What a dry run built always is."""
    first = firsts.get(product)
    if first is None or release.startswith(DRY_RUN):
        return first is not None
    return tuple(map(int, plain(release).split("."))) >= tuple(map(int, first.split(".")))


class Report:
    """The checks made on one system. Nothing it prints holds a setup code."""

    def __init__(self, system: str, versions: dict[str, tuple[str, ...]], others: set[str] | None = None):
        """versions: the release each product is updated from, and the one under test. Linux adds an older one.

        others: products installed beside the ones under test, whose own faults
        don't count. The release gate installs one product, and has none.
        """
        self.system = system
        self.versions = versions
        self.others = others or set()
        self.passed = 0
        self.ran: Counter[str] = Counter()
        # What failed, and what is only listed: a fault of another product, or a known one of the previous release.
        self.failed: list[str] = []
        self.elsewhere: list[str] = []
        # One throwaway password for every product; it is never printed.
        self.password = f"{secrets.token_urlsafe(18)}-Aa1"

    def known(self, what: str, detail: str) -> Known | None:
        product, _, check = what.partition(": ")
        old, new = self.versions.get(product, ("", ""))[:2]
        return next((k for k in KNOWN if (k.product, plain(k.old)) == (product, plain(old)) and self.system in k.systems and
                     k.check.format(old=plain(old), new=plain(new)) == check and k.explains(detail)), None)

    def check(self, ok: bool, what: str, detail: str = "") -> bool:
        """what starts with the name of the product it is about, if it is about one."""
        self.ran[what] += 1
        detail = CODE.sub(r"\1REDACTED", detail.strip())
        known = None if ok else self.known(what, detail)
        if known:
            detail = f"{known.issue}: {known.reason}\n{detail}"
        elsewhere = known or what.partition(":")[0] in self.others
        if ok:
            self.passed += 1
        else:
            (self.elsewhere if elsewhere else self.failed).append(f"{what} ({known.issue}: {known.reason})" if known else what)
        word = "PASS" if ok else "NOTE" if elsewhere else "FAIL"
        print(f"{word}  {self.system}: {what}" + (f"\n      {detail}" if detail and not ok else ""), flush=True)
        return ok

    def turned_down(self, name: str, run: tuple[int, str], pids: tuple[str, str], running: str, left: str, status: str) -> None:
        """The previous release looks for the provenance under its old name, so it must refuse the new one before it changes anything."""
        old, new = self.versions[name][:2]
        code, output = run
        try:
            outcome = json.loads(status)["outcome"]
        except (ValueError, KeyError, TypeError):
            outcome = "none"
        wrong = [what for ok, what in (
            (code != 0, "the update exited 0"),
            (OLD_PROVENANCE in output, "it does not say that the provenance is missing"),
            (is_version(running, old), f"{running or 'nothing'} runs"),
            (bool(pids[0]) and pids[0] == pids[1], f"the service's process was {pids[0] or 'none'} and is {pids[1] or 'none'}"),
            (not left, f"left behind: {left}"),
            (outcome == "failed", f"the update status says {outcome}")) if not ok]
        self.check(not wrong, f"{name}: {turned_down(old, new)}", "\n".join([*wrong, output[-1500:]]))

    def kept_certificate(self, name: str, old: str, was: str, now: str) -> None:
        """A new certificate has to be trusted again on every computer, so an upgrade keeps the one there is."""
        self.check(bool(was) and now == was, f"{name}: {kept_certificate(old)}", f"it served {was or 'none'} and serves {now or 'none'}")

    def read_switcher(self, name: str, got: dict[str, object], ports: dict[int, str]) -> set[str]:
        """The products the app switcher of a product lists, from browser.ts's answer."""
        self.check(bool(got["ok"]), f"{name}: the app switcher opens", json.dumps(got))
        if "noButton" in got:
            # A server that lists nobody and a page that keeps the button back look alike from outside.
            print(f"      {name} shows no app switcher: {got['noButton']}", flush=True)
        links = got.get("detail", [])
        names = {f"https://localhost:{port}": product for port, product in ports.items()}
        return {names.get(str(link).rstrip("/"), str(link)) for link in links} if got["ok"] and isinstance(links, list) else set()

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

    def compare(self, before: set[str], after: set[str], when: str) -> None:
        diff = [f"left behind: {x}" for x in sorted(after - before)] + [f"missing: {x}" for x in sorted(before - after)]
        self.check(not diff, f"{when}, the system is as it was before the install", "\n      ".join(diff[:30]))

    def finish(self, required: Iterable[str]) -> int:
        """The number of faults. A required check that did not run is one, however often others ran."""
        missing = [f"did not run: {what}" for what in (Counter(required) - self.ran).elements() if what.partition(":")[0] not in self.others]
        for what in missing or ([] if self.ran else ["did not run: any check"]):
            print(f"FAIL  {self.system}: {what}")
            self.failed.append(what)
        print(f"\n{self.system}: {self.passed} passed, {len(self.failed)} failed, {len(self.elsewhere)} listed only")
        if self.elsewhere:
            print("Listed only, not a fault of the release under test:", *self.elsewhere, sep="\n  ")
            if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
                with Path(summary).open("a", encoding="utf-8") as page:
                    print(f"**{self.system}**: listed only, not a fault of the release under test\n", *(f"- {what}" for what in self.elsewhere), "", sep="\n", file=page)
        print(flush=True)
        return len(self.failed)


class Crasher:
    """Keeps a new release from running: calls stop whenever the program is not the one installed now.

    It tells the two by their size, since reading the file could disturb the
    installer. If the sizes are equal it does nothing, and the check that the
    new release was started and stopped fails.
    """

    def __init__(self, program: Path, stop: Callable[[], None]):
        self.program, self.stop = program, stop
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
                self.stop()

    def __enter__(self) -> None:
        self.thread.start()

    def __exit__(self, *_: object) -> None:
        self.over.set()
        self.thread.join()


def after_install(version: Callable[[], str], updating: Callable[[], bool], was: str) -> str:
    """Waits until the updater that Install in Settings started has ended; returns what is wrong if it does not."""
    for _ in range(300):
        if version() not in ("", was):
            break
        time.sleep(1)
    # The new version answers before the updater has judged it and may still undo it.
    # One process can hand over to the next, so 10 seconds without any are the end.
    quiet = 0
    for _ in range(300):
        quiet = 0 if updating() else quiet + 1
        if quiet > 10:
            return ""
        time.sleep(1)
    return "the updater still runs after 5 minutes"


def browser_result(run: subprocess.CompletedProcess[str]) -> dict[str, object]:
    """browser.ts's answer: the last line it printed."""
    try:
        return json.loads(run.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return {"ok": False, "error": (run.stdout + run.stderr)[-600:]}


def version_key(tag: str) -> tuple[int, ...]:
    return tuple(int(part) for part in plain(tag).split("."))


def changed_a_format(repo: str) -> set[str]:
    """The releases after the first that changed what a data file looks like."""
    lines = [line.split() for line in CHANGED_A_FORMAT.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]
    return {tag for name, tag in lines if name == repo}


def last_releases(repo: str, chosen: str | None, before: int = 1) -> tuple[str, ...]:
    """The release before the one under test, the one under test, and the others whose data it has to take over.

    With before=2, for Linux, those are the one two before it, the first one, and every one between that changed a data format.
    With before=1 only the first one. By version, not by date: a release under test may be older than the latest one.
    """
    run = subprocess.run(["gh", "release", "list", "-R", f"MustardSeedNetworks/{repo}", "--exclude-drafts", "--exclude-pre-releases",
                          "-L", "1000", "--json", "tagName", "-q", ".[].tagName"], check=True, capture_output=True, text=True)
    published = sorted((tag for tag in run.stdout.split() if re.fullmatch(r"v\d+\.\d+\.\d+", tag)), key=version_key, reverse=True)
    if not chosen and not published:
        raise SystemExit(f"::error::{repo} has no published release")
    new = chosen or published[0]
    earlier = [tag for tag in published if version_key(tag) < version_key(new)]
    if len(earlier) < before:
        raise SystemExit(f"::error::{repo} has {len(earlier)} published releases before {new}, and this run needs {before}")
    kept = {FIRST, *(changed_a_format(repo) if before > 1 else ())}
    return earlier[0], new, *earlier[1:before], *(tag for tag in earlier[before:] if tag in kept)


def version_in(package: Path) -> str:
    """The version in a package's file name, such as stem-0.55.0-darwin-arm64.pkg."""
    found = re.search(r"-(\d+\.\d+\.\d+(?:-dryrun-[0-9a-f]+)?)-(?:darwin|windows)-", package.name)
    if not found:
        raise ValueError(f"no version in {package.name}")
    return found.group(1)


def releases_in(folder: Path, before: int = 1) -> tuple[str, ...]:
    """The same, from a folder that fetch.py filled."""
    previous, new, *older = "\n".join((folder / name).read_text(encoding="utf-8").strip() for name in ("previous", "latest", "older")).split()
    return previous, new, *(older if before > 1 else [tag for tag in older if tag == FIRST])


def by_hand(folder: Path) -> bool:
    """Whether the updater of the previous release cannot find the provenance of the one under test, from a folder that fetch.py filled.

    Releases built on roots 0.77 name that file anew. The release that starts
    with it has to be installed by hand, so refusing it is right.
    """
    old, new = ({path.name for path in (folder / tag).glob("*.intoto.jsonl")} for tag in releases_in(folder)[:2])
    return bool(old) and all(name.endswith(OLD_PROVENANCE) for name in old) and new == {name.replace(OLD_PROVENANCE, NEW_PROVENANCE) for name in old}


def turned_down(old: str, new: str) -> str:
    return f"{plain(old)} refuses {plain(new)}, whose provenance has a new name, and is left as it was"


def fingerprint(port: int) -> str:
    """Of the certificate a port of this computer serves; a container runs FINGERPRINT itself."""
    return subprocess.run([sys.executable, "-c", FINGERPRINT.format(port=port)], capture_output=True, text=True, check=False).stdout.strip()


def kept_certificate(old: str) -> str:
    return f"the upgrade from {old} keeps the certificate after the computer's name has changed"


def the_package(folder: Path, pattern: str) -> Path:
    found = sorted(folder.glob(pattern))
    if not found:
        raise SystemExit(f"::error::no {pattern} in {folder}")
    return found[0]


def download(repo: str, tag: str, patterns: list[str], into: Path) -> None:
    if into.is_dir() and any(into.iterdir()):
        return
    into.mkdir(parents=True, exist_ok=True)
    args = [arg for pattern in patterns for arg in ("-p", pattern)]
    subprocess.run(["gh", "release", "download", tag, "-R", f"MustardSeedNetworks/{repo}", "-D", str(into), *args], check=True)


def pairs(values: list[str]) -> dict[str, str]:
    """PRODUCT=VALUE arguments."""
    return dict(value.split("=", 1) for value in values)


def packages_under_test(name: str, repo: str, tags: tuple[str, ...], run_id: str | None, pattern: str, artifact: str,
                        work: Path) -> tuple[Path, ...]:
    """The package to upgrade from, the one under test, and that of the first release: published ones, or for the one
    under test what the release dry run run_id built. That one follows the latest release."""
    found = []
    previous, new, *first = tags
    if run_id:
        previous, first = new, [tag for tag in (previous, *first) if tag == FIRST]
    for tag in (previous, *([] if run_id else [new]), *first):
        into = work / "packages" / name / tag
        download(repo, tag, [pattern], into)
        found.append(the_package(into, pattern))
    if run_id:
        into = work / "packages" / name / run_id
        subprocess.run(["gh", "run", "download", run_id, "-R", f"MustardSeedNetworks/{repo}", "-p", artifact, "-D", str(into)], check=True)
        found.insert(1, next(path for path in into.rglob("*") if path.suffix == Path(pattern).suffix))
    return announced(name, found)


def announced(name: str, packages: list[Path]) -> tuple[Path, ...]:
    print(f"{name}: {', '.join(old.name for old in (packages[0], *packages[2:]))} -> {packages[1].name}", flush=True)
    return tuple(packages)


def fetched_packages(name: str, folder: Path, pattern: str) -> tuple[Path, ...]:
    """packages_under_test, from a folder that fetch.py filled."""
    return announced(name, [the_package(folder / tag, pattern) for tag in releases_in(folder)])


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
