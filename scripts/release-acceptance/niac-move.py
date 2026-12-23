"""NIAC on Windows: 0.161.0 to the build that keeps its data in ProgramData.

The runner has no interface to simulate on, so the wizard cannot save a scenario:
the scenario goes into the library folder directly, and the runs into the run
history through NIAC's own storage package.
"""

import contextlib
import ctypes
import faulthandler
import hashlib
import json
import os
import re
import shutil
import socket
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
CHANGED = SCENARIO + "# changed by 0.161.0 after the update was undone\n"
RELEASES = {(TEMP / "old/niac.exe").stat().st_size: "0.161.0", (TEMP / "new/niac.exe").stat().st_size: "0.162.0"}
assert len(RELEASES) == 2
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

    def plant(self, run: str, scenario: str = SCENARIO) -> None:
        """What a customer has: a scenario, a run and a simulated device's key."""
        self.stop()
        (OLD / "library/networks").mkdir(parents=True, exist_ok=True)
        (OLD / "library/networks/kept.yaml").write_text(scenario, encoding="utf-8", newline="\n")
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

    def arrived(self, when: str, runs: list[str], before: dict[str, str], scenario: str = SCENARIO) -> None:
        kept = NEW / "library/networks/kept.yaml"
        want = scenario.replace(f"{OLD}\\library".replace("\\", "\\\\"), f"{NEW.as_posix()}/library")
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
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, check=False)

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
        self.check(not (NEW / "niac.db").exists(), "0.161.0 leaves no run history in the new place", str([p.name for p in NEW.iterdir()]))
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
        self.plant("second", CHANGED)
        before = self.old_place()
        run = self.update()
        self.wait_up(NIAC)
        self.check(run.returncode == 0 and self.version(NIAC) == "0.162.0", "the next update works", (run.stdout + run.stderr)[-1500:])
        self.arrived("after the next update", ["first", "second"], before, CHANGED)
        self.purge("after the next update")

    def untouched(self, what: str, before: dict[str, str]) -> None:
        """0.161.0 runs again with its data, and the copy left nothing."""
        self.wait_up(NIAC)
        self.check(self.version(NIAC) == "0.161.0", f"{what}: 0.161.0 runs again", self.service_errors(NIAC))
        now = self.old_place()
        self.check(now == before, f"{what}: 0.161.0 has all its data", json.dumps(sorted(set(now.items()) ^ set(before.items())))[:900])
        left = [n for n in ("profile-copied", ".profile-copy.part", "niac.db", "library", "configs", "ssh-host-keys") if (NEW / n).exists()]
        self.check(not left, f"{what}: nothing of the copy is left", str(left))

    def linked(self) -> None:
        self.say("a junction at the library's root")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        self.stop()
        library, moved = OLD / "library", TEMP / "moved-library"
        shutil.move(library, moved)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(library), str(moved)], check=True, capture_output=True)
        self.check(self.start(), "0.161.0 runs with it")
        before = self.old_place()
        run = self.update()
        self.check(run.returncode != 0, "the update is undone", (run.stdout + run.stderr)[-900:])
        self.untouched("a junction", before)
        self.check(f"{library}: this is a link" in self.log(), "the log names the junction", self.log()[-1500:])
        self.check(f"{library}: this is a link" in self.service_errors(NIAC), "the event log names the junction", self.service_errors(NIAC))
        self.stop()
        os.rmdir(library)
        shutil.move(moved, library)
        self.start()
        before = self.old_place()
        run = self.update()
        self.wait_up(NIAC)
        self.check(run.returncode == 0 and self.version(NIAC) == "0.162.0", "with the real folder the update works", (run.stdout + run.stderr)[-1500:])
        self.arrived("after the real folder", ["first"], before)
        self.purge("after the real folder")

    def service_now(self) -> tuple[str, str, str]:
        """The service's state, its process and the release that runs in it."""
        told = subprocess.run(["sc.exe", "queryex", NIAC.service], capture_output=True, text=True, check=False).stdout
        state, pid = re.search(r"STATE\s*:\s*\d+\s+(\w+)", told), re.search(r"PID\s*:\s*([1-9]\d*)", told)
        release = ""
        if pid:
            with contextlib.suppress(OSError):
                image = windows.running_program(int(pid.group(1)))
                release = RELEASES.get(image.stat().st_size, "?") if image else "?"
        return (state.group(1) if state else "none", pid.group(1) if pid else "", release)

    def fails_late(self) -> None:
        self.say("a copy that fails after the service counts as running, in an update by 0.161.0 itself")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        big, locked = OLD / "library/pcaps/big.pcap", OLD / "library/zz-locked.pcap"
        big.parent.mkdir(parents=True, exist_ok=True)
        with big.open("wb") as file:
            for _ in range(5 * GIB // (64 << 20)):
                file.write(b"\xa5" * (64 << 20))
        locked.write_bytes(b"locked")
        before = self.old_place()
        seen, answered, done, begun = [], [], threading.Event(), time.monotonic()

        def watch() -> None:
            while not done.is_set():
                now = self.service_now()
                if not seen or seen[-1][1:] != now:
                    seen.append((time.monotonic() - begun, *now))
                if now[2] == "0.162.0":
                    with socket.socket() as probe:
                        probe.settimeout(0.3)
                        if probe.connect_ex(("127.0.0.1", NIAC.port)) == 0:
                            answered.append(now)
                time.sleep(0.2)

        create = ctypes.windll.kernel32.CreateFileW
        create.restype = ctypes.c_void_p
        handle = create(str(locked), 0x80000000, 0, None, 3, 0, None)  # read, and shared with nobody
        assert handle not in (None, ctypes.c_void_p(-1).value)
        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            run = self.update()
            time.sleep(45)  # longer than both of Windows' restarts
        finally:
            done.set()
            watcher.join()
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))
        print("      service:", *(f"{at:.1f} s {state} {pid} {release}" for at, state, pid, release in seen), sep="\n        ", flush=True)
        self.check(run.returncode != 0, "the update is undone", (run.stdout + run.stderr)[-900:])
        log = self.log()
        self.check("Still starting" in log and "waits for the update to be undone" in log, "the copy failed late", log[-1500:])
        processes = list(dict.fromkeys((pid, release) for _, _, pid, release in seen if pid and release))
        self.check(sum(release == "0.162.0" for _, release in processes) == 1 and all(release != "?" for _, release in processes),
                   "0.162.0 was started once, and not again during the undo", str(processes))
        self.check(not answered, "0.162.0 never listens after its copy failed", str(answered[:3]))
        waits = [later[0] - one[0] for one, later in zip(seen, seen[1:]) if one[1] == "STOP_PENDING" and one[3] == "0.162.0"]
        self.check(all(wait < 5 for wait in waits), "it stops at once when it is asked to", str(waits))
        self.untouched("a late failure", before)
        errors = self.service_errors(NIAC)
        self.check(str(locked) in errors or "zz-locked.pcap" in errors, "the event log names the file", errors)
        self.sign_in(NIAC, "after the late failure")
        locked.unlink()
        big.unlink()
        before = self.old_place()
        run = self.update()
        self.wait_up(NIAC)
        self.check(run.returncode == 0 and self.version(NIAC) == "0.162.0", "the next update works after it", (run.stdout + run.stderr)[-1500:])
        self.arrived("after the late failure", ["first"], before)
        self.purge("after the late failure")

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
        until = time.monotonic() + 420
        while not self.version(NIAC) and time.monotonic() < until:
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
    faulthandler.dump_traceback_later(28 * 60, exit=True)  # where a stuck run was
    getattr(move, sys.argv[1])()
    faulthandler.cancel_dump_traceback_later()
    sys.exit(1 if move.finish([]) else 0)
