"""NIAC on Windows: 0.161.0 to the build that keeps its data in ProgramData.

The runner has no interface to simulate on, so the wizard cannot save a scenario:
the scenario goes into the library folder directly, and the runs into the run
history through NIAC's own storage package.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import windows
from common import prepare_browser

TEMP = Path(os.environ["RUNNER_TEMP"])
HISTORY = TEMP / "history.exe"
PROFILE = Path(os.environ["SystemRoot"]) / "System32/config/systemprofile"
OLD, KEYS = PROFILE / ".niac", PROFILE / "AppData/Roaming/niac/ssh-host-keys"
NEW = windows.DATA / "NiAC"
WALKS = f"{OLD}\\library\\walks"
SCENARIO = f'include_path: "{WALKS}"\ndevices: []\n'.replace("\\", "\\\\")
KEY = b"k" * 32
GIB = 1 << 30


class Move(windows.Acceptance):
    def say(self, what: str) -> None:
        print(f"\n=== {what}", flush=True)

    def stop(self) -> None:
        self.ps("Stop-Service NiACSimulator -WarningAction SilentlyContinue")

    def start(self) -> bool:
        self.ps("Start-Service NiACSimulator -WarningAction SilentlyContinue")
        return self.wait_up(NIAC)

    def plant(self, run: str) -> None:
        """What a customer has: a scenario, a run and a simulated device's key."""
        self.stop()
        (OLD / "library/networks").mkdir(parents=True, exist_ok=True)
        (OLD / "library/networks/kept.yaml").write_text(SCENARIO, encoding="utf-8", newline="\n")
        KEYS.mkdir(parents=True, exist_ok=True)
        (KEYS / "kept.key").write_bytes(KEY)
        done = subprocess.run([str(HISTORY), str(OLD / "niac.db"), run], capture_output=True, text=True, check=False)
        self.check(done.returncode == 0, f"a run goes into the old run history ({run})", done.stdout + done.stderr)
        self.check(self.start(), "the old release runs on it")

    def old_place(self) -> dict[str, str]:
        found = {}
        for root in (OLD, KEYS):
            for path in root.rglob("*"):
                if path.is_file() and path.name != ".instance.lock" and path.stat().st_size < GIB:
                    found[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        return found

    def runs(self, place: Path) -> list[str]:
        self.stop()
        listed = subprocess.run([str(HISTORY), str(place / "niac.db")], capture_output=True, text=True, check=False).stdout.split()
        self.start()
        return listed

    def arrived(self, when: str, runs: list[str], before: dict[str, str]) -> None:
        kept = NEW / "library/networks/kept.yaml"
        want = SCENARIO.replace(f"{OLD}\\library".replace("\\", "\\\\"), f"{NEW.as_posix()}/library")
        got = kept.read_text(encoding="utf-8") if kept.exists() else "not there"
        self.check(got == want, f"{when}: the scenario is there, with the new path", got)
        self.check((NEW / "ssh-host-keys/kept.key").exists() and (NEW / "ssh-host-keys/kept.key").read_bytes() == KEY,
                   f"{when}: the SSH host key is the same")
        now = self.old_place()
        self.check(now == before, f"{when}: the old folder is as it was", json.dumps(sorted(set(now.items()) ^ set(before.items())))[:900])
        listed = self.runs(NEW)
        self.check(sorted(listed) == sorted(runs), f"{when}: the run history has {runs}", str(listed))
        acl = self.ps(f"""Get-ChildItem '{NEW}' -Recurse -Force | ForEach-Object {{ $f = $_.FullName; (Get-Acl -LiteralPath $f).Access |
            Where-Object {{ $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -notin 'S-1-5-18', 'S-1-5-32-544' }} |
            ForEach-Object {{ "$f $($_.IdentityReference)" }} }}""")
        self.check(not acl.stdout.strip() and not acl.stderr.strip(), f"{when}: only SYSTEM and Administrators have access", (acl.stdout + acl.stderr)[:900])
        lines = [line for line in self.log().splitlines() if "earlier release" in line or "Still starting" in line or "Refusing" in line]
        print("      log:", *lines, sep="\n        ", flush=True)

    def log(self) -> str:
        path = NEW / "logs/niac.log"
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

    def update(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(windows.PROGRAMS / NIAC.binary), "update", "--source", str(TEMP / "releases")],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200, check=False)

    def purge(self, when: str) -> None:
        code = self.ps(r"Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | "
                       "Where-Object DisplayName -EQ 'NiAC' | ForEach-Object PSChildName").stdout.strip()
        self.uninstall(NIAC, Path(code), purge=True)
        left = [str(p) for p in (OLD, PROFILE / "AppData/Roaming/niac", NEW) if p.exists()]
        self.check(not left, f"{when}: a purge leaves nothing", ", ".join(left))
        for path in (OLD, PROFILE / "AppData/Roaming/niac", NEW, windows.PROGRAMS / "NiAC"):
            shutil.rmtree(path, ignore_errors=True)

    def updated(self) -> None:
        self.say("an update by 0.161.0 itself")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        before = self.old_place()
        run = self.update()
        self.wait_up(NIAC)
        self.check(run.returncode == 0 and self.version(NIAC) == "0.162.0", "0.161.0 updates itself",
                   f"exited {run.returncode}, {self.version(NIAC)} runs\n{(run.stdout + run.stderr)[-1500:]}{self.service_errors(NIAC)}")
        self.sign_in(NIAC, "after the update")
        self.arrived("after the update", ["first"], before)
        (NEW / "library/networks/kept.yaml").unlink()
        self.stop()
        self.check(self.start() and not (NEW / "library/networks/kept.yaml").exists(), "a deleted scenario does not come back")
        token = subprocess.run([str(windows.PROGRAMS / NIAC.binary), "token", "create", "--name", "probe", "--scope", "read-only"],
                               capture_output=True, text=True, check=False)
        print(f"      niac token create exited {token.returncode}:", token.stderr.strip()[:400] if token.returncode else "made", flush=True)
        self.purge("after the update")

    def undone(self) -> None:
        self.say("an update that is undone, and the next one")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        before, stopped = self.old_place(), []

        def stop() -> None:
            # Once the copy is there, so that undoing has something to undo.
            if (NEW / "profile-copied").exists() or stopped:
                stopped.append(self.kill(NIAC))

        with windows.Crasher(windows.PROGRAMS / NIAC.binary, stop):
            run = self.update()
        self.wait_up(NIAC)
        self.check(bool(stopped) and run.returncode != 0 and self.version(NIAC) == "0.161.0", "the update is undone after the copy",
                   f"stopped {len(stopped)}, exited {run.returncode}, {self.version(NIAC)} runs\n{(run.stdout + run.stderr)[-1500:]}")
        self.sign_in(NIAC, "after the undone update")
        now = self.old_place()
        self.check(now == before, "0.161.0 has all its data", json.dumps(sorted(set(now.items()) ^ set(before.items())))[:900])
        self.check(not (NEW / "profile-copied").exists() and not (NEW / "niac.db").exists(), "nothing of the copy is left",
                   str([p.name for p in NEW.iterdir()]))
        self.plant("second")
        before = self.old_place()
        run = self.update()
        self.wait_up(NIAC)
        self.check(run.returncode == 0 and self.version(NIAC) == "0.162.0", "the next update works", (run.stdout + run.stderr)[-1500:])
        self.arrived("after the next update", ["first", "second"], before)
        self.purge("after the next update")

    def by_hand(self) -> None:
        self.say("the .msi by hand over 0.161.0, with a large library and a cut in the copy")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        before = self.old_place()
        big = OLD / "library/pcaps/big.pcap"
        big.parent.mkdir(parents=True, exist_ok=True)
        size = 12 * GIB
        with big.open("wb") as file:
            for _ in range(size // (64 << 20)):
                file.write(b"\xa5" * (64 << 20))
        begun, cuts = time.monotonic(), []
        part, copied = NEW / ".profile-copy.part", NEW / "library/pcaps/big.pcap"

        def cut() -> None:
            # Once the service counts as running, and the large file is under way.
            while not cuts and time.monotonic() - begun < 600:
                time.sleep(0.5)
                if "Still starting" in self.log() and part.exists() and part.stat().st_size > GIB:
                    self.kill(NIAC)
                    time.sleep(1)
                    cuts.append(not copied.exists())

        killer = threading.Thread(target=cut)
        killer.start()
        ok, detail = self.msi("/i", TEMP / "new.msi")
        self.check(ok, f"the installer waits out a large library ({time.monotonic() - begun:.0f} s)", detail)
        killer.join()
        self.check(cuts == [True], "the copy is cut while it runs, and no half file has the file's name", str(cuts))
        self.ps("Start-Service NiACSimulator -WarningAction SilentlyContinue")
        for _ in range(600):
            if self.version(NIAC):
                break
            time.sleep(1)
        self.check(self.version(NIAC) == "0.162.0", f"the new release comes up ({time.monotonic() - begun:.0f} s)", self.log()[-1500:])
        self.check(copied.exists() and copied.stat().st_size == size and not part.exists(), "the large file arrived whole")
        self.sign_in(NIAC, "after the .msi")
        self.arrived("after the .msi", ["first"], before)
        self.purge("after the .msi")


NIAC = next(p for p in windows.PRODUCTS if p.name == "niac")

if __name__ == "__main__":
    # The updater also wants the running release's own package, to go back to.
    for version, built in (("0.161.0", "old.msi"), ("0.162.0", "new.msi")):
        release, package = TEMP / f"releases/v{version}", f"niac-{version}-windows-amd64.msi"
        release.mkdir(parents=True)
        shutil.copy(TEMP / built, release / package)
        for name in (f"{package}.cosign.bundle", "checksums.txt", "checksums.txt.cosign.bundle", "niac-slsa-provenance.intoto.jsonl"):
            (release / name).touch()
    packages = (TEMP / "niac-0.161.0-windows-amd64.msi", TEMP / "niac-0.162.0-windows-amd64.msi")
    move = Move({"niac": packages}, prepare_browser(TEMP / "browser"))
    for part in (move.updated, move.undone, move.by_hand):
        try:
            part()
        except Exception as error:  # noqa: BLE001 -- the next part still tells something
            move.check(False, f"{part.__name__} ran to its end", repr(error))
            move.purge("clean-up")
    sys.exit(1 if move.finish([]) else 0)
