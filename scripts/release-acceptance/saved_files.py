"""Whether a product still has what it saves in files of its own, after an update or a second install.

A release that looks for one of these files elsewhere, or no longer reads it, starts and signs in
as if nothing were wrong. So <product>_program.py has the product save one of each, and reads them later.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from common import CHANGED_A_FORMAT, FIRST, HERE, browser_result, changed_a_format, plain, since

# The first release whose files every later one reads. An update from an older release loses them, which its release page says.
# A product here has a program, and each needs one before it updates from its v1.0.0.
KEEPS = {"stem": "0.58.0", "trellis": "0.36.0", "niac": "0.165.0"}
# What an update has to start again on Linux.
RESUMES = {"stem": "the paused reflector", "niac": "the simulation with its checkpoint"}
ACCOUNT = "the account"
# What a product leaves out of a backup on purpose, as its help says.
IN_NO_BACKUP = {"stem": {"the API token"}, "niac": {ACCOUNT, "the alerts", "the run", "the API token", "the approved interface"}, "trellis": {"the adapter choice"}}
# What a product says in the place of something that is only good on the computer it was made on.
ELSEWHERE = {"stem": {"the trial": "wrong_device"}}
# What its restore says there on the command line.
SAID_ELSEWHERE = {"stem": "The license in the backup belongs to another computer"}
# The arguments that back a product up and restore it, as its help says. {} is the file.
BACKUPS = {
    "seed": ("backup -o {}", "restore --yes {}"),
    "stem": ("backup -o {}", "restore {}"),
    "niac": ("backup {}", "restore {} --force"),
    "trellis": ("backup -o {}", "restore {}"),
}
NONE_LEFT = "none of its data is left before the restore"
FROM_PAGE = "its page restores a backup"
SAVED = "it saves what this looks for later"


def program(product: str) -> Path:
    return HERE / f"{product}_program.py"


def from_first(product: str, release: str) -> bool:
    return since({product: plain(FIRST)}, product, release)


def kept(when: str) -> str:
    return f"what it saved is all there {when}"


def restored(old: str) -> str:
    return f"after a backup that {old} made is restored"


def restores(old: str) -> str:
    return f"the new release restores a backup that {old} made"


def backup_checks(product: str, old: str) -> list[str]:
    return [f"{old} makes a backup", restores(old), kept(restored(old))] if since(KEEPS, product, old) or from_first(product, old) else []


def page_checks(product: str, old: str) -> list[str]:
    """Only NIAC restores on its page, and only a computer that runs it."""
    return [FROM_PAGE, kept("after its page restored a backup")] if product == "niac" and backup_checks(product, old) else []


def names_license(old: str) -> str:
    return f"the restore of what {old} backed up says whose license it is"


def license_checks(product: str, old: str) -> list[str]:
    return [names_license(old)] if product in SAID_ELSEWHERE and backup_checks(product, old) else []


def removed_checks(product: str, old: str) -> list[str]:
    """macOS and Windows restore the backup of the previous release once, after the product was removed with its data."""
    checks = backup_checks(product, old)
    return [*checks, NONE_LEFT, "install the new release without its data", "the new release without its data answers"] if checks else []


def checks_of_files(product: str, old: str, new: str) -> list[str]:
    """What an upgrade from old to new has to check. Without a release to come from, the new one is only restarted and installed again."""
    if since(KEEPS, product, old) or from_first(product, old):
        return [SAVED, kept(f"after the upgrade from {old}")]
    return [SAVED, kept("after a restart"), kept("after it is installed again")] if since(KEEPS, product, new) else []


def again_checks(product: str, old: str, new: str) -> list[str]:
    """The same on macOS and Windows, where a second install has checks of its own."""
    first = since(KEEPS, product, new) and not since(KEEPS, product, old)
    return checks_of_files(product, old, new) + ["install the new release over itself", "the new release over itself answers"] * first


def settings_checks(product: str, old: str) -> list[str]:
    return [SAVED, kept("after an update from Settings")] if since(KEEPS, product, old) else []


def is_listed(release: str) -> str:
    return f"{release} is in {CHANGED_A_FORMAT.name} if it changed the format of a file"


def listed_checks(product: str, previous: str, older: str) -> list[str]:
    return [is_listed(previous)] if since(KEEPS, product, older) and from_first(product, older) else []


def raised(before: dict[str, int], after: dict[str, int]) -> list[str]:
    """The kinds of files whose format has a higher number in the second."""
    return [f"{kind}: format {before[kind]}, then {number}" for kind, number in sorted(after.items()) if number > before.get(kind, number)]


class SavedFiles:
    """What one installation of a product saved. ask runs its program there."""

    def __init__(self, product: str, check: Callable[[bool, str, str], bool], ask: Callable[[dict[str, object]], dict[str, object]], linux: bool):
        """linux: the program runs as root there, and the product sends packets."""
        self.product, self.check, self.ask, self.linux = product, check, ask, linux
        self.saved: dict[str, object] = {}
        # The format of each kind of file, as they were saved.
        self.formats: dict[str, int] = {}

    @classmethod
    def here(cls, product: str, check: Callable[[bool, str, str], bool], account: dict[str, object]) -> SavedFiles:
        """The product on this computer, a Mac or Windows."""
        def ask(request: dict[str, object]) -> dict[str, object]:
            return browser_result(subprocess.run([sys.executable, str(program(product))], input=json.dumps(request | account), capture_output=True,
                                                 text=True, encoding="utf-8", timeout=400, check=False))
        return cls(product, check, ask, linux=False)

    def save(self) -> None:
        got = self.ask({"do": "save", "linux": self.linux})
        self.saved, self.formats = dict(got.get("files") or {}), dict(got.get("formats") or {})
        self.check(bool(self.saved) and None not in self.saved.values(), f"{self.product}: {SAVED}", f"{got}")

    def pause(self) -> None:
        """Leaves something for the next start of the product to resume: the mark of an update that paused Stem's reflector, or NIAC's simulation."""
        self.resume_after("pause")

    def reflect(self) -> None:
        """Starts Stem's reflector, for a real update to pause. NIAC refuses an update while a simulation runs."""
        if self.product == "stem":
            self.resume_after("reflect")

    def resume_after(self, what: str) -> None:
        if self.linux and self.product in RESUMES:
            got = self.ask({"do": what, "linux": True})
            if got.get("error"):
                self.check(False, f"{self.product}: {what}", str(got["error"]))
            self.saved[RESUMES[self.product]] = "runs"
            self.formats |= dict(got.get("formats") or {})

    def look(self, when: str, without: set[str] | None = None, instead: dict[str, str] | None = None) -> None:
        """without: what it is not asked for. instead: what it says now in the place of what was saved."""
        saved = {name: was for name, was in (self.saved | (instead or {})).items() if name not in (without or set())}
        got = self.ask({"do": "look", "linux": self.linux, "resumes": next((what for what in saved if what == RESUMES.get(self.product)), "")})
        now = dict(got.get("files") or {})
        lost = [f"{name}: was {was}, is {now.get(name, 'gone')}" for name, was in saved.items() if now.get(name) != was]
        self.check(bool(saved) and not lost, f"{self.product}: {kept(when)}", "\n".join([str(got.get("error", "")), *lost]))
        for change in raised(self.formats, dict(got.get("formats") or {})):
            print(f"::warning::{self.product}: this release changes a format, so it has to go into {CHANGED_A_FORMAT.name}: {change}", flush=True)


def check_listed(check: Callable[[bool, str, str], bool], product: str, repo: str, previous: str, formats: dict[str, dict[str, int]], older: str) -> None:
    """The release before this one changed a format without being in the list: soon it would no longer be updated from."""
    changes = raised(formats.get(older, {}), formats.get(previous, {}))
    check(bool(formats.get(older) and formats.get(previous)) and (not changes or previous in changed_a_format(repo)), f"{product}: {is_listed(previous)}",
          "\n".join(changes) or f"the formats were not read: {formats}")
