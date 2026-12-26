#!/usr/bin/env python3
"""Release acceptance on every Linux the products support (docs/PLATFORM.md in each repository).

Installs the packages on each system as it comes, with systemd, and asks the running
service for its version. An installed package that does not start is a failure.
What an operator does with a product is linux.py's part, on two of these systems.

The systems share the kernel of the computer this runs on: it shows that a package's
dependencies, libraries and start are right, and nothing about a system's own kernel.

    systems.py [--system debian-13 ...] [--product seed] [--version seed=v0.305.0 ...] [--releases DIR]

Tests the packages for the processor it runs on. Needs podman and a signed-in gh.
"""

from __future__ import annotations

import argparse
import platform
import shutil
import sys
import tempfile
from pathlib import Path

from common import download, last_releases, pairs, plain, releases_in
from linux import PRODUCTS, Acceptance, Product

APT = """
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y systemd systemd-sysv curl ca-certificates
"""
DNF = """
RUN dnf install -y systemd curl ca-certificates
"""
SYSTEMS = {
    "ubuntu-24.04": ("docker.io/library/ubuntu:24.04", "deb"),
    "ubuntu-26.04": ("docker.io/library/ubuntu:26.04", "deb"),
    "debian-13": ("docker.io/library/debian:13", "deb"),
    "rocky-10": ("quay.io/rockylinux/rockylinux:10", "rpm"),
    "fedora-44": ("registry.fedoraproject.org/fedora:44", "rpm"),
    "fedora-45": ("registry.fedoraproject.org/fedora:45", "rpm"),
}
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
                       f"it answers {got or 'nothing'}\n" + self.sh(f"journalctl --no-pager -n 20 -u {product.service}").stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--system", action="append", choices=sorted(SYSTEMS), help="default: all of them")
    parser.add_argument("--product", action="append", choices=[p.name for p in PRODUCTS], help="default: all four")
    parser.add_argument("--version", action="append", default=[], metavar="PRODUCT=TAG", help="test this release instead of the latest")
    parser.add_argument("--releases", type=Path, metavar="DIR", help="test the release fetch.py put here, which holds one --product")
    args = parser.parse_args()
    if args.releases and len(args.product or []) != 1:
        parser.error("--releases needs one --product")
    products = [p for p in PRODUCTS if p.name in (args.product or [q.name for q in PRODUCTS])]
    systems = args.system or list(SYSTEMS)
    chosen = pairs(args.version)
    versions = {p.name: releases_in(args.releases) if args.releases else last_releases(p.repo, chosen.get(p.name)) for p in products}

    failed = 0
    with tempfile.TemporaryDirectory(dir=Path.home()) as work:
        for product in products:
            tag = versions[product.name][1]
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
        for name in systems:
            system = System(name, products, Path(work), versions)
            try:
                system.run()
            finally:
                system.stop()
            failed += system.finish([check for p in products for check in
                                     (f"install {p.name} new release", f"{p.name}: the service runs {plain(versions[p.name][1])}")])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
