#!/usr/bin/env python3
"""Release acceptance on every Linux the products support (docs/PLATFORM.md in each repository).

Installs the packages on each system as it comes, with systemd, and asks the running
service for its version. An installed package that does not start is a failure.
What an operator does with a product is linux.py's part, on two of these systems.

The systems share the kernel of the computer this runs on: it shows that a package's
dependencies, libraries and start are right, and nothing about a system's own kernel.

    systems.py [--system debian-13 ...] [--product seed] [--version seed=v0.305.0 ...] [--releases DIR [--updates]]

With --updates the previous release installs the new one with its own updater instead, on the
systems in UPDATES, and undoes it once.

Tests the packages for the processor it runs on. Needs podman and a signed-in gh.
"""

from __future__ import annotations

import argparse
import platform
import shutil
import sys
import tempfile
from pathlib import Path

from common import Known, download, is_version, last_releases, pairs, plain, releases_in, since
from linux import PRODUCTS, Acceptance, Product

APT = """
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y systemd systemd-sysv curl ca-certificates
"""
DNF = """
RUN dnf install -y systemd curl ca-certificates
"""
# The newest Fedora the products support. It and the one before it are tested.
FEDORA = 45
SYSTEMS = {
    "ubuntu-24.04": ("docker.io/library/ubuntu:24.04", "deb"),
    "ubuntu-26.04": ("docker.io/library/ubuntu:26.04", "deb"),
    "debian-13": ("docker.io/library/debian:13", "deb"),
    "rocky-10": ("quay.io/rockylinux/rockylinux:10", "rpm"),
    "almalinux-10": ("quay.io/almalinuxorg/almalinux:10", "rpm"),
    **{f"fedora-{n}": (f"registry.fedoraproject.org/fedora:{n}", "rpm") for n in (FEDORA - 1, FEDORA)},
}
# linux.py updates the products on Ubuntu 26.04 and on one Fedora. Other versions of rpm are here.
UPDATES = ("almalinux-10", f"fedora-{FEDORA}")
# The first releases whose updater can install where rpm wants a signature inside the package, as on Fedora 45.
UNSIGNED = {"seed": "0.312.0", "stem": "0.59.0", "niac": "0.166.0", "trellis": "0.37.0"}
PROCESSORS = {"x86_64": ("_amd64.deb", ".x86_64.rpm"), "aarch64": ("_arm64.deb", ".aarch64.rpm")}


class System(Acceptance):
    """One system with nothing on it but systemd and curl."""

    def __init__(self, name: str, products: list[Product], packages: Path, versions: dict[str, tuple[str, ...]]):
        image, self.kind = SYSTEMS[name]
        super().__init__("ubuntu" if self.kind == "deb" else "fedora", products, packages, versions, packages, set())
        self.distro = self.system = name
        self.name = f"accept-{name}"
        self.spec = self.spec | {"containerfile": f"FROM {image}\n{APT if self.kind == 'deb' else DNF}"}

    def package(self, product: Product, which: int) -> str:
        return f"/packages/{product.name}/{self.versions[product.name][which]}/{self.kind}"

    def run(self) -> None:
        self.start()
        for product in self.products:
            wanted = plain(self.versions[product.name][1])
            self.install([product], 1)
            self.wait_up(product)
            got = self.version(product)
            self.check(plain(got) == wanted, f"{product.name}: the service runs {wanted}",
                       f"it answers {got or 'nothing'}\n" + self.sh(f"journalctl --no-pager -o cat -n 400 -u {product.service} | grep -v -e '[║╔╚╠]' | grep -n -i -B12 -A3 -e 'exited\\|Failed with\\|Error\\|Fatal\\|panic\\|signal' | head -80").stdout)

    def required(self) -> list[str]:
        return [check for p in self.products for check in
                (f"install {p.name} new release", f"{p.name}: the service runs {plain(self.versions[p.name][1])}")]


class Updating(System):
    """The previous release installs the new one with its own updater, and undoes it when it does not start."""

    def known(self, what: str, detail: str) -> Known | None:
        product = what.partition(": ")[0]
        old = self.versions.get(product, ("",))[0]
        unsigned = Known(product, old, (self.system,), what, (".*", ".*does not verify: no signature.*"),
                         "MustardSeedNetworks/.github#673", "its updater cannot install where rpm wants a signature inside the package")
        if old and not since(UNSIGNED, product, old) and unsigned.explains(detail):
            return unsigned
        return super().known(what, detail)

    def run(self) -> None:
        for product in self.products:
            old, new = map(plain, self.versions[product.name][:2])
            update = f"{product.binary} update --source /packages/releases 2>&1"
            self.start()
            self.install([product], 0)
            self.wait_up(product)
            self.undone(product, update)
            self.sh(f"rm {self.refusal(product)}; systemctl daemon-reload; systemctl reset-failed {product.service}")
            run = self.sh(update, timeout=1200)
            self.wait_up(product)
            now = self.version(product)
            self.check(run.returncode == 0 and is_version(now, new), f"{product.name}: {old} updates itself to {new}",
                       f"{now or 'nothing'} runs\n{run.stdout[-1500:]}")

    def required(self) -> list[str]:
        names = []
        for product in self.products:
            old, new = map(plain, self.versions[product.name][:2])
            names += [f"install {product.name} previous release", f"{product.name}: the update gets as far as starting {new}",
                      f"{product.name}: an update to {new} that does not start is undone, and {old} runs again",
                      f"{product.name}: {old} updates itself to {new}"]
        return names


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--system", action="append", choices=sorted(SYSTEMS), help="default: all of them")
    parser.add_argument("--product", action="append", choices=[p.name for p in PRODUCTS], help="default: all four")
    parser.add_argument("--version", action="append", default=[], metavar="PRODUCT=TAG", help="test this release instead of the latest")
    parser.add_argument("--releases", type=Path, metavar="DIR", help="test the release fetch.py put here, which holds one --product")
    parser.add_argument("--updates", action="store_true", help="update the previous release to it, on the systems in UPDATES")
    args = parser.parse_args()
    if args.releases and len(args.product or []) != 1:
        parser.error("--releases needs one --product")
    if args.updates and not args.releases:
        parser.error("--updates needs --releases")
    products = [p for p in PRODUCTS if p.name in (args.product or [q.name for q in PRODUCTS])]
    systems = args.system or list(UPDATES if args.updates else SYSTEMS)
    chosen = pairs(args.version)
    versions = {p.name: releases_in(args.releases) if args.releases else last_releases(p.repo, chosen.get(p.name)) for p in products}

    failed = 0
    with tempfile.TemporaryDirectory(dir=Path.home()) as work:
        for product, tag in ((p, tag) for p in products for tag in versions[p.name][0 if args.updates else 1:2]):
            for kind, suffix in zip(("deb", "rpm"), PROCESSORS[platform.machine()], strict=True):
                folder = Path(work) / product.name / tag / kind
                # The pattern leaves out niac-content, which is no program.
                pattern = f"{product.package}?[0-9]*{suffix}"
                if args.releases:
                    folder.mkdir(parents=True)
                    for path in (args.releases / tag).glob(pattern):
                        shutil.copy(path, folder)
                else:
                    download(product.repo, tag, [pattern], folder)
        if args.updates:
            shutil.copytree(args.releases, Path(work) / "releases")
        for name in systems:
            system = (Updating if args.updates else System)(name, products, Path(work), versions)
            try:
                system.run()
            finally:
                system.stop()
            failed += system.finish(system.required())
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
