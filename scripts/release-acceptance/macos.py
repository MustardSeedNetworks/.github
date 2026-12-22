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
import time
from dataclasses import dataclass
from pathlib import Path

from common import BROWSER_FILES, HERE, SETUP_LINK, Report, browser_result, download, last_two_releases, pairs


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
            "com.stem", "/usr/local/stem/data"),
    Product("niac", "niac-go", 8445, "/Applications/NiAC.app", "/usr/local/niac/niac", "/usr/local/niac/uninstall.sh",
            "com.niac", "/usr/local/niac/.niac"),
    Product("trellis", "trellis", 8446, "/Applications/Trellis.app", "/Applications/Trellis.app/Contents/MacOS/trellisd",
            "/Applications/Trellis.app/Contents/Resources/uninstall.sh", "", f"{HOME}/Library/Application Support/Trellis"),
]

# What an uninstall must give back. The paths are the products' own; a file
# another program writes meanwhile does not count.
SNAPSHOT = r"""
ls -d /usr/local/{seed,stem,niac} /usr/local/bin/{seed,stem,niac,trellisd} /etc/{seed,stem,niac} /var/cache/{seed,stem,niac} \
   /Applications/{Seed,Stem,NiAC,Trellis}.app "/Library/Application Support"/{Seed,seed,Stem,stem,NiAC,niac,Trellis} 2>/dev/null
ls /Library/LaunchDaemons /Library/LaunchAgents | grep -iE 'seed|stem|niac|trellis' | sed 's/^/launchd plist /'
sudo launchctl list | awk '{print $3}' | grep -iE '^com\.(seed|stem|niac)|mustardseed' | sed 's/^/service /'
pkgutil --pkgs | grep -iE '^com\.(seed|stem|niac)|mustardseed' | sed 's/^/receipt /'
security find-certificate -a -Z /Library/Keychains/System.keychain | awk '/SHA-256/ {print "trusted " $3}'
pgrep -lf '/(seed|stem|niac|trellisd)( |$)' | sed 's/^[0-9]* /running /'
"""


class Acceptance(Report):
    def __init__(self, packages: dict[str, tuple[Path | None, Path]], browser: Path):
        super().__init__("macOS")
        self.packages = packages
        self.browser_dir = browser
        self.usernames: dict[str, str] = {}

    def sh(self, script: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=timeout, check=False)

    def browser(self, product: Product, mode: str, **request: object) -> dict[str, object]:
        body = {"mode": mode, "origin": f"https://localhost:{product.port}", "username": self.usernames.get(product.name, "admin"),
                "password": self.password, "ignoreCertificate": True,
                "screenshot": str(self.browser_dir / f"{product.name}-{mode}.png"), **request}
        return browser_result(subprocess.run(["node", "browser.ts"], cwd=self.browser_dir, input=json.dumps(body),
                                             capture_output=True, text=True, timeout=400, check=False))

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

    def open_app(self, product: Product) -> str:
        """Opens the Applications entry as Finder does; returns the page Safari shows."""
        self.sh("osascript -e 'tell application \"Safari\" to close every window' 2>/dev/null")
        opened = self.sh(f"open '{product.app}'")
        shown = ""
        for _ in range(60):
            shown = self.sh("osascript -e 'tell application \"Safari\" to get URL of front document' 2>&1").stdout.strip()
            if f":{product.port}" in shown:
                break
            time.sleep(1)
        return shown or opened.stderr.strip()

    def menu(self, product: Product) -> None:
        origin = f"https://localhost:{product.port}/"
        before = self.pid(product)
        first, again = self.open_app(product), self.open_app(product)
        self.check(first.startswith(origin), f"{product.name}: the Applications entry opens its page", f"Safari shows {first}")
        self.check(again.startswith(origin) and self.pid(product) == before,
                   f"{product.name}: opening it again reuses the running copy", f"Safari shows {again}; {before} then {self.pid(product)}")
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

    def switcher(self, product: Product, siblings: list[Product]) -> None:
        got = self.browser(product, "switcher")
        want = {f"https://localhost:{p.port}" for p in siblings}
        links = got.get("detail", [])
        have = {str(link).rstrip("/") for link in links} if got["ok"] and isinstance(links, list) else set()
        self.check(have == want, f"{product.name}: the app switcher lists {', '.join(p.name for p in siblings) or 'nothing'}", json.dumps(got))

    def uninstall(self, product: Product, purge: bool) -> None:
        flag = " --purge" if purge and product.service else ""
        run = self.sh(f"sudo '{product.uninstaller}'{flag} </dev/null 2>&1")
        self.check(run.returncode == 0, f"{product.name}: uninstall{flag}", run.stdout[-800:])
        if purge and not product.service:
            # Trellis keeps a person's surveys; it has no option to delete them.
            self.sh(f"rm -rf '{product.data}'")

    def upgrade(self, products: list[Product]) -> None:
        for product in products:
            old, new = self.packages[product.name]
            if old is None:
                continue
            before = self.snapshot()
            self.install(product, old, "previous release")
            was = self.version(product)
            self.set_up(product)
            self.install(product, new, "new release over it")
            self.check(self.version(product) != was, f"{product.name}: the upgrade from {was} runs {self.version(product)}")
            self.sign_in(product, "after the upgrade")
            self.trusted(product)
            self.uninstall(product, purge=True)
            self.compare(before, self.snapshot(), f"{product.name}: after an upgrade and an uninstall")

    def clean_install(self, products: list[Product]) -> None:
        before = self.snapshot()
        for product in products:
            self.install(product, self.packages[product.name][1], "new release")
            self.set_up(product)
            self.trusted(product)
            self.menu(product)
        for product in products:
            self.switcher(product, [p for p in products if p != product])
        for product in products:
            self.restart(product)
        if len(products) > 1:
            gone, kept = products[-1], products[:-1]
            self.uninstall(gone, purge=False)
            time.sleep(30)
            self.switcher(kept[0], kept[1:])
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--product", action="append", choices=[p.name for p in PRODUCTS], help="only this product; repeat for more")
    parser.add_argument("--version", action="append", default=[], metavar="PRODUCT=TAG", help="test this release instead of the latest")
    parser.add_argument("--build", action="append", default=[], metavar="PRODUCT=RUN_ID",
                        help="test the .pkg this release dry run built, upgrading from the latest release")
    parser.add_argument("--work", type=Path, default=Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "release-acceptance")
    parser.add_argument("--this-mac-is-disposable", action="store_true")
    args = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true" and not args.this_mac_is_disposable:
        parser.error("this installs and removes software on this Mac; run it on a GitHub runner")

    products = [p for p in PRODUCTS if not args.product or p.name in args.product]
    chosen, builds = pairs(args.version), pairs(args.build)
    packages: dict[str, tuple[Path | None, Path]] = {}
    for product in products:
        old, new = last_two_releases(product.repo, chosen.get(product.name))
        run_id = builds.get(product.name)
        found = []
        for tag in [new] if run_id else [old, new]:
            into = args.work / "packages" / product.name / tag
            download(product.repo, tag, ["*-darwin-arm64.pkg"], into)
            found.append(next(into.glob("*.pkg")))
        if run_id:
            into = args.work / "packages" / product.name / run_id
            subprocess.run(["gh", "run", "download", run_id, "-R", f"MustardSeedNetworks/{product.repo}",
                            "-n", f"macos-pkg-dryrun-{run_id}", "-D", str(into)], check=True)
            found.append(next(into.glob("*.pkg")))
        packages[product.name] = (found[0], found[1])
        print(f"{product.name}: {found[0].name} -> {found[1].name}")

    browser = args.work / "browser"
    browser.mkdir(parents=True, exist_ok=True)
    for name in BROWSER_FILES:
        (browser / name).write_bytes((HERE / name).read_bytes())
    subprocess.run(["npm", "ci", "--silent"], cwd=browser, check=True)
    subprocess.run(["npx", "--no", "playwright", "install", "chromium"], cwd=browser, check=True, stdout=subprocess.DEVNULL)

    run = Acceptance(packages, browser)
    run.upgrade(products)
    run.clean_install(products)
    return 1 if run.finish() else 0


if __name__ == "__main__":
    sys.exit(main())
