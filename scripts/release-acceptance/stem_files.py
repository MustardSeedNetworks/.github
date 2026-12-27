"""Whether Stem still has what it saves in files of its own, after an update or a second install.

A release that looks for one of these files elsewhere, or no longer reads it, starts and signs in
as if nothing were wrong. So stem_program.py has Stem save one of each, and reads them later.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable

from common import HERE, browser_result, since

PROGRAM = HERE / "stem_program.py"

# The first release whose files every later one reads. An update from an older release loses them, which its release page says.
KEEPS = {"stem": "0.58.0"}
SAVED = "it saves what this looks for later"


def kept(when: str) -> str:
    return f"what it saved is all there {when}"


def checks_of_files(product: str, old: str, new: str) -> list[str]:
    """What an upgrade from old to new has to check. Without a release to come from, the new one is only restarted and installed again."""
    if since(KEEPS, product, old):
        return [SAVED, kept(f"after the upgrade from {old}")]
    return [SAVED, kept("after a restart"), kept("after it is installed again")] if since(KEEPS, product, new) else []


def again_checks(product: str, old: str, new: str) -> list[str]:
    """The same on macOS and Windows, where a second install has checks of its own."""
    first = since(KEEPS, product, new) and not since(KEEPS, product, old)
    return checks_of_files(product, old, new) + ["install the new release over itself", "the new release over itself answers"] * first


def settings_checks(product: str, old: str) -> list[str]:
    return [SAVED, kept("after an update from Settings")] if since(KEEPS, product, old) else []


class StemFiles:
    """What one installation of Stem saved. ask runs PROGRAM there."""

    def __init__(self, check: Callable[[bool, str, str], bool], ask: Callable[[dict[str, object]], dict[str, object]], packets: bool):
        """packets: whether Stem tests and reflects on this system."""
        self.check, self.ask, self.packets = check, ask, packets
        self.saved: dict[str, object] = {}

    @classmethod
    def here(cls, check: Callable[[bool, str, str], bool], account: dict[str, object]) -> StemFiles:
        """Stem on this computer, a Mac or Windows, where it neither tests nor reflects."""
        def ask(request: dict[str, object]) -> dict[str, object]:
            return browser_result(subprocess.run([sys.executable, str(PROGRAM)], input=json.dumps(request | account), capture_output=True,
                                                 text=True, encoding="utf-8", timeout=400, check=False))
        return cls(check, ask, packets=False)

    def save(self) -> None:
        got = self.ask({"do": "save", "packets": self.packets})
        self.saved = dict(got.get("files") or {})
        self.check(bool(self.saved) and None not in self.saved.values(), f"stem: {SAVED}", f"{got}")

    def pause(self) -> None:
        """Leaves the mark of an update that paused the reflector. The next start of Stem has to start it."""
        if self.packets:
            self.say("pause")
            self.saved["the paused reflector"] = "runs"

    def reflect(self) -> None:
        """Starts the reflector, for a real update to pause."""
        if self.packets:
            self.say("reflect")
            self.saved["the paused reflector"] = "runs"

    def say(self, what: str) -> None:
        error = self.ask({"do": what, "packets": self.packets}).get("error")
        if error:
            self.check(False, f"stem: {what}", str(error))

    def look(self, when: str) -> None:
        got = self.ask({"do": "look", "packets": self.packets, "reflecting": "the paused reflector" in self.saved})
        now = dict(got.get("files") or {})
        lost = [f"{name}: was {was}, is {now.get(name, 'gone')}" for name, was in self.saved.items() if now.get(name) != was]
        self.check(bool(self.saved) and not lost, f"stem: {kept(when)}", "\n".join([str(got.get("error", "")), *lost]))
