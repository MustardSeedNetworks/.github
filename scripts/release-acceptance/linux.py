#!/usr/bin/env python3
"""Release acceptance on Linux (LS-ACCEPT, FR-ACCEPT): the published packages.

Installs all four products' packages from their GitHub releases in one systemd
container per distribution, then checks what an operator meets: the first-run
link and setup, the app-menu entry, opening it again while the product runs, a
port fallback, the app switcher, a reboot, an upgrade and an uninstall.

    linux.py --distro ubuntu --distro fedora [--version seed=v0.305.0 ...] [--build seed=RUN_ID ...]

Needs podman and a signed-in gh. Nothing it prints holds a setup code or a
password.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from common import (
    BROWSER_FILES,
    DRY_RUN,
    FINGERPRINT,
    HERE,
    OTHER_NAME,
    REACHABLE,
    SETUP_LINK,
    SIBLINGS_TTL,
    Report,
    after_install,
    browser_result,
    by_hand,
    download,
    is_version,
    kept_certificate,
    last_releases,
    pairs,
    plain,
    releases_in,
    since,
    the_package,
    turned_down,
)
from saved_files import (
    BACKUPS,
    ELSEWHERE,
    FROM_PAGE,
    IN_NO_BACKUP,
    KEEPS,
    RESUMES,
    SAID_ELSEWHERE,
    SavedFiles,
    backup_checks,
    check_listed,
    checks_of_files,
    license_checks,
    listed_checks,
    names_license,
    page_checks,
    program,
    restored,
    restores,
    settings_checks,
)

BROWSER_IMAGE = "accept-browser"
# certutil gives a browser a certificate the way its own import dialog does.
BROWSER_CONTAINERFILE = """
FROM mcr.microsoft.com/playwright:v1.65.2-noble
RUN apt-get update -qq && apt-get install -y -qq libnss3-tools
"""


@dataclass(frozen=True)
class Product:
    name: str
    repo: str
    binary: str
    service: str
    port: int
    data: str
    package: str


PRODUCTS = [
    Product("seed", "seed", "seed", "seed", 8443, "/var/lib/seed", "seed"),
    Product("stem", "stem", "stem", "stem", 8444, "/var/lib/stem", "stem"),
    Product("niac", "niac-go", "niac", "niac", 8445, "/var/lib/niac", "niac"),
    Product("trellis", "trellis", "trellisd", "trellisd", 8446, "/var/lib/trellis", "trellisd"),
]

DISTROS = {
    "ubuntu": {
        "suffix": "_amd64.deb",
        "containerfile": """
FROM docker.io/library/ubuntu:26.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y systemd systemd-sysv dbus curl ca-certificates \\
    xdg-utils libglib2.0-bin desktop-file-utils libcap2-bin python3 iproute2 procps sudo
""",
        "mounts": [],
        "install": "apt-get update -qq && apt-get install -y",
        "again": "apt-get update -qq && apt-get install -y --reinstall",
        "older": "--allow-downgrades",
        "remove": "apt-get remove -y",
        "purge": "apt-get purge -y",
    },
    "fedora": {
        "suffix": ".x86_64.rpm",
        "containerfile": """
FROM registry.fedoraproject.org/fedora:44
RUN dnf install -y systemd dbus-daemon curl ca-certificates xdg-utils glib2 \\
    desktop-file-utils libcap python3 iproute procps-ng util-linux-script sudo
""",
        # A volume is on the disk's own file system. The other distribution's data is on the container's overlay.
        "mounts": ["-v", "/var/lib"],
        "install": "dnf install -y",
        "again": "dnf reinstall -y",
        "older": "--allow-downgrade",
        "remove": "dnf remove -y",
        "purge": "dnf remove -y",
    },
}

# The first release whose <service>-update-boot.timer comes every five minutes. A package has to
# restart a timer that has fired since the boot, or that one ignores its new file until the next boot.
# What a dry run built has no version to compare and counts as having it: a run by hand on a commit
# from before that release is red without a fault.
REPEATS = {"seed": "0.311.0", "stem": "0.58.0", "niac": "0.164.0", "trellis": "0.35.0"}

# An address of the container that is not a loopback one, and how each product is told to listen on
# it alone. Seed has no such setting: it always listens on every address.
OWN_ADDRESS = "192.0.2.10"
LISTEN = {
    "stem": f"ExecStart=\nExecStart=/usr/bin/stem web --host {OWN_ADDRESS}",
    "niac": f"ExecStart=\nExecStart=/usr/bin/niac daemon --listen {OWN_ADDRESS}:8445",
    "trellis": f"Environment=TRELLIS_ADDR={OWN_ADDRESS}:8446",
}

BACKUP = "/root/gate-backup.tar.gz"
# The folders that are empty on a computer without the product's data.
RESTORED = {
    "seed": "/var/lib/seed /etc/seed",
    "stem": "/var/lib/stem",
    # Only the library: the account belongs to the computer.
    "niac": "/var/lib/niac/.niac/library",
    "trellis": "/var/lib/trellis",
}
OTHER_MACHINE = "0123456789abcdef0123456789abcdef"

START_SIMULATION = "niac simulation start basic-network -i sim0 --attachment-mode direct --approve-interface --session gate"
STOP_SIMULATION = "niac simulation stop gate 2>&1"

# A desktop user whose browser records the address it was asked to open.
DESKTOP_USER = """
RUN useradd -m desk && printf '#!/bin/sh\\necho "$1" >> /tmp/opened\\n' > /usr/local/bin/record-browser \\
    && chmod 755 /usr/local/bin/record-browser
CMD ["/sbin/init"]
"""

# What an uninstall must give back.
SNAPSHOT = r"""
find /etc/ssl/certs /usr/local/share/ca-certificates /etc/pki/ca-trust /usr/share/applications \
     /usr/share/icons/hicolor /etc/systemd/system /usr/lib/systemd/system /etc/sudoers.d \
     /usr/share/polkit-1 /etc/firewalld /etc/ufw \( -type f -o -type l \) 2>/dev/null |
  grep -E '(seed|stem|niac|trellis)[^/]*$|/[0-9a-f]{8}\.[0-9]$' | sort | sed 's/^/file /'
{ sha256sum /etc/ssl/certs/ca-certificates.crt /etc/pki/tls/certs/ca-bundle.crt 2>/dev/null; } | sed 's/^/trust /'
systemctl list-units --all --plain --no-legend --type=service,socket,timer,path | awk '$2 != "not-found" {print "unit " $1}' |
  grep -E '(seed|stem|niac|trellis)' | sort
getent passwd seed stem niac trellis | cut -d: -f1 | sed 's/^/user /'
"""


class Acceptance(Report):
    """One distribution's run: a container, and the checks made in it."""

    def __init__(self, distro: str, products: list[Product], packages: Path, versions: dict[str, tuple[str, ...]], work: Path,
                 others: set[str]):
        super().__init__(distro, versions, others)
        self.distro = distro
        self.spec = DISTROS[distro]
        self.products = products
        self.packages = packages
        self.work = work
        self.name = f"accept-{distro}"
        self.usernames: dict[str, str] = {}
        self.host = "localhost"  # where the product under test answers
        self.formats: dict[str, dict[str, dict[str, int]]] = {}  # by product, release and kind of file

    def sh(self, script: str, user: str = "root", timeout: int = 600) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["podman", "exec", "--user", user, self.name, "bash", "-c", script],
            capture_output=True, text=True, timeout=timeout, check=False,
        )

    def start(self) -> None:
        image = f"accept-{self.distro}"
        subprocess.run(["podman", "build", "-q", "-t", image, "-"], check=True, text=True, stdout=subprocess.DEVNULL,
                       input=self.spec["containerfile"] + DESKTOP_USER)
        self.stop()
        self.host = "localhost"
        subprocess.run(["podman", "run", "-d", "--name", self.name, "--systemd=always", "--privileged",
                        "-v", f"{self.packages}:/packages:ro,Z", "-v", f"{HERE}:/acceptance:ro,z", *self.spec["mounts"], image], check=True, stdout=subprocess.DEVNULL)
        self.wait_booted()

    def stop(self) -> None:
        subprocess.run(["podman", "rm", "-f", "-v", "-i", "-t", "5", self.name], check=False, capture_output=True)

    def wait_booted(self) -> None:
        for _ in range(60):
            if self.sh("systemctl is-system-running").stdout.strip() in ("running", "degraded"):
                return
            time.sleep(1)
        raise RuntimeError(f"{self.name} did not boot")

    def browser(self, **request: object) -> dict[str, object]:
        body = {"username": "admin", "password": self.password, "ignoreCertificate": True,
                "screenshot": f"/work/{self.distro}-failure.png", **request}
        run = subprocess.run(
            ["podman", "run", "--rm", "-i", "--network", f"container:{self.name}", "-v", f"{self.work}:/work:Z",
             "-w", "/work", BROWSER_IMAGE, "node", "browser.ts"],
            input=json.dumps(body), capture_output=True, text=True, timeout=400, check=False,
        )
        return browser_result(run)

    def package(self, product: Product, which: int) -> str:
        return shlex.quote(f"/packages/{product.name}/{self.versions[product.name][which]}/{self.distro}")

    def install(self, products: list[Product], which: int, again: bool = False) -> str:
        """again: the version that is there already, which is an upgrade to the package."""
        files = " ".join(f"{self.package(p, which)}/*" for p in products)
        # A dry run's version sorts below the release it upgrades from.
        older = self.spec["older"] if any(self.versions[p.name][which].startswith(DRY_RUN) for p in products) else ""
        run = self.sh(f"{self.spec['again' if again else 'install']} {older} {files} 2>&1", timeout=900)
        names = ", ".join(p.name for p in products)
        self.check(run.returncode == 0, f"install {names} {('previous', 'new', 'older')[min(which, 2)]} release", run.stdout[-1500:])
        return run.stdout

    def open_from_menu(self, product: Product) -> str:
        """Runs the app-menu entry as the desktop user; returns the page it opened."""
        run = self.sh(
            f"rm -f /tmp/opened; entry=$(grep -lE '^Exec=(/usr/bin/)?{product.binary} open' /usr/share/applications/*.desktop); "
            "BROWSER=record-browser gio launch \"$entry\"; "
            "for _ in $(seq 50); do [ -s /tmp/opened ] && break; sleep 0.2; done; cat /tmp/opened", user="desk")
        return run.stdout.strip().splitlines()[-1] if run.stdout.strip() else f"nothing ({run.stderr.strip()[:200]})"

    def main_pid(self, product: Product) -> str:
        return self.sh(f"systemctl show -p MainPID --value {product.service}").stdout.strip()

    def wait_up(self, product: Product, port: int | None = None) -> bool:
        probe = f"curl -sk --max-time 3 https://{self.host}:{port or product.port}/__version"
        for _ in range(60):
            if f'"{product.name}"' in self.sh(probe).stdout:
                return True
            time.sleep(1)
        return False

    def version(self, product: Product) -> str:
        """What the running service says it is, or nothing if it does not answer."""
        found = re.search(r'"version":\s*"([^"]*)"', self.sh(f"curl -sk --max-time 3 https://{self.host}:{product.port}/__version").stdout)
        return found.group(1) if found else ""

    def first_run(self, product: Product, output: str, start: str = "") -> None:
        """start: what is upgraded from, when a run upgrades from more than one release."""
        of = f" ({start})" if start else ""
        self.check(self.sh(f"systemctl is-active {product.service} && systemctl is-enabled {product.service}").returncode == 0,
                   f"{product.name}: the service runs and starts with the computer{of}",
                   self.sh(f"systemctl status --no-pager {product.service} | tail -15").stdout)
        links = re.findall(SETUP_LINK.format(port=product.port), output)
        self.check(len(links) == 1, f"{product.name}: the install prints one first-run link{of}", f"found {len(links)}")
        self.check("sudo " not in output, f"{product.name}: the install output asks for no sudo command{of}")
        status = self.sh(f"curl -sk -o /dev/null -w '%{{http_code}}' https://localhost:{product.port}/api/v1/setup/status").stdout
        self.check(status == "200", f"{product.name}: a setup code is available after a default install{of}", f"status {status}")
        if links:
            done = self.browser(mode="setup", link=links[0], origin=f"https://localhost:{product.port}", updates="off")
            self.check(bool(done["ok"]), f"{product.name}: setup finishes in the browser from that link{of}", json.dumps(done))
            self.usernames[product.name] = str(done.get("username", "admin"))

    def trust(self, product: Product) -> None:
        verified = f"curl -s -o /dev/null --max-time 5 https://localhost:{product.port}/__version"
        self.check(self.sh(verified).returncode != 0, f"{product.name}: nothing is trusted without being asked")
        run = self.sh(f"{product.binary} install-ca")
        self.check(run.returncode == 0 and self.sh(verified).returncode == 0,
                   f"{product.name}: no certificate warning once the certificate is trusted", run.stdout + run.stderr)

    def fingerprint(self, product: Product) -> str:
        return self.sh(f'python3 -c "{FINGERPRINT.format(port=product.port)}"').stdout.strip()

    def rename(self, name: str) -> str:
        """Gives the container another name, and returns the one it had."""
        run = self.sh(f"python3 -c 'import socket; print(socket.gethostname()); socket.sethostname(\"{name}\")'")
        if run.returncode:
            raise RuntimeError(f"the container cannot be given another name: {run.stderr[-300:]}")
        return run.stdout.strip()

    def become(self, machine: str) -> str:
        """Gives the container another machine ID, which a license is bound to, and returns the one it had."""
        run = self.sh(f"cat /etc/machine-id && echo {machine} > /etc/machine-id && grep -qx {machine} /etc/machine-id")
        if run.returncode:
            raise RuntimeError(f"the container cannot be given another machine ID: {run.stderr[-300:]}")
        return run.stdout.strip()

    def reachable(self, product: Product) -> None:
        """Trellis opened to other computers needs a certificate for this computer's name. It makes one at its start, to be trusted once."""
        self.sh(f"""mkdir -p /etc/systemd/system/{product.service}.service.d
printf '[Service]\\nEnvironment=TRELLIS_ADDR=0.0.0.0:{product.port}\\n' > /etc/systemd/system/{product.service}.service.d/reachable.conf
systemctl daemon-reload; systemctl restart {product.service}""")
        self.wait_up(product)
        trust = self.sh(f"{product.binary} install-ca")
        run = self.sh(f"curl -sS -o /dev/null --max-time 5 --resolve {OTHER_NAME}:{product.port}:127.0.0.1 https://{OTHER_NAME}:{product.port}/__version")
        self.check(trust.returncode == 0 and run.returncode == 0, f"{product.name}: {REACHABLE}", trust.stdout + trust.stderr + run.stderr)

    def trust_in_browsers(self, product: Product) -> None:
        for engine in ("chromium", "firefox"):
            got = self.browser(mode="trust", engine=engine, origin=f"https://localhost:{product.port}")
            self.check(bool(got["ok"]), f"{product.name}: Trust this certificate ends the warning in {engine.title()}", json.dumps(got))

    def port_fallback(self, product: Product) -> None:
        self.sh(f"systemctl stop {product.service}")
        self.sh(f"systemd-run --unit=accept-squatter python3 -m http.server {product.port}")
        time.sleep(2)
        self.sh(f"systemctl start {product.service}")
        port = next((p for p in range(product.port + 1, product.port + 11) if p not in {q.port for q in self.products} and
                     f'"{product.name}"' in self.sh(f"sleep 1; curl -sk --max-time 3 https://localhost:{p}/__version").stdout), 0)
        opened = self.open_from_menu(product)
        self.check(port != 0 and opened == f"https://localhost:{port}/",
                   f"{product.name}: with its port taken, the menu entry opens the port it moved to", f"moved to {port}, opened {opened}")
        self.sh(f"systemctl stop accept-squatter {product.service}; systemctl start {product.service}")
        self.wait_up(product)

    def listed(self, product: Product) -> set[str]:
        """The products its app switcher lists."""
        got = self.browser(mode="switcher", username=self.usernames.get(product.name, "admin"), origin=f"https://localhost:{product.port}")
        return self.read_switcher(product.name, got, {p.port: p.name for p in PRODUCTS})

    def sign_in(self, product: Product, when: str) -> None:
        got = self.browser(mode="signin", username=self.usernames.get(product.name, "admin"), origin=f"https://{self.host}:{product.port}")
        self.check(bool(got["ok"]), f"{product.name}: sign-in works {when}", json.dumps(got))

    def backup(self, product: Product) -> None:
        """NIAC's backup is of the service's library, never of the one in root's home (niac-go#3790)."""
        made = self.browser(mode="scenario", username=self.usernames.get(product.name, "admin"), origin=f"https://localhost:{product.port}")
        names = made.get("detail")
        if not self.check(bool(made["ok"]) and isinstance(names, list) and len(names) == 1,
                          f"{product.name}: a scenario is saved in the browser", json.dumps(made)):
            return
        # Everything in root's home, and what in the service's data is not the service's.
        others = f"find /root; find {product.data} ! -user {product.name}"
        before = self.sh(others).stdout
        run = self.sh("sudo niac backup /tmp/root.tar.gz 2>&1 && tar -tzf /tmp/root.tar.gz")
        left = sorted(set(self.sh(others).stdout.splitlines()) ^ set(before.splitlines()))
        self.check(run.returncode == 0 and str(names[0]) in run.stdout and not left,
                   f"{product.name}: a backup as root holds that scenario and leaves nothing of root's behind",
                   f"exit {run.returncode}, changed: {left}, looking for {names[0]} in:\n{run.stdout[-800:]}")
        run = self.sh("sudo -H -u niac niac backup /tmp/niac.tar.gz 2>&1 && tar -tzf /tmp/niac.tar.gz")
        self.check(run.returncode == 0 and str(names[0]) in run.stdout,
                   f"{product.name}: a backup as the service's account holds that scenario", f"{names[0]} is not in:\n{run.stdout[-800:]}")

    def snapshot(self) -> set[str]:
        return set(self.sh(SNAPSHOT).stdout.splitlines())

    def mark(self, product: Product) -> str:
        """Leaves a file in each folder the product keeps, and returns the check that all of them survived."""
        files = f"$(ls -d {product.data} /etc/{product.name} /var/log/{product.name} 2>/dev/null)"
        self.sh(f"for d in {files}; do echo {product.name} > $d/keep-me; chown {product.name} $d/keep-me; done")
        kept = self.sh(f"ls {product.data}/keep-me /etc/{product.name}/keep-me /var/log/{product.name}/keep-me 2>/dev/null").stdout.split()
        return " && ".join(f"[ \"$(cat {f})\" = {product.name} ]" for f in kept) + f" && [ $(stat -c %U {product.data}/keep-me) = {product.name} ]"

    def reinstall(self, marks: dict[str, str]) -> None:
        for product in self.products:
            self.install([product], 1)
            self.wait_up(product)
            self.check(self.sh(marks[product.name]).returncode == 0, f"{product.name}: a reinstall keeps its data, settings and logs")
            self.sign_in(product, "after a reinstall")
            plain = self.sh(f"curl -s https://localhost:{product.port}/__version")
            self.check(plain.returncode == 60, f"{product.name}: the uninstall took its certificate's trust out", f"curl exited {plain.returncode}")
        for product in self.products:
            run = self.sh(f"{self.spec['remove']} {product.package} 2>&1")
            self.check(run.returncode == 0, f"{product.name}: uninstall after a reinstall", run.stdout[-1500:])

    def remove_one_of(self, products: list[Product]) -> list[Product]:
        """Uninstalls the last product; returns the others, whose app switchers must follow."""
        *kept, gone = products
        run = self.sh(f"{self.spec['remove']} {gone.package} 2>&1")
        self.check(run.returncode == 0, f"{gone.name}: uninstall", run.stdout[-1500:])
        self.check(self.sh(f"grep -lE '^Exec=(/usr/bin/)?{gone.binary} open' /usr/share/applications/*.desktop").returncode != 0,
                   f"{gone.name}: its menu entry is gone")
        time.sleep(SIBLINGS_TTL)
        self.switchers({p.name: self.listed(p) for p in kept})
        return kept

    def clean_install(self) -> None:
        self.start()
        before = self.snapshot()
        # One at a time, so each product's own output holds its own link.
        for product in self.products:
            output = self.install([product], 1)
            self.first_run(product, output)
        for product in self.products:
            entry = self.sh(f"f=$(grep -lE '^Exec=(/usr/bin/)?{product.binary} open' /usr/share/applications/*.desktop) && desktop-file-validate $f && "
                            "icon=$(sed -n 's/^Icon=//p' $f) && ls /usr/share/icons/hicolor/*/apps/$icon.*")
            self.check(entry.returncode == 0, f"{product.name}: the app-menu entry is valid and has its icon", entry.stdout + entry.stderr)
            pid, page = self.main_pid(product), f"https://localhost:{product.port}/"
            first, again = self.open_from_menu(product), self.open_from_menu(product)
            self.check(first == page, f"{product.name}: the menu entry opens its page", f"opened {first}")
            self.check(again == page and self.main_pid(product) == pid,
                       f"{product.name}: opening it again reuses the running copy", f"opened {again}")
            self.trust_in_browsers(product)
            self.trust(product)
            interactive = self.sh(f"BROWSER=record-browser script -qec '{product.binary} open' /dev/null", user="desk")
            self.check(interactive.returncode == 0, f"{product.name}: `{product.binary} open` works in a terminal",
                       interactive.stdout + interactive.stderr)
        self.port_fallback(self.products[min(1, len(self.products) - 1)])
        time.sleep(SIBLINGS_TTL)
        if len(self.products) > 1:
            self.switchers({p.name: self.listed(p) for p in self.products})

        subprocess.run(["podman", "restart", "-t", "20", self.name], check=True, capture_output=True)
        self.wait_booted()
        for product in self.products:
            self.check(self.wait_up(product), f"{product.name}: it is back after a reboot")
            self.sign_in(product, "after a reboot")
            if product.name == "niac":
                self.backup(product)

        marks = {product.name: self.mark(product) for product in self.products}
        kept = self.products
        if len(kept) > 1:
            kept = self.remove_one_of(kept)
        for product in kept:
            run = self.sh(f"{self.spec['remove']} {product.package} 2>&1")
            self.check(run.returncode == 0, f"{product.name}: uninstall", run.stdout[-1500:])
            self.check(product.data in run.stdout, f"{product.name}: the uninstall says where the data is", run.stdout[-600:])
        for product in self.products:
            self.check(self.sh(marks[product.name]).returncode == 0, f"{product.name}: an uninstall keeps its data, settings and logs")
        self.reinstall(marks)
        if self.distro == "ubuntu":
            names = " ".join(p.package for p in self.products)
            run = self.sh(f"{self.spec['purge']} {names} 2>&1")
            self.check(run.returncode == 0, "purge", run.stdout[-1500:])
            for product in self.products:
                self.check(self.sh(f"[ ! -e {product.data} ]").returncode == 0, f"{product.name}: a purge removes its data")
            self.compare(before, self.snapshot(), "After a purge")
        else:
            # rpm has no purge; the docs give this command instead.
            for product in self.products:
                self.sh(f"rm -rf {product.data} /etc/{product.name} /etc/{product.name}-policy /var/log/{product.name}; userdel {product.name}")
            self.compare(before, self.snapshot(), "After an uninstall and deleting the data")

    def next_run(self, timer: str) -> float | None:
        """In how many seconds systemd starts the timer's service, or None if it never will."""
        listed = self.sh(f"systemctl list-timers --all -o json {timer}; date +%s.%N").stdout.splitlines()
        planned = json.loads(listed[0])
        return planned[0]["next"] / 1e6 - float(listed[-1]) if planned and planned[0]["next"] else None

    def let_fire(self, timer: str) -> None:
        """Has the timer of the release that is installed run once, as it has on a host that was up for a while."""
        self.sh(f"systemctl start {timer}")
        # It runs two minutes after the boot, up to ten seconds late, and gets 20 more on a slow runner.
        fired = self.sh(f"for _ in $(seq 150); do [ \"$(systemctl show -p LastTriggerUSecMonotonic --value {timer})\" != 0 ] && exit 0; sleep 1; done; exit 1")
        if fired.returncode:
            raise RuntimeError(f"{timer} did not run within 150 s; it is due two minutes after the boot")

    def repeats(self, product: Product, old: str) -> None:
        """The timer that fired under the old release runs again within the new one's five minutes."""
        left = None
        for _ in range(30):
            left = self.next_run(f"{product.service}-update-boot.timer")
            if left is not None:
                break
            time.sleep(1)
        # The minutes and the timer's accuracy.
        self.check(left is not None and 0 < left <= 310, f"{product.name}: {timer_repeats(old)}",
                   "no run is planned" if left is None else f"the next run is in {left:.0f} s")

    def kept_off(self, product: Product, old: str) -> None:
        """An upgrade starts neither a timer that was stopped nor one that was masked.

        It stays masked, so this comes last in its container: no purge or comparison follows there.
        """
        timer = f"{product.service}-update-boot.timer"
        active = self.sh(f"systemctl is-active {timer}").stdout.strip()
        self.check(active == "inactive", f"{product.name}: {STAYS_STOPPED} ({old})", f"it is {active}")
        # A second installation of the same package is an upgrade to dpkg. systemd calls a timer that is
        # masked while it runs failed, so it is stopped first.
        self.sh(f"systemctl stop {timer}; systemctl mask {timer}")
        self.install([product], 1, again=True)
        state = " ".join(self.sh(f"systemctl is-enabled {timer}; systemctl is-active {timer}").stdout.split())
        self.check(state == "masked inactive", f"{product.name}: {STAYS_MASKED}", f"it is {state}")

    def upgrade(self, start: int = 0) -> None:
        """Installs the new release over the previous one, with start 2 over the one before that, and with more over the ones before v1's formats changed."""
        self.start()
        for product in [p for p in self.products if start < len(self.versions[p.name])]:
            old, new = self.versions[product.name][start], self.versions[product.name][1]
            output = self.install([product], start)
            self.first_run(product, output, old)
            marked = self.mark(product)
            settings = f"find {product.data} -name update.json -exec cat {{}} +"
            chosen = self.sh(settings).stdout
            certificate = self.fingerprint(product)
            files = self.saved_files(product) if since(KEEPS, product.name, new) else None
            keeps = since(KEEPS, product.name, old)
            if files and keeps:
                files.save()
                self.formats.setdefault(product.name, {})[old] = files.formats
                self.back_up(product, old)
                files.pause()
            name = self.rename(OTHER_NAME)
            timer = f"{product.service}-update-boot.timer"
            with_timer = repeats_from(product.name, new)
            if with_timer and start == 0:
                self.let_fire(timer)
            elif with_timer and start == 2 and self.distro == "ubuntu":
                self.sh(f"systemctl start {timer}; systemctl stop {timer}")
            output = self.install([product], 1)
            self.wait_up(product)
            self.kept_certificate(product.name, old, certificate, self.fingerprint(product))
            version = self.version(product)
            self.check(is_version(version, new), f"{product.name}: the upgrade from {old} runs {new}", f"{version or 'nothing'} runs")
            self.check("/setup#code=" not in output, f"{product.name}: the upgrade from {old} offers no new setup link")
            self.check(self.sh(marked).returncode == 0, f"{product.name}: the upgrade from {old} keeps its data, settings and logs")
            now = self.sh(settings).stdout
            # Setup chose off. A release that saved no choice leaves none to compare, and none may appear that calls out.
            self.check(now == chosen if chosen else not now or json.loads(now).get("mode") == "off",
                       f"{product.name}: the upgrade from {old} keeps the choice about updates", f"was {chosen or 'none'}, is {now or 'none'}")
            self.sign_in(product, f"after the upgrade from {old}")
            if files and keeps:
                # Before anything restarts the product: a paused reflector comes back at the first start only.
                files.look(f"after the upgrade from {old}")
            if with_timer and start == 0:
                self.repeats(product, old)
            elif with_timer and start == 2 and self.distro == "ubuntu":
                self.kept_off(product, old)
            if product.name == "trellis" and start == 0:
                self.reachable(product)
            if files and not keeps:
                self.install_again(product, files)
            elif files:
                self.restore(product, files, old)
            self.rename(name)

    def update_itself(self, releases: str, manual: bool) -> None:
        """The previous release installs the new one with its own updater, and undoes it when it does not start."""
        for product in self.products:
            old, new = map(plain, self.versions[product.name][:2])
            update = f"{product.binary} update --source {releases} 2>&1"
            self.start()
            if manual:
                self.first_run(product, self.install([product], 0))
                marked, pid = self.mark(product), f"systemctl show -p MainPID --value {product.service}"
                before, run = self.sh(pid).stdout.strip(), self.sh(update, timeout=1200)
                self.turned_down(product.name, (run.returncode, run.stdout), (before, self.sh(pid).stdout.strip()), self.version(product),
                                 self.sh("find /var/lib -maxdepth 4 -name '.*-update-*'").stdout.strip(),
                                 self.sh(f"find {product.data} -name update-status.json -exec cat {{}} +").stdout)
                self.check(self.sh(marked).returncode == 0, f"{product.name}: a refused update keeps its data, settings and logs")
                self.sign_in(product, "after a refused update")
                continue
            # An updater swaps directories in one step where the file system can, and moves them one by one where it cannot.
            print(f"{self.distro}: the data is on {self.sh('stat -f -c %T /var/lib').stdout.strip()}", flush=True)
            self.first_run(product, self.install([product], 0))
            if product.name == "niac":
                self.simulating(product, update)
            run = self.sh(update, timeout=1200)
            self.wait_up(product)
            now = self.version(product)
            self.check(run.returncode == 0 and is_version(now, new), f"{product.name}: {old} updates itself to {new}", f"{now or 'nothing'} runs\n{run.stdout[-1500:]}")
            self.sign_in(product, "after it updated itself")
            if product.name == "niac":
                started, said = self.simulation()
                self.check(started, f"{product.name}: the same simulation starts again after the update", said)
                self.sh(STOP_SIMULATION)
            self.roll_back(product, "an update")
            self.cut_off(product, update)
            # On a system of its own, so that this runs whatever happened above.
            self.start()
            self.first_run(product, self.install([product], 0))
            self.undo(product, update)
            self.install_after_undo(product, update)
            self.start()
            self.first_run(product, self.install([product], 0))
            if own_address(self.distro, product):
                self.listen_on_own_address(product)
            self.press_install(product, releases)

    def listen_on_own_address(self, product: Product) -> None:
        """The updater has to ask the new release where it listens, or it undoes an update that is in order."""
        folder = f"/etc/systemd/system/{product.service}.service.d"
        self.sh(f"""ip address add {OWN_ADDRESS}/32 dev lo; mkdir -p {folder}
cat > {folder}/listen.conf <<'CONF'
[Service]
{LISTEN[product.name]}
CONF
systemctl daemon-reload; systemctl restart {product.service}""")
        self.host = OWN_ADDRESS
        elsewhere = self.wait_up(product) and self.sh(f"curl -sk --max-time 3 https://localhost:{product.port}/__version").returncode != 0
        self.check(elsewhere, f"{product.name}: it listens on an address of its own, and nowhere else",
                   self.sh(f"ss -Hltnp 'sport = :{product.port}'; journalctl --no-pager -n 15 -u {product.service}").stdout)

    def press_install(self, product: Product, releases: str) -> None:
        """The previous release installs the new one when an administrator asks for it in Settings."""
        old, new = map(plain, self.versions[product.name][:2])
        unit = f"{product.service}-update.service"
        # Looks for releases there; the button installs one.
        looked = self.sh(f"{product.binary} update --mode check --source {releases} 2>&1")
        files = self.saved_files(product) if settings_checks(product.name, old) else None
        if files:
            files.save()
            files.reflect()
        pressed = self.browser(mode="update", product=product.name, origin=f"https://{self.host}:{product.port}", username=self.usernames.get(product.name, "admin"))
        self.check(bool(pressed["ok"]), f"{product.name}: Install can be pressed in Settings", f"{json.dumps(pressed)}\n{looked.stdout[-600:]}")
        late = after_install(lambda: self.version(product), lambda: self.sh(f"systemctl is-active {unit}").stdout.strip() not in ("inactive", "failed"),
                             old) if pressed["ok"] else ""
        self.wait_up(product)
        now = self.version(product)
        self.check(not late and is_version(now, new), f"{product.name}: {old} updates itself to {new} from Settings",
                   f"{now or 'nothing'} runs {late}\n{self.sh(f'journalctl --no-pager -n 30 -u {unit}').stdout[-1500:]}")
        self.sign_in(product, "after an update from Settings")
        if files:
            files.look("after an update from Settings")

    def simulation(self) -> tuple[bool, str]:
        """Starts NIAC's built-in scenario on an interface of its own. Returns whether it runs, and what was said."""
        run = self.sh(f"""ip link show sim0 >/dev/null 2>&1 || ip link add sim0 type veth peer name sim1
ip link set sim0 up; ip link set sim1 up
{START_SIMULATION} 2>&1""")
        return run.returncode == 0 and self.running_for() >= 0, run.stdout

    def running_for(self) -> float:
        """The seconds that a simulation has run, or less than none if there is none."""
        try:
            status = json.loads(self.sh("niac status --json").stdout)
            return float(status["uptime_seconds"]) if status["running"] else -1
        except (ValueError, KeyError, TypeError):
            return -1

    def simulating(self, product: Product, update: str) -> None:
        """An update would end a running simulation, so it waits until somebody stops it."""
        started, said = self.simulation()
        if not self.check(started, f"{product.name}: a simulation starts", said):
            return
        time.sleep(3)
        was, pid, ran = self.version(product), self.main_pid(product), self.running_for()
        run = self.sh(update, timeout=1200)
        now = self.running_for()
        self.check(run.returncode != 0 and "a simulation is running" in run.stdout and self.version(product) == was,
                   f"{product.name}: an update refuses while a simulation runs", f"it exited {run.returncode}\n{run.stdout[-800:]}")
        self.check(now > ran >= 0 and self.main_pid(product) == pid, f"{product.name}: the simulation runs on after that", f"for {ran} seconds before, {now} after")
        stopped = self.sh(STOP_SIMULATION)
        self.check(stopped.returncode == 0 and self.running_for() < 0, f"{product.name}: the simulation can be stopped", stopped.stdout)

    def saved_files(self, product: Product) -> SavedFiles:
        def ask(request: dict[str, object]) -> dict[str, object]:
            request |= {"origin": f"https://{self.host}:{product.port}", "username": self.usernames.get(product.name, "admin"), "password": self.password}
            return browser_result(subprocess.run(["podman", "exec", "-i", self.name, "python3", "-B", f"/acceptance/{program(product.name).name}"],
                                                 input=json.dumps(request), capture_output=True, text=True, timeout=400, check=False))

        return SavedFiles(product.name, self.check, ask, linux=True)

    def while_stopped(self, product: Product, script: str) -> subprocess.CompletedProcess[str]:
        """systemd refuses a service that starts often within a short time, as these checks have it do. That is not their subject."""
        run = self.sh(f"systemctl reset-failed {product.service}; systemctl stop {product.service}; ({script}) 2>&1; was=$?\n"
                      f"systemctl start {product.service}; exit $was")
        self.wait_up(product)
        return run

    def back_up(self, product: Product, old: str) -> None:
        run = self.while_stopped(product, f"rm -f {BACKUP}; {product.binary} {BACKUPS[product.name][0].format(BACKUP)}")
        self.check(run.returncode == 0, f"{product.name}: {old} makes a backup", run.stdout)

    def empty(self, product: Product) -> subprocess.CompletedProcess[str]:
        """What is left of the data would be found later, as if the backup had held it."""
        data = RESTORED[product.name]
        return self.while_stopped(product, f'find {data} -mindepth 1 -delete && left=$(find {data} -mindepth 1) && echo "left: $left" && test -z "$left"')

    def restore(self, product: Product, files: SavedFiles, old: str) -> None:
        """The new release restores the backup of the old one on another computer, which has none of its data."""
        machine = self.become(OTHER_MACHINE)
        emptied = self.empty(product)
        run = self.while_stopped(product, f"{product.binary} {BACKUPS[product.name][1].format(BACKUP)}")
        self.check(emptied.returncode == 0 and run.returncode == 0, f"{product.name}: {restores(old)}", f"{emptied.stdout}\n{run.stdout[-1500:]}")
        if said := SAID_ELSEWHERE.get(product.name):
            self.check(said in run.stdout, f"{product.name}: {names_license(old)}", run.stdout[-1500:])
        without = IN_NO_BACKUP[product.name] | {RESUMES.get(product.name, "")}
        files.look(restored(old), without, ELSEWHERE.get(product.name))
        if page_checks(product.name, old):
            emptied = self.empty(product)
            copied = subprocess.run(["podman", "cp", f"{self.name}:{BACKUP}", str(self.work / "backup.tar.gz")], capture_output=True, text=True, check=False)
            got = self.browser(mode="restore", origin=f"https://{self.host}:{product.port}", username=self.usernames.get(product.name, "admin"),
                               file="/work/backup.tar.gz")
            self.check(emptied.returncode == copied.returncode == 0 and bool(got["ok"]), f"{product.name}: {FROM_PAGE}", f"{emptied.stdout}\n{copied.stderr}\n{json.dumps(got)}")
            files.look("after its page restored a backup", without)
        self.become(machine)

    def install_again(self, product: Product, files: SavedFiles) -> None:
        """Without an older release that keeps its files, a restart and a second install show whether this one finds them."""
        files.save()
        # systemd refuses a service that starts often within a short time, as these checks have it do. That is not their subject.
        rested = f"systemctl reset-failed {product.service}"
        files.pause()
        self.sh(f"{rested}; systemctl restart {product.service}")
        self.wait_up(product)
        files.look("after a restart")
        files.pause()
        self.sh(rested)
        self.install([product], 1, again=True)
        self.wait_up(product)
        files.look("after it is installed again")

    def refuse(self, product: Product) -> None:
        """From here on systemd cannot start the new release. /run/refused gets a line for each time it tried."""
        # The version as a whole: 0.76.1 is not 0.76.10.
        new = re.escape(plain(self.versions[product.name][1]))
        self.sh(f"""mkdir -p {self.refusal(product).rpartition("/")[0]} && cat > /usr/local/bin/refuse-new <<'SH'
#!/bin/sh
test -e /run/refuse-all || /usr/bin/{product.binary} version | grep -qE '(^|[^0-9.]){new}([^0-9.]|$)' || exit 0
echo refused >> /run/refused
test -e /run/hang && sleep 20
exit 1
SH
chmod 755 /usr/local/bin/refuse-new
printf '[Service]\\nExecStartPre=+/usr/local/bin/refuse-new\\n' > {self.refusal(product)}
systemctl daemon-reload""")

    def refusal(self, product: Product) -> str:
        return f"/etc/systemd/system/{product.service}.service.d/refuse-new.conf"

    def undo(self, product: Product, update: str) -> None:
        self.undone(product, update)
        self.sign_in(product, "after an update that was undone")

    def undone(self, product: Product, update: str) -> None:
        old, new = map(plain, self.versions[product.name][:2])
        self.refuse(product)
        run = self.sh(update, timeout=1200)
        self.wait_up(product)
        now, refused = self.version(product), self.sh("cat /run/refused").stdout.count("refused")
        self.check(refused > 0, f"{product.name}: the update gets as far as starting {new}", f"systemd never tried to\n{run.stdout[-1500:]}")
        self.check(run.returncode != 0 and is_version(now, old), f"{product.name}: an update to {new} that does not start is undone, and {old} runs again",
                   f"the update exited {run.returncode}, {now or 'nothing'} runs\n{run.stdout[-1500:]}")

    def install_after_undo(self, product: Product, update: str) -> None:
        """Neither release starts, so the update stays unfinished until an administrator installs the new one. That one stays, with what it saves."""
        new = plain(self.versions[product.name][1])
        self.sh("touch /run/refuse-all")
        run = self.sh(update, timeout=1200)
        find = f"find /var/lib -maxdepth 4 -path '*/.{product.binary}-update-*/attempt.json'"
        unfinished = self.sh(find).stdout.strip()
        self.sh(f"rm /run/refuse-all {self.refusal(product)} && systemctl daemon-reload && systemctl reset-failed {product.service}")
        self.install([product], 1)
        self.wait_up(product)
        kept = self.mark(product)
        # The nightly run, what comes after a boot, and a restart.
        nightly = self.sh(f"""for unit in {product.service}-update {product.service}-update-boot; do systemctl start $unit.service; done
systemctl restart {product.service}; journalctl --no-pager -n 30 -u {product.service}-update -u {product.service}-update-boot""", timeout=1200)
        self.wait_up(product)
        now, left = self.version(product), self.sh(find).stdout.strip()
        self.check(run.returncode != 0 and bool(unfinished) and not left and is_version(now, new) and self.sh(kept).returncode == 0,
                   f"{product.name}: {new} installed by hand after an undone update stays, with its data",
                   f"the update exited {run.returncode} and left {unfinished or 'no mark'}, the later runs {'did not settle it' if left else 'settled it'}, "
                   f"{now or 'nothing'} runs\n{run.stdout[-700:]}\n{nightly.stdout[-900:]}")
        self.sign_in(product, "after that install by hand")

    def cut_off(self, product: Product, update: str) -> None:
        """The power fails while an update waits for the new release; it settles after the boot, and is then rolled back."""
        new = plain(self.versions[product.name][1])
        self.refuse(product)
        # The updater's mark of what it is doing. Releases with roots before 0.76 leave none (KNOWN).
        marks = f"find /var/lib -maxdepth 4 -path '*/.{product.binary}-update-*/attempt.json'"
        # The new release now hangs before it fails, so the updater waits for it.
        waiting = self.sh(f"""rm -f /run/refused; touch /run/hang
setsid sh -c '{update}' >/tmp/cut-off.log &
for _ in $(seq 600); do
  [ -s /run/refused ] && ! pgrep -x 'dpkg|rpm|dnf|dnf5|apt-get' >/dev/null && {{ {marks}; exit 0; }}
  sleep 0.2
done
tail -c 1200 /tmp/cut-off.log
exit 1""")
        subprocess.run(["podman", "kill", "-s", "KILL", self.name], check=True, capture_output=True)
        self.check(waiting.returncode == 0, f"{product.name}: the power fails while {new} is being started", waiting.stdout)
        subprocess.run(["podman", "start", self.name], check=True, capture_output=True)
        self.wait_booted()
        before, after = (set(out.split()) for out in (waiting.stdout if waiting.returncode == 0 else "", self.sh(marks).stdout))
        found = f"update marks before the power cut: {' '.join(sorted(before)) or 'none'}"
        self.check(bool(before) and before <= after, f"{product.name}: the boot leaves the update's mark alone", f"{found}\nafter the boot: {' '.join(sorted(after)) or 'none'}")
        self.sh(f"rm {self.refusal(product)} && systemctl daemon-reload")
        # What its timer starts two minutes after a boot.
        settled = self.sh(f"systemctl start {product.service}-update-boot.service; code=$?; journalctl --no-pager -n 20 -u {product.service}-update-boot; exit $code", timeout=1200)
        self.wait_up(product)
        now = self.version(product)
        self.check(settled.returncode == 0 and is_version(now, new), f"{product.name}: an update that was cut off is settled after the boot",
                   f"{now or 'nothing'} runs\n{(settled.stderr + settled.stdout)[-1500:]}")
        self.sign_in(product, "after an update that was cut off")
        self.roll_back(product, "an update that was cut off", found)

    def roll_back(self, product: Product, after: str, found: str = "") -> None:
        """What pressing Roll back in Settings starts."""
        old = plain(self.versions[product.name][0])
        run = self.sh(f"""f=$(sed -n 's/^PathChanged=//p' /usr/lib/systemd/system/{product.service}-update.path | while read -r f; do
  [ -d "$(dirname "$f")" ] && echo "$f"; done | tail -1)
systemctl stop {product.service}-update.path
printf '{{"action":"rollback","trigger":"request","requestedAt":"%s","by":"admin","version":"{old}"}}' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$f"
chown --reference="$(dirname "$f")" "$f"; chmod 600 "$f"
{product.binary} update --scheduled 2>&1; code=$?
systemctl start {product.service}-update.path; exit $code""", timeout=1200)
        self.wait_up(product)
        now = self.version(product)
        self.check(run.returncode == 0 and is_version(now, old), f"{product.name}: {after} is rolled back to {old}",
                   f"{now or 'nothing'} runs{', ' if found else ''}{found}\n{run.stdout[-1500:]}")
        self.sign_in(product, f"after {after} was rolled back")


def own_address(distro: str, product: Product) -> bool:
    """Whether the update from Settings is made while the product listens on an address of its own: on one distribution of the two."""
    return distro == "fedora" and product.name in LISTEN


STAYS_STOPPED = "an upgrade leaves the update timer stopped"
STAYS_MASKED = "an upgrade leaves the update timer masked"


def timer_repeats(old: str) -> str:
    return f"the update timer that ran under {old} runs every five minutes after the upgrade"


def repeats_from(product: str, release: str) -> bool:
    """Whether the release is one whose update timer repeats. What a dry run built always is."""
    return since(REPEATS, product, release)


def required(distro: str, products: list[Product], versions: dict[str, tuple[str, ...]], gate: bool, manual: bool = False) -> list[str]:
    """The checks a run must have made. Leaving one out of the script is then a failure, not a pass."""
    names = []
    for product in products:
        old, new, *earlier = versions[product.name]
        older = earlier[0]
        first_run = ["the service runs and starts with the computer", "the install prints one first-run link",
                     "the install output asks for no sudo command", "a setup code is available after a default install",
                     "setup finishes in the browser from that link"]
        checks = [*first_run, "the app-menu entry is valid and has its icon", "the menu entry opens its page", "opening it again reuses the running copy",
                  "Trust this certificate ends the warning in Chromium", "Trust this certificate ends the warning in Firefox",
                  "nothing is trusted without being asked", "no certificate warning once the certificate is trusted",
                  f"`{product.binary} open` works in a terminal", "it is back after a reboot", "sign-in works after a reboot", "uninstall",
                  "an uninstall keeps its data, settings and logs", "a reinstall keeps its data, settings and logs", "sign-in works after a reinstall",
                  "the uninstall took its certificate's trust out", "uninstall after a reinstall"]
        if product == products[min(1, len(products) - 1)]:
            checks.append("with its port taken, the menu entry opens the port it moved to")
        if len(products) > 1:
            checks.append("its menu entry is gone" if product == products[-1] else "the app switcher opens")
        if len(products) == 1 or product != products[-1]:
            checks.append("the uninstall says where the data is")
        if distro == "ubuntu":
            checks.append("a purge removes its data")
        if product.name == "trellis":
            checks.append(REACHABLE)
        if product.name == "niac":
            checks += ["a scenario is saved in the browser", "a backup as root holds that scenario and leaves nothing of root's behind",
                       "a backup as the service's account holds that scenario"]
        checks += listed_checks(product.name, old, older)
        for start in (old, *earlier):
            checks += [*(f"{check} ({start})" for check in first_run), f"the upgrade from {start} runs {new}",
                       f"the upgrade from {start} offers no new setup link", f"the upgrade from {start} keeps its data, settings and logs",
                       f"the upgrade from {start} keeps the choice about updates", kept_certificate(start),
                       f"sign-in works after the upgrade from {start}", *checks_of_files(product.name, start, new), *backup_checks(product.name, start),
                       *page_checks(product.name, start), *license_checks(product.name, start)]
        with_timer = repeats_from(product.name, new)
        again = with_timer and distro == "ubuntu"
        if with_timer:
            checks.append(timer_repeats(old))
        if again:
            checks += [f"{STAYS_STOPPED} ({older})", STAYS_MASKED]
        if manual:
            checks += [*first_run, turned_down(old, new), "a refused update keeps its data, settings and logs", "sign-in works after a refused update"]
        elif gate:
            old, new = plain(old), plain(new)
            checks += [*first_run, f"{old} updates itself to {new}", "sign-in works after it updated itself",
                       f"an update is rolled back to {old}", "sign-in works after an update was rolled back",
                       f"the power fails while {new} is being started", "the boot leaves the update's mark alone",
                       "an update that was cut off is settled after the boot", "sign-in works after an update that was cut off",
                       f"an update that was cut off is rolled back to {old}", "sign-in works after an update that was cut off was rolled back",
                       *first_run, f"the update gets as far as starting {new}",
                       f"an update to {new} that does not start is undone, and {old} runs again", "sign-in works after an update that was undone",
                       f"{new} installed by hand after an undone update stays, with its data", "sign-in works after that install by hand",
                       *first_run, "Install can be pressed in Settings", f"{old} updates itself to {new} from Settings", "sign-in works after an update from Settings",
                       *settings_checks(product.name, old)]
            if product.name == "niac":
                checks += ["a simulation starts", "an update refuses while a simulation runs", "the simulation runs on after that",
                           "the simulation can be stopped", "the same simulation starts again after the update"]
            if own_address(distro, product):
                checks.append("it listens on an address of its own, and nowhere else")
        names += [f"{product.name}: {check}" for check in checks]
        twice = sum(not since(KEEPS, product.name, start) and since(KEEPS, product.name, new) for start in (old, *earlier))
        names += [f"install {product.name} new release"] * ((5 if again else 4) + twice + len(earlier[1:]) + (gate and not manual)) + [f"install {product.name} older release"] * len(earlier) + [f"install {product.name} previous release"] * (2 if manual else 4 if gate else 1)
    names.append(f"After {'a purge' if distro == 'ubuntu' else 'an uninstall and deleting the data'}, the system is as it was before the install")
    return names + ["purge"] * (distro == "ubuntu")


def package_patterns(product: Product, distro: str) -> list[str]:
    suffix = str(DISTROS[distro]["suffix"])
    content = [f"niac-content*{suffix[suffix.rindex('.'):]}"] if product.name == "niac" else []
    return [f"{product.package}*{suffix}", *content]


def download_build(product: Product, run_id: str, packages: Path, distros: list[str]) -> str:
    """Fetches the packages a release dry run built; returns the version they carry."""
    repo = f"MustardSeedNetworks/{product.repo}"
    sha = subprocess.run(["gh", "run", "view", run_id, "-R", repo, "--json", "headSha", "-q", ".headSha"],
                         check=True, capture_output=True, text=True).stdout.strip()
    # GoReleaser shortens the commit to 7 or 8 characters, by repository.
    version = DRY_RUN + sha[:7]
    with tempfile.TemporaryDirectory(dir=packages.parent) as into:
        subprocess.run(["gh", "run", "download", run_id, "-R", repo, "-p", "goreleaser-dryrun-*", "-D", into], check=True)
        for distro in distros:
            folder = packages / product.name / version / distro
            folder.mkdir(parents=True, exist_ok=True)
            for pattern in package_patterns(product, distro):
                for path in Path(into).rglob(pattern):
                    shutil.copy(path, folder)
    return version


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--distro", action="append", choices=sorted(DISTROS), required=True)
    parser.add_argument("--version", action="append", default=[], metavar="PRODUCT=TAG", help="test this release instead of the latest")
    parser.add_argument("--build", action="append", default=[], metavar="PRODUCT=RUN_ID", help="test what this release dry run built")
    parser.add_argument("--product", choices=[p.name for p in PRODUCTS], help="only this product (default: all four)")
    parser.add_argument("--releases", type=Path, metavar="DIR", help="test the release fetch.py put here, which holds one --product")
    parser.add_argument("--work", type=Path, default=Path.home() / "release-acceptance")
    parser.add_argument("--keep", action="store_true", help="leave the last container running")
    args = parser.parse_args()
    if args.releases and not args.product:
        parser.error("--releases needs a --product")
    products = [p for p in PRODUCTS if args.product in (None, p.name)]

    packages = args.work / "packages"
    packages.mkdir(parents=True, exist_ok=True)
    chosen, builds = pairs(args.version), pairs(args.build)
    versions = {p.name: releases_in(args.releases, before=2) if args.releases else last_releases(p.repo, chosen.get(p.name), before=2) for p in products}
    for product in products:
        if run_id := builds.get(product.name):
            previous, latest, *earlier = versions[product.name]
            versions[product.name] = (latest, download_build(product, run_id, packages, args.distro), previous, *earlier)
    for name, (previous, new, *earlier) in versions.items():
        print(f"{name}: {', '.join((previous, *earlier))} -> {new}")
    for product in products:
        for tag in versions[product.name]:
            for distro in args.distro:
                folder = packages / product.name / tag / distro
                if not args.releases:
                    download(product.repo, tag, package_patterns(product, distro), folder)
                    continue
                folder.mkdir(parents=True)
                for pattern in package_patterns(product, distro):
                    for path in (args.releases / tag).glob(pattern):
                        shutil.copy(path, folder)
                the_package(folder, package_patterns(product, distro)[0])
    if args.releases:
        shutil.copytree(args.releases, packages / "releases")

    browser = args.work / "browser"
    browser.mkdir(parents=True, exist_ok=True)
    subprocess.run(["podman", "build", "-q", "-t", BROWSER_IMAGE, "-"], check=True, text=True, stdout=subprocess.DEVNULL,
                   input=BROWSER_CONTAINERFILE)
    for name in BROWSER_FILES:
        (browser / name).write_bytes((HERE / name).read_bytes())
    subprocess.run(["podman", "run", "--rm", "-v", f"{browser}:/work:Z", "-w", "/work", BROWSER_IMAGE, "npm", "ci", "--silent"], check=True)

    manual = bool(args.releases) and by_hand(args.releases)
    failed = 0
    for distro in args.distro:
        run = Acceptance(distro, products, packages, versions, browser, {p.name for p in products} - builds.keys() if builds else set())
        try:
            run.clean_install()
            run.upgrade()
            # An administrator may skip releases, so the new one opens data that is older.
            for start in range(2, max(map(len, versions.values()))):
                run.upgrade(start)
            for product in products:
                previous, _, older, *_ = versions[product.name]
                if listed_checks(product.name, previous, older):
                    check_listed(run.check, product.name, product.repo, previous, run.formats.get(product.name, {}), older)
            if args.releases:
                run.update_itself("/packages/releases", manual)
        finally:
            if not args.keep:
                run.stop()
        failed += run.finish(required(distro, products, versions, bool(args.releases), manual))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
