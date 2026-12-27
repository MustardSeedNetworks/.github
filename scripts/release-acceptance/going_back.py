#!/usr/bin/env python3
"""Measures how Seed goes forward by hand, and back to the release before, with an interface chosen.

    going_back.py --system ubuntu|fedora|fedora45|Windows --releases DIR [--case NAME ...] [--build RUN_ID]

It prints what it finds and judges nothing. Each case starts from a new system. With --build it
puts in the package of that dry run instead of updating, and stops before going back.
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from common import CODE, fetched_packages, plain, prepare_browser, releases_in

# What is done in the new release before it goes back.
CASES = {"never-chosen": [], "chosen-then-automatic": ["choose", "automatic"], "chosen": ["choose"]}
# The interface menu of the last look, and what Settings always says about updates.
OFFERED: list[str] = []
EXPLAINED = ("Updates | Choose how Seed handles new releases. While updates are off, Seed makes no update request. | Updates | Off | Seed makes no update request. "
             "Choose this on a network that must not call out. | Check | Every six hours, ask the release source for a newer Seed and show it here. "
             "Install stays manual. | Automatic | Check as above, and once a day, around 03:00, install the newest release.")


def say(kind: str, what: str, *lines: str) -> None:
    print(f"{kind} {what}", *(f"      {CODE.sub(chr(92) + "1REDACTED", line)[:900]}" for line in lines if line.strip()), sep="\n", flush=True)


class Linux:
    def __init__(self, system: str, releases: Path, work: Path, build: str | None) -> None:
        import linux
        self.distro = "fedora" if system == "fedora45" else system
        if system == "fedora45":
            fedora = linux.DISTROS["fedora"]
            fedora["containerfile"] = str(fedora["containerfile"]).replace("fedora:44", "fedora:45")
        self.product = linux.PRODUCTS[0]
        packages, browser = work / "packages", work / "browser"
        shutil.copytree(releases, packages / "releases")
        self.versions = releases_in(releases)
        for tag in self.versions:
            folder = packages / "seed" / tag / self.distro
            folder.mkdir(parents=True)
            for pattern in linux.package_patterns(self.product, self.distro):
                for path in (releases / tag).glob(pattern):
                    shutil.copy(path, folder)
        if build:
            self.versions = (self.versions[1], linux.download_build(self.product, build, packages, [self.distro]))
        browser.mkdir()
        subprocess.run(["podman", "build", "-q", "-t", linux.BROWSER_IMAGE, "-"], check=True, text=True, stdout=subprocess.DEVNULL, input=linux.BROWSER_CONTAINERFILE)
        for name in linux.BROWSER_FILES:
            (browser / name).write_bytes((Path(__file__).parent / name).read_bytes())
        subprocess.run(["podman", "run", "--rm", "-v", f"{browser}:/work:Z", "-w", "/work", linux.BROWSER_IMAGE, "npm", "ci", "--silent"], check=True)
        self.run = linux.Acceptance(self.distro, [self.product], packages, {"seed": self.versions}, browser, set())

    def fresh(self) -> None:
        self.run.start()
        said = self.sh("ip link add eth1 type veth peer name peer1 && ip address add 10.99.0.1/24 dev eth1 && ip link set eth1 up && ip link set peer1 up; ip -br address")
        say("DID  ", "a second interface, eth1", *said.splitlines())
        self.run.first_run(self.product, self.run.install([self.product], 0))
        self.kept = self.run.mark(self.product)

    def sh(self, command: str) -> str:
        done = self.run.sh(command + "\necho \"exit $?\"", timeout=1200)
        return (done.stdout + done.stderr).strip()

    def browser(self, **request: object) -> dict[str, object]:
        return self.run.browser(username=self.run.usernames.get("seed", "admin"), origin="https://localhost:8443", **request)

    def version(self) -> str:
        return self.run.version(self.product)

    def wait_up(self) -> bool:
        return self.run.wait_up(self.product)

    def update(self) -> str:
        return self.sh("seed update --source /packages/releases 2>&1 | tail -6")

    def by_hand(self) -> str:
        return self.sh(f"{self.run.spec['install']} {self.run.spec['older']} {self.run.package(self.product, 1)}/* 2>&1 | tail -4")

    def busy(self) -> bool:
        return self.run.sh("systemctl is-active seed-update.service").stdout.strip() not in ("inactive", "failed")

    def restart(self) -> None:
        self.sh("systemctl restart seed")

    def data(self) -> str:
        return "kept" if self.run.sh(self.kept).returncode == 0 else "GONE"

    def settings(self) -> dict[str, object]:
        return json.loads(self.run.sh("cat /etc/seed/seed.json").stdout or "{}")

    def write_settings(self, settings: dict[str, object]) -> None:
        subprocess.run(["podman", "exec", "-i", self.run.name, "tee", "/etc/seed/seed.json"], input=json.dumps(settings, indent=2), text=True, check=True, stdout=subprocess.DEVNULL)

    def facts(self) -> list[str]:
        query = {"ubuntu": "dpkg-query -W seed"}.get(self.distro, "rpm -q seed")
        return self.sh(f"systemctl show -P ActiveState,SubState,NRestarts seed | xargs; {query}; seed version | head -1; seed status | grep -vE 'PID|Port|Commit|Built|UI build|TLS'").splitlines()

    def log(self) -> list[str]:
        return self.sh("journalctl --no-pager -o cat -n 25 -u seed | grep -vi 'setup' | cut -c1-600; echo --- updater; journalctl --no-pager -o cat -n 15 -u seed-update").splitlines()


class Windows:
    def __init__(self, _system: str, releases: Path, work: Path, _build: str | None) -> None:
        import windows
        self.w = windows
        self.product = next(p for p in windows.PRODUCTS if p.name == "seed")
        packages = fetched_packages("seed", releases, "*-windows-amd64.msi")
        self.releases, self.versions = releases, releases_in(releases)
        self.run = windows.Acceptance({"seed": packages}, prepare_browser(work))
        self.program = str(windows.PROGRAMS / self.product.binary)
        self.kept = windows.DATA / self.product.data / "keep-me"

    def ps(self, script: str) -> str:
        done = self.run.ps(script, timeout=1200)
        return (done.stdout + done.stderr).strip()

    def fresh(self) -> None:
        said = self.ps("New-VMSwitch -Name second -SwitchType Internal -ErrorAction Continue | Out-Null; Start-Sleep 5; Rename-NetAdapter -Name 'vEthernet (second)' -NewName 'Second'; Start-Sleep 5; Get-NetAdapter | ForEach-Object { \"$($_.Name) $($_.Status)\" }")
        say("DID  ", "a second interface, if this Windows can make one", *said.splitlines())
        self.run.install(self.product, self.run.packages["seed"][0], "previous release")
        self.run.set_up(self.product)

    def browser(self, **request: object) -> dict[str, object]:
        return self.run.browser(self.product, str(request.pop("mode")), **request)

    def version(self) -> str:
        return self.run.version(self.product)

    def wait_up(self) -> bool:
        return self.run.wait_up(self.product)

    def update(self) -> str:
        return self.ps(f"& '{self.program}' update --source '{self.releases}' 2>&1 | Select-Object -Last 6; \"exit $LASTEXITCODE\"")

    def busy(self) -> bool:
        return self.run.updating(self.product)

    def restart(self) -> None:
        self.ps(f"Restart-Service {self.product.service}")

    def data(self) -> str:
        return "judged by the sign-in"

    def file(self) -> Path:
        return self.w.DATA / "Seed/config/seed.json"

    def settings(self) -> dict[str, object]:
        return json.loads(self.file().read_text(encoding="utf-8-sig"))

    def write_settings(self, settings: dict[str, object]) -> None:
        self.file().write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def facts(self) -> list[str]:
        return self.ps(rf"""(Get-Service {self.product.service}).Status
Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | Where-Object DisplayName -EQ '{self.product.title}' | ForEach-Object {{ "registered $($_.DisplayVersion)" }}
& '{self.program}' version | Select-Object -First 1
& '{self.program}' status | Select-String -NotMatch 'PID|Port|Commit|Built|UI build|TLS' | ForEach-Object Line""").splitlines()

    def log(self) -> list[str]:
        return (self.run.service_errors(self.product) + "\n--- updater\n" + self.run.update_status(self.product)).splitlines()


def section(m: Linux | Windows) -> str:
    try:
        return json.dumps(m.settings().get("interface"))
    except (OSError, ValueError) as error:
        return f"not readable: {error}"


def look(m: Linux | Windows, when: str) -> str:
    """What runs, whether the sign-in works, and which interface it uses."""
    now = m.version()
    got = m.browser(mode="steps", steps=["look"]) if now else {"ok": False, "error": "nothing answers"}
    detail = [str(line) for line in got.get("detail") or []]
    OFFERED[:] = next((line[6:].split("; ") for line in detail if line.startswith("menu: ")), OFFERED)
    detail = [line.replace(EXPLAINED, "") for line in detail]
    say("FOUND", f"{when} | answers {now or 'nothing'} | sign-in {'works' if got['ok'] else 'FAILS'} | data {m.data()}",
        *(detail if got["ok"] else [json.dumps(got)]), f"settings file, interface: {section(m)}", *m.facts())
    if not got["ok"]:
        say("LOG  ", when, *m.log())
    return detail[0].removeprefix("USED ") if detail else ""


def press(m: Linux | Windows, *steps: str) -> bool:
    got = m.browser(mode="steps", steps=list(steps))
    say("DID  ", ", ".join(steps), *([str(line) for line in got.get("detail") or []] if got["ok"] else [json.dumps(got)]))
    return bool(got["ok"])


def going_back(m: Linux | Windows, case: str, build: bool) -> None:
    old, new = map(plain, m.versions[:2])
    print(f"\n=== {case}: {old} -> {new} -> {old}", flush=True)
    m.fresh()
    used = look(m, f"{old}, just installed")
    # As the menu offers them: "Ethernet 2 · eth1 · (needs administrator approval)".
    offered = [option.split(" · ")[1] for option in OFFERED if " · " in option]
    other = next((name for name in offered if name != used), used)
    print(f"the interface to choose is {other}; {old} picked {used}", flush=True)
    press(m, f"choose {other}")
    look(m, f"{old}, {other} chosen")
    m.restart()
    m.wait_up()
    before = look(m, f"{old}, after a restart of the service")
    say("DID  ", "the package of the dry run" if build else "update", *(m.by_hand() if build else m.update()).splitlines())
    m.wait_up()
    look(m, f"{new}, updated")
    for step in CASES[case]:
        press(m, f"choose {other}" if step == "choose" else step)
        look(m, f"{new}, {step}")
        m.restart()
        m.wait_up()
        look(m, f"{new}, {step}, after a restart of the service")
    if build:
        return
    if not press(m, "rollback"):
        say("LOG  ", "the rollback was not taken", *m.log())
        return
    start, came = time.monotonic(), False
    while time.monotonic() - start < 900:
        time.sleep(5)
        came = came or m.busy()
        if (came or time.monotonic() - start > 120) and not m.busy():
            break
    print(f"the updater was done after {time.monotonic() - start:.0f} s, and was seen running: {came}", flush=True)
    m.wait_up()
    after = look(m, f"back from {new}")
    print(f"RESULT {case}: asked to go back to {old}, {m.version() or 'nothing'} runs, on {after or 'no'} interface; before the update it used {before}", flush=True)
    say("LOG  ", "after going back", *m.log())
    settings = m.settings()
    if m.version() or "chosen" not in settings.get("interface", {}):
        return
    del settings["interface"]["chosen"]
    m.write_settings(settings)
    m.restart()
    m.wait_up()
    look(m, "the entry deleted as the release page says")


def forward_by_hand(m: Linux) -> None:
    """The update from inside is refused, and the package goes in by hand."""
    old, new = map(plain, m.versions[:2])
    print(f"\n=== by hand: {old} -> {new}", flush=True)
    m.fresh()
    look(m, f"{old}, just installed")
    say("DID  ", "seed update", *m.update().splitlines())
    look(m, "right after the refused update")
    time.sleep(30)
    look(m, "30 s later")
    say("DID  ", "dnf install", *m.sh(f"dnf install -y {m.run.package(m.product, 1)}/* 2>&1 | tail -5").splitlines())
    print(f"it came up by itself: {m.wait_up()}", flush=True)
    look(m, "after dnf install")
    say("DID  ", "systemctl start seed", *m.sh("systemctl start seed").splitlines())
    print(f"it runs: {m.wait_up()}", flush=True)
    look(m, "after systemctl start")
    # What finishes an unfinished update comes every five minutes.
    time.sleep(330)
    m.wait_up()
    look(m, "six minutes later")
    say("DID  ", "the next seed update", *m.update().splitlines())
    m.wait_up()
    look(m, "after the next update")
    say("LOG  ", "at the end", *m.log(), *m.sh("journalctl --no-pager -o cat -n 10 -u seed-update-boot; ls -dA /var/lib/.seed-update-*").splitlines())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--system", choices=["ubuntu", "fedora", "fedora45", "Windows"], required=True)
    parser.add_argument("--releases", type=Path, required=True)
    parser.add_argument("--case", action="append", choices=sorted(CASES))
    parser.add_argument("--build")
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    args.work.mkdir(parents=True)
    m = (Windows if args.system == "Windows" else Linux)(args.system, args.releases.resolve(), args.work.resolve(), args.build)
    if args.system == "fedora45":
        forward_by_hand(m)
        return 0
    for case in args.case or CASES:
        going_back(m, case, bool(args.build))
    return 0


if __name__ == "__main__":
    sys.exit(main())
