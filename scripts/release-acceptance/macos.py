#!/usr/bin/env python3
"""Release acceptance on macOS (LS-ACCEPT, FR-ACCEPT): the published packages.

Installs, upgrades and removes the products' .pkg files on this Mac, and checks
what an operator meets on the way: the first-run setup, the Applications entry,
opening it again while the product runs, the certificate trust, the app
switcher, a restart, and what an uninstall leaves.

    macos.py [--product seed ...] [--version seed=v0.305.0 ...] [--build seed=RUN_ID ...]

It changes the machine it runs on, so it refuses to run outside GitHub Actions
without --this-mac-is-disposable. Needs passwordless sudo, a console login, Node
and a signed-in gh. Nothing it prints holds a setup code or a password.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from common import (
    OTHER_NAME,
    SETUP_LINK,
    SIBLINGS_TTL,
    Crasher,
    Report,
    after_install,
    browser_result,
    by_hand,
    fetched_packages,
    fingerprint,
    is_version,
    kept_certificate,
    last_releases,
    packages_under_test,
    pairs,
    prepare_browser,
    since,
    turned_down,
    version_in,
)
from saved_files import ACCOUNT, BACKUPS, IN_NO_BACKUP, KEEPS, NONE_LEFT, SavedFiles, again_checks, removed_checks, restored, restores, settings_checks

OPEN_PORTS = "sudo pfctl -q -d; sudo pfctl -q -f /etc/pf.conf"


@dataclass(frozen=True)
class Product:
    name: str
    repo: str
    port: int
    app: str
    binary: str
    uninstaller: str
    # launchd label, or empty where the app runs as the person who opens it.
    service: str
    data: str


HOME = Path.home()
PRODUCTS = [
    Product("seed", "seed", 8443, "/Applications/Seed.app", "/usr/local/seed/seed", "/usr/local/seed/uninstall.sh",
            "com.seed", "/usr/local/seed/data"),
    Product("stem", "stem", 8444, "/Applications/Stem.app", "/usr/local/stem/stem", "/usr/local/stem/uninstall.sh",
            "com.stem", "/usr/local/stem/auth"),
    Product("niac", "niac-go", 8445, "/Applications/NiAC.app", "/usr/local/niac/niac", "/usr/local/niac/uninstall.sh",
            "com.niac", "/usr/local/niac/.niac"),
    Product("trellis", "trellis", 8446, "/Applications/Trellis.app", "/Applications/Trellis.app/Contents/MacOS/trellisd",
            "/Applications/Trellis.app/Contents/Resources/uninstall.sh", "", f"{HOME}/Library/Application Support/Trellis"),
]

# What an uninstall must give back. The paths are the products' own; a file
# another program writes meanwhile does not count.
SNAPSHOT = r"""
ls -d /usr/local/{seed,stem,niac} /usr/local/bin/{seed,stem,niac,trellisd} /etc/{seed,stem,niac} /var/cache/{seed,stem,niac} \
   /Applications/{Seed,Stem,NiAC,Trellis}.app 2>/dev/null
sudo find "/Library/Application Support"/{Seed,Stem,NiAC,Trellis} 2>/dev/null
ls /Library/LaunchDaemons /Library/LaunchAgents | grep -iE 'seed|stem|niac|trellis' | sed 's/^/launchd plist /'
sudo launchctl list | awk '{print $3}' | grep -iE '^com\.(seed|stem|niac)|mustardseed' | sed 's/^/service /'
pkgutil --pkgs | grep -iE '^com\.(seed|stem|niac)|mustardseed' | sed 's/^/receipt /'
security find-certificate -a -Z /Library/Keychains/System.keychain | awk '/SHA-256/ {print "trusted " $3}'
pgrep -lf '/(seed|stem|niac|trellisd)( |$)' | sed 's/^[0-9]* /running /'
"""


class Acceptance(Report):
    def __init__(self, packages: dict[str, tuple[Path, ...]], browser: Path, others: set[str] | None = None):
        super().__init__("macOS", {name: tuple(map(version_in, each)) for name, each in packages.items()}, others)
        self.packages = packages
        self.browser_dir = browser
        self.usernames: dict[str, str] = {}

    def sh(self, script: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=timeout, check=False)

    def browser(self, product: Product, mode: str, **request: object) -> dict[str, object]:
        body = {"mode": mode, "product": product.name, "origin": f"https://localhost:{product.port}", "username": self.usernames.get(product.name, "admin"),
                "password": self.password, "ignoreCertificate": True,
                "screenshot": str(self.browser_dir / f"{product.name}-{mode}.png"), **request}
        return browser_result(subprocess.run(["node", "browser.ts"], cwd=self.browser_dir, input=json.dumps(body),
                                             capture_output=True, text=True, timeout=400, check=False))

    def trust_a_stand_in(self) -> None:
        """Trusts a certificate of no product, as a company-managed Mac does.

        Before it removes the last trusted certificate, macOS asks for a
        password in a window, which nobody answers on a runner. That window is
        on the list of checks a person does.
        """
        run = self.sh("""d=$(mktemp -d) && cd "$d" &&
            openssl req -x509 -newkey rsa:2048 -nodes -keyout key.pem -out ca.pem -days 1 -subj '/CN=Acceptance stand-in' 2>/dev/null &&
            sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ca.pem""")
        self.check(run.returncode == 0, "the runner trusts a certificate of its own", run.stderr)

    def snapshot(self) -> set[str]:
        return set(self.sh(SNAPSHOT).stdout.splitlines())

    def version(self, product: Product) -> str:
        found = re.search(r'"version":\s*"([^"]*)"', self.sh(
            f"curl -sk --max-time 3 https://localhost:{product.port}/__version").stdout)
        return found.group(1) if found else ""

    def wait_up(self, product: Product) -> bool:
        for _ in range(60):
            if self.version(product):
                return True
            time.sleep(1)
        return False

    def pid(self, product: Product) -> str:
        return self.sh(f"sudo lsof -nP -iTCP:{product.port} -sTCP:LISTEN -t | sort -u").stdout.strip()

    def install(self, product: Product, package: Path, what: str) -> None:
        run = self.sh(f"sudo installer -pkg '{package}' -target / 2>&1", timeout=900)
        self.check(run.returncode == 0, f"{product.name}: install the {what}", run.stdout[-1500:])
        if not product.service:
            self.sh(f"open -g '{product.app}'")
        self.check(self.wait_up(product), f"{product.name}: the {what} answers", self.sh("tail -20 /var/log/install.log").stdout)

    def set_up(self, product: Product) -> None:
        sudo = "sudo " if product.service else ""
        output = self.sh(f"{sudo}'{product.binary}' setup link --wait 60s 2>&1").stdout
        links = re.findall(SETUP_LINK.format(port=product.port), output)
        if self.check(len(links) == 1, f"{product.name}: a default install offers one first-run link", output[-400:]):
            done = self.browser(product, "setup", link=links[0], updates="off")
            self.check(bool(done["ok"]), f"{product.name}: setup finishes in the browser from that link", json.dumps(done))
            self.usernames[product.name] = str(done.get("username", "admin"))

    def sign_in(self, product: Product, when: str) -> None:
        got = self.browser(product, "signin")
        self.check(bool(got["ok"]), f"{product.name}: sign-in works {when}", json.dumps(got))

    def open_app(self, product: Product) -> bool:
        """Opens the Applications entry as Finder does; whether Safari then connects to the product.

        Asking Safari for its address needs a person to allow it, which stops
        an unattended run, so this looks at Safari's connections instead.
        """
        self.sh("killall Safari; for i in $(seq 20); do pgrep -x Safari || break; sleep 1; done")
        self.sh(f"open '{product.app}'")
        for _ in range(60):
            if self.sh(f"lsof -a -c com.apple.WebKi -iTCP:{product.port} -t").stdout.strip():
                return True
            time.sleep(1)
        return False

    def menu(self, product: Product) -> None:
        before = self.pid(product)
        self.check(self.open_app(product), f"{product.name}: the Applications entry opens its page")
        self.check(self.open_app(product) and self.pid(product) == before,
                   f"{product.name}: opening it again reuses the running copy", f"process {before}, then {self.pid(product)}")
        icon = self.sh(f"f=$(defaults read '{product.app}/Contents/Info' CFBundleIconFile) && ls '{product.app}/Contents/Resources/'\"${{f%.icns}}.icns\"")
        self.check(icon.returncode == 0, f"{product.name}: the Applications entry has its icon", icon.stderr)

    def trusted(self, product: Product) -> None:
        # curl here reads the System keychain, as Safari and Chrome do.
        run = self.sh(f"/usr/bin/curl -sS -o /dev/null --max-time 5 https://localhost:{product.port}/__version")
        self.check(run.returncode == 0, f"{product.name}: the installed certificate gives no warning", run.stderr)

    def restart(self, product: Product) -> None:
        old = self.pid(product)
        if product.service:
            self.sh(f"sudo launchctl kickstart -k system/{product.service}")
        else:
            self.sh("killall trellisd; sleep 2")
            self.sh(f"open -g '{product.app}'")
        up = self.wait_up(product)
        self.check(up and self.pid(product) != old, f"{product.name}: it is back after a restart")
        self.sign_in(product, "after a restart")

    def listed(self, product: Product) -> set[str]:
        """The products its app switcher lists."""
        got = self.browser(product, "switcher")
        return self.read_switcher(product.name, got, {p.port: p.name for p in PRODUCTS})

    def uninstall(self, product: Product, purge: bool) -> None:
        flag = " --purge" if purge and product.service else ""
        run = self.sh(f"sudo '{product.uninstaller}'{flag} </dev/null 2>&1")
        self.check(run.returncode == 0, f"{product.name}: uninstall{flag}", run.stdout[-800:])
        if purge and not product.service:
            # Trellis keeps a person's surveys; it has no option to delete them.
            self.sh(f"rm -rf '{product.data}'")

    def upgrade(self, products: list[Product]) -> None:
        for product, old in [(p, old) for p in products for old in (self.packages[p.name][0], *self.packages[p.name][2:])]:
            new, was, wanted = self.packages[product.name][1], version_in(old), self.versions[product.name][1]
            before = self.snapshot()
            self.install(product, old, "previous release")
            self.set_up(product)
            files = self.saved_files(product) if since(KEEPS, product.name, wanted) else None
            keeps = since(KEEPS, product.name, was)
            backup = Path(tempfile.mkdtemp(prefix="backup-")) / "backup.tar.gz" if files and keeps and old == self.packages[product.name][0] else None
            if files and keeps:
                files.save()
            if backup:
                made = self.while_stopped(product, BACKUPS[product.name][0], backup)
                self.check(made.returncode == 0, f"{product.name}: {was} makes a backup", made.stdout[-1500:])
            certificate, name = fingerprint(product.port), self.sh("hostname").stdout.strip()
            if self.sh(f"sudo scutil --set HostName {OTHER_NAME}; hostname").stdout.strip() != OTHER_NAME:
                raise RuntimeError("this Mac cannot be given another name")
            self.install(product, new, "new release over it")
            self.kept_certificate(product.name, was, certificate, fingerprint(product.port))
            self.sh(f"sudo scutil --set HostName '{name}'")
            now = self.version(product)
            self.check(is_version(now, wanted), f"{product.name}: the upgrade from {was} runs {wanted}", f"{now or 'nothing'} runs")
            self.sign_in(product, "after the upgrade")
            if files and keeps:
                files.look(f"after the upgrade from {was}")
            elif files:
                files.save()
                self.sh(f"sudo launchctl kickstart -k system/{product.service}")
                self.wait_up(product)
                files.look("after a restart")
                self.install(product, new, "new release over itself")
                files.look("after it is installed again")
            self.trusted(product)
            self.uninstall(product, purge=True)
            self.compare(before, self.snapshot(), f"{product.name}: after an upgrade and an uninstall")
            if files and backup:
                self.restore(product, new, files, was, backup)

    def while_stopped(self, product: Product, arguments: str, backup: Path) -> subprocess.CompletedProcess[str]:
        """Runs the program on the backup as the product's own help says: a service's as root, Trellis's as the one who opens the app."""
        job = f"system/{product.service}"
        stop = f"sudo launchctl bootout {job}" if product.service else "pkill -x trellisd"
        start = f"sudo launchctl bootstrap system /Library/LaunchDaemons/{product.service}.plist" if product.service else f"open -g '{product.app}'"
        sudo = "sudo " if product.service else ""
        run = self.sh(f"""exec 2>&1
{stop}
for i in $(seq 60); do pgrep -f '^{product.binary}( |$)' || break; sleep 1; done
{sudo}'{product.binary}' {arguments.format(f"'{backup}'")}; was=$?
for i in $(seq 10); do {start} && break; sleep 1; done
exit $was""")
        self.wait_up(product)
        return run

    def restore(self, product: Product, new: Path, files: SavedFiles, old: str, backup: Path) -> None:
        """The new release restores the backup of the old one after the product was removed with all its data."""
        before = self.snapshot()
        self.check(self.sh(f"sudo test -e '{product.data}'").returncode != 0, f"{product.name}: {NONE_LEFT}")
        self.install(product, new, "new release without its data")
        if ACCOUNT in IN_NO_BACKUP[product.name]:
            self.set_up(product)
        run = self.while_stopped(product, BACKUPS[product.name][1], backup)
        self.check(run.returncode == 0, f"{product.name}: {restores(old)}", run.stdout[-1500:])
        files.look(restored(old), IN_NO_BACKUP[product.name])
        self.uninstall(product, purge=True)
        self.compare(before, self.snapshot(), f"{product.name}: after a restore and an uninstall")

    def saved_files(self, product: Product) -> SavedFiles:
        account = {"origin": f"https://localhost:{product.port}", "username": self.usernames.get(product.name, "admin"), "password": self.password}
        return SavedFiles.here(product.name, self.check, account)

    def update_itself(self, product: Product, releases: Path, manual: bool) -> None:
        """The previous release installs the new one with its own updater."""
        before = self.snapshot()
        self.install(product, self.packages[product.name][0], "previous release")
        was, wanted = self.versions[product.name][:2]
        self.set_up(product)
        pid = self.pid(product)
        run = self.sh(f"sudo '{product.binary}' update --source '{releases}' 2>&1", timeout=1200)
        self.wait_up(product)
        now = self.version(product)
        if manual:
            self.turned_down(product.name, (run.returncode, run.stdout), (pid, self.pid(product)), now,
                             self.sh("sudo find /usr/local -maxdepth 3 -name '.*-update-*'").stdout.strip(),
                             self.sh(f"sudo find /usr/local/{product.name} -name update-status.json -exec cat {{}} +").stdout)
        else:
            self.check(run.returncode == 0 and is_version(now, wanted), f"{product.name}: {was} updates itself to {wanted}",
                       f"{now or 'nothing'} runs\n{run.stdout[-1500:]}")
        self.sign_in(product, "after a refused update" if manual else "after it updated itself")
        self.uninstall(product, purge=True)
        self.compare(before, self.snapshot(), f"{product.name}: after an update and an uninstall")

    def press_install(self, product: Product, releases: Path) -> None:
        """The previous release installs the new one when an administrator asks for it in Settings."""
        before = self.snapshot()
        self.install(product, self.packages[product.name][0], "previous release")
        was, wanted = self.versions[product.name][:2]
        self.set_up(product)
        files = self.saved_files(product) if settings_checks(product.name, was) else None
        if files:
            files.save()
        # Looks for releases there; the button installs one.
        looked = self.sh(f"sudo '{product.binary}' update --mode check --source '{releases}' 2>&1")
        pressed = self.browser(product, "update")
        self.check(bool(pressed["ok"]), f"{product.name}: Install can be pressed in Settings", f"{json.dumps(pressed)}\n{looked.stdout[-600:]}")
        late = after_install(lambda: self.version(product), lambda: self.updating(product), was) if pressed["ok"] else ""
        self.wait_up(product)
        now = self.version(product)
        self.check(not late and is_version(now, wanted), f"{product.name}: {was} updates itself to {wanted} from Settings",
                   f"{now or 'nothing'} runs {late}\n{self.sh(f'sudo tail -c 1500 /usr/local/{product.name}/logs/update.log').stdout}")
        self.sign_in(product, "after an update from Settings")
        if files:
            files.look("after an update from Settings")
        self.uninstall(product, purge=True)
        self.compare(before, self.snapshot(), f"{product.name}: after an update from Settings and an uninstall")

    def updating(self, product: Product) -> bool:
        """Whether launchd runs the updater. An update can replace its job, which launchd then does not know for a moment."""
        job = self.sh(f"sudo launchctl print system/{product.service}.update")
        return job.returncode != 0 or not re.search(r"^\tstate = not running$", job.stdout, re.MULTILINE)

    def undo(self, product: Product, releases: Path) -> None:
        """The previous release undoes an update that does not start. If it cannot, it leaves the Mac broken, so this comes last."""
        self.install(product, self.packages[product.name][0], "previous release")
        was, wanted = self.versions[product.name][:2]
        self.set_up(product)
        # In place of the new program goes a script that ends at once when launchd starts it, and says so in a file.
        # Until it is there the port is shut: launchd may start the program first, and the updater could catch it answering.
        # The package's own scripts and the updater still get the program itself.
        # So this shows that launchd was told to start the program at that path, not that the new code ran.
        # If launchd was first, the program is killed, which counts as well: launchd does not start Stem again after a kill.
        # With Stem 0.54.0, which gives up here (KNOWN), it says nothing about the new release.
        work = Path(tempfile.mkdtemp(prefix="stand-in-"))
        refused = work / "refused"
        stand_in = f"""#!/bin/sh
[ "$PPID" = 1 ] || exec {work}/new-release "$@"
echo refused >> {refused}
exit 1
"""
        (work / "stand-in").write_text(stand_in, encoding="utf-8")
        program = product.binary
        swap = (f"head -c 9 '{program}' | grep -q '#!/bin/sh' || {{ sudo cp -f '{program}' {work}/new-release && "
                f"sudo install -m 755 -o root -g wheel {work}/stand-in '{program}.stand-in' && sudo mv -f '{program}.stand-in' '{program}' && "
                f"{{ while sudo pkill -9 -P 1 -f '^{program}( |$)'; do echo killed >> {refused}; sleep 0.1; done; {OPEN_PORTS}; }}; }}")
        try:
            shut = self.sh(f"echo 'block return quick on lo0 proto tcp to port {product.port}' | sudo pfctl -q -e -f -")
            if self.version(product):
                raise RuntimeError(f"port {product.port} still answers: {shut.stderr}")
            with Crasher(Path(program), lambda: self.sh(swap)):
                run = self.sh(f"sudo '{program}' update --source '{releases}' 2>&1", timeout=1200)
        finally:
            self.sh(OPEN_PORTS)
        self.wait_up(product)
        now, tries = self.version(product), len(refused.read_text().split()) if refused.exists() else 0
        self.check(tries > 0, f"{product.name}: the update gets as far as starting {wanted}", f"launchd never tried to\n{run.stdout[-1500:]}")
        self.check(run.returncode != 0 and is_version(now, was), f"{product.name}: an update that does not start is undone, and {was} runs again",
                   f"the update exited {run.returncode}, {now or 'nothing'} runs, launchd started {wanted} {tries} times\n{run.stdout[-1500:]}")
        self.sign_in(product, "after an update that was undone")

    def clean_install(self, products: list[Product]) -> None:
        before = self.snapshot()
        for product in products:
            self.install(product, self.packages[product.name][1], "new release")
            self.set_up(product)
            self.trusted(product)
            self.menu(product)
        time.sleep(SIBLINGS_TTL)
        if len(products) > 1:
            self.switchers({p.name: self.listed(p) for p in products})
        for product in products:
            self.restart(product)
        if len(products) > 1:
            gone, kept = products[-1], products[:-1]
            self.uninstall(gone, purge=False)
            time.sleep(SIBLINGS_TTL)
            self.switchers({p.name: self.listed(p) for p in kept})
        else:
            kept = products
        for product in kept:
            self.uninstall(product, purge=False)
        for product in products:
            self.check(not Path(product.app).exists() and not self.pid(product), f"{product.name}: its Applications entry and service are gone")
            self.check(Path(product.data).exists() or self.sh(f"sudo test -e '{product.data}'").returncode == 0,
                       f"{product.name}: an uninstall keeps its data")
        for product in products:
            if product.service:
                self.uninstall(product, purge=True)
            else:
                self.sh(f"rm -rf '{product.data}'")
        self.compare(before, self.snapshot(), "After removing everything")


def required(products: list[Product], versions: dict[str, tuple[str, ...]], gate: bool, manual: bool = False) -> list[str]:
    """The checks a run must have made. Leaving one out of the script is then a failure, not a pass."""
    names = ["the runner trusts a certificate of its own", "After removing everything, the system is as it was before the install"]
    for product in products:
        old, new, *first = versions[product.name]
        purge = "uninstall --purge" if product.service else "uninstall"
        set_up = ["a default install offers one first-run link", "setup finishes in the browser from that link"]
        previous = ["install the previous release", "the previous release answers", *set_up]
        checks = []
        for start in (old, *first):
            checks += [*previous, "install the new release over it", "the new release over it answers", f"the upgrade from {start} runs {new}",
                       kept_certificate(start), "sign-in works after the upgrade", "the installed certificate gives no warning", purge,
                       "after an upgrade and an uninstall, the system is as it was before the install", *again_checks(product.name, start, new)]
        if restores_one := removed_checks(product.name, old):
            checks += [*restores_one, purge, "after a restore and an uninstall, the system is as it was before the install"]
        checks += ["install the new release", "the new release answers", *set_up, "the installed certificate gives no warning",
                  "the Applications entry opens its page", "opening it again reuses the running copy", "the Applications entry has its icon",
                  "it is back after a restart", "sign-in works after a restart", "uninstall", "its Applications entry and service are gone",
                  "an uninstall keeps its data"]
        if product.service:
            checks.append(purge)
        if len(products) > 1 and product != products[-1]:
            checks.append("the app switcher opens")
        if gate and product.service:
            checks += [*previous, purge, "after an update and an uninstall, the system is as it was before the install"]
            if manual:
                checks += [turned_down(old, new), "sign-in works after a refused update"]
                names += [f"{product.name}: {check}" for check in checks]
                continue
            checks += [f"{old} updates itself to {new}", "sign-in works after it updated itself", *previous, f"the update gets as far as starting {new}",
                       f"an update that does not start is undone, and {old} runs again", "sign-in works after an update that was undone",
                       *previous, "Install can be pressed in Settings", f"{old} updates itself to {new} from Settings", "sign-in works after an update from Settings", *settings_checks(product.name, old),
                       purge, "after an update from Settings and an uninstall, the system is as it was before the install"]
        names += [f"{product.name}: {check}" for check in checks]
    return names


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--product", action="append", choices=[p.name for p in PRODUCTS], help="only this product; repeat for more")
    parser.add_argument("--version", action="append", default=[], metavar="PRODUCT=TAG", help="test this release instead of the latest")
    parser.add_argument("--build", action="append", default=[], metavar="PRODUCT=RUN_ID",
                        help="test the .pkg this release dry run built, upgrading from the latest release")
    parser.add_argument("--releases", type=Path, metavar="DIR", help="test the release fetch.py put here, which holds one --product")
    parser.add_argument("--work", type=Path, default=Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "release-acceptance")
    parser.add_argument("--this-mac-is-disposable", action="store_true")
    args = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true" and not args.this_mac_is_disposable:
        parser.error("this installs and removes software on this Mac; run it on a GitHub runner")

    products = [p for p in PRODUCTS if not args.product or p.name in args.product]
    if args.releases and len(products) != 1:
        parser.error("--releases needs one --product")
    chosen, builds = pairs(args.version), pairs(args.build)
    packages = {p.name: fetched_packages(p.name, args.releases, "*-darwin-arm64.pkg") for p in products} if args.releases else {p.name: packages_under_test(p.name, p.repo, last_releases(p.repo, chosen.get(p.name)), builds.get(p.name),
                                            "*-darwin-arm64.pkg", "macos-pkg-dryrun-*", args.work) for p in products}
    others = {p.name for p in products} - builds.keys() if builds else set()
    run = Acceptance(packages, prepare_browser(args.work), others)
    manual = bool(args.releases) and by_hand(args.releases)
    run.trust_a_stand_in()
    run.upgrade(products)
    if args.releases and products[0].service:
        run.update_itself(products[0], args.releases, manual)
        if not manual:
            run.press_install(products[0], args.releases)
    run.clean_install(products)
    if args.releases and products[0].service and not manual:
        run.undo(products[0], args.releases)
    return 1 if run.finish(required(products, run.versions, bool(args.releases), manual)) else 0


if __name__ == "__main__":
    sys.exit(main())
