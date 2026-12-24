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
from collections.abc import Callable, Iterator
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
LOCKED = OLD / "library/zz-locked.pcap"
WAITS = "waits for the update to be undone"
GIVES_UP = "No update was finished in ten minutes. Start the service again when it is"


class Watch:
    """What the service does, five times a second."""

    def __init__(self) -> None:
        self.seen: list[tuple[float, str, str, str]] = []
        self.answered: list[tuple[str, str, str]] = []
        self.done = threading.Event()

    def run(self, look: Callable[[], tuple[str, str, str]]) -> None:
        begun = time.monotonic()
        while not self.done.wait(0.2):
            now = look()
            if not self.seen or self.seen[-1][1:] != now:
                self.seen.append((time.monotonic() - begun, *now))
            if now[2] == "0.162.0":
                with socket.socket() as probe:
                    probe.settimeout(0.3)
                    if probe.connect_ex(("127.0.0.1", NIAC.port)) == 0:
                        self.answered.append(now)

    def processes(self) -> list[tuple[str, str]]:
        return list(dict.fromkeys((pid, release) for _, _, pid, release in self.seen if pid and release))

    def starts(self, release: str) -> int:
        """How many processes of release ran; one of an unknown release counts too."""
        return sum(one in (release, "?") for _, one in self.processes())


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
                if path != LOCKED and path.is_file() and path.name not in (".instance.lock", "niac.db") and path.stat().st_size < GIB:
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

    def next_by_hand(self, what: str) -> None:
        """The .msi after an undone update. 0.161.0 does not see its own service come up, so it
        counts that update as unfinished and never gets to another one."""
        ok, detail = self.msi("/i", TEMP / "new.msi")
        self.wait_up(NIAC)
        self.check(ok and self.version(NIAC) == "0.162.0", f"{what}: the .msi by hand works", detail)
        run = self.settle()
        # What the undoing replaced is kept on purpose.
        left = [p.name for p in windows.DATA.glob(".niac-update-*") if p.name != ".niac-update-replaced-data"]
        self.check(run.returncode == 0 and not left and self.version(NIAC) == "0.162.0", f"{what}: that ends the unfinished update",
                   f"exited {run.returncode}, {left}\n{(run.stdout + run.stderr)[-900:]}")

    def purge(self, when: str, folders: tuple[Path, ...] = (OLD, PROFILE / "AppData/Roaming/niac", NEW)) -> None:
        code = self.ps(r"Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | "
                       "Where-Object DisplayName -EQ 'NiAC' | ForEach-Object PSChildName").stdout.strip()
        self.uninstall(NIAC, Path(code), purge=True)
        left = [str(p) for p in folders if p.exists()]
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
        self.next_by_hand("after an undone update")
        self.arrived("after the next update", ["first", "second"], before, CHANGED)
        self.purge("after the next update")

    def untouched(self, what: str, before: dict[str, str]) -> None:
        """0.161.0 runs again with its data, and the copy left nothing."""
        self.wait_up(NIAC)
        self.check(self.version(NIAC) == "0.161.0", f"{what}: 0.161.0 runs again", self.service_errors(NIAC))
        now = self.old_place()
        self.check(now == before, f"{what}: 0.161.0 has all its data", json.dumps(sorted(set(now.items()) ^ set(before.items())))[:900])
        listed = self.runs(OLD)
        self.check(listed == ["first"], f"{what}: 0.161.0 has its run history", str(listed))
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
        self.check(f"{library}: this is a link".lower() in self.log().lower().replace("\\\\", "\\"), "the log names the junction", self.log()[-1500:])
        self.check(f"{library}: this is a link".lower() in self.service_errors(NIAC).lower(), "the event log names the junction", self.service_errors(NIAC))
        self.stop()
        os.rmdir(library)
        shutil.move(moved, library)
        self.start()
        before = self.old_place()
        self.next_by_hand("with the real folder")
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

    @contextlib.contextmanager
    def watched(self) -> Iterator[Watch]:
        watch = Watch()
        thread = threading.Thread(target=watch.run, args=(self.service_now,))
        thread.start()
        try:
            yield watch
        finally:
            watch.done.set()
            thread.join()
            print("      service:", *(f"{at:.1f} s {state} {pid} {release}" for at, state, pid, release in watch.seen), sep="\n        ", flush=True)

    @contextlib.contextmanager
    def copy_that_fails_late(self) -> Iterator[None]:
        """A large file, and after it one that nobody else may open."""
        big = OLD / "library/pcaps/big.pcap"
        big.parent.mkdir(parents=True, exist_ok=True)
        with big.open("wb") as file:
            for _ in range(5 * GIB // (64 << 20)):
                file.write(b"\xa5" * (64 << 20))
        LOCKED.write_bytes(b"locked")
        create = ctypes.windll.kernel32.CreateFileW
        create.restype = ctypes.c_void_p
        handle = create(str(LOCKED), 0x80000000, 0, None, 3, 0, None)  # read, and shared with nobody
        assert handle not in (None, ctypes.c_void_p(-1).value)
        try:
            yield
        finally:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))

    def waits(self, seconds: int) -> bool:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if WAITS in self.log():
                return True
            time.sleep(0.5)
        return False

    def end_updaters(self) -> None:
        self.ps("Get-CimInstance Win32_Process -Filter \"Name LIKE 'niac.exe%'\" | Where-Object CommandLine -Match ' update' | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")

    def installed(self) -> str:
        return RELEASES.get((windows.PROGRAMS / NIAC.binary).stat().st_size, "?")

    def settle(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(windows.PROGRAMS / NIAC.binary), "update", "--settle"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=600, check=False)

    def fails_late(self) -> None:
        self.say("a copy that fails after the service counts as running, in an update by 0.161.0 itself")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        with self.copy_that_fails_late():
            before = self.old_place()
            with self.watched() as watch:
                run = self.update()
                time.sleep(45)  # longer than both of Windows' restarts
        self.check(run.returncode != 0, "the update is undone", (run.stdout + run.stderr)[-900:])
        log = self.log()
        self.check("Still starting" in log and WAITS in log, "the copy failed late", log[-1500:])
        self.check(watch.starts("0.162.0") == 1, "0.162.0 was started once, and not again during the undo", str(watch.processes()))
        self.check(not watch.answered, "0.162.0 never listens after its copy failed", str(watch.answered[:3]))
        stops = [later[0] - one[0] for one, later in zip(watch.seen, watch.seen[1:]) if one[1] == "STOP_PENDING" and one[3] == "0.162.0"]
        self.check(all(took < 5 for took in stops), "it stops at once when it is asked to", str(stops))
        self.untouched("a late failure", before)
        errors = self.service_errors(NIAC)
        self.check("zz-locked.pcap" in errors and WAITS in errors, "the event log names the file and says that it waits", errors)
        self.sign_in(NIAC, "after the late failure")
        self.unlock()
        before = self.old_place()
        self.next_by_hand("after the late failure")
        self.arrived("after the late failure", ["first"], before)
        self.purge("after the late failure")

    def unlock(self) -> None:
        LOCKED.unlink()
        (OLD / "library/pcaps/big.pcap").unlink()

    def gives_up(self) -> None:
        self.say("a late failure whose updater is gone: the build waits 60 s instead of ten minutes")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        with self.copy_that_fails_late():
            before = self.old_place()
            with self.watched() as watch:
                updater = subprocess.Popen([str(windows.PROGRAMS / NIAC.binary), "update", "--source", str(TEMP / "releases")],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                waits = self.waits(300)
                self.end_updaters()
                updater.wait(30)
                time.sleep(60 + 45)  # its patience, and more than both of Windows' restarts
                state = self.service_now()[0]
            self.check(waits, "the service waits for the updater", self.log()[-1500:])
            self.check(state == "STOPPED", "it has ended without an updater", state)
            self.check(watch.starts("0.162.0") == 1, "Windows does not start it again", str(watch.processes()))
            log, errors = self.log(), self.service_errors(NIAC)
            self.check(GIVES_UP in log and GIVES_UP in errors, "both logs say what to do", log[-900:] + errors)
            run = self.settle()
            print("      settle exited", run.returncode, (run.stdout + run.stderr)[-600:], flush=True)
        self.untouched("after the abandoned update", before)
        self.unlock()
        self.purge("after the abandoned update", (NEW,))  # 0.161.0 is installed, and its purge does not know the old folders

    def rollback(self) -> None:
        self.say("a rollback that is cut off, and then a copy that fails late")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        run = self.update()
        self.wait_up(NIAC)
        self.check(run.returncode == 0 and self.version(NIAC) == "0.162.0", "0.161.0 updates itself", (run.stdout + run.stderr)[-900:])
        with self.copy_that_fails_late():
            before = self.old_place()
            (NEW / "update-request.json").write_text(json.dumps(
                {"action": "rollback", "trigger": "request", "requestedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "by": "admin"}))
            said = (TEMP / "rollback.txt").open("w+")
            updater = subprocess.Popen([str(windows.PROGRAMS / NIAC.binary), "update", "--scheduled"], stdout=said, stderr=subprocess.STDOUT)
            marker, until = NEW / "profile-copied", time.monotonic() + 300
            while marker.exists() and updater.poll() is None and time.monotonic() < until:
                time.sleep(0.002)
            updater.kill()
            updater.wait(30)
            self.end_updaters()
            time.sleep(5)
            said.seek(0)
            self.check(not marker.exists() and self.installed() == "0.162.0", "the rollback is cut off between the data and the program",
                       f"{self.installed()} is installed\n{said.read()[-900:]}")
            with self.watched() as watch:
                self.ps("Start-Service NiACSimulator -WarningAction SilentlyContinue")
                waits = self.waits(240)
                time.sleep(25)
                state = self.service_now()[0]
                self.check(waits and state == "RUNNING", "0.162.0 waits for the rollback to be finished", f"{state}\n{self.log()[-1500:]}")
                run = self.settle()
                time.sleep(30)
            print("      settle exited", run.returncode, (run.stdout + run.stderr)[-1500:], flush=True)
        # 0.161.0 cannot be seen to come up, so finishing means going forward again.
        self.wait_up(NIAC)
        self.check(run.returncode == 0 and self.version(NIAC) == "0.162.0", "0.162.0 is back", f"{self.version(NIAC)} runs")
        self.sign_in(NIAC, "after the finished rollback")
        self.arrived("after the finished rollback", ["first"], before)
        self.unlock()
        self.purge("after the finished rollback")

    def by_hand(self) -> None:
        self.say("the .msi by hand over 0.161.0, with a large library and a cut in the copy")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        before = self.old_place()
        big = OLD / "library/pcaps/big.pcap"
        big.parent.mkdir(parents=True, exist_ok=True)
        size = 6 * GIB
        with big.open("wb") as file:
            for _ in range(size // (64 << 20)):
                file.write(b"\xa5" * (64 << 20))
        # Room for the copy and its tenth and 1 GB more, so what the cut leaves counts.
        filler = Path(os.environ["SystemDrive"] + "\\") / "filler.bin"
        spare = shutil.disk_usage(NEW).free - size - size // 10 - GIB
        if spare > 0:
            made = subprocess.run(["fsutil", "file", "createnew", str(filler), str(spare)], capture_output=True, text=True, check=False)
            self.check(made.returncode == 0, "the disk has room for one copy only", made.stdout + made.stderr)
        begun, cuts, free = time.monotonic(), [], shutil.disk_usage(NEW).free
        part, copied = NEW / ".profile-copy.part", NEW / "library/pcaps/big.pcap"

        def cut() -> None:
            # Once the service counts as running, and the large file is under way.
            # The free space tells how far it is: a size asked for by name lags behind.
            while not cuts and time.monotonic() - begun < 240:
                time.sleep(0.2)
                if part.exists() and free - shutil.disk_usage(NEW).free > 2 * GIB and "Still starting" in self.log():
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

    # The cases below need the updater that keeps a release installed by hand.

    MUTE = Path(os.environ.get("SystemDrive", "C:") + "\\")

    def mute(self, *versions: str) -> None:
        """These releases run, but say another version: the updater never sees them come up."""
        for path in self.MUTE.glob("niac-mute-*"):
            path.unlink()
        for version in versions:
            (self.MUTE / f"niac-mute-{version}").touch()

    def restart(self) -> None:
        self.stop()
        self.ps("Start-Service NiACSimulator -WarningAction SilentlyContinue")

    def program(self) -> str:
        """The release that is installed, whatever it says when it runs."""
        try:
            ours = hashlib.sha256((windows.PROGRAMS / NIAC.binary).read_bytes()).hexdigest()
        except OSError:  # the installer is replacing it, or was stopped before it did
            return "none"
        for version in ("0.161.0", "0.162.0", "0.163.0"):
            built = TEMP / f"built/{version}/niac.exe"
            if built.exists() and hashlib.sha256(built.read_bytes()).hexdigest() == ours:
                return version
        return "?"

    def save(self, text: str) -> None:
        kept = NEW / "library/networks/kept.yaml"
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(text, encoding="utf-8")

    def saved(self) -> str:
        kept = NEW / "library/networks/kept.yaml"
        return kept.read_text(encoding="utf-8") if kept.exists() else "not there"

    def found(self) -> list[str]:
        """The command people are told to run, word for word."""
        run = self.ps("Get-ChildItem $env:ProgramData -Recurse -Depth 3 -Force -Filter attempt.json -ErrorAction SilentlyContinue | ForEach-Object FullName")
        return run.stdout.split("\n")[:-1] if run.stdout.strip() else []

    def task(self, name: str) -> str:
        run = self.ps(f"""$before = (Get-ScheduledTaskInfo -TaskName '{name}').LastRunTime
            Start-ScheduledTask -TaskName '{name}' -ErrorAction Stop
            $until = (Get-Date).AddSeconds(280)
            do {{ Start-Sleep 1; $info = Get-ScheduledTaskInfo -TaskName '{name}'; $state = (Get-ScheduledTask -TaskName '{name}').State }}
            while ((Get-Date) -lt $until -and ($state -ne 'Ready' -or $info.LastRunTime -eq $before))
            "$state $($info.LastTaskResult)" """)
        return (run.stdout + run.stderr).strip()

    def holds(self, what: str, release: str, text: str, unfinished: bool, detail: str = "") -> None:
        got = (self.program(), self.saved(), bool(self.found()))
        self.check(got == (release, text, unfinished), f"{what}: {release} with {text!r}, " + ("still unfinished" if unfinished else "and nothing is unfinished"),
                   f"{got} {detail}\n{self.status()}")

    def status(self) -> str:
        path = NEW / "update-status.json"
        return path.read_text(encoding="utf-8", errors="replace")[:900] if path.exists() else "no status"

    def aside(self, text: str) -> list[str]:
        return [str(p) for p in windows.DATA.glob(".niac-update-replaced-data/**/kept.yaml") if p.read_text(encoding="utf-8") == text]

    def search(self) -> None:
        self.say("the search command, with and without the file, for all four products")
        self.check(not self.found(), "it finds nothing where nothing is", str(self.found()))
        places = [windows.DATA / p for p in ("Seed/.seed-update-1", ".seed-update-1", ".stem-update-1", ".niac-update-1", "Trellis/.trellis-update-1", ".trellis-update-1")]
        for place in places:
            place.mkdir(parents=True, exist_ok=True)
            self.check(not self.found(), f"it does not take {place} for an unfinished update")
            (place / "attempt.json").write_text("{}")
            self.check(self.found() == [str(place / "attempt.json")], f"it finds the file in {place}", str(self.found()))
            shutil.rmtree(place)

    def kept(self) -> None:
        self.search()
        self.say("0.161.0's update is undone, and 0.162.0 is installed by hand")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        self.mute("0.162.0")
        run = self.update()
        self.mute()
        self.wait_up(NIAC)
        self.check(run.returncode != 0 and self.program() == "0.161.0" and bool(self.found()), "the update is undone, and not seen to be",
                   f"{self.program()} {self.found()}\n{(run.stdout + run.stderr)[-900:]}")
        ok, detail = self.msi("/i", TEMP / "new.msi")
        self.check(ok and self.wait_up(NIAC) and self.version(NIAC) == "0.162.0", "0.162.0 is installed by hand and answers", detail)
        self.save("by hand")
        self.mute("0.162.0")
        self.restart()
        self.holds("while it is not seen to come up, the task after a start changes nothing", "0.162.0", "by hand", True, self.task("NiAC Update after start"))
        self.mute()
        self.restart()
        self.wait_up(NIAC)
        self.holds("the task after a start ends it", "0.162.0", "by hand", False, self.task("NiAC Update after start"))
        for night in range(2):
            self.save(f"night {night}")
            self.holds("the daily task", "0.162.0", f"night {night}", False, self.task("NiAC Update"))
        ok, detail = self.msi("/i", TEMP / "next.msi")
        self.check(ok and self.wait_up(NIAC) and self.version(NIAC) == "0.163.0", "the next release by hand", detail)
        self.holds("after it", "0.163.0", "night 1", False)
        self.purge("after the next release")

    def newer(self) -> None:
        """0.162.0 to 0.163.0 only: both with the fix."""
        self.install(NIAC, TEMP / "new.msi", "0.162.0")
        self.set_up(NIAC)
        self.save("before")

    def second(self) -> None:
        self.say("0.163.0 is undone, and 0.162.0 runs but is not seen to")
        self.newer()
        self.mute("0.162.0", "0.163.0")
        run = self.update()
        self.holds("the undone update", "0.162.0", "before", True, f"exited {run.returncode} {(run.stdout + run.stderr)[-900:]}")
        for name in ("NiAC Update after start", "NiAC Update", "NiAC Update"):
            text = f"saved {time.monotonic():.0f}"
            self.save(text)
            self.holds(name, "0.162.0", text, True, self.task(name))
        self.mute()
        self.restart()
        self.wait_up(NIAC)
        self.holds("once it is seen", "0.162.0", text, False, self.task("NiAC Update after start"))
        self.sign_in(NIAC, "after it")
        self.purge("after the undone update")

    def cut(self) -> None:
        for mark in ("state.restoring", "restored.json", "reinstalled.json"):
            self.say(f"the updater ends once {mark} is there")
            self.newer()
            self.mute("0.163.0")
            updater = subprocess.Popen([str(windows.PROGRAMS / NIAC.binary), "update", "--source", str(TEMP / "releases")],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            until, wrote = time.monotonic() + 400, False
            while updater.poll() is None and time.monotonic() < until and not list(windows.DATA.glob(f".niac-update-*/{mark}")):
                if not wrote and self.program() == "0.163.0":
                    time.sleep(5)
                    self.save("on 0.163.0")
                    wrote = True
                time.sleep(0.005)
            ended = updater.poll() is None
            updater.kill()
            updater.wait(30)
            self.end_updaters()
            time.sleep(5)
            self.check(wrote and ended and bool(self.found()), f"it was cut off there, with {self.program()} and {self.saved()!r}", f"{wrote} {ended} {self.found()}")
            self.by_hand_if_gone()
            self.restart()
            said = self.task("NiAC Update after start")
            self.wait_up(NIAC)
            self.holds("the task after a start finishes the undoing", "0.162.0", "before", False, said)
            self.check(bool(self.aside("on 0.163.0")), "what was saved on 0.163.0 is kept aside", self.status())
            print("      status:", self.status(), flush=True)
            self.save("later")
            self.holds("the daily task", "0.162.0", "later", False, self.task("NiAC Update"))
            self.mute()
            self.purge(f"after {mark}")
            left = [str(p) for p in windows.DATA.glob(".niac-*")]
            print("      left beside the data folder:", left, flush=True)
            for path in left:
                shutil.rmtree(path, ignore_errors=True)

    def by_hand_if_gone(self) -> None:
        """The older package goes on after the newer one is removed. A cut between the two leaves no program."""
        time.sleep(20)  # Windows Installer finishes what it was asked for
        if self.program() != "none":
            return
        print("      NOTE: the cut left no program. What is there:", self.ps(
            "Get-Service NiACSimulator -ErrorAction SilentlyContinue | Out-String; Get-ScheduledTask 'NiAC*' | Out-String; "
            "Get-ChildItem \"$env:ProgramFiles\\NiAC\" -ErrorAction SilentlyContinue | Out-String; "
            "Get-ItemProperty 'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*' | Where-Object DisplayName -EQ 'NiAC' | "
            "Select-Object DisplayName, DisplayVersion | Out-String").stdout, flush=True)
        self.check(self.saved() == "before", "the older data is back all the same", self.saved())
        code = self.ps(r"Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | "
                       "Where-Object DisplayName -EQ 'NiAC' | ForEach-Object PSChildName").stdout.strip()
        if code:  # 0.163.0 is still on record, and an older .msi refuses to go over it
            ok, _ = self.msi("/i", TEMP / "new.msi")
            self.check(not ok, "the older .msi is refused while the newer release is on record")
            self.uninstall(NIAC, Path(code), purge=False)
        ok, detail = self.msi("/i", TEMP / "new.msi")
        self.check(ok and self.wait_up(NIAC), "uninstalled and installed again, the service is back", detail)
        self.check(self.saved() == "before", "with its data", self.saved())
        self.save("by hand")
        self.holds("the next nightly run after that", "0.162.0", "by hand", False, self.task("NiAC Update"))
        self.save("before")

    def undoing(self, *args: str) -> subprocess.Popen[bytes]:
        with (TEMP / "said.txt").open("wb") as out:
            return subprocess.Popen([str(windows.PROGRAMS / NIAC.binary), "update", *args], stdout=out, stderr=subprocess.STDOUT)

    def said(self) -> str:
        return (TEMP / "said.txt").read_text(encoding="utf-8", errors="replace")[-900:]

    def wait_newer(self, updater: subprocess.Popen[bytes], text: str) -> None:
        until = time.monotonic() + 200
        while self.program() != "0.163.0" and updater.poll() is None and time.monotonic() < until:
            time.sleep(0.2)
        time.sleep(8)
        self.save(text)

    def cut_often(self) -> None:
        self.say("an undoing that is cut off again and again, each time once the older data is back")
        self.newer()
        self.mute("0.163.0")
        live, mixed = NEW / "update-live.json", NEW / "update-mixed.json"
        for n in range(4):
            if n == 0:
                updater = self.undoing("--source", str(TEMP / "releases"))
                self.wait_newer(updater, "saved 0")
            else:
                updater = self.undoing("--settle")
            until = time.monotonic() + 400
            while updater.poll() is None and time.monotonic() < until and (not live.exists() or mixed.exists()):
                pass  # what follows takes milliseconds
            updater.kill()
            updater.wait(30)
            self.end_updaters()
            time.sleep(5)
            if not self.check(self.saved() == "before" and self.program() == "0.163.0", f"cut {n + 1}: the older data is back, 0.163.0 is still on",
                              f"{self.program()} {self.saved()} {self.said()}"):
                return
            # As if it had come a moment earlier, before the undoing noted that the data is back.
            for mark in [live, *windows.DATA.glob(".niac-update-*/restored.json")]:
                mark.unlink(missing_ok=True)
            self.restart()
            time.sleep(5)
            self.save(f"saved {n + 1}")
        run = self.settle()
        told = run.stdout + run.stderr
        print("     ", run.returncode, told[-1200:], flush=True)
        self.check(run.returncode != 0, "the next run stops", told[-900:])
        self.holds("nothing is replaced any more", "0.163.0", "saved 4", True)
        copies = {p.parent.parent.parent.name: p.read_text(encoding="utf-8") for p in windows.DATA.glob(".niac-update-*/*/library/networks/kept.yaml")}
        want = {"current": "saved 0", "since-1": "saved 1", "since-2": "saved 2", "since-3": "saved 3", "state": "before"}
        copies = {name: text for name, text in copies.items() if name in want}  # a cut may leave a half-made one beside them
        self.check(copies == want, "a copy from each time is there", str(copies))
        self.check("since-1" in told and "since-3" in told and self.service_now()[0] == "STOPPED", "it names them, and the service stays stopped",
                   str(self.service_now()))
        for first in windows.DATA.glob(".niac-update-*/since-1"):
            shutil.rmtree(first)
        run = self.settle()
        self.wait_up(NIAC)
        self.holds("with one copy removed it goes on", "0.162.0", "before", False, (run.stdout + run.stderr)[-900:])
        self.check(all(self.aside(f"saved {n}") for n in (0, 2, 3, 4)), "and every other copy is kept aside", self.status())
        self.mute()
        self.purge("after the cuts")

    def full_disk(self) -> None:
        self.say("a disk with too little room")
        self.newer()
        with (NEW / "library/big.bin").open("wb") as big:
            for _ in range(48):  # large, so that what is left is enough for the runner itself
                big.write(b"\xa5" * (64 << 20))
        filler = Path(os.environ["SystemDrive"] + "\\") / "filler.bin"

        def leave(mb: int) -> None:
            made = subprocess.run(["fsutil", "file", "createnew", str(filler), str(shutil.disk_usage(NEW).free - mb * (1 << 20))],
                                  capture_output=True, text=True, check=False)
            self.check(made.returncode == 0, f"the disk has {mb} MB left", made.stdout + made.stderr)

        pid = self.pid(NIAC)
        leave(2500)
        run = self.update()
        print("     ", run.returncode, (run.stdout + run.stderr)[-500:], flush=True)
        self.check(run.returncode != 0 and "MB free" in run.stdout + run.stderr and self.pid(NIAC) == pid, "it refuses, and the service was never stopped",
                   f"{pid} {self.pid(NIAC)}")
        self.holds("after that", "0.162.0", "before", False)
        filler.unlink()
        self.mute("0.163.0")
        updater = self.undoing("--source", str(TEMP / "releases"))
        self.wait_newer(updater, "mine")
        updater.kill()
        updater.wait(30)
        self.end_updaters()
        time.sleep(5)
        self.holds("the updater is ended", "0.163.0", "mine", True, self.said())
        leave(2500)
        run = self.settle()
        print("     ", run.returncode, (run.stdout + run.stderr)[-700:], flush=True)
        self.check(run.returncode != 0, "on a full disk it fails")
        self.holds("and nothing is replaced", "0.163.0", "mine", True)
        filler.unlink()
        run = self.settle()
        self.wait_up(NIAC)
        self.holds("with room again it is undone", "0.162.0", "before", False, (run.stdout + run.stderr)[-900:])
        self.check(bool(self.aside("mine")), "and the data is kept aside", self.status())
        self.mute()
        self.purge("after the full disk")

    def next_stays(self) -> None:
        """The next release is on, answers for three minutes, and comes up again after a restart of the service."""
        self.holds("the update", "0.163.0", "mine", False)
        self.check('"installed"' in self.status(), "the status says installed", self.status())
        pid = self.pid(NIAC)
        time.sleep(180)  # an update is undone one minute after a release that does not answer
        self.check(self.pid(NIAC) == pid and self.version(NIAC) == "0.163.0", "three minutes later the same process answers", f"{pid} {self.pid(NIAC)}")
        self.restart()
        self.wait_up(NIAC)
        self.holds("the task after a start changes nothing", "0.163.0", "mine", False, self.task("NiAC Update after start"))
        self.check(self.version(NIAC) == "0.163.0", "after a restart it is still the next release", self.service_errors(NIAC))
        self.sign_in(NIAC, "after the update")

    def stays_system(self) -> None:
        """The Install button, pressed in the browser: the page, the service, and NIAC's own task, which runs as SYSTEM."""
        self.say("main, and an administrator who presses Install for the next release")
        self.newer()
        exe, account = str(windows.PROGRAMS / NIAC.binary), self.ps("(Get-ScheduledTask -TaskName 'NiAC Update').Principal.UserId").stdout.strip()
        self.check(account in ("SYSTEM", "S-1-5-18"), "NIAC's task runs as SYSTEM", account)
        mode = subprocess.run([exe, "update", "--mode", "check", "--source", str(TEMP / "releases")], capture_output=True, text=True, check=False)
        self.check(mode.returncode == 0, "the source is saved", mode.stdout + mode.stderr)
        self.save("mine")
        got = self.browser(NIAC, "update", screenshot=str(TEMP / "update.png"))
        self.check(bool(got["ok"]), "Install is pressed in Settings, confirmed with the password, and accepted", json.dumps(got))
        until = time.monotonic() + 300
        while time.monotonic() < until and (self.version(NIAC) != "0.163.0" or '"installed"' not in self.status() or self.updating(NIAC)):
            time.sleep(2)
        self.check(self.version(NIAC) == "0.163.0", "the task updates main as SYSTEM, and the next release answers", f"{self.status()}\n{self.service_errors(NIAC)}")
        self.next_stays()
        self.purge("after it")

    def stays(self) -> None:
        """What a customer of 0.161.0 does: main's package by hand, and from then on updates by itself."""
        self.say("0.161.0 with data, then the package of main by hand")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        before = self.old_place()
        ok, detail = self.msi("/i", TEMP / "new.msi")
        self.check(ok and self.wait_up(NIAC) and self.version(NIAC) == "0.162.0", "main's package installs by hand", detail)
        self.arrived("after the package by hand", ["first"], before)
        self.save("mine")
        self.say("main updates itself to the next release")
        run = self.update()
        self.wait_up(NIAC)
        print("     ", (run.stdout + run.stderr)[-900:], flush=True)
        self.check(run.returncode == 0 and self.version(NIAC) == "0.163.0", "the update ends well, and the next release answers",
                   f"exited {run.returncode}, {self.version(NIAC)} answers\n{self.service_errors(NIAC)}")
        self.next_stays()
        listed = self.runs(NEW)
        self.check(listed == ["first"], "the run history is whole", str(listed))
        self.back_again()
        self.check(self.version(NIAC) == "0.162.0", "main answers again after going back", self.service_errors(NIAC))
        self.purge("after it")

    def forward(self) -> None:
        """Both releases have the provenance under its new name, and look for it there."""
        self.say("0.163.0 is undone, and then it is installed")
        self.newer()
        self.mute("0.163.0")
        run = self.update()
        self.wait_up(NIAC)
        self.holds("the undone update", "0.162.0", "before", False, f"exited {run.returncode} {(run.stdout + run.stderr)[-900:]}")
        self.check(run.returncode != 0 and "rolled back" in self.status(), "it says so", self.status())
        self.mute()
        self.save("mine")
        run = self.update()
        self.wait_up(NIAC)
        self.check(run.returncode == 0 and self.version(NIAC) == "0.163.0", "0.162.0 updates itself to 0.163.0", (run.stdout + run.stderr)[-900:])
        self.holds("the update", "0.163.0", "mine", False)
        self.sign_in(NIAC, "after the update")
        self.back_again()
        for n in range(2, 11):
            self.say(f"the same again, number {n}")
            self.save(f"round {n}")
            run = self.update()
            self.wait_up(NIAC)
            self.check(run.returncode == 0 and self.version(NIAC) == "0.163.0", "0.162.0 updates itself to 0.163.0", (run.stdout + run.stderr)[-900:])
            self.holds("the update", "0.163.0", f"round {n}", False)
            self.back_again()
        self.purge("after it")

    # What Windows Installer does over a version that is already on record.

    def records(self) -> list[str]:
        run = self.ps(r"Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | "
                      "Where-Object DisplayName -EQ 'NiAC' | ForEach-Object { \"$($_.PSChildName) $($_.DisplayVersion)\" }")
        return run.stdout.split("\n")[:-1] if run.stdout.strip() else []

    def log_installer(self) -> None:
        self.ps("New-Item -Force 'HKLM:\\Software\\Policies\\Microsoft\\Windows\\Installer' | Out-Null; "
                "Set-ItemProperty 'HKLM:\\Software\\Policies\\Microsoft\\Windows\\Installer' Logging voicewarmupx; Restart-Service msiserver -Force")

    def installer_logs(self, what: str) -> None:
        """Each log since the last look: how it was called, what it did with the files, and why it failed."""
        for folder in (Path("C:/Windows/Temp"), Path(os.environ["TEMP"])):
            for path in sorted(folder.glob("MSI*.LOG"), key=lambda p: p.stat().st_mtime):
                try:
                    lines = path.read_text(encoding="utf-16", errors="replace").splitlines()
                    path.unlink()
                except OSError as e:
                    print("      ", path, e, flush=True)
                    continue
                keep = [n for n, line in enumerate(lines) if re.search(
                    r"Command Line:|Component: (Binary|DataDir|Firewall|ServiceEnvironment);|Return value 3|MainEngineThread is returning|REINSTALL|"
                    r"Error \d+|MigrateFeatureStates|File: .*niac.exe|completed success|reconfigur|failed\.|source(list)?.*(invalid|not)|1706|1316", line)]
                bad = [n for n, line in enumerate(lines) if "Return value 3" in line][:1]
                keep = sorted(set(keep) | {m for n in bad for m in range(max(0, n - 14), n)})
                print(f"      log {what} {path.name}:", *[lines[n][:260] for n in keep[:60]], sep="\n        ", flush=True)

    def state(self) -> dict[str, object]:
        run = self.ps("$s = Get-CimInstance Win32_Service -Filter \"Name='NiACSimulator'\"; \"$($s.State) $($s.StartMode)\"; "
                      "(Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Services\\NiACSimulator' -ErrorAction SilentlyContinue).Environment -join ','; "
                      "@(Get-NetFirewallRule -DisplayName 'NiAC web interface' -ErrorAction SilentlyContinue).Count; "
                      "(Get-ScheduledTask 'NiAC*' | Sort-Object TaskName | ForEach-Object { \"$($_.TaskName):$($_.State)\" }) -join ','; "
                      "(Get-Acl 'C:\\ProgramData\\NiAC').Sddl")
        return {"program": self.program(), "answers": self.version(NIAC), "windows": run.stdout.split("\n")[:-1], "saved": self.saved(), "records": self.records()}

    def repair(self) -> None:
        import winreg
        self.log_installer()
        self.say("A: the updater is ended after 0.163.0 is on, before it is seen to answer")
        self.newer()
        self.mute("0.163.0")
        updater = self.undoing("--source", str(TEMP / "releases"))
        until = time.monotonic() + 200
        while self.program() != "0.163.0" and time.monotonic() < until:
            time.sleep(0.3)
        time.sleep(15)
        updater.kill()
        updater.wait(30)
        self.end_updaters()
        self.mute()
        self.restart()
        self.wait_up(NIAC)
        self.save("on 0.163.0")
        self.check(self.version(NIAC) == "0.163.0" and bool(self.found()), "0.163.0 answers, and the update is unfinished", str(self.state()))
        self.installer_logs("of the update")
        for name in ("NiAC Update after start", "NiAC Update"):
            self.holds(name, "0.163.0", "on 0.163.0", False, self.task(name))
            self.check(self.version(NIAC) == "0.163.0", "the service answers after it", str(self.state()))
            self.installer_logs(name)
        self.cleared()

        self.say("B: cut at the start of the installer, then 0.163.0 by hand")
        self.newer()
        updater = self.undoing("--source", str(TEMP / "releases"))
        until = time.monotonic() + 200
        while not self.gone() and updater.poll() is None and time.monotonic() < until:
            time.sleep(0.002)
        time.sleep(1)
        updater.kill()
        updater.wait(30)
        self.ps("Stop-Process -Name msiexec -Force")
        self.end_updaters()
        time.sleep(20)
        print("      after the cut:", self.state(), flush=True)
        self.installer_logs("of the cut")
        ok, detail = self.msi("/i", TEMP / "next.msi")
        self.check(ok and self.wait_up(NIAC) and self.version(NIAC) == "0.163.0", "0.163.0 by hand answers", detail)
        self.installer_logs("by hand")
        for name in ("NiAC Update", "NiAC Update"):
            self.save("by hand")
            self.holds(name, "0.163.0", "by hand", False, self.task(name))
            self.check(self.version(NIAC) == "0.163.0", "the service answers after it", str(self.state()))
            self.installer_logs(name)
        self.cleared()

        for mode in ("", "amus", "vamus"):
            for package in (TEMP / "next.msi", TEMP / "releases/v0.163.0/niac-0.163.0-windows-amd64.msi"):
                self.say(f"C: {package.name} over itself, with niac.exe moved aside, REINSTALLMODE={mode or 'not set'}")
                self.install(NIAC, TEMP / "next.msi", "0.163.0")
                self.save("mine")
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\NiACSimulator", 0, winreg.KEY_SET_VALUE) as key:
                    winreg.SetValueEx(key, "Environment", 0, winreg.REG_MULTI_SZ, ["NIAC_PROOF=kept"])
                before = self.state()
                self.stop()
                exe = windows.PROGRAMS / NIAC.binary
                exe.rename(str(exe) + ".old")
                begun = time.monotonic()
                more = ["REINSTALL=ALL", f"REINSTALLMODE={mode}"] if mode else []
                ok, detail = self.msi("/i", package, "/norestart", "REBOOT=ReallySuppress", "FIREWALL=1", "TRUSTCERT=0", "OPENSETUP=0", *more)
                print(f"      {ok} after {time.monotonic() - begun:.0f} s: {detail[:30]!r}", flush=True)
                self.wait_up(NIAC)
                after = self.state()
                self.check(ok and before == after, "everything is as it was", f"{before}\n        {after}")
                if not ok:
                    log = self.logs / f"{package.stem}-i.log"
                    lines = log.read_text(encoding="utf-16", errors="replace").splitlines()
                    bad = [n for n, line in enumerate(lines) if "Return value 3" in line][:1]
                    print("      why:", *[lines[m][:260] for n in bad for m in range(max(0, n - 16), n + 1)], sep="\n        ", flush=True)
                self.cleared()

    RELEASED = "niac-0.163.0-windows-amd64.msi"

    def cut_at_start(self) -> None:
        """An ordinary update is cut off once its installer has begun: no program, and nothing on record."""
        self.newer()
        updater = self.undoing("--source", str(TEMP / "releases"))
        until = time.monotonic() + 200
        while not self.gone() and updater.poll() is None and time.monotonic() < until:
            time.sleep(0.002)
        time.sleep(1)
        updater.kill()
        updater.wait(30)
        self.ps("Stop-Process -Name msiexec -Force")
        self.end_updaters()
        time.sleep(20)
        self.check(self.gone() and bool(self.found()), "it was cut off without a program", str(self.state()))

    def by_hand(self, name: str) -> None:
        package = TEMP / "downloads" / name
        package.parent.mkdir(exist_ok=True)
        shutil.copyfile(TEMP / "releases/v0.163.0" / self.RELEASED, package)
        ok, detail = self.msi("/i", package)
        self.check(ok and self.wait_up(NIAC) and self.version(NIAC) == "0.163.0", f"{name} by hand answers", detail)
        self.save("by hand")

    def two_runs(self) -> None:
        before = self.state()
        for name in ("NiAC Update", "NiAC Update"):
            self.holds(name, "0.163.0", "by hand", False, self.task(name))
            self.wait_up(NIAC)
            self.check(self.state() == before, "everything is as it was", f"{before}\n        {self.state()}")

    def guide(self) -> None:
        for name in (self.RELEASED,):
            self.say("the guide: a file saved as (1) gets its own name back before it is opened")
            self.cut_at_start()
            self.by_hand(name)
            self.two_runs()
            self.sign_in(NIAC, "after it")
            self.cleared()

    def repaired(self) -> None:
        import winreg
        for name in ("niac-0.163.0-windows-amd64 (1).msi", "next.msi"):
            self.say(f"cut at the start of the installer, then 0.163.0 by hand as {name}")
            self.cut_at_start()
            self.by_hand(name)
            self.two_runs()
            self.sign_in(NIAC, "after it")
            left = [str(p) for p in windows.DATA.glob(".niac-update-*/**/as-installed")]
            self.check(not left, "no renamed package is left", str(left))
            self.cleared()

        self.say("the updater is ended after 0.163.0 is on, before it is seen to answer")
        self.newer()
        self.mute("0.163.0")
        updater = self.undoing("--source", str(TEMP / "releases"))
        until = time.monotonic() + 200
        while self.program() != "0.163.0" and time.monotonic() < until:
            time.sleep(0.3)
        time.sleep(15)
        updater.kill()
        updater.wait(30)
        self.end_updaters()
        self.mute()
        self.restart()
        self.wait_up(NIAC)
        self.save("by hand")
        self.two_runs()
        self.cleared()

        self.say("the repair fails for another reason: the kept package is damaged")
        self.cut_at_start()
        self.by_hand(self.RELEASED)
        kept = [p for p in windows.DATA.glob(".niac-update-*/**/" + self.RELEASED)]
        self.check(len(kept) == 1, "the update kept its package", str(kept))
        whole = kept[0].read_bytes()
        kept[0].write_bytes(whole[:4096])
        before = self.state()
        run = self.settle()
        self.wait_up(NIAC)
        self.check(run.returncode != 0 and "exit status" in run.stdout + run.stderr and self.state() == before and bool(self.found()),
                   "the repair failed, and the service answers", f"{run.returncode} {(run.stdout + run.stderr)[-900:]} {self.state()}")
        print("      it said:", (run.stdout + run.stderr)[-500:], flush=True)
        kept[0].write_bytes(whole)
        self.two_runs()
        self.cleared()

        self.say("two versions on record, and only the older one is removed, as Settings does")
        self.cut_at_start()
        self.by_hand(self.RELEASED)
        before = self.state()
        print("      before:", before, flush=True)
        older = [r.split()[0] for r in self.records() if r.endswith(" 0.162.0")]
        if self.check(len(older) == 1, "0.162.0 is still on record", str(self.records())):
            trusted = "(Get-ChildItem Cert:\\LocalMachine\\Root | Where-Object Subject -Match 'NiAC|NIAC|Mustard').Count"
            print("      trusted before:", self.ps(trusted).stdout.strip(), flush=True)
            ok, detail = self.msi("/x", Path(older[0]))
            print(f"      removed while the update is unfinished: {ok} {detail[-500:]}", flush=True)
            print("      trusted after:", self.ps(trusted).stdout.strip(), "unfinished:", self.found(), flush=True)
            for log in self.logs.glob(older[0] + "*"):
                lines = log.read_text(encoding="utf-16", errors="replace").splitlines()
                print(*[n[:400] for n in lines if re.search(r"CheckUpdate|UntrustCert|RemoveUpdateTask|WixQuietExec|Component: Binary|another client", n)][:60], sep="\n        ", flush=True)
            if not ok:
                self.two_runs()
                self.log_installer()
                ok, detail = self.msi("/x", Path(older[0]))
                print(f"      removed after the update is settled: {ok} {detail[-500:]}", flush=True)
            self.wait_up(NIAC)
            after = self.state()
            print("      after:", after, flush=True)
            self.check(after["answers"] == "0.163.0" and after["program"] == "0.163.0", "0.163.0 still runs", str(after))
            self.check(after["windows"] == before["windows"], "its service, rule and tasks are there", f"{before}\n        {after}")
        self.cleared()

        self.say("two versions on record, and a later one is installed over both")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        cut = subprocess.Popen(["msiexec.exe", "/i", str(TEMP / "new.msi"), "/qn"])
        until = time.monotonic() + 200
        while not self.gone() and cut.poll() is None and time.monotonic() < until:
            time.sleep(0.002)
        subprocess.run(["taskkill.exe", "/F", "/IM", "msiexec.exe"], capture_output=True, check=False)
        time.sleep(20)
        self.check(self.gone(), "it was cut off without a program", str(self.records()))
        self.install(NIAC, TEMP / "new.msi", "0.162.0 by hand")
        print("      on record:", self.records(), flush=True)
        self.install(NIAC, TEMP / "next.msi", "0.163.0 over them")
        self.check(len(self.records()) == 1, "one version is on record", str(self.records()))
        self.cleared()

    TRUSTED = "(Get-ChildItem Cert:\\LocalMachine\\Root | Where-Object Subject -Match 'NiAC|NIAC|Mustard').Count"
    PLANTED = (windows.DATA / ".niac-rollback/planted.txt", PROFILE / ".niac/planted.txt")

    def plant_purged(self) -> None:
        """What only a purge removes, made the way the updater and an earlier release make it."""
        for path in self.PLANTED:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("planted")
        self.ps("$a = New-Object Security.AccessControl.DirectorySecurity; "
                "$a.SetSecurityDescriptorSddlForm('O:BAG:SYD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'); "
                f"Set-Acl -LiteralPath '{self.PLANTED[0].parent}' -AclObject $a")

    def everything(self) -> dict[str, object]:
        return {**self.state(), "pid": self.pid(NIAC), "trusted": self.ps(self.TRUSTED).stdout.strip(), "planted": [p.exists() for p in self.PLANTED],
                "path": "NiAC" in self.ps("[Environment]::GetEnvironmentVariable('Path', 'Machine')").stdout}

    def registered(self) -> bool:
        import winreg
        root = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as keys:
            for n in range(winreg.QueryInfoKey(keys)[0]):
                try:
                    with winreg.OpenKey(keys, winreg.EnumKey(keys, n)) as key:
                        if winreg.QueryValueEx(key, "DisplayName")[0] == "NiAC":
                            return True
                except OSError:
                    continue
        return False

    def two_entries(self, first: str, second: str) -> None:
        """The installer of the second is cut off once the first is off the record, then run again by hand."""
        self.install(NIAC, TEMP / first, first)
        self.set_up(NIAC)
        cut = subprocess.Popen(["msiexec.exe", "/i", str(TEMP / second), "/qn"])
        until = time.monotonic() + 200
        while self.registered() and cut.poll() is None and time.monotonic() < until:
            time.sleep(0.01)
        subprocess.run(["taskkill.exe", "/F", "/IM", "msiexec.exe"], capture_output=True, check=False)
        time.sleep(20)
        self.check(not self.records(), "it was cut off with neither version on record", str(self.records()))
        self.install(NIAC, TEMP / second, f"{second} by hand")
        self.check(len(self.records()) == 2, "two versions are on record", str(self.records()))
        self.save("mine")
        self.plant_purged()

    def drop(self, version: str, *properties: str) -> list[str]:
        """Removes one entry, as Settings does; returns the actions that ran."""
        code = next(r.split()[0] for r in self.records() if r.endswith(" " + version))
        begun = time.monotonic()
        ok, detail = self.msi("/x", Path(code), *properties)
        self.check(ok, f"the entry of {version} can be removed" + (" with " + " ".join(properties) if properties else ""), detail)
        print(f"      it took {time.monotonic() - begun:.0f} s", flush=True)
        return self.actions(self.logs / f"{code}-x.log")

    def actions(self, log: Path) -> list[str]:
        text = log.read_text(encoding="utf-16", errors="replace")
        for line in text.splitlines():
            if re.search(r"Component: Binary;|another client|another product", line):
                print("       ", line[:260], flush=True)
        ran = re.findall(r"Executing op: CustomActionSchedule\(Action=(\w+)", text)
        print("      ran:", *ran, flush=True)
        return ran

    def same(self, before: dict[str, object], what: str) -> None:
        after = self.everything()
        differs = {k: (before[k], after[k]) for k in before if k != "records" and before[k] != after[k]}
        self.check(not differs and len(after["records"]) == 1, what, f"{differs} {after['records']}")

    def all_gone(self, purged: bool) -> None:
        now = self.everything()
        windows_left = [line for line in now["windows"][:4] if line.strip() not in ("", "0")]
        self.check(now["program"] == "none" and not now["answers"] and not now["records"] and not windows_left and now["trusted"] == "0" and not now["path"],
                   "program, service, rule, tasks, trust and PATH are gone", str(now))
        self.check(NEW.exists() != purged and now["planted"] == [not purged] * 2, "the data is gone too" if purged else "the data is kept", str(now))
        shutil.rmtree(NEW, ignore_errors=True)
        for path in self.PLANTED:
            shutil.rmtree(path.parent, ignore_errors=True)

    STEPS = ("CheckUpdate", "StopProduct", "PurgeUpdater", "PurgeProfile", "UntrustCert", "RemoveUpdateTask", "RemoveBootTask")

    def entries(self) -> None:
        for properties in ((), ("PURGE=1",)):
            self.say("two versions on record, both with the fix; the older one goes first " + " ".join(properties))
            self.two_entries("new.msi", "next.msi")
            before = self.everything()
            print("      before:", before, flush=True)
            ran = self.drop("0.162.0", *properties)
            self.check(not set(ran) & set(self.STEPS), "none of the steps ran", str(ran))
            self.same(before, "everything is as it was, the service's process too")
            if not properties:
                self.two_entries_run()
            self.drop("0.163.0", *properties)
            self.all_gone(bool(properties))

        self.say("two versions on record, both with the fix; the newer one goes first")
        self.two_entries("new.msi", "next.msi")
        before = self.everything()
        self.drop("0.163.0")
        self.same(before, "everything is as it was, the service's process too")
        self.drop("0.162.0", "PURGE=1")
        self.all_gone(True)

        self.say("the ordinary ways, with a package from before the fix and one with it")
        ran: dict[str, list[list[str]]] = {}
        for package, version in (("old.msi", "0.161.0"), ("new.msi", "0.162.0")):
            ran[version] = []
            for properties in ((), ("PURGE=1",)):
                self.install(NIAC, TEMP / package, version)
                ran[version].append(self.actions(self.logs / f"{Path(package).stem}-i.log"))
                self.set_up(NIAC)
                self.plant_purged()
                ran[version].append(self.drop(version, *properties))
                self.all_gone(bool(properties))
        self.check(ran["0.161.0"] == ran["0.162.0"], "the same actions ran, in the same order", str(ran))
        over = []
        for first, second in (("old.msi", "new.msi"), ("new.msi", "next.msi")):
            self.install(NIAC, TEMP / first, first)
            self.set_up(NIAC)
            self.save("mine")
            before = self.everything()
            self.install(NIAC, TEMP / second, f"{second} over it")
            over.append(self.actions(self.logs / f"{Path(second).stem}-i.log"))
            after = self.everything()
            self.check(all(before[k] == after[k] for k in ("windows", "saved", "trusted", "path")) and len(after["records"]) == 1,
                       "the update keeps service, rule, tasks, trust and data", f"{before}\n        {after}")
            self.cleared()
        self.check(over[0] == over[1], "both updates ran the same actions", str(over))

    def two_entries_run(self) -> None:
        said = self.task("NiAC Update")
        self.check(said == "Ready 0" and self.version(NIAC) == "0.163.0", "the nightly run still works", said)

    def entries_old(self) -> None:
        self.say("the older entry is from before the fix")
        self.two_entries("old.msi", "new.msi")
        before = self.everything()
        print("      before:", before, flush=True)
        self.drop("0.161.0")
        print("      at once:", self.pid(NIAC), repr(self.version(NIAC)), flush=True)
        begun = time.monotonic()
        self.wait_up(NIAC)
        print(f"      it answered after {time.monotonic() - begun:.0f} s", flush=True)
        after = self.everything()
        print("      after:", after, flush=True)
        self.check(after["answers"] == "0.162.0" and after["saved"] == "mine", "0.162.0 answers, with its data", str(after))

        self.say("without its tasks: Install in Settings")
        looked = subprocess.run([str(windows.PROGRAMS / NIAC.binary), "update", "--mode", "check", "--source", str(TEMP / "releases")],
                                capture_output=True, text=True, check=False)
        print("     ", (looked.stdout + looked.stderr)[-400:], flush=True)
        shots = TEMP / "proof-logs"
        shots.mkdir(exist_ok=True)
        pressed = self.browser(NIAC, "update", ignoreCertificate=True, screenshot=str(shots / "settings.png"))
        print("      pressed:", json.dumps(pressed), flush=True)
        time.sleep(60)
        print("      a minute later:", self.version(NIAC), (NEW / "update-request.json").exists(), self.status(), flush=True)
        for log in (NEW / "logs").glob("*"):
            print(*[line[:400] for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if "trigger" in line], sep="\n        ", flush=True)

        self.say("the same .msi by hand brings them back")
        self.install(NIAC, TEMP / "new.msi", "0.162.0 again")
        again = self.everything()
        self.check(again["windows"] == before["windows"] and again["trusted"] == before["trusted"], "tasks and trust are back", f"{before}\n        {again}")
        self.cleared()

        for first in ("old.msi", "new.msi"):
            if first == "new.msi":
                self.say("two versions on record, removed with PURGE=1, the older from before the fix")
                self.two_entries("old.msi", "new.msi")
                self.drop("0.161.0", "PURGE=1")
                print("      after:", self.everything(), flush=True)
                self.cleared()
                continue
            self.say("two versions on record, and an update in place")
            self.two_entries("old.msi", "new.msi")
            run = subprocess.run([str(windows.PROGRAMS / NIAC.binary), "update", "--source", str(TEMP / "releases")],
                                 capture_output=True, text=True, check=False, timeout=900)
            self.wait_up(NIAC)
            now = self.everything()
            self.check(run.returncode == 0 and now["answers"] == "0.163.0" and [r.split()[1] for r in now["records"]] == ["0.163.0"] and now["saved"] == "mine",
                       "0.163.0 answers, with the data, and is the only one on record", f"{run.returncode} {(run.stdout + run.stderr)[-600:]} {now}")
            self.cleared()

    def wait_idle(self) -> None:
        """Until no installation holds Windows Installer."""
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenMutexW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        until = time.monotonic() + 120
        while time.monotonic() < until and (held := kernel.OpenMutexW(0x00100000, False, "Global\\_MSIExecute")):
            kernel.CloseHandle(held)
            time.sleep(1)

    def cleared(self) -> None:
        for _ in range(2):  # Windows may only now undo a removal that was cut off
            for record in self.records():
                ok, detail = self.msi("/x", Path(record.split()[0]), "PURGE=1")
                self.check(ok, f"{record} can be removed", detail)
        self.check(not self.records() and not NEW.exists(), "nothing is left on record", f"{self.records()} {NEW.exists()}")
        for path in [*windows.DATA.glob(".niac-*"), NEW, windows.PROGRAMS / "NiAC"]:
            shutil.rmtree(path, ignore_errors=True)

    def back_again(self) -> None:
        text = self.saved()
        self.say("and back to 0.162.0, as an administrator asks for it")
        (NEW / "update-request.json").write_text(json.dumps(
            {"action": "rollback", "version": "0.162.0", "trigger": "request", "requestedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "by": "admin"}))
        said = self.task("NiAC Update")
        self.wait_up(NIAC)
        self.holds("the rollback", "0.162.0", text, False, said)

    def threads(self) -> None:
        self.say("listing the installed packages, with each call on its own thread and with all on one")
        self.install(NIAC, TEMP / "new.msi", "0.162.0")
        run = subprocess.run([str(TEMP / "threads.exe")], capture_output=True, text=True, check=False, timeout=600)
        print(run.stdout, run.stderr, flush=True)
        self.check(run.returncode == 0, "it ran")
        self.uninstall(NIAC, TEMP / "new.msi", purge=True)

    def gone(self) -> bool:
        return not (windows.PROGRAMS / NIAC.binary).exists()

    def cut_update(self) -> None:
        """An ordinary update moves the program aside before its installer runs."""
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        for when, by_hand in (("before the installer", "newer"), ("before the installer", "uninstall"), ("inside the installer", "uninstall")):
            self.say(f"an ordinary update is cut off {when}; by hand: {by_hand}")
            self.newer()
            busy = None
            if when == "before the installer":  # another installation is under way, and the updater waits for it
                busy = kernel.CreateMutexW(None, True, "Global\\_MSIExecute")
                self.check(bool(busy) and ctypes.get_last_error() == 0, "Windows Installer is busy", str(ctypes.get_last_error()))
            updater = self.undoing("--source", str(TEMP / "releases"))
            until = time.monotonic() + 200
            while not self.gone() and updater.poll() is None and time.monotonic() < until:
                time.sleep(0.002)
            time.sleep(4 if busy else 1)
            was = self.gone(), updater.poll() is None
            updater.kill()
            updater.wait(30)
            self.ps("Stop-Process -Name msiexec -Force")
            self.end_updaters()
            if busy:
                kernel.ReleaseMutex(busy)
                kernel.CloseHandle(busy)
            time.sleep(20)
            print("      what is there:", self.ps(
                "Get-ChildItem \"$env:ProgramFiles\\NiAC\" -ErrorAction SilentlyContinue | Out-String; "
                "Get-ItemProperty 'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*' | Where-Object DisplayName -EQ 'NiAC' | "
                "Select-Object DisplayName, DisplayVersion | Out-String").stdout, flush=True)
            self.check(was == (True, True) and bool(self.found()), f"it was cut off there, with {self.program()} and {self.saved()!r}",
                       f"{was} {self.found()}\n{self.said()}")
            if self.gone():
                self.restart()
                self.check(not self.version(NIAC), "without its program the service does not start")
            release, package = ("0.163.0", "next.msi") if by_hand == "newer" else ("0.162.0", "new.msi")
            code = self.ps(r"Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | "
                           "Where-Object DisplayName -EQ 'NiAC' | ForEach-Object PSChildName").stdout.strip()
            print("      on record:", code or "nothing", flush=True)
            if by_hand == "uninstall" and code:
                self.uninstall(NIAC, Path(code), purge=False)
            ok, detail = self.msi("/i", TEMP / package)
            self.check(ok and self.wait_up(NIAC) and self.version(NIAC) == release, f"{release} by hand answers", detail)
            self.check(self.saved() == "before", "with its data", self.saved())
            if by_hand == "newer":  # the same .msi once more, over a release in order
                ok, _ = self.msi("/i", TEMP / package)
                text = (self.logs / f"{Path(package).stem}-i.log").read_text(encoding="utf-16", errors="replace").splitlines()
                why = [line for n, line in enumerate(text) if any("Return value 3" in later or "MainEngineThread is returning" in later for later in text[n:n + 12])]
                print("      the same .msi again:", ok, "\n        ".join(why[-60:]), flush=True)
                self.wait_up(NIAC)
            self.save("by hand")
            self.holds("the next nightly run", release, "by hand", False, self.task("NiAC Update"))
            for name in ("NiAC Update after start", "NiAC Update"):
                text = f"saved {time.monotonic():.0f}"
                self.save(text)
                self.holds(name, release, text, False, self.task(name))
            self.sign_in(NIAC, "after it")
            self.purge("after the cut update")
            for path in windows.DATA.glob(".niac-*"):
                print("      left beside the data folder:", path, flush=True)
                shutil.rmtree(path, ignore_errors=True)

    def recorded(self) -> list[str]:
        """The versions on record, read fast enough to cut between two of them."""
        import winreg
        found = []
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall") as root:
            for n in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, n)) as key:
                        if winreg.QueryValueEx(key, "DisplayName")[0] == "NiAC":
                            found.append(winreg.QueryValueEx(key, "DisplayVersion")[0])
                except OSError:  # it has no name, or was removed just now
                    continue
        return sorted(found)

    def power(self) -> None:
        subprocess.run(["taskkill", "/F", "/IM", "msiexec.exe", "/IM", "niac.exe", "/IM", "niac.exe.old", "/IM", "niac.exe.old1"], capture_output=True, check=False)

    def finish_cut(self) -> None:
        """A cut at each point where there may be no program, and whether the task after a start brings NIAC back."""
        self.log_installer()
        restored = lambda: bool(list(windows.DATA.glob(".niac-update-*/restored.json")))
        self.cut_off("an update, before its installer", self.gone, held=True)
        self.cut_off("an update, as its installer begins", self.gone)
        self.cut_off("an update, once 0.162.0 is off the record", lambda: "0.162.0" not in self.recorded())
        self.cut_off("an update, once 0.163.0 is on the record", lambda: "0.163.0" in self.recorded())
        self.cut_off("an undo, before 0.163.0 is removed", lambda: restored() and self.gone(), undo=True)
        self.cut_off("an undo, between the two packages", lambda: restored() and not self.recorded(), undo=True)
        self.check(self.cleaned > 0, "an entry that Windows had put back was removed at least once")

    def finish_cut_recorded(self) -> None:
        """The cut that depends on the moment, again and again: as the new release gets onto the record, and a little later each time."""
        self.log_installer()
        for wait in (0, 0, 0, 0.01, 0.02, 0.05, 0.05):
            def recorded(wait: float = wait) -> bool:
                if "0.163.0" not in self.recorded():
                    return False
                time.sleep(wait)
                return True
            self.cut_off(f"an update, {wait} s after 0.163.0 is on the record", recorded)
        for _ in range(2):
            self.cut_off("an update, once 0.163.0 is on the record, and an administrator updates again before the task has run",
                         lambda: "0.163.0" in self.recorded(), by_hand=True)

    def finish_cut_program(self) -> None:
        """The same with a damaged program, with a closed firewall, and with a second cut."""
        self.log_installer()
        program, built = windows.PROGRAMS / NIAC.binary, (TEMP / "built/0.163.0/niac.exe").read_bytes()
        restored = lambda: bool(list(windows.DATA.glob(".niac-update-*/restored.json")))
        self.cut_off("an update, and niac.exe is empty", self.gone, then=lambda: program.write_bytes(b""))
        self.cut_off("an update, and a third of niac.exe is there", self.gone, then=lambda: program.write_bytes(built[: len(built) // 3]))
        self.cut_off("an undo between the two packages, with the firewall closed", lambda: restored() and not self.recorded(), undo=True, firewall="0")
        self.check(self.cleaned > 0, "an entry that Windows had put back was removed at least once")

        def again() -> None:
            self.ps("Start-ScheduledTask -TaskName 'NiAC Update after start'")
            until, back = time.monotonic() + 200, False
            while time.monotonic() < until and not (back and self.gone()):
                back = back or not self.gone()
                time.sleep(0.002)
            self.check(back and self.gone(), "it is cut off again, while the task finishes the update")
            self.power()
            self.ps("Stop-ScheduledTask -TaskName 'NiAC Update after start'")
            time.sleep(3)
        self.cut_off("an update, and the task that finishes it", self.gone, then=again)

    def finish_cut_rollback(self) -> None:
        """An administrator's rollback that is cut off, and what the task must leave alone."""
        self.log_installer()
        self.cut_off("a rollback, as its installer begins", self.gone, back=True)
        self.cut_off("a rollback, between the two packages", lambda: not self.recorded(), back=True)
        self.say("no update is unfinished, and there is no niac.exe")
        self.newer()
        folder, program = windows.PROGRAMS / "NiAC", windows.PROGRAMS / NIAC.binary
        self.stop()
        shutil.copy(program, folder / "niac.exe.old")
        (folder / "niac.exe.old.json").write_text('{"version":"0.162.0","firewall":true}')
        program.unlink()
        said = self.after_start()
        self.check(self.gone(), "the task leaves it alone", said)
        self.check("no unfinished update is on record" in said and "install the newest package" in said, "the event log says why, and what to do", said)
        self.install(NIAC, TEMP / "next.msi", "0.163.0")
        said = self.after_start()
        self.check(self.program() == "0.163.0" and self.version(NIAC) == "0.163.0", "0.163.0 installed by hand stays", said)
        self.after_start()  # the last run still ran from it
        self.check(not list(folder.glob("niac.exe.old*")), "nothing of the record is left", str(list(folder.glob("*"))))
        self.cleared()

    cleaned = 0

    def finish_cut_repair(self) -> None:
        """What goes missing while the other entry is removed comes back, and without the installed release's package nothing is touched."""
        self.log_installer()
        between = lambda: bool(list(windows.DATA.glob(".niac-update-*/restored.json"))) and not self.recorded()
        # The tool for the firewall takes seconds, so this one is ready and waits by itself.
        rule = ["powershell.exe", "-NoProfile", "-Command", "$rules = (New-Object -ComObject HNetCfg.FwPolicy2).Rules; "
                f"while (-not (Test-Path '{windows.DATA / '.niac-updating/removal.json'}')) {{ Start-Sleep -Milliseconds 2 }}; $rules.Remove('NiAC web interface')"]
        noted = windows.DATA / ".niac-updating/removal.json"
        for what, lose in (("the update task", lambda: ["schtasks.exe", "/Delete", "/F", "/TN", "NiAC Update"]),
                           ("the firewall rule", lambda: rule),
                           ("the certificate", lambda: ["certutil.exe", "-delstore", "Root", self.trusted().split(",")[0]])):
            lost: list[str] = []

            def meanwhile(lose: Callable[[], list[str]] = lose, lost: list[str] = lost) -> None:
                """The updater notes what is there, removes the other entry, and looks again."""
                command, until = lose(), time.monotonic() + 280
                while command is not rule and time.monotonic() < until and not noted.exists():
                    time.sleep(0.002)
                run = subprocess.run(command, capture_output=True, text=True, check=False, timeout=300)
                lost.append(f"{run.returncode} at {time.strftime('%H:%M:%S')}, on record: {self.recorded()}")

            watcher = threading.Thread(target=meanwhile, daemon=True)
            said = self.cut_off(f"an undo, between the two packages, and {what} goes missing meanwhile", between, undo=True, then=watcher.start)
            watcher.join(5)
            print("      taken away:", lost, flush=True)
            self.check(bool(lost) and lost[0].startswith("0 ") and lost[0].endswith("['0.162.0', '0.163.0']"), f"{what} was taken away while both were on record", str(lost))
            self.check("update.repairing" in said and "update.other_entry_removed" in said, "the updater saw it and repaired it", said)

        both = ["0.162.0", "0.163.0"]

        def cut(when: Callable[[], bool], then: Callable[[], object], hits: list[str], power: Callable[[], None]) -> Callable[[], None]:
            def wait() -> None:
                until = time.monotonic() + 280
                while time.monotonic() < until and not noted.exists():
                    time.sleep(0.002)
                while time.monotonic() < until and not when():
                    time.sleep(0.002)
                on_record, running = self.recorded(), self.installers()
                power()
                hits.append(f"on record {on_record}, noted: {noted.exists()}, running: {running}")
                time.sleep(3)
                then()
            return wait

        def without_package() -> None:
            shutil.rmtree(noted.parent / "repair")

        def losing(when: Callable[[], bool]) -> Callable[[], bool]:
            """The task goes as soon as the removal begins, so that the repair has something to do."""
            gone: list[int] = []

            def now() -> bool:
                if not gone:
                    gone.append(subprocess.run(["schtasks.exe", "/Delete", "/F", "/TN", "NiAC Update"], capture_output=True, check=False).returncode)
                return when()
            return now

        def only_installer() -> None:
            subprocess.run(["taskkill", "/F", "/IM", "msiexec.exe"], capture_output=True, check=False)

        both_there = lambda: bool(self.installers()) and not time.sleep(0.25)
        removing = lambda: bool(self.installers()) and not time.sleep(0.5)

        def repair() -> Callable[[], bool]:
            """The second run of Windows Installer after the removal was noted."""
            runs: set[int] = set()

            def now() -> bool:
                runs.update(self.installers())
                return len(runs) > 1
            return now
        begins, runs_on = repair(), repair()
        for what, when, then, stays, says in (
                ("only its installer ends as the removal begins", both_there, lambda: None, False, "update.interrupted_undone"),
                ("only its installer ends in the middle of the removal", removing, lambda: None, False, "update.interrupted_undone"),
                ("the removal has begun", removing, lambda: None, False, "update.interrupted_undone"),
                ("only the installed release is on record", lambda: self.recorded() == ["0.162.0"], lambda: None, False, ""),
                ("the repair begins", losing(begins), lambda: None, False, "update.other_entry_removed"),
                ("the repair has run for a second", losing(lambda: runs_on() and not time.sleep(1)), lambda: None, False, "update.other_entry_removed"),
                ("the removal has begun, and the package to repair with goes too", removing, without_package, True, "update.other_entry_kept")):
            hits: list[str] = []
            watcher = threading.Thread(target=cut(when, then, hits, only_installer if "only its installer" in what else self.power), daemon=True)
            said = self.cut_off(f"an undo, between the two packages, and again when {what}", between, undo=True, then=watcher.start, again=watcher, both=both if stays else None)
            print("      cut again:", hits, flush=True)
            self.check(bool(hits), "it was cut off again there", str(hits))
            self.check(says in said, f"the next run says {says or 'what it does'}", said)

    def installers(self) -> list[int]:
        """The Windows Installer runs that niac.exe has started and that are still there."""
        class Entry(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint32), ("usage", ctypes.c_uint32), ("pid", ctypes.c_uint32), ("heap", ctypes.c_size_t),
                        ("module", ctypes.c_uint32), ("threads", ctypes.c_uint32), ("parent", ctypes.c_uint32), ("priority", ctypes.c_int32),
                        ("flags", ctypes.c_uint32), ("name", ctypes.c_wchar * 260)]
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Entry)]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        snapshot, entry, seen = kernel.CreateToolhelp32Snapshot(2, 0), Entry(), []
        entry.size = ctypes.sizeof(Entry)
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            seen.append((entry.name.lower(), entry.pid, entry.parent))
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
        kernel.CloseHandle(snapshot)
        ours = {pid for name, pid, _ in seen if name.startswith("niac.exe")}
        return [pid for name, pid, parent in seen if name == "msiexec.exe" and parent in ours]

    def trusted(self) -> str:
        return self.ps("(Get-ChildItem Cert:\\LocalMachine\\Root | Where-Object Subject -Match 'niac' | Sort-Object Thumbprint | ForEach-Object Thumbprint) -join ','").stdout.strip()

    def firewall_open(self) -> bool:
        return self.ps("@(Get-NetFirewallRule -DisplayName 'NiAC web interface' -ErrorAction SilentlyContinue).Count").stdout.strip() != "0"

    def rules(self) -> str:
        return self.ps("(Get-NetFirewallRule -DisplayName 'NiAC web interface' -ErrorAction SilentlyContinue).Name -join ','").stdout.strip()

    def after_start(self) -> str:
        """Runs the task as the package registered it, but keeps what it prints. Returns that, its result and the event log's new entries."""
        out, since = TEMP / "settled.txt", time.strftime("%Y-%m-%dT%H:%M:%S")
        out.unlink(missing_ok=True)
        run = self.ps("$t = Get-ScheduledTask 'NiAC Update after start' -ErrorAction Stop; $a = $t.Actions[0]; "
                      "if ($a.Arguments -notlike '*settled.txt*') { "
                      f"$new = New-ScheduledTaskAction -Execute $a.Execute -Argument ('/d /c (' + $a.Arguments.Substring(6) + ') > \"{out}\" 2>&1'); "
                      "Set-ScheduledTask -TaskName $t.TaskName -Action $new -ErrorAction Stop | Out-Null }")
        said = run.stderr + self.task("NiAC Update after start")
        events = self.ps(f"Get-WinEvent -FilterHashtable @{{LogName='Application'; StartTime=[datetime]'{since}'}} -ErrorAction SilentlyContinue | "
                         "Where-Object ProviderName -EQ 'NiACSimulator' | ForEach-Object { \"$($_.LevelDisplayName): $(@($_.Properties.Value) -join ' ')\" }").stdout
        text = out.read_text(encoding="utf-8", errors="replace")[-6000:] if out.exists() else "it printed nothing"
        return f"task: {said}\n{text}\nevents: {events[-2500:]}\nstatus: {self.status()}"

    def cut_off(self, what: str, now: Callable[[], bool], *, held: bool = False, undo: bool = False, back: bool = False,
                firewall: str = "1", then: Callable[[], object] | None = None, by_hand: bool = False,
                again: threading.Thread | None = None, both: list[str] | None = None) -> str:
        self.say(f"cut off: {what}")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self.mute()
        ok, detail = self.msi("/i", TEMP / "new.msi", f"FIREWALL={firewall}")
        self.check(ok and self.wait_up(NIAC), "0.162.0 is installed and answers", detail)
        self.set_up(NIAC)
        self.save("before")
        self.check(self.firewall_open() == (firewall == "1"), "the firewall is as it was asked for")
        trusted, rules = self.trusted(), self.rules()
        if back:
            run = self.update()
            self.wait_up(NIAC)
            self.check(run.returncode == 0 and self.program() == "0.163.0", "0.163.0 is installed", (run.stdout + run.stderr)[-900:])
            (NEW / "update-request.json").write_text(json.dumps(
                {"action": "rollback", "version": "0.162.0", "trigger": "request", "requestedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "by": "admin"}))
        self.mute(*(["0.163.0"] if undo else []))
        busy = kernel.CreateMutexW(None, True, "Global\\_MSIExecute") if held else None
        updater = self.undoing("--scheduled") if back else self.undoing("--source", str(TEMP / "releases"))
        until = time.monotonic() + 400
        while not now() and updater.poll() is None and time.monotonic() < until:
            time.sleep(0.002)
        time.sleep(3 if busy else 0)
        alive = updater.poll() is None
        self.power()
        if busy:
            kernel.ReleaseMutex(busy)
            kernel.CloseHandle(busy)
        time.sleep(3)
        if then:
            then()
        print("      left:", json.dumps(self.state()), sorted(x.name for x in (windows.PROGRAMS / "NiAC").glob("*")),
              sorted(x.name for d in windows.DATA.glob(".niac-*") for x in d.glob("*")), flush=True)
        self.check(alive, "it was cut off there", f"{self.found()} {self.said()}")
        if undo:
            self.mute()  # 0.162.0 answers; 0.163.0 would as well by now
        self.restart()
        if by_hand:
            run = self.update()
            said = f"exited {run.returncode}\n{(run.stdout + run.stderr)[-6000:]}"
            self.check(run.returncode == 0 and self.program() == "0.163.0", "the ordinary update succeeds, and 0.163.0 is installed", said)
        else:
            said = self.after_start()
            if again:
                again.join(300)
                print("      cut again, after:", said.replace("\n", "\n       "), flush=True)
                print("      left:", json.dumps(self.state()), sorted(x.name for d in windows.DATA.glob(".niac-*") for x in d.glob("*")), flush=True)
                for run in range(1, 4):
                    self.restart()
                    said = self.after_start()
                    print(f"      run {run} after it: {self.recorded()}", said.replace("\n", "\n       "), flush=True)
                    if "update.other_entry_kept" not in said or both:
                        break
        print("      ", said.replace("\n", "\n       "), flush=True)
        self.wait_up(NIAC)
        after = self.state()
        print("      after:", json.dumps(after), flush=True)
        records = [r.split()[-1] for r in after["records"]]
        whole = (self.recorded() in (["0.162.0"], both) if both else records == [self.program()]) and self.version(NIAC) == self.program() and self.saved() == "before" and not self.found()
        self.check(whole, f"after a start NIAC answers, {self.program()} is the one on record, and the data is there", f"{self.found()} {said}")
        self.check(self.firewall_open() == (firewall == "1"), "the firewall is as it was before")
        self.check("NiAC Update:Ready,NiAC Update after start:Ready" in str(after["windows"]), "both tasks are there", str(after["windows"]))
        self.check(bool(trusted) and trusted in self.trusted(), "the certificate from before is still trusted", f"{trusted!r} {self.trusted()!r}")
        if "update.other_entry_removed" in said:
            print("      another release's entry was removed", flush=True)
            self.cleaned += 1
        self.after_start()  # the next run clears away what the last one still ran from
        left = [p.name for p in (windows.PROGRAMS / "NiAC").glob("niac.exe.*")]
        self.check(not left, "nothing is left beside the program", str(left))
        if not both:
            kept = [x.name for x in (windows.DATA / ".niac-updating").glob("*")]
            self.check(kept in ([], ["lock"]), "the updater keeps nothing for a repair any more", str(kept))
            print("      a rule as Windows keeps it:", self.ps("(Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Services\\SharedAccess\\Parameters\\FirewallPolicy\\FirewallRules').PSObject.Properties.Value | Where-Object { $_ -like '*NiAC web*' }").stdout.strip(), flush=True)
            print("      firewall rule and trust, before and after:", rules, self.rules(), trusted, self.trusted(), flush=True)
        if not whole:
            self.installer_logs(what)
        for path in Path("C:/Windows/Temp").glob("MSI*.LOG"):
            with contextlib.suppress(OSError):
                path.unlink()
        self.ps("Stop-Process -Name msiexec -Force -ErrorAction SilentlyContinue")
        self.cleared()
        return said

    def refused(self) -> None:
        self.say("0.161.0 is offered a release whose provenance file has the new name")
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        self.plant("first")
        folder = TEMP / "releases/v0.162.0"
        (folder / "niac-slsa-provenance.intoto.jsonl").rename(folder / "niac-provenance.intoto.jsonl")
        before, pid = self.old_place(), self.pid(NIAC)
        run = self.update()
        print("     ", (run.stdout + run.stderr)[-600:], flush=True)
        left = [p.name for p in windows.DATA.glob(".niac-update-*")] + self.found()
        self.check(run.returncode != 0 and self.pid(NIAC) == pid and self.version(NIAC) == "0.161.0" and not left,
                   "it refuses, and the service was never stopped", f"{pid} {self.pid(NIAC)} {left}")
        self.check(self.old_place() == before, "its data is as it was")


NIAC = next(p for p in windows.PRODUCTS if p.name == "niac")

if __name__ == "__main__":
    # The updater also wants the running release's own package, to go back to.
    for version, built in (("0.161.0", "old.msi"), ("0.162.0", "new.msi"), ("0.163.0", "next.msi")):
        if version == "0.163.0" and sys.argv[1] not in ("second", "cut", "cut_often", "full_disk", "cut_update", "forward", "repair", "repaired", "guide", "entries", "entries_old", "stays", "stays_system", "finish_cut", "finish_cut_recorded", "finish_cut_program", "finish_cut_rollback", "finish_cut_repair"):
            continue  # the others are about 0.162.0
        release, package = TEMP / f"releases/v{version}", f"niac-{version}-windows-amd64.msi"
        release.mkdir(parents=True)
        shutil.copy(TEMP / built, release / package)
        for name in (f"{package}.cosign.bundle", "checksums.txt", "checksums.txt.cosign.bundle",
                     "niac-provenance.intoto.jsonl" if sys.argv[1] in ("forward", "repaired", "entries", "entries_old", "stays", "stays_system", "finish_cut", "finish_cut_recorded", "finish_cut_program", "finish_cut_rollback", "finish_cut_repair") else "niac-slsa-provenance.intoto.jsonl"):
            (release / name).touch()
    packages = (TEMP / "niac-0.161.0-windows-amd64.msi", TEMP / "niac-0.162.0-windows-amd64.msi")
    move = Move({"niac": packages}, prepare_browser(TEMP / "browser"))
    faulthandler.dump_traceback_later(38 * 60, exit=True)  # where a stuck run was
    getattr(move, sys.argv[1])()
    faulthandler.cancel_dump_traceback_later()
    sys.exit(1 if move.finish([]) else 0)
