#!/usr/bin/env python3
"""Puts a dry run of Stem over a published release on Fedora 45, with the two commands of the release page.

    stem_by_hand.py --run RUN_ID --work DIR

It prints what it finds and judges nothing. The dry run's version sorts below every release, so dnf needs --allow-downgrade.
"""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

import linux
from common import CODE, download, last_releases, plain

fedora = linux.DISTROS["fedora"]
fedora["containerfile"] = str(fedora["containerfile"]).replace("fedora:44", "fedora:45")
STEM = next(p for p in linux.PRODUCTS if p.name == "stem")


def say(kind: str, what: str, text: str = "") -> None:
    print(f"{kind} {what}", *(f"      {CODE.sub(chr(92) + '1REDACTED', line)[:1000]}" for line in text.splitlines() if line.strip()), sep="\n", flush=True)


class Stem:
    def __init__(self, run: linux.Acceptance) -> None:
        self.run = run

    def sh(self, command: str) -> str:
        done = self.run.sh(f"set -o pipefail\n{command}\necho \"exit $?\"", timeout=1200)
        return (done.stdout + done.stderr).strip()

    def guest(self, what: str) -> str:
        body = {"do": what, "password": self.run.password, "username": self.run.usernames.get("stem", "admin")}
        done = subprocess.run(["podman", "exec", "-i", self.run.name, "python3", "/root/guest.py"], input=json.dumps(body), capture_output=True, text=True, timeout=400, check=False)
        return (done.stdout + done.stderr[-1500:]).strip()

    def files(self) -> dict[str, str]:
        return dict(line.split(" ", 1) for line in self.guest("files").splitlines())

    def fresh(self, which: int) -> None:
        self.run.start()
        say("DID  ", "a second interface, eth1, and a computer at its other end", self.sh(
            "ip netns add far && ip link add eth1 type veth peer name peer1 && ip link set peer1 netns far && ip address add 10.99.0.1/24 dev eth1 && ip link set eth1 up && "
            "ip -n far address add 10.99.0.2/24 dev peer1 && ip -n far link set peer1 up"))
        subprocess.run(["podman", "cp", str(Path(__file__).with_name("stem_guest.py")), f"{self.run.name}:/root/guest.py"], check=True)
        self.run.first_run(STEM, self.run.install([STEM], which))
        self.kept = self.run.mark(STEM)

    def look(self, when: str) -> None:
        now = self.run.version(STEM)
        say("FOUND", f"{when} | answers {now or 'nothing'} | marks in its folders {'kept' if self.run.sh(self.kept).returncode == 0 else 'GONE'}",
            (self.guest("look") if now else "") + "\n" + self.sh("systemctl show -P ActiveState,SubState,NRestarts stem | xargs; rpm -q stem; ls -dA /var/lib/.stem-update-* 2>/dev/null | wc -l | sed 's/$/ update folders/'"))
        if now:
            self.run.sign_in(STEM, when)
        else:
            say("LOG  ", when, self.sh("journalctl --no-pager -o cat -n 40 -u stem | tail -15"))


def compare(before: dict[str, str], after: dict[str, str]) -> None:
    same = [name for name in before if after.get(name) == before[name]]
    say("FILES", f"{len(same)} unchanged", ", ".join(same))
    say("FILES", "changed", ", ".join(name for name in before if name in after and after[name] != before[name]))
    say("FILES", "gone", ", ".join(name for name in before if name not in after))
    say("FILES", "new", ", ".join(name for name in after if name not in before))


def by_hand(stem: Stem) -> None:
    """The two commands on the release page, and what comes after."""
    before = stem.files()
    say("DID  ", "dnf install", stem.sh(f"dnf install -y --allow-downgrade {stem.run.package(STEM, 1)}/* 2>&1 | grep -E '>>>|Warning|Complete|Error|rror:'"))
    print(f"it runs before it is started by hand: {bool(stem.run.version(STEM)) or stem.run.wait_up(STEM)}", flush=True)
    say("DID  ", "systemctl start stem", stem.sh("systemctl start stem"))
    print(f"it runs: {stem.run.wait_up(STEM)}", flush=True)
    stem.look("after the two commands")
    compare(before, stem.files())
    say("DID  ", "a trial once more", stem.guest("trial"))
    say("DID  ", "the reflector's settings and pairings anew", stem.guest("again"))
    stem.look("set up again")
    compare(before, stem.files())
    say("LOG  ", "warnings since then", stem.sh("journalctl --no-pager -o cat -u stem | grep -E 'level=(WARN|ERROR)' | tail -20"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    packages, browser = args.work / "packages", args.work / "browser"
    packages.mkdir(parents=True)
    browser.mkdir()
    older, latest = last_releases("stem", None)
    versions = (latest, linux.download_build(STEM, args.run, packages, ["fedora"]), older)
    for tag in (latest, older):
        download("stem", tag, linux.package_patterns(STEM, "fedora"), packages / "stem" / tag / "fedora")
    # A folder of releases, as `stem update --source` takes one.
    download("stem", latest, ["*.x86_64.rpm*", "checksums.txt*", "*.intoto.jsonl*"], packages / "releases" / latest)
    (packages / "releases/latest").write_text(latest + "\n")
    subprocess.run(["podman", "build", "-q", "-t", linux.BROWSER_IMAGE, "-"], check=True, text=True, stdout=subprocess.DEVNULL, input=linux.BROWSER_CONTAINERFILE)
    for name in linux.BROWSER_FILES:
        shutil.copy(Path(__file__).with_name(name), browser)
    subprocess.run(["podman", "run", "--rm", "-v", f"{browser}:/work:Z", "-w", "/work", linux.BROWSER_IMAGE, "npm", "ci", "--silent"], check=True)
    stem = Stem(linux.Acceptance("fedora", [STEM], packages, {"stem": versions}, browser, set()))

    print(f"\n=== {plain(latest)} -> {versions[1]}", flush=True)
    stem.fresh(0)
    say("DID  ", "one of everything", stem.guest("fill"))
    stem.look(f"{plain(latest)}, filled")
    by_hand(stem)

    print(f"\n=== {plain(older)} -> a failed update to {plain(latest)} -> {versions[1]}", flush=True)
    stem.fresh(2)
    say("DID  ", "one of everything", stem.guest("fill"))
    stem.look(f"{plain(older)}, filled")
    say("DID  ", "stem update", stem.sh("stem update --source /packages/releases 2>&1 | tail -4"))
    stem.look("after the failed update")
    by_hand(stem)
    return 0


if __name__ == "__main__":
    sys.exit(main())
