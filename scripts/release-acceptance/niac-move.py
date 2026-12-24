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
    holding = False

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
            if (NEW / "ssh-host-keys/kept.key").exists() or stopped:
                stopped.append(self.kill(NIAC))

        with windows.Crasher(windows.PROGRAMS / NIAC.binary, stop):
            run = self.update()
        self.wait_up(NIAC)
        self.check(bool(stopped) and run.returncode != 0 and self.version(NIAC) == "0.161.0", "the update is undone after the copy",
                   f"stopped {len(stopped)}, exited {run.returncode}, {self.version(NIAC)} runs\n{(run.stdout + run.stderr)[-1500:]}")
        self.sign_in(NIAC, "after the undone update")
        now = self.old_place()
        self.check(now == before, "0.161.0 has all its data", json.dumps(sorted(set(now.items()) ^ set(before.items())))[:900])
        self.check(not (NEW / "profile-copied.json").exists() and not (NEW / "niac.db").exists(), "nothing of the copy is left",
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
        left = [n for n in ("profile-copied.json", "profile-copying.json", ".profile-copy.part", "niac.db", "library", "configs", "ssh-host-keys") if (NEW / n).exists()]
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
            marker, until = NEW / "profile-copied.json", time.monotonic() + 300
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

    def start_task(self) -> str:
        """The task after a start, as the package would register it: it puts the program back if there is none."""
        script = TEMP / "start.ps1"
        script.write_text("""$exe = "$env:ProgramFiles\\NiAC\\niac.exe"
            if (-not (Test-Path -LiteralPath $exe)) {
                Get-ChildItem -LiteralPath (Split-Path $exe) -Filter 'niac.exe.old*' | Sort-Object Name | Select-Object -First 1 | Copy-Item -Destination $exe
            }
            & $exe update --settle *> "$PSScriptRoot\\settled.txt"
            exit $LASTEXITCODE""", encoding="utf-8")
        self.ps(f"$a = New-ScheduledTaskAction -Execute powershell.exe -Argument '-NoProfile -ExecutionPolicy Bypass -File \"{script}\"'; "
                "Set-ScheduledTask -TaskName 'NiAC Update after start' -Action $a -ErrorAction Stop | Out-Null")
        said = self.task("NiAC Update after start")
        out = TEMP / "settled.txt"
        return said + "\n" + (out.read_text(encoding="utf-16", errors="replace")[-2500:] if out.exists() else "it wrote nothing")

    def power(self) -> None:
        subprocess.run(["taskkill", "/F", "/IM", "msiexec.exe", "/IM", "niac.exe", "/IM", "niac.exe.old", "/IM", "niac.exe.old1"], capture_output=True, check=False)

    def finish_cut(self) -> None:
        """What is left after a cut at each point where there may be no program, and whether a start brings NIAC back."""
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self.log_installer()
        restored = lambda: bool(list(windows.DATA.glob(".niac-update-*/restored.json")))
        cases: list[tuple[str, bool, Callable[[], bool]]] = [
            ("an update, before its installer", False, self.gone),
            ("an update, as its installer begins", False, self.gone),
            ("an update, once 0.162.0 is off the record", False, lambda: "0.162.0" not in self.recorded()),
            ("an update, once 0.163.0 is on the record", False, lambda: "0.163.0" in self.recorded()),
            ("an undo, before 0.163.0 is removed", True, lambda: restored() and self.gone()),
            ("an undo, between the two packages", True, lambda: restored() and not self.recorded()),
        ]
        for what, undo, now in cases:
            self.say(f"cut off: {what}")
            self.newer()
            self.mute(*(["0.163.0"] if undo else []))
            busy = kernel.CreateMutexW(None, True, "Global\\_MSIExecute") if "before its" in what else None
            updater = self.undoing("--source", str(TEMP / "releases"))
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
            print("      left:", json.dumps(self.state()), sorted(x.name for x in (windows.PROGRAMS / "NiAC").glob("*")),
                  sorted(x.name for d in windows.DATA.glob(".niac-update-*") for x in d.glob("*")), flush=True)
            self.check(alive and bool(self.found()), "it was cut off there", f"{alive} {self.found()} {self.said()}")
            if undo:
                self.mute()  # 0.162.0 answers; 0.163.0 would as well by now
            self.restart()
            said = self.start_task()
            self.wait_up(NIAC)
            after = self.state()
            print("      after:", json.dumps(after), flush=True)
            records = [r.split()[-1] for r in after["records"]]
            whole = records == [self.program()] and self.version(NIAC) == self.program() and self.saved() == "before" and not self.found()
            self.check(whole, f"after a start NIAC answers, {self.program()} is the one on record, and the data is there", said)
            if not whole:
                self.installer_logs(what)
            for path in Path("C:/Windows/Temp").glob("MSI*.LOG"):
                with contextlib.suppress(OSError):
                    path.unlink()
            self.ps("Stop-Process -Name msiexec -Force -ErrorAction SilentlyContinue")
            self.cleared()

    def service_settings(self) -> list[str]:
        """Everything Windows holds about the service, and what the installer adds beside it."""
        return self.ps(r"""$k = Get-Item 'HKLM:\SYSTEM\CurrentControlSet\Services\NiACSimulator'
            foreach ($n in $k.GetValueNames()) { $v = $k.GetValue($n, $null, 'DoNotExpandEnvironmentNames')
              if ($v -is [byte[]]) { $v = [BitConverter]::ToString($v) } elseif ($v -is [array]) { $v = $v -join '|' }; "$n = $v" }
            "access = $((sc.exe sdshow NiACSimulator) -join '')"
            foreach ($t in 'NiAC Update', 'NiAC Update after start') { $x = Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
              "task $t = $($x.State) $($x.Actions.Execute) $($x.Actions.Arguments) $($x.Settings.DisallowStartIfOnBatteries)" }
            "firewall = $(@(Get-NetFirewallRule -DisplayName 'NiAC web interface' -ErrorAction SilentlyContinue).Count)"
            "listed = $((Get-ItemProperty HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\* | Where-Object DisplayName -EQ NiAC).DisplayVersion -join ', ')"
            "path = $([Environment]::GetEnvironmentVariable('Path', 'Machine') -match 'NiAC')"
            """).stdout.strip().splitlines()

    def own_files(self) -> dict[str, str]:
        """0.161.0's own files in ProgramData: the account, the settings and the certificate."""
        found = {}
        for path in NEW.rglob("*"):
            if path.is_file() and path.relative_to(NEW).parts[0] not in ("logs", "library", "configs", "ssh-host-keys") and not path.name.startswith((".instance", "niac.db", "profile-cop", ".profile-copy")):
                with contextlib.suppress(OSError):
                    found[str(path.relative_to(NEW))] = hashlib.sha256(path.read_bytes()).hexdigest()
        return found

    def begins(self) -> str:
        """The released 0.161.0 with what a customer has."""
        scenario = SCENARIO.replace("devices: []", 'devices:\n  - name: "core-switch"\n    type: switch\n    mac: "02:00:00:00:00:01"\n    ips: ["192.0.2.1"]')
        self.install(NIAC, TEMP / "old.msi", "0.161.0")
        self.set_up(NIAC)
        mode = subprocess.run([str(windows.PROGRAMS / NIAC.binary), "update", "--mode", "check"], capture_output=True, text=True, check=False)
        self.check(mode.returncode == 0, "a setting is changed from its default", mode.stdout + mode.stderr)
        self.plant("first", scenario)
        for name in ("deleted", "renamed"):
            (OLD / f"library/networks/{name}.yaml").write_text(scenario, encoding="utf-8", newline="\n")
        return scenario

    def fails(self, why: str, clear: Callable[[str], None] | None = None) -> None:
        """The new .msi fails, and 0.161.0 is back with everything, once clear has removed what stops it as well."""
        settings, files, before = self.service_settings(), self.own_files(), self.old_place()
        with self.watched():
            ok, detail = self.msi("/i", TEMP / "new.msi")
        self.check(not ok, f"{why}: the installer reports a failure", detail)
        errors = self.service_errors(NIAC)
        print("      event log:", errors[-1500:], flush=True)
        self.holding = False
        if clear:
            clear(errors)
        up = self.wait_up(NIAC)
        print("      0.161.0 was", "started by the installer" if up else "not running after the installer", flush=True)
        self.check((up or self.start()) and self.version(NIAC) == "0.161.0" and self.installed() == "0.161.0", f"{why}: 0.161.0 is back and answers",
                   f"{self.service_now()} {self.service_errors(NIAC)}")
        print("      settings that differ:", *sorted(set(settings) ^ set(self.service_settings())), sep="\n        ", flush=True)
        self.sign_in(NIAC, why)
        now = self.old_place()
        self.check(now == before, f"{why}: the scenarios and the SSH key are as before", json.dumps(sorted(set(now.items()) ^ set(before.items())))[:900])
        now = {name: is_ for name, is_ in self.own_files().items() if name != "cli\\token"}  # made at every start
        differ = {name: is_ for name, is_ in files.items() if name != "cli\\token" and now.get(name) != is_}
        self.check(not differ, f"{why}: the account, settings and certificate are as before", str(differ))
        listed = self.runs(OLD)
        self.check(listed == ["first"], f"{why}: the run history is there", str(listed))
        print("      in ProgramData now:", sorted(p.name for p in NEW.iterdir()), sorted(p.name for p in windows.DATA.glob(".niac*")), flush=True)

    def goes_on(self, scenario: str) -> str:
        """Somebody works in 0.161.0: saves, deletes, renames, and runs another simulation."""
        changed = scenario + "# changed in 0.161.0 since\n"
        networks = OLD / "library/networks"
        (networks / "deleted.yaml").unlink()
        (networks / "renamed.yaml").rename(networks / "new-name.yaml")
        self.plant("second", changed)
        return changed

    def again(self, what: str, scenario: str, runs: list[str], own: bool = False) -> None:
        before = self.old_place()
        ok, detail = self.msi("/i", TEMP / "new.msi")
        self.check(ok and self.wait_up(NIAC) and self.version(NIAC) == "0.162.0", f"{what}: the same .msi installs, and runs", detail + self.service_errors(NIAC)[-900:])
        self.sign_in(NIAC, what)
        self.arrived(what, runs, before, scenario)
        got = sorted(p.name for p in (NEW / "library/networks").glob("*.yaml"))
        want = ["kept.yaml", "new-name.yaml"] if len(runs) == 2 else ["deleted.yaml", "kept.yaml", "renamed.yaml"]
        self.check(got == sorted([*want, *(["his.yaml"] if own else [])]), f"{what}: the scenarios are those of 0.161.0", str(got))
        if own:
            self.check((NEW / "library/networks/his.yaml").read_text() == "devices: []\n", f"{what}: the operator's own file is untouched")
        self.check((NEW / "profile-copied.json").exists() and not (NEW / "profile-copying.json").exists(), f"{what}: the copy has ended",
                   str([p.name for p in NEW.iterdir()]))

    def own_file(self) -> None:
        own = NEW / "library/networks/his.yaml"
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_text("devices: []\n", newline="\n")

    def by_hand_disk(self) -> None:
        self.say("by hand, and the disk is too full")
        scenario = self.begins()
        big = OLD / "library/pcaps/big.pcap"
        big.parent.mkdir(parents=True, exist_ok=True)
        with big.open("wb") as file:
            for _ in range(48):
                file.write(b"\xa5" * (64 << 20))
        filler = Path(os.environ["SystemDrive"] + "\\") / "filler.bin"

        def fill() -> None:
            made = subprocess.run(["fsutil", "file", "createnew", str(filler), str(shutil.disk_usage(NEW).free - 2500 * (1 << 20))],
                                  capture_output=True, text=True, check=False)
            self.check(made.returncode == 0, "2500 MB are left for 3072", made.stdout + made.stderr)

        fill()
        self.fails("the disk is too full")
        self.fails("the disk is still too full")
        filler.unlink()
        self.again("straight after it", scenario, ["first"])

    def by_hand_disk_later(self) -> None:
        self.say("by hand, the disk is too full, and 0.161.0 goes on")
        scenario = self.begins()
        filler = Path(os.environ["SystemDrive"] + "\\") / "filler.bin"
        big = OLD / "library/pcaps/big.pcap"
        big.parent.mkdir(parents=True, exist_ok=True)
        with big.open("wb") as file:
            for _ in range(48):
                file.write(b"\xa5" * (64 << 20))
        subprocess.run(["fsutil", "file", "createnew", str(filler), str(shutil.disk_usage(NEW).free - 2500 * (1 << 20))], check=True, capture_output=True)
        self.fails("the disk is too full")
        filler.unlink()
        self.again("after changes", self.goes_on(scenario), ["first", "second"])

    def by_hand_file(self) -> None:
        self.say("by hand, and a file cannot be read after others were copied")
        scenario = self.begins()
        self.own_file()
        LOCKED.write_bytes(b"locked")
        create = ctypes.windll.kernel32.CreateFileW
        create.restype = ctypes.c_void_p
        lock = create(str(LOCKED), 0x80000000, 0, None, 3, 0, None)
        assert lock not in (None, ctypes.c_void_p(-1).value)
        self.fails("a file cannot be read")
        self.check((NEW / "profile-copying.json").exists() and (NEW / "niac.db").exists(), "part of the copy is there", str([p.name for p in NEW.iterdir()]))
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(lock))
        LOCKED.unlink()
        between, theirs = NEW / "library/put-there-between.txt", NEW / "library/networks/kept.yaml"
        between.write_text("his own", newline="\n")
        theirs.write_text("his change", newline="\n")
        self.again("after changes", self.goes_on(scenario), ["first", "second"], own=True)
        self.check(between.read_text() == "his own", "a file put there between the two attempts is still there")
        aside = list((NEW / "profile-copy-replaced").glob("*/library/networks/kept.yaml"))
        self.check(len(aside) == 1 and aside[0].read_text() == "his change", "one changed in between is in profile-copy-replaced", str(aside))
        self.check(any("profile-copy-replaced" in line for line in self.log().splitlines()), "and the log names that folder")

    def by_hand_link(self) -> None:
        self.say("by hand, and the new library is a junction")
        scenario = self.begins()
        elsewhere = TEMP / "his-library"
        (elsewhere / "networks").mkdir(parents=True)
        (elsewhere / "networks/kept.yaml").write_text("his own", newline="\n")
        library = NEW / "library"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(library), str(elsewhere)], check=True, capture_output=True)

        def clear(errors: str) -> None:
            # 0.161.0 keeps its account and certificate in this folder, and trusts it no more than 0.162.0 does.
            self.check("link or reparse point" in errors and str(library) in errors, "the event log names the junction", errors[-900:])
            self.check(self.installed() == "0.161.0", "0.161.0 is installed again", self.installed())
            began = self.ps("Get-Date -Format HH:mm:ss").stdout.strip()
            self.ps("Start-Service NiACSimulator -WarningAction SilentlyContinue")
            time.sleep(5)
            since = [line for line in self.service_errors(NIAC).splitlines() if line[:8] >= began and str(library) in line]
            self.check(self.service_now()[0] != "RUNNING" and bool(since), "0.161.0 refuses the junction as well, and names it", str(self.service_now()))
            self.check((elsewhere / "networks/kept.yaml").read_text() == "his own" and len(list(elsewhere.rglob("*"))) == 2,
                       "nothing behind the junction has changed", str(list(elsewhere.rglob("*"))))
            os.rmdir(library)

        self.fails("the new library is a junction", clear)
        self.again("without it", self.goes_on(scenario), ["first", "second"])

    def by_hand_port(self) -> None:
        self.say("by hand, and other programs have every port NIAC tries once 0.161.0 has stopped")
        scenario = self.begins()
        self.own_file()
        self.holding = True

        def hold(port: int) -> None:
            while self.holding:
                with socket.socket() as taken:
                    taken.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    try:
                        taken.bind(("127.0.0.1", port))
                    except OSError:
                        time.sleep(0.01)
                        continue
                    taken.listen()
                    while self.holding:
                        time.sleep(0.1)

        # NIAC goes on to the next nine ports (roots httpserver.MaxPortOffset).
        holders = [threading.Thread(target=hold, args=(NIAC.port + offset,), daemon=True) for offset in range(10)]
        for holder in holders:
            holder.start()
        self.fails("every port is taken")
        for holder in holders:
            holder.join(5)
        self.check((NEW / "profile-copying.json").exists() and not (NEW / "profile-copied.json").exists() and (NEW / "ssh-host-keys/kept.key").exists(),
                   "the whole copy is there, and does not count as served", str([p.name for p in NEW.iterdir()]))
        self.again("after changes", self.goes_on(scenario), ["first", "second"], own=True)

    def undone_after_serving(self) -> None:
        """Cancel is pressed once the new version serves, so the installer undoes the upgrade."""
        msi = ctypes.WinDLL("msi")
        kind = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p)
        served = []

        def handler(_context: int, _type: int, _message: str) -> int:
            if served or (NEW / "profile-copied.json").exists():
                served.append(self.version(NIAC) if not served else "")
                return 2  # IDCANCEL
            return 0

        keep = kind(handler)
        msi.MsiSetInternalUI(2, None)
        msi.MsiSetExternalUIW(keep, 0x7FFFFFFF, None)
        msi.MsiEnableLogW(0x1FFF, str(self.logs / "cancelled.log"), 0)
        with self.watched() as watch:
            code = msi.MsiInstallProductW(str(TEMP / "new.msi"), "OPENSETUP=0")
        msi.MsiSetExternalUIW(None, 0, None)
        self.check(code in (1602, 1603) and served[:1] == ["0.162.0"], "the installation is cancelled once the new version serves", f"{code} {served[:1]}")
        self.check(watch.starts("0.162.0") >= 1 and (self.wait_up(NIAC) or self.start()) and self.version(NIAC) == "0.161.0",
                   "the installer puts 0.161.0 back, and it runs", str(watch.seen[-4:]))

    def told(self) -> str:
        return "\n".join(line for line in self.log().splitlines() if "two sets of data" in line)

    def refuses(self, what: str) -> None:
        def library() -> dict[str, str]:
            return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (NEW / "library").rglob("*") if p.is_file()}

        saved, before, had = library(), self.old_place(), self.told()
        ok, detail = self.msi("/i", TEMP / "new.msi")
        self.check(not ok, f"{what}: the .msi fails, and passes nothing over", detail)
        told = self.told().removeprefix(had)
        print("      told:", told[-1500:], flush=True)
        words = ("has run or saved files", "First stop the service", "library, configs, ssh-host-keys, niac.db and profile-copied.json",
                 "this release's installer again", *(str(p).replace("\\", "\\\\") for p in (OLD, KEYS.parent, NEW)))
        self.check(all(word.lower() in told.lower() for word in words), f"{what}: the message names all three folders and the way out", told[-900:])
        self.check("two sets of data" in self.service_errors(NIAC), f"{what}: it is in the event log as well")
        self.check((self.wait_up(NIAC) or self.start()) and self.version(NIAC) == "0.161.0", f"{what}: 0.161.0 is back and answers")
        self.check(library() == saved and self.old_place() == before, f"{what}: neither set of data has changed")

    def move_away(self, *paths: Path) -> None:
        self.set_aside = getattr(self, "set_aside", 0) + 1
        folder = windows.DATA / f"aside-{self.set_aside}"
        folder.mkdir()
        for n, path in enumerate(paths):
            path.rename(folder / f"{n}-{path.name}")

    def served_then_undone(self) -> str:
        scenario = self.begins()
        self.undone_after_serving()
        changed = self.goes_on(scenario)
        self.refuses("0.161.0 has gone on")
        self.stop()
        return changed

    def way_out_old(self) -> None:
        self.say("undone after it had served; the earlier release's data is kept")
        changed = self.served_then_undone()
        self.move_away(*(NEW / name for name in ("library", "configs", "ssh-host-keys", "niac.db", "profile-copied.json") if (NEW / name).exists()))
        self.again("the earlier release's kept", changed, ["first", "second"])

    def way_out_new(self) -> None:
        self.say("undone after it had served; the new data is kept, and 0.161.0 is started in between once")
        self.served_then_undone()
        kept = (NEW / "library/networks/kept.yaml").read_bytes()
        self.move_away(OLD, KEYS.parent)
        self.start()
        self.refuses("0.161.0 was started in between")
        self.stop()
        self.move_away(*(path for path in (OLD, KEYS.parent) if path.exists()))
        ok, detail = self.msi("/i", TEMP / "new.msi")
        self.check(ok and self.wait_up(NIAC) and self.version(NIAC) == "0.162.0", "the same .msi installs, and runs", detail + self.service_errors(NIAC)[-900:])
        self.sign_in(NIAC, "with the new data")
        self.check((NEW / "library/networks/kept.yaml").read_bytes() == kept and (NEW / "library/networks/deleted.yaml").exists(), "the new data is there")
        listed = self.runs(NEW)
        self.check(listed == ["first"], "and its run history", str(listed))

    def cancelled(self) -> None:
        self.say("undone after it had served; 0.161.0 only starts, and nobody changes anything")
        scenario = self.begins()
        self.undone_after_serving()
        self.stop()
        self.start()
        self.again("nothing was changed", scenario, ["first"])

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
        if version == "0.163.0" and sys.argv[1] not in ("second", "cut", "cut_often", "full_disk", "cut_update", "forward", "repair", "repaired", "guide", "entries", "entries_old", "stays", "stays_system", "finish_cut"):
            continue  # the others are about 0.162.0
        release, package = TEMP / f"releases/v{version}", f"niac-{version}-windows-amd64.msi"
        release.mkdir(parents=True)
        shutil.copy(TEMP / built, release / package)
        for name in (f"{package}.cosign.bundle", "checksums.txt", "checksums.txt.cosign.bundle",
                     "niac-provenance.intoto.jsonl" if sys.argv[1] in ("forward", "repaired", "entries", "entries_old", "stays", "stays_system", "finish_cut") else "niac-slsa-provenance.intoto.jsonl"):
            (release / name).touch()
    packages = (TEMP / "niac-0.161.0-windows-amd64.msi", TEMP / "niac-0.162.0-windows-amd64.msi")
    move = Move({"niac": packages}, prepare_browser(TEMP / "browser"))
    faulthandler.dump_traceback_later(28 * 60, exit=True)  # where a stuck run was
    getattr(move, sys.argv[1])()
    faulthandler.cancel_dump_traceback_later()
    sys.exit(1 if move.finish([]) else 0)
